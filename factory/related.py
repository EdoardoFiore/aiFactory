"""Related sources of a run: other factory projects, online repositories and web sites that a run may read.

A run works on one project, but a task often needs another one: a documentation site for an application,
a client of an API that lives in another repository, a new version of an existing site. A run can name
related sources (pipeline input of type `projects`, or the project's `related_projects` setting):

- a factory project (name or id): its knowledge (PROJECT.md, modules, briefs) and its code, read through a
  detached worktree of its default branch;
- an online repository (`owner/repo`, an https URL on a git host, any URL ending in .git, or `repo:<url>`):
  a shallow clone for this run only;
- a web site or web app (`https://…`, or `site:<url>`): up to a few dozen public pages of the same host,
  saved as text (robots.txt respected, no private addresses).

Everything is read-only for the agents (tool read roots) and lives under data/workspaces/<run>.ref-<n>,
removed when the run ends (stray ones by the janitor). Nothing of the source is executed.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from .config import DATA_DIR

GIT_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")
REF_SEP = ".ref-"           # data/workspaces/<run id>.ref-<n>: the janitor keeps it while the run is active
MAX_SITE_PAGES = 30
MAX_PAGE_BYTES = 1_500_000
CLONE_TIMEOUT_S = 300


@dataclass
class Related:
    kind: str                       # project | repo | site
    name: str
    source: str                     # project id, clone URL or site URL
    path: Path | None = None        # what agents read: worktree, clone or saved pages
    kdir: Path | None = None        # knowledge of a factory project
    commit: str = ""
    branch: str = ""
    knowledge_commit: str = ""      # commit the project's last onboarding read
    behind: int = 0                 # commits on the default branch since that onboarding
    changed: list[str] = field(default_factory=list)
    pages: int = 0
    notes: list[str] = field(default_factory=list)
    worktree_of: str | None = None  # source repository of a worktree, for its removal

    def view(self) -> dict[str, Any]:
        """What prompts see."""
        k = self.kdir
        project_md = ""
        files: list[str] = []
        if k and k.is_dir():
            p = k / "PROJECT.md"
            project_md = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
            files = sorted(x.relative_to(k).as_posix() for x in k.rglob("*") if x.is_file())[:80]
        return {"kind": self.kind, "name": self.name, "source": self.source if self.kind != "project" else "",
                "path": str(self.path) if self.path else "", "kdir": str(k) if k and files else "",
                "knowledge_files": files, "project_md": project_md, "commit": self.commit[:10],
                "branch": self.branch, "knowledge_commit": self.knowledge_commit[:10], "behind": self.behind,
                "changed": self.changed[:60], "pages": self.pages, "notes": self.notes}


def parse(spec: str, projects: list[dict[str, Any]]) -> tuple[str, str, str]:
    """(kind, name, source) of one reference as written by the user or the assistant."""
    s = str(spec).strip()
    if not s:
        raise ValueError("riferimento vuoto")
    for p in projects:
        if s in (p["id"], p["name"]) or s.lower() == p["name"].lower():
            return "project", p["name"], p["id"]
    low = s.lower()
    if low.startswith("site:"):
        return "site", *_site(s[5:].strip())
    if low.startswith("repo:"):
        return "repo", *_repo(s[5:].strip())
    from .github import SHORT_RX
    if SHORT_RX.match(s):
        return "repo", *_repo(s)
    if low.startswith(("http://", "https://")):
        host = (urlparse(s).hostname or "").lower()
        if s.rstrip("/").endswith(".git") or host in GIT_HOSTS or host.endswith(tuple("." + h for h in GIT_HOSTS)):
            return "repo", *_repo(s)
        return "site", *_site(s)
    raise ValueError(f"riferimento non riconosciuto: {s[:80]} (un progetto della factory, owner/repo, "
                     "un URL di repository o di un sito)")


def _repo(s: str) -> tuple[str, str]:
    from .github import normalise_url
    url, name = normalise_url(s.removesuffix("/"))
    return name, url


def _norm(url: str) -> str:
    """One spelling per page: no fragment, '/' for an empty path (https://a.b and https://a.b/ are one page)."""
    u = urlparse(urldefrag(url)[0])
    return u._replace(path=u.path or "/").geturl()


def _site(s: str) -> tuple[str, str]:
    u = urlparse(s)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError(f"URL di sito non valido: {s[:80]}")
    return u.hostname, _norm(s)


def resolve(specs: list[str], projects: list[dict[str, Any]], own_id: str | None) -> list[str]:
    """Validate references before a run starts; returns them normalised (project names, URLs), in order,
    without duplicates and without the run's own project."""
    out: list[str] = []
    for s in specs:
        kind, name, source = parse(s, projects)
        if kind == "project" and source == own_id:
            continue
        key = name if kind == "project" else f"{kind}:{source}"
        if key not in out:
            out.append(key)
    return out


def specs_for(inputs: dict[str, Any], pipeline: dict[str, Any], project: dict[str, Any] | None) -> list[str]:
    """The references a run asked for: its `projects` inputs, else the project's related_projects setting."""
    got: list[str] = []
    for spec in pipeline.get("inputs", []):
        if spec.get("type") == "projects" and inputs.get(spec["name"]):
            got += list(inputs[spec["name"]])
    if not got and project:
        raw = str(((project.get("settings") or {}).get("related_projects")) or "")
        got = [x.strip() for x in re.split(r"[,\n]", raw) if x.strip()]
    return got


# -- preparing them for a run ------------------------------------------------------------------------------

async def prepare(rid: str, specs: list[str], db: Any, runner: Any, log: Any, warn: Any,
                  mock: bool = False) -> list[Related]:
    """Make every reference readable for the run. A reference that cannot be prepared is a warning: the run
    goes on without it, and says so."""
    projects = db.list_projects()
    out: list[Related] = []
    for i, s in enumerate(specs, 1):
        try:
            kind, name, source = parse(s, projects)
            dest = DATA_DIR / "workspaces" / f"{rid}{REF_SEP}{i}"
            if kind == "project":
                r = await _project(rid, db.get_project(source), dest, db, runner)
            elif kind == "repo":
                r = await _clone(name, source, dest, mock)
            else:
                r = await _crawl(name, source, dest, mock)
            out.append(r)
            log(summary(r))
            for n in r.notes:
                warn(f"{r.name}: {n}")
        except Exception as e:  # noqa: BLE001 - reported, the run continues without this source
            warn(f"riferimento {s}: non disponibile ({type(e).__name__}: {str(e)[:200]})")
    return out


def summary(r: Related) -> str:
    if r.kind == "project":
        k = f"knowledge al commit {r.knowledge_commit[:10]}" if r.knowledge_commit else (
            "knowledge senza commit registrato" if r.kdir and (r.kdir / "PROJECT.md").is_file() else "senza onboarding")
        extra = f", {r.behind} commit più recenti" if r.behind else ""
        return f"progetto collegato {r.name}: codice {r.branch}@{r.commit[:10]} in sola lettura, {k}{extra}"
    if r.kind == "repo":
        return f"repository collegato {r.source}: clone in sola lettura {r.branch}@{r.commit[:10]}"
    return f"sito collegato {r.source}: {r.pages} pagine salvate come testo"


async def _project(rid: str, p: dict[str, Any] | None, dest: Path, db: Any, runner: Any) -> Related:
    from . import workspace
    from .branches import default_branch
    if not p:
        raise ValueError("progetto inesistente")
    repo = Path(p["path"])
    r = Related("project", p["name"], p["id"], kdir=runner.knowledge_dir(p))
    if not (r.kdir / "PROJECT.md").is_file():
        r.notes.append("nessun onboarding: si legge solo il codice (l'onboarding lo renderebbe più preciso)")
    if not await workspace.is_git_repo(repo):
        r.path, r.notes = repo, r.notes + ["non è un repository git: si legge la cartella così com'è"]
        return r
    branch = await default_branch(repo)
    w = await workspace.create(dest.name, repo, "read", branch)
    r.path, r.commit, r.branch, r.worktree_of = w["ws"], w["base_commit"], branch, w["source"]
    onb = _last_onboarding(db, p["id"])
    if onb:
        r.knowledge_commit = onb
        try:
            r.behind = int((await workspace.git("rev-list", "--count", f"{onb}..{r.commit}", cwd=repo)).strip() or 0)
            if r.behind:
                names = await workspace.git("diff", "--name-only", onb, r.commit, cwd=repo)
                r.changed = [x for x in names.splitlines() if x][:200]
                r.notes.append(f"la knowledge precede {r.behind} commit ({len(r.changed)} file cambiati): "
                               "per quei file vale il codice")
        except RuntimeError:
            r.notes.append("il commit dell'ultimo onboarding non è più nella storia: verificare sul codice")
    return r


def _last_onboarding(db: Any, pid: str) -> str:
    try:
        rows = db.query("SELECT base_commit FROM runs WHERE project_id=? AND pipeline='onboarding' "
                        "AND status='done' AND base_commit IS NOT NULL ORDER BY created_at DESC LIMIT 1", (pid,))
    except Exception:  # noqa: BLE001
        return ""
    return rows[0]["base_commit"] if rows else ""


async def _clone(name: str, url: str, dest: Path, mock: bool) -> Related:
    from . import procs, workspace
    from .github import _git_env
    r = Related("repo", name, url, path=dest)
    if mock:
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "README.md").write_text(f"# {name}\n[mock] clone of {url}\n", encoding="utf-8")
        r.branch, r.commit = "main", "0" * 40
        return r
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = await procs.spawn("git", *workspace.SAFE_GIT, "-c", "core.hooksPath=/dev/null", "clone", "--depth", "1",
                             "--single-branch", "--no-tags", "--", url, str(dest),
                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_git_env(url))
    _, err, timed_out = await procs.communicate(proc, CLONE_TIMEOUT_S)
    if timed_out or proc.returncode != 0:
        await workspace.remove(dest, None)
        raise RuntimeError("clone non riuscito: " + ("tempo scaduto" if timed_out else err.decode()[-300:].strip()))
    r.commit = (await workspace.git("rev-parse", "HEAD", cwd=dest)).strip()
    r.branch = (await workspace.git("rev-parse", "--abbrev-ref", "HEAD", cwd=dest)).strip()
    return r


