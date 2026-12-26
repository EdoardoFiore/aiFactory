"""What comes after a run that committed to a branch: a pull request and the project's commands.

- Pull request: push the run's branch `factory/<run>` to the project's GitHub remote and open a PR
  with the title and body the approver wrote. Started only by a human (panel, Telegram, an approved
  assistant card), never merged.
- Commands: when a run changes build files (manifests, lockfiles, CI, Dockerfile) or the project has
  no test command yet (a project created from nothing), the same rule-based detection the Projects
  page uses reads the branch, in a detached worktree, and the differences from the project's
  settings are offered for one-click approval. Detection reads files only: nothing is executed.

State per run is kept in DATA_DIR/runs/<run>/followups.json and announced as `followup` events.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from . import github as GH
from . import workspace as W
from .config import DATA_DIR

BUILD_RX = re.compile(
    r"(^|/)(pyproject\.toml|setup\.(py|cfg)|requirements[\w.-]*\.txt|Pipfile(\.lock)?|poetry\.lock|uv\.lock|"
    r"package(-lock)?\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?|Cargo\.(toml|lock)|go\.(mod|sum)|"
    r"composer\.(json|lock)|Gemfile(\.lock)?|pom\.xml|build\.gradle(\.kts)?|Makefile|Dockerfile|"
    r"docker-compose\.ya?ml|compose\.ya?ml|\.gitlab-ci\.yml|tox\.ini|noxfile\.py)$|^\.github/workflows/")
SETTING_KEYS = ("sandbox_image", "install_command", "test_command", "lint_command", "typecheck_command", "build_command")


def _file(rid: str) -> Path:
    return DATA_DIR / "runs" / rid / "followups.json"


def load(rid: str) -> dict[str, Any]:
    try:
        return json.loads(_file(rid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(rid: str, patch: dict[str, Any]) -> dict[str, Any]:
    d = {**load(rid), **patch}
    f = _file(rid)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return d


def _artifact(rid: str, name: str) -> Any:
    p = DATA_DIR / "runs" / rid / "artifacts" / name
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.suffix == ".json" else p.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _simulated(run: dict[str, Any]) -> bool:
    lim = run.get("limits") or {}
    if isinstance(lim, str):
        try:
            lim = json.loads(lim)
        except ValueError:
            lim = {}
    return bool(lim.get("mock"))


def settings_diff(suggestions: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """The detected values that are missing from, or different in, the project's settings."""
    out = {k: suggestions[k] for k in SETTING_KEYS if suggestions.get(k) and suggestions[k] != settings.get(k)}
    have = {c.get("name"): c for c in settings.get("components") or []}
    comps = [c for c in suggestions.get("components") or [] if have.get(c.get("name")) != c]
    if comps:
        out["components"] = comps
    return out


