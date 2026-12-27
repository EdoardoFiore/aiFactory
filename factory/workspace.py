"""Per-run workspaces as git worktrees: the source repository is never modified."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .config import DATA_DIR

GIT_ID = ["-c", "user.name=aiFactory", "-c", "user.email=factory@localhost", "-c", "commit.gpgsign=false"]
FRONTEND_EXT = {".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".sass", ".less", ".html"}
# Words in a changed path that mark code where a security mistake is likely and costly (generic: names any
# stack uses for authentication, secrets, crypto, permissions, input handling, payments, infrastructure).
# A change touching them gets the strongest models for its security review and approval.
SENSITIVE_WORDS = {
    "auth", "authn", "authz", "login", "logout", "signin", "signup", "session", "sessions", "token", "tokens", "jwt",
    "oauth", "oidc", "saml", "sso", "password", "passwords", "passwd", "secret", "secrets", "credential",
    "credentials", "crypto", "cipher", "encrypt", "decrypt", "hmac", "signature", "permission", "permissions",
    "acl", "rbac", "policy", "policies", "middleware", "csrf", "cors", "sanitize", "sanitizer", "upload",
    "uploads", "payment", "payments", "billing", "checkout", "admin", "migration", "migrations", "webhook",
    "webhooks", "security", "firewall", "dockerfile", "nginx", "sudoers", "iam", "keys", "certs",
}
# Constructs in added lines that often carry injection or deserialization risks, in any of the usual stacks.
SENSITIVE_CODE = re.compile(r"\b(eval|exec|system|popen|shell_exec|passthru)\s*\(|shell\s*=\s*True|subprocess\.|"
                            r"child_process|pickle\.loads?|yaml\.load\(|unserialize\(|innerHTML|dangerouslySetInnerHTML|"
                            r"\b(SELECT|INSERT|UPDATE|DELETE)\b.+\b(FROM|INTO|SET|WHERE)\b|\braw\s*\(|unsafe\s*\{")


def sensitive_paths(paths: list[str], text: str = "") -> list[str]:
    """The changed paths whose names mark security-relevant code, plus `(code)` when added lines use constructs
    that often carry injection risks."""
    out = []
    for p in paths:
        words = {w.lower() for w in re.split(r"[/_.\-\s]+|(?<=[a-z])(?=[A-Z])", p) if w}
        if words & SENSITIVE_WORDS:
            out.append(p)
    added = "\n".join(ln[1:] for ln in text.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    if SENSITIVE_CODE.search(added):
        out.append("(code)")
    return out
COPY_IGNORE = shutil.ignore_patterns(".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
                                     ".next", "target", ".mypy_cache", ".pytest_cache")


# Git runs on this computer, not in the sandbox: nothing from the repository may run with it. Hooks (e.g. a
# tracked .husky/ wired by core.hooksPath) and an fsmonitor command are switched off for every call.
SAFE_GIT = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


async def git(*args: str, cwd: Path, check: bool = True, env: dict[str, str] | None = None,
              timeout: float = 600) -> str:
    from . import procs
    proc = await procs.spawn("git", *SAFE_GIT, *args, cwd=str(cwd), stdout=asyncio.subprocess.PIPE,
                             stderr=asyncio.subprocess.PIPE, **({"env": env} if env else {}))
    out, err, timed_out = await procs.communicate(proc, timeout)
    if timed_out:
        raise RuntimeError(f"git {' '.join(args)}: timed out")
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {err.decode().strip()[:500]}")
    return out.decode("utf-8", "replace")


_REPO_LOCKS: dict[str, asyncio.Lock] = {}


def repo_lock(repo: Path) -> asyncio.Lock:
    """Worktree add/remove/prune on one repository, one at a time (git keeps shared admin files)."""
    return _REPO_LOCKS.setdefault(str(repo.resolve()), asyncio.Lock())


async def is_git_repo(path: Path) -> bool:
    try:
        out = await git("rev-parse", "--is-inside-work-tree", cwd=path)
        return out.strip() == "true"
    except Exception:
        return False


async def create(run_id: str, project_path: Path, mode: str, ref: str | None = None) -> dict[str, Any]:
    """mode: write (new branch factory/<run>) | read (detached). Returns ws, base_commit, branch, warnings."""
    ws = DATA_DIR / "workspaces" / run_id
    ws.parent.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    if await is_git_repo(project_path):
        top = Path((await git("rev-parse", "--show-toplevel", cwd=project_path)).strip())
        base = (await git("rev-parse", ref or "HEAD", cwd=top)).strip()
        dirty = (await git("status", "--porcelain", cwd=top)).strip()
        if dirty and not ref:
            warnings.append("the repository has uncommitted changes: the run uses the last commit only")
        branch = None
        if ws.exists():
            raise RuntimeError(f"workspace {ws} already exists")
        async with repo_lock(top):
            if mode == "write":
                branch = f"factory/{run_id}"
                await git("worktree", "add", "-b", branch, str(ws), base, cwd=top)
            else:
                await git("worktree", "add", "--detach", str(ws), base, cwd=top)
        return {"ws": ws, "base_commit": base, "branch": branch, "source": str(top), "warnings": warnings}
    # not a git repository: copy it and make a private git history for diffs
    shutil.copytree(project_path, ws, ignore=COPY_IGNORE, symlinks=True)
    await git("init", "-q", cwd=ws)
    await git("add", "-A", cwd=ws)
    await git(*GIT_ID, "commit", "-q", "--allow-empty", "-m", "factory base", cwd=ws)
    base = (await git("rev-parse", "HEAD", cwd=ws)).strip()
    warnings.append("the project is not a git repository: the run works on a copy")
    return {"ws": ws, "base_commit": base, "branch": None, "source": None, "warnings": warnings}


def drop_sandbox_links(ws: Path) -> None:
    """Remove the node_modules -> /node_modules links the sandbox makes (sandbox.NODE_LINK), anywhere in the
    first levels of the workspace: they point into the container and must never be committed."""
    # glob() skips links whose target does not exist on the host, which is the case here: walk by hand
    dirs, cands = [ws], []
    for _ in range(3):
        nxt = []
        for d in dirs:
            cands.append(d / "node_modules")
            try:
                nxt += [Path(e.path) for e in os.scandir(d) if e.is_dir(follow_symlinks=False) and e.name not in (".git", "node_modules")]
            except OSError:
                pass
        dirs = nxt
    for cand in cands:
        try:
            if cand.is_symlink() and os.readlink(cand) == "/node_modules":
                cand.unlink()
        except OSError:
            pass


async def diff(ws: Path, base: str, max_chars: int = 200000) -> dict[str, Any]:
    drop_sandbox_links(ws)
    await git("add", "-A", cwd=ws)
    text = await git("diff", "--cached", "--no-color", base, cwd=ws)
    numstat = await git("diff", "--cached", "--numstat", base, cwd=ws)
    files, added, removed = [], 0, 0
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            a = int(parts[0]) if parts[0].isdigit() else 0
            r = int(parts[1]) if parts[1].isdigit() else 0
            added += a
            removed += r
            files.append({"path": parts[2], "added": a, "removed": r})
    frontend = any(Path(f["path"]).suffix in FRONTEND_EXT for f in files)
    truncated = len(text) > max_chars
    return {
        "text": text[:max_chars] + ("\n… [diff truncated]" if truncated else ""),
        "stats": {"files": files, "added": added, "removed": removed, "changed": len(files),
                  "frontend": frontend, "truncated": truncated,
                  "sensitive": sensitive_paths([f["path"] for f in files], text)},
        "empty": not files,
    }


async def commit(ws: Path, message: str) -> str | None:
    drop_sandbox_links(ws)
    await git("add", "-A", cwd=ws)
    status = (await git("status", "--porcelain", cwd=ws)).strip()
    if not status:
        return None
    await git(*GIT_ID, "commit", "-q", "-m", message, cwd=ws)
    return (await git("rev-parse", "HEAD", cwd=ws)).strip()


CKPT_REF = "refs/aifactory/checkpoint/"


async def checkpoint(ws: Path, run_id: str, label: str) -> dict[str, str]:
    """The worktree's files as they are now, saved as a commit object outside every branch (ref
    refs/aifactory/checkpoint/<run>), through a separate index: the branch, the index and the files of the
    run are not touched. A run interrupted by a restart resumes from its last checkpoint."""
    import os
    drop_sandbox_links(ws)
    idx = DATA_DIR / "tmp" / f"ckpt-{run_id}.index"
    idx.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
    try:
        head = (await git("rev-parse", "HEAD", cwd=ws)).strip()
        await git("read-tree", head, cwd=ws, env=env)
        await git("add", "-A", cwd=ws, env=env)
        tree = (await git("write-tree", cwd=ws, env=env)).strip()
        sha = (await git(*GIT_ID, "commit-tree", tree, "-p", head, "-m", f"aiFactory checkpoint: {label}",
                         cwd=ws, env=env)).strip()
    finally:
        idx.unlink(missing_ok=True)
    await git("update-ref", CKPT_REF + run_id, sha, cwd=ws)
    return {"sha": sha, "head": head, "label": label}


async def restore(ws: Path, ckpt: dict[str, str] | None, base: str) -> str:
    """Make a fresh worktree of a resumed run's branch hold what its last checkpoint saved: the branch back
    to the commit it had then (a wip commit made when the server stopped is dropped: the checkpoint is the
    clean state), the files as they were, uncommitted. Without a checkpoint, the branch goes back to the
    run's base commit. Returns a description for the run log."""
    if ckpt and ckpt.get("sha"):
        await git("reset", "-q", "--hard", ckpt["head"], cwd=ws)
        await git("read-tree", "-u", "--reset", ckpt["sha"], cwd=ws)
        await git("reset", "-q", cwd=ws)  # files stay, index back to HEAD
        return f"ripreso dal checkpoint dopo «{ckpt.get('label', '?')}»"
    await git("reset", "-q", "--hard", base, cwd=ws)
    return "nessun checkpoint: ripreso dal commit di partenza"


async def drop_checkpoint(repo: Path, run_id: str) -> None:
    await git("update-ref", "-d", CKPT_REF + run_id, cwd=repo, check=False)


async def attach(run_id: str, project_path: Path, branch: str) -> dict[str, Any]:
    """A worktree on an existing branch (a resumed run continues the interrupted run's branch)."""
    ws = DATA_DIR / "workspaces" / run_id
    ws.parent.mkdir(parents=True, exist_ok=True)
    if ws.exists():
        raise RuntimeError(f"workspace {ws} already exists")
    top = Path((await git("rev-parse", "--show-toplevel", cwd=project_path)).strip())
    async with repo_lock(top):
        await git("worktree", "prune", cwd=top, check=False)
        await git("worktree", "add", str(ws), branch, cwd=top)
    return {"ws": ws, "branch": branch, "source": str(top), "warnings": []}


async def remove(ws: Path, source: str | None) -> None:
    if source:
        async with repo_lock(Path(source)):
            await git("worktree", "remove", "--force", str(ws), cwd=Path(source), check=False)
    if ws.exists():
        shutil.rmtree(ws, ignore_errors=True)
