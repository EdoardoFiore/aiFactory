"""Event bus: persists events and fans them out to live subscribers (SSE)."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from .db import DB

MAX_FIELD = 4000


def _clip(v: Any) -> Any:
    if isinstance(v, str) and len(v) > MAX_FIELD:
        return v[:MAX_FIELD] + f"\n… [{len(v) - MAX_FIELD} chars more]"
    if isinstance(v, dict):
        return {k: _clip(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clip(x) for x in v[:200]]
    return v


class EventBus:
    def __init__(self, db: DB):
        self.db = db
        self._subs: list[tuple[str | None, asyncio.Queue]] = []

    def publish(self, run_id: str | None, kind: str, step_id: str | None = None, **data: Any) -> dict:
        data = _clip(data)
        ts = time.time()
        eid = self.db.add_event(run_id, ts, kind, step_id, data)
        ev = {"id": eid, "run_id": run_id, "ts": ts, "kind": kind, "step_id": step_id, "data": data}
        for rid, q in list(self._subs):
            if rid is None or rid == run_id:
                try:
                    q.put_nowait(ev)
                except asyncio.QueueFull:
                    pass
        return ev

    def notify(self, run_id: str, kind: str, **data: Any) -> None:
        """A live-only event (not stored: the state it announces is), for the subscribers of run_id and of
        every run."""
        ev = {"id": 0, "run_id": run_id, "ts": time.time(), "kind": kind, "step_id": None, "data": data}
        for rid, q in list(self._subs):
            if rid is None or rid == run_id:
                try:
                    q.put_nowait(ev)
                except asyncio.QueueFull:
                    pass

    def subscribe(self, run_id: str | None) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self._subs.append((run_id, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs = [(r, x) for r, x in self._subs if x is not q]
