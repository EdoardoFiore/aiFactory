"""The overseer's dev box: one Docker container per conversation, where every shell command of the agent runs.

The workspace, the scratch directory and the project's git directory are mounted at their host paths, so an
absolute path means the same file for the agent's file tools (on the host) and for its commands (here); git
works on the worktree. The container has network (installs, package registries, APIs the app calls) and runs
as root, so the agent can install what the project needs. It gets no secret of the factory.

A demo is a server the agent starts in the box; `expose` publishes one of its ports on 127.0.0.1 through a
small forwarder container on the box's network. Containers and networks carry procs.LABELS and are listed in
procs.CONTAINERS / procs.NETWORKS, so the janitor removes what a stopped server leaves.
"""
from __future__ import annotations

import asyncio
import re
import shlex
import subprocess
import socket
import time
from pathlib import Path
from typing import Any

from .. import baseimages, procs
from ..config import DATA_DIR, limits_config

DEFAULT_IMAGE = "node:22-bookworm"  # git, python3, a C toolchain and Node: most stacks start from here
# official images whose full variant is a Debian with git, curl and a C toolchain: a dev box for that stack
FULL_VARIANTS = ("python", "node", "golang", "ruby", "rust")


def image_for(sandbox_image: str | None) -> str | None:
    """The dev box for a project whose detected runtime is `sandbox_image` (e.g. python:3.12-slim → python:3.12);
    None keeps the default."""
    name, _, tag = str(sandbox_image or "").partition(":")
    if name not in FULL_VARIANTS:
        return None
    tag = re.sub(r"-(slim|alpine)[\w.-]*$", "", tag) or "latest"
    return f"{name}:{tag}"


def _cfg() -> dict[str, Any]:
    c = dict((limits_config().get("overseer") or {}).get("devbox") or {})
    return {"image": c.get("image") or DEFAULT_IMAGE, "memory": str(c.get("memory") or "3g"),
            "cpus": str(c.get("cpus") or 3), "proxy_image": (limits_config().get("preview") or {}).get(
                "proxy_image") or "alpine/socat:1.8.0.3"}


