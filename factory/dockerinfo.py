"""What Docker holds for the factory, for the Monitor: containers (what each is for, who owns it, CPU and memory),
images with their size, and the disk Docker uses. Read-only; cached a few seconds, since `docker stats` is slow."""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from .overseer.devbox import docker

_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_LOCK = asyncio.Lock()
TTL = 8.0

# container name → (kind shown in the panel, owner kind); owners link to a conversation, a run or a job
KINDS = [
    (re.compile(r"^factory-dev-t(r\d{8}-\d{6}-[0-9a-f]+)$"), "costruttore goldfish", "run"),
    (re.compile(r"^factory-dev-([0-9a-f]+)$"), "dev box della chat", "chat"),
    (re.compile(r"^factory-devfwd-([0-9a-f]+)-\d+$"), "demo della chat", "chat"),
    (re.compile(r"^factory-devsvc-([0-9a-f]+)-[\w.-]+$"), "servizio della chat", "chat"),
    (re.compile(r"^factory-devsvc-t(r\d{8}-\d{6}-[0-9a-f]+)-[\w.-]+$"), "servizio del goldfish", "run"),
    (re.compile(r"^factory-prevsvc-([0-9a-f]+)-[\w.-]+$"), "servizio dell'anteprima", "job"),
    (re.compile(r"^factory-prev(?:proxy)?-(.+)$"), "anteprima", "job"),
    (re.compile(r"^factory-prep-(.+)$"), "preparazione immagine", None),
    (re.compile(r"^factory-pkg-([0-9a-f]+)$"), "prova di installazione", None),
    (re.compile(r"^factory-pkgsvc-([0-9a-f]+)-[\w.-]+$"), "servizio della prova di installazione", None),
]


def _rows(out: str) -> list[dict[str, Any]]:
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def _bytes(s: str | None) -> float:
    m = re.match(r"([\d.]+)\s*([kKMGT]?i?B)", s or "")
    if not m:
        return 0.0
    mult = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
    return float(m.group(1)) * mult.get(m.group(2), 1)


def _labels(s: str) -> dict[str, str]:
    out = {}
    for part in (s or "").split(","):
        k, _, v = part.partition("=")
        if k:
            out[k] = v
    return out


def kind_of(name: str, labels: dict[str, str]) -> tuple[str, str | None, str | None]:
    for rx, kind, owner in KINDS:
        m = rx.match(name)
        if m:
            return kind, owner, m.group(1) if owner else None
    if labels.get("aifactory.run"):
        return "sandbox di un run", "run", labels["aifactory.run"]
    return "altro della factory", None, None


async def collect() -> dict[str, Any]:
    ps, stats, images, factory_images, df = await asyncio.gather(
        docker("ps", "-a", "--filter", "label=aifactory=1", "--format", "{{json .}}", timeout=30),
        docker("stats", "--no-stream", "--format", "{{json .}}", timeout=40),
        docker("images", "--format", "{{json .}}", timeout=30),
        docker("images", "--filter", "label=aifactory=1", "--format", "{{.ID}}", timeout=30),
        docker("system", "df", "--format", "{{json .}}", timeout=40))
    if ps[0] != 0:
        return {"available": False, "error": ps[1][-300:], "containers": [], "images": [], "disk": [], "at": time.time()}
    st = {r.get("Name"): r for r in _rows(stats[1])} if stats[0] == 0 else {}
    containers = []
    for r in _rows(ps[1]):
        name = r.get("Names", "")
        labels = _labels(r.get("Labels", ""))
        kind, owner, ref = kind_of(name, labels)
        s = st.get(name) or {}
        containers.append({"name": name, "kind": kind, "owner": owner, "ref": ref, "image": r.get("Image"),
                           "state": r.get("State"), "status": r.get("Status"), "ports": r.get("Ports"),
                           "cpu": s.get("CPUPerc"), "mem": s.get("MemUsage"), "mem_pct": s.get("MemPerc"),
                           "size": r.get("Size")})
    ours = set(factory_images[1].split()) if factory_images[0] == 0 else set()
    used = {c["image"] for c in containers}
    from . import baseimages
    reg = baseimages.load()
    imgs = []
    for r in _rows(images[1]):
        repo = r.get("Repository") or ""
        ref = f"{repo}:{r.get('Tag')}"
        imgs.append({"id": r.get("ID"), "name": ref, "size": r.get("Size"), "created": r.get("CreatedSince"),
                     "factory": r.get("ID") in ours or repo.startswith(("aifactory", "factory")),
                     "in_use": ref in used or repo in used or int(r.get("Containers") or 0) > 0,
                     "pulled": bool((reg.get(ref) or {}).get("pulled")), "last_used": (reg.get(ref) or {}).get("last")})
    imgs.sort(key=lambda i: (not i["factory"], -_bytes(i["size"])))
    disk = [{"type": {"Images": "immagini", "Containers": "container", "Local Volumes": "volumi",
                      "Build Cache": "cache di build"}.get(r.get("Type"), r.get("Type")),
             "size": r.get("Size"), "reclaimable": r.get("Reclaimable"), "count": r.get("TotalCount"),
             "active": r.get("Active")} for r in _rows(df[1])] if df[0] == 0 else []
    order = {"costruttore goldfish": 0, "dev box della chat": 1, "demo della chat": 2, "anteprima": 3}
    containers.sort(key=lambda c: (c["state"] != "running", order.get(c["kind"], 9), c["name"]))
    return {"available": True, "containers": containers, "images": imgs, "disk": disk, "at": time.time()}


async def snapshot() -> dict[str, Any]:
    async with _LOCK:
        if _CACHE["data"] is None or time.time() - _CACHE["at"] > TTL:
            _CACHE["data"], _CACHE["at"] = await collect(), time.time()
        return _CACHE["data"]
