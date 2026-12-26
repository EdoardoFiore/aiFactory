"""Git and GitHub operations on a project, from the panel, the assistant and Telegram.

Each operation has a plan (a preview: what will happen, what may go wrong, nothing changed) and a run
(a job, visible in Monitor → Attività, stoppable). The panel and the assistant show the plan and run it
only after the user's confirmation.

Rules:
- the default branch changes only by fast-forward from origin (`pull`), by a merged pull request
  (`merge_pr`), or by an explicit local merge the user confirms (`merge_local`); it is never rewritten
  and never force-pushed;
- history is rewritten (`update_branch` with rebase) only on branches other than the default one, and
  a rewritten branch already on origin is pushed with `--force-with-lease` only when asked;
- operations that need a checkout (merge, rebase, cherry-pick, revert) run in a temporary worktree
  under the data folder, so your working copy is untouched; on a conflict they stop and undo, and say
  which files conflict (the `sync-branch` pipeline resolves them with an agent);
- git runs with hooks off (workspace.SAFE_GIT): nothing from the repository is executed here.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any

from . import workspace as W
from .branches import BRANCH_RX, FACTORY, default_branch
from .config import DATA_DIR

SHA_RX = re.compile(r"^[0-9a-fA-F]{7,40}$")
OPS = ("fetch", "pull", "publish", "pr", "merge_pr", "update_branch", "cherry_pick", "revert", "merge_local",
       "delete_branch")
LABELS = {"fetch": "Aggiorna i riferimenti da origin", "pull": "Aggiorna il principale da origin",
          "publish": "Pubblica il branch su origin", "pr": "Apri una pull request",
          "merge_pr": "Unisci la pull request su GitHub", "update_branch": "Porta il principale nel branch",
          "cherry_pick": "Copia commit su un branch", "revert": "Annulla un commit (su un branch nuovo)",
          "merge_local": "Unisci in locale nel principale", "delete_branch": "Cancella il branch"}


class GitOpError(RuntimeError):
    """A git operation that cannot go on; `conflicts` lists the files when that is why."""

    def __init__(self, message: str, conflicts: list[str] | None = None):
        super().__init__(message)
        self.conflicts = conflicts or []


async def _g(repo: Path, *args: str, check: bool = False, env: dict[str, str] | None = None,
             timeout: float = 600) -> str:
    return await W.git(*args, cwd=repo, check=check, env=env, timeout=timeout)


async def _rc(repo: Path, *args: str, env: dict[str, str] | None = None, timeout: float = 600) -> tuple[int, str]:
    """Exit code and output (stdout + stderr) of a git command, hooks off."""
    from . import procs
    proc = await procs.spawn("git", *W.SAFE_GIT, *args, cwd=str(repo), stdout=asyncio.subprocess.PIPE,
                             stderr=asyncio.subprocess.STDOUT, **({"env": env} if env else {}))
    out, _, timed_out = await procs.communicate(proc, timeout)
    if timed_out:
        return 124, "timed out"
    return proc.returncode or 0, out.decode("utf-8", "replace")


async def _origin(repo: Path) -> str:
    return (await _g(repo, "remote", "get-url", "origin")).strip()


def _env(url: str) -> dict[str, str]:
    from .github import _git_env
    return _git_env(url)


def _branch(name: Any) -> str:
    b = str(name or "").strip()
    if not b or b.startswith("-") or ".." in b or not BRANCH_RX.match(b):
        raise ValueError(f"nome di branch non valido: {b[:80]}")
    return b


async def _exists(repo: Path, branch: str) -> bool:
    return bool((await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")).strip())


async def _checked_out(repo: Path) -> dict[str, str]:
    """branch → worktree path, for every worktree of the repository."""
    out, cur = {}, None
    for line in (await _g(repo, "worktree", "list", "--porcelain")).splitlines():
        if line.startswith("worktree "):
            cur = line[len("worktree "):]
        elif line.startswith("branch refs/heads/") and cur:
            out[line[len("branch refs/heads/"):]] = cur
    return out


# -- status -----------------------------------------------------------------------------------------

async def status(project: dict[str, Any]) -> dict[str, Any]:
    """The default branch against origin, the working copy, what is checked out (local refs only)."""
    repo = Path(project["path"])
    if not await W.is_git_repo(repo):
        return {"git": False}
    default = await default_branch(repo)
    current = (await _g(repo, "symbolic-ref", "--short", "HEAD")).strip() or None
    dirty = [ln for ln in (await _g(repo, "status", "--porcelain", "--untracked-files=no")).splitlines() if ln]
    url = await _origin(repo)
    st: dict[str, Any] = {"git": True, "default": default, "current": current, "dirty": len(dirty),
                          "origin": bool(url), "github": None, "ahead": 0, "behind": 0, "fetched_at": None}
    if url:
        from .github import parse_remote
        gh = parse_remote(url)
        st["github"] = f"{gh[0]}/{gh[1]}" if gh else None
        st["origin_url"] = re.sub(r"//[^@/]+@", "//", url)  # never a credential in what the browser gets
        if (await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{default}")).strip():
            c = (await _g(repo, "rev-list", "--left-right", "--count", f"{default}...origin/{default}")).split()
            if len(c) == 2:
                st["ahead"], st["behind"] = int(c[0]), int(c[1])
        else:
            st["no_remote_branch"] = True
        gd = (await _g(repo, "rev-parse", "--git-common-dir")).strip()
        fh = (repo / gd / "FETCH_HEAD") if gd and not os.path.isabs(gd) else Path(gd or "") / "FETCH_HEAD"
        if fh.exists():
            st["fetched_at"] = int(fh.stat().st_mtime)
    notes = []
    if st["behind"]:
        notes.append(f"{default} è indietro di {st['behind']} commit rispetto a origin: aggiornalo prima di avviare "
                     "lavori, o partono da codice vecchio")
    if st["ahead"]:
        notes.append(f"{default} ha {st['ahead']} commit locali non su origin")
    if current and current != default:
        notes.append(f"nella tua copia è attivo {current}, non {default} (i run partono comunque da {default})")
    if st["dirty"]:
        notes.append(f"{st['dirty']} file modificati e non committati nella tua copia (i run non li vedono)")
    st["notes"] = notes
    return st


# -- plans ------------------------------------------------------------------------------------------

async def plan(db: Any, project: dict[str, Any], op: str, args: dict[str, Any]) -> dict[str, Any]:
    """What `op` would do, without changing anything: {op, title, steps, warnings, blocked, args}."""
    if op not in OPS:
        raise ValueError(f"operazione sconosciuta: {op}")
    repo = Path(project["path"])
    if not await W.is_git_repo(repo):
        raise ValueError("il progetto non è un repository git")
    default = await default_branch(repo)
    a = dict(args or {})
    steps: list[str] = []
    warn: list[str] = []
    blocked: str | None = None
    url = await _origin(repo)
    if op in ("fetch", "pull", "publish", "pr", "merge_pr") and not url:
        blocked = "il repository non ha un remote origin"
    if op == "fetch":
        steps = ["git fetch --prune origin"]
    elif op == "pull":
        st = await status(project)
        steps = ["git fetch --prune origin", f"avanza {default} fino a origin/{default} (solo fast-forward)"]
        if st["ahead"]:
            warn.append(f"{default} ha {st['ahead']} commit locali: se origin è andato avanti per conto suo l'avanzamento "
                        "si ferma (nessun merge automatico)")
        if st["current"] == default and st["dirty"]:
            warn.append(f"{st['dirty']} file modificati nella tua copia: se origin li cambia, git si ferma senza toccarli")
    elif op in ("publish", "pr", "update_branch", "merge_local", "delete_branch"):
        b = a["branch"] = _branch(a.get("branch"))
        if b == default:
            raise ValueError(f"{default} è il branch principale: questa operazione è per gli altri branch")
        if not await _exists(repo, b):
            raise ValueError(f"branch {b} non trovato")
        ahead = int((await _g(repo, "rev-list", "--count", f"{default}..{b}")).strip() or 0)
        on_origin = bool((await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}")).strip())
        if op == "publish":
            steps = [f"git push origin {b} (senza forzare)"]
            if on_origin:
                steps = [f"aggiorna {b} su origin (senza forzare: si ferma se origin ha commit che qui mancano)"]
        elif op == "pr":
            a.setdefault("title", (await _g(repo, "log", "-1", "--format=%s", b)).strip()[:200])
            steps = [f"push di {b} su origin", f"pull request {b} → {default}: «{a['title']}»"]
            if ahead == 0:
                blocked = f"{b} non ha commit rispetto a {default}"
        elif op == "update_branch":
            how = a["how"] = "rebase" if a.get("how") == "rebase" else "merge"
            behind = int((await _g(repo, "rev-list", "--count", f"{b}..{default}")).strip() or 0)
            conflicts = await _predict_conflicts(repo, b, default)
            steps = [f"copia di lavoro temporanea su {b}",
                     (f"git merge {default} (commit di merge)" if how == "merge" else
                      f"git rebase {default} (riscrive i {ahead} commit di {b} sopra {default})")]
            if behind == 0:
                blocked = f"{b} contiene già tutto {default}"
            if conflicts:
                warn.append(f"conflitti previsti in {len(conflicts)} file: {', '.join(conflicts[:6])}: l'operazione si "
                            "fermerà; per risolverli avvia «Risolvi conflitti» (pipeline sync-branch)")
                a["conflicts"] = conflicts
            if on_origin:
                if how == "rebase":
                    steps.append(f"push --force-with-lease di {b} su origin" if a.get("push") else
                                 f"{b} è su origin: dopo il rebase va riscritto anche lì (push forzato con lease), "
                                 "non fatto senza la tua scelta")
                    if a.get("push"):
                        warn.append("il rebase riscrive la storia di un branch pubblicato: chi lo usa dovrà riallinearsi")
                elif a.get("push", True):
                    steps.append(f"push di {b} su origin")
        elif op == "merge_local":
            st = await status(project)
            where = " (nella tua copia, dove è attivo)" if st["current"] == default else ""
            a["ff"] = (await _rc(repo, "merge-base", "--is-ancestor", default, b))[0] == 0
            steps = [f"avanza {default} fino a {b} (fast-forward: nessun commit nuovo, {ahead} commit){where}"
                     if a["ff"] else f"git merge --no-ff {b} in {default}" + (where or " (in una copia di lavoro temporanea)")]
            warn.append("unisce senza pull request: niente revisione su GitHub. Preferisci «Apri PR» se lavori con altri")
            if st["current"] == default and st["dirty"]:
                blocked = f"{st['dirty']} file modificati nella tua copia di {default}: committali o mettili da parte prima"
            conflicts = await _predict_conflicts(repo, default, b)
            if conflicts:
                blocked = f"conflitti in {', '.join(conflicts[:6])}: porta prima {default} nel branch (Risolvi conflitti)"
            if a.get("push"):
                steps.append(f"push di {default} su origin (senza forzare)")
        elif op == "delete_branch":
            steps = [f"git branch -D {b}"] + ([f"git push origin --delete {b}"] if a.get("remote") and on_origin else [])
            if ahead:
                warn.append(f"{b} ha {ahead} commit non nel principale: andranno persi (resta il comando per ripristinarli)")
        a["ahead"], a["on_origin"] = ahead, on_origin
    elif op == "merge_pr":
        info = await _pr_for(repo, a)
        a["number"] = info["number"]
        a["method"] = info["method"]
        steps = [f"merge della PR #{info['number']} ({info['head']} → {info['base']}) su GitHub, metodo {info['method']}"]
        if a.get("then_pull", True):
            steps.append(f"aggiorna {default} locale da origin (fast-forward)")
        if a.get("then_delete", True):
            steps.append(f"cancella il branch {info['head']} (locale e su origin)")
        warn += info["warnings"]
        blocked = info.get("blocked")
        a["head"] = info["head"]
    elif op == "cherry_pick":
        commits = [str(c).strip() for c in (a.get("commits") or []) if str(c).strip()]
        if not commits or not all(SHA_RX.match(c) for c in commits):
            raise ValueError("commits: elenco di hash dei commit da copiare")
        subjects = []
        for c in commits:
            s = (await _g(repo, "log", "-1", "--format=%h %s", c)).strip()
            if not s:
                raise ValueError(f"commit {c} non trovato")
            subjects.append(s)
        onto = str(a.get("onto") or "").strip()
        if not onto or onto == "new":
            a["onto"] = "new"
            steps = [f"nuovo branch factory/pick-… da {default}"]
        else:
            a["onto"] = _branch(onto)
            if a["onto"] == default:
                raise ValueError(f"non sul principale {default}: copia su un branch nuovo e poi apri la PR")
            if not await _exists(repo, a["onto"]):
                raise ValueError(f"branch {a['onto']} non trovato")
            steps = [f"copia di lavoro temporanea su {a['onto']}"]
        steps += [f"git cherry-pick -x {s}" for s in subjects]
        a["commits"] = commits
    elif op == "revert":
        c = str(a.get("commit") or "").strip()
        if not SHA_RX.match(c):
            raise ValueError("commit: l'hash del commit da annullare")
        s = (await _g(repo, "log", "-1", "--format=%h %s", c)).strip()
        if not s:
            raise ValueError(f"commit {c} non trovato")
        parents = (await _g(repo, "log", "-1", "--format=%p", c)).split()
        steps = [f"nuovo branch factory/revert-{c[:8]} da {default}",
                 f"git revert {'-m 1 ' if len(parents) > 1 else ''}{s}", "poi «Apri PR» per portarlo nel principale"]
        a["commit"] = c
    return {"op": op, "title": LABELS[op], "project_id": project["id"], "default": default, "steps": steps,
            "warnings": warn, "blocked": blocked, "args": a}


async def _predict_conflicts(repo: Path, ours: str, theirs: str) -> list[str]:
    """Files that would conflict merging `theirs` into `ours` (a virtual merge, nothing written)."""
    code, out = await _rc(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs)
    if code != 1:
        return []
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return lines[1:]  # first line is the tree id


async def _pr_for(repo: Path, a: dict[str, Any]) -> dict[str, Any]:
    """The pull request to merge, checked: open, mergeable, method allowed by the repository."""
    import httpx
    from . import github as G
    gh = G.parse_remote(await _origin(repo))
    if not gh:
        raise ValueError("origin non è un repository GitHub")
    if not G.token():
        raise ValueError("serve un token GitHub (Impostazioni → Chiavi API)")
    owner, name = gh
    number = a.get("number")
    if not number:
        br = _branch(a.get("branch"))
        pr = await G.find_pr(owner, name, br)
        if not pr:
            raise ValueError(f"nessuna pull request per {br}")
        number = pr["number"]
    async with httpx.AsyncClient(timeout=20) as c:
        j: dict[str, Any] = {}
        for _ in range(4):  # GitHub computes mergeability lazily
            r = await c.get(f"{G.API}/repos/{owner}/{name}/pulls/{int(number)}", headers=G._headers())
            if r.status_code != 200:
                raise ValueError(f"PR #{number} non trovata ({r.status_code})")
            j = r.json()
            if j.get("mergeable") is not None:
                break
            await asyncio.sleep(1.5)
        rr = await c.get(f"{G.API}/repos/{owner}/{name}", headers=G._headers())
        rc = await c.get(f"{G.API}/repos/{owner}/{name}/pulls/{int(number)}/commits", headers=G._headers(),
                         params={"per_page": 100})
    repo_j = rr.json() if rr.status_code == 200 else {}
    allowed = [m for m, k in (("squash", "allow_squash_merge"), ("merge", "allow_merge_commit"),
                              ("rebase", "allow_rebase_merge")) if repo_j.get(k, True)]
    # a PR that carries merge commits (e.g. another repository merged in) must keep them: squash or rebase
    # would drop the link to the merged history, and the next merge of that source would conflict again
    merges = rc.status_code == 200 and any(len(x.get("parents") or []) > 1 for x in rc.json())
    pref = (["merge"] if merges else []) + allowed
    method = a.get("method") if a.get("method") in allowed else next((m for m in pref if m in allowed), "merge")
    info: dict[str, Any] = {"number": j["number"], "head": j["head"]["ref"], "base": j["base"]["ref"],
                            "method": method, "warnings": [], "blocked": None}
    if merges and method != "merge":
        info["warnings"].append(f"la PR contiene commit di merge: con «{method}» si perde il legame con la storia "
                                "unita e il prossimo merge di quella sorgente tornerà in conflitto; usa «merge commit»"
                                + ("" if "merge" in allowed else " (va abilitato nelle impostazioni del repository)"))
    state = j.get("mergeable_state")
    if j.get("merged"):
        info["blocked"] = "la PR è già unita"
    elif j.get("state") != "open":
        info["blocked"] = "la PR è chiusa"
    elif j.get("draft"):
        info["blocked"] = "la PR è una bozza: segnala che è pronta su GitHub"
    elif j.get("mergeable") is False or state == "dirty":
        info["blocked"] = "la PR ha conflitti con il principale: avvia «Risolvi conflitti» sul suo branch"
    elif state == "blocked":
        info["blocked"] = "GitHub blocca il merge (revisioni o controlli obbligatori mancanti)"
    elif state == "behind":
        info["blocked"] = "il branch è indietro rispetto al principale e il repository lo richiede aggiornato: «Porta il principale nel branch»"
    elif state == "unstable":
        if a.get("force"):
            info["warnings"].append("alcuni controlli non obbligatori sono falliti: unisci comunque")
        else:
            info["blocked"] = "alcuni controlli della PR sono falliti: guardali su GitHub (o unisci comunque)"
    elif state not in ("clean", "has_hooks", None):
        info["warnings"].append(f"stato della PR su GitHub: {state}")
    return info


# -- runs -------------------------------------------------------------------------------------------

async def execute(db: Any, project: dict[str, Any], op: str, args: dict[str, Any], log: Any = None) -> dict[str, Any]:
    """Run an operation (call it inside a job). The plan is checked again first: things may have moved."""
    p = await plan(db, project, op, args)
    if p["blocked"]:
        raise GitOpError(p["blocked"])
    a, repo, default = p["args"], Path(project["path"]), p["default"]
    say = log or (lambda _m: None)
    url = await _origin(repo)
    env = _env(url) if url else None
    if op == "fetch":
        await _fetch(repo, env)
        return {"fetched": True}
    if op == "pull":
        await _fetch(repo, env)
        return await _ff_default(repo, default)
    if op == "publish":
        await _push(repo, url, env, a["branch"])
        return {"published": a["branch"]}
    if op == "pr":
        return await _open_pr(repo, url, env, a["branch"], default, a.get("title") or a["branch"], a.get("body") or "",
                              bool(a.get("draft")))
    if op == "merge_pr":
        return await _merge_pr(db, project, repo, url, env, default, a, say)
    if op == "update_branch":
        return await _update_branch(repo, url, env, default, a, say)
    if op == "cherry_pick":
        return await _in_worktree_pick(repo, default, a, say)
    if op == "revert":
        return await _revert(repo, default, a, say)
    if op == "merge_local":
        return await _merge_local(repo, url, env, default, a, say)
    if op == "delete_branch":
        from .branches import delete
        if not a["branch"].startswith(FACTORY) and not a.get("any_branch"):
            # branches made outside the factory: only when the user asked explicitly for that branch
            raise GitOpError("non è un branch della fabbrica: conferma con any_branch")
        if a["branch"].startswith(FACTORY):
            return await delete(db, project, a["branch"], remote=bool(a.get("remote")))
        async with W.repo_lock(repo):
            sha = (await _g(repo, "rev-parse", a["branch"])).strip()
            await _g(repo, "branch", "-D", a["branch"], check=True)
        return {"deleted": a["branch"], "restore": f"git branch {a['branch']} {sha[:12]}"}
    raise GitOpError(f"operazione {op} non gestita")


async def _fetch(repo: Path, env: dict[str, str] | None) -> None:
    code, out = await _rc(repo, "fetch", "--prune", "origin", env=env, timeout=300)
    if code:
        raise GitOpError("git fetch non riuscito: " + out[-300:])


async def _ff_default(repo: Path, default: str) -> dict[str, Any]:
    old = (await _g(repo, "rev-parse", default)).strip()
    new = (await _g(repo, "rev-parse", f"origin/{default}")).strip()
    if not new:
        raise GitOpError(f"origin/{default} non esiste")
    if old == new:
        return {"updated": False, "message": f"{default} è già aggiornato"}
    code, _ = await _rc(repo, "merge-base", "--is-ancestor", old, new)
    if code:
        raise GitOpError(f"{default} e origin/{default} sono divergenti (commit locali che origin non ha): "
                         "nessun merge automatico; decidi tu (pubblica i commit, o uniscili a mano)")
    co = await _checked_out(repo)
    async with W.repo_lock(repo):
        if default in co:
            code, out = await _rc(Path(co[default]), "merge", "--ff-only", f"origin/{default}")
            if code:
                raise GitOpError("avanzamento fermato da git (modifiche locali sugli stessi file?): " + out[-400:])
        else:
            await _g(repo, "update-ref", f"refs/heads/{default}", new, old, check=True)
    n = (await _g(repo, "rev-list", "--count", f"{old}..{new}")).strip()
    return {"updated": True, "from": old[:10], "to": new[:10], "commits": int(n or 0)}


async def _push(repo: Path, url: str, env: dict[str, str] | None, branch: str, lease: str | None = None) -> None:
    spec = f"refs/heads/{branch}:refs/heads/{branch}"
    extra = [f"--force-with-lease=refs/heads/{branch}:{lease}"] if lease else []
    code, out = await _rc(repo, "push", "--porcelain", *extra, "origin", spec, env=env, timeout=600)
    if code:
        raise GitOpError("git push non riuscito: " + out[-400:])
    await _g(repo, "update-ref", f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")


async def _open_pr(repo: Path, url: str, env: dict[str, str] | None, branch: str, default: str, title: str,
                   body: str, draft: bool) -> dict[str, Any]:
    from . import github as G
    gh = G.parse_remote(url)
    if not gh:
        raise GitOpError("origin non è su GitHub: pubblica il branch e apri la richiesta dal tuo servizio git")
    await _push(repo, url, env, branch)
    pr = await G.find_pr(gh[0], gh[1], branch)
    if pr and pr.get("state") == "open":
        return {"pr": pr, "existing": True}
    pr = await G.create_pr(gh[0], gh[1], branch, default, title, body or f"Branch `{branch}`.", draft)
    return {"pr": pr}


async def _merge_pr(db: Any, project: dict[str, Any], repo: Path, url: str, env: dict[str, str] | None,
                    default: str, a: dict[str, Any], say: Any) -> dict[str, Any]:
    import httpx
    from . import github as G
    owner, name = G.parse_remote(url) or ("", "")
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.put(f"{G.API}/repos/{owner}/{name}/pulls/{int(a['number'])}/merge", headers=G._headers(),
                        json={"merge_method": a["method"]})
    if r.status_code != 200:
        msg = (r.json() if r.headers.get("content-type", "").startswith("application/json") else {}).get("message", "")
        raise GitOpError(f"GitHub non ha unito la PR ({r.status_code}): {msg[:300]}")
    out: dict[str, Any] = {"merged": True, "sha": r.json().get("sha", "")[:10], "number": a["number"]}
    say(f"PR #{a['number']} unita")
    _remember_merge(db, project, a["head"], a["number"])
    if a.get("then_pull", True):
        try:
            await _fetch(repo, env)
            out["pull"] = await _ff_default(repo, default)
        except GitOpError as e:
            out["pull_error"] = str(e)
    if a.get("then_delete", True):
        try:
            if await _exists(repo, a["head"]) and a["head"] not in await _checked_out(repo):
                sha = (await _g(repo, "rev-parse", a["head"])).strip()
                await _g(repo, "branch", "-D", a["head"], check=True)
                out["restore"] = f"git branch {a['head']} {sha[:12]}"
            code, txt = await _rc(repo, "push", "--porcelain", "origin", f":refs/heads/{a['head']}", env=env, timeout=120)
            out["remote_deleted"] = code == 0
        except Exception as e:  # the merge happened: a failed cleanup is only reported
            out["delete_error"] = str(e)[:200]
    return out


def _remember_merge(db: Any, project: dict[str, Any], branch: str, number: int) -> None:
    from .followups import _save, load
    row = db.one("SELECT id FROM runs WHERE project_id=? AND branch=?", (project["id"], branch))
    if row:
        _save(row["id"], {"pr": {**(load(row["id"]).get("pr") or {}), "number": number, "state": "closed",
                                 "merged": True}})


class _Tmp:
    """A temporary worktree under the data folder, removed at the end whatever happens."""

    def __init__(self, repo: Path, ref: str, new_branch: str | None = None):
        self.repo, self.ref, self.new_branch = repo, ref, new_branch
        self.ws = DATA_DIR / "workspaces" / f"git-{int(time.time() * 1000)}"

    async def __aenter__(self) -> Path:
        self.ws.parent.mkdir(parents=True, exist_ok=True)
        args = ["worktree", "add", *(["-b", self.new_branch] if self.new_branch else []), str(self.ws), self.ref]
        async with W.repo_lock(self.repo):
            code, out = await _rc(self.repo, *args)
        if code:
            raise GitOpError(f"copia di lavoro non creata: {out[-300:]}")
        return self.ws

    async def __aexit__(self, *exc: Any) -> None:
        await W.remove(self.ws, str(self.repo))  # takes the repository lock itself


async def _conflicted(ws: Path) -> list[str]:
    return [f for f in (await _g(ws, "diff", "--name-only", "--diff-filter=U")).splitlines() if f]


async def _update_branch(repo: Path, url: str, env: dict[str, str] | None, default: str, a: dict[str, Any],
                         say: Any) -> dict[str, Any]:
    b = a["branch"]
    if b in await _checked_out(repo):
        raise GitOpError(f"{b} è aperto in una copia di lavoro (un run o la tua copia): chiudila prima")
    old = (await _g(repo, "rev-parse", b)).strip()
    remote_old = (await _g(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}")).strip()
    async with _Tmp(repo, b) as ws:
        if a["how"] == "merge":
            code, out = await _rc(ws, *W.GIT_ID, "merge", "--no-edit", default)
            if code:
                files = await _conflicted(ws)
                await _rc(ws, "merge", "--abort")
                raise GitOpError(f"conflitti portando {default} in {b}: nulla è stato cambiato", files)
        else:
            code, out = await _rc(ws, *W.GIT_ID, "rebase", default)
            if code:
                files = await _conflicted(ws)
                await _rc(ws, "rebase", "--abort")
                raise GitOpError(f"conflitti nel rebase di {b} su {default}: nulla è stato cambiato", files)
    new = (await _g(repo, "rev-parse", b)).strip()
    out = {"branch": b, "how": a["how"], "from": old[:10], "to": new[:10]}
    say(f"{b}: {a['how']} di {default} fatto")
    if remote_old:
        if a["how"] == "rebase":
            if a.get("push"):
                await _push(repo, url, env, b, lease=remote_old)
                out["pushed"] = "force-with-lease"
            else:
                out["note"] = f"{b} su origin è rimasto com'era: pubblicalo con push forzato quando vuoi"
        elif a.get("push", True):
            await _push(repo, url, env, b)
            out["pushed"] = True
    return out


async def _in_worktree_pick(repo: Path, default: str, a: dict[str, Any], say: Any) -> dict[str, Any]:
    new = None
    if a["onto"] == "new":
        new = f"factory/pick-{time.strftime('%Y%m%d-%H%M%S')}"
        target_ref = default
    else:
        if a["onto"] in await _checked_out(repo):
            raise GitOpError(f"{a['onto']} è aperto in una copia di lavoro: chiudila prima")
        target_ref = a["onto"]
    try:
        async with _Tmp(repo, target_ref, new) as ws:
            code, out = await _rc(ws, *W.GIT_ID, "cherry-pick", "-x", *a["commits"])
            if code:
                files = await _conflicted(ws)
                await _rc(ws, "cherry-pick", "--abort")
                raise GitOpError("conflitti nella copia dei commit: nulla è stato cambiato", files)
    except GitOpError:
        if new:
            await _g(repo, "branch", "-D", new)
        raise
    branch = new or a["onto"]
    say(f"{len(a['commits'])} commit copiati su {branch}")
    return {"branch": branch, "commits": len(a["commits"])}


async def _revert(repo: Path, default: str, a: dict[str, Any], say: Any) -> dict[str, Any]:
    c = a["commit"]
    branch = f"factory/revert-{c[:8]}-{time.strftime('%H%M%S')}"
    parents = (await _g(repo, "log", "-1", "--format=%p", c)).split()
    try:
        async with _Tmp(repo, default, branch) as ws:
            code, out = await _rc(ws, *W.GIT_ID, "revert", "--no-edit", *(["-m", "1"] if len(parents) > 1 else []), c)
            if code:
                files = await _conflicted(ws)
                await _rc(ws, "revert", "--abort")
                raise GitOpError("conflitti annullando il commit: nulla è stato cambiato", files)
    except GitOpError:
        await _g(repo, "branch", "-D", branch)
        raise
    say(f"commit {c[:10]} annullato su {branch}")
    return {"branch": branch, "reverted": c[:10]}


async def _merge_local(repo: Path, url: str, env: dict[str, str] | None, default: str, a: dict[str, Any],
                       say: Any) -> dict[str, Any]:
    b = a["branch"]
    co = await _checked_out(repo)
    msg = f"Merge branch '{b}' into {default}"
    if a.get("ff") and (await _rc(repo, "merge-base", "--is-ancestor", default, b))[0] == 0:
        # the branch already contains the default branch (e.g. a merge made by sync-branch): just move forward
        if default in co:
            code, out = await _rc(Path(co[default]), "merge", "--ff-only", b)
            if code:
                raise GitOpError("avanzamento fermato da git (modifiche locali sugli stessi file?): " + out[-300:])
        else:
            async with W.repo_lock(repo):
                await _g(repo, "update-ref", f"refs/heads/{default}", (await _g(repo, "rev-parse", b)).strip(),
                         (await _g(repo, "rev-parse", default)).strip(), check=True)
    elif default in co:
        ws = Path(co[default])
        if (await _g(ws, "status", "--porcelain", "--untracked-files=no")).strip():
            raise GitOpError(f"file modificati nella copia di {default}: committali o mettili da parte prima")
        code, out = await _rc(ws, *W.GIT_ID, "merge", "--no-ff", "-m", msg, b)
        if code:
            await _rc(ws, "merge", "--abort")
            raise GitOpError("merge fermato (conflitti): nulla è stato cambiato")
    else:
        old = (await _g(repo, "rev-parse", default)).strip()
        async with _Tmp(repo, old) as ws:  # detached at the default branch's commit
            code, out = await _rc(ws, *W.GIT_ID, "merge", "--no-ff", "-m", msg, b)
            if code:
                await _rc(ws, "merge", "--abort")
                raise GitOpError("merge fermato (conflitti): nulla è stato cambiato")
            sha = (await _g(ws, "rev-parse", "HEAD")).strip()
        async with W.repo_lock(repo):
            await _g(repo, "update-ref", f"refs/heads/{default}", sha, old, check=True)
    out = {"merged": b, "into": default, "sha": (await _g(repo, "rev-parse", default)).strip()[:10]}
    say(f"{b} unito in {default}")
    if a.get("push"):
        await _push(repo, url, env, default)
        out["pushed"] = True
    return out


def start_job(jobs: Any, db: Any, proj: dict[str, Any], op: str, args: dict[str, Any], title: str,
              origin: str = "") -> dict[str, Any]:
    """Run a confirmed operation as a job (Monitor → Attività); conflicts are in the job's log and result."""

    async def work(job: Any) -> dict:
        job.step(title)
        try:
            res = await execute(db, proj, op, args, log=job.log)
            pushed = (op in ("publish", "pr") or res.get("pushed")) and (args.get("branch") or res.get("branch"))
            if pushed:
                from .ci import after_push
                target = res.get("into") if op == "merge_local" else str(args.get("branch") or res.get("branch"))
                if await after_push(proj, target):
                    job.log("controllo della CI su GitHub avviato")
            return res
        except GitOpError as e:
            for f in e.conflicts[:50]:
                job.log(f"conflitto: {f}")
            return {"_failed": str(e), "conflicts": e.conflicts}
    return jobs.start("git", f"Git · {title} · {proj['name']}{origin}", work, project_id=proj["id"],
                      meta={"op": op, "branch": args.get("branch")})


