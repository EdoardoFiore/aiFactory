"""HTTP API + SSE + static UI."""
from __future__ import annotations

import asyncio
import json
import re
import os
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import appsettings as AS
from . import github as GH
from .assistant import Assistant
from .jobs import Jobs
from . import config as C
from . import connections as CN
from . import llm as L
from . import projects as P
from .budget import start_of_day, start_of_month
from .db import DB
from .events import EventBus
from .notify import Messenger
from .pipeline import list_pipelines, load_pipeline
from .runner import BranchLimit, Runner
from .sandbox import docker_available
from .skills import SkillRegistry


class State:
    db: DB
    bus: EventBus
    runner: Runner
    skills: SkillRegistry
    messenger: Messenger
    assistant: Assistant
    jobs: Jobs


S = State()


@asynccontextmanager
async def lifespan(app: FastAPI):
    from . import procs as _procs
    _procs.acquire_server_lock()  # before anything touches containers or worktrees
    S.db = DB(C.DATA_DIR / "factory.db")
    S.db.mark_interrupted()
    S.bus = EventBus(S.db)
    S.skills = SkillRegistry()
    S.runner = Runner(S.db, S.bus, S.skills)
    AS.apply_secrets()
    S.jobs = Jobs(S.db, S.bus)
    S.assistant = Assistant(S.db, S.runner, S.jobs)
    from .followups import Followups

    async def _prepare(pid: str) -> dict:
        try:
            return await project_prepare(pid)
        except HTTPException as e:
            raise ValueError(str(e.detail))
    from .preview import Previews
    S.followups = Followups(S.db, S.bus, S.jobs, _prepare)
    S.followups.previews = S.previews = Previews(S.db, S.bus, S.jobs)
    S.runner.listeners.append(S.followups.after_run)
    from . import ci as _ci
    _ci.CONTEXT.update(db=S.db, bus=S.bus, jobs=S.jobs, runner=S.runner)
    S.assistant.followups = S.followups
    from .plans import Plans
    S.plans = Plans(S.db, S.bus, S.runner, S.jobs)
    S.plans.followups, S.plans.assistant, S.assistant.plans = S.followups, S.assistant, S.plans
    S.messenger = Messenger(S.db, S.bus, S.runner)
    S.messenger.plans = S.plans
    S.messenger.followups = S.followups
    S.messenger.attach_assistant(S.assistant)
    await S.messenger.start()
    S.plans.start()
    from .overseer import Overseer
    S.overseer = Overseer(S.db, S.bus)
    S.overseer.runner, S.overseer.jobs, S.overseer.start_clone = S.runner, S.jobs, start_clone_job
    S.messenger.attach_overseer(S.overseer)
    from . import janitor, procs
    S.janitor_report = None

    async def sweep_forever() -> None:
        # first pass right away: a crash or a kill of the previous server leaves things behind
        first = True
        while True:
            try:
                S.janitor_report = await janitor.sweep(S.db, _active_runs, _active_jobs)
                if any(S.janitor_report[k] for k in ("containers", "workspaces")) or S.janitor_report["freed_bytes"]:
                    S.bus.publish(None, "maintenance", None, message=janitor.summary(S.janitor_report))
            except Exception as e:  # never take the server down for housekeeping
                S.bus.publish(None, "warning", None, message=f"manutenzione: {e}")
            if first:  # leftovers gone (worktrees of the runs cut short): those runs can start again
                first = False
                try:
                    for rid in await S.runner.resume_interrupted():
                        S.bus.publish(None, "log", None, message=f"run ripreso dopo il riavvio: {rid}")
                except Exception as e:  # noqa: BLE001
                    S.bus.publish(None, "warning", None, message=f"ripresa dei run interrotti: {e}")
            await asyncio.sleep(6 * 3600)
    sweeper = asyncio.create_task(sweep_forever())

    async def idle_boxes_forever() -> None:
        while True:
            await asyncio.sleep(300)
            try:
                for cid in await S.overseer.reap_idle_boxes():
                    S.bus.publish(None, "maintenance", None, message=f"dev box della chat {cid} spenta: inattiva")
            except Exception as e:  # noqa: BLE001
                S.bus.publish(None, "warning", None, message=f"spegnimento dev box inattive: {e}")
    idler = asyncio.create_task(idle_boxes_forever())

    async def github_token_forever() -> None:
        from . import ghapp
        while True:
            try:
                await ghapp.refresh()
            except Exception as e:  # noqa: BLE001
                S.bus.publish(None, "warning", None, message=f"rinnovo del token GitHub: {e}")
            await asyncio.sleep(300)
    ghtok = asyncio.create_task(github_token_forever())

    async def schedules_forever() -> None:
        from . import schedules as SC
        await asyncio.sleep(20)  # interrupted runs resume first
        while True:
            try:
                await SC.tick(S.runner, S.bus)
            except Exception as e:  # noqa: BLE001
                S.bus.publish(None, "warning", None, message=f"run programmati: {e}")
            await asyncio.sleep(60)
    scheduler = asyncio.create_task(schedules_forever())
    yield
    sweeper.cancel()
    idler.cancel()
    scheduler.cancel()
    ghtok.cancel()
    await asyncio.gather(sweeper, idler, scheduler, ghtok, return_exceptions=True)
    # stop runs and jobs, then wait for their own cleanup (containers, worktrees, wip commits)
    tasks = [t for t in S.runner.tasks.values() if not t.done()]
    S.runner.stopping = True  # their status: interrupted, resumed at the next start
    for rid in S.runner.active():
        S.runner.cancel(rid)
    await S.plans.stop()
    await S.jobs.shutdown()
    if tasks:
        await asyncio.wait(tasks, timeout=20)
    await procs.stop_all()
    await S.messenger.stop()
    procs.release_server_lock()


app = FastAPI(title="aiFactory", lifespan=lifespan)
TOKEN = os.environ.get("FACTORY_TOKEN")


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
EXTRA_HOSTS = {h.strip().lower() for h in os.environ.get("FACTORY_ALLOWED_HOSTS", "").split(",") if h.strip()}


def _host_ok(host: str) -> bool:
    host = host.lower()
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name in LOCAL_HOSTS or host in EXTRA_HOSTS or name in EXTRA_HOSTS


