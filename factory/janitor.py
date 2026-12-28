"""Leftovers that would pile up over months: containers, worktrees, prepared images, old job events.

Runs at startup (a crash or a kill leaves things behind), every few hours, and on demand from
Settings → Manutenzione. It only touches what this data directory created: containers and images
labelled with its id (plus unlabelled `aifactory-prep` images and stopped `factory-*` containers from
before the labels), worktrees under data/workspaces that no active run or job owns.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from . import procs, workspace
from .config import DATA_DIR, ROOT, limits_config

IMAGE_GRACE_S = 24 * 3600      # a prepared image no project points at is kept this long (branch switches)
MIN_AGE_S = 120                # anything younger may belong to work that is starting right now
JOB_EVENTS_DAYS = 3            # job progress events (the job row keeps its own log)
JOBS_KEEP_DAYS = 60


def _adopts_unlabelled() -> bool:
    """Images and containers from before the labels have no owner mark: only the main installation
    (the default data directory) claims them, never a test or a second data directory."""
    return DATA_DIR.resolve() == (ROOT / "data").resolve()


def _labels(s: str | dict | None) -> dict[str, str]:
    if isinstance(s, dict):
        return s
    out = {}
    for part in (s or "").split(","):
        k, _, v = part.partition("=")
        if k:
            out[k] = v
    return out


def orphan(labels: str | dict | None) -> bool:
    """Left by another installation whose data directory no longer exists (a test run, a removed copy)."""
    lb = _labels(labels)
    root = lb.get("aifactory.root")
    return bool(root) and lb.get("aifactory.data") != procs.DATA_ID and not Path(root).exists()


async def _sh(*args: str, timeout: float = 60) -> tuple[int, str]:
    try:
        p = await procs.spawn(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except OSError as e:
        return 127, str(e)
    out, _, timed_out = await procs.communicate(p, timeout)
    return (p.returncode if not timed_out else -9) or 0, out.decode("utf-8", "replace")


# -- containers ------------------------------------------------------------------------------

async def stray_containers() -> list[dict[str, str]]:
    if not shutil.which("docker"):
        return []
    code, out = await _sh("docker", "ps", "-a", "--format", "{{json .}}")
    if code != 0:
        return []
    found = []
    for line in out.splitlines():
        try:
            c = json.loads(line)
        except ValueError:
            continue
        name, labels, state = c.get("Names", ""), c.get("Labels", ""), c.get("State", "")
        ours = f"aifactory.data={procs.DATA_ID}" in labels or orphan(labels)
        legacy = (_adopts_unlabelled() and name.startswith("factory-") and "aifactory=" not in labels
                  and state != "running")
        # running containers of this data dir that no live task owns are leftovers too: the server lock
        # guarantees no other server shares this data dir
        if (ours or legacy) and name not in procs.CONTAINERS:
            found.append({"name": name, "state": state, "image": c.get("Image", ""), "status": c.get("Status", "")})
    return found


# -- worktrees ---------------------------------------------------------------------------------

def _source_of(ws: Path) -> Path | None:
    """The repository a worktree belongs to, from its `.git` file (gitdir: <repo>/.git/worktrees/<name>)."""
    g = ws / ".git"
    if g.is_file():
        line = g.read_text(errors="replace").strip()
        if line.startswith("gitdir:"):
            p = Path(line.split(":", 1)[1].strip())
            if p.parent.name == "worktrees":
                return p.parent.parent.parent
    return None


Active = Callable[[], set[str]] | set[str]


def _now(a: Active) -> set[str]:
    return a() if callable(a) else a


def _owned(name: str, runs: Active, jobs: Active) -> bool:
    """Asked again right before each removal: work may have started since the sweep began."""
    if name in _now(runs) or name.split(".ref-", 1)[0] in _now(runs):  # a run's related sources (factory.related)
        return True
    for prefix in ("prepare-", "detect-", "preview-"):  # detached worktrees of jobs
        if name.startswith(prefix) and name[len(prefix):] in _now(jobs):
            return True
    return False


def _overseer_owned(name: str) -> bool:
    """ov-<id>: the worktree of an overseer conversation, kept as long as the conversation exists (deleting the
    conversation releases it)."""
    if not name.startswith("ov-"):
        return False
    return (DATA_DIR / "overseer" / name[3:] / "conv.json").exists()


def stray_workspaces(active_runs: Active, active_jobs: Active) -> list[dict[str, Any]]:
    root = DATA_DIR / "workspaces"
    if not root.is_dir():
        return []
    out = []
    for ws in sorted(root.iterdir()):
        if not ws.is_dir():
            continue
        name = ws.name
        try:
            young = time.time() - ws.stat().st_mtime < MIN_AGE_S
        except OSError:
            continue
        if young or _owned(name, active_runs, active_jobs) or _overseer_owned(name):
            continue
        src = _source_of(ws)
        out.append({"name": name, "path": str(ws), "source": str(src) if src else None})
    return out


async def release_workspace(ws: Path, source: str | None, branch: str | None, note: str) -> str | None:
    """Remove a worktree. Work not yet committed on a factory branch is committed first, so the branch
    keeps everything; read-only worktrees are simply removed. Returns the wip commit, if any."""
    sha = None
    if branch and ws.exists():
        try:
            sha = await workspace.commit(ws, f"aiFactory: lavoro non concluso ({note})")
        except Exception:
            sha = None
    await workspace.remove(ws, source)
    return sha


async def _branch_of(ws: Path) -> str | None:
    try:
        b = (await workspace.git("rev-parse", "--abbrev-ref", "HEAD", cwd=ws)).strip()
    except Exception:
        return None
    return b if b.startswith("factory/") else None


# -- prepared images -----------------------------------------------------------------------------

def wanted_images(projects: list[dict[str, Any]]) -> set[str]:
    """Prepared images the current settings (and detection suggestions) of every project resolve to."""
    from .detect import detect
    from .sandbox import _dep_digest
    want: set[str] = set()
    default = (limits_config().get("sandbox") or {}).get("default_image", "")
    for p in projects:
        root = Path(p["path"])
        if not root.is_dir():
            continue
        st = p.get("settings") or {}
        cfgs = [(st.get("sandbox_image") or default, st.get("install_command") or "")]
        cfgs += [(c.get("image", ""), c.get("install_command", "")) for c in st.get("components") or []]
        try:
            sug = detect(root)["suggestions"]
            cfgs.append((sug.get("sandbox_image", ""), sug.get("install_command", "")))
            cfgs += [(c.get("image", ""), c.get("install_command", "")) for c in sug.get("components") or []]
        except Exception:
            pass
        for image, install in cfgs:
            if image and install.strip():
                want.add(f"aifactory-prep:{_dep_digest(root, image, install.strip())}")
    return want


def wanted_bases(projects: list[dict[str, Any]]) -> set[str]:
    """Base images a project setting, a detection suggestion or the factory's own configuration names."""
    from .detect import detect
    lc = limits_config()
    sb, ov, pv = lc.get("sandbox") or {}, (lc.get("overseer") or {}).get("devbox") or {}, lc.get("preview") or {}
    want = {sb.get("default_image") or "", sb.get("egress_proxy_image") or "python:3.12-alpine",
            ov.get("image") or "node:22-bookworm", pv.get("proxy_image") or "alpine/socat:1.8.0.3"}
    for p in projects:
        st = p.get("settings") or {}
        want |= {st.get("sandbox_image") or ""} | {c.get("image", "") for c in st.get("components") or []}
        root = Path(p["path"])
        if root.is_dir():
            try:
                sug = detect(root)["suggestions"]
                want |= {sug.get("sandbox_image", "")} | {c.get("image", "") for c in sug.get("components") or []}
            except Exception:
                pass
    return {w for w in want if w}