async def _crawl(host: str, start: str, dest: Path, mock: bool) -> Related:
    """Public pages of one host, breadth-first from `start`, saved as text with their links."""
    import httpx
    from urllib import robotparser
    from .tools import _public_host, html_to_text
    r = Related("site", host, start, path=dest)
    pages_dir = dest / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    index: list[dict[str, Any]] = []
    if mock:
        (pages_dir / "001.md").write_text(f"URL: {start}\n\n[mock] page text\n", encoding="utf-8")
        index.append({"file": "pages/001.md", "url": start, "title": host, "status": 200})
    else:
        robots = robotparser.RobotFileParser()
        agent = "aiFactory-reader/0.1"
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, headers={"User-Agent": agent}) as client:
            base = f"{urlparse(start).scheme}://{host}"
            try:
                rb = await client.get(base + "/robots.txt")
                robots.parse(rb.text.splitlines() if rb.status_code == 200 else [])
            except httpx.HTTPError:
                robots.parse([])
            queue, seen = [start], {start}
            while queue and len(index) < MAX_SITE_PAGES:
                url = queue.pop(0)
                u = urlparse(url)
                if u.hostname != host or not robots.can_fetch(agent, url):
                    continue
                if not await asyncio.to_thread(_public_host, host):
                    raise RuntimeError("indirizzo privato o non risolvibile")
                try:
                    resp = await client.get(url)
                except httpx.HTTPError as e:
                    r.notes.append(f"{url}: {type(e).__name__}")
                    continue
                if resp.is_redirect and resp.headers.get("location"):
                    nxt = _norm(urljoin(url, resp.headers["location"]))
                    if nxt not in seen:
                        seen.add(nxt)
                        queue.insert(0, nxt)
                    continue
                ctype = resp.headers.get("content-type", "")
                if "html" not in ctype and "text/" not in ctype:
                    continue
                raw = resp.content[:MAX_PAGE_BYTES].decode(resp.encoding or "utf-8", "replace")
                title = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
                links = []
                for href in re.findall(r"""(?i)<a\s[^>]*href=["']([^"'#][^"']*)["']""", raw):
                    full = _norm(urljoin(url, href.strip()))
                    if urlparse(full).hostname == host and full not in links:
                        links.append(full)
                        if full not in seen and not re.search(r"\.(png|jpe?g|gif|svg|webp|ico|pdf|zip|css|js)$",
                                                              full, re.I):
                            seen.add(full)
                            queue.append(full)
                n = len(index) + 1
                text = html_to_text(raw) if "html" in ctype else raw
                f = pages_dir / f"{n:03d}.md"
                f.write_text(f"URL: {url}\nStatus: {resp.status_code}\n\n{text}\n\nLinks:\n" + "\n".join(links[:200]),
                             encoding="utf-8")
                index.append({"file": f"pages/{n:03d}.md", "url": url, "status": resp.status_code,
                              "title": re.sub(r"\s+", " ", title.group(1)).strip()[:200] if title else ""})
                await asyncio.sleep(0.2)  # polite pace
            if queue:
                r.notes.append(f"letto solo l'inizio del sito: {MAX_SITE_PAGES} pagine")
    (dest / "index.json").write_text(json.dumps({"start": start, "at": time.strftime("%Y-%m-%d %H:%M"),
                                                 "pages": index}, ensure_ascii=False, indent=1), encoding="utf-8")
    r.pages = len(index)
    if not index:
        raise RuntimeError("nessuna pagina leggibile")
    return r


async def release(refs: list[Related]) -> None:
    from . import workspace
    for r in refs:
        if r.path and REF_SEP in r.path.name:  # never the project folder itself (a non-git project)
            await workspace.remove(r.path, r.worktree_of)