def _cross_site(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site", "").lower()  # set by the browser, pages cannot forge it
    if site in ("cross-site", "same-site"):
        return True
    if site in ("same-origin", "none"):  # the panel itself (also through the Vite dev proxy), or typed/curl
        return False
    origin = request.headers.get("origin", "")
    if not origin or origin == "null":
        return origin == "null"
    from urllib.parse import urlsplit
    o = urlsplit(origin)
    return (o.netloc or "").lower() != request.headers.get("host", "").lower()


@app.middleware("http")
async def auth(request: Request, call_next):
    # Without a token the server trusts local requests only. The Host check stops DNS rebinding,
    # where a web page on another domain resolves its name to 127.0.0.1 to read this API.
    if not TOKEN and not _host_ok(request.headers.get("host", "")):
        return JSONResponse({"detail": "host not allowed"}, status_code=421)
    # A page on another site can still send requests here (a form, fetch with no-cors): browsers mark
    # them with Origin and Sec-Fetch-Site. Only the panel itself may change anything.
    if request.method not in ("GET", "HEAD", "OPTIONS") and _cross_site(request):
        return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
    # The OAuth callbacks are browser redirects from the identity provider: they cannot carry the token,
    # and the single-use random state they must present authenticates them instead.
    if TOKEN and request.url.path.startswith("/api/") and request.url.path not in ("/api/oauth/callback",
                                                                                   "/api/github/app/callback"):
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip() \
            or request.query_params.get("token", "")
        if not secrets.compare_digest(given, TOKEN):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


# -- models -------------------------------------------------------------------------

class ProjectIn(BaseModel):
    name: str
    path: str
    settings: dict[str, Any] = {}


class SettingsIn(BaseModel):
    settings: dict[str, Any]


class RunIn(BaseModel):
    project_id: str | None = None
    pipeline: str
    inputs: dict[str, Any] = {}
    limits: dict[str, Any] = {}
    simulate: bool = False
    allow_extra_branch: bool = False  # start even with the project's open-branch limit reached


class DecisionIn(BaseModel):
    step_id: str
    decision: str  # approve | reject
    note: str | None = None


class AnswerIn(BaseModel):
    step_id: str
    answers: dict[str, Any] = {}
    stop: bool = False
    note: str | None = None


class YamlIn(BaseModel):
    yaml: str


# -- state --------------------------------------------------------------------------

def _decisions_count() -> int:
    from . import decisions
    try:
        return len(decisions.pending(S.db, getattr(S, "plans", None), getattr(S, "assistant", None)))
    except Exception:  # noqa: BLE001 - the state answer never fails for this
        return 0


@app.get("/api/state")
def state() -> dict:
    g = C.limits_config().get("global", {})
    return {
        "spend_today": round(S.db.spend_since(start_of_day()), 4),
        "spend_month": round(S.db.spend_since(start_of_month()), 4),
        "daily_usd": g.get("daily_usd"), "monthly_usd": g.get("monthly_usd"),
        "active_runs": S.runner.active(), "active_jobs": S.jobs.active_count(), "mock": C.mock_enabled(), "keys": C.provider_keys(),
        "model_profile": C.active_template(),
        "model_profile_label": (C.templates().get(C.active_template()) or {}).get("label", ""),
        "local_models": sorted(C.endpoints()),
        "docker": docker_available(), "node": shutil.which("node") is not None,
        "skills": len(S.skills.skills), "usage_today": S.db.usage_by_model(start_of_day()),
        "mock_forced": C.mock_forced(), "spark": _spark(30), "decisions": _decisions_count(),
        "messaging": {"telegram": S.messenger.status()["telegram"]["running"],
                      "discord": bool(AS.load_prefs()["discord"]["enabled"] and os.environ.get("DISCORD_WEBHOOK_URL"))},
    }


def _spark(minutes: int) -> list[int]:
    """LLM calls per minute over the last N minutes, oldest first."""
    now = time.time()
    start = now - minutes * 60
    out = [0] * minutes
    for r in S.db.query("SELECT ts FROM usage WHERE ts>=?", (start,)):
        i = min(minutes - 1, int((r["ts"] - start) // 60))
        out[i] += 1
    return out


# -- projects -----------------------------------------------------------------------

@app.get("/api/projects")
def projects() -> list[dict]:
    return S.db.list_projects()


@app.post("/api/projects")
def add_project(p: ProjectIn) -> dict:
    try:
        return P.register(S.db, p.name, p.path, p.settings)
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects/{pid}/settings")
def project_settings(pid: str, body: SettingsIn) -> dict:
    if not S.db.get_project(pid):
        raise HTTPException(404, "no such project")
    try:
        S.db.update_project_settings(pid, P.clean_settings(body.settings))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return S.db.get_project(pid)


@app.post("/api/projects/{pid}/detect/ai")
async def project_detect_ai(pid: str) -> dict:
    """The rules found no test command: a small model reads build files, CI, docs and proposes settings.
    A tracked job; the proposal is its result (never saved by itself)."""
    from . import detect_ai
    from .detect import detect
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    if any(j["kind"] == "detect" for j in S.jobs.list(5, pid, active=True)):
        raise HTTPException(409, "la rilevazione con AI è già in corso per questo progetto")
    if not C.mock_enabled():
        keys = C.provider_keys()
        rc = C.role_config(detect_ai.ROLE)
        models = [rc["model"], *(rc.get("fallback") or [])]
        if not any(keys.get(C.route_model(m).split("/")[0]) for m in models):
            raise HTTPException(400, "nessuna chiave API per il modello della rilevazione: aggiungila in "
                                     "Impostazioni → Chiavi API")

    async def work(job: Any) -> dict:
        static = await asyncio.to_thread(detect, proj["path"])
        out = await detect_ai.ask(S.db, proj, static, job)
        n = len([k for k in out["suggestions"] if k != "components"]) + len(out["suggestions"].get("components") or [])
        job.step(f"{n} valori proposti · confidenza {out['confidence']} · "
                 + ("dalla cache" if out.get("cached") else f"${out['cost_usd']:.4f}"))
        return out

    return S.jobs.start("detect", f"Rileva con AI · {proj['name']}", work, project_id=pid)


@app.get("/api/projects/{pid}/detect")
def project_detect(pid: str) -> dict:
    """Suggested settings read from the repository (CI workflows and manifests), with their evidence."""
    from .detect import detect
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    return detect(proj["path"])


@app.post("/api/projects/{pid}/prepare")
async def project_prepare(pid: str) -> dict:
    """Prepare the sandbox images and run every configured command once without network: the project's
    baseline (what works before any run), shown here and used by the runs' gates."""
    from . import envcheck, sandbox
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    st = proj["settings"]
    if not st.get("sandbox_image") and not st.get("components"):
        raise HTTPException(400, "imposta prima l'immagine sandbox")
    if not sandbox.docker_available():
        raise HTTPException(409, "docker non trovato su questo computer")
    if S.jobs.list(5, pid, active=True):
        raise HTTPException(409, "c'è già un'attività in corso per questo progetto (vedi Monitor → Attività)")

    async def work(job: Any) -> dict:
        from . import workspace
        w = None
        try:
            # a detached worktree of the default branch: the repository itself is never written
            job.step("copia di lavoro separata del repository")
            w = await workspace.create(f"prepare-{job.id}", Path(proj["path"]), "read")

            def say(m: str) -> None:
                (job.step if m.startswith("▸ ") else job.log)(m.removeprefix("▸ "))
            base = await envcheck.verify(w["ws"], st, say)
            base = envcheck.save_baseline(pid, base, w["base_commit"])
            job.step("baseline: " + envcheck.summary(base))
            res: dict[str, Any] = {"baseline": base}
            bad = [(t["name"] or "principale", r) for t in base.get("targets", []) for r in t["results"] if not r["ok"]]
            bad += [(t["name"] or "principale", {"gate": "preparazione", "kind": "prepare"})
                    for t in base.get("targets", []) if not t["prepared"]["ok"] and not t["results"]]
            if bad or base.get("error"):
                res["_failed"] = base.get("error") or "; ".join(f"{n}: {r['gate']} {KIND_IT.get(r['kind'], r['kind'])}"
                                                               for n, r in bad)
            return res
        finally:
            if w:
                await workspace.remove(w["ws"], w["source"])

    return S.jobs.start("prepare", f"Prepara sandbox · {proj['name']}", work, project_id=pid)


@app.post("/api/projects/{pid}/repair")
async def project_repair(pid: str) -> dict:
    """The baseline shows a broken environment: a small model proposes fixes, each tried in the sandbox
    (at most 3 attempts, $0.10). A tracked job; the working settings are its result, never saved by itself."""
    from . import detect_ai, envcheck, sandbox
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    base = envcheck.load_baseline(pid)
    if not base:
        raise HTTPException(400, "prima prepara la sandbox: la riparazione parte dai suoi errori")
    if not detect_ai.env_failures(base):
        raise HTTPException(400, "la preparazione non ha errori d'ambiente da riparare")
    if not sandbox.docker_available():
        raise HTTPException(409, "docker non trovato su questo computer")
    if S.jobs.list(5, pid, active=True):
        raise HTTPException(409, "c'è già un'attività in corso per questo progetto (vedi Monitor → Attività)")
    if not C.mock_enabled():
        keys = C.provider_keys()
        rc = C.role_config(detect_ai.ROLE)
        if not any(keys.get(C.route_model(m).split("/")[0]) for m in [rc["model"], *(rc.get("fallback") or [])]):
            raise HTTPException(400, "nessuna chiave API per il modello della riparazione: aggiungila in "
                                     "Impostazioni → Chiavi API")

    async def work(job: Any) -> dict:
        from . import workspace
        w = await workspace.create(f"repair-{job.id}", Path(proj["path"]), "read")
        try:
            out = await detect_ai.repair(S.db, proj, base, w["ws"], job)
        finally:
            await workspace.remove(w["ws"], w["source"])
        job.step(("riparato" if out["ok"] else "non riparato") + f" · ${out.get('cost_usd', 0):.4f}")
        if out["ok"] and out.get("baseline"):
            out.pop("baseline")
        return out

    return S.jobs.start("repair", f"Ripara ambiente · {proj['name']}", work, project_id=pid)


KIND_IT = {"prepare": "preparazione non riuscita", "network": "richiede la rete", "missing": "programma mancante",
           "timeout": "tempo scaduto", "fail": "fallito"}


@app.get("/api/projects/{pid}/baseline")
def project_baseline(pid: str) -> dict:
    from . import envcheck
    return envcheck.load_baseline(pid) or {}


def _active_runs() -> set[str]:
    return set(S.runner.active())


def _active_jobs() -> set[str]:
    return S.jobs.active_ids()


class ScheduleIn(BaseModel):
    project_id: str = ""
    pipeline: str = ""
    inputs: dict = {}
    label: str = ""
    at: str = "03:00"
    days: list[int] = []
    max_usd: float = 2
    batch: bool = True
    enabled: bool = True


@app.get("/api/schedules")
def schedules_list() -> dict:
    from . import schedules as SC
    now = time.time()
    return {"schedules": [SC.view(e, now) for e in SC.load()], "pipelines": SC.allowed()}


@app.post("/api/schedules")
def schedules_create(body: ScheduleIn) -> dict:
    from . import schedules as SC
    try:
        return SC.view(SC.create(S.db, body.model_dump()))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/schedules/{sid}")
def schedules_update(sid: str, body: dict) -> dict:
    from . import schedules as SC
    try:
        return SC.view(SC.update(S.db, sid, body))
    except KeyError:
        raise HTTPException(404, "no such schedule")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/schedules/{sid}")
def schedules_delete(sid: str) -> dict:
    from . import schedules as SC
    SC.delete(sid)
    return {"ok": True}


@app.post("/api/schedules/{sid}/run")
async def schedules_run_now(sid: str) -> dict:
    """Start the schedule's run now (it counts as its latest run: the next one follows the schedule)."""
    from . import schedules as SC
    e = next((x for x in SC.load() if x["id"] == sid), None)
    if not e:
        raise HTTPException(404, "no such schedule")
    try:
        return {"run": await SC.start_one(S.runner, S.bus, e, "avviato a mano")}
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(400, str(ex))


class EvalIn(BaseModel):
    scenarios: list[str] = []
    simulate: bool = True
    template: str = ""


@app.get("/api/evals")
def evals_list() -> dict:
    """The eval suite (scenarios, the most a real run spends) and the latest runs."""
    from . import evals as E
    st = E.suite()
    return {"scenarios": [{k: s[k] for k in ("id", "app", "target", "budget", "minutes", "expect", "request")}
                          for s in st["scenarios"]], "estimate_usd": E.estimate(), "runs": E.results()}


@app.get("/api/evals/{rid}")
def evals_get(rid: str) -> dict:
    from . import evals as E
    try:
        return E.result(rid)
    except (OSError, ValueError):
        raise HTTPException(404, "no such eval run")


@app.post("/api/evals")
async def evals_start(body: EvalIn) -> dict:
    """Start the suite (or the chosen scenarios) as a job: simulated by default; a real run spends up to the sum
    of the scenarios' budgets, within the factory's daily cap."""
    from . import evals as E
    if any(j.get("kind") == "eval" for j in S.jobs.list(active=True)):
        raise HTTPException(409, "un'eval è già in corso")
    try:
        return E.start(S.overseer, S.db, S.runner, S.jobs, body.scenarios or None, body.simulate, body.template)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/maintenance")
async def maintenance_report() -> dict:
    """What a cleanup would remove now (nothing is touched), plus the last automatic sweep."""
    from . import janitor
    r = await janitor.sweep(S.db, _active_runs, _active_jobs, dry=True, image_grace_s=0)
    return {"preview": r, "summary": janitor.summary(r), "last": S.janitor_report}


@app.post("/api/maintenance/cleanup")
async def maintenance_cleanup() -> dict:
    from . import janitor
    # on demand: superseded images go now, without the grace period of the automatic sweep
    r = await janitor.sweep(S.db, _active_runs, _active_jobs, image_grace_s=0)
    S.janitor_report = r
    S.bus.publish(None, "maintenance", None, message=janitor.summary(r))
    return {"report": r, "summary": janitor.summary(r)}


@app.post("/api/demo")
async def demo_project() -> dict:
    """Create (once) a small sample repository and register it, to try the pipelines in simulation."""
    from .demo import create_demo_repo
    path = await create_demo_repo(C.DATA_DIR / "demo" / "shop-api")
    existing = S.db.project_by_path(str(path))
    if existing:
        return existing
    pid = secrets.token_hex(6)
    S.db.add_project(pid, "demo-shop", str(path), {"notes": "Progetto demo creato dal tour guidato."})
    return S.db.get_project(pid)


@app.delete("/api/projects/{pid}")
async def delete_project(pid: str, purge: bool = False) -> dict:
    """Remove the project from the list (its repository and knowledge stay), or with purge everything the
    factory made for it (projects.purge)."""
    if purge:
        try:
            return {"ok": True, **await P.purge(S.db, S.overseer, _active_runs(), _active_jobs(), pid)}
        except KeyError:
            raise HTTPException(404, "no such project")
        except RuntimeError as e:
            raise HTTPException(409, str(e))
    S.db.delete_project(pid)
    from . import projectdata, schedules
    projectdata.drop(pid)
    schedules.drop_project(pid)
    return {"ok": True}


@app.get("/api/projects/{pid}/environment")
async def project_environment(pid: str) -> dict:
    """The environment the repository declares or the factory proposes, and the confirmed one."""
    p = S.db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    from . import environment, projectdata
    found = await asyncio.to_thread(environment.describe, p["path"])
    return {"found": found, "confirmed": projectdata.get(pid, "environment")}


class EnvConfirmIn(BaseModel):
    commit: bool = False  # also write the proposed files on a branch of the repository


@app.post("/api/projects/{pid}/environment")
async def project_environment_confirm(pid: str, body: EnvConfirmIn) -> dict:
    p = S.db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    from . import environment, projectdata
    found = await asyncio.to_thread(environment.describe, p["path"])
    files = found.pop("files", None) or {}
    projectdata.put(pid, "environment", found)
    out: dict[str, Any] = {"confirmed": found}
    if body.commit and files:
        out["job"] = environment.start_commit_job(S.jobs, p, files)
    return out


@app.get("/api/projects/{pid}/deploy")
async def project_deploy(pid: str, ref: str = "HEAD") -> dict:
    """The decided deploy target, what the repository suggests, its manifest and the last install trial."""
    p = S.db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    from . import deploy as D, projectdata
    root = Path(p["path"])
    m = D.manifest(root)
    return {"target": projectdata.get(pid, "deploy"), "detected": await asyncio.to_thread(D.detect, root),
            "targets": {k: {"label": v["label"], "hint": v["hint"]} for k, v in D.TARGETS.items()},
            "manifest": m, "problems": D.check_manifest(m, root) if m else None}


class DeploySetIn(BaseModel):
    type: str
    why: str = ""


@app.post("/api/projects/{pid}/deploy")
def project_deploy_set(pid: str, body: DeploySetIn) -> dict:
    from . import deploy as D
    if not S.db.get_project(pid):
        raise HTTPException(404, "no such project")
    if body.type not in D.TARGETS:
        raise HTTPException(400, f"type is one of {', '.join(D.TARGETS)}")
    return D.record(pid, type=body.type, why=body.why[:1500], at=time.time(), by="pannello")


@app.post("/api/projects/{pid}/deploy/trial")
async def project_deploy_trial(pid: str, ref: str = "HEAD") -> dict:
    """Try the installation of `ref` (the main branch by default) as its deploy/target.json says: a job."""
    p = S.db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    from . import deploy as D

    async def work(job: Any) -> dict:
        r = await D.trial(Path(p["path"]), ref, pid, log=job.log)
        D.record(pid, last_trial=r)
        return r if r.get("ok") else {**r, "_failed": D.summary(r)[-1500:]}
    return S.jobs.start("deploy-trial", f"Prova di installazione · {p['name']}", work, project_id=pid)


# -- external demo environments (SSH) -------------------------------------------------------------------------

@app.get("/api/demoenvs")
def demoenvs_list(project_id: str = "") -> list[dict]:
    from . import demoenv
    return demoenv.list_all(project_id or None)


@app.post("/api/demoenvs")
def demoenvs_save(body: dict[str, Any]) -> dict:
    from . import demoenv
    try:
        return demoenv.save({k: v for k, v in body.items() if k not in ("public_key", "pinned", "key")})
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


@app.delete("/api/demoenvs/{eid}")
def demoenvs_delete(eid: str) -> dict:
    from . import demoenv
    demoenv.delete(eid)
    return {"ok": True}


@app.post("/api/demoenvs/{eid}/{op}")
async def demoenvs_op(eid: str, op: str) -> dict:
    """key (generate the pair), scan (read the host key), pin (confirm it), test (connect)."""
    from . import demoenv
    fn = {"key": demoenv.generate_key, "scan": demoenv.scan_host, "test": demoenv.test}.get(op)
    try:
        if op == "pin":
            return demoenv.pin_host(eid)
        if not fn:
            raise HTTPException(404, "unknown operation")
        return await fn(eid)
    except KeyError:
        raise HTTPException(404, "no such environment")
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{pid}/environment")
def project_environment_forget(pid: str) -> dict:
    from . import projectdata
    projectdata.put(pid, "environment", None)
    return {"ok": True}


@app.get("/api/projects/{pid}/knowledge")
def knowledge(pid: str) -> dict:
    p = S.db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    d = S.runner.knowledge_dir(p)
    files = sorted(x.relative_to(d).as_posix() for x in d.rglob("*") if x.is_file()) if d.exists() else []
    return {"dir": str(d), "files": files}


@app.get("/api/projects/{pid}/knowledge/file", response_class=PlainTextResponse)
def knowledge_file(pid: str, path: str) -> str:
    p = S.db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    d = S.runner.knowledge_dir(p).resolve()
    f = (d / path).resolve()
    if not f.is_relative_to(d) or not f.is_file():
        raise HTTPException(404, "no such file")
    return f.read_text(encoding="utf-8", errors="replace")


# -- pipelines & skills ---------------------------------------------------------------

@app.get("/api/pipelines")
def pipelines() -> list[dict]:
    return list_pipelines()


@app.get("/api/pipelines/{name}", response_class=PlainTextResponse)
def pipeline_source(name: str) -> str:
    load_pipeline(name)
    return (C.PIPELINES_DIR / f"{name}.yaml").read_text()


# -- overseer (the chat agent, docs/OVERSEER.md) -------------------------------------------------------

class OvNewIn(BaseModel):
    text: str = ""
    title: str = ""
    max_usd: float | None = None
    mock: bool = False


class OvMsgIn(BaseModel):
    text: str


class OvAnswerIn(BaseModel):
    card: int
    answers: dict[str, Any] = {}
    delegate: bool = False
    note: str = ""


class OvSettingsIn(BaseModel):
    title: str | None = None
    autonomy: str | None = None
    max_usd: float | None = None


def _ov(fn: Any, *a: Any, **kw: Any) -> Any:
    try:
        return fn(*a, **kw)
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/ov")
def ov_list() -> list[dict]:
    return S.overseer.list()


@app.get("/api/ov-activity")
def ov_activity(cid: str | None = None, project: str | None = None, since: float | None = None) -> dict:
    return S.overseer.activity(cid=cid or None, project=project or None, since=since)


@app.get("/api/ov-report/{kind}")
def ov_report(kind: str) -> dict:
    """The ready-made reports of Telegram's palette (/stato, /errori, /oggi), for the panel's quick commands."""
    from .overseer.reports import REPORTS
    if kind not in REPORTS:
        raise HTTPException(404, "report sconosciuto")
    return {"kind": kind, "text": REPORTS[kind](S.overseer)}


@app.get("/api/docker")
async def docker_info() -> dict:
    """Containers, images and disk of Docker for the Monitor (factory/dockerinfo.py)."""
    from . import dockerinfo
    return await dockerinfo.snapshot()


@app.get("/api/ov-live")
def ov_live() -> list[dict]:
    """The conversations doing something now, with their running goldfish and demo (Monitor)."""
    from .overseer import store
    out = []
    for c in store.list_all()[:60]:
        if c["status"] not in ("working", "queued", "waiting_user"):
            continue
        try:
            full = store.load(c["id"])
        except (KeyError, ValueError, OSError):
            continue
        last = next((i for i in reversed(full["items"]) if i.get("kind") == "activity"), None)
        out.append({"id": c["id"], "title": c["title"], "status": c["status"], "spent": c.get("spent") or 0,
                    "since": full.get("updated_at"), "demo": (full.get("demo") or {}).get("url"),
                    "doing": f"{last.get('tool')} {str(last.get('target') or '')[:80]}" if last else "",
                    "tasks": [{"id": t["id"], "task": t["task"], "label": t.get("label") or "", "started": t.get("started")}
                              for t in full.get("tasks") or [] if t.get("status") == "running"]})
    return out


@app.get("/api/ov-tasks")
def ov_tasks() -> list[dict]:
    """The goldfish task catalog (pipelines with a `task:` block)."""
    from .overseer.tasks import catalog
    return catalog()


class OvDecideIn(BaseModel):
    card: int
    approve: bool
    note: str = ""


@app.post("/api/ov/{cid}/decide")
async def ov_decide(cid: str, body: OvDecideIn) -> dict:
    try:
        return await S.overseer.decide(cid, body.card, body.approve, body.note)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/ov")
async def ov_new(body: OvNewIn) -> dict:
    return _ov(S.overseer.create, body.text, body.title, body.max_usd, body.mock)


@app.get("/api/ov/{cid}")
def ov_get(cid: str, after: int = 0) -> dict:
    conv = _ov(S.overseer.get, cid)
    if after:
        conv["items"] = [i for i in conv["items"] if i["id"] > after]
        conv["partial"] = True
    return conv


@app.post("/api/ov/{cid}/message")
async def ov_message(cid: str, body: OvMsgIn) -> dict:
    return _ov(S.overseer.post, cid, body.text)


class OvCloseIn(BaseModel):
    card: int
    note: str = ""


@app.post("/api/ov/{cid}/close")
async def ov_close(cid: str, body: OvCloseIn) -> dict:
    return _ov(S.overseer.close_card, cid, body.card, body.note)


@app.post("/api/ov/{cid}/answer")
async def ov_answer(cid: str, body: OvAnswerIn) -> dict:
    return _ov(S.overseer.answer, cid, body.card, body.answers, body.delegate, body.note)


@app.post("/api/ov/{cid}/stop")
async def ov_stop(cid: str) -> dict:
    _ov(S.overseer.get, cid)
    return await S.overseer.stop(cid)


@app.put("/api/ov/{cid}/settings")
async def ov_settings(cid: str, body: OvSettingsIn) -> dict:
    return _ov(S.overseer.settings, cid, body.title, body.autonomy, body.max_usd)


@app.post("/api/ov/{cid}/demo/restart")
async def ov_demo_restart(cid: str) -> dict:
    _ov(S.overseer.get, cid)
    try:
        return await S.overseer.restart_demo(cid)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(409, str(e))


@app.delete("/api/ov/{cid}")
async def ov_delete(cid: str) -> dict:
    _ov(S.overseer.get, cid)
    await S.overseer.delete(cid)
    return {"ok": True}


@app.get("/api/ov/{cid}/shots/{name}")
def ov_shot(cid: str, name: str):
    from .overseer import store as OS
    if not name.replace(".", "").isalnum():
        raise HTTPException(400, "bad name")
    f = OS.cdir(cid) / "shots" / name
    if not f.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(f, media_type="image/jpeg")


@app.get("/api/skills")
def skills() -> list[dict]:
    S.skills.reload()
    return S.skills.list()


# -- runs ---------------------------------------------------------------------------

@app.get("/api/runs")
def runs(limit: int = 100, project_id: str | None = None) -> list[dict]:
    return S.db.list_runs(limit, project_id)


@app.post("/api/runs")
async def create_run(body: RunIn) -> dict:
    try:
        rid = await S.runner.start(body.project_id, body.pipeline, body.inputs, body.limits, body.simulate,
                                   allow_extra_branch=body.allow_extra_branch)
    except BranchLimit as e:
        raise HTTPException(409, {"code": "branch_limit", "message": str(e)})
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))
    return {"id": rid}


class BranchDeleteIn(BaseModel):
    names: list[str]
    remote: bool = False


@app.get("/api/projects/{pid}/branches")
async def project_branches(pid: str) -> dict:
    from . import branches as B
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    return await B.overview(S.db, proj)


@app.get("/api/projects/{pid}/issues")
async def project_issues(pid: str, state: str = "open", labels: str = "", q: str = "", limit: int = 30) -> dict:
    """The project's GitHub issues (never pull requests), text masked, with the factory run of each."""
    from . import github as GH
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    if state not in ("open", "closed", "all"):
        raise HTTPException(400, "state: open, closed o all")
    try:
        return await GH.project_issues(S.db, proj, state, labels, q, limit)
    except RuntimeError as e:
        return {"available": False, "reason": str(e), "issues": []}


@app.post("/api/projects/{pid}/branches/refresh")
async def project_branches_refresh(pid: str) -> dict:
    """A job: git fetch --prune from origin, then the pull request state of each factory branch from GitHub."""
    from . import branches as B
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")

    async def work(job: Any) -> dict:
        job.step("git fetch --prune origin")
        try:
            await B.fetch(proj)
        except ValueError as e:  # no origin: only the local view
            job.log(str(e))
        job.step("stato delle pull request su GitHub")
        n = await B.refresh_prs(S.db, proj)
        job.step(f"fatto: {n} pull request aggiornate")
        return {"prs": n}
    return S.jobs.start("branches", f"Branch · {proj['name']}", work, project_id=pid)


@app.post("/api/projects/{pid}/branches/delete")
async def project_branches_delete(pid: str, body: BranchDeleteIn) -> dict:
    from . import branches as B
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    done, errors = [], []
    for name in body.names[:100]:
        try:
            done.append(await B.delete(S.db, proj, name, remote=body.remote))
        except (ValueError, RuntimeError) as e:
            errors.append({"branch": name, "error": str(e)})
    return {"deleted": done, "errors": errors}


@app.get("/api/projects/{pid}/ci")
async def project_ci(pid: str) -> dict:
    """The project's CI on GitHub: workflows of the default branch (failing streaks) and open branches."""
    from . import branches as B
    from . import ci
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    try:
        ov = await B.overview(S.db, proj)
        names = [b["name"] for b in ov.get("branches", []) if not b.get("default") and b.get("on_origin")
                 and b.get("state") not in ("merged", "superseded")]
    except Exception:
        names = []
    return await ci.overview(proj, names)


@app.get("/api/projects/{pid}/ci/failure")
async def project_ci_failure(pid: str, run: int | None = None, branch: str | None = None) -> dict:
    """Why a CI run failed: failed jobs and steps, with log excerpts (credential-looking lines masked)."""
    from . import ci
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    try:
        return await ci.failures(proj, run, branch)
    except (ValueError, LookupError, PermissionError) as e:
        raise HTTPException(400, str(e))


class GitOpIn(BaseModel):
    op: str
    args: dict[str, Any] = {}


@app.get("/api/projects/{pid}/git")
async def project_git(pid: str) -> dict:
    """The default branch against origin (local refs: «Aggiorna da origin» fetches), the working copy."""
    from . import gitops
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    return await gitops.status(proj)


@app.post("/api/projects/{pid}/git/plan")
async def project_git_plan(pid: str, body: GitOpIn) -> dict:
    """What a git operation would do: steps, warnings, why it is blocked. Nothing changes."""
    from . import gitops
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    try:
        return await gitops.plan(S.db, proj, body.op, body.args)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/projects/{pid}/git/run")
async def project_git_run(pid: str, body: GitOpIn) -> dict:
    """Run a git operation the user confirmed, as a job (Monitor → Attività)."""
    from . import gitops
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    try:
        p = await gitops.plan(S.db, proj, body.op, body.args)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    if p["blocked"]:
        raise HTTPException(409, p["blocked"])
    return gitops.start_job(S.jobs, S.db, proj, body.op, body.args, p["title"])


@app.get("/api/runs/{rid}")
def run_detail(rid: str) -> dict:
    r = S.db.get_run(rid)
    if not r:
        raise HTTPException(404, "no such run")
    adir = C.DATA_DIR / "runs" / rid / "artifacts"
    arts = sorted(p.relative_to(adir).as_posix() for p in adir.rglob("*") if p.is_file()) if adir.exists() else []
    r["summary"] = json.loads(r["summary"]) if r.get("summary") else None
    return {"run": r, "steps": S.db.list_steps(rid), "approvals": S.db.approvals(rid), "artifacts": arts,
            "project": S.db.get_project(r["project_id"]) if r.get("project_id") else None}


class PrIn(BaseModel):
    draft: bool = False


class ApplyIn(BaseModel):
    prepare: bool = False


@app.get("/api/runs/{rid}/followups")
async def run_followups(rid: str) -> dict:
    """After a run: can a PR be opened (and with what title and body), commands detected on its branch."""
    if not S.db.get_run(rid):
        raise HTTPException(404, "no such run")
    return await S.followups.state(rid)


@app.post("/api/runs/{rid}/pr")
async def run_open_pr(rid: str, body: PrIn) -> dict:
    try:
        return S.followups.open_pr(rid, body.draft)
    except ValueError as e:
        raise HTTPException(409, str(e))


class PlanIn(BaseModel):
    title: str = ""
    goal: str = ""
    project_id: str | None = None
    steps: list[dict[str, Any]]
    max_usd: float | None = None
    max_runs: int | None = None
    max_hours: float | None = None
    simulate: bool = False


class PlanControlIn(BaseModel):
    action: str


class PlanAnswerIn(BaseModel):
    text: str


class PlanStepIn(BaseModel):
    approve: bool


def _plan_call(fn: Any) -> Any:
    try:
        return fn()
    except KeyError:
        raise HTTPException(404, "piano non trovato")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/plans")
def plans_list() -> list[dict]:
    return [{**p, "log": (p.get("log") or [])[-3:], "supervised": S.plans.supervised(p["id"])} for p in S.plans.list(100)]


@app.get("/api/plans/{pid}")
def plan_get(pid: str) -> dict:
    return _plan_call(lambda: S.plans.get(pid))


@app.post("/api/plans")
def plan_create(body: PlanIn) -> dict:
    """A plan written in the panel: creating it is the user's approval."""
    return _plan_call(lambda: S.plans.create(body.model_dump(), "pannello"))


@app.post("/api/plans/{pid}/control")
async def plan_control(pid: str, body: PlanControlIn) -> dict:
    try:
        return await S.plans.control(pid, body.action, " dal pannello")
    except KeyError:
        raise HTTPException(404, "piano non trovato")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/plans/{pid}/answer")
async def plan_answer(pid: str, body: PlanAnswerIn) -> dict:
    try:
        return await S.plans.answer(pid, body.text, " dal pannello")
    except KeyError:
        raise HTTPException(404, "piano non trovato")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/plans/{pid}/steps/{sid}/retry")
async def plan_step_retry(pid: str, sid: str) -> dict:
    try:
        return await S.plans.retry_step(pid, sid, " dal pannello")
    except KeyError:
        raise HTTPException(404, "piano non trovato")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/plans/{pid}/steps/{sid}")
async def plan_step(pid: str, sid: str, body: PlanStepIn) -> dict:
    try:
        return await S.plans.approve_step(pid, sid, body.approve, " dal pannello")
    except KeyError:
        raise HTTPException(404, "piano non trovato")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/runs/{rid}/issue-comment")
async def run_issue_comment(rid: str) -> dict:
    """Publish the comment the run drafted on its GitHub issue (a job): only on the user's click."""
    try:
        return S.followups.comment_issue(rid)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/runs/{rid}/followups/apply")
async def run_apply_detect(rid: str, body: ApplyIn) -> dict:
    try:
        return await S.followups.apply_detect(rid, body.prepare)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/runs/{rid}/preview")
async def run_preview(rid: str) -> dict:
    """Start a preview of the product from the run's branch (a job: stop it from Monitor → Attività)."""
    try:
        return await S.followups.start_preview(rid)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/projects/{pid}/preview")
async def project_preview_plan(pid: str) -> dict:
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    return await S.previews.plan(proj, None)


@app.post("/api/projects/{pid}/preview")
async def project_preview(pid: str) -> dict:
    """A preview of the project's current branch."""
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    try:
        return await S.previews.start(proj, None)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/projects/{pid}/specs")
async def project_specs(pid: str) -> list[dict]:
    """Spec Kit specifications of a project: on its current branch and on the factory's branches."""
    from . import workspace as W
    proj = S.db.get_project(pid)
    if not proj:
        raise HTTPException(404, "no such project")
    repo = Path(proj["path"])
    if not await W.is_git_repo(repo):
        return []
    refs = ["HEAD"] + (await W.git("for-each-ref", "--sort=-committerdate", "--format=%(refname:short)",
                                   "refs/heads/factory/", cwd=repo, check=False)).split()[:30]
    out: dict[str, dict] = {}
    for ref in refs:
        names = (await W.git("ls-tree", "-r", "--name-only", ref, "--", "specs", cwd=repo, check=False)).split()
        for n in names:
            m = re.match(r"^(specs/[^/]+)/spec\.md$", n)
            if not m or m.group(1) in out and ref != "HEAD":
                continue
            head = (await W.git("show", f"{ref}:{n}", cwd=repo, check=False)).splitlines()[:5]
            title = next((h.lstrip("# ").strip() for h in head if h.startswith("#")), m.group(1))
            tasks = (await W.git("show", f"{ref}:{m.group(1)}/tasks.md", cwd=repo, check=False))
            out.setdefault(m.group(1), {"dir": m.group(1), "title": title[:200], "branch": None if ref == "HEAD" else ref,
                                        "tasks_open": tasks.count("- [ ]"), "tasks_done": tasks.count("- [x]")})
    return list(out.values())


@app.get("/api/runs/{rid}/artifacts/{name:path}", response_class=PlainTextResponse)
def artifact(rid: str, name: str) -> str:
    adir = (C.DATA_DIR / "runs" / rid / "artifacts").resolve()
    f = (adir / name).resolve()
    if not f.is_relative_to(adir) or not f.is_file():
        raise HTTPException(404, "no such artifact")
    return f.read_text(encoding="utf-8", errors="replace")


@app.get("/api/runs/{rid}/files")
def run_files(rid: str) -> list[str]:
    d = (C.DATA_DIR / "runs" / rid).resolve()
    if not d.exists():
        raise HTTPException(404, "no such run")
    return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file())[:2000]


