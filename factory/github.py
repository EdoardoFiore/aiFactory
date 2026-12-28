"""GitHub discovery and repository cloning.

The token is the factory's GitHub App user token (ghapp.py, «Collega GitHub») or else a personal token
(GITHUB_TOKEN, set in Settings → Chiavi API). For cloning it is
passed to git through GIT_CONFIG_* environment variables as an HTTP header, so it never appears in
the command line, in the clone's .git/config or in the remote URL.

Clones of third-party code land under DATA_DIR/repos. Cloning does not run any code from the
repository (git does not copy hooks); pipelines run project code only inside the sandbox.
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
from pathlib import Path
from typing import Any

import httpx

from .config import DATA_DIR

API = "https://api.github.com"
SHORT_RX = re.compile(r"^([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})$")
URL_RX = re.compile(r"^https://([A-Za-z0-9.-]+)(?::\d+)?/([A-Za-z0-9._~/-]+?)(?:\.git)?/?$")


def token() -> str:
    """The factory's GitHub App token (ghapp.py) while it is valid, else the personal token (GITHUB_TOKEN)."""
    from . import ghapp
    return ghapp.current_token() or os.environ.get("GITHUB_TOKEN", "").strip()


def _headers() -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
         "User-Agent": "aiFactory"}
    if token():
        h["Authorization"] = f"Bearer {token()}"
    return h


def _repo(r: dict[str, Any]) -> dict[str, Any]:
    return {"full_name": r.get("full_name"), "name": r.get("name"), "owner": (r.get("owner") or {}).get("login"),
            "private": bool(r.get("private")), "description": (r.get("description") or "")[:300],
            "default_branch": r.get("default_branch"), "updated_at": r.get("pushed_at") or r.get("updated_at"),
            "clone_url": r.get("clone_url"), "html_url": r.get("html_url"), "language": r.get("language"),
            "stars": r.get("stargazers_count", 0), "archived": bool(r.get("archived")),
            "fork": bool(r.get("fork")), "size_kb": r.get("size", 0)}


async def whoami() -> dict[str, Any] | None:
    if not token():
        return None
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{API}/user", headers=_headers())
    if r.status_code != 200:
        return {"error": f"GitHub ha risposto {r.status_code}"}
    j = r.json()
    return {"login": j.get("login"), "name": j.get("name"), "public_repos": j.get("public_repos"),
            "private_repos": j.get("total_private_repos")}


async def my_repos(query: str = "", limit: int = 300) -> list[dict[str, Any]]:
    """Repositories the token can see: own, collaborator and organisation ones, most recently pushed first."""
    if not token():
        raise PermissionError("GitHub non collegato: aggiungi un token in Impostazioni → Chiavi API")
    out: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=30) as c:
        for page in range(1, 6):
            r = await c.get(f"{API}/user/repos", headers=_headers(), params={
                "per_page": 100, "page": page, "sort": "pushed",
                "affiliation": "owner,collaborator,organization_member"})
            if r.status_code != 200:
                raise RuntimeError(f"GitHub ha risposto {r.status_code}: {r.text[:200]}")
            batch = r.json()
            out += [_repo(x) for x in batch]
            if len(batch) < 100 or len(out) >= limit:
                break
    q = query.lower().strip()
    if q:
        out = [x for x in out if q in (x["full_name"] or "").lower() or q in x["description"].lower()]
    return out[:limit]


