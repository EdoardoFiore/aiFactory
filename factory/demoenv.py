"""External demo environments: a disposable server the factory reaches over SSH, where the product is installed,
tried and updated, with the factory's safety rules.

- **Key**: the factory generates one ed25519 pair per environment and shows only the public half, for the
  server's authorized_keys (`restrict` recommended). The private key stays in data/demoenvs/<id>/ (mode 600)
  and only this process uses it. It is never in an agent's environment, a container, a log or a prompt.
- **Host key**: read on request, confirmed by the user, then pinned (StrictHostKeyChecking=yes, its own
  known_hosts file). No agent or port forwarding.
- **The branch is the truth**: `sync` copies a commit (git archive) to <workdir>/app; it is the only way code
  reaches the server.
- **Two modes**:
  - "declared" (default): the agent picks one of the commands set here (install, migrate, start, test,
    deploy, stop, logs), never writes one.
  - "agent": free commands, only for an environment declared disposable.
- **Limits and records**: every call is an event of the conversation or run, with masked output. A conversation
  has at most `max_commands` calls and each call `timeout_s` seconds. The SSH process is started with procs, so
  a stop kills it.
- **Protections**: an environment must be declared a demo. Its host may not be the host of a connection
  (production APIs). Snapshot and restore are commands declared here, run on the server.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import shutil
import socket
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import procs
from .config import DATA_DIR

ROOT = DATA_DIR / "demoenvs"
REG = ROOT / "environments.json"
COMMANDS = ("install", "migrate", "start", "stop", "test", "deploy", "logs")
DEFAULTS = {"port": 22, "workdir": "/srv/aifactory", "kind": "shell", "mode": "declared", "disposable": False,
            "demo": False, "max_commands": 60, "timeout_s": 900}


def _load() -> dict[str, dict[str, Any]]:
    try:
        return json.loads(REG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d: dict[str, dict[str, Any]]) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    tmp = REG.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(REG)


def _dir(eid: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{8,16}", eid or ""):
        raise ValueError("bad environment id")
    return ROOT / eid


def public(e: dict[str, Any]) -> dict[str, Any]:
    d = _dir(e["id"])
    pub = d / "id_ed25519.pub"
    return {**e, "public_key": pub.read_text().strip() if pub.is_file() else "",
            "pinned": (d / "known_hosts").is_file(), "key": (d / "id_ed25519").is_file()}


def list_all(project_id: str | None = None) -> list[dict[str, Any]]:
    out = [public(e) for e in _load().values()]
    if project_id:
        out = [e for e in out if e.get("project_id") in (None, "", project_id)]
        out.sort(key=lambda e: e.get("project_id") != project_id)  # the project's own first
    return out


def get(eid: str) -> dict[str, Any] | None:
    e = _load().get(eid)
    return public(e) if e else None


def _hostname(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _production_hosts() -> set[str]:
    try:
        from . import connections
        return {_hostname(c.get("base_url") or "") for c in connections.list_public()} - {""}
    except Exception:  # noqa: BLE001 - no connections: nothing to compare
        return set()


def validate(e: dict[str, Any]) -> None:
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", str(e.get("host") or "")):
        raise ValueError("host: un nome o un indirizzo")
    if not re.fullmatch(r"[a-z_][a-z0-9_.-]{0,31}", str(e.get("user") or "")):
        raise ValueError("user: un nome utente valido")
    if not 1 <= int(e.get("port") or 0) <= 65535:
        raise ValueError("port: 1-65535")
    if not str(e.get("workdir") or "").startswith("/") or ".." in str(e.get("workdir")):
        raise ValueError("workdir: un percorso assoluto")
    if e.get("mode") not in ("declared", "agent"):
        raise ValueError("mode: declared o agent")
    if e.get("mode") == "agent" and not e.get("disposable"):
        raise ValueError("la shell dell'agente richiede un server dichiarato sacrificabile")
    if not e.get("demo"):
        raise ValueError("va dichiarato che è un ambiente demo, non di produzione")
    if str(e["host"]).lower() in _production_hosts():
        raise ValueError("l'host coincide con quello di una connessione: un ambiente demo non può essere la produzione")
    if e.get("url") and not str(e["url"]).startswith(("http://", "https://")):
        raise ValueError("url: http(s)://…")


def save(data: dict[str, Any]) -> dict[str, Any]:
    allx = _load()
    eid = data.get("id") or secrets.token_hex(5)
    cur = allx.get(eid, {})
    e = {**DEFAULTS, **cur, **{k: v for k, v in data.items() if k != "id"}, "id": eid}
    e["commands"] = {k: str(v).strip() for k, v in (e.get("commands") or {}).items() if k in COMMANDS and str(v).strip()}
    e["snapshot"] = {k: str(v).strip() for k, v in (e.get("snapshot") or {}).items() if k in ("create", "restore")
                     and str(v).strip()}
    if cur and (cur.get("host"), cur.get("port")) != (e.get("host"), e.get("port")):
        (_dir(eid) / "known_hosts").unlink(missing_ok=True)  # another server: its key must be confirmed again
    validate(e)
    allx[eid] = e
    _save(allx)
    return public(e)


def delete(eid: str) -> None:
    allx = _load()
    allx.pop(eid, None)
    _save(allx)
    shutil.rmtree(_dir(eid), ignore_errors=True)


async def _run(*args: str, timeout: float = 60, data: bytes | None = None) -> tuple[int, str]:
    p = await procs.spawn(*args, stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
                          stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _, timed = await procs.communicate(p, timeout, data)
    return (124 if timed else p.returncode or 0), out.decode("utf-8", "replace")


async def generate_key(eid: str) -> dict[str, Any]:
    e = get(eid)
    if not e:
        raise KeyError(eid)
    d = _dir(eid)
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    for f in ("id_ed25519", "id_ed25519.pub"):
        (d / f).unlink(missing_ok=True)
    code, out = await _run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"aifactory-{eid}", "-f",
                           str(d / "id_ed25519"))
    if code:
        raise RuntimeError(f"ssh-keygen: {out[-300:]}")
    (d / "id_ed25519").chmod(0o600)
    return get(eid) or {}


async def scan_host(eid: str) -> dict[str, Any]:
    """The server's host keys and fingerprints, for the user to confirm (nothing is pinned yet)."""
    e = get(eid)
    if not e:
        raise KeyError(eid)
    code, out = await _run("ssh-keyscan", "-T", "10", "-p", str(e["port"]), "-t", "ed25519,ecdsa,rsa", e["host"], timeout=30)
    keys = [ln for ln in out.splitlines() if ln and not ln.startswith("#") and len(ln.split()) >= 3]
    if not keys:
        raise RuntimeError(f"nessuna chiave dal server {e['host']}:{e['port']}: {out[-300:]}")
    code, fp = await _run("ssh-keygen", "-lf", "-", data=("\n".join(keys) + "\n").encode(), timeout=30)
    pending = _dir(eid) / "known_hosts.pending"
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text("\n".join(keys) + "\n", encoding="utf-8")
    return {"fingerprints": [ln for ln in fp.splitlines() if ln.strip()]}