@app.get("/api/runs/{rid}/file", response_class=PlainTextResponse)
def run_file(rid: str, path: str) -> str:
    d = (C.DATA_DIR / "runs" / rid).resolve()
    f = (d / path).resolve()
    if not f.is_relative_to(d) or not f.is_file():
        raise HTTPException(404, "no such file")
    return f.read_text(encoding="utf-8", errors="replace")[:2_000_000]


class ResumeIn(BaseModel):
    limits: dict[str, Any] = {}


@app.post("/api/runs/{rid}/resume")
async def resume_run(rid: str, body: ResumeIn) -> dict:
    try:
        new = await S.runner.resume(rid, body.limits)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e)) from e
    return {"id": new}


@app.post("/api/runs/{rid}/rerun")
async def rerun_run(rid: str, body: ResumeIn) -> dict:
    try:
        new = await S.runner.rerun(rid, body.limits)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e)) from e
    return {"id": new}


@app.post("/api/runs/{rid}/cancel")
async def cancel(rid: str) -> dict:
    return {"ok": S.runner.cancel(rid)}


@app.get("/api/decisions")
def decisions_list() -> dict:
    """Everything waiting for the user (runs, plans, assistant), in one shape (factory.decisions)."""
    from . import decisions
    items = decisions.pending(S.db, S.plans, S.assistant)
    return {"items": items, "count": len(items)}


