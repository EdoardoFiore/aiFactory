"""The project's CI on GitHub: state of the checks of a branch or commit, why they failed, and a watch
after a push.

Read with the user's GitHub token (Impostazioni → Chiavi API), never shown to the browser or the model.
Logs come from GitHub Actions: they are written by the project's code and tools, so they reach agents as
data inside a fenced block, with credential-looking lines masked, never as instructions.
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

import httpx

from . import github as G

_CACHE: dict[str, tuple[float, Any]] = {}
TTL = 45  # seconds: the panel refreshes often, GitHub's rate limit is per hour
TS_RX = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
ANSI_RX = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\^\[\[[0-9;]*m")


def rules() -> dict[str, Any]:
    from .config import limits_config
    r = limits_config().get("ci") or {}
    return {"watch_minutes": int(r.get("watch_minutes", 60)), "poll_s": int(r.get("poll_s", 45)),
            "autofix_max": int(r.get("autofix_max", 1)), "failing_streak": int(r.get("failing_streak", 3))}


async def repo_of(project: dict[str, Any]) -> tuple[str, str] | None:
    from .gitops import _origin
    url = await _origin(Path(project["path"]))
    return G.parse_remote(url) if url else None


async def _get(path: str, params: dict[str, Any] | None = None, ttl: float = TTL) -> Any:
    key = path + repr(sorted((params or {}).items()))
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{G.API}{path}", headers=G._headers(), params=params)
    if r.status_code == 404:
        raise LookupError("non trovato su GitHub (repository privato senza token, o Actions disattivate)")
    if r.status_code in (401, 403):
        need = r.headers.get("x-accepted-github-permissions") or ""
        if need:
            perms = ", ".join(f"{k.strip().capitalize()}: {'Read' if v.strip() == 'read' else v.strip()}"
                              for k, v in (x.split("=", 1) for x in need.split(",") if "=" in x))
            raise PermissionError(f"al token GitHub manca il permesso «{perms}» su questo repository: aggiungilo nelle "
                                  "impostazioni del token su GitHub (Settings → Developer settings → Fine-grained tokens)")
        raise PermissionError(f"GitHub ha rifiutato la richiesta ({r.status_code}): controlla il token")
    r.raise_for_status()
    data = r.json()
    _CACHE[key] = (time.time(), data)
    if len(_CACHE) > 500:
        for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:250]:
            _CACHE.pop(k, None)
    return data


def _run_view(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["id"], "workflow": r.get("name") or "", "file": (r.get("path") or "").split("@")[0],
            "event": r.get("event"), "branch": r.get("head_branch"), "sha": (r.get("head_sha") or "")[:10],
            "status": r.get("status"), "conclusion": r.get("conclusion"), "url": r.get("html_url"),
            "created_at": r.get("created_at"), "title": (r.get("display_title") or "")[:200],
            "attempt": r.get("run_attempt", 1)}


def _state(runs: list[dict[str, Any]]) -> str:
    """One word for a set of workflow runs of the same commit: failure, pending, success, none."""
    if not runs:
        return "none"
    if any(r["conclusion"] in ("failure", "timed_out", "startup_failure", "action_required") for r in runs):
        return "failure"
    if any(r["status"] != "completed" for r in runs):
        return "pending"
    return "success" if all(r["conclusion"] in ("success", "skipped", "neutral") for r in runs) else "failure"


async def overview(project: dict[str, Any], branches: list[str] | None = None) -> dict[str, Any]:
    """Workflows of the default branch (latest runs, failing streak) and the latest state of other branches."""
    from .branches import default_branch
    gh = await repo_of(project)
    if not gh:
        return {"available": False, "reason": "origin non è un repository GitHub"}
    if not G.token():
        return {"available": False, "reason": "serve un token GitHub (Impostazioni → Chiavi API) per leggere la CI"}
    owner, name = gh
    default = await default_branch(Path(project["path"]))
    try:
        data = await _get(f"/repos/{owner}/{name}/actions/runs", {"branch": default, "per_page": 30})
    except (LookupError, PermissionError, httpx.HTTPError) as e:
        return {"available": False, "reason": str(e)[:300]}
    runs = [_run_view(r) for r in data.get("workflow_runs") or []]
    if not runs and not data.get("total_count"):
        return {"available": True, "github": f"{owner}/{name}", "default": default, "workflows": [], "branches": {},
                "state": "none", "warnings": []}
    flows: dict[str, dict[str, Any]] = {}
    for r in runs:  # newest first
        f = flows.setdefault(r["workflow"], {"workflow": r["workflow"], "file": r["file"], "runs": [], "streak": 0,
                                             "_broken": False})
        f["runs"].append(r)
    R = rules()
    warnings = []
    for f in flows.values():
        done = [r for r in f["runs"] if r["status"] == "completed"]
        streak = 0
        for r in done:
            if r["conclusion"] in ("failure", "timed_out", "startup_failure"):
                streak += 1
            else:
                break
        f["streak"] = streak
        f["last"] = f["runs"][0]
        f["runs"] = f["runs"][:8]
        f.pop("_broken", None)
        if streak >= R["failing_streak"]:
            warnings.append(f"il workflow «{f['workflow']}» fallisce da {streak} run di fila su {default}")
    latest_sha = runs[0]["sha"] if runs else ""
    state = _state([r for r in runs if r["sha"] == latest_sha])
    out_br: dict[str, Any] = {}
    for b in (branches or [])[:20]:
        try:
            d = await _get(f"/repos/{owner}/{name}/actions/runs", {"branch": b, "per_page": 10})
        except (LookupError, PermissionError, httpx.HTTPError):
            continue
        rs = [_run_view(r) for r in d.get("workflow_runs") or []]
        if rs:
            sha = rs[0]["sha"]
            out_br[b] = {"state": _state([r for r in rs if r["sha"] == sha]), "sha": sha, "url": rs[0]["url"],
                         "failed": [r["workflow"] for r in rs if r["sha"] == sha and r["conclusion"] == "failure"]}
    return {"available": True, "github": f"{owner}/{name}", "default": default, "state": state,
            "workflows": sorted(flows.values(), key=lambda f: (-f["streak"], f["workflow"])), "branches": out_br,
            "warnings": warnings}


async def commit_state(project: dict[str, Any], sha: str) -> dict[str, Any]:
    """The workflow runs of one commit: {state, runs}."""
    gh = await repo_of(project)
    if not gh or not G.token():
        return {"state": "unknown", "runs": []}
    data = await _get(f"/repos/{gh[0]}/{gh[1]}/actions/runs", {"head_sha": sha, "per_page": 30}, ttl=10)
    runs = [_run_view(r) for r in data.get("workflow_runs") or []]
    return {"state": _state(runs), "runs": runs}


def _clean(text: str) -> list[str]:
    from .codeview import SECRET_LINE
    from .secretscan import match_line
    out = []
    for ln in text.splitlines():
        ln = ANSI_RX.sub("", TS_RX.sub("", ln)).rstrip()
        if SECRET_LINE.search(ln) or match_line(ln):
            ln = "[riga nascosta: sembra contenere una credenziale]"
        out.append(ln[:400])
    return out


def _excerpt(lines: list[str], max_lines: int = 160) -> str:
    """The end of the failing step: the lines around the first ##[error], or the last lines."""
    err = next((i for i, ln in enumerate(lines) if "##[error]" in ln), None)
    if err is None:
        return "\n".join(lines[-max_lines:])
    start = max(0, err - max_lines + 20)
    return "\n".join(lines[start:err + 20])