def pin_host(eid: str) -> dict[str, Any]:
    d = _dir(eid)
    pending = d / "known_hosts.pending"
    if not pending.is_file():
        raise ValueError("leggi prima l'impronta del server")
    pending.replace(d / "known_hosts")
    return get(eid) or {}


def _ssh_args(e: dict[str, Any]) -> list[str]:
    d = _dir(e["id"])
    if not (d / "id_ed25519").is_file():
        raise ValueError("chiave non generata")
    if not (d / "known_hosts").is_file():
        raise ValueError("impronta del server non confermata")
    return ["ssh", "-p", str(e["port"]), "-i", str(d / "id_ed25519"), "-o", "IdentitiesOnly=yes",
            "-o", f"UserKnownHostsFile={d / 'known_hosts'}", "-o", "StrictHostKeyChecking=yes",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes",
            "-o", "ServerAliveInterval=20", "-o", "LogLevel=ERROR", "-F", "/dev/null", f"{e['user']}@{e['host']}"]


def _q(s: str) -> str:
    import shlex
    return shlex.quote(s)


async def ssh(e: dict[str, Any], command: str, timeout: float | None = None, data: bytes | None = None) -> tuple[int, str]:
    from .secretscan import mask
    code, out = await _run(*_ssh_args(e), command, timeout=timeout or float(e.get("timeout_s") or 900), data=data)
    return code, mask(out)[-20000:]