class Followups:
    def __init__(self, db: Any, bus: Any, jobs: Any, prepare: Any = None):
        self.db, self.bus, self.jobs = db, bus, jobs
        self.prepare = prepare  # async (project_id) -> job: the Projects page's "Prepara sandbox"
        self.previews: Any = None  # factory.preview.Previews
        self._tasks: set[asyncio.Task] = set()
        self._pr_checked: dict[str, float] = {}  # run → last look at GitHub for its PR

    # -- after every run ----------------------------------------------------------------
    async def after_run(self, rid: str, status: str) -> None:
        run = self.db.get_run(rid)
        issue_run = bool(run and status == "done" and (run.get("inputs") or {}).get("issue"))
        if not run or status != "done" or not run.get("branch") or not run.get("project_id"):
            if issue_run:  # a verdict without commits still has a comment to offer for its issue
                self.bus.publish(rid, "followup", None, what="ready")
            return
        project = self.db.get_project(run["project_id"])
        if not project:
            return
        repo = Path(project["path"])
        base, branch = run.get("base_commit"), run["branch"]
        ahead = (await W.git("rev-list", "--count", f"{base}..{branch}", cwd=repo, check=False)).strip()
        if not ahead or ahead == "0":
            if issue_run:
                self.bus.publish(rid, "followup", None, what="ready")
            return
        changed = (await W.git("diff", "--name-only", f"{base}...{branch}", cwd=repo, check=False)).split()
        build = sorted({f for f in changed if BUILD_RX.search(f)})
        _save(rid, {"commits": int(ahead), "changed": len(changed), "build_files": build[:30]})
        if build or not (project.get("settings") or {}).get("test_command"):
            self.jobs.start("detect", f"Comandi dal branch · {project['name']}",
                            lambda job: self._detect(job, rid, project, branch, build), project_id=project["id"],
                            meta={"run_id": rid})
        self.bus.publish(rid, "followup", None, what="ready")

    async def _detect(self, job: Any, rid: str, project: dict[str, Any], branch: str, build: list[str]) -> dict:
        from .detect import detect
        w = None
        try:
            job.step(f"copia separata di {branch} (sola lettura)")
            w = await W.create(f"detect-{job.id}", Path(project["path"]), "read", branch)
            job.step("lettura di CI e manifest (nessun codice eseguito)")
            det = await asyncio.to_thread(detect, w["ws"])
        finally:
            if w:
                await W.remove(w["ws"], w["source"])
        fresh = self.db.get_project(project["id"]) or project
        diff = settings_diff(det.get("suggestions") or {}, fresh.get("settings") or {})
        _save(rid, {"detect": {"branch": branch, "suggestions": diff, "evidence": det.get("evidence") or [],
                               "notes": det.get("notes") or [], "build_files": build, "applied": False}})
        job.step(f"{len(diff)} impostazioni nuove o diverse" if diff else "le impostazioni corrispondono già")
        self.bus.publish(rid, "followup", None, what="detect", count=len(diff))
        return {"run_id": rid, "suggestions": diff}

    # -- commands ---------------------------------------------------------------------------
    async def apply_detect(self, rid: str, prepare: bool = False) -> dict[str, Any]:
        from . import projects as P
        run = self.db.get_run(rid)
        d = load(rid).get("detect") or {}
        if not run or not d.get("suggestions"):
            raise ValueError("nessuna impostazione proposta per questo run")
        if d.get("applied"):
            raise ValueError("impostazioni già applicate")
        project = self.db.get_project(run["project_id"])
        if not project:
            raise ValueError("progetto non trovato")
        st = dict(project.get("settings") or {})
        sug = d["suggestions"]
        new = {k: v for k, v in sug.items() if k != "components"}
        comps = sug.get("components") or []
        names = {c.get("name") for c in comps}
        st.update(new)
        if comps:
            st["components"] = [c for c in st.get("components") or [] if c.get("name") not in names] + comps
        self.db.update_project_settings(project["id"], P.clean_settings(st))
        d["applied"] = True
        out: dict[str, Any] = {"project_id": project["id"], "applied": sorted(sug)}
        if prepare and self.prepare:
            out["job"] = await self.prepare(project["id"])
        _save(rid, {"detect": d})
        self.bus.publish(rid, "followup", None, what="applied")
        return out

    # -- pull request -------------------------------------------------------------------
    async def pr_info(self, rid: str) -> dict[str, Any]:
        run = self.db.get_run(rid)
        saved = load(rid)
        out: dict[str, Any] = {"available": False, "reason": None, "pr": saved.get("pr")}
        if not run:
            return {**out, "reason": "run non trovato"}
        project = self.db.get_project(run.get("project_id") or "")
        if not run.get("branch") or not project:
            return {**out, "reason": "il run non ha un branch"}
        if run["status"] != "done":
            return {**out, "reason": "il run non è concluso"}
        if _simulated(run):
            return {**out, "reason": "run simulato: il codice è finto, niente PR"}
        repo = Path(project["path"])
        branch = run["branch"]
        origin = (await W.git("remote", "get-url", "origin", cwd=repo, check=False)).strip()
        gh = GH.parse_remote(origin)
        if gh and GH.token():
            # a PR opened elsewhere (Progetti → Branch, the assistant, GitHub itself), or one whose state changed
            saved = await self._sync_pr(rid, saved, gh, branch)
            out["pr"] = saved.get("pr")
        if not (await W.git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=repo, check=False)).strip():
            return {**out, "reason": "il branch non c'è più (unito o eliminato)"}
        ahead = (await W.git("rev-list", "--count", f"{run['base_commit']}..{branch}", cwd=repo,
                             check=False)).strip()
        if not ahead or ahead == "0":
            return {**out, "reason": "nessun commit sul branch"}
        from .branches import default_branch
        default = await default_branch(repo)
        try:  # exit 0: every commit of the branch is in the default branch already (merged outside the run)
            await W.git("merge-base", "--is-ancestor", branch, default, cwd=repo)
            merged = True
        except RuntimeError:
            merged = False
        if merged:
            return {**out, "reason": f"già unito in {default}", "merged_into": default}
        if not gh:
            return {**out, "reason": "il repository non ha un remote GitHub (origin)"}
        if not GH.token():
            return {**out, "reason": "manca GITHUB_TOKEN (Impostazioni → Chiavi API)"}
        approve = _artifact(rid, "approve.json") or {}
        subject = (await W.git("log", "-1", "--format=%s", run["branch"], cwd=repo, check=False)).strip()
        title = approve.get("pr_title") or subject or f"aiFactory: {run['pipeline']} {rid}"
        spec = (_artifact(rid, "speckit.json") or {}).get("dir")
        body = (approve.get("pr_body") or "").strip()
        if not body:
            report = (DATA_DIR / "runs" / rid / "REPORT.md")
            body = report.read_text(encoding="utf-8")[:20000] if report.is_file() else ""
        issue = (run.get("inputs") or {}).get("issue")
        if issue and not re.search(rf"(?i)\b(fix(es|ed)?|close[sd]?|resolve[sd]?) #{int(issue)}\b", body):
            body += f"\n\nFixes #{int(issue)}"  # merging the PR closes the issue it fixes
        body += ("\n\n---\n" + (f"Specifica: `{spec}/`  \n" if spec else "")
                 + f"Creata da aiFactory, run `{rid}` (branch `{run['branch']}`, costo ${run.get('cost_usd') or 0:.2f}).")
        return {**out, "available": not saved.get("pr"), "owner": gh[0], "repo": gh[1], "branch": run["branch"],
                "commits": int(ahead), "title": title, "body": body,
                "reason": "PR già aperta" if saved.get("pr") else None}

    async def _sync_pr(self, rid: str, saved: dict[str, Any], gh: tuple[str, str], branch: str) -> dict[str, Any]:
        """The run's PR as GitHub has it, looked up at most once a minute per run."""
        import time
        now = time.time()
        if now - self._pr_checked.get(rid, 0) < 60:
            return saved
        self._pr_checked[rid] = now
        try:
            found = await GH.find_pr(gh[0], gh[1], branch)
        except Exception:  # offline or rate limited: keep what is known
            return saved
        old = saved.get("pr") or {}
        if found and (found.get("number") != old.get("number") or found.get("state") != old.get("state")
                      or found.get("merged") != old.get("merged")):
            saved = _save(rid, {"pr": {**old, **found}})
            self.bus.publish(rid, "followup", None, what="pr_state", number=found["number"], state=found["state"])
        return saved

    def open_pr(self, rid: str, draft: bool = False) -> dict[str, Any]:
        """Start a job that pushes the branch and opens the PR. Raises ValueError when it cannot."""
        run = self.db.get_run(rid)
        if not run:
            raise ValueError("run non trovato")
        if any((j.get("meta") or "").find(rid) >= 0 for j in self.jobs.list(20, run.get("project_id"), active=True)
               if j["kind"] == "pr"):
            raise ValueError("PR già in preparazione")

        async def work(job: Any) -> dict[str, Any]:
            try:
                return await attempt(job)
            except Exception as e:
                self.bus.publish(rid, "followup", None, what="pr_failed", error=str(e)[:300])
                raise

        async def attempt(job: Any) -> dict[str, Any]:
            info = await self.pr_info(rid)
            if not info["available"]:
                raise RuntimeError(info["reason"] or "PR non disponibile")
            owner, repo, branch = info["owner"], info["repo"], info["branch"]
            project = self.db.get_project(run["project_id"])
            url = f"https://github.com/{owner}/{repo}.git"
            job.step(f"push di {branch} su {owner}/{repo}")
            await GH.push_branch(Path(project["path"]), url, branch, job.log)
            meta = await GH.repo_info(owner, repo)
            pr = await GH.find_pr(owner, repo, branch)
            if pr and pr["state"] == "open":
                job.step(f"PR già aperta: #{pr['number']}")
            else:
                job.step(f"apertura della PR verso {meta['default_branch']}" + (" (bozza)" if draft else ""))
                pr = await GH.create_pr(owner, repo, branch, meta["default_branch"], info["title"], info["body"], draft)
            _save(rid, {"pr": pr})
            self.bus.publish(rid, "followup", None, what="pr", url=pr["url"], number=pr["number"])
            job.step(f"PR #{pr['number']}: {pr['url']}")
            from .ci import after_push
            if await after_push(project, branch):
                job.step("controllo della CI su GitHub avviato (Monitor → Attività)")
            return pr

        return self.jobs.start("pr", f"Apri PR · {rid}", work, project_id=run.get("project_id"),
                               meta={"run_id": rid})

    async def issue_info(self, rid: str) -> dict[str, Any] | None:
        """The comment a run drafted for the GitHub issue it worked on, and whether it can be posted.
        None when the run is not about an issue."""
        run = self.db.get_run(rid)
        n = ((run or {}).get("inputs") or {}).get("issue")
        if not run or not n:
            return None
        saved = load(rid).get("issue_comment") or {}
        text = ((_artifact(rid, "approve.json") or {}).get("issue_comment") or "").strip()
        out: dict[str, Any] = {"number": int(n), "available": False, "posted": saved or None, "text": text,
                               "reason": None}
        if run["status"] in ("queued", "running", "waiting"):
            return {**out, "reason": "il run è in corso"}
        if saved:
            return {**out, "reason": "commento già pubblicato"}
        if not text:
            return {**out, "reason": "il run non ha scritto un commento"}
        project = self.db.get_project(run.get("project_id") or "")
        gh = await GH.project_repo(project) if project else None
        if not gh:
            return {**out, "reason": "il repository non ha un remote GitHub (origin)"}
        if not GH.token():
            return {**out, "reason": "manca GITHUB_TOKEN (Impostazioni → Chiavi API)"}
        pr = load(rid).get("pr") or {}
        if pr.get("url"):
            text += f"\n\nPull request: {pr['url']}"
        return {**out, "available": True, "owner": gh[0], "repo": gh[1], "text": text}

    def comment_issue(self, rid: str) -> dict[str, Any]:
        """Post the run's comment on its issue as a job (only after a human asked for it)."""
        run = self.db.get_run(rid)
        if not run:
            raise ValueError("run non trovato")

        async def work(job: Any) -> dict[str, Any]:
            info = await self.issue_info(rid)
            if not info or not info["available"]:
                raise RuntimeError((info or {}).get("reason") or "commento non disponibile")
            job.step(f"commento sulla issue #{info['number']} di {info['owner']}/{info['repo']}")
            res = await GH.comment_issue(info["owner"], info["repo"], info["number"],
                                         info["text"] + f"\n\n---\nScritto da aiFactory, run `{rid}`.")
            _save(rid, {"issue_comment": {"url": res["url"], "at": __import__("time").time()}})
            self.bus.publish(rid, "followup", None, what="issue_comment", url=res["url"], number=info["number"])
            job.step(f"pubblicato: {res['url']}")
            return res

        return self.jobs.start("issue", f"Commenta issue · {rid}", work, project_id=run.get("project_id"),
                               meta={"run_id": rid})

    async def preview_plan(self, rid: str) -> dict[str, Any]:
        run = self.db.get_run(rid)
        project = self.db.get_project((run or {}).get("project_id") or "")
        if not run or not project or not run.get("branch"):
            return {"available": False, "reason": "il run non ha un branch"}
        if not self.previews:
            return {"available": False, "reason": "anteprime non disponibili"}
        return await self.previews.plan(project, run["branch"])

    async def start_preview(self, rid: str) -> dict[str, Any]:
        run = self.db.get_run(rid)
        project = self.db.get_project((run or {}).get("project_id") or "")
        if not run or not project or not run.get("branch") or not self.previews:
            raise ValueError("anteprima non disponibile per questo run")
        cur = load(rid).get("preview") or {}
        if cur.get("status") == "ready" and any(j["id"] == cur.get("job_id") for j in self.previews.active()):
            raise ValueError(f"anteprima già accesa: {cur.get('url')}")
        return await self.previews.start(project, run["branch"], rid)

    async def state(self, rid: str) -> dict[str, Any]:
        d = load(rid)
        prev = d.get("preview") or None
        if prev and prev.get("status") == "ready" and self.previews and \
                not any(j["id"] == prev.get("job_id") for j in self.previews.active()):
            prev = {**prev, "status": "stopped"}  # the server restarted, or the job was stopped
        branch = None
        run = self.db.get_run(rid)
        proj = self.db.get_project((run or {}).get("project_id") or "")
        if run and proj and run.get("branch") and d.get("commits"):
            try:
                from .branches import overview
                ov = await overview(self.db, proj)
                me = next((b for b in ov["branches"] if b["name"] == run["branch"]), None)
                if me:
                    branch = {"state": me.get("state"), "overlaps": me.get("overlaps") or [], "behind": me.get("behind"),
                              "open": ov["counts"]["open"], "limit": ov["rules"]["max_open"]}
            except Exception:  # the overview is a hint: never break the after-run panel
                branch = None
        return {"pr": await self.pr_info(rid), "issue": await self.issue_info(rid), "detect": d.get("detect"),
                "commits": d.get("commits"), "branch": branch,
                "ci": d.get("ci"),
                "build_files": d.get("build_files") or [], "preview": prev,
                "preview_plan": await self.preview_plan(rid) if d.get("commits") else None}