async def failures(project: dict[str, Any], run_id: int | None = None, branch: str | None = None) -> dict[str, Any]:
    """Why a workflow run failed: its failed jobs and steps with an excerpt of each log. Without run_id, the
    latest failed run of `branch` (default branch if omitted)."""
    from .branches import default_branch
    gh = await repo_of(project)
    if not gh:
        raise ValueError("origin non è un repository GitHub")
    if not G.token():
        raise ValueError("serve un token GitHub (Impostazioni → Chiavi API)")
    owner, name = gh
    if not run_id:
        br = branch or await default_branch(Path(project["path"]))
        data = await _get(f"/repos/{owner}/{name}/actions/runs", {"branch": br, "status": "failure", "per_page": 1},
                          ttl=10)
        rs = data.get("workflow_runs") or []
        if not rs:
            raise ValueError(f"nessun run fallito della CI su {br}")
        run = rs[0]
    else:
        run = await _get(f"/repos/{owner}/{name}/actions/runs/{int(run_id)}", ttl=10)
    jobs = await _get(f"/repos/{owner}/{name}/actions/runs/{run['id']}/jobs", {"per_page": 50}, ttl=10)
    out = []
    for j in jobs.get("jobs") or []:
        if j.get("conclusion") not in ("failure", "timed_out"):
            continue
        steps = [s for s in j.get("steps") or [] if s.get("conclusion") in ("failure", "timed_out")]
        log = ""
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
                r = await c.get(f"{G.API}/repos/{owner}/{name}/actions/jobs/{j['id']}/logs", headers=G._headers())
            if r.status_code == 200:
                log = _excerpt(_clean(r.text[-400_000:]))
        except httpx.HTTPError:
            log = ""
        out.append({"job": j.get("name"), "job_id": j["id"], "url": j.get("html_url"),
                    "steps": [s.get("name") for s in steps], "log": log[:20000]})
    return {"run": _run_view(run), "failed_jobs": out, "workflow_file": _run_view(run)["file"]}


