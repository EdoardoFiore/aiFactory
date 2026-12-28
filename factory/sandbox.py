"""Command execution: Docker sandbox for agent/repo commands, scrubbed host env for trusted scripts."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import baseimages, egress, procs
from .procs import LABELS

SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|WEBHOOK)", re.I)


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}


def _tail(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n… [{len(text) - limit} chars elided] …\n" + text[-half:]


async def _communicate(proc: asyncio.subprocess.Process, timeout: int) -> tuple[bytes, bool]:
    out, _, timed_out = await procs.communicate(proc, timeout)
    return out, timed_out


async def _stream(proc: asyncio.subprocess.Process, timeout: int, on_line: Callable[[str], None] | None,
                  container: str | None = None) -> tuple[bytes, bool]:
    """Like _communicate, but hands every output line to on_line as it arrives. If the caller is cancelled,
    the process (and its container) is stopped too."""
    if on_line is None and container is None:
        return await _communicate(proc, timeout)
    assert proc.stdout
    buf, pending = bytearray(), b""
    deadline = time.time() + timeout
    try:
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise asyncio.TimeoutError
            chunk = await asyncio.wait_for(proc.stdout.read(4096), timeout=left)
            if not chunk:
                break
            buf += chunk
            if on_line:
                *lines, pending = re.split(rb"[\r\n]", pending + chunk)
                for ln in lines:
                    if ln.strip():
                        on_line(ln.decode("utf-8", "replace"))
        await proc.wait()
        procs.LIVE.discard(proc)
        if on_line and pending.strip():
            on_line(pending.decode("utf-8", "replace"))
        return bytes(buf), False
    except asyncio.TimeoutError:
        await _stop(proc, container)
        return bytes(buf), True
    except asyncio.CancelledError:
        await asyncio.shield(_stop(proc, container))
        raise


async def _stop(proc: asyncio.subprocess.Process, container: str | None) -> None:
    if container:
        await procs.docker_kill(container)
    await procs.reap(proc)


async def host_run(cmd: str, cwd: Path, timeout: int = 600, max_output: int = 60000) -> dict[str, Any]:
    """Run a pipeline-defined command (trusted, pinned scripts) on the host without secrets in env."""
    proc = await procs.spawn(
        "/bin/sh", "-c", cmd, cwd=str(cwd), env=clean_env(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, timed_out = await _communicate(proc, timeout)
    code = proc.returncode if not timed_out else -9
    return {"code": code, "output": _tail(out.decode("utf-8", "replace"), max_output), "timed_out": timed_out}


def docker_available() -> bool:
    return shutil.which("docker") is not None


DEP_FILES = re.compile(r"^(requirements[\w.-]*\.(txt|in|lock)|pyproject\.toml|poetry\.lock|uv\.lock|Pipfile(\.lock)?|"
                       r"setup\.(py|cfg)|package(-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.(toml|lock)|"
                       r"go\.(mod|sum)|composer\.(json|lock)|Gemfile(\.lock)?|manifest\.json|"
                       # toolchain pins: the install may fetch the toolchain they name (rustup, mise, uv)
                       r"\.?mise\.toml|\.tool-versions|\.?devcontainer\.json|rust-toolchain(\.toml)?)$")
_PREP_LOCKS: dict[str, asyncio.Lock] = {}


def _dep_digest(cwd: Path, image: str, install: str) -> str:
    """Hash of the base image, the install command and the dependency files: a new one means a new prepared image."""
    import hashlib
    # v3: /node_modules kept, writable as in CI; +corepack: pnpm/yarn installs get them from corepack
    v = "prep-v4" + ("+tools" if re.search(r"\b(pnpm|yarn|uv|poetry|pdm|hatch)\b", install) else "")  # v4: from /work
    h = hashlib.sha256(f"{v}\n{image}\n{install}\n".encode())
    # build outputs and caches too: a build writes .next/package.json, which is no dependency file of the project
    skip = {".git", "node_modules", ".venv", "venv", "target", "dist", "build", "__pycache__", ".next", ".nuxt",
            ".svelte-kit", ".turbo", ".cache", ".parcel-cache", ".output", "coverage", ".tox", ".nox",
            ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle"}
    for root, dirs, files in os.walk(cwd):
        rel = Path(root).relative_to(cwd)
        dirs[:] = sorted(d for d in dirs if d not in skip and len(rel.parts) < 4)
        for f in sorted(files):
            if DEP_FILES.match(f):
                fp = Path(root) / f
                try:
                    if fp.stat().st_size < 2_000_000:
                        h.update(str(rel / f).encode() + b"\0" + fp.read_bytes())
                except OSError:
                    pass
    return h.hexdigest()[:16]


async def _docker(*args: str, timeout: int = 60, on_line: Callable[[str], None] | None = None,
                  container: str | None = None) -> tuple[int, str]:
    proc = await procs.spawn("docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, timed_out = await _stream(proc, timeout, on_line, container)
    return (proc.returncode if not timed_out else -9), out.decode("utf-8", "replace")


# The install runs on a writable copy of the repository (CI scripts often write files next to the code,
# e.g. a generated requirements file); the copy is removed before the image is committed, so only what
# the install put outside the repository (packages, toolchains, caches) ends up in the image.
# A node_modules the install made in the project folder is moved to /node_modules: Node resolves modules by
# walking up the parent folders of /work, and /node_modules/.bin is put on PATH, so `npx eslint`,
# `npm run build` and imports work without network, while the mounted repository stays as it is.
def _egress(cfg: dict[str, Any]) -> list[str]:
    """Hosts the project allows its offline commands to reach through the egress proxy (none: no network).
    Network `registries`: the install allowlist too, for stacks that install into the project folder at the
    start of each command (PHP's vendor/), instead of the whole network."""
    net = str(cfg.get("network", "none"))
    if net == "registries":
        return egress.install_hosts(cfg)
    if net != "none":
        return []
    return egress.hosts(cfg.get("egress"))


def _network(cfg: dict[str, Any]) -> str:
    net = str(cfg.get("network", "none"))
    return "none" if net == "registries" else net


class EnvUnavailable(Exception):
    """The sandbox itself cannot run commands (no Docker, no image, the install fails): no command will work,
    so the run stops here instead of spending on an agent that tries workarounds or on fixes of failures that
    are not the code's."""


# The install runs on a copy of the repository at /work (the repository itself is mounted read-only at /src):
# what it records about the source (Python editable installs, workspace links) points to /work, where every
# later command finds the run's worktree.
PREP_SRC = "/work"
# Scripts that call ./node_modules/... by path (not through Node's resolution) find the prepared dependencies
# through a link the sandbox makes when the project has no node_modules of its own and its package.json scripts
# name a path in it. Only then: a bundler that resolves links to their real path (Next.js webpack) puts
# /node_modules outside the project and fails on its own internal aliases ("Can't resolve
# next/dist/server/route-modules/app-page/vendored/contexts/loadable"), while Node's own lookup walks up to
# /node_modules without a link, and tools that write their caches under ./node_modules (tsc's tsBuildInfoFile,
# Vite) create the folder. The factory removes the link before any diff or commit
# (workspace.drop_sandbox_links), so it never reaches a branch.
NODE_LINK = ('if [ -d /node_modules ] && [ ! -e node_modules ] && [ ! -L node_modules ] && '
             'grep -qs "node_modules/" package.json; then ln -s /node_modules node_modules 2>/dev/null || true; fi; ')
# Base images ship one installer (npm, pip): an install that calls another one gets it first, while the
# install has network. pnpm and yarn come from corepack (bundled with Node), at the version package.json
# names; uv, poetry, pdm and hatch from pip. Environments they create go outside the repository copy, which
# is removed: uv's to /opt/venv, poetry installs into the image's Python, corepack's cache to
# /opt/corepack. The same variables stay in the image, so later commands find them without network.
COREPACK_HOME = "/opt/corepack"
TOOL_ENV = {"COREPACK_HOME": COREPACK_HOME, "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
            "UV_PROJECT_ENVIRONMENT": "/opt/venv", "UV_LINK_MODE": "copy", "UV_PYTHON_DOWNLOADS": "automatic",
            "POETRY_VIRTUALENVS_CREATE": "false", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
TOOLS = (" ".join(f"export {k}={v};" for k, v in TOOL_ENV.items()) + " "
         'for pm in pnpm yarn; do case "$AIF_INSTALL" in *"$pm"*) '
         'command -v "$pm" >/dev/null 2>&1 || corepack enable "$pm" >/dev/null 2>&1 || true;; esac; done; '
         'for t in uv poetry pdm hatch; do case "$AIF_INSTALL" in *"$t "*|*"$t") command -v "$t" >/dev/null 2>&1 || '
         '{ python3 -m pip install -q "$t" 2>/dev/null || pip install -q "$t" 2>/dev/null || true; };; esac; done; ')
PREP_WRAPPER = (f'set -e; {TOOLS}rm -rf {PREP_SRC}; mkdir -p {PREP_SRC}; cp -a /src/. {PREP_SRC}/; '
                # the link to /node_modules a command may have left in the worktree is not the project's
                f'find {PREP_SRC} -maxdepth 4 -name node_modules -type l -lname /node_modules -delete; '
                f'cd "{PREP_SRC}/$AIF_DIR"; rc=0; sh -ec "$AIF_INSTALL" || rc=$?; '
                f'if [ $rc -eq 0 ] && [ -d node_modules ]; then rm -rf /node_modules; mv node_modules /node_modules; '
                f'chmod -R a+rwX /node_modules; fi; for d in {COREPACK_HOME} /opt/venv; do [ -d $d ] && chmod -R a+rwX $d || true; done; '
                f'cd /; rm -rf {PREP_SRC}; exit $rc')


def prep_tag(cwd: Path, cfg: dict[str, Any]) -> str:
    """The image commands of this repository state run in: the prepared one, or the base image (no install)."""
    install = (cfg.get("install") or "").strip()
    return f"aifactory-prep:{_dep_digest(cwd, cfg['image'], install)}" if install else cfg["image"]


async def prepared_image(cwd: Path, cfg: dict[str, Any], on_line: Callable[[str], None] | None = None,
                         announce_ready: bool = True) -> tuple[str, str | None]:
    """The project's image with its dependencies installed.

    The install command runs once, as root, with the repository mounted read-only at /src; its network is the
    egress proxy with the registry allowlist (install_network "proxy", the default), or a docker network named
    by install_network (e.g. "bridge": everything);
    the container is then committed as aifactory-prep:<digest>. Later commands run from that image without
    network. Returns (image, error)."""
    image, install = cfg["image"], (cfg.get("install") or "").strip()
    if not install:
        await baseimages.note(image)
        return image, None
    tag = prep_tag(cwd, cfg)
    procs.touch_image(tag)  # before any await: the janitor must not remove it from under us
    await baseimages.note(image)
    lock = _PREP_LOCKS.setdefault(tag, asyncio.Lock())
    async with lock:
        code, _ = await _docker("image", "inspect", tag)
        if code == 0:
            if on_line and announce_ready:
                on_line(f"immagine già pronta: {tag}")
            return tag, None
        if on_line:
            on_line(f"costruzione di {tag} da {image}: {install[:300]}")
        name = f"factory-prep-{uuid.uuid4().hex[:10]}"
        net, penv, allow = str(cfg.get("install_network") or "proxy"), [], []
        if net == "proxy":
            # the install reaches the package registries and toolchain downloads only, through the egress proxy
            allow = egress.install_hosts(cfg)
            if not allow:
                return image, "install network is 'proxy' but no host is allowed (sandbox.install_egress)"
            try:
                net, penv = await egress.acquire(allow)
            except Exception as e:  # noqa: BLE001 - reported as a preparation failure
                return image, f"outbound proxy for the install: {e}"
            penv += egress.git_https_env(allow)
            if on_line:
                on_line(f"install via proxy: {len(allow)} host consentiti (registry e toolchain)")
        started = time.time()
        procs.CONTAINERS.add(name)
        try:
            tag_out, err = await _build(name, net, tag, image, install, cwd, cfg, on_line, penv)
            if allow:
                blocked = await egress.denied(allow, since=started - 1)
                if blocked:
                    if on_line:
                        on_line("host bloccati durante l'install: " + ", ".join(blocked))
                    if err:
                        err += ("\nhosts the install tried and the allowlist blocked: " + ", ".join(blocked)
                                + " (add them to the project's install hosts, sandbox_install_egress)")
            return tag_out, err
        finally:
            # also when cancelled or failed: a stopped container keeps its disk until removed
            await asyncio.shield(procs.docker_kill(name, remove=True))
            procs.CONTAINERS.discard(name)
            if allow:
                await asyncio.shield(egress.release(allow))


async def _build(name: str, net: str, tag: str, image: str, install: str, cwd: Path, cfg: dict[str, Any],
                 on_line: Callable[[str], None] | None, penv: list[str] | None = None) -> tuple[str, str | None]:
    code, out = await _docker("run", "--name", name, *LABELS, "--network", net, *[x for e in penv or [] for x in ("-e", e)],
                              "--memory", str(cfg.get("memory", "2g")), "--cpus", str(cfg.get("cpus", 2)),
                              "--pids-limit", "1024", "--security-opt", "no-new-privileges",
                              "-v", f"{cwd}:/src:ro", "-w", "/",
                              "-e", "HOME=/root", "-e", "CI=1", "-e", f"AIF_INSTALL={install}",
                              "-e", f"AIF_DIR={cfg.get('dir') or '.'}", "-e", f"GITHUB_WORKSPACE={PREP_SRC}",
                              image, "sh", "-c", PREP_WRAPPER, timeout=int(cfg.get("install_timeout_s", 1500)),
                              on_line=on_line, container=name)
    if code != 0:
        return image, f"install command failed (exit {code}):\n{_tail(out, 6000)}"
    changes = ["--change", f"LABEL aifactory.data={procs.DATA_ID}", "--change", f"LABEL aifactory.base={image}",
               "--change", f"LABEL aifactory.root={json.dumps(str(procs.DATA_DIR.resolve()))}"]
    ci, env = await _docker("image", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", image)
    path = next((ln[5:] for ln in env.splitlines() if ln.startswith("PATH=")), "") if ci == 0 else ""
    path = path or "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    changes += ["--change", f"ENV PATH=/node_modules/.bin:{path}",
                *[x for k, v in TOOL_ENV.items() for x in ("--change", f"ENV {k}={v}")]]
    c2, out2 = await commit(name, tag, changes)
    if c2 != 0:
        return image, f"docker commit failed: {out2[-500:]}"
    return tag, None


# Docker Desktop's containerd image store keeps one blob per layer content: two commits whose layers have the
# same bytes (two preparations of the same dependencies, from different worktrees or processes) write the
# same blob at once, and the second fails with "failed to commit: rename …/ingest/…/data …/blobs/…: no such
# file or directory". Commits here run one at a time, and that collision (from another process) is retried.
_COMMIT_LOCK = asyncio.Lock()
COMMIT_RACE = ("failed to commit: rename", "io.containerd.content.v1.content/ingest")


async def commit(name: str, tag: str, changes: list[str], tries: int = 3) -> tuple[int, str]:
    code, out = 1, ""
    for i in range(tries):
        async with _COMMIT_LOCK:
            code, out = await _docker("commit", *changes, name, tag, timeout=300)
        if code == 0 or not any(m in out for m in COMMIT_RACE):
            break
        await asyncio.sleep(2 + 3 * i)
    return code, out


def _ro_mounts(cfg: dict[str, Any]) -> list[str]:
    """The run's related sources (other projects, clones, saved pages, their knowledge), mounted read-only at
    the paths the prompts give, so commands can read them too. Nothing else of the host is visible."""
    out: list[str] = []
    for p in cfg.get("ro_mounts") or []:
        if p and Path(p).is_dir():
            out += ["-v", f"{p}:{p}:ro"]
    return out


GIT_KEEP = ("core", "extensions")  # config sections git needs to read the repository; the rest stays out


def _git_mounts(cwd: Path) -> list[str]:
    """A run's worktree has a `.git` file pointing to the repository's git directory on the host, which the
    container cannot see: git commands failed. That directory is mounted read-only at the same path, so
    `git status`, `git diff` and `git log` work, while nothing can be committed or checked out from inside
    (the factory commits the run's work). Its config is replaced by a copy with only the sections git needs
    to read objects: remotes, credentials and extra headers never reach a command."""
    f = cwd / ".git"
    if not f.is_file():
        return []
    m = re.match(r"gitdir:\s*(.+)", f.read_text(errors="replace").strip())
    if not m:
        return []
    wt = Path(m.group(1).strip())
    if not wt.is_absolute():
        wt = (cwd / wt).resolve()
    try:
        common = (wt / (wt / "commondir").read_text().strip()).resolve() if (wt / "commondir").is_file() else wt
    except OSError:
        return []
    if not (common / "objects").is_dir():
        return []
    import hashlib

    from .config import DATA_DIR
    safe = DATA_DIR / "sandbox-git" / (hashlib.sha256(str(common).encode()).hexdigest()[:16] + ".config")
    lines, keep = [], False
    try:
        for ln in (common / "config").read_text(errors="replace").splitlines():
            h = re.match(r"\s*\[\s*([A-Za-z0-9.-]+)", ln)
            if h:
                keep = h.group(1).lower() in GIT_KEEP
            if keep and not re.search(r"(?i)hooksPath|sshCommand|askpass|fsmonitor|editor|pager", ln):
                lines.append(ln)
    except OSError:
        lines = ["[core]", "\trepositoryformatversion = 0"]
    safe.parent.mkdir(parents=True, exist_ok=True)
    safe.write_text("\n".join(lines) + "\n")
    out = ["-v", f"{common}:{common}:ro", "-v", f"{safe}:{common / 'config'}:ro",
           "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory", "-e", "GIT_CONFIG_VALUE_0=*",
           "-e", "GIT_OPTIONAL_LOCKS=0"]
    if wt != common and not str(wt).startswith(str(common) + "/"):
        out[0:0] = ["-v", f"{wt}:{wt}:ro"]
    return out


async def run(cmd: str, cwd: Path, cfg: dict[str, Any], timeout: int = 300,
              max_output: int = 20000, on_line: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Run an agent- or repo-defined command inside the sandbox."""
    mode = cfg.get("mode", "docker")
    if mode == "docker":
        image = cfg.get("image")
        if not image:
            msg = ("sandbox not configured: set a sandbox image in the project settings "
                   "(or sandbox.default_image in config/limits.yaml)")
            return {"code": 127, "timed_out": False, "output": msg, "env_error": msg}
        if not docker_available():
            return {"code": 127, "timed_out": False, "output": "docker not found on this machine",
                    "env_error": "docker not found on this machine"}
        image, err = await prepared_image(cwd, cfg, on_line, announce_ready=False)
        if err:
            # env_error: the environment itself is broken, not the command: callers stop instead of retrying
            return {"code": 126, "timed_out": False, "output": "sandbox preparation: " + err,
                    "env_error": "sandbox preparation failed: " + err[-1500:]}
        name = f"factory-{uuid.uuid4().hex[:10]}"
        allow = _egress(cfg)
        net, penv = _network(cfg), []
        if allow:
            try:
                net, penv = await egress.acquire(allow)
            except Exception as e:  # noqa: BLE001 - reported as an environment failure
                msg = f"outbound proxy for {', '.join(allow[:5])}: {e}"
                return {"code": 126, "timed_out": False, "output": msg, "env_error": msg}
        args = [
            "docker", "run", "--rm", "--name", name, *LABELS,
            "--network", net, *[x for e in penv for x in ("-e", e)],
            "--memory", str(cfg.get("memory", "2g")), "--cpus", str(cfg.get("cpus", 2)),
            "--pids-limit", "512", "--security-opt", "no-new-privileges",
            "-e", "HOME=/tmp", "-e", "CI=1",
        ]
        wd = "/work/" + cfg["dir"] if cfg.get("dir") else "/work"
        if cfg.get("copy_in"):
            # on a copy inside the container: the repository is mounted read-only, whatever the command
            # writes (build outputs, stripped sources) is thrown away with the container, and file copies
            # do not go through the host's file sharing (Docker Desktop mangles some of their modes)
            args += ["-v", f"{cwd}:/src:ro", "-w", "/"]
            sub = ("/" + cfg["dir"].strip("/")) if cfg.get("dir") else ""
            cmd = f'rm -rf /tmp/w && mkdir -p /tmp/w && cp -a /src/. /tmp/w/ && cd "/tmp/w{sub}" && {NODE_LINK}{cmd}'
        else:
            args += ["-v", f"{cwd}:/work", "-w", wd]
            cmd = NODE_LINK + cmd
        args += _ro_mounts(cfg) + _git_mounts(cwd)
        if cfg.get("user", "host") == "host" and hasattr(os, "getuid"):
            args += ["--user", f"{os.getuid()}:{os.getgid()}"]
        args += [image, "sh", "-c", cmd]
        procs.CONTAINERS.add(name)
        procs.IMAGES_IN_USE[image] = procs.IMAGES_IN_USE.get(image, 0) + 1
        try:
            proc = await procs.spawn(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, timed_out = await _stream(proc, timeout, on_line, name)
        finally:
            if allow:
                await egress.release(allow)
            procs.CONTAINERS.discard(name)
            procs.IMAGES_IN_USE[image] -= 1
            if procs.IMAGES_IN_USE[image] <= 0:
                procs.IMAGES_IN_USE.pop(image, None)
            procs.touch_image(image)
        code = proc.returncode if not timed_out else -9
        return {"code": code, "output": _tail(out.decode("utf-8", "replace"), max_output), "timed_out": timed_out}
    if mode == "local":
        proc = await procs.spawn(
            "/bin/sh", "-c", cmd, cwd=str(cwd), env={**clean_env(), "CI": "1"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, timed_out = await _communicate(proc, timeout)
        code = proc.returncode if not timed_out else -9
        return {"code": code, "output": _tail(out.decode("utf-8", "replace"), max_output), "timed_out": timed_out}
    return {"code": 127, "timed_out": False, "output": f"unknown sandbox mode {mode}"}


class Session:
    """One sandbox container kept running for a whole agent step, so each command starts at once
    (`docker exec`) instead of creating a container. Same image, mounts, limits and network as `run`.
    Before each command the dependency files are hashed again: when a command changed them, the container is
    replaced by one from the new prepared image.
    Registered in procs.CONTAINERS, removed by `close` (and by the janitor if the server dies).
    Falls back to `run` for anything but docker mode."""

    def __init__(self, cwd: Path, cfg: dict[str, Any]):
        self.cwd, self.cfg = cwd, cfg
        self.name: str | None = None
        self.image: str | None = None
        self.egress: list[str] = []  # the allowlist whose proxy this session holds
        self._failed: dict[str, str] = {}  # prepared-image tags whose install failed in this session
        self._lock = asyncio.Lock()

    async def _start(self, on_line: Callable[[str], None] | None) -> str | None:
        image, err = await prepared_image(self.cwd, self.cfg, on_line, announce_ready=False)
        if err:
            return "sandbox preparation: " + err
        name = f"factory-s-{uuid.uuid4().hex[:10]}"
        net, penv = _network(self.cfg), []
        allow = _egress(self.cfg)
        if allow:
            try:
                net, penv = await egress.acquire(allow)
            except Exception as e:  # noqa: BLE001
                return f"sandbox preparation: outbound proxy for {', '.join(allow[:5])}: {e}"
            self.egress = allow
        args = ["docker", "run", "-d", "--rm", "--name", name, *LABELS,
                "--network", net, *[x for e in penv for x in ("-e", e)],
                "--memory", str(self.cfg.get("memory", "2g")), "--cpus", str(self.cfg.get("cpus", 2)),
                "--pids-limit", "512", "--security-opt", "no-new-privileges",
                "-v", f"{self.cwd}:/work", "-w", "/work", "-e", "HOME=/tmp", "-e", "CI=1", *_ro_mounts(self.cfg),
                *_git_mounts(self.cwd)]
        if self.cfg.get("user", "host") == "host" and hasattr(os, "getuid"):
            args += ["--user", f"{os.getuid()}:{os.getgid()}"]
        args += ["--entrypoint", "sh", image, "-c", "trap 'exit 0' TERM; while :; do sleep 3600 & wait; done"]
        procs.CONTAINERS.add(name)
        proc = await procs.spawn(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _, timed_out = await procs.communicate(proc, 120)
        if timed_out or proc.returncode:
            procs.CONTAINERS.discard(name)
            await procs.docker_kill(name, remove=True)
            if self.egress:
                await egress.release(self.egress)
                self.egress = []
            return f"sandbox start failed: {out.decode('utf-8', 'replace')[-300:]}"
        self.name, self.image = name, image
        procs.IMAGES_IN_USE[image] = procs.IMAGES_IN_USE.get(image, 0) + 1
        return None

    async def run(self, cmd: str, timeout: int = 300, max_output: int = 20000,
                  on_line: Callable[[str], None] | None = None, workdir: str = "") -> dict[str, Any]:
        if self.cfg.get("mode", "docker") != "docker" or not self.cfg.get("image") or not docker_available():
            return await run(cmd, self.cwd, self.cfg, timeout, max_output, on_line)
        async with self._lock:
            tag = prep_tag(self.cwd, self.cfg) if self.name and (self.cfg.get("install") or "").strip() else self.image
            if tag != self.image and tag in self._failed:  # same broken dependency files: not installed again
                return {"code": 1, "timed_out": False, "output": self._failed[tag]}
            if tag != self.image:
                # a command changed the dependency files (the agent added a package): the running container
                # has the old ones. Prepare the new image first; only when it is ready replace the container,
                # so a dependency that does not install is an error the agent can fix, not a dead sandbox.
                if on_line:
                    on_line("file delle dipendenze cambiati: preparo una nuova immagine")
                _, err = await prepared_image(self.cwd, self.cfg, on_line, announce_ready=False)
                if err:
                    self._failed[tag] = ("the dependency files changed and the new dependencies did not install "
                                         "(the command was not run; fix the dependency files and "
                                         "run a command again):\n" + _tail(err, 6000))
                    return {"code": 1, "timed_out": False, "output": self._failed[tag]}
                await self.close()
            if not self.name:
                err = await self._start(on_line)
                if err:
                    return {"code": 126, "timed_out": False, "output": err, "env_error": err[-1500:]}
        wd = "/work/" + workdir.strip("/") if workdir else ("/work/" + self.cfg["dir"] if self.cfg.get("dir") else "/work")
        proc = await procs.spawn("docker", "exec", "-w", wd, self.name, "sh", "-c", NODE_LINK + cmd,
                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, timed_out = await _stream(proc, timeout, on_line, None)
        if timed_out:
            # the command keeps running inside the container: replace the container
            await self.close()
        code = proc.returncode if not timed_out else -9
        return {"code": code, "output": _tail(out.decode("utf-8", "replace"), max_output), "timed_out": timed_out}

    async def close(self) -> None:
        name, image = self.name, self.image
        self.name = self.image = None
        if name:
            await procs.docker_kill(name, remove=True)
            procs.CONTAINERS.discard(name)
        if self.egress:
            allow, self.egress = self.egress, []
            await egress.release(allow)
        if image:
            procs.IMAGES_IN_USE[image] = procs.IMAGES_IN_USE.get(image, 1) - 1
            if procs.IMAGES_IN_USE[image] <= 0:
                procs.IMAGES_IN_USE.pop(image, None)
            procs.touch_image(image)
