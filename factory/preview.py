"""Preview of a product from a run's branch (or the project's current branch), to try it at once.

How it starts comes from generic sources, in order: the project setting `preview_command` (with
`preview_port`), a Procfile `web:` line, the manifest scripts (package.json dev/start/preview/serve),
a Makefile target (run, serve, dev, start). Nothing startable (a library, a CLI): no preview.

Isolation: the app runs in the project's prepared sandbox image (dependencies installed once, as for
the tests) in a detached worktree of the branch, on an `--internal` docker network: no way out to the
internet or the LAN, no secrets in its environment. A small proxy container is the only thing
published, on 127.0.0.1 of this computer. Both containers carry the factory labels and are registered
(procs.CONTAINERS / procs.NETWORKS); the preview is a job, visible in Monitor → Attività with its stop
button, and it stops by itself after `preview.max_minutes`. The worktree is removed at the end.
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import time
from pathlib import Path
from typing import Any

from . import procs
from . import workspace as W
from .config import limits_config

SCRIPTS = ("dev", "start", "preview", "serve")
MAKE_TARGETS = ("run", "serve", "dev", "start")
DEFAULT_PORT = 8000


def _cfg() -> dict[str, Any]:
    c = limits_config().get("preview") or {}
    return {"max_minutes": int(c.get("max_minutes", 30)), "max_concurrent": int(c.get("max_concurrent", 2)),
            "ready_timeout_s": int(c.get("ready_timeout_s", 180)),
            "proxy_image": str(c.get("proxy_image", "alpine/socat:1.8.0.3"))}


def _port_in(cmd: str) -> int | None:
    m = re.search(r"(?:--port[ =]|-p ?|PORT=|:)(\d{2,5})\b", cmd)
    return int(m.group(1)) if m and 1000 <= int(m.group(1)) <= 65535 else None


def how_to_start(root: Path, settings: dict[str, Any]) -> dict[str, Any] | None:
    """The command and port that start the product, with where they come from. None if not startable."""
    st = settings or {}
    if st.get("preview_command"):
        cmd = str(st["preview_command"])
        return {"command": cmd, "port": int(st.get("preview_port") or _port_in(cmd) or DEFAULT_PORT),
                "source": "impostazioni del progetto"}
    proc = root / "Procfile"
    if proc.is_file():
        for line in proc.read_text(errors="replace").splitlines():
            if line.startswith("web:"):
                cmd = line[4:].strip()
                return {"command": cmd, "port": _port_in(cmd) or DEFAULT_PORT, "source": "Procfile (web)"}
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            scripts = (json.loads(pkg.read_text(errors="replace")) or {}).get("scripts") or {}
        except ValueError:
            scripts = {}
        for name in SCRIPTS:
            if scripts.get(name):
                body = str(scripts[name])
                # dev servers listen on localhost by default: ask them to listen on every interface
                extra = " -- --host 0.0.0.0" if re.search(r"\bvite\b|\bastro\b|\bnuxt\b|\bsvelte-kit\b", body) else ""
                port = _port_in(body) or (5173 if "vite" in body and name in ("dev", "preview") else 3000)
                return {"command": f"npm run {name}{extra}", "port": port, "source": f"package.json (script {name})"}
    mk = root / "Makefile"
    if mk.is_file():
        text = mk.read_text(errors="replace")
        for t in MAKE_TARGETS:
            if re.search(rf"(?m)^{t}\s*:", text):
                return {"command": f"make {t}", "port": _port_in(text) or DEFAULT_PORT, "source": f"Makefile ({t})"}
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _docker(*args: str, timeout: float = 120) -> tuple[int, str]:
    proc = await procs.spawn("docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _, timed_out = await procs.communicate(proc, timeout)
    return (124 if timed_out else proc.returncode or 0), out.decode("utf-8", "replace")


async def _ready(url: str) -> bool:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            r = await c.get(url)
        return r.status_code < 500
    except Exception:
        return False


class Previews:
    def __init__(self, db: Any, bus: Any, jobs: Any):
        self.db, self.bus, self.jobs = db, bus, jobs

    def active(self) -> list[dict[str, Any]]:
        return [j for j in self.jobs.list(50, active=True) if j["kind"] == "preview"]

    async def plan(self, project: dict[str, Any], ref: str | None) -> dict[str, Any]:
        """What a preview of `ref` would run, read from the branch (no worktree, nothing executed)."""
        from . import sandbox
        repo = Path(project["path"])
        st = project.get("settings") or {}
        if not st.get("sandbox_image"):
            return {"available": False, "reason": "serve l'immagine sandbox del progetto (Impostazioni del progetto)"}
        if not sandbox.docker_available():
            return {"available": False, "reason": "docker non trovato su questo computer"}
        r = ref or "HEAD"
        tmp = {}
        for name in ("Procfile", "package.json", "Makefile"):
            text = await W.git("show", f"{r}:{name}", cwd=repo, check=False)
            if text:
                tmp[name] = text
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for k, v in tmp.items():
                (Path(d) / k).write_text(v)
            how = how_to_start(Path(d), st)
        if not how:
            return {"available": False, "reason": "niente di avviabile trovato (Procfile, script start/dev, Makefile): "
                                                  "imposta «Comando anteprima» nel progetto se è un'applicazione"}
        return {"available": True, **how, "ref": r}

    async def start(self, project: dict[str, Any], ref: str | None, run_id: str | None = None) -> dict[str, Any]:
        cfg = _cfg()
        if len(self.active()) >= cfg["max_concurrent"]:
            raise ValueError(f"già {cfg['max_concurrent']} anteprime accese: spegnine una (Monitor → Attività)")
        plan = await self.plan(project, ref)
        if not plan["available"]:
            raise ValueError(plan["reason"])
        title = f"Anteprima · {project['name']}" + (f" · {run_id}" if run_id else "")
        return self.jobs.start("preview", title, lambda job: self._run(job, project, plan, run_id),
                               project_id=project["id"], meta={"run_id": run_id, "ref": plan["ref"]})

    def _note(self, run_id: str | None, **state: Any) -> None:
        if not run_id:
            return
        from .followups import _save
        _save(run_id, {"preview": state})
        self.bus.publish(run_id, "followup", None, what="preview", **{k: v for k, v in state.items() if k != "log"})

    async def _run(self, job: Any, project: dict[str, Any], plan: dict[str, Any], run_id: str | None) -> dict:
        from . import sandbox
        cfg = _cfg()
        st = project.get("settings") or {}
        from .envcheck import cfg_for
        scfg = {**cfg_for(st), "image": st["sandbox_image"], "install": st.get("install_command") or "",
                "network": st.get("sandbox_network") or "none"}
        app, proxy, net = f"factory-prev-{job.id}", f"factory-prevproxy-{job.id}", f"factory-prevnet-{job.id}"
        host_port = _free_port()
        url = f"http://127.0.0.1:{host_port}/"
        w = None
        # the hosts the project lets its commands reach (sandbox_egress: e.g. the fonts a build downloads) are
        # reachable from the preview too, through the same egress proxy; nothing else is
        from . import egress
        allow, penv, enet = sandbox._egress(scfg), [], None
        try:
            job.step(f"copia separata di {plan['ref']} (sola lettura)")
            w = await W.create(f"preview-{job.id}", Path(project["path"]), "read", plan["ref"] if plan["ref"] != "HEAD" else None)
            job.step(f"immagine {scfg['image']} con le dipendenze (preparata una volta, come per i test)")
            image, err = await sandbox.prepared_image(w["ws"], scfg, job.log)
            if err:
                raise RuntimeError(f"preparazione dell'immagine non riuscita: {err}")
            code, out = await _docker("network", "create", "--internal", *procs.LABELS, net)
            if code:
                raise RuntimeError(f"rete dell'anteprima: {out[-300:]}")
            procs.NETWORKS.add(net)
            if allow:
                enet, penv = await egress.acquire(allow)
            # the project's confirmed environment: its backing services on the preview's internal network
            from . import environment, projectdata
            spec = projectdata.get(project["id"], "environment")
            if spec and spec.get("services"):
                job.step("servizi dell'ambiente: " + ", ".join(x["name"] for x in spec["services"]))
                senv, err = await environment.up(spec, net, f"factory-prevsvc-{job.id}")
                if err:
                    raise RuntimeError(err)
                penv = [*penv, *[f"{k}={v}" for k, v in senv.items()]]
            elif spec and spec.get("app_env"):
                penv = [*penv, *[f"{k}={v}" for k, v in spec["app_env"].items()]]
            outside = (f"rete verso l'esterno solo per {', '.join(allow[:4])}{' …' if len(allow) > 4 else ''}"
                       if allow else "senza rete verso l'esterno")
            job.step(f"avvio: {plan['command']} (da {plan['source']}, porta {plan['port']}, {outside})")
            run_args = ["run", "-d", "--name", app, *procs.LABELS, "--network", net, "--network-alias", "app",
                        "--memory", str(scfg.get("memory", "2g")), "--cpus", str(scfg.get("cpus", 2)),
                        "--pids-limit", "512", "--security-opt", "no-new-privileges",
                        "-v", f"{w['ws']}:/work", "-w", "/work", "-e", "HOME=/tmp", "-e", f"PORT={plan['port']}",
                        "-e", "HOST=0.0.0.0", "-e", "CI=1", *[x for e in penv for x in ("-e", e)]]
            import os
            if hasattr(os, "getuid"):
                run_args += ["--user", f"{os.getuid()}:{os.getgid()}"]
            procs.CONTAINERS.add(app)
            code, out = await _docker(*run_args, "--entrypoint", "sh", image, "-c", plan["command"])
            if code:
                raise RuntimeError(f"avvio non riuscito: {out[-400:]}")
            if enet:
                code, out = await _docker("network", "connect", enet, app)
                if code:
                    raise RuntimeError(f"rete verso gli host consentiti: {out[-300:]}")
            procs.CONTAINERS.add(proxy)
            from . import baseimages
            await baseimages.note(cfg["proxy_image"])
            code, out = await _docker("run", "-d", "--name", proxy, *procs.LABELS, "-p", f"127.0.0.1:{host_port}:8080",
                                      "--memory", "64m", "--pids-limit", "64", "--security-opt", "no-new-privileges",
                                      cfg["proxy_image"], "TCP-LISTEN:8080,fork,reuseaddr", f"TCP:app:{plan['port']}")
            if code:
                raise RuntimeError(f"proxy dell'anteprima: {out[-300:]}")
            code, out = await _docker("network", "connect", net, proxy)
            if code:
                raise RuntimeError(f"proxy dell'anteprima: {out[-300:]}")
            job.step("attesa che l'applicazione risponda")
            deadline = time.time() + cfg["ready_timeout_s"]
            while not await _ready(url):
                code, state = await _docker("inspect", "-f", "{{.State.Running}}", app, timeout=20)
                if state.strip() != "true":
                    _, logs = await _docker("logs", "--tail", "40", app, timeout=20)
                    raise RuntimeError("l'applicazione si è fermata: " + logs[-1200:])
                if time.time() > deadline:
                    _, logs = await _docker("logs", "--tail", "40", app, timeout=20)
                    raise RuntimeError(f"nessuna risposta su {url} entro {cfg['ready_timeout_s']} s: " + logs[-1200:])
                await asyncio.sleep(2)
            until = time.time() + cfg["max_minutes"] * 60
            job.step(f"pronta: {url} (si spegne da sola alle {time.strftime('%H:%M', time.localtime(until))})")
            self._note(run_id, status="ready", url=url, job_id=job.id, until=until, command=plan["command"],
                       source=plan["source"])
            await asyncio.sleep(cfg["max_minutes"] * 60)
            job.step("tempo massimo raggiunto: anteprima spenta")
            return {"url": url, "stopped": "timeout"}
        except BaseException as e:
            if not isinstance(e, asyncio.CancelledError):
                self._note(run_id, status="failed", error=str(e)[:500], job_id=job.id)
            raise
        finally:
            for name in (proxy, app):
                await procs.docker_kill(name, remove=True)
                procs.CONTAINERS.discard(name)
            from . import environment
            await environment.down(f"factory-prevsvc-{job.id}")
            await _docker("network", "rm", net, timeout=30)
            if enet:
                await asyncio.shield(egress.release(allow))
            procs.NETWORKS.discard(net)
            if w:
                await W.remove(w["ws"], w["source"])
            if run_id:
                from .followups import load
                cur = (load(run_id).get("preview") or {})
                if cur.get("job_id") == job.id and cur.get("status") == "ready":
                    self._note(run_id, status="stopped", job_id=job.id)