class DecideIn(BaseModel):
    option: str
    note: str | None = None
    value: str | None = None
    answers: dict[str, Any] | None = None


@app.post("/api/decisions/{did:path}")
async def decisions_decide(did: str, body: DecideIn) -> dict:
    from . import decisions
    try:
        return await decisions.decide(did, body.model_dump(), S.runner, S.plans, S.assistant)
    except LookupError as e:
        raise HTTPException(409, str(e))
    except (ValueError, KeyError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/runs/{rid}/decide")
async def decide(rid: str, body: DecisionIn) -> dict:
    if body.decision not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    if not S.runner.decide(rid, body.step_id, body.decision, body.note):
        raise HTTPException(409, "no pending approval for this step")
    return {"ok": True}


@app.post("/api/runs/{rid}/answer")
async def answer(rid: str, body: AnswerIn) -> dict:
    if not S.runner.answer(rid, body.step_id, body.answers, body.stop, body.note):
        raise HTTPException(409, "no pending questions for this step")
    return {"ok": True}


@app.get("/api/runs/{rid}/events")
def run_events(rid: str, after: int = 0, limit: int = 1500) -> list[dict]:
    return S.db.events_after(rid, after, limit=min(limit, 5000))


@app.get("/api/events")
async def events(request: Request, run_id: str | None = None, after: int = 0):
    q = S.bus.subscribe(run_id)

    async def gen():
        try:
            backlog = S.db.events_after(run_id, after, limit=800 if run_id else 200)
            last = after
            for e in backlog:
                last = e["id"]
                yield f"id: {e['id']}\ndata: {json.dumps(e, default=str)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    e = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if not e["id"]:  # live-only notice: no id, so the browser's reconnect point stays put
                    yield f"data: {json.dumps(e, default=str)}\n\n"
                    continue
                if e["id"] <= last:
                    continue
                yield f"id: {e['id']}\ndata: {json.dumps(e, default=str)}\n\n"
        finally:
            S.bus.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# -- config -------------------------------------------------------------------------

def _yaml_payload(path: Path) -> dict:
    text = path.read_text() if path.exists() else ""
    return {"yaml": text, "data": yaml.safe_load(text) or {}}


@app.get("/api/config/{name}")
def get_config(name: str) -> dict:
    if name not in ("models", "limits", "skills"):
        raise HTTPException(404, "unknown config")
    return _yaml_payload(C.CONFIG_DIR / f"{name}.yaml")


@app.put("/api/config/{name}")
def put_config(name: str, body: YamlIn) -> dict:
    if name not in ("models", "limits"):
        raise HTTPException(404, "unknown config")
    try:
        data = yaml.safe_load(body.yaml) or {}
    except yaml.YAMLError as e:
        raise HTTPException(400, f"invalid YAML: {e}")
    if not isinstance(data, dict):
        raise HTTPException(400, "the document must be a mapping")
    if name == "models":
        for role, rc in (data.get("roles") or {}).items():
            model = rc if isinstance(rc, str) else (rc or {}).get("model")
            if not model or not isinstance(model, str):
                raise HTTPException(400, f"role {role} has no model")
    if name == "limits":
        for k in ("daily_usd", "monthly_usd"):
            v = (data.get("global") or {}).get(k)
            if v is not None and (not isinstance(v, (int, float)) or v < 0):
                raise HTTPException(400, f"global.{k} must be a non-negative number")
    C.save_text_atomic(C.CONFIG_DIR / f"{name}.yaml", body.yaml)
    return _yaml_payload(C.CONFIG_DIR / f"{name}.yaml")


# -- local models and model templates ------------------------------------------------

class LocalModelsIn(BaseModel):
    items: list[dict[str, Any]]


class ProfileIn(BaseModel):
    name: str


class TemplateIn(BaseModel):
    label: str = ""
    description: str = ""
    roles: dict[str, Any] = {}
    default: Any = None
    copy_from: str | None = None  # create only: start from this template's settings for every role


def _local_payload() -> dict:
    keys = {k["server"]: {"set": k["set"], "hint": k["hint"], "name": k["name"]}
            for k in AS.key_status() if k.get("server")}
    return {"items": AS.load_prefs().get("local_models") or [], "kinds": list(C.ENDPOINT_KINDS),
            "defaults": C.ENDPOINT_DEFAULTS, "keys": keys}


@app.get("/api/models/local")
def get_local_models() -> dict:
    return _local_payload()


@app.put("/api/models/local")
def put_local_models(body: LocalModelsIn) -> dict:
    try:
        AS.save_local_models(body.items)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _local_payload()


@app.post("/api/models/local/test")
async def test_local_model(body: dict[str, Any]) -> dict:
    return await AS.probe_endpoint(body)


@app.post("/api/models/local/{name}/load")
async def load_local_model(name: str) -> dict:
    """Load the server's default model now (Unsloth Studio), with its saved load settings."""
    from . import localsrv
    ep = C.endpoints().get(name)
    if not ep:
        raise HTTPException(404, "server locale sconosciuto")
    if ep.get("kind") != "unsloth" or not ep.get("model"):
        raise HTTPException(400, "il caricamento c'è solo per Unsloth Studio con un modello predefinito")
    return await localsrv.load(name, ep["model"])


def _settings_view(rc: dict) -> dict:
    """A role's settings as the template editor shows them."""
    light = rc.get("light")
    out = {"model": rc.get("model", ""), "fallback": list(rc.get("fallback") or []),
           "light": light if isinstance(light, str) else ", ".join(light or []),
           "escalate": list(rc.get("escalate") or []),
           "params": {"reasoning_effort": (rc.get("params") or {}).get("reasoning_effort", "")}}
    if rc.get("max_tokens"):
        out["max_tokens"] = rc["max_tokens"]
    return out


@app.get("/api/models/templates")
def get_templates() -> dict:
    roles = C.role_names()
    base = C.template_roles(C.PROD)
    out = []
    for tid, t in C.templates().items():
        eff = C.template_roles(tid)
        if tid == C.PROD:
            stored = {r: _settings_view(base[r]) for r in roles}
        else:  # roles the template does not list run on its `default`, else as in Produzione
            stored = {r: _settings_view(v) for r, v in (t.get("roles") or {}).items() if r in base}
        out.append({"id": tid, "label": t.get("label") or tid, "description": t.get("description") or "",
                    "builtin": tid == C.PROD, "problems": C.template_problems(tid),
                    "roles": stored, "default": t.get("default"),
                    "effective": {r: eff[r].get("model", "") for r in roles},
                    "changed": sorted(r for r in roles if eff[r].get("model") != base[r].get("model"))})
    return {"active": C.active_template(), "roles": roles, "efforts": list(AS.EFFORTS), "templates": out,
            "servers": {n: e.get("model", "") for n, e in C.endpoints().items()},
            "known_models": sorted((C.models_config().get("prices") or {}).keys())}


@app.post("/api/models/templates")
def create_template(body: TemplateIn) -> dict:
    roles = body.roles
    if body.copy_from:
        if body.copy_from not in C.templates():
            raise HTTPException(400, f"template sconosciuto: {body.copy_from}")
        roles = {r: _settings_view(rc) for r, rc in C.template_roles(body.copy_from).items()}
    try:
        tid = AS.save_template(None, {"label": body.label, "description": body.description, "roles": roles,
                                      "default": body.default})
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**get_templates(), "created": tid}


