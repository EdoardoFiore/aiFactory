"""A project's environment, checked for real: the sandbox image prepared, then every configured command run once
without network on a given commit (usually the default branch).

The result is the project's **baseline**: which commands work before any run changes anything. It is what the
"Prepara sandbox" action shows, what a run checks before spending on models (a broken environment stops it at
once), and what gates compare against: a command that already fails on the base commit is not the run's fault.

Each failure gets a kind, from the command's exit code and output only (no model):

- `prepare`  the image could not be built (the install command failed);
- `network`  the command needs the network (a download during a build, a registry, fonts);
- `missing`  a program the command calls is not in the image (exit 127, "not found");
- `timeout`  the command did not finish in time;
- `fail`     anything else: a real failing test, lint error or build error.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from . import sandbox
from .config import DATA_DIR, limits_config

GATES = ("typecheck", "lint", "test", "build")
NET_RX = re.compile(r"\b(EAI_AGAIN|ENOTFOUND|ECONNREFUSED|ENETUNREACH|ETIMEDOUT)\b|"  # error codes: case matters
                    r"(?i:Temporary failure in name resolution|Could not resolve host|Name or service not known|"
                    r"Network is unreachable|Failed to fetch|unable to access 'https?://|dial tcp|no such host|"
                    r"failed to download|Could not connect to|ConnectTimeout|NewConnectionError|"
                    r"getaddrinfo|Could not find a version that satisfies)")
MISSING_RX = re.compile(r"(^|\s|:)([\w./-]+): (command )?not found|No such file or directory.*(exec|spawn)|"
                        r"executable file not found|is not recognized as", re.I | re.M)


HOST_IN_RX = re.compile(r"(?:EAI_AGAIN|ENOTFOUND|getaddrinfo \w+|resolve host:?|lookup|Could not connect to|"
                        r"https?://)\s*'?([a-z0-9](?:[a-z0-9-]{0,62}\.)+[a-z]{2,63})", re.I)


def hosts_in(output: str) -> list[str]:
    """Host names a network failure names (to suggest for the project's egress allowlist)."""
    out: list[str] = []
    for m in HOST_IN_RX.finditer(output[-20000:]):
        h = m.group(1).lower()
        if h not in out and not h.endswith((".local", ".internal", ".localhost")):
            out.append(h)
    return out[:10]


def cfg_for(settings: dict[str, Any], component: str | None = None) -> dict[str, Any]:
    """The sandbox configuration of the project's main stack, or of one of its components."""
    cfg = dict(limits_config().get("sandbox", {}))
    if settings.get("sandbox_egress"):
        cfg["egress"] = settings["sandbox_egress"]  # hosts offline commands may reach through the egress proxy
    if settings.get("sandbox_install_egress"):
        cfg["install_egress_extra"] = settings["sandbox_install_egress"]  # more hosts for the install only
    if settings.get("sandbox_install_network"):
        cfg["install_network"] = settings["sandbox_install_network"]  # proxy (allowlist) or bridge (everything)
    if component:
        c = next((x for x in settings.get("components") or [] if x.get("name") == component), None)
        if not c:
            raise ValueError(f"unknown component {component}")
        cfg.update(image=c.get("image") or "", dir=c.get("dir", ""))
        if c.get("network"):
            cfg["network"] = c["network"]
        if c.get("install_command"):
            cfg["install"] = c["install_command"]
        return cfg
    cfg["image"] = settings.get("sandbox_image") or cfg.get("default_image") or ""
    if settings.get("sandbox_network"):
        cfg["network"] = settings["sandbox_network"]
    if settings.get("install_command"):
        cfg["install"] = settings["install_command"]
    return cfg


def targets(settings: dict[str, Any]) -> list[dict[str, Any]]:
    """The main stack and each component, with the commands to check."""
    out = []
    if settings.get("sandbox_image"):
        out.append({"name": "", "cfg": cfg_for(settings),
                    "commands": {g: settings[f"{g}_command"] for g in GATES if settings.get(f"{g}_command")}})
    for c in settings.get("components") or []:
        out.append({"name": c["name"], "cfg": cfg_for(settings, c["name"]),
                    "commands": {g: c[f"{g}_command"] for g in GATES if c.get(f"{g}_command")}})
    return out


def kind_of(code: int, output: str, timed_out: bool = False) -> str:
    if code == 0:
        return "ok"
    if timed_out:
        return "timeout"
    if output.startswith("sandbox preparation:"):
        return "prepare"
    if NET_RX.search(output):
        return "network"
    if code == 127 or (code in (1, 2, 126) and MISSING_RX.search(output[-3000:])):
        return "missing"
    return "fail"


async def verify(ws: Path, settings: dict[str, Any], on_line: Callable[[str], None] | None = None,
                 timeout: int = 1500, gates: tuple[str, ...] = GATES) -> dict[str, Any]:
    """Prepare every target and run its commands once (builds on a throwaway copy, like the gates)."""
    say = on_line or (lambda s: None)
    out: dict[str, Any] = {"at": time.time(), "targets": [], "ok": True}
    tg = targets(settings)
    if not tg:
        return {**out, "ok": False, "error": "nessuna immagine sandbox configurata"}
    if not sandbox.docker_available():
        return {**out, "ok": False, "error": "docker non trovato su questo computer"}
    for t in tg:
        label = t["name"] or "principale"
        item: dict[str, Any] = {"name": t["name"], "image": t["cfg"].get("image"), "results": []}
        say(f"▸ {label}: immagine {t['cfg'].get('image')} con le dipendenze")
        img, err = await sandbox.prepared_image(ws, t["cfg"], say)
        item["prepared"] = {"ok": not err, "image": img, "error": (err or "")[-3000:]}
        if err:
            item["results"] = [{"gate": g, "cmd": c, "ok": False, "kind": "prepare", "code": None,
                                "output": err[-1500:]} for g, c in t["commands"].items() if g in gates]
            out["ok"] = False
            out["targets"].append(item)
            continue
        for g, cmd in t["commands"].items():
            if g not in gates:
                continue
            say(f"▸ {label}: {g} senza rete — {cmd}")
            cfg = {**t["cfg"], "copy_in": True} if g == "build" else t["cfg"]
            r = await sandbox.run(cmd, ws, cfg, timeout=timeout, max_output=8000, on_line=say)
            k = kind_of(r["code"], r["output"], r.get("timed_out", False))
            res = {"gate": g, "cmd": cmd, "ok": k == "ok", "kind": k, "code": r["code"], "output": r["output"][-1500:]}
            if k == "network":
                res["hosts"] = hosts_in(r["output"])
            item["results"].append(res)
            out["ok"] = out["ok"] and k == "ok"
        out["targets"].append(item)
    return out


def by_gate(baseline: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Baseline results keyed like the gates of a run: 'test', 'build[web]'..., each with the commit checked."""
    res: dict[str, dict[str, Any]] = {}
    for t in (baseline or {}).get("targets") or []:
        for r in t.get("results") or []:
            res[r["gate"] + (f"[{t['name']}]" if t.get("name") else "")] = {**r, "commit": baseline.get("commit")}
    return res


def _path(pid: str) -> Path:
    return DATA_DIR / "baselines" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', pid)}.json"


def save_baseline(pid: str, baseline: dict[str, Any], commit: str | None) -> dict[str, Any]:
    b = {**baseline, "commit": commit}
    p = _path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(b, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return b


def load_baseline(pid: str | None) -> dict[str, Any] | None:
    if not pid:
        return None
    try:
        return json.loads(_path(pid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def summary(baseline: dict[str, Any]) -> str:
    lines = []
    for t in baseline.get("targets") or []:
        label = t["name"] or "principale"
        if not t["prepared"]["ok"]:
            lines.append(f"{label}: preparazione fallita")
            continue
        lines.append(f"{label}: " + ", ".join(f"{r['gate']} {'ok' if r['ok'] else r['kind']}" for r in t["results"]))
    out = "; ".join(lines) or baseline.get("error") or "nessun comando"
    hosts = suggested_hosts(baseline)
    if hosts:
        out += (f". Comandi che chiedono la rete: per consentire solo questi host aggiungili a «Host raggiungibili "
                f"dalla sandbox»: {', '.join(hosts)}")
    return out


def suggested_hosts(baseline: dict[str, Any]) -> list[str]:
    return list(dict.fromkeys(h for t in baseline.get("targets") or [] for r in t.get("results") or []
                              for h in r.get("hosts") or []))
