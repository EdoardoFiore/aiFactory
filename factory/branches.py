"""Branches of a project at a glance, and the rules that keep them few.

Every write run works on its own branch `factory/<run>`. This module reads the repository (local refs only,
nothing executed from it, no network unless a fetch is asked) and says, for each branch:

- where it starts (the default branch, or the branch of the run it continues: stacked work);
- how far it is ahead of / behind the default branch, and whether its changes are already there
  (a merge, a fast-forward, or a squash merge: checked by merging virtually with `git merge-tree`);
- the run that made it, its pull request, whether a run is working on it now;
- the files it shares with other open branches (they will conflict when both are merged).

From that each branch gets one state and one suggested action, and the project gets warnings: too many
open branches, branches left behind, overlapping changes. Deleting is only for the factory's own branches,
never for one a run is using, always asked by the user (local, and on origin only when asked too).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from . import workspace as W
from .config import limits_config

FACTORY = "factory/"
ACTIVE_RUN = ("pending", "queued", "running", "waiting", "paused")
BRANCH_RX = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")


def rules() -> dict[str, Any]:
    c = limits_config().get("branches") or {}
    return {"max_open": int(c.get("max_open_per_project", 6)), "stale_days": int(c.get("stale_days", 21)),
            "stale_behind": int(c.get("stale_behind", 50)), "block_over_max": bool(c.get("block_over_max", True))}


async def _g(repo: Path, *args: str) -> str:
    return await W.git(*args, cwd=repo, check=False)


async def default_branch(repo: Path) -> str:
    """origin's default branch if known, else the checked-out branch, else main/master."""
    ref = (await _g(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")).strip()
    if ref.startswith("origin/"):
        name = ref[len("origin/"):]
        if (await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")).strip():
            return name
    cur = (await _g(repo, "symbolic-ref", "--short", "HEAD")).strip()
    if cur and not cur.startswith(FACTORY):
        return cur
    for name in ("main", "master", "trunk", "develop"):
        if (await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")).strip():
            return name
    return cur or "main"


async def _in_default(repo: Path, default: str, br: str, ahead: int) -> str | None:
    """How the branch's changes are already in the default branch: merged, squash, or None."""
    if ahead == 0:
        return "merged"
    tree = (await _g(repo, "merge-tree", "--write-tree", default, br)).split("\n", 1)[0].strip()
    base_tree = (await _g(repo, "rev-parse", f"{default}^{{tree}}")).strip()
    if tree and base_tree and tree == base_tree:
        return "squash"  # merging it would change nothing: its content is already there
    return None


def _title(run: dict[str, Any] | None) -> str:
    if not run:
        return ""
    try:
        inputs = json.loads(run.get("inputs") or "{}")
    except ValueError:
        inputs = {}
    for k in ("request", "idea", "topic", "goal", "spec"):
        v = str(inputs.get(k) or "").strip()
        if v:
            return v.splitlines()[0][:120]
    return run.get("pipeline") or ""


def _limits(run: dict[str, Any]) -> dict[str, Any]:
    try:
        return json.loads(run.get("limits") or "{}")
    except ValueError:
        return {}


async def overview(db: Any, project: dict[str, Any]) -> dict[str, Any]:
    repo = Path(project["path"])
    if not await W.is_git_repo(repo):
        return {"git": False, "branches": [], "warnings": ["il progetto non è un repository git"]}
    R = rules()
    default = await default_branch(repo)
    fmt = "%(refname:short)|%(objectname)|%(committerdate:unix)|%(authorname)|%(subject)|%(upstream:short)"
    rows = (await _g(repo, "for-each-ref", "--sort=-committerdate", f"--format={fmt}", "refs/heads/")).splitlines()
    remote = set((await _g(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/")).split())
    in_worktree: set[str] = set()
    for line in (await _g(repo, "worktree", "list", "--porcelain")).splitlines():
        if line.startswith("branch refs/heads/"):
            in_worktree.add(line[len("branch refs/heads/"):])
    runs = {r["branch"]: r for r in db.query(
        "SELECT id,pipeline,status,inputs,limits,branch,base_commit,created_at,finished_at,cost_usd FROM runs "
        "WHERE project_id=? AND branch IS NOT NULL", (project["id"],))}
    resumed = {str(_limits(r).get("resume_from")): r["id"] for r in runs.values() if _limits(r).get("resume_from")}
    by_id = {r["id"]: r for r in runs.values()}
    now = time.time()
    out: list[dict[str, Any]] = []
    for line in rows:
        name, sha, ts, author, subject, upstream = (line.split("|", 5) + [""] * 6)[:6]
        if not name:
            continue
        b: dict[str, Any] = {"name": name, "sha": sha[:10], "date": int(ts or 0), "author": author,
                             "subject": subject[:160], "factory": name.startswith(FACTORY),
                             "default": name == default, "on_origin": f"origin/{name}" in remote,
                             "checked_out": name in in_worktree}
        if name == default:
            b["state"] = "default"
            out.append(b)
            continue
        counts = (await _g(repo, "rev-list", "--left-right", "--count", f"{default}...{name}")).split()
        behind, ahead = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
        b.update(ahead=ahead, behind=behind)
        b["in_default"] = await _in_default(repo, default, name, ahead)
        run = runs.get(name)
        if run:
            inputs = json.loads(run.get("inputs") or "{}")
            base = str(inputs.get("base") or inputs.get("branch") or "").strip()
            prev = str(inputs.get("previous") or "").strip()
            b["run"] = {"id": run["id"], "pipeline": run["pipeline"], "status": run["status"], "title": _title(run),
                        "cost_usd": round(float(run.get("cost_usd") or 0), 4), "created_at": run["created_at"]}
            parent = (by_id.get(prev) or {}).get("branch") or (base if base and base != default else "")
            b["parent"] = parent or default
            if run["id"] in resumed:
                b["resumed_by"] = resumed[run["id"]]
            from .followups import load
            pr = (load(run["id"]).get("pr") or {})
            if pr.get("url"):
                b["pr"] = {"number": pr.get("number"), "url": pr["url"], "state": pr.get("state"),
                           "draft": bool(pr.get("draft")), "merged": bool(pr.get("merged"))}
        else:
            b["parent"] = default
        if b["parent"] != default:  # stacked: compare with the branch it continues
            pc = (await _g(repo, "rev-list", "--left-right", "--count", f"{b['parent']}...{name}")).split()
            if len(pc) == 2:
                b["parent_behind"], b["parent_ahead"] = int(pc[0]), int(pc[1])
        files = [f for f in (await _g(repo, "diff", "--name-only", f"{default}...{name}")).splitlines() if f]
        b["files"] = files[:400]
        b["files_count"] = len(files)
        b["age_days"] = round((now - b["date"]) / 86400, 1) if b["date"] else None
        _classify(b, R)
        out.append(b)
    open_ = [b for b in out if b.get("state") in ("working", "review", "pr", "stale", "unfinished")]
    _overlaps(open_)
    for b in out:  # a branch whose parent is already in the default branch should now target it
        par = next((x for x in out if x["name"] == b.get("parent")), None)
        if par and par.get("state") == "merged" and b.get("state") in ("review", "pr", "stale"):
            b.setdefault("notes", []).append(f"il branch da cui parte ({par['name']}) è già unito: confrontalo con "
                                             f"{default} (PR verso {default})")
    warnings = []
    own_open = [b for b in open_ if b["factory"]]
    if len(own_open) > R["max_open"]:
        warnings.append(f"{len(own_open)} branch della fabbrica aperti (limite {R['max_open']}): unisci o chiudi "
                        "quelli finiti prima di avviarne altri")
    clash = [b for b in open_ if b.get("overlaps")]
    if clash:
        warnings.append(f"{len(clash)} branch aperti modificano gli stessi file: unirli uno dopo l'altro darà "
                        "conflitti, conviene finirne uno alla volta")
    stale = [b for b in out if b.get("state") == "stale"]
    if stale:
        warnings.append(f"{len(stale)} branch rimasti indietro o fermi da tempo: aggiornali o chiudili")
    clean = [b for b in out if b.get("action") == "delete"]
    return {"git": True, "default": default, "rules": R, "branches": out, "warnings": warnings,
            "counts": {"open": len(own_open), "cleanup": len(clean), "total": len(out) - 1}}


def _classify(b: dict[str, Any], R: dict[str, Any]) -> None:
    """One state and one suggested action per branch."""
    run, st = b.get("run"), (b.get("run") or {}).get("status")
    notes: list[str] = b.setdefault("notes", [])
    if run and st in ACTIVE_RUN or b["checked_out"] and b["factory"]:
        b["state"], b["action"] = "working", None
        return
    if b.get("pr", {}).get("merged") or b["in_default"]:
        b["state"], b["action"] = "merged", "delete" if b["factory"] else None
        notes.append("già nel branch principale" + (" (merge squash)" if b["in_default"] == "squash" else ""))
        return
    if b.get("resumed_by"):
        b["state"], b["action"] = "superseded", "delete" if b["factory"] else None
        notes.append(f"ripreso nel run {b['resumed_by']}: questo branch è la copia interrotta")
        return
    if run and st in ("failed", "cancelled", "budget_exceeded", "interrupted", "rejected"):
        b["state"], b["action"] = "unfinished", "decide"
        notes.append(f"run {st}: lavoro non concluso sul branch")
    elif b.get("pr", {}).get("state") == "open":
        b["state"], b["action"] = "pr", "merge"
    elif not b["factory"]:
        b["state"], b["action"] = "other", None
    else:
        b["state"], b["action"] = "review", "pr"
    if b["state"] in ("review", "pr", "other") and (
            (b.get("age_days") or 0) > R["stale_days"] or b.get("behind", 0) > R["stale_behind"]):
        if b["state"] != "other":
            b["state"] = "stale"
        notes.append(f"indietro di {b.get('behind', 0)} commit, ultimo commit {int(b.get('age_days') or 0)} giorni fa")


def _overlaps(open_: list[dict[str, Any]]) -> None:
    for b in open_:
        mine = set(b.get("files") or [])
        hits = []
        for o in open_:
            if o is b or o.get("parent") == b["name"] or b.get("parent") == o["name"]:
                continue  # stacked branches share files on purpose
            common = mine & set(o.get("files") or [])
            if common:
                hits.append({"branch": o["name"], "files": sorted(common)[:8], "count": len(common)})
        if hits:
            b["overlaps"] = hits


async def guard(db: Any, project: dict[str, Any] | None, pipeline: dict[str, Any]) -> dict[str, Any]:
    """Before a run that makes a branch: {ok, message, open}. Over the limit it is not ok (unless allowed)."""
    if not project or pipeline.get("workspace") != "write" or pipeline.get("updates_branch"):
        return {"ok": True, "open": None}  # updates_branch: works on an existing branch, adds none
    try:
        ov = await overview(db, project)
    except Exception:  # never block a run because the overview failed
        return {"ok": True, "open": None}
    if not ov.get("git"):
        return {"ok": True, "open": None}
    n, R = ov["counts"]["open"], ov["rules"]
    msg = None
    if n >= R["max_open"]:
        msg = (f"il progetto ha già {n} branch della fabbrica aperti (limite {R['max_open']}): unisci o chiudi "
               f"quelli finiti (Progetti → Branch, {ov['counts']['cleanup']} da ripulire) o avvia comunque")
    return {"ok": msg is None or not R["block_over_max"], "message": msg, "open": n, "limit": R["max_open"]}


async def delete(db: Any, project: dict[str, Any], name: str, remote: bool = False) -> dict[str, Any]:
    """Delete one of the factory's branches (never the default, never one in use)."""
    from . import github as G
    from . import procs
    import asyncio
    if not name.startswith(FACTORY) or not BRANCH_RX.match(name) or ".." in name:
        raise ValueError("solo i branch factory/* si cancellano da qui")
    repo = Path(project["path"])
    run = db.one("SELECT id,status FROM runs WHERE branch=? AND project_id=?", (name, project["id"]))
    if run and run["status"] in ACTIVE_RUN:
        raise ValueError(f"il run {run['id']} sta lavorando su questo branch")
    wt = await _g(repo, "worktree", "list", "--porcelain")
    if f"branch refs/heads/{name}\n" in wt + "\n":
        raise ValueError("il branch è aperto in una copia di lavoro")
    sha = (await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")).strip()
    if not sha:
        raise ValueError("branch non trovato")
    async with W.repo_lock(repo):
        await W.git("branch", "-D", name, cwd=repo)
    out = {"deleted": name, "sha": sha[:10], "restore": f"git branch {name} {sha[:12]}"}
    if remote:
        url = (await _g(repo, "remote", "get-url", "origin")).strip()
        if not url:
            raise ValueError("nessun remote origin")
        proc = await procs.spawn("git", "-c", "core.hooksPath=/dev/null", "push", "--porcelain", url,
                                 f":refs/heads/{name}", cwd=str(repo), stdout=asyncio.subprocess.PIPE,
                                 stderr=asyncio.subprocess.STDOUT, env=G._git_env(url))
        text, _, timed_out = await procs.communicate(proc, 120)
        if timed_out or proc.returncode:
            out["remote_error"] = text.decode("utf-8", "replace")[-300:]
        else:
            out["remote_deleted"] = True
            await _g(repo, "update-ref", "-d", f"refs/remotes/origin/{name}")
    return out


async def fetch(project: dict[str, Any]) -> str:
    """Refresh origin's refs (`git fetch --prune`), so merged and deleted branches show as such."""
    from . import github as G
    from . import procs
    import asyncio
    repo = Path(project["path"])
    url = (await _g(repo, "remote", "get-url", "origin")).strip()
    if not url:
        raise ValueError("nessun remote origin")
    proc = await procs.spawn("git", "-c", "core.hooksPath=/dev/null", "fetch", "--prune", "origin", cwd=str(repo),
                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=G._git_env(url))
    text, _, timed_out = await procs.communicate(proc, 180)
    if timed_out or proc.returncode:
        raise RuntimeError("git fetch non riuscito: " + text.decode("utf-8", "replace")[-300:])
    return "ok"


async def drop_if_empty(repo: Path, branch: str | None, base: str | None) -> bool:
    """After a run: a factory branch with no commit of its own carries nothing: remove it."""
    if not branch or not base or not branch.startswith(FACTORY):
        return False
    n = (await _g(repo, "rev-list", "--count", f"{base}..{branch}")).strip()
    if n != "0":
        return False
    async with W.repo_lock(repo):
        await W.git("branch", "-D", branch, cwd=repo, check=False)
    return True


async def refresh_prs(db: Any, project: dict[str, Any]) -> int:
    """Ask GitHub the state of each factory branch's pull request (open, closed, merged): needs a token."""
    from . import github as G
    from .followups import _save, load
    repo = Path(project["path"])
    gh = G.parse_remote((await _g(repo, "remote", "get-url", "origin")).strip())
    if not gh or not G.token():
        return 0
    n = 0
    for r in db.query("SELECT id,branch FROM runs WHERE project_id=? AND branch LIKE 'factory/%'", (project["id"],)):
        try:
            pr = await G.find_pr(gh[0], gh[1], r["branch"])
        except Exception:
            continue
        if pr and pr != (load(r["id"]).get("pr") or {}):
            _save(r["id"], {"pr": {**(load(r["id"]).get("pr") or {}), **pr}})
            n += 1
    return n