async def prepared_images() -> list[dict[str, Any]]:
    if not shutil.which("docker"):
        return []
    code, out = await _sh("docker", "images", "aifactory-prep", "--format", "{{.Repository}}:{{.Tag}}")
    tags = [t for t in out.split() if t.startswith("aifactory-prep:") and not t.endswith(":<none>")]
    if code != 0 or not tags:
        return []
    code, out = await _sh("docker", "image", "inspect", *tags, timeout=60)
    try:
        info = json.loads(out) if code == 0 else []
    except ValueError:
        info = []
    res = []
    for img in info:
        labels = (img.get("Config") or {}).get("Labels") or {}
        for tag in img.get("RepoTags") or []:
            if not tag.startswith("aifactory-prep:"):
                continue
            created = img.get("Created", "")
            try:
                from datetime import datetime
                ts = datetime.fromisoformat(created[:19]).timestamp() if created else 0
            except ValueError:
                ts = 0
            res.append({"tag": tag, "size": int(img.get("Size") or 0), "created": ts,
                        "ours": labels.get("aifactory.data") == procs.DATA_ID or orphan(labels)
                        or (labels.get("aifactory.data") is None and _adopts_unlabelled()),
                        "base": labels.get("aifactory.base", "")})
    return res


# -- the sweep -----------------------------------------------------------------------------------