def _role_block(rc: dict, old: dict) -> dict:
    """Prod role settings from the editor merged into the models.yaml entry (other keys and params kept)."""
    out = {k: v for k, v in old.items() if k not in ("model", "fallback", "light", "escalate", "max_tokens")}
    out = {"model": rc["model"], **out}
    for k in ("light", "fallback", "escalate", "max_tokens"):
        if rc.get(k):
            out[k] = rc[k]
    params = {k: v for k, v in (old.get("params") or {}).items() if k != "reasoning_effort"}
    if (rc.get("params") or {}).get("reasoning_effort"):
        params["reasoning_effort"] = rc["params"]["reasoning_effort"]
    out.pop("params", None)
    if params:
        out["params"] = params
    return out


def _flow(v: Any) -> str:
    return yaml.safe_dump(v, default_flow_style=True, width=10_000, allow_unicode=True).removesuffix(
        "\n...\n").strip()


def set_role_blocks(text: str, blocks: dict[str, dict]) -> str:
    """Rewrite the given roles' entries in models.yaml text. Comments stay, and so does every line whose
    field keeps its value; changed fields are rewritten in place, new ones appended to the entry."""
    old_roles = (yaml.safe_load(text) or {}).get("roles") or {}
    lines = text.splitlines(keepends=True)
    for role, rc in blocks.items():
        old = old_roles.get(role)
        old = {"model": old} if isinstance(old, str) else dict(old or {})
        if old == rc:
            continue
        head = next((i for i, ln in enumerate(lines) if ln.startswith(f"  {role}:")), None)
        if head is None:
            raise ValueError(f"ruolo {role} non trovato in models.yaml")
        end = head + 1
        while end < len(lines) and (not lines[end].strip() or lines[end].startswith("   ")):
            end += 1
        while end > head + 1 and not lines[end - 1].strip():
            end -= 1
        new, done = [], set()
        for ln in lines[head + 1:end]:
            body = ln.strip()
            if body.startswith("#") or ":" not in body or not ln.startswith("    ") or ln.startswith("     "):
                new.append(ln)
                continue
            key = body.split(":", 1)[0].strip()
            if key not in rc:
                continue
            done.add(key)
            new.append(ln if old.get(key) == rc[key] else f"    {key}: {_flow(rc[key])}\n")
        new += [f"    {k}: {_flow(v)}\n" for k, v in rc.items() if k not in done]
        lines[head + 1:end] = new
    return "".join(lines)


