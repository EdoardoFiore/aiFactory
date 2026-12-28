"""Where a product goes and proof that it installs there.

The target is data: `deploy/target.json` in the repository, written by the `package` goldfish and committed with
the configuration, scripts and INSTALL.md it describes. The factory never reads a target from code paths of its
own. Two ways to try an installation, chosen by the manifest:

- **image**: `dockerfile` is set. The factory builds it from the commit and runs the image.
- **script**: `os_image` is set (e.g. ubuntu:24.04, or php:8.3-apache for shared web hosting). The factory
  starts a container of that system, copies the commit to `app_dir`, runs `install` as root twice (an update runs
  it on an installed system), then `start`.

Both ways then:
- give the app the backing services of the project's environment (environment.py) on a network of their own,
  with the manifest's test variables and never `DEMO`;
- wait until `health` answers on `port`;
- send the `smoke` requests, if any (method, path, JSON body, expected status, text the answer must contain): what
  the app must do once installed, not only answer;
- remove everything when done. Containers, networks and images are labelled; the janitor removes leftovers.

A systemd unit listed in `units` is checked statically. A container has no systemd, so the service is
started with `start`.

What the user decided (the target type and why) is kept per project in projectdata ("deploy"), with the
last trial.
"""
from __future__ import annotations

import asyncio
import configparser
import json
import re
import secrets
import shutil
import socket
import time
import urllib.request
from pathlib import Path
from typing import Any

from . import baseimages, environment, procs, projectdata
from .config import DATA_DIR

MANIFEST = "deploy/target.json"

# Typical targets: a starting point for the design interview and the package goldfish, not a closed list.
TARGETS: dict[str, dict[str, str]] = {
    "docker": {"label": "Immagine Docker (compose)", "trial": "image",
               "hint": "Dockerfile multi-stage, utente non root, healthcheck, volumi per i dati, compose per i servizi"},
    "web-hosting": {"label": "Hosting web gestito (web + database)", "trial": "script",
                    "hint": "simulato con un'immagine equivalente (es. php:8.3-apache) e il database dell'ambiente; "
                            "istruzioni di upload, creazione del database e configurazione"},
    "vm": {"label": "VM o server (Linux)", "trial": "script",
           "hint": "script di installazione idempotente su Ubuntu (o il sistema indicato), unit systemd, avvio come "
                   "servizio; la prova esegue lo script e il comando di avvio"},
    "static": {"label": "Sito statico", "trial": "script", "hint": "build e server statico (es. nginx)"},
    "paas": {"label": "Piattaforma gestita (PaaS)", "trial": "image",
             "hint": "Dockerfile o buildpack; variabili d'ambiente documentate"},
    "other": {"label": "Altro (desktop, mobile, libreria, serverless…)", "trial": "none",
              "hint": "pacchetto o build con il proprio strumento; pubblicazione in dry run"},
}


def manifest(root: str | Path) -> dict[str, Any] | None:
    p = Path(root) / MANIFEST
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) else None


def detect(root: str | Path) -> dict[str, Any]:
    """The target the repository points to, with evidence (the user confirms it)."""
    root = Path(root)
    m = manifest(root)
    if m and m.get("type"):
        return {"type": str(m["type"]), "why": f"{MANIFEST}", "source": MANIFEST}
    files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not any(
        x in p.parts for x in (".git", "node_modules", "vendor", ".venv", "dist", "build"))} if root.is_dir() else set()
    if "Dockerfile" in files or any(f.endswith("/Dockerfile") for f in files):
        return {"type": "docker", "why": "Dockerfile nel repository", "source": "Dockerfile"}
    if any(f.endswith(".service") for f in files):
        return {"type": "vm", "why": "unit systemd nel repository", "source": "systemd"}
    if "Procfile" in files or "app.json" in files or "fly.toml" in files or "render.yaml" in files:
        return {"type": "paas", "why": "Procfile o configurazione di una piattaforma", "source": "paas"}
    if "composer.json" in files and any(f in files for f in ("index.php", "public/index.php")):
        return {"type": "web-hosting", "why": "applicazione PHP con index.php", "source": "php"}
    if "index.html" in files and "package.json" not in files:
        return {"type": "static", "why": "index.html senza build", "source": "html"}
    return {"type": "", "why": "nessun indizio nel repository", "source": ""}