async def test(eid: str) -> dict[str, Any]:
    e = get(eid)
    if not e:
        raise KeyError(eid)
    code, out = await ssh(e, "uname -sr; id -un; command -v docker >/dev/null && docker version --format '{{.Server.Version}}' 2>/dev/null; true",
                          timeout=40)
    return {"ok": code == 0, "output": out[-2000:]}


async def sync(e: dict[str, Any], repo: Path, ref: str) -> tuple[int, str]:
    """Copy the commit `ref` to <workdir>/app (the previous copy kept as app.prev); data outside app stays."""
    p = await procs.spawn("git", "-C", str(repo), "archive", "--format=tar", ref, stdout=asyncio.subprocess.PIPE,
                          stderr=asyncio.subprocess.PIPE)
    tar, err, timed = await procs.communicate(p, 300)
    if timed or p.returncode:
        return 1, f"git archive: {err.decode('utf-8', 'replace')[-300:]}"
    w = e["workdir"].rstrip("/")
    script = (f"set -e; mkdir -p {_q(w)}; cd {_q(w)}; rm -rf app.new; mkdir app.new; tar -xf - -C app.new; "
              f"rm -rf app.prev; if [ -d app ]; then mv app app.prev; fi; mv app.new app; echo {_q(ref)} > app/.aifactory-ref; "
              f"echo synced {_q(ref[:12])} to {_q(w)}/app")
    return await ssh(e, script, timeout=600, data=tar)


async def run_named(e: dict[str, Any], name: str) -> tuple[int, str]:
    cmd = (e.get("commands") or {}).get(name)
    if not cmd:
        return 2, f"command «{name}» not declared for this environment (declared: {', '.join(e.get('commands') or {}) or 'none'})"
    return await ssh(e, f"cd {_q(e['workdir'].rstrip('/') + '/app')} 2>/dev/null || cd {_q(e['workdir'])}; {cmd}")


async def run_free(e: dict[str, Any], cmd: str) -> tuple[int, str]:
    if e.get("mode") != "agent" or not e.get("disposable"):
        return 2, "free commands are not allowed on this environment: use one of the declared commands"
    return await ssh(e, f"cd {_q(e['workdir'].rstrip('/') + '/app')} 2>/dev/null || cd {_q(e['workdir'])}; {cmd}")


async def snapshot(e: dict[str, Any], what: str) -> tuple[int, str]:
    cmd = (e.get("snapshot") or {}).get(what)
    if not cmd:
        return 2, f"no {what} snapshot command declared for this environment"
    return await ssh(e, cmd, timeout=1800)


def check(e: dict[str, Any], path: str = "/") -> dict[str, Any]:
    base = str(e.get("url") or "").rstrip("/")
    if not base:
        return {"ok": False, "error": "no public URL declared for this environment"}
    url = base + "/" + path.lstrip("/")
    try:
        with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310 - the URL the user declared
            body = r.read(4000).decode("utf-8", "replace")
            return {"ok": 200 <= r.status < 400, "status": r.status, "url": url, "body": body[:1500]}
    except urllib.error.HTTPError as ex:
        return {"ok": False, "status": ex.code, "url": url}
    except (OSError, ValueError) as ex:
        return {"ok": False, "error": str(ex)[:300], "url": url}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def counter_ok(count: int, e: dict[str, Any]) -> bool:
    return count < int(e.get("max_commands") or 60)


def now() -> float:
    return time.time()