@app.put("/api/models/templates/{tid}")
def put_template(tid: str, body: TemplateIn) -> dict:
    if tid == C.PROD:  # Produzione is models.yaml: only the roles sent change
        path = C.CONFIG_DIR / "models.yaml"
        text = path.read_text()
        data = yaml.safe_load(text) or {}
        try:
            unknown = sorted(set(body.roles) - set(data.get("roles") or {}))
            if unknown:
                raise ValueError(f"ruoli sconosciuti: {', '.join(unknown)}")
            blocks = {}
            for role, v in body.roles.items():
                old = data["roles"][role]
                blocks[role] = _role_block(AS.role_settings(v, role), {"model": old} if isinstance(old, str)
                                           else dict(old or {}))
        except ValueError as e:
            raise HTTPException(400, str(e))
        try:
            new = set_role_blocks(text, blocks)
            check = yaml.safe_load(new) or {}
            if any(check["roles"][r] != b for r, b in blocks.items()):
                raise ValueError("rewrite mismatch")
        except (ValueError, KeyError, yaml.YAMLError):  # unusual layout: rewrite the whole file
            for r, b in blocks.items():
                data["roles"][r] = b
            new = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        C.save_text_atomic(path, new)
        return get_templates()
    try:
        AS.save_template(tid, {"label": body.label, "description": body.description, "roles": body.roles,
                               "default": body.default})
    except ValueError as e:
        raise HTTPException(400, str(e))
    return get_templates()