# -- watching a branch after a push ------------------------------------------------------------------

async def watch(job: Any, db: Any, bus: Any, project: dict[str, Any], branch: str, sha: str, rid: str | None,
                on_failure: Any = None) -> dict[str, Any]:
    """Poll the CI of one commit until every workflow run is done (or the watch time ends). The result is
    saved with the run's follow-ups and published as a `followup` event (`what: ci`)."""
    R = rules()
    end = time.time() + R["watch_minutes"] * 60
    seen = False
    job.step(f"CI di {branch} @ {sha[:10]}: in attesa dei workflow")
    st: dict[str, Any] = {"state": "unknown", "runs": []}
    while time.time() < end:
        try:
            st = await commit_state(project, sha)
        except (httpx.HTTPError, LookupError, PermissionError) as e:
            job.log(f"GitHub: {e}")
            st = {"state": "unknown", "runs": []}
        if st["runs"]:
            seen = True
            job.step(f"CI {st['state']}: " + ", ".join(f"{r['workflow']} {r['conclusion'] or r['status']}" for r in st["runs"]))
            if st["state"] in ("success", "failure"):
                break
        elif time.time() > end - (R["watch_minutes"] * 60 - 300) and not seen:
            st = {"state": "none", "runs": []}  # nothing started in 5 minutes: no CI for this push
            break
        await asyncio.sleep(R["poll_s"])
    res = {"state": st["state"] if st["runs"] or st["state"] == "none" else "timeout", "branch": branch, "sha": sha,
           "runs": st["runs"], "checked_at": time.time()}
    if rid:
        from .followups import _save
        _save(rid, {"ci": res})
        bus.publish(rid, "followup", None, what="ci", state=res["state"], branch=branch,
                    failed=[r["workflow"] for r in res["runs"] if r["conclusion"] == "failure"])
    if res["state"] == "failure" and on_failure:
        await on_failure(res)
    return res


def start_watch(jobs: Any, db: Any, bus: Any, project: dict[str, Any], branch: str, sha: str, rid: str | None,
                runner: Any = None) -> dict[str, Any] | None:
    """A job watching the CI of a pushed commit; with the project's `ci_autofix` on, a failure starts the
    ci-fix pipeline on the branch (at most `ci.autofix_max` times per branch)."""
    if not G.token():
        return None

    async def on_failure(res: dict[str, Any]) -> None:
        st = (project.get("settings") or {})
        if str(st.get("ci_autofix", "")).lower() != "true" or not runner:
            return
        done = db.one("SELECT COUNT(*) AS n FROM runs WHERE project_id=? AND pipeline='ci-fix' AND inputs LIKE ?",
                      (project["id"], f'%"branch": "{branch}"%'))
        if (done or {}).get("n", 0) >= rules()["autofix_max"]:
            if rid:
                bus.publish(rid, "followup", None, what="ci_autofix_skipped", branch=branch)
            return
        fix = await runner.start(project["id"], "ci-fix", {"branch": branch}, allow_extra_branch=True)
        if rid:
            bus.publish(rid, "followup", None, what="ci_autofix", branch=branch, fix_run=fix)

    return jobs.start("ci", f"CI · {branch} · {project['name']}",
                      lambda j: watch(j, db, bus, project, branch, sha, rid, on_failure),
                      project_id=project["id"], meta={"branch": branch, "sha": sha, "run_id": rid})


# Set by the server at startup: the watch needs the job registry, the bus and the runner.
CONTEXT: dict[str, Any] = {}


async def after_push(project: dict[str, Any], branch: str) -> dict[str, Any] | None:
    """Watch the CI of a branch just pushed to origin (called by PRs, git operations and pipelines)."""
    if not CONTEXT or not G.token():
        return None
    from .workspace import git
    sha = (await git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=Path(project["path"]),
                     check=False)).strip()
    if not sha:
        return None
    db = CONTEXT["db"]
    row = db.one("SELECT id FROM runs WHERE project_id=? AND branch=? ORDER BY created_at DESC", (project["id"], branch))
    if not row:  # a branch a run updates in place (sync-branch, ci-fix): the run that made it
        row = db.one("SELECT id FROM runs WHERE project_id=? AND inputs LIKE ? ORDER BY created_at DESC",
                     (project["id"], f'%"branch": "{branch}"%'))
    active = [j for j in CONTEXT["jobs"].list(50, project["id"], active=True) if j["kind"] == "ci"
              and sha in (j.get("meta") or "")]
    if active:
        return active[0]
    return start_watch(CONTEXT["jobs"], db, CONTEXT["bus"], project, branch, sha, row["id"] if row else None,
                       CONTEXT.get("runner"))
