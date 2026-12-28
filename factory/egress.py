"""Outbound access for sandbox commands, limited to the hosts a project allows.

Sandbox commands run without network. Some legitimate commands need a few hosts (a build that downloads
fonts, a test that reads a schema from a registry): giving them the whole network would let third-party
code reach anything. Instead, a project lists the hosts (setting `sandbox_egress`), and its commands run on
an `--internal` docker network whose only other member is a small HTTP proxy that forwards to those hosts
and refuses the rest. Programs find it through HTTP(S)_PROXY, which npm, pip, uv, go, cargo, curl, git and
most HTTP clients honour.

One proxy per allowlist, shared by the commands that use it, removed when the last one is done. Its
containers and network carry procs.LABELS, so the janitor removes what a stopped server leaves.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any

from . import procs
from .config import limits_config

PORT = 3128
HOST_RX = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]{0,62}\.)+[a-z]{2,63}$")

# Runs in the proxy container (python image): CONNECT tunnels and absolute-URI HTTP requests to allowed
# hosts on ports 80/443; everything else gets 403. Each decision is a line on stdout (docker logs).
PROXY = r'''
import asyncio, os, sys
ALLOW = [h for h in os.environ["AIF_EGRESS"].split(",") if h]
def ok(host, port):
    host = host.lower().rstrip(".")
    return port in (80, 443) and any(host == a or (a.startswith("*.") and host.endswith(a[1:])) for a in ALLOW)
async def pipe(r, w):
    try:
        while (b := await r.read(65536)):
            w.write(b); await w.drain()
    except Exception:
        pass
    finally:
        try: w.close()
        except Exception: pass
async def handle(r, w):
    try:
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)
    except Exception:
        w.close(); return
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    try:
        method, target, ver = line.split(" ")
    except ValueError:
        w.close(); return
    if method == "CONNECT":
        host, _, port = target.rpartition(":")
        port = int(port or 443)
        rest = b""
    else:
        if not target.startswith("http://"):
            w.write(b"HTTP/1.1 400 Bad Request\r\n\r\n"); w.close(); return
        hp, _, path = target[7:].partition("/")
        host, _, port = hp.partition(":")
        port = int(port or 80)
        rest = (f"{method} /{path} {ver}\r\n".encode() + head.split(b"\r\n", 1)[1])
    host = host.strip("[]")
    if not ok(host, port):
        print(f"denied {host}:{port}", flush=True)
        w.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"); w.close(); return
    try:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(host, port), 20)
    except Exception as e:
        print(f"failed {host}:{port} {e}", flush=True)
        w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"); w.close(); return
    print(f"allowed {host}:{port}", flush=True)
    if method == "CONNECT":
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n"); await w.drain()
    else:
        uw.write(rest); await uw.drain()
    await asyncio.gather(pipe(r, uw), pipe(ur, w))
async def main():
    s = await asyncio.start_server(handle, "0.0.0.0", 3128)
    print("ready", flush=True)
    async with s: await s.serve_forever()
asyncio.run(main())
'''


def hosts(value: Any, limit: int = 50) -> list[str]:
    """The allowlist from a setting: hosts separated by commas or lines; `*.example.com` for subdomains."""
    if not value:
        return []
    items = value if isinstance(value, list) else str(value).replace(",", "\n").splitlines()
    out = []
    for h in items:
        h = str(h).strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
        if h and HOST_RX.match(h) and h not in out:
            out.append(h)
    return out[:limit]


def install_hosts(cfg: dict[str, Any]) -> list[str]:
    """What the dependency install may reach: the package registries and toolchain downloads of
    limits.yaml (sandbox.install_egress), the project's own install hosts, and the hosts its commands may
    reach anyway (sandbox_egress)."""
    return hosts([*hosts(cfg.get("install_egress"), 200), *hosts(cfg.get("install_egress_extra"), 200),
                  *hosts(cfg.get("egress"))], 250)


def git_https_env(allow: list[str]) -> list[str]:
    """Git environment that fetches over HTTPS (through the proxy) what a manifest names over SSH or git://:
    `git@host:org/repo`, `ssh://git@host/...` and `git://host/...` for each allowed host. The proxy carries only
    HTTP(S), and the sandbox holds no SSH key, so these dependencies could not be fetched otherwise."""
    pairs = [(f"url.https://{h}/.insteadOf", v) for h in allow if not h.startswith("*.")
             for v in (f"git@{h}:", f"ssh://git@{h}/", f"git://{h}/")]
    env = [f"GIT_CONFIG_COUNT={len(pairs)}"]
    for i, (k, v) in enumerate(pairs):
        env += [f"GIT_CONFIG_KEY_{i}={k}", f"GIT_CONFIG_VALUE_{i}={v}"]
    return env + ["GIT_TERMINAL_PROMPT=0"]


class _Proxy:
    def __init__(self, key: str, allow: list[str]):
        self.key, self.allow, self.users = key, allow, 0
        self.name, self.net = f"factory-egress-{key}", f"factory-egressnet-{key}"


_PROXIES: dict[str, _Proxy] = {}
_LOCK = asyncio.Lock()


async def _docker(*args: str, timeout: float = 120) -> tuple[int, str]:
    proc = await procs.spawn("docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _, timed_out = await procs.communicate(proc, timeout)
    return (124 if timed_out else proc.returncode or 0), (out or b"").decode("utf-8", "replace")


async def acquire(allow: list[str]) -> tuple[str, list[str]]:
    """The network to run a command on and the environment that points it to the proxy."""
    key = hashlib.sha256(",".join(sorted(allow)).encode()).hexdigest()[:12]
    async with _LOCK:
        p = _PROXIES.get(key)
        if not p:
            p = _Proxy(key, sorted(allow))
            await _start(p)
            _PROXIES[key] = p
        p.users += 1
    url = f"http://egress:{PORT}"
    env = [f"{k}={url}" for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")]
    env += ["NO_PROXY=localhost,127.0.0.1", "no_proxy=localhost,127.0.0.1",
            # Node's own fetch ignores the variables above unless told to (Node 22.?+/24)
            "NODE_USE_ENV_PROXY=1"]
    return p.net, env


async def release(allow: list[str]) -> None:
    key = hashlib.sha256(",".join(sorted(allow)).encode()).hexdigest()[:12]
    async with _LOCK:
        p = _PROXIES.get(key)
        if not p:
            return
        p.users -= 1
        if p.users > 0:
            return
        _PROXIES.pop(key, None)
    await _stop(p)


async def _start(p: _Proxy) -> None:
    image = (limits_config().get("sandbox") or {}).get("egress_proxy_image") or "python:3.12-alpine"
    from . import baseimages
    await baseimages.note(image)
    await _stop(p)  # a leftover with the same name (server stopped while it ran)
    code, out = await _docker("network", "create", "--internal", *procs.LABELS, p.net)
    if code:
        raise RuntimeError(f"egress network: {out[-300:]}")
    procs.NETWORKS.add(p.net)
    procs.CONTAINERS.add(p.name)
    code, out = await _docker("run", "-d", "--name", p.name, *procs.LABELS, "--memory", "128m", "--pids-limit", "128",
                              "--security-opt", "no-new-privileges", "--read-only", "-e", f"AIF_EGRESS={','.join(p.allow)}",
                              "--entrypoint", "python", image, "-u", "-c", PROXY, timeout=600)
    if code:
        await _stop(p)
        raise RuntimeError(f"egress proxy: {out[-400:]}")
    code, out = await _docker("network", "connect", "--alias", "egress", p.net, p.name)
    if code:
        await _stop(p)
        raise RuntimeError(f"egress proxy: {out[-300:]}")
    for _ in range(50):  # until it listens
        _, logs = await _docker("logs", p.name, timeout=20)
        if "ready" in logs:
            return
        await asyncio.sleep(0.2)
    await _stop(p)
    raise RuntimeError("egress proxy did not start")


async def _stop(p: _Proxy) -> None:
    await procs.docker_kill(p.name, remove=True)
    procs.CONTAINERS.discard(p.name)
    await _docker("network", "rm", p.net, timeout=30)
    procs.NETWORKS.discard(p.net)


async def denied(allow: list[str], since: float | None = None) -> list[str]:
    """Hosts the proxy refused (from its log; since a unix time if given), to suggest additions."""
    key = hashlib.sha256(",".join(sorted(allow)).encode()).hexdigest()[:12]
    p = _PROXIES.get(key)
    if not p:
        return []
    _, logs = await _docker("logs", *(["--since", f"{since:.3f}"] if since else []), p.name, timeout=20)
    return sorted({m.group(1) for m in re.finditer(r"^denied ([^:\s]+):", logs, re.M)})
