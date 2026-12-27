"""The overseer service: conversations, their turns, their dev boxes.

A message starts a turn (an asyncio task) or, while one runs, waits in the conversation's queue and starts the
next turn when the current one ends. Everything the turn does is an item of the conversation (text, tool
activity, cards, demo links, screenshots, the delivery) and an event on the bus (run id `ov-<id>`), so the panel
shows it live and after a reload.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import traceback
from typing import Any, Callable

from ..budget import BudgetExceeded, RunBudget
from ..config import mock_enabled
from . import store
from .devbox import DevBox
from .engine import engine_for
from .tools import ToolBox


def bus_id(cid: str) -> str:
    return f"ov-{cid}"


class Overseer:
    def __init__(self, db: Any, bus: Any, engine: Any = None):
        self.db, self.bus = db, bus
        self._engine = engine
        self._engines: dict[str, Any] = {}
        self._stopping: set[str] = set()
        self._boxes: dict[str, DevBox] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._lock = threading.RLock()
        from .devbox import adopt_running
        adopt_running({c["id"] for c in store.list_all()})
        for c in store.list_all():  # a turn cannot survive a restart: say so, the next message resumes the session
            if c.get("status") == "working":
                self.update_conv(c["id"], lambda x: (x.update(status="interrupted"),
                                                     store.add_item(x, "error", text="Il server è stato riavviato "
                                                                    "durante il lavoro: scrivi «continua» per "
                                                                    "riprendere da dove si era fermato.")))

    # -- state -----------------------------------------------------------------------------------------------
    def engine(self, conv: dict[str, Any]) -> Any:
        if self._engine:
            return self._engine
        mock = mock_enabled() or bool(conv.get("mock"))
        key = "mock" if mock else "real"
        if key not in self._engines:
            self._engines[key] = engine_for(mock)
        return self._engines[key]

    def box(self, cid: str) -> DevBox:
        if cid not in self._boxes:
            self._boxes[cid] = DevBox(cid)
        return self._boxes[cid]

    def update_conv(self, cid: str, fn: Callable[[dict[str, Any]], Any]) -> Any:
        with self._lock:
            conv = store.load(cid)
            out = fn(conv)
            store.save(conv)
        self.bus.notify(bus_id(cid), "ov", seq=conv.get("seq"), status=conv.get("status"))
        return out

    def list(self) -> list[dict[str, Any]]:
        return store.list_all()

    def get(self, cid: str) -> dict[str, Any]:
        conv = store.load(cid)
        conv["busy"] = cid in self._tasks and not self._tasks[cid].done()
        return conv

    def create(self, text: str = "", title: str = "", max_usd: float | None = None, mock: bool = False) -> dict[str, Any]:
        from ..config import limits_config
        default = float((limits_config().get("overseer") or {}).get("max_usd") or 10)
        conv = store.new(title or (text.strip().splitlines()[0][:80] if text.strip() else ""), max_usd or default)
        if mock:
            conv["mock"] = True
            store.save(conv)
        if text.strip():
            self.post(conv["id"], text)
        return self.get(conv["id"])

    def settings(self, cid: str, title: str | None = None, autonomy: str | None = None,
                 max_usd: float | None = None) -> dict[str, Any]:
        def upd(c: dict[str, Any]) -> None:
            if title is not None and title.strip():
                c["title"] = title.strip()[:120]
            if autonomy is not None:
                if autonomy not in store.AUTONOMY:
                    raise ValueError(f"autonomia: {', '.join(store.AUTONOMY)}")
                if autonomy != c.get("autonomy"):
                    c["autonomy"] = autonomy
                    store.add_item(c, "autonomy", mode=autonomy, note="dal pannello")
            if max_usd is not None:
                if not 0 < float(max_usd) <= 500:
                    raise ValueError("budget fuori misura (0-500 $)")
                c["max_usd"] = float(max_usd)
        self.update_conv(cid, upd)
        return self.get(cid)

    # -- messages --------------------------------------------------------------------------------------------
    def post(self, cid: str, text: str) -> dict[str, Any]:
        text = str(text or "").strip()
        if not text:
            raise ValueError("messaggio vuoto")
        busy = cid in self._tasks and not self._tasks[cid].done()

        def add(c: dict[str, Any]) -> None:
            store.add_item(c, "user", text=text[:20000], queued=busy)
            if busy:
                c["queue"].append(text[:20000])
            if c.get("title") in (None, "", "Nuova conversazione"):
                c["title"] = text.splitlines()[0][:80]
        self.update_conv(cid, add)
        if not busy:
            self._start(cid, text)
        return self.get(cid)

    def answer(self, cid: str, card_id: int, answers: dict[str, Any], delegate: bool = False, note: str = "") -> dict[str, Any]:
        """The user's answers to a question card, sent to the agent as the next message."""
        lines: list[str] = []

        def mark(c: dict[str, Any]) -> None:
            card = next((i for i in c["items"] if i.get("id") == card_id and i.get("kind") == "card"), None)
            if not card:
                raise ValueError("domande non trovate")
            if card.get("answered"):
                raise ValueError("domande già risposte")
            card["answered"] = True
            card["answers"] = answers
            card["delegated"] = bool(delegate)
            for q in card.get("questions") or []:
                a = answers.get(q["id"])
                if a in (None, "", []):
                    a = "(decidi tu)" if delegate else "(nessuna risposta)"
                lines.append(f"- {q['question']} → {', '.join(a) if isinstance(a, list) else a}")
        self.update_conv(cid, mark)
        text = "Risposte alle domande:\n" + "\n".join(lines)
        if delegate:
            text += "\n\nPer quello che non ho indicato decidi tu (scegli le opzioni consigliate o ciò che serve meglio l'obiettivo)."
        if note.strip():
            text += f"\n\nNota: {note.strip()}"
        return self.post(cid, text)

    async def stop(self, cid: str) -> dict[str, Any]:
        """Stop the running turn: the engine is asked to interrupt (so the turn ends with its cost known); a turn
        that does not end within 30 seconds is cancelled."""
        self.update_conv(cid, lambda c: c.update(queue=[]))
        t = self._tasks.get(cid)
        if t and not t.done():
            self._stopping.add(cid)
            asked = False
            for e in [self._engine, *self._engines.values()]:
                if e is not None and hasattr(e, "interrupt"):
                    try:
                        asked = await e.interrupt(cid) or asked
                    except Exception:  # noqa: BLE001 - fall back to cancelling
                        pass
            if asked:
                try:
                    await asyncio.wait_for(asyncio.shield(t), 30)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            if not t.done():
                t.cancel()
        return self.get(cid)

    async def delete(self, cid: str) -> None:
        await self.stop(cid)
        await self.box(cid).stop()
        self._boxes.pop(cid, None)
        import shutil
        conv = store.load(cid)
        if conv.get("workspace"):
            from ..janitor import release_workspace
            from pathlib import Path
            proj = self.db.get_project(conv["project_id"]) if conv.get("project_id") else None
            await release_workspace(Path(conv["workspace"]), (proj or {}).get("path"), conv.get("branch"),
                                    "conversation deleted")
        shutil.rmtree(store.cdir(cid), ignore_errors=True)

    async def restart_demo(self, cid: str) -> dict[str, Any]:
        conv = store.load(cid)
        demo = conv.get("demo") or {}
        if not demo.get("port"):
            raise ValueError("nessuna demo da riavviare")
        out = await ToolBox(self, cid).demo(int(demo["port"]), demo.get("command") or "", demo.get("path") or "/")
        if out.startswith("error:"):
            raise RuntimeError(out[6:].strip()[:1500])
        return self.get(cid)

    # -- turns -----------------------------------------------------------------------------------------------
    def turn_cap(self, conv: dict[str, Any]) -> float:
        """What one turn may spend: the conversation's budget left, within the factory's daily, monthly and
        per-project caps (the SDK stops the turn there)."""
        from ..budget import start_of_day, start_of_month
        from ..config import limits_config
        g = limits_config().get("global") or {}
        left = [float(conv.get("max_usd") or 10) - float(conv.get("spent") or 0)]
        if g.get("daily_usd") is not None:
            left.append(float(g["daily_usd"]) - self.db.spend_since(start_of_day()))
        if g.get("monthly_usd") is not None:
            left.append(float(g["monthly_usd"]) - self.db.spend_since(start_of_month()))
        if conv.get("project_id") and g.get("project_daily_usd") is not None:
            left.append(float(g["project_daily_usd"]) - self.db.spend_since(start_of_day(), conv["project_id"]))
        return round(max(0.0, min(left)), 3)

    def _start(self, cid: str, text: str) -> None:
        self._tasks[cid] = asyncio.get_running_loop().create_task(self._turn(cid, text))

    async def _turn(self, cid: str, text: str) -> None:
        conv = store.load(cid)
        self.update_conv(cid, lambda c: c.update(status="working", error=None))
        tb = ToolBox(self, cid)
        budget = RunBudget(bus_id(cid), conv.get("project_id"), {"max_usd": conv.get("max_usd") or 10,
                                                                "max_wall_minutes": 600}, self.db, self.bus)
        budget.spent = float(conv.get("spent") or 0)
        status, err = "idle", None

        def emit(kind: str, data: dict[str, Any]) -> None:
            def add(c: dict[str, Any]) -> None:
                if kind == "text":
                    store.add_item(c, "assistant", text=data["text"])
                elif kind == "tool":
                    store.add_item(c, "activity", tool=data["name"], target=data.get("target", ""),
                                   sub=bool(data.get("sub")))
                elif kind == "todos":
                    c["todos"] = [{"content": str(t.get("content") or "")[:300], "status": t.get("status")}
                                  for t in data["todos"] if isinstance(t, dict)][:60]
                elif kind == "session":
                    c["sdk_session"] = data["session_id"]
            self.update_conv(cid, add)

        try:
            await budget.gate(0.05)
            restored = await tb.ensure_workspace()
            if restored and restored != "restored":
                raise RuntimeError(restored)
            if restored:
                text = ("(nota della factory: la copia di lavoro è stata ripristinata dal branch; file non versionati "
                        "come node_modules e database locali vanno ricreati)\n\n" + text)
            conv["turn_cap"] = self.turn_cap(conv)
            res = await self.engine(conv).run(conv, text, tb, emit)
            cost = float(res.get("cost") or 0)
            budget.record(cost)
            if cost:
                self.db.add_usage(bus_id(cid), conv.get("project_id"), None, "overseer", str(res.get("model")),
                                  int(res.get("tokens_in") or 0), int(res.get("tokens_out") or 0),
                                  int(res.get("cached_in") or 0), cost, False)

            def done(c: dict[str, Any]) -> None:
                c["spent"] = round(float(c.get("spent") or 0) + cost, 5)
                c["turns"] = int(c.get("turns") or 0) + 1
                if res.get("session_id"):
                    c["sdk_session"] = res["session_id"]
                sub = res.get("subtype") or ""
                if cid in self._stopping:
                    store.add_item(c, "error", text="Interrotto su richiesta: scrivi come proseguire.")
                elif sub == "error_max_budget_usd":
                    store.add_item(c, "error", text=f"Budget della conversazione raggiunto (${c['max_usd']:.2f}): "
                                   "alzalo in alto a destra e scrivi «continua».")
                elif sub == "error_max_turns":
                    store.add_item(c, "error", text="Limite di passi raggiunto: scrivi «continua» per proseguire.")
                elif res.get("is_error"):
                    store.add_item(c, "error", text=f"Errore dell'agente: {res.get('result', '')[:1500] or sub}")
            self.update_conv(cid, done)
        except asyncio.CancelledError:
            status = "idle"
            self.update_conv(cid, lambda c: store.add_item(c, "error", text="Interrotto (il costo di questo turno "
                                                           "non è stato registrato)."))
        except BudgetExceeded as e:
            status, err = "error", str(e)
            self.update_conv(cid, lambda c: store.add_item(c, "error", text=f"Budget: {e}"))
        except Exception as e:  # noqa: BLE001 - shown in the conversation, the next message can retry
            status, err = "error", f"{type(e).__name__}: {e}"
            tb_text = traceback.format_exc()[-2000:]
            self.update_conv(cid, lambda c: store.add_item(c, "error", text=f"{type(e).__name__}: {str(e)[:1500]}",
                                                           detail=tb_text))
        finally:
            self._stopping.discard(cid)

            def end(c: dict[str, Any]) -> None:
                waiting = any(i.get("kind") == "card" and not i.get("answered") for i in c["items"][-40:])
                c["status"] = "waiting_user" if waiting and status == "idle" else status
                c["error"] = err
            self.update_conv(cid, end)
            nxt = store.load(cid).get("queue") or []
            nudge = self._nudge(cid) if status == "idle" and not nxt else None
            if nxt and status != "error":
                self.update_conv(cid, lambda c: c.update(queue=[]))
                self._start(cid, "\n\n".join(nxt))
            elif nudge:
                self._start(cid, nudge)
            else:
                self._tasks.pop(cid, None)

    NUDGE = ("(messaggio automatico della factory) Hai chiuso il turno senza consegnare e senza fare domande. "
             "Nulla continua dopo la fine del turno: niente in background, nessun risveglio. Se il lavoro non è "
             "finito, continualo ora; se è finito, verifica e chiama deliver; se sei bloccato, spiega perché "
             "e chiedi con ask_user.")

    def _nudge(self, cid: str) -> str | None:
        """In delegated mode a turn that ends with neither a delivery nor a question, after a user message, gets one
        automatic «go on» (the agent may have stopped to wait for something that cannot come)."""
        if cid in self._stopping:
            return None
        c = store.load(cid)
        if c.get("autonomy") != "delegated" or c.get("status") != "idle":
            return None
        since = []
        for it in reversed(c["items"]):
            if it["kind"] == "user":
                if it.get("auto"):
                    return None  # already nudged since the user's last message
                break
            since.append(it["kind"])
        if not since or "delivery" in since or "card" in since or "error" in since:
            return None
        self.update_conv(cid, lambda x: store.add_item(x, "user", text=self.NUDGE, auto=True))
        return self.NUDGE