async def docker(*args: str, timeout: float = 300, data: bytes | None = None) -> tuple[int, str]:
    proc = await procs.spawn("docker", *args, stdin=asyncio.subprocess.PIPE if data is not None else None,
                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _, timed_out = await procs.communicate(proc, timeout, data)
    return (124 if timed_out else proc.returncode or 0), (out or b"").decode("utf-8", "replace")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DevBox:
    def __init__(self, cid: str):
        self.cid = cid
        self.name = f"factory-dev-{cid}"
        self.net = f"factory-devnet-{cid}"
        self.mounts: list[str] = []
        self.image = ""
        self.exposed: dict[int, tuple[str, int]] = {}  # app port → (forwarder container, host port)
        self._lock = asyncio.Lock()
        self.svc_prefix = f"factory-devsvc-{cid}"
        # the app's variables for the backing services (environment.py), passed to every command in the box
        self.env_file = DATA_DIR / "envs" / f"{self.name}.env"

    # -- lifecycle ---------------------------------------------------------------------------------------------
    async def running(self) -> bool:
        code, out = await docker("inspect", "-f", "{{.State.Running}}", self.name, timeout=30)
        return code == 0 and out.strip() == "true"

    async def _adopt(self) -> None:
        """A box left running by a previous server process: learn its mounts, image and published ports, so it is
        kept (with its running demo) when they still match."""
        code, out = await docker("inspect", "-f", "{{.Config.Image}}|{{range .Mounts}}{{.Destination}} {{end}}",
                                 self.name, timeout=30)
        if code:
            return
        img, _, mounts = out.strip().partition("|")
        self.image, self.mounts = img, sorted(mounts.split())
        code, out = await docker("ps", "--filter", f"name=factory-devfwd-{self.cid}-", "--format",
                                 "{{.Names}} {{.Ports}}", timeout=30)
        for line in out.splitlines() if not code else []:
            name, _, ports = line.partition(" ")
            m = re.search(r"127\.0\.0\.1:(\d+)->", ports)
            try:
                port = int(name.rsplit("-", 1)[1])
            except (IndexError, ValueError):
                continue
            if m:
                self.exposed[port] = (name, int(m.group(1)))
                procs.CONTAINERS.add(name)

    async def ensure(self, mounts: list[Path], image: str | None = None, ro: list[Path] | None = None) -> str | None:
        """Start the box (or restart it with new mounts or image). `ro`: directories mounted read-only at their
        host path (the other registered projects, so commands can read them). Returns an error, or None."""
        rw = sorted({str(Path(m).resolve()) for m in mounts if m and Path(m).exists()})
        ro_paths = sorted({str(Path(m).resolve()) for m in ro or [] if m and Path(m).is_dir()} - set(rw))
        ro_paths = [p for p in ro_paths if not any(p.startswith(r + "/") or r.startswith(p + "/") for r in rw)]
        want = sorted(rw + ro_paths)
        img = image or _cfg()["image"]
        await baseimages.note(img)
        async with self._lock:
            if not self.mounts and self.name in procs.CONTAINERS:
                await self._adopt()
            if self.mounts == want and self.image == img and await self.running():
                return None
            await self._remove()
            code, out = await docker("network", "inspect", self.net, timeout=30)
            if code:
                code, out = await docker("network", "create", *procs.LABELS, self.net, timeout=60)
                if code:
                    return f"dev box network: {out[-300:]}"
            procs.NETWORKS.add(self.net)
            c = _cfg()
            args = ["run", "-d", "--name", self.name, *procs.LABELS, "--label", f"aifactory.overseer={self.cid}",
                    "--network", self.net, "--network-alias", "dev", "--memory", c["memory"], "--cpus", c["cpus"],
                    "-e", "HOME=/root", "-e", "NEXT_TELEMETRY_DISABLED=1", "-e", "TERM=dumb",
                    "-e", "npm_config_update_notifier=false",
                    # commits made in the box; mounted files belong to the host user, not root
                    "-e", "GIT_AUTHOR_NAME=aiFactory", "-e", "GIT_AUTHOR_EMAIL=factory@localhost",
                    "-e", "GIT_COMMITTER_NAME=aiFactory", "-e", "GIT_COMMITTER_EMAIL=factory@localhost",
                    "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory",
                    "-e", "GIT_CONFIG_VALUE_0=*"]
            for m in rw:
                args += ["-v", f"{m}:{m}"]
            for m in ro_paths:
                args += ["-v", f"{m}:{m}:ro"]
            if rw:
                args += ["-w", rw[0]]
            procs.CONTAINERS.add(self.name)
            code, out = await docker(*args, "--entrypoint", "sh", img, "-c",
                                     "trap 'exit 0' TERM; while :; do sleep 3600 & wait; done", timeout=900)
            if code:
                procs.CONTAINERS.discard(self.name)
                return f"dev box start ({img}): {out[-500:]}"
            self.mounts, self.image = want, img
            self.exposed = {}
            return None

    async def _remove(self) -> None:
        fwds = {fwd for fwd, _ in self.exposed.values()}
        # after a restart this object may not know its forwarders: find them by name too
        code, out = await docker("ps", "-a", "--filter", f"name=factory-devfwd-{self.cid}-", "--format", "{{.Names}}",
                                 timeout=30)
        fwds |= {n.strip() for n in out.splitlines() if n.strip().startswith(f"factory-devfwd-{self.cid}-")} if not code else set()
        for fwd in fwds:
            await procs.docker_kill(fwd, remove=True)
            procs.CONTAINERS.discard(fwd)
        self.exposed = {}
        await procs.docker_kill(self.name, remove=True)
        procs.CONTAINERS.discard(self.name)
        from .. import environment
        await environment.down(self.svc_prefix)
        self.env_file.unlink(missing_ok=True)

    async def stop(self) -> None:
        async with self._lock:
            await self._remove()
            await docker("network", "rm", self.net, timeout=60)
            procs.NETWORKS.discard(self.net)
            self.mounts, self.image = [], ""

    # -- commands --------------------------------------------------------------------------------------------
    def wrap(self, cmd: str, cwd: str | None = None) -> str:
        """The host command that runs `cmd` in the box: what the Bash tool executes instead of `cmd`."""
        wd = f"-w {shlex.quote(cwd)} " if cwd else ""
        wd += f"--env-file {shlex.quote(str(self.env_file))} " if self.env_file.is_file() else ""
        script = "if command -v bash >/dev/null 2>&1; then exec bash -lc \"$0\"; else exec sh -c \"$0\"; fi"
        return f"docker exec -i {wd}{self.name} sh -c {shlex.quote(script)} {shlex.quote(cmd)}"

    async def exec(self, cmd: str, cwd: str | None = None, timeout: float = 300) -> tuple[int, str]:
        args = ["exec", "-i"] + (["-w", cwd] if cwd else []) + (
            ["--env-file", str(self.env_file)] if self.env_file.is_file() else []) + [self.name, "sh", "-c", cmd]
        return await docker(*args, timeout=timeout)

    # -- backing services ------------------------------------------------------------------------------------
    async def services_up(self, spec: dict[str, Any]) -> tuple[dict[str, str], str | None]:
        """Start the project's backing services on the box's network (each reachable by its service name) and
        pass the app's variables to every later command. Call after ensure()."""
        from .. import environment
        env, err = await environment.up(spec, self.net, self.svc_prefix)
        if err:
            return {}, err
        self.env_file.parent.mkdir(parents=True, exist_ok=True)
        self.env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items() if "\n" not in v), encoding="utf-8")
        return env, None

    async def services_down(self) -> None:
        from .. import environment
        await environment.down(self.svc_prefix)
        self.env_file.unlink(missing_ok=True)

    def services_running(self) -> list[str]:
        return sorted(n.removeprefix(self.svc_prefix + "-") for n in procs.CONTAINERS if n.startswith(self.svc_prefix + "-"))

    # -- demos -----------------------------------------------------------------------------------------------
    async def expose(self, port: int) -> str:
        """http://127.0.0.1:<host port>/ forwarding to the box's `port` (one forwarder per port)."""
        if port in self.exposed:
            fwd, hp = self.exposed[port]
            code, out = await docker("inspect", "-f", "{{.State.Running}}", fwd, timeout=30)
            if code == 0 and out.strip() == "true":
                return f"http://127.0.0.1:{hp}/"
            await procs.docker_kill(fwd, remove=True)
        fwd, hp = f"factory-devfwd-{self.cid}-{port}", free_port()
        await procs.docker_kill(fwd, remove=True)
        procs.CONTAINERS.add(fwd)
        await baseimages.note(_cfg()["proxy_image"])
        code, out = await docker("run", "-d", "--name", fwd, *procs.LABELS, "--network", self.net,
                                 "-p", f"127.0.0.1:{hp}:8080", "--memory", "64m", _cfg()["proxy_image"],
                                 "TCP-LISTEN:8080,fork,reuseaddr", f"TCP:dev:{port}", timeout=300)
        if code:
            procs.CONTAINERS.discard(fwd)
            raise RuntimeError(f"forwarder for port {port}: {out[-300:]}")
        self.exposed[port] = (fwd, hp)
        return f"http://127.0.0.1:{hp}/"

    async def unexpose(self, port: int | None = None) -> None:
        for p in [port] if port else list(self.exposed):
            fwd, _ = self.exposed.pop(p, ("", 0))
            if fwd:
                await procs.docker_kill(fwd, remove=True)
                procs.CONTAINERS.discard(fwd)

    async def start_server(self, command: str, port: int, cwd: str | None, log: str) -> None:
        """Start a long-running command detached in the box, its output in `log` (inside the box)."""
        script = (f"mkdir -p $(dirname {shlex.quote(log)}); "
                  f"(PORT={port} HOST=0.0.0.0 nohup sh -c {shlex.quote(command)} > {shlex.quote(log)} 2>&1 &) ; "
                  "sleep 1")
        code, out = await self.exec(script, cwd, timeout=60)
        if code:
            raise RuntimeError(f"could not start the demo command: {out[-400:]}")

    async def wait_http(self, port: int, path: str = "/", timeout: float = 240) -> tuple[bool, str]:
        """Wait until the app answers on `port` inside the box (any HTTP status). Returns (ok, last status)."""
        probe = (f"(command -v curl >/dev/null && curl -s -o /dev/null -w '%{{http_code}}' -m 10 "
                 f"http://127.0.0.1:{port}{path}) || (wget -q -O /dev/null -S http://127.0.0.1:{port}{path} 2>&1 "
                 "| awk '/HTTP\\//{print $2}' | tail -1)")
        end, last = time.time() + timeout, ""
        while time.time() < end:
            code, out = await self.exec(probe, timeout=30)
            last = out.strip()[-20:]
            if last and last[-3:].isdigit() and last[-3:] != "000":
                return True, last[-3:]
            await asyncio.sleep(3)
        return False, last


def adopt_running(cids: set[str]) -> None:
    """At server start, before the janitor's first sweep: the dev boxes, forwarders and networks of known
    conversations are ours again (the janitor removes only what no conversation owns)."""
    try:
        out = subprocess.run(["docker", "ps", "-a", "--filter", f"label=aifactory.data={procs.DATA_ID}", "--format",
                              "{{.Names}}"], capture_output=True, text=True, timeout=30).stdout
        nets = subprocess.run(["docker", "network", "ls", "--filter", f"label=aifactory.data={procs.DATA_ID}",
                               "--format", "{{.Name}}"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return
    for name in out.split():
        m = re.match(r"factory-dev(?:fwd|svc)?-([a-f0-9]+)", name)
        if m and m.group(1) in cids:
            procs.CONTAINERS.add(name)
    for name in nets.split():
        m = re.match(r"factory-devnet-([a-f0-9]+)$", name)
        if m and m.group(1) in cids:
            procs.NETWORKS.add(name)