def unit_problems(text: str) -> list[str]:
    """Static checks of a systemd unit: the sections and keys a service needs."""
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # keys are case-sensitive in systemd
    try:
        cp.read_string(text)
    except configparser.Error as e:
        return [f"non leggibile: {e}"]
    out = []
    if not cp.has_section("Service"):
        out.append("manca la sezione [Service]")
    else:
        ex = cp.get("Service", "ExecStart", fallback="").strip()
        if not ex:
            out.append("manca ExecStart")
        elif not re.match(r"^[-@:+!]*(/|\$)", ex):
            out.append(f"ExecStart deve essere un percorso assoluto: {ex[:80]}")
    if not cp.has_section("Install") or not cp.get("Install", "WantedBy", fallback=""):
        out.append("manca [Install] WantedBy= (il servizio non partirebbe al boot)")
    return out


def check_manifest(m: dict[str, Any] | None, root: Path) -> list[str]:
    if not m:
        return [f"manca {MANIFEST}: va scritto dal goldfish package"]
    out = []
    if not m.get("type"):
        out.append("type mancante")
    trial = "image" if m.get("dockerfile") else "script" if m.get("os_image") else "none"
    if trial == "image" and not (root / str(m["dockerfile"])).is_file():
        out.append(f"dockerfile {m['dockerfile']} non trovato")
    if trial == "script":
        if not m.get("install"):
            out.append("install mancante")
        if not m.get("start"):
            out.append("start mancante")
    if trial != "none" and not m.get("port"):
        out.append("port mancante")
    doc = root / str(m.get("instructions") or "INSTALL.md")
    if not doc.is_file():
        out.append(f"{m.get('instructions') or 'INSTALL.md'} non trovato")
    elif trial == "script" and m.get("install"):
        # the trial must run what the users are told to run, not a harness of its own
        text = doc.read_text(encoding="utf-8", errors="replace")
        files = [t for t in re.findall(r"[\w./-]+", str(m["install"])) if (root / t).is_file()]
        if files and not any(f in text or Path(f).name in text for f in files):
            out.append(f"install ({m['install']}) non compare in {doc.name}: la prova deve eseguire lo script delle istruzioni")
    out += smoke_problems(m)
    for u in m.get("units") or []:
        p = root / str(u)
        if not p.is_file():
            out.append(f"unit {u} non trovata")
        else:
            out += [f"{u}: {x}" for x in unit_problems(p.read_text(encoding="utf-8", errors="replace"))]
    return out


# -- trial -------------------------------------------------------------------------------------------------------

async def _docker(*args: str, timeout: float = 300, stdin: bytes | None = None) -> tuple[int, str]:
    p = await procs.spawn("docker", *args, stdin=asyncio.subprocess.PIPE if stdin is not None else None,
                          stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _, timed = await procs.communicate(p, timeout, stdin)
    return (124 if timed else p.returncode or 0), out.decode("utf-8", "replace")


async def _git_archive(repo: Path, ref: str) -> bytes:
    p = await procs.spawn("git", "-C", str(repo), "archive", "--format=tar", ref, stdout=asyncio.subprocess.PIPE,
                          stderr=asyncio.subprocess.PIPE)
    out, err, timed = await procs.communicate(p, 300)
    if timed or p.returncode:
        raise RuntimeError(f"git archive {ref}: {err.decode('utf-8', 'replace')[-300:]}")
    return out


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _request(url: str, method: str = "GET", body: Any = None) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=15) as r:  # noqa: S310 - our own published port on 127.0.0.1
            return r.status, r.read(20000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, (e.read(4000) or b"").decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:300]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:  # a 302 is an answer to check, not to follow
        return None


def smoke_problems(m: dict[str, Any]) -> list[str]:
    out = []
    sm = m.get("smoke") or []
    if not isinstance(sm, list):
        return ["smoke: una lista di richieste"]
    for i, x in enumerate(sm[:20]):
        if not isinstance(x, dict) or not str(x.get("path") or "").startswith("/"):
            out.append(f"smoke[{i}]: path deve iniziare con /")
        elif str(x.get("method") or "GET").upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
            out.append(f"smoke[{i}]: metodo non valido")
    return out