async def search(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Public repositories (and private ones the token can see) matching a GitHub search query."""
    if not query.strip():
        return []
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{API}/search/repositories", headers=_headers(),
                        params={"q": query, "per_page": min(50, limit), "sort": "best-match"})
    if r.status_code == 403:
        raise RuntimeError("limite di ricerche GitHub raggiunto: riprova tra un minuto o collega un token")
    if r.status_code != 200:
        raise RuntimeError(f"GitHub ha risposto {r.status_code}")
    return [_repo(x) for x in r.json().get("items", [])][:limit]


def normalise_url(src: str) -> tuple[str, str]:
    """Return (https clone URL, suggested name) for 'owner/repo' or an https git URL. Other schemes are refused."""
    s = src.strip()
    m = SHORT_RX.match(s)
    if m:
        return f"https://github.com/{m.group(1)}/{m.group(2).removesuffix('.git')}.git", m.group(2).removesuffix(".git")
    m = URL_RX.match(s)
    if not m or ".." in m.group(2):
        raise ValueError("indica owner/repo oppure un URL https di un repository git")
    path = m.group(2)
    name = path.rstrip("/").split("/")[-1]
    return f"https://{m.group(1)}/{path}.git", name


def _dest_for(name: str) -> Path:
    base = DATA_DIR / "repos"
    base.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:60] or "repo"
    d = base / slug
    i = 2
    while d.exists():
        d = base / f"{slug}-{i}"
        i += 1
    return d


def _git_env(url: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD|WEBHOOK", k)}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo", GCM_INTERACTIVE="never")
    if token() and url.startswith("https://github.com/"):
        basic = base64.b64encode(f"x-access-token:{token()}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    return env


def plan_clone(src: str, name: str | None, branch: str | None) -> dict[str, Any]:
    """Validate a clone request and choose its destination (nothing is written yet)."""
    url, suggested = normalise_url(src)
    if branch and not re.match(r"^[A-Za-z0-9._/-]{1,200}$", branch):
        raise ValueError("nome del branch non valido")
    dest = _dest_for(name or suggested)
    return {"url": url, "dest": str(dest), "name": name or suggested, "branch": branch or None}


async def clone(job: Any, plan: dict[str, Any], on_done: Any = None) -> dict[str, Any]:
    """Run git clone as a registry job (factory.jobs): progress lines go to the job log."""
    url, dest, branch = plan["url"], Path(plan["dest"]), plan["branch"]
    args = ["git", "-c", "protocol.ext.allow=never", "-c", "protocol.file.allow=never",
            "-c", "core.hooksPath=/dev/null", "clone", "--progress"]
    if branch:
        args += ["--branch", branch]
    args += ["--", url, str(dest)]
    job.step(f"git clone {url} → {dest}")
    last: list[str] = []

    def line(s: str) -> None:
        last[:] = (last + [s])[-3:]
        job.log(s)
    from . import procs
    from .sandbox import _stream
    # reserve the folder atomically: two clones planned with the same name must not share it, and a
    # failing one must never delete the other's
    try:
        dest.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        dest = _dest_for(plan.get("name") or dest.name)
        dest.mkdir(parents=True, exist_ok=False)
        plan["dest"] = str(dest)
        args[-1] = str(dest)
    created = True
    try:
        proc = await procs.spawn(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                 env=_git_env(url))
        _, timed_out = await _stream(proc, 1800, line)
        if timed_out or proc.returncode != 0 or not (dest / ".git").exists():
            raise RuntimeError(f"git clone non riuscito (codice {proc.returncode}): {' / '.join(last)}")
        result: dict[str, Any] = {"path": str(dest)}
        if on_done:
            job.step("registrazione del progetto")
            result.update(await on_done(plan) or {})
        return result
    except BaseException:
        # a clone that failed or was stopped half-way is useless and would block the next attempt
        if created and dest.exists():
            import shutil
            shutil.rmtree(dest, ignore_errors=True)
        raise


REPO_NAME_RX = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


async def create_repo(name: str, private: bool = True, description: str = "") -> dict[str, Any]:
    """Create an empty repository for the token's user (no README: the first push brings the history)."""
    if not token():
        raise RuntimeError("manca GITHUB_TOKEN (Impostazioni → Chiavi API)")
    if not REPO_NAME_RX.match(name) or name in (".", ".."):
        raise ValueError(f"nome di repository non valido: {name}")
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(f"{API}/user/repos", headers=_headers(),
                         json={"name": name, "private": private, "description": description[:300],
                               "auto_init": False, "has_wiki": False})
    if r.status_code not in (200, 201):
        msg = ""
        try:
            j = r.json()
            msg = j.get("message", "") + "; ".join(str(e.get("message", "")) for e in j.get("errors") or [])
        except ValueError:
            pass
        raise RuntimeError(f"GitHub ha rifiutato la creazione ({r.status_code}): {msg[:300]}")
    return _repo(r.json())


async def push(path: Path, url: str, branch: str = "main") -> None:
    """Set `origin` (a plain URL: the token goes only in git's environment) and push one branch."""
    from . import procs

    async def git(*args: str) -> tuple[int, str]:
        proc = await procs.spawn("git", "-c", "core.hooksPath=/dev/null", *args, cwd=str(path),
                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                 env=_git_env(url))
        out, _, timed_out = await procs.communicate(proc, 600)
        return (124 if timed_out else proc.returncode or 0), out.decode("utf-8", "replace")

    code, _ = await git("remote", "get-url", "origin")
    code, out = await git("remote", "set-url" if code == 0 else "add", "origin", url)
    if code:
        raise RuntimeError(f"git remote: {out[-300:]}")
    code, out = await git("push", "-u", "origin", f"{branch}:{branch}")
    if code:
        raise RuntimeError(f"git push non riuscito: {out[-400:]}")


GH_REMOTE_RX = [re.compile(r"^https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$"),
                re.compile(r"^(?:ssh://)?git@github\.com[:/]([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")]


def parse_remote(url: str) -> tuple[str, str] | None:
    """owner/repo of a GitHub remote (https or ssh form), None for any other host."""
    u = re.sub(r"^https://[^@/]+@", "https://", (url or "").strip())  # drop credentials an old remote may hold
    for rx in GH_REMOTE_RX:
        m = rx.match(u)
        if m:
            return m.group(1), m.group(2)
    return None


async def repo_info(owner: str, repo: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{API}/repos/{owner}/{repo}", headers=_headers())
    if r.status_code != 200:
        raise RuntimeError(f"GitHub: repository {owner}/{repo} non accessibile ({r.status_code})")
    return _repo(r.json())


async def find_pr(owner: str, repo: str, branch: str) -> dict[str, Any] | None:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{API}/repos/{owner}/{repo}/pulls", headers=_headers(),
                        params={"head": f"{owner}:{branch}", "state": "all", "per_page": 1})
    if r.status_code != 200 or not r.json():
        return None
    j = r.json()[0]
    return {"number": j["number"], "url": j["html_url"], "state": j["state"], "draft": bool(j.get("draft")),
            "merged": bool(j.get("merged_at"))}


async def create_pr(owner: str, repo: str, head: str, base: str, title: str, body: str,
                    draft: bool = False) -> dict[str, Any]:
    if not token():
        raise RuntimeError("manca GITHUB_TOKEN (Impostazioni → Chiavi API)")
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{API}/repos/{owner}/{repo}/pulls", headers=_headers(),
                         json={"title": title[:250], "body": body[:60000], "head": head, "base": base,
                               "draft": draft, "maintainer_can_modify": True})
    if r.status_code not in (200, 201):
        msg = ""
        try:
            j = r.json()
            msg = j.get("message", "") + " " + "; ".join(str(e.get("message", "")) for e in j.get("errors") or [])
        except ValueError:
            pass
        raise RuntimeError(f"GitHub ha rifiutato la PR ({r.status_code}): {msg.strip()[:300]}")
    j = r.json()
    return {"number": j["number"], "url": j["html_url"], "state": j["state"], "draft": bool(j.get("draft")),
            "merged": bool(j.get("merged_at"))}


