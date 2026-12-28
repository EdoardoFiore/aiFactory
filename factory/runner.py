"""Run lifecycle: queue, execute, cancel, human approvals."""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from pathlib import Path
from typing import Any

from . import workspace
from .budget import BudgetExceeded, RunBudget
from .config import DATA_DIR, limits_config, limits_for, mock_enabled
from .db import DB
from .events import EventBus
from .llm import LLM
from .pipeline import (OUTPUT_STYLES, Engine, Rejected, RunContext, StepFailed, load_pipeline, pipeline_uses,
                       validate_inputs)
from .db import INTERRUPTED
from .sandbox import EnvUnavailable
from .skills import SkillRegistry


def slug(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return s[:60] or "project"


def new_run_id() -> str:
    return time.strftime("r%Y%m%d-%H%M%S-") + secrets.token_hex(4)


RUN_LIMIT_KEYS = ("max_usd", "max_wall_minutes", "max_llm_calls", "max_web_searches", "max_web_fetches",
                  "max_http_calls", "output_style", "approval_policy", "model_profile", "model_template",
                  "batch", "schedule")
APPROVAL_POLICIES = ("ask", "internal")  # internal: human steps marked `scope: internal` approve themselves


def _caused_by(e: BaseException | None, kind: type) -> bool:
    while e is not None:
        if isinstance(e, kind):
            return True
        e = e.__cause__ or e.__context__
    return False


class BranchLimit(ValueError):
    """Too many open factory branches in the project: finish or close some, or start anyway."""


def follow_previous(db: Any, pipeline: dict[str, Any], project: dict[str, Any] | None,
                    inputs: dict[str, Any]) -> dict[str, Any]:
    """A follow-up (`previous` = a run id) with no `base` starts from the previous run's branch, however it is
    started (panel, API, assistant, plan)."""
    inputs = dict(inputs)
    names = {i["name"] for i in pipeline.get("inputs", [])}
    if {"previous", "base"} <= names and inputs.get("previous") and not inputs.get("base"):
        prev = db.get_run(str(inputs["previous"]))
        if not prev or prev.get("project_id") != (project or {}).get("id"):
            raise ValueError("previous must be a run of the same project")
        if prev.get("branch"):  # a previous run that changed nothing left no branch: start as usual
            inputs["base"] = prev["branch"]
    return inputs


class Runner:
    def __init__(self, db: DB, bus: EventBus, skills: SkillRegistry):
        self.db = db
        self.bus = bus
        self.skills = skills
        self.tasks: dict[str, asyncio.Task] = {}
        self.approvals: dict[tuple[str, str], asyncio.Future] = {}
        self.listeners: list[Any] = []  # async callables(run id, status), started when a run ends
        self._after: set[asyncio.Task] = set()
        self.stopping = False  # the server is stopping: cancelled runs are interrupted, not stopped by a human
        n = int(limits_config().get("global", {}).get("max_concurrent_runs", 2))
        self.slots = asyncio.Semaphore(max(1, n))

    def knowledge_dir(self, project: dict | None) -> Path:
        name = f"{slug(project['name'])}-{project['id'][:6]}" if project else "_global"
        return DATA_DIR / "knowledge" / name

    @staticmethod
    def _check_connections(pipeline: dict, inputs: dict[str, Any]) -> None:
        """A real run needs every connection it explores to be complete: say which fields are missing."""
        from . import connections as CN
        ids: list[str] = []
        for spec in pipeline.get("inputs", []):
            v = inputs.get(spec["name"])
            if spec.get("type") == "connection" and v:
                ids.append(v)
            elif spec.get("type") == "connections" and v:
                ids += list(v)
        problems = []
        for cid in ids:
            c = CN.get(cid)
            r = CN.readiness(c) if c else {"ok": False, "items": [{"label": "connessione inesistente", "ok": False}]}
            if not r["ok"]:
                problems.append(f"{cid}: manca " + ", ".join(i["label"] for i in r["items"] if not i["ok"]))
        if problems:
            raise ValueError("connessione incompleta (Impostazioni → Connessioni) — " + "; ".join(problems))

    async def resume(self, rid: str, limit_overrides: dict[str, Any] | None = None) -> str:
        """A new run of the same pipeline, inputs and commit that reuses every step the old run completed."""
        old = self.db.get_run(rid)
        if not old:
            raise ValueError("no such run")
        if old["status"] in ("queued", "running", "waiting"):
            raise ValueError("il run è ancora in corso")
        pipeline = load_pipeline(old["pipeline"])
        if pipeline.get("workspace") == "write" and not (old["status"] == "interrupted" and old.get("branch")):
            raise ValueError("i run che modificano il codice si riprendono solo se interrotti da un riavvio "
                             "(il lavoro sta nel loro branch): avvia un nuovo run")
        if old.get("resumed_by"):
            raise ValueError(f"già ripreso dal run {old['resumed_by']}")
        def _obj(v: Any) -> dict:
            return v if isinstance(v, dict) else json.loads(v or "{}")
        old_limits = _obj(old.get("limits"))
        keep = {k: v for k, v in old_limits.items() if k in RUN_LIMIT_KEYS}
        return await self.start(old["project_id"], old["pipeline"], _obj(old.get("inputs")),
                                {**keep, **(limit_overrides or {})}, bool(old_limits.get("mock")),
                                resume_from=rid)

    async def _ahead(self, rid: str, project: dict | None) -> int:
        """Commits the run's branch has over its base (0 when the branch was dropped: nothing to keep)."""
        run = self.db.get_run(rid) or {}
        if not project or not run.get("branch") or not run.get("base_commit"):
            return 0
        out = await workspace.git("rev-list", "--count", f"{run['base_commit']}..{run['branch']}",
                                  cwd=Path(project["path"]), check=False)
        return int(out.strip() or 0) if out.strip().isdigit() else 0

    async def _reattach(self, rid: str, old: dict, project: dict) -> dict[str, Any]:
        """A resumed write run continues on the interrupted run's branch, from its last checkpoint."""
        branch = old["branch"]
        repo = Path(project["path"])
        if old.get("workspace") and Path(old["workspace"]).exists():  # a crash left its worktree behind
            from .janitor import release_workspace
            await release_workspace(Path(old["workspace"]), str(repo), branch, "ripresa")
        w = await workspace.attach(rid, repo, branch)
        ck_file = DATA_DIR / "runs" / old["id"] / "checkpoint.json"
        try:
            ck = json.loads(ck_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ck = None
        note = await workspace.restore(w["ws"], ck, old["base_commit"])
        if ck:  # the checkpoint now belongs to this run: a second interruption resumes from it too
            await workspace.git("update-ref", workspace.CKPT_REF + rid, ck["sha"], cwd=w["ws"], check=False)
            (DATA_DIR / "runs" / rid).mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "runs" / rid / "checkpoint.json").write_text(json.dumps(ck), encoding="utf-8")
        await workspace.drop_checkpoint(repo, old["id"])
        self.db.update_run(old["id"], branch=None, resumed_by=rid)
        self.bus.publish(rid, "log", None, message=f"branch {branch} del run {old['id']}: {note}")
        return {**w, "base_commit": old["base_commit"]}

    async def resume_interrupted(self) -> list[str]:
        """At start: runs a stop or a crash of the server cut short (last day) start again by themselves,
        reusing their completed steps and, for write runs, their branch from the last checkpoint."""
        import os
        if os.environ.get("FACTORY_RESUME_ON_RESTART", "") == "0" or \
                not limits_config().get("global", {}).get("resume_on_restart", True):
            return []
        since = time.time() - 24 * 3600
        out = []
        for r in self.db.query("SELECT id FROM runs WHERE status='interrupted' AND resumed_by IS NULL AND error=? "
                               "AND finished_at>? ORDER BY created_at", (INTERRUPTED, since)):
            try:
                new = await self.resume(r["id"])
            except Exception as e:  # noqa: BLE001 - shown on the old run, the others go on
                self.bus.publish(r["id"], "warning", None, message=f"ripresa automatica non riuscita: {e}")
                continue
            if not (self.db.get_run(r["id"]) or {}).get("resumed_by"):
                self.db.update_run(r["id"], resumed_by=new)
            self.bus.publish(r["id"], "log", None, message=f"ripreso automaticamente dal run {new}")
            out.append(new)
        return out

    async def rerun(self, rid: str, limit_overrides: dict[str, Any] | None = None) -> str:
        """A new run of the same pipeline and inputs from scratch, on the project's current commit."""
        old = self.db.get_run(rid)
        if not old:
            raise ValueError("no such run")
        if old["status"] in ("queued", "running", "waiting"):
            raise ValueError("il run è ancora in corso")
        def _obj(v: Any) -> dict:
            return v if isinstance(v, dict) else json.loads(v or "{}")
        old_limits = _obj(old.get("limits"))
        keep = {k: v for k, v in old_limits.items() if k in RUN_LIMIT_KEYS}
        return await self.start(old["project_id"], old["pipeline"], _obj(old.get("inputs")),
                                {**keep, **(limit_overrides or {})}, bool(old_limits.get("mock")))

    async def start(self, project_id: str | None, pipeline_name: str, inputs: dict[str, Any],
                    limit_overrides: dict[str, Any] | None = None, simulate: bool = False,
                    resume_from: str | None = None, allow_extra_branch: bool = False) -> str:
        pipeline = load_pipeline(pipeline_name)
        project = self.db.get_project(project_id) if project_id else None
        if pipeline.get("needs_project", True) and not project:
            raise ValueError(f"pipeline {pipeline_name} needs a project")
        if not (allow_extra_branch or resume_from):
            from .branches import guard
            g = await guard(self.db, project, pipeline)
            if not g["ok"]:
                raise BranchLimit(g["message"])
        clean = validate_inputs(pipeline, follow_previous(self.db, pipeline, project, inputs or {}))
        from . import related
        projects = self.db.list_projects()
        for spec in pipeline.get("inputs", []):  # related sources: known projects, valid URLs, never itself
            if spec.get("type") == "projects" and clean.get(spec["name"]):
                clean[spec["name"]] = related.resolve(clean[spec["name"]], projects, project["id"] if project else None)
        overrides = {k: v for k, v in (limit_overrides or {}).items() if k != "mock"}
        if overrides.get("output_style") not in (None, "", *OUTPUT_STYLES):
            raise ValueError(f"output_style must be one of {', '.join(OUTPUT_STYLES)}")
        if overrides.get("approval_policy") not in (None, "", *APPROVAL_POLICIES):
            raise ValueError(f"approval_policy must be one of {', '.join(APPROVAL_POLICIES)}")
        limits = limits_for(pipeline_name, {**(pipeline.get("limits") or {}), **overrides})
        if simulate:
            limits["mock"] = True  # this run only: no provider calls, simulated cost
        # the run keeps a copy of the model template it started with (a resume too): editing, deleting or
        # switching templates in the panel later does not change the models of a run
        from .appsettings import clean_template
        from .config import PROD, active_template, template_problems, templates
        prof = str(limits.get("model_profile") or active_template())
        snap = limits.get("model_template") if resume_from else None
        if prof == PROD:
            snap = None
        elif not isinstance(snap, dict):
            if prof not in templates():
                raise ValueError(f"template modelli sconosciuto: {prof}")
            snap = templates()[prof]
        if snap is not None:
            snap = clean_template(snap)
        problems = [] if (simulate or mock_enabled()) else template_problems(snap if snap is not None else prof)
        if problems:
            raise ValueError("template modelli «" + prof + "»: " + "; ".join(problems))
        limits["model_profile"] = prof
        limits["model_template"] = snap
        if resume_from:
            limits["resume_from"] = resume_from
        if not (simulate or mock_enabled()):
            self._check_connections(pipeline, clean)
        rid = new_run_id()
        self.db.insert_run(rid, project["id"] if project else None, pipeline_name, clean, limits)
        self.bus.publish(rid, "run", None, status="queued", pipeline=pipeline_name)
        self.tasks[rid] = asyncio.create_task(self._execute(rid, project, pipeline, clean, limits))
        return rid

    async def _default_base(self, rid: str, project: dict) -> str:
        """Runs start from the project's default branch (not whatever is checked out), brought up to date from
        origin first when the project asks for it; a default branch behind origin is a warning."""
        from . import gitops
        from .branches import default_branch
        repo = Path(project["path"])
        default = await default_branch(repo)
        if str((project.get("settings") or {}).get("pull_before_run", "")).lower() == "true":
            try:
                url = await gitops._origin(repo)
                if url:
                    await gitops._fetch(repo, gitops._env(url))
                    r = await gitops._ff_default(repo, default)
                    self.bus.publish(rid, "log", None, message=f"{default} aggiornato da origin: "
                                     + (f"{r['commits']} commit nuovi" if r.get("updated") else "già al passo"))
            except Exception as e:  # the run goes on from the local branch; the reason is shown
                self.bus.publish(rid, "warning", None, message=f"aggiornamento di {default} da origin non riuscito: {e}")
        st = await gitops.status(project)
        for note in st.get("notes", []):
            if "indietro" in note or "attivo" in note:
                self.bus.publish(rid, "warning", None, message=note)
        return default

    async def _preflight(self, ctx: RunContext, pipeline: dict) -> None:
        """Before any model call: the sandbox images of a pipeline that runs commands are prepared (cached,
        so usually instant). A failure stops the run here, at no cost, rather than after an agent has worked."""
        from . import localsrv, sandbox
        if not (ctx.limits.get("mock") or mock_enabled()):
            try:  # a local model server answers only for the model it has loaded
                await localsrv.ensure_loaded(ctx.limits.get("model_template") or ctx.limits.get("model_profile"),
                                             lambda m: self.bus.publish(ctx.run_id, "log", None, message=m[:300]))
            except RuntimeError as e:
                raise EnvUnavailable(str(e))
        if not ctx.ws or not pipeline_uses(pipeline).get("sandbox"):
            return
        st = (ctx.project or {}).get("settings", {})
        names = [None] + [c["name"] for c in st.get("components") or [] if c.get("name")]
        for name in names:
            cfg = ctx.sandbox_cfg(name)
            if cfg.get("mode", "docker") != "docker" or not cfg.get("image"):
                continue
            if not sandbox.docker_available():
                raise EnvUnavailable("docker not found on this machine")
            label = name or "principale"
            self.bus.publish(ctx.run_id, "log", None, message=f"controllo ambiente: {label} ({cfg['image']})")
            _, err = await sandbox.prepared_image(
                ctx.ws, cfg, lambda m: self.bus.publish(ctx.run_id, "log", None, message=m[:300]), announce_ready=False)
            if err:
                raise EnvUnavailable(f"{label}: preparazione della sandbox non riuscita: {err[-1500:]}")

    async def _execute(self, rid: str, project: dict | None, pipeline: dict, inputs: dict, limits: dict) -> None:
        from . import related
        from .config import PROD, RUN_PROFILE, RUN_TEMPLATE
        # this task's context only: other runs keep theirs. Produzione is read live from models.yaml.
        RUN_PROFILE.set(limits.get("model_profile") or PROD)
        RUN_TEMPLATE.set(limits.get("model_template"))
        run_dir = DATA_DIR / "runs" / rid
        run_dir.mkdir(parents=True, exist_ok=True)
        kdir = self.knowledge_dir(project)
        kdir.mkdir(parents=True, exist_ok=True)
        ctx = RunContext(run_id=rid, project=project, pipeline=pipeline, inputs=inputs, limits=limits,
                         db=self.db, bus=self.bus, skills=self.skills, runner=self, run_dir=run_dir, kdir=kdir)
        ctx.budget = RunBudget(rid, ctx.project_id, limits, self.db, self.bus,
                               ask_human=lambda sid, msg: self.ask_human(rid, sid, msg))
        ctx.llm = LLM(ctx)
        old = self.db.get_run(limits["resume_from"]) if limits.get("resume_from") else None
        if old:
            ctx.resume_dir = DATA_DIR / "runs" / old["id"]
        status, error, outcome = "done", None, "done"
        w: dict[str, Any] | None = None
        try:
            async with self.slots:
                self.db.update_run(rid, status="running", started_at=time.time())
                self.bus.publish(rid, "run", None, status="running")
                mode = pipeline.get("workspace", "read")
                if project and mode in ("read", "write"):
                    ref = inputs.get(pipeline.get("ref_input", "")) if pipeline.get("ref_input") else None
                    ref = str(ref).strip() if ref else None
                    if ref and (ref.startswith("-") or not re.match(r"^[A-Za-z0-9._/@^~-]{1,200}$", ref)):
                        raise StepFailed(f"branch o commit di partenza non valido: {ref[:80]}")
                    if old and old.get("base_commit"):
                        ref = old["base_commit"]  # same code as the interrupted run, so its steps still apply
                        self.bus.publish(rid, "log", None, message=f"ripresa del run {old['id']}: i passi già "
                                         "completati vengono riusati senza nuove chiamate")
                    elif not ref and await workspace.is_git_repo(Path(project["path"])):
                        ref = await self._default_base(rid, project)
                    if old and mode == "write" and old.get("branch"):
                        w = await self._reattach(rid, old, project)
                    else:
                        w = await workspace.create(rid, Path(project["path"]), mode, ref or None)
                    ctx.ws, ctx.base_commit, ctx.branch = w["ws"], w["base_commit"], w["branch"]
                    self.db.update_run(rid, workspace=str(w["ws"]), branch=w["branch"], base_commit=w["base_commit"])
                    for msg in w["warnings"]:
                        self.bus.publish(rid, "warning", None, message=msg)
                    self.bus.publish(rid, "log", None, message=f"workspace {w['ws']} at {w['base_commit'][:10]}"
                                     + (f", branch {w['branch']}" if w["branch"] else ""))
                specs = related.specs_for(inputs, pipeline, project)
                if specs:
                    ctx.related = await related.prepare(
                        rid, specs, self.db, self,
                        log=lambda m: self.bus.publish(rid, "log", None, message=m),
                        warn=lambda m: self.bus.publish(rid, "warning", None, message=m),
                        mock=bool(limits.get("mock")) or mock_enabled())
                await self._preflight(ctx, pipeline)
                await Engine(ctx).run()
        except asyncio.CancelledError:
            status, error = ("interrupted", INTERRUPTED) if self.stopping else ("cancelled", "stopped by a human")
            outcome = status
        except BudgetExceeded as e:
            status, error, outcome = "budget_exceeded", str(e), "budget"
        except EnvUnavailable as e:
            status, error, outcome = "failed", f"ambiente non disponibile: {e}", "blocked_env"
            self.bus.publish(rid, "env_unavailable", None, message=str(e)[-1500:])
        except StepFailed as e:
            status, error = "failed", str(e)
            outcome = "rejected" if _caused_by(e, Rejected) else "failed"
        except Exception as e:  # unexpected engine error
            status, error, outcome = "failed", f"{type(e).__name__}: {e}", "failed"
        finally:
            if ctx.related:
                try:
                    await asyncio.shield(related.release(ctx.related))
                except Exception as e:  # noqa: BLE001 - the janitor removes what is left
                    self.bus.publish(rid, "warning", None, message=f"pulizia dei riferimenti: {e}")
            if w:
                # the worktree is not needed after the run: the branch (if any) keeps the work, including
                # what a stopped run had not committed yet
                from .janitor import release_workspace
                try:
                    sha = await asyncio.shield(release_workspace(w["ws"], w.get("source"), w.get("branch"), status))
                    if w.get("source") and status != "interrupted":
                        await asyncio.shield(workspace.drop_checkpoint(Path(w["source"]), rid))
                    if status == "interrupted":
                        pass  # the branch and its checkpoint stay for the resume, even with nothing on them yet
                    elif sha:
                        self.bus.publish(rid, "log", None, message=f"lavoro non concluso salvato sul branch "
                                         f"{w['branch']} (commit {sha[:10]})")
                    elif w.get("source") and w.get("branch") and ctx.drop_branch:
                        await workspace.git("branch", "-D", w["branch"], cwd=Path(w["source"]), check=False)
                        self.db.update_run(rid, branch=None)
                    elif w.get("source") and w.get("branch"):
                        # nothing of its own on the branch: it would only add to the list
                        from .branches import drop_if_empty
                        if await asyncio.shield(drop_if_empty(Path(w["source"]), w["branch"], w.get("base_commit"))):
                            self.db.update_run(rid, branch=None)
                            self.bus.publish(rid, "log", None, message=f"branch {w['branch']} rimosso: nessun "
                                             "commit da conservare")
                except Exception as e:  # cleanup must not hide the run's own outcome
                    self.bus.publish(rid, "warning", None, message=f"workspace cleanup: {e}")
            for key in [k for k in self.approvals if k[0] == rid]:
                fut = self.approvals.pop(key)
                if not fut.done():
                    fut.cancel()
            # a stopped run's waiting decisions and questions are no longer answerable
            for a in self.db.approvals(rid):
                if a["status"] == "pending":
                    self.db.decide_approval(rid, a["step_id"], "expired", None)
                    self.bus.publish(rid, "questions" if a["kind"] == "questions" else "approval", a["step_id"],
                                     status="expired")
            result_name = pipeline.get("result")
            summary = {"result": result_name, "artifacts": sorted(ctx.artifacts.keys()),
                       "spent": round(ctx.budget.spent, 5), "web": dict(ctx.web_used)}
            if status == "done" and pipeline.get("workspace") == "write":
                outcome = "changed" if await self._ahead(rid, project) else "no_change"
            if status == "done" and ctx.outcome:
                outcome = ctx.outcome
            self.db.update_run(rid, status=status, error=error, finished_at=time.time(),
                               summary=json.dumps(summary), outcome=outcome)
            self.bus.publish(rid, "run", None, status=status, error=error, outcome=outcome,
                             spent=round(ctx.budget.spent, 5))
            self.tasks.pop(rid, None)
            for fn in self.listeners:  # follow-ups (PR, detected commands): never part of the run itself
                t = asyncio.get_running_loop().create_task(self._listen(fn, rid, status))
                self._after.add(t)
                t.add_done_callback(self._after.discard)

    async def _listen(self, fn: Any, rid: str, status: str) -> None:
        try:
            await fn(rid, status)
        except Exception as e:  # a follow-up failure is reported, the run's outcome stands
            self.bus.publish(rid, "warning", None, message=f"dopo il run: {e}")

    async def ask_human(self, rid: str, sid: str, message: str) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.approvals[(rid, sid)] = fut
        self.db.add_approval(rid, sid, message)
        self.db.update_run(rid, status="waiting")
        self.bus.publish(rid, "approval", sid, status="pending", message=message)
        try:
            return await fut
        finally:
            self.approvals.pop((rid, sid), None)
            if self.db.get_run(rid)["status"] == "waiting" and not any(k[0] == rid for k in self.approvals):
                self.db.update_run(rid, status="running")
                self.bus.publish(rid, "run", None, status="running")

    async def ask_questions(self, rid: str, sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Pause the run on a round of questions until a human answers them (panel or Telegram)."""
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.approvals[(rid, sid)] = fut
        n = len(payload.get("questions") or [])
        message = f"{n} domand{'a' if n == 1 else 'e'} (turno {payload.get('round', 1)})"
        self.db.add_approval(rid, sid, message, kind="questions", payload=payload)
        self.db.update_run(rid, status="waiting")
        self.bus.publish(rid, "questions", sid, status="pending", message=message, round=payload.get("round"),
                         count=n)
        try:
            return await fut
        finally:
            self.approvals.pop((rid, sid), None)
            if self.db.get_run(rid)["status"] == "waiting" and not any(k[0] == rid for k in self.approvals):
                self.db.update_run(rid, status="running")
                self.bus.publish(rid, "run", None, status="running")

    def answer(self, rid: str, sid: str, answers: dict[str, Any], stop: bool = False,
               note: str | None = None, via: str = "pannello") -> bool:
        """Answers to a pending round of questions. A question left out, or answered with
        {"delegated": true}, takes its recommended option and is recorded as an assumption."""
        fut = self.approvals.get((rid, sid))
        row = next((a for a in self.db.approvals(rid) if a["step_id"] == sid and a["kind"] == "questions"), None)
        if not fut or fut.done() or not row or row["status"] != "pending":
            return False
        clean: dict[str, Any] = {}
        for q in (row["payload"] or {}).get("questions") or []:
            a = answers.get(q["id"])
            a = a if isinstance(a, dict) else {"value": a} if a not in (None, "", []) else {"delegated": True}
            value = a.get("value")
            if a.get("delegated") or value in (None, "", []):
                clean[q["id"]] = {"value": q.get("recommended") or "", "delegated": True}
            else:
                if isinstance(value, list):
                    value = [str(v)[:2000] for v in value][:20]
                elif not isinstance(value, (int, float)):
                    value = str(value)[:4000]
                clean[q["id"]] = {"value": value, "delegated": False}
        result = {"answers": clean, "stop": bool(stop), "note": (note or "")[:2000] or None, "via": via,
                  "at": time.time()}
        self.db.decide_approval(rid, sid, "answered", note, answer=result)
        self.bus.publish(rid, "questions", sid, status="answered", stop=bool(stop), via=via)
        fut.set_result(result)
        return True

    def decide(self, rid: str, sid: str, decision: str, note: str | None = None) -> bool:
        fut = self.approvals.get((rid, sid))
        row = next((a for a in self.db.approvals(rid) if a["step_id"] == sid), None)
        if not fut or fut.done() or (row and row.get("kind") == "questions"):
            return False
        self.db.decide_approval(rid, sid, "approved" if decision == "approve" else "rejected", note)
        self.bus.publish(rid, "approval", sid, status=decision, note=note)
        fut.set_result({"decision": decision, "note": note, "at": time.time()})
        return True

    def cancel(self, rid: str) -> bool:
        t = self.tasks.get(rid)
        if not t:
            return False
        t.cancel()
        return True

    def active(self) -> list[str]:
        return list(self.tasks.keys())