SOURCE_RX = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9._~/-]+$")
REF_RX = re.compile(r"^[A-Za-z0-9._/*-]{1,120}$")


def _vkey(tag: str) -> tuple:
    return tuple(int(x) if x.isdigit() else -1 for x in re.findall(r"\d+|[A-Za-z]+", tag))


async def fetch_source(repo: Path, url: str, ref: str) -> dict[str, Any]:
    """Fetch a branch or tag of another repository (e.g. the upstream of a fork) into refs/factory-source/,
    on this computer: git only transfers objects, nothing is run. `ref` may be a glob over tags such as
    v2.* (the highest version is taken). Returns {ref, sha}."""
    import fnmatch
    url, ref = url.strip(), ref.strip()
    if not SOURCE_RX.match(url) or "@" in url:
        raise GitOpError("sorgente: serve un URL https di un repository git, senza credenziali")
    if not REF_RX.match(ref) or ref.startswith("-") or ".." in ref:
        raise GitOpError("sorgente: branch o tag non valido")
    env = _env(url)
    if "*" in ref:
        code, out = await _rc(repo, "ls-remote", "--tags", "--refs", url, env=env, timeout=120)
        if code:
            raise GitOpError("sorgente non raggiungibile: " + out[-300:])
        tags = [ln.split("refs/tags/", 1)[1] for ln in out.splitlines() if "refs/tags/" in ln]
        tags = [t for t in tags if fnmatch.fnmatchcase(t, ref) and not re.search(r"-(rc|beta|alpha|pre)", t, re.I)]
        if not tags:
            raise GitOpError(f"nessun tag della sorgente corrisponde a {ref}")
        ref = max(tags, key=_vkey)
    local = f"refs/factory-source/{re.sub(r'[^A-Za-z0-9._-]', '_', ref)}"
    for remote in (f"refs/tags/{ref}", f"refs/heads/{ref}"):
        code, out = await _rc(repo, "fetch", "--no-tags", "--no-write-fetch-head", url,
                              f"+{remote}:{local}", env=env, timeout=600)
        if code == 0:
            sha = (await _g(repo, "rev-parse", f"{local}^{{commit}}")).strip()
            return {"ref": ref, "sha": sha, "local": local}
    raise GitOpError(f"sorgente: {ref} non trovato in {url}")