def _get(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:  # noqa: S310 - our own published port on 127.0.0.1
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001
        return 0


async def trial(repo: Path, ref: str, project_id: str | None, log: Any = None, keep_s: float = 0) -> dict[str, Any]:
    """Install the commit `ref` of `repo` as its manifest says, start it, wait for its health URL. `log(text)`
    reports progress. Everything it started is removed before returning (after keep_s seconds, for a look)."""
    t0 = time.time()
    steps: list[dict[str, Any]] = []

    def step(name: str, ok: bool, detail: str = "") -> None:
        steps.append({"name": name, "ok": ok, "detail": detail[-2500:]})
        if log:
            log(f"{'✓' if ok else '✗'} {name}" + (f": {detail[-300:]}" if detail and not ok else ""))

    tmp = DATA_DIR / "tmp" / f"deploy-{secrets.token_hex(4)}"
    tid = secrets.token_hex(4)
    name, net, img = f"factory-pkg-{tid}", f"factory-pkgnet-{tid}", f"aifactory-pkg:{tid}"
    svc_prefix = f"factory-pkgsvc-{tid}"
    res: dict[str, Any] = {"ok": False, "ref": ref, "steps": steps, "at": t0}
    try:
        p = await procs.spawn("git", "-C", str(repo), "rev-parse", "--verify", f"{ref}^{{commit}}",
                              stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _, _ = await procs.communicate(p, 30)
        if p.returncode == 0:
            ref = res["ref"] = out.decode().strip()
        tar = await _git_archive(repo, ref)
        tmp.mkdir(parents=True, exist_ok=True)
        p = await procs.spawn("tar", "-xf", "-", "-C", str(tmp), stdin=asyncio.subprocess.PIPE)
        await procs.communicate(p, 300, tar)
        m = manifest(tmp)
        problems = check_manifest(m, tmp)
        step("manifest e istruzioni", not problems, "; ".join(problems))
        if problems or not m:
            return res
        res["type"] = m.get("type")
        mode = "image" if m.get("dockerfile") else "script" if m.get("os_image") else "none"
        res["mode"] = mode
        if mode == "none":
            step("prova di installazione", True, "il target non si installa in un container: solo istruzioni")
            res["ok"] = True
            return res
        port = int(m["port"])
        env_spec = projectdata.get(project_id, "environment") if project_id else None
        env_spec = env_spec or {k: v for k, v in environment.describe(tmp).items() if k != "files"}
        code, out = await _docker("network", "create", *procs.LABELS, net, timeout=60)
        if code:
            step("rete", False, out)
            return res
        procs.NETWORKS.add(net)
        app_env: dict[str, str] = {}
        if env_spec.get("services"):
            app_env, err = await environment.up(env_spec, net, svc_prefix)
            step("servizi: " + ", ".join(s["name"] for s in env_spec["services"]), not err, err or "")
            if err:
                return res
        else:
            app_env = dict(env_spec.get("app_env") or {})
        app_env |= {str(k): str(v) for k, v in (m.get("env") or {}).items()}
        app_env.pop("DEMO", None)  # the real installation: no demo accounts or data
        app_env.setdefault("PORT", str(port))
        hp = _free_port()
        envargs = [x for k, v in app_env.items() for x in ("-e", f"{k}={v}")]
        if mode == "image":
            if log:
                log(f"build dell'immagine da {m['dockerfile']}")
            code, out = await _docker("build", "-t", img, "--label", "aifactory=1", "--label",
                                      f"aifactory.data={procs.DATA_ID}", "-f", str(tmp / m["dockerfile"]),
                                      str(tmp / str(m.get("context") or ".")), timeout=1800)
            step(f"build ({m['dockerfile']})", code == 0, out)
            if code:
                return res
            procs.CONTAINERS.add(name)
            code, out = await _docker("run", "-d", "--name", name, *procs.LABELS, "--network", net,
                                      "-p", f"127.0.0.1:{hp}:{port}", "--memory", "2g", "--pids-limit", "1024",
                                      *envargs, img, timeout=300)
            step("avvio del container", code == 0, out)
            if code:
                return res
        else:
            image = str(m["os_image"])
            await baseimages.note(image)
            app_dir = str(m.get("app_dir") or "/srv/app")
            procs.CONTAINERS.add(name)
            code, out = await _docker("run", "-d", "--name", name, *procs.LABELS, "--network", net,
                                      "-p", f"127.0.0.1:{hp}:{port}", "--memory", "2g", "--pids-limit", "2048",
                                      *envargs, "--entrypoint", "sh", image, "-c",
                                      "trap 'exit 0' TERM; while :; do sleep 3600 & wait; done", timeout=900)
            step(f"sistema {image}", code == 0, out)
            if code:
                return res
            await _docker("exec", name, "mkdir", "-p", app_dir, timeout=60)
            code, out = await _docker("cp", "-", f"{name}:{app_dir}", stdin=tar, timeout=300)
            step(f"codice copiato in {app_dir}", code == 0, out)
            if code:
                return res
            if log:
                log(f"installazione: {m['install']}")
            code, out = await _docker("exec", "-w", app_dir, name, "sh", "-c", str(m["install"]),
                                      timeout=float(m.get("install_timeout_s") or 1800))
            step(f"installazione ({m['install']})", code == 0, out)
            if code:
                return res
            # an update runs the same script on an installed system: it must succeed again
            code, out = await _docker("exec", "-w", app_dir, name, "sh", "-c", str(m["install"]),
                                      timeout=float(m.get("install_timeout_s") or 1800))
            step("seconda installazione (lo script va rieseguito per gli aggiornamenti)", code == 0, out)
            if code:
                return res
            code, out = await _docker("exec", "-d", "-w", app_dir, name, "sh", "-c",
                                      f"({m['start']}) >/tmp/aifactory-start.log 2>&1", timeout=60)
            step(f"avvio ({m['start']})", code == 0, out)
            if code:
                return res
        url = f"http://127.0.0.1:{hp}{m.get('health') or '/'}"
        deadline = time.time() + float(m.get("ready_timeout_s") or 180)
        status = 0
        while time.time() < deadline:
            status = await asyncio.to_thread(_get, url)
            if 200 <= status < 400:
                break
            code, st = await _docker("inspect", "-f", "{{.State.Running}}", name, timeout=30)
            if st.strip() != "true":
                break
            await asyncio.sleep(2)
        ok = 200 <= status < 400
        if not ok:
            _, logs = await _docker("logs", "--tail", "60", name, timeout=30)
            if mode == "script":
                _, more = await _docker("exec", name, "sh", "-c", "tail -n 60 /tmp/aifactory-start.log", timeout=30)
                logs += "\n" + more
            step(f"risposta su {m.get('health') or '/'}", False, f"HTTP {status or 'nessuna risposta'}\n{logs}")
            return res
        step(f"risposta su {m.get('health') or '/'}", True, f"HTTP {status}")
        for x in (m.get("smoke") or [])[:20]:
            meth = str(x.get("method") or "GET").upper()
            code, body = await asyncio.to_thread(_request, f"http://127.0.0.1:{hp}{x['path']}", meth, x.get("json"))
            want = x.get("status")
            good = (code == int(want)) if want else 200 <= code < 400
            if good and x.get("contains"):
                good = str(x["contains"]) in body
            step(f"{meth} {x['path']}", good, f"HTTP {code}" + ("" if good else f" (atteso {want or '2xx/3xx'}"
                                                                 + (f", con «{x.get('contains')}»" if x.get("contains") else "")
                                                                 + f")\n{body[:600]}"))
            if not good:
                return res
        res.update(ok=True, url=f"http://127.0.0.1:{hp}/")
        if keep_s:
            await asyncio.sleep(keep_s)
        return res
    except Exception as e:  # noqa: BLE001
        step("errore", False, str(e))
        return res
    finally:
        await procs.docker_kill(name, remove=True)
        procs.CONTAINERS.discard(name)
        await environment.down(svc_prefix)
        await _docker("network", "rm", net, timeout=60)
        procs.NETWORKS.discard(net)
        await _docker("rmi", "-f", img, timeout=120)
        shutil.rmtree(tmp, ignore_errors=True)
        res["seconds"] = round(time.time() - t0, 1)


def summary(r: dict[str, Any] | None) -> str:
    if not r:
        return "not run"
    lines = [f"install trial of {str(r.get('ref'))[:10]} ({r.get('mode', '?')}): {'OK' if r.get('ok') else 'FAILED'}"]
    for s in r.get("steps") or []:
        lines.append(f"- {'✓' if s['ok'] else '✗'} {s['name']}" + ("" if s["ok"] else f": {s['detail'][-1200:]}"))
    return "\n".join(lines)


def record(pid: str, **kw: Any) -> dict[str, Any]:
    cur = projectdata.get(pid, "deploy") or {}
    cur.update(kw)
    projectdata.put(pid, "deploy", cur)
    return cur