async def push_branch(path: Path, url: str, branch: str, on_line: Any = None) -> None:
    """Push one branch to a URL without touching the repository's remotes or config (token only in git's env)."""
    from . import procs
    if not re.match(r"^[A-Za-z0-9._/-]{1,200}$", branch) or branch.startswith("-"):
        raise ValueError("nome del branch non valido")
    proc = await procs.spawn("git", "-c", "core.hooksPath=/dev/null", "push", "--porcelain", url,
                             f"refs/heads/{branch}:refs/heads/{branch}", cwd=str(path),
                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=_git_env(url))
    out, _, timed_out = await procs.communicate(proc, 600)
    text = out.decode("utf-8", "replace")
    if on_line:
        for line in text.splitlines()[-20:]:
            on_line(line)
    if timed_out or proc.returncode:
        raise RuntimeError(f"git push non riuscito: {text[-400:]}")


# -- issues ---------------------------------------------------------------------------------------
# Issue text is written by anyone who can open an issue: it is data for the models, never instructions,
# and credential-looking strings are masked before it leaves this module (secrets never reach a model).

ISSUE_MAX_CHARS = 20000


def _clean(text: str | None, limit: int = ISSUE_MAX_CHARS) -> str:
    from .secretscan import mask
    t = mask(text or "")
    return t if len(t) <= limit else t[:limit] + f"\n… [troncato: {len(t)} caratteri]"


def _issue(j: dict[str, Any], body: bool = False) -> dict[str, Any]:
    out = {"number": j["number"], "title": _clean(j.get("title"), 300), "state": j.get("state"),
           "url": j.get("html_url"), "author": (j.get("user") or {}).get("login"),
           "labels": [x.get("name") for x in j.get("labels") or [] if isinstance(x, dict)],
           "comments": j.get("comments", 0), "created_at": j.get("created_at"), "updated_at": j.get("updated_at"),
           "assignees": [x.get("login") for x in j.get("assignees") or []],
           "author_association": j.get("author_association")}
    if body:
        out["body"] = _clean(j.get("body"))
    return out


