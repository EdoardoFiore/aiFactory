"""Overseer conversations on disk: DATA_DIR/overseer/<id>/conv.json, next to the SDK's session files (claude/),
the scratch directory and the screenshots of the conversation."""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any

from ..config import DATA_DIR

ROOT = DATA_DIR / "overseer"
AUTONOMY = ("guided", "delegated")
STATUSES = ("idle", "queued", "working", "waiting_user", "interrupted", "error")


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + f".{secrets.token_hex(3)}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def cdir(cid: str) -> Path:
    if not cid.isalnum():
        raise ValueError("bad conversation id")
    return ROOT / cid


def new(title: str = "", max_usd: float = 10.0) -> dict[str, Any]:
    cid = secrets.token_hex(5)
    now = time.time()
    conv = {"id": cid, "title": title or "Nuova conversazione", "created_at": now, "updated_at": now,
            "status": "idle", "autonomy": "guided", "max_usd": float(max_usd), "spent": 0.0, "turns": 0,
            "project_id": None, "workspace": None, "branch": None, "base": None, "sdk_session": None,
            "demo": None, "todos": [], "items": [], "queue": [], "seq": 0, "error": None}
    d = cdir(cid)
    (d / "scratch").mkdir(parents=True, exist_ok=True)
    (d / "shots").mkdir(exist_ok=True)
    save(conv)
    return conv


def load(cid: str) -> dict[str, Any]:
    p = cdir(cid) / "conv.json"
    if not p.exists():
        raise KeyError(f"conversation {cid} not found")
    return json.loads(p.read_text(encoding="utf-8"))


def save(conv: dict[str, Any]) -> None:
    conv["updated_at"] = time.time()
    d = cdir(conv["id"])
    d.mkdir(parents=True, exist_ok=True)
    _atomic(d / "conv.json", json.dumps(conv, ensure_ascii=False))


def list_all() -> list[dict[str, Any]]:
    out = []
    for p in ROOT.glob("*/conv.json"):
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({k: c.get(k) for k in ("id", "title", "status", "updated_at", "created_at", "spent", "max_usd",
                                         "project_id", "autonomy")})
    return sorted(out, key=lambda c: c.get("updated_at") or 0, reverse=True)


def add_item(conv: dict[str, Any], kind: str, **data: Any) -> dict[str, Any]:
    conv["seq"] = int(conv.get("seq") or 0) + 1
    item = {"id": conv["seq"], "kind": kind, "ts": time.time(), **data}
    conv["items"].append(item)
    return item
