"""Runs on a schedule (nightly audits, weekly dependency checks): a pipeline with its inputs on a project, at a time
of day on chosen weekdays. The server's loop starts what is due (`tick`); a run missed while the server was off
starts once at the next start. A schedule whose previous run still works is skipped (a warning says so). Scheduled
runs never pause for a budget warning (nobody watches at night): the run's own cap stops them, and the daily cap
of the factory still holds. `batch: true` sends the run's plain LLM steps through the providers' batch APIs at
half price (llm.py): slower, fine at night.

Stored in DATA_DIR/schedules.json (no secrets in it)."""
from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from .config import DATA_DIR

_LOCK = threading.Lock()
DAYS = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")


def _path():
    return DATA_DIR / "schedules.json"


def load() -> list[dict[str, Any]]:
    try:
        return json.loads(_path().read_text(encoding="utf-8")).get("schedules") or []
    except (OSError, ValueError):
        return []


def _save(items: list[dict[str, Any]]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"schedules": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _clean(d: dict[str, Any], db: Any) -> dict[str, Any]:
    from .pipeline import load_pipeline
    pid = str(d.get("project_id") or "")
    if not db.get_project(pid):
        raise ValueError("progetto sconosciuto")
    name = str(d.get("pipeline") or "")
    try:
        pipe = load_pipeline(name)
    except Exception:  # noqa: BLE001
        raise ValueError(f"pipeline sconosciuta: {name}")
    if name not in allowed():
        raise ValueError("si programmano solo pipeline che non modificano il codice e non sono compiti della chat "
                         f"({', '.join(allowed())})")
    at = str(d.get("at") or "03:00").strip()
    try:
        h, m = (int(x) for x in at.split(":"))
        assert 0 <= h < 24 and 0 <= m < 60
    except (ValueError, AssertionError):
        raise ValueError("ora nel formato HH:MM")
    days = sorted({int(x) for x in d.get("days") or [] if str(x).isdigit() and 0 <= int(x) <= 6})
    try:
        max_usd = float(d.get("max_usd") or 2)
    except (TypeError, ValueError):
        raise ValueError("budget non valido")
    if not 0 < max_usd <= 50:
        raise ValueError("budget per run tra 0 e 50 $")
    return {"project_id": pid, "pipeline": name, "inputs": dict(d.get("inputs") or {}),
            "label": str(d.get("label") or pipe.get("title") or name)[:120], "at": f"{h:02d}:{m:02d}", "days": days,
            "max_usd": max_usd, "batch": bool(d.get("batch", True)), "enabled": bool(d.get("enabled", True))}


def allowed() -> list[str]:
    """Pipelines a schedule can run on a project: they read the code and write nothing (audits, reviews, the
    knowledge); goldfish tasks that need a conversation's commits or screenshots are left out."""
    from .pipeline import list_pipelines
    chat_only = {"base", "head", "shots", "plan", "claims"}  # inputs only a conversation can give

    def ok(p: dict[str, Any]) -> bool:
        if p.get("error") or p.get("workspace") != "read" or not p.get("needs_project"):
            return False
        need = {i["name"] for i in p.get("inputs") or [] if i.get("required") and i.get("default") is None}
        return not (p.get("task") and need & chat_only)
    return sorted(p["name"] for p in list_pipelines() if ok(p))


def create(db: Any, d: dict[str, Any]) -> dict[str, Any]:
    e = _clean(d, db) | {"id": secrets.token_hex(4), "created": time.time(), "last": None}
    with _LOCK:
        items = load()
        items.append(e)
        _save(items)
    return e


def update(db: Any, sid: str, d: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        items = load()
        cur = next((x for x in items if x["id"] == sid), None)
        if not cur:
            raise KeyError(sid)
        cur.update(_clean({**cur, **d}, db))
        _save(items)
        return cur


def delete(sid: str) -> None:
    with _LOCK:
        _save([x for x in load() if x["id"] != sid])


def drop_project(pid: str) -> None:
    with _LOCK:
        _save([x for x in load() if x.get("project_id") != pid])


def _record(sid: str, last: dict[str, Any]) -> None:
    with _LOCK:
        items = load()
        for x in items:
            if x["id"] == sid:
                x["last"] = last
        _save(items)


def next_after(e: dict[str, Any], after: float) -> float:
    """The first occurrence strictly after `after` (local time)."""
    h, m = (int(x) for x in e["at"].split(":"))
    t = datetime.fromtimestamp(after).replace(hour=h, minute=m, second=0, microsecond=0)
    if t.timestamp() <= after:
        t += timedelta(days=1)
    for _ in range(8):
        if not e.get("days") or t.weekday() in e["days"]:
            return t.timestamp()
        t += timedelta(days=1)
    return t.timestamp()


def due(e: dict[str, Any], now: float) -> bool:
    if not e.get("enabled"):
        return False
    since = float((e.get("last") or {}).get("at") or e.get("created") or now)
    return next_after(e, since) <= now


def view(e: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    since = float((e.get("last") or {}).get("at") or e.get("created") or now)
    return {**e, "next": next_after(e, max(since, now - 1)) if e.get("enabled") else None,
            "when": f"{'ogni giorno' if not e.get('days') else ', '.join(DAYS[d] for d in e['days'])} alle {e['at']}"}


async def start_one(runner: Any, bus: Any, e: dict[str, Any], why: str = "programmato",
                    now: float | None = None) -> str:
    limits = {"max_usd": e["max_usd"], "pause_on_warn": False, "batch": bool(e.get("batch")), "schedule": e["id"]}
    if e.get("batch"):
        limits["max_wall_minutes"] = 600  # batches answer within minutes to hours: a night is enough
    rid = await runner.start(e["project_id"], e["pipeline"], e.get("inputs") or {}, limits)
    _record(e["id"], {"at": now or time.time(), "run": rid, "why": why})
    bus.publish(rid, "log", None, message=f"run {why}: «{e['label']}» ({view(e)['when']})")
    return rid


async def tick(runner: Any, bus: Any, now: float | None = None) -> list[str]:
    """Start the schedules that are due; returns the runs started."""
    now = now or time.time()
    started = []
    active = set(runner.active())
    for e in load():
        if not due(e, now):
            continue
        prev = (e.get("last") or {}).get("run")
        if prev and prev in active:
            _record(e["id"], {**(e.get("last") or {}), "at": now, "skipped": "il run precedente è ancora al lavoro"})
            bus.publish(None, "warning", None, message=f"«{e['label']}» saltato: il run precedente {prev} lavora ancora")
            continue
        try:
            started.append(await start_one(runner, bus, e, now=now))
        except Exception as ex:  # noqa: BLE001 - reported, the next occurrence tries again
            _record(e["id"], {"at": now, "error": f"{type(ex).__name__}: {ex}"[:500]})
            bus.publish(None, "warning", None, message=f"«{e['label']}» non avviato: {ex}")
    return started