@app.delete("/api/models/templates/{tid}")
def delete_template(tid: str) -> dict:
    if tid == C.PROD:
        raise HTTPException(400, "Produzione non si elimina")
    try:
        AS.delete_template(tid)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return get_templates()


@app.put("/api/models/profile")
def put_profile(body: ProfileIn) -> dict:
    try:
        AS.set_model_profile(body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return get_templates()


# -- monitor ------------------------------------------------------------------------

PROVIDER_ORDER = ["gemini", "anthropic", "deepseek", "openrouter", "openai", "moonshot", "local"]


def provider_of(model: str | None) -> str:
    m = (model or "").removeprefix("mock:").lower()
    if C.endpoint_of(m):
        return "local"
    head = m.split("/", 1)[0] if "/" in m else ""
    if head in ("vertex_ai", "google", "gemini"):
        return "gemini"
    if head in PROVIDER_ORDER:
        return head
    for key, p in (("claude", "anthropic"), ("gemini", "gemini"), ("deepseek", "deepseek"),
                   ("gpt", "openai"), ("o3", "openai"), ("kimi", "moonshot"), ("moonshot", "moonshot")):
        if m.startswith(key) or f"/{key}" in m:
            return p
    return "other"


@app.get("/api/metrics")
def metrics(minutes: int = 60, bucket: int = 60) -> dict:
    minutes = max(5, min(minutes, 24 * 60))
    bucket = max(10, min(bucket, 3600))
    now = time.time()
    n = max(1, int(minutes * 60 // bucket))
    start = now - n * bucket
    series: dict[str, dict[str, list[float]]] = {}
    mock_calls = 0
    rows = S.db.query("SELECT ts, model, role, tokens_in, tokens_out, cost_usd, mock FROM usage WHERE ts>=?", (start,))
    for r in rows:
        p = provider_of(r["model"])
        s = series.setdefault(p, {"cost": [0.0] * n, "calls": [0] * n, "tokens": [0] * n})
        i = min(n - 1, int((r["ts"] - start) // bucket))
        s["cost"][i] += r["cost_usd"] or 0
        s["calls"][i] += 1
        s["tokens"][i] += (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
        mock_calls += 1 if r["mock"] else 0
    today = S.db.query(
        "SELECT model, role, COUNT(*) calls, SUM(cost_usd) cost, SUM(tokens_in) tin, SUM(tokens_out) tout,"
        " MAX(mock) mock FROM usage WHERE ts>=? GROUP BY model, role", (start_of_day(),))
    by_provider: dict[str, dict[str, float]] = {}
    for r in today:
        d = by_provider.setdefault(provider_of(r["model"]), {"cost": 0, "calls": 0, "tokens": 0, "mock": 0})
        d["cost"] += r["cost"] or 0
        d["calls"] += r["calls"]
        d["tokens"] += (r["tin"] or 0) + (r["tout"] or 0)
        d["mock"] = max(d["mock"], r["mock"] or 0)
    order = [p for p in PROVIDER_ORDER if p in series or p in by_provider]
    order += [p for p in list(series) + list(by_provider) if p not in order]
    running = []
    for rid in S.runner.active():
        run = S.db.get_run(rid)
        for st in S.db.query("SELECT step_id, name, type, role, model, started_at, cost_usd FROM steps"
                             " WHERE run_id=? AND status='running' ORDER BY seq", (rid,)):
            running.append({**st, "run_id": rid, "pipeline": run["pipeline"] if run else ""})
    return {
        "now": now, "start": start, "bucket": bucket, "n": n, "providers": list(dict.fromkeys(order)),
        "series": series, "mock_calls": mock_calls, "total_calls": len(rows),
        "today": by_provider, "inflight": sorted(L.INFLIGHT.values(), key=lambda x: x["started"]),
        "running_steps": running,
    }


# -- app settings: keys, preferences, messaging ---------------------------------------

class SecretIn(BaseModel):
    value: str | None = None


class PrefsIn(BaseModel):
    prefs: dict[str, Any]


@app.get("/api/settings/keys")
def settings_keys() -> list[dict]:
    return AS.key_status()


@app.put("/api/settings/keys/{name}")
async def put_key(name: str, body: SecretIn) -> list[dict]:
    try:
        AS.set_secret(name, body.value)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if name == "TELEGRAM_BOT_TOKEN":
        S.messenger.reload()
    return AS.key_status()


@app.post("/api/settings/keys/{name}/verify")
async def verify_key(name: str) -> dict:
    if name not in AS.KEY_NAMES and name not in AS.local_key_names():
        raise HTTPException(404, "unknown key")
    return await AS.verify(name)


@app.get("/api/settings/prefs")
def get_prefs() -> dict:
    return {"prefs": AS.load_prefs(), "mock_forced": C.mock_forced(), "mock": C.mock_enabled(),
            "data_dir": str(C.DATA_DIR), "config_dir": str(C.CONFIG_DIR), "token": bool(TOKEN),
            "docker": docker_available(), "node": shutil.which("node") is not None,
            "tools": {t: shutil.which(t) is not None for t in ("git", "rg", "gitleaks", "osv-scanner", "semgrep")}}


@app.put("/api/settings/prefs")
async def put_prefs(body: PrefsIn) -> dict:
    try:
        AS.save_prefs(body.prefs)
    except ValueError as e:
        raise HTTPException(400, str(e))
    S.messenger.reload()
    return get_prefs()


@app.get("/api/messaging")
def messaging() -> dict:
    return S.messenger.status()


@app.post("/api/messaging/telegram/pair")
async def telegram_pair() -> dict:
    if not S.messenger.status()["telegram"]["running"]:
        raise HTTPException(409, "enable Telegram and set a valid bot token first")
    return S.messenger.new_pair_code()


@app.delete("/api/messaging/telegram/chats/{chat_id}")
async def telegram_unpair(chat_id: int) -> dict:
    AS.remove_chat(chat_id)
    return S.messenger.status()


@app.post("/api/presence")
async def presence() -> dict:
    """Heartbeat of a panel tab in use: Telegram stays silent meanwhile (quiet_when_panel)."""
    S.messenger.panel_heartbeat()
    return {"ok": True}


@app.post("/api/messaging/test")
async def messaging_test() -> dict:
    from .notify import Note
    res = await S.messenger.send(Note("🔔 Messaggio di prova da aiFactory",
                                      ["Se lo leggi, le notifiche funzionano."]))
    if not res:
        raise HTTPException(409, "no channel is enabled and configured")
    return {"results": res}


# -- static UI ----------------------------------------------------------------------

# -- setup assistant ------------------------------------------------------------------------

class AsstMessageIn(BaseModel):
    text: str


class AsstCardIn(BaseModel):
    action: str = "answer"  # answer | approve | reject
    value: str | None = None
    payload: dict[str, Any] | None = None
    note: str | None = None


@app.get("/api/assistant/sessions")
def assistant_sessions() -> list[dict]:
    return S.assistant.list()


@app.post("/api/assistant/sessions")
async def assistant_new() -> dict:
    return S.assistant.create()


@app.get("/api/assistant/sessions/{sid}")
def assistant_get(sid: str) -> dict:
    try:
        return S.assistant.get(sid)
    except KeyError:
        raise HTTPException(404, "no such conversation")


class AsstContextIn(BaseModel):
    project_id: str | None = None
    model: str | None = None


@app.get("/api/assistant/models")
def assistant_models() -> list[str]:
    return S.assistant.models()


@app.put("/api/assistant/sessions/{sid}/context")
def assistant_context(sid: str, body: AsstContextIn) -> dict:
    try:
        return S.assistant.set_context(sid, body.project_id, body.model)
    except KeyError:
        raise HTTPException(404, "no such session")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/assistant/sessions/{sid}")
async def assistant_delete(sid: str) -> dict:
    S.assistant.delete(sid)
    return {"ok": True}


@app.post("/api/assistant/sessions/{sid}/messages")
async def assistant_message(sid: str, body: AsstMessageIn) -> dict:
    try:
        return S.assistant.post_message(sid, body.text)
    except KeyError:
        raise HTTPException(404, "no such conversation")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/assistant/sessions/{sid}/cards/{cid}")
async def assistant_card(sid: str, cid: str, body: AsstCardIn) -> dict:
    try:
        return S.assistant.answer(sid, cid, body.model_dump())
    except KeyError:
        raise HTTPException(404, "no such conversation")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))


# -- GitHub ---------------------------------------------------------------------------------

class CloneIn(BaseModel):
    source: str
    name: str | None = None
    branch: str | None = None


@app.get("/api/github/me")
async def github_me() -> dict:
    from . import ghapp
    return {"connected": bool(GH.token()), "user": await GH.whoami() if GH.token() else None,
            "app": ghapp.status(), "via": "app" if ghapp.current_token() else ("token" if GH.token() else None)}


class GhAppIn(BaseModel):
    org: str = ""


@app.post("/api/github/app/start")
def github_app_start(body: GhAppIn) -> dict:
    """The manifest form the panel posts to GitHub to create the factory's app (nothing secret in it)."""
    from . import ghapp
    try:
        return ghapp.manifest_start(AS.load_prefs()["base_url"], body.org)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/github/app/login")
def github_app_login() -> dict:
    from . import ghapp
    try:
        return {"url": ghapp.login_url(AS.load_prefs()["base_url"])}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/github/app")
def github_app_disconnect() -> dict:
    from . import ghapp
    return ghapp.disconnect()


@app.get("/api/github/app/callback")
async def github_app_callback(code: str = "", state: str = "", installation_id: str = "", setup_action: str = "",
                              error: str = "", error_description: str = ""):
    """GitHub's redirects: after the app is created (manifest code), then after it is installed and authorized
    (authorization code). An install without a code (setup only) asks to authorize."""
    from starlette.responses import RedirectResponse
    from . import ghapp
    if error:
        return _oauth_page("Collegamento non riuscito", error_description or error, False)
    try:
        step = ((ghapp._load().get("pending") or {}).get("step"))
        if step == "create":
            return RedirectResponse(await ghapp.finish_create(code, state), status_code=303)
        if not code:  # installed or changed on GitHub without a new authorization
            return RedirectResponse(ghapp.login_url(AS.load_prefs()["base_url"]), status_code=303)
        login = await ghapp.finish_install(code, state)
    except Exception as e:  # noqa: BLE001
        return _oauth_page("Collegamento non riuscito", str(e)[:400], False)
    return _oauth_page("GitHub collegato", f"La factory lavora come {login or 'il tuo account'} tramite la sua app: "
                       "puoi chiudere questa scheda e tornare al pannello.", True)


@app.get("/api/github/repos")
async def github_repos(q: str = "") -> list[dict]:
    try:
        return await GH.my_repos(q)
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@app.get("/api/github/search")
async def github_search(q: str) -> list[dict]:
    try:
        return await GH.search(q)
    except RuntimeError as e:
        raise HTTPException(502, str(e))


async def _register_clone(plan: dict) -> dict:
    proj = P.register(S.db, plan["name"], plan["dest"])
    return {"project_id": proj["id"], "name": proj["name"]}


def start_clone_job(source: str, name: str | None, branch: str | None) -> dict:
    plan = GH.plan_clone(source, name, branch)
    return S.jobs.start("clone", f"Clona {plan['url'].removeprefix('https://')}",
                        lambda job: GH.clone(job, plan, _register_clone), meta=plan)


@app.post("/api/github/clone")
async def github_clone(body: CloneIn) -> dict:
    try:
        return start_clone_job(body.source, body.name, body.branch or None)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/jobs")
def jobs_list(project_id: str | None = None, active: bool = False, limit: int = 50) -> list[dict]:
    return S.jobs.list(min(200, limit), project_id, active)


@app.get("/api/jobs/{jid}")
def job_status(jid: str) -> dict:
    job = S.jobs.get(jid)
    if not job:
        raise HTTPException(404, "no such job")
    return job


@app.post("/api/jobs/{jid}/cancel")
async def job_cancel(jid: str) -> dict:
    if not S.jobs.cancel(jid):
        raise HTTPException(409, "l'attività non è in corso")
    return {"ok": True}


# -- connections (third-party APIs) -----------------------------------------------------

class ConnIn(BaseModel):
    data: dict[str, Any]


class SecretIn(BaseModel):
    value: str | None = None


class TestIn(BaseModel):
    path: str = ""


class SpecIn(BaseModel):
    text: str | None = None


def _redirect_uri() -> str:
    return AS.load_prefs()["base_url"].rstrip("/") + "/api/oauth/callback"


@app.get("/api/connections")
def connections() -> dict:
    return {"connections": CN.list_public(), "presets": CN.PRESETS, "kinds": CN.KINDS,
            "auth_types": CN.AUTH_TYPES, "secret_fields": CN.SECRET_FIELDS, "redirect_uri": _redirect_uri()}


@app.post("/api/connections")
def create_connection(body: ConnIn) -> dict:
    try:
        return CN.save(body.data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/connections/{cid}")
def update_connection(cid: str, body: ConnIn) -> dict:
    try:
        return CN.save({**body.data, "id": cid}, cid)
    except KeyError:
        raise HTTPException(404, "no such connection")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/connections/{cid}")
def delete_connection(cid: str) -> dict:
    CN.delete(cid)
    return {"ok": True}


@app.put("/api/connections/{cid}/secrets/{field}")
def set_connection_secret(cid: str, field: str, body: SecretIn) -> dict:
    try:
        CN.set_secret(cid, field, body.value)
    except KeyError:
        raise HTTPException(404, "no such connection")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return CN.public(CN.get(cid))


@app.post("/api/connections/{cid}/test")
async def test_connection(cid: str, body: TestIn) -> dict:
    if not CN.exists(cid):
        raise HTTPException(404, "no such connection")
    try:
        return {"ok": True, **(await CN.test_call(cid, body.path, S.db))}
    except Exception as e:
        return {"ok": False, "output": str(e)[:1500]}


@app.post("/api/connections/{cid}/spec")
async def load_connection_spec(cid: str, body: SpecIn) -> dict:
    try:
        return {"ok": True, "spec": await CN.load_spec(cid, body.text)}
    except KeyError:
        raise HTTPException(404, "no such connection")
    except Exception as e:
        raise HTTPException(400, str(e)[:800])


@app.get("/api/connections/{cid}/calls")
def connection_calls(cid: str, limit: int = 100) -> list[dict]:
    return S.db.http_calls(conn=cid, limit=min(limit, 500))


@app.post("/api/connections/{cid}/oauth/start")
def oauth_start(cid: str) -> dict:
    try:
        return {"url": CN.oauth_start(cid, _redirect_uri()), "redirect_uri": _redirect_uri()}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/connections/{cid}/oauth/forget")
def oauth_forget(cid: str) -> dict:
    CN.forget_tokens(cid)
    return {"ok": True}


def _oauth_page(title: str, text: str, ok: bool) -> HTMLResponse:
    import html as _h
    color = "#5fb07a" if ok else "#e0605a"
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>aiFactory</title><body style='background:#0e1418;color:#d8dee3;"
        f"font:15px ui-monospace,monospace;display:grid;place-items:center;height:100vh;margin:0'>"
        f"<div style='border:1px solid {color};padding:24px 32px;max-width:60ch'><b style='color:{color}'>"
        f"{_h.escape(title)}</b><p>{_h.escape(text)}</p></div>", status_code=200 if ok else 400)


@app.get("/api/oauth/callback")
async def oauth_callback(state: str = "", code: str = "", error: str = "", error_description: str = ""):
    if error:
        return _oauth_page("Autorizzazione non riuscita", error_description or error, False)
    try:
        name = await CN.oauth_finish(state, code)
    except Exception as e:
        return _oauth_page("Autorizzazione non riuscita", str(e)[:400], False)
    return _oauth_page("Connessione autorizzata", f"{name}: puoi chiudere questa scheda e tornare al pannello.", True)


@app.get("/api/runs/{rid}/http")
def run_http_calls(rid: str) -> list[dict]:
    return S.db.http_calls(rid=rid, limit=1000)


@app.get("/api/http/{call_id}")
def http_call_detail(call_id: int) -> dict:
    row = S.db.one("SELECT * FROM http_calls WHERE id=?", (call_id,))
    if not row:
        raise HTTPException(404, "no such call")
    f = Path(row["file"] or "").resolve()
    if not f.is_relative_to(C.DATA_DIR.resolve()) or not f.is_file():
        raise HTTPException(404, "record not found")
    return json.loads(f.read_text())


if C.WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=C.WEB_DIST / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        f = (C.WEB_DIST / path).resolve()
        if path and f.is_relative_to(C.WEB_DIST.resolve()) and f.is_file():
            return FileResponse(f)
        return FileResponse(C.WEB_DIST / "index.html")
