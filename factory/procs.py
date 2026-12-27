"""Child processes and containers that never outlive what started them.

Every subprocess runs in its own session (process group), so stopping it stops its children too;
every live process and container is registered, so a server shutdown can stop whatever is left.
Containers carry labels (`aifactory=1`, `aifactory.data=<id of this data dir>`) so that the janitor
can find the ones a crashed server left behind.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import signal
from typing import Any

from .config import DATA_DIR

DATA_ID = hashlib.sha1(str(DATA_DIR.resolve()).encode()).hexdigest()[:12]
# aifactory.root: the data directory itself, so a later sweep can tell that an installation is gone (a test's
# temporary directory) and remove what it left
LABELS = ["--label", "aifactory=1", "--label", f"aifactory.data={DATA_ID}", "--label", f"aifactory.root={DATA_DIR.resolve()}"]

LIVE: set[asyncio.subprocess.Process] = set()
CONTAINERS: set[str] = set()
NETWORKS: set[str] = set()           # docker networks of live previews
IMAGES_IN_USE: dict[str, int] = {}     # prepared image → containers running from it now
IMAGE_TOUCHED: dict[str, float] = {}   # prepared image → last time a command asked for it

_LOCK_FD: int | None = None


def acquire_server_lock(wait_s: float = 30) -> None:
    """One server per data directory: a second one would treat the first one's containers and
    worktrees as leftovers. Waits up to `wait_s` (a restart: the old server is still cleaning up),
    then raises RuntimeError if another server still holds the lock."""
    global _LOCK_FD
    import fcntl
    import time
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(DATA_DIR / ".server.lock", os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.time() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() < deadline:
                time.sleep(0.5)
                continue
        os.close(fd)
        raise RuntimeError(f"un altro server aiFactory sta già usando {DATA_DIR}: fermalo prima di avviarne un "
                           "secondo (o usa un'altra cartella dati con FACTORY_DATA)") from None
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    _LOCK_FD = fd


def release_server_lock() -> None:
    global _LOCK_FD
    if _LOCK_FD is not None:
        import fcntl
        fcntl.flock(_LOCK_FD, fcntl.LOCK_UN)
        os.close(_LOCK_FD)
        _LOCK_FD = None


def touch_image(tag: str) -> None:
    import time
    IMAGE_TOUCHED[tag] = time.time()


def image_busy(tag: str, within_s: float = 3600) -> bool:
    import time
    return IMAGES_IN_USE.get(tag, 0) > 0 or time.time() - IMAGE_TOUCHED.get(tag, 0) < within_s


async def spawn(*args: str, **kw: Any) -> asyncio.subprocess.Process:
    proc = await asyncio.create_subprocess_exec(*args, start_new_session=True, **kw)
    LIVE.add(proc)
    return proc


def kill_tree(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL the process group (the process and everything it started)."""
    if proc.returncode is not None:
        LIVE.discard(proc)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def reap(proc: asyncio.subprocess.Process, timeout: float = 5) -> None:
    """Kill the tree and wait for the exit status, so the process is not left as a zombie and its
    pipes are closed while the event loop is still running."""
    kill_tree(proc)
    try:
        await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError, ProcessLookupError):
        pass
    finally:
        LIVE.discard(proc)


async def communicate(proc: asyncio.subprocess.Process, timeout: float,
                      data: bytes | None = None) -> tuple[bytes, bytes, bool]:
    """proc.communicate with a timeout; on timeout or cancellation the whole process tree is killed."""
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=timeout)
        return out or b"", err or b"", False
    except asyncio.TimeoutError:
        kill_tree(proc)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=5)
        except Exception:
            out, err = b"", b""
        return out or b"", err or b"", True
    except asyncio.CancelledError:
        await asyncio.shield(reap(proc))
        raise
    finally:
        if proc.returncode is not None:
            LIVE.discard(proc)


async def docker_kill(name: str, remove: bool = False) -> None:
    cmd = ["docker", "rm", "-f", "-v", name] if remove else ["docker", "kill", name]  # -v: its anonymous volumes too
    try:
        p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL,
                                                 stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(p.wait(), timeout=30)
    except (OSError, asyncio.TimeoutError):
        pass


async def stop_all() -> None:
    """Server shutdown: kill every container and process still running."""
    await asyncio.gather(*(docker_kill(n, remove=True) for n in list(CONTAINERS)), return_exceptions=True)
    CONTAINERS.clear()
    for p in list(LIVE):
        kill_tree(p)
    LIVE.clear()
    try:  # Claude Agent SDK: its CLI processes are started by the SDK, not by spawn
        from claude_agent_sdk._internal.transport import subprocess_cli as _sdk
        for p in list(getattr(_sdk, "_ACTIVE_CHILDREN", ()) or ()):
            try:
                p.kill()
            except Exception:
                pass
    except ImportError:
        pass