async def sweep(db: Any, active_runs: Active, active_jobs: Active, dry: bool = False,
                image_grace_s: float = IMAGE_GRACE_S) -> dict[str, Any]:
    report: dict[str, Any] = {"containers": [], "workspaces": [], "images": [], "events_removed": 0,
                              "jobs_removed": 0, "freed_bytes": 0, "dry": dry, "at": time.time()}

    for c in await stray_containers():
        report["containers"].append(c)
        if not dry and c["name"] not in procs.CONTAINERS:
            await procs.docker_kill(c["name"], remove=True)

    report["networks"] = []
    if shutil.which("docker"):  # preview networks of a server that died
        code, out = await _sh("docker", "network", "ls", "--filter", "label=aifactory=1",
                              "--format", "{{.Name}}\t{{.Labels}}")
        nets = []
        for line in (out.splitlines() if code == 0 else []):
            name, _, lb = line.partition("\t")
            if f"aifactory.data={procs.DATA_ID}" in lb or orphan(lb):
                nets.append(name.strip())
        for name in nets:
            if name not in procs.NETWORKS:
                report["networks"].append(name)
                if not dry:
                    await _sh("docker", "network", "rm", name)

    sources: set[str] = set()
    for w in stray_workspaces(active_runs, active_jobs):
        ws = Path(w["path"])
        w["branch"] = await _branch_of(ws) if ws.exists() else None
        report["workspaces"].append(w)
        if w["source"]:
            sources.add(w["source"])
        if not dry and not _owned(w["name"], active_runs, active_jobs):
            w["wip_commit"] = await release_workspace(ws, w["source"], w["branch"], "server fermato durante il run")
    projects = db.list_projects() if hasattr(db, "list_projects") else []
    sources |= {p["path"] for p in projects if Path(p["path"], ".git").exists()}
    if not dry:
        for s in sources:
            async with workspace.repo_lock(Path(s)):
                await workspace.git("worktree", "prune", cwd=Path(s), check=False)

    images = await prepared_images()
    want = await asyncio.to_thread(wanted_images, projects)
    now = time.time()
    for img in images:
        busy = procs.image_busy(img["tag"])
        keep = img["tag"] in want or busy or not img["ours"] or now - img["created"] < image_grace_s
        img["keep"] = keep
        img["why"] = ("in uso da un progetto" if img["tag"] in want else "usata da un comando nell'ultima ora"
                      if busy else "di un'altra installazione" if not img["ours"] else "recente"
                      if now - img["created"] < image_grace_s else "superata")
        report["images"].append(img)
        if not keep and not dry and not procs.image_busy(img["tag"]):
            code, _ = await _sh("docker", "rmi", img["tag"], timeout=120)
            img["removed"] = code == 0
            if code == 0:
                report["freed_bytes"] += img["size"]
    if not dry:
        await _sh("docker", "image", "prune", "-f", "--filter", f"label=aifactory.data={procs.DATA_ID}", timeout=120)

    # base images the factory pulled itself and nothing needs or ran for a while (the user's own are not listed)
    from . import baseimages
    report["base_images"] = []
    reg = baseimages.load()
    if reg and shutil.which("docker"):
        bases = await asyncio.to_thread(wanted_bases, projects)
        days = float((limits_config().get("sandbox") or {}).get("base_image_days") or 14)
        for image, e in sorted(reg.items()):
            if not e.get("pulled") or image in bases or now - float(e.get("last") or 0) < days * 86400:
                continue
            code, out = await _sh("docker", "ps", "-aq", "--filter", f"ancestor={image}")
            if code or out.strip():
                continue  # a container still uses it
            item = {"image": image, "last": e.get("last")}
            report["base_images"].append(item)
            if not dry:
                code, out = await _sh("docker", "rmi", image, timeout=120)
                item["removed"] = code == 0
                if code == 0 or "No such image" in out:
                    baseimages.forget(image)

    cut_ev = now - JOB_EVENTS_DAYS * 86400
    cut_jobs = now - JOBS_KEEP_DAYS * 86400
    if dry:
        report["events_removed"] = db.conn.execute(
            "SELECT COUNT(*) FROM events WHERE run_id IS NULL AND kind='job' AND ts < ?", (cut_ev,)).fetchone()[0]
        report["jobs_removed"] = db.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE finished IS NOT NULL AND finished < ?", (cut_jobs,)).fetchone()[0]
    else:
        with db.lock:
            report["events_removed"] = db.conn.execute(
                "DELETE FROM events WHERE run_id IS NULL AND kind='job' AND ts < ?", (cut_ev,)).rowcount
            report["jobs_removed"] = db.conn.execute(
                "DELETE FROM jobs WHERE finished IS NOT NULL AND finished < ?", (cut_jobs,)).rowcount
            db.conn.commit()
    return report


def summary(r: dict[str, Any]) -> str:
    imgs = [i for i in r["images"] if not i["keep"]]
    parts = [f"{len(r['containers'])} container", f"{len(r['workspaces'])} copie di lavoro",
             f"{len(imgs)} immagini superate ({r['freed_bytes'] / 1e9:.1f} GB)" if not r["dry"] else
             f"{len(imgs)} immagini superate ({sum(i['size'] for i in imgs) / 1e9:.1f} GB)",
             f"{r['events_removed']} eventi vecchi"]
    if r.get("base_images"):
        parts.append(f"{len(r['base_images'])} immagini base inutilizzate")
    return ("da pulire: " if r["dry"] else "pulito: ") + ", ".join(parts)