async def project_repo(project: dict[str, Any]) -> tuple[str, str] | None:
    """owner/repo of a project's GitHub origin, None when it has none."""
    from .gitops import _origin
    try:
        return parse_remote(await _origin(Path(project["path"])))
    except Exception:  # noqa: BLE001 - no git, no origin
        return None


async def list_issues(owner: str, repo: str, state: str = "open", labels: str = "", query: str = "",
                      limit: int = 30) -> list[dict[str, Any]]:
    """Issues (never pull requests) of a repository, newest activity first. `query` uses GitHub search."""
    limit = max(1, min(int(limit or 30), 100))
    async with httpx.AsyncClient(timeout=20) as c:
        if query.strip():
            q = f"repo:{owner}/{repo} is:issue" + ("" if state == "all" else f" is:{state}")
            q += "".join(f' label:"{x.strip()}"' for x in labels.split(",") if x.strip()) + " " + query.strip()
            r = await c.get(f"{API}/search/issues", headers=_headers(),
                            params={"q": q, "per_page": limit, "sort": "updated"})
            items = r.json().get("items", []) if r.status_code == 200 else None
        else:
            params: dict[str, Any] = {"state": state, "per_page": limit, "sort": "updated"}
            if labels.strip():
                params["labels"] = labels
            r = await c.get(f"{API}/repos/{owner}/{repo}/issues", headers=_headers(), params=params)
            items = r.json() if r.status_code == 200 else None
    if items is None:
        hint = " (il token ha il permesso Issues: Read?)" if r.status_code in (403, 404) else ""
        raise RuntimeError(f"GitHub: issue di {owner}/{repo} non leggibili ({r.status_code}){hint}")
    return [_issue(j) for j in items if "pull_request" not in j][:limit]


async def get_issue(owner: str, repo: str, number: int, max_comments: int = 30) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{API}/repos/{owner}/{repo}/issues/{int(number)}", headers=_headers())
        if r.status_code != 200:
            raise RuntimeError(f"GitHub: issue #{number} di {owner}/{repo} non trovata ({r.status_code})")
        j = r.json()
        if "pull_request" in j:
            raise RuntimeError(f"#{number} è una pull request, non una issue")
        out = _issue(j, body=True)
        out["repo"] = f"{owner}/{repo}"
        comments: list[dict[str, Any]] = []
        if j.get("comments"):
            rc = await c.get(f"{API}/repos/{owner}/{repo}/issues/{int(number)}/comments", headers=_headers(),
                             params={"per_page": max_comments})
            if rc.status_code == 200:
                comments = [{"author": (x.get("user") or {}).get("login"), "at": x.get("created_at"),
                             "author_association": x.get("author_association"),
                             "body": _clean(x.get("body"), 6000)} for x in rc.json()]
        out["comment_list"] = comments
    return out


async def comment_issue(owner: str, repo: str, number: int, body: str) -> dict[str, Any]:
    if not token():
        raise RuntimeError("manca GITHUB_TOKEN (Impostazioni → Chiavi API)")
    from .secretscan import mask
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(f"{API}/repos/{owner}/{repo}/issues/{int(number)}/comments", headers=_headers(),
                         json={"body": mask(body)[:60000]})
    if r.status_code not in (200, 201):
        hint = " (serve il permesso Issues: Write)" if r.status_code in (403, 404) else ""
        raise RuntimeError(f"GitHub ha rifiutato il commento ({r.status_code}){hint}")
    j = r.json()
    return {"id": j["id"], "url": j["html_url"]}


async def project_issues(db: Any, project: dict[str, Any], state: str = "open", labels: str = "", query: str = "",
                         limit: int = 30) -> dict[str, Any]:
    """A project's issues, each with the latest factory run that worked on it (pipeline input `issue`)."""
    gh = await project_repo(project)
    if not gh:
        return {"available": False, "reason": "il progetto non ha un remote GitHub (origin)", "issues": []}
    issues = await list_issues(gh[0], gh[1], state, labels, query, limit)
    runs: dict[int, dict[str, Any]] = {}
    for r in db.list_runs(300, project["id"]):
        n = (r.get("inputs") or {}).get("issue")
        if n and int(n) not in runs:
            runs[int(n)] = {"id": r["id"], "status": r["status"], "pipeline": r["pipeline"],
                            "cost": round(r.get("cost_usd") or 0, 2)}
    for i in issues:
        i["run"] = runs.get(i["number"])
    return {"available": True, "repo": f"{gh[0]}/{gh[1]}", "issues": issues}
