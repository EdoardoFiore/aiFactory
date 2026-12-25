"""Messaging: run notifications and remote approvals.

Telegram is two-way: notifications, Approve/Reject buttons, and commands. It uses long polling,
so no public URL is needed. Only chats paired with a one-time code from the UI may give commands.
Discord is one-way, through a channel webhook.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from . import appsettings as AS
from .budget import start_of_day
from .config import limits_config

if TYPE_CHECKING:
    from .db import DB
    from .events import EventBus
    from .runner import Runner

# httpx logs request URLs at INFO, and Telegram URLs contain the bot token
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("factory.notify")

TG_API = "https://api.telegram.org/bot"
PAIR_TTL = 600
PAIR_MAX_ATTEMPTS = 5

HELP = (
    "<b>aiFactory</b>\n"
    "/status: run attivi e spesa di oggi\n"
    "/runs: ultimi run\n"
    "/pending: decisioni in attesa\n"
    "/approve &lt;run&gt; [nota]: approva\n"
    "/reject &lt;run&gt; [nota]: rifiuta\n"
    "/stop &lt;run&gt;: ferma un run\n"
    "&lt;run&gt; può essere la parte finale dell'id, es. 9aaa"
)


@dataclass
class Note:
    title: str
    lines: list[str] = field(default_factory=list)
    detail: str = ""
    run_id: str | None = None
    approval: tuple[str, str] | None = None  # (run_id, step_id) → buttons


def _usd(v: float | None) -> str:
    return f"${(v or 0):.2f}" if (v or 0) >= 0.1 else f"${(v or 0):.4f}"


class Messenger:
    def __init__(self, db: "DB", bus: "EventBus", runner: "Runner"):
        self.db, self.bus, self.runner = db, bus, runner
        self._tasks: set[asyncio.Task] = set()
        self._events_task: asyncio.Task | None = None
        self._poll_task: asyncio.Task | None = None
        self._poll_token: str | None = None
        self._buttons: dict[str, tuple[str, str]] = {}
        self._sent_approvals: dict[tuple[str, str], list[tuple[int, int]]] = {}
        self.pair_code: str | None = None
        self.pair_expires = 0.0
        self.pair_attempts = 0
        self.tg_error: str | None = None
        self.tg_username: str | None = None
        self.last_poll: float | None = None
        self._send_lock = asyncio.Semaphore(4)
        self._client = httpx.AsyncClient(timeout=20)

    # -- lifecycle -----------------------------------------------------------------
    async def start(self) -> None:
        self._events_task = asyncio.create_task(self._event_loop())
        self.reload()

    async def stop(self) -> None:
        for t in [self._events_task, self._poll_task, *self._tasks]:
            if t:
                t.cancel()
        await self._client.aclose()

    def reload(self) -> None:
        """Start, stop or restart Telegram polling after the token or the enabled flag changed."""
        prefs = AS.load_prefs()
        token = os.environ.get("TELEGRAM_BOT_TOKEN") if prefs["telegram"]["enabled"] else None
        if token == self._poll_token and (self._poll_task and not self._poll_task.done() or not token):
            return
        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None
        self._poll_token = token
        self.tg_error = None
        self.tg_username = None
        if token:
            self._poll_task = asyncio.create_task(self._poll(token))

    def status(self) -> dict[str, Any]:
        prefs = AS.load_prefs()
        return {
            "prefs": prefs,
            "telegram": {
                "configured": bool(os.environ.get("TELEGRAM_BOT_TOKEN")),
                "enabled": prefs["telegram"]["enabled"],
                "running": bool(self._poll_task and not self._poll_task.done()),
                "error": self.tg_error, "username": self.tg_username, "last_poll": self.last_poll,
                "chats": prefs["telegram"]["chats"],
                "pairing": ({"code": self.pair_code, "expires_in": int(self.pair_expires - time.time())}
                            if self.pair_code and time.time() < self.pair_expires else None),
            },
            "discord": {"configured": bool(os.environ.get("DISCORD_WEBHOOK_URL")),
                        "enabled": prefs["discord"]["enabled"]},
        }

    def new_pair_code(self) -> dict[str, Any]:
        self.pair_code = f"{secrets.randbelow(10**6):06d}"
        self.pair_expires = time.time() + PAIR_TTL
        self.pair_attempts = 0
        return {"code": self.pair_code, "expires_in": PAIR_TTL, "username": self.tg_username}

    # -- events → notifications ------------------------------------------------------
    async def _event_loop(self) -> None:
        q = self.bus.subscribe(None)
        try:
            while True:
                e = await q.get()
                try:
                    note = self._note_for(e)
                except Exception:  # never let a formatting bug stop notifications
                    log.exception("notification formatting failed")
                    continue
                if note:
                    self._spawn(self.send(note))
                if e["kind"] == "approval" and e["data"].get("status") in ("approve", "reject", "expired"):
                    self._spawn(self._close_buttons(e["run_id"], e["step_id"], e["data"]["status"],
                                                    e["data"].get("note")))
        finally:
            self.bus.unsubscribe(q)

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _run_label(self, rid: str) -> tuple[str, dict | None]:
        r = self.db.get_run(rid) if rid else None
        if not r:
            return rid or "", None
        proj = self.db.get_project(r["project_id"]) if r.get("project_id") else None
        where = f" · {proj['name']}" if proj else ""
        return f"{r['pipeline']}{where} ({rid[-4:]})", r

    def _note_for(self, e: dict) -> Note | None:
        prefs = AS.load_prefs()
        ev = prefs["notify"]["events"]
        kind, d, rid = e["kind"], e["data"], e["run_id"]
        if not rid:
            return None
        label, run = self._run_label(rid)
        if run and prefs["notify"]["skip_mock"] and self._is_mock_run(rid):
            return None
        details = prefs["notify"]["include_details"]
        if kind == "run":
            st = d.get("status")
            spent = f"spesa {_usd(d.get('spent'))}" if d.get("spent") is not None else ""
            if st == "running" and ev.get("started") and run and not run.get("finished_at") \
                    and abs((run.get("started_at") or 0) - e["ts"]) < 5:
                return Note(f"▶ Avviato: {label}", run_id=rid)
            if st == "done" and ev.get("done"):
                return Note(f"✅ Completato: {label}", [spent], run_id=rid)
            if st in ("failed", "budget_exceeded", "interrupted") and ev.get("failed"):
                why = "budget superato" if st == "budget_exceeded" else "fallito"
                return Note(f"❌ {why.capitalize()}: {label}", [spent],
                            detail=(d.get("error") or "")[:800] if details else "", run_id=rid)
            if st == "cancelled" and ev.get("cancelled"):
                return Note(f"■ Fermato: {label}", [spent], run_id=rid)
            return None
        if kind == "questions" and d.get("status") == "pending" and ev.get("questions", True):
            row = next((a for a in self.db.approvals(rid) if a["step_id"] == e["step_id"]), None)
            qs = ((row or {}).get("payload") or {}).get("questions") or []
            detail = "\n".join(f"{i}. {q['question']}" for i, q in enumerate(qs, 1))[:1500] if details else ""
            return Note(f"❓ Domande in attesa: {label}", [d.get("message") or "", "Rispondi dal pannello."],
                        detail=detail, run_id=rid)
        if kind == "approval" and d.get("status") == "pending" and ev.get("approval"):
            budget = e["step_id"] == "budget"
            if budget and not ev.get("budget_warning"):
                return None
            title = ("💰 Soglia di spesa raggiunta" if budget else "⏸ Serve una decisione") + f": {label}"
            return Note(title, [f"step {e['step_id']}"], detail=(d.get("message") or "")[:1500] if details else "",
                        run_id=rid, approval=(rid, e["step_id"]))
        return None

    def _is_mock_run(self, rid: str) -> bool:
        r = self.db.one("SELECT MAX(mock) m FROM usage WHERE run_id=?", (rid,))
        return bool(r and r["m"])

    def _link(self, rid: str | None) -> str:
        base = AS.load_prefs().get("base_url") or ""
        return f"{base}/#runs/{rid}" if base and rid else ""

    async def send(self, note: Note) -> dict[str, Any]:
        prefs = AS.load_prefs()
        results: dict[str, Any] = {}
        async with self._send_lock:
            token = os.environ.get("TELEGRAM_BOT_TOKEN")
            if prefs["telegram"]["enabled"] and token:
                for chat in prefs["telegram"]["chats"]:
                    results[f"telegram:{chat['id']}"] = await self._tg_note(token, chat["id"], note)
            hook = os.environ.get("DISCORD_WEBHOOK_URL")
            if prefs["discord"]["enabled"] and hook:
                results["discord"] = await self._discord_note(hook, note)
        return results

    # -- Telegram --------------------------------------------------------------------
    async def _tg(self, token: str, method: str, **payload: Any) -> dict:
        try:
            r = await self._client.post(f"{TG_API}{token}/{method}", json=payload,
                                        timeout=40 if method == "getUpdates" else 20)
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            return {"ok": False, "description": f"{type(e).__name__}"}

    def _tg_text(self, note: Note) -> str:
        parts = [f"<b>{html.escape(note.title)}</b>"]
        parts += [html.escape(x) for x in note.lines if x]
        if note.detail:
            parts.append(f"<pre>{html.escape(note.detail)}</pre>")
        link = self._link(note.run_id)
        if link:
            parts.append(html.escape(link))
        return "\n".join(parts)[:4000]

    async def _tg_note(self, token: str, chat_id: int, note: Note) -> bool:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": self._tg_text(note), "parse_mode": "HTML",
                                   "disable_web_page_preview": True}
        if note.approval:
            key = secrets.token_urlsafe(6)
            self._buttons[key] = note.approval
            payload["reply_markup"] = {"inline_keyboard": [[
                {"text": "✅ Approva", "callback_data": f"a:{key}"},
                {"text": "✖ Rifiuta", "callback_data": f"r:{key}"},
            ]]}
        res = await self._tg(token, "sendMessage", **payload)
        if res.get("ok") and note.approval:
            self._sent_approvals.setdefault(note.approval, []).append((chat_id, res["result"]["message_id"]))
        return bool(res.get("ok"))

    async def _close_buttons(self, rid: str, sid: str, decision: str, note: str | None) -> None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        sent = self._sent_approvals.pop((rid, sid), [])
        self._buttons = {k: v for k, v in self._buttons.items() if v != (rid, sid)}
        if not token:
            return
        label = {"approve": "✅ approvato", "reject": "✖ rifiutato"}.get(decision, "⌛ scaduto (run terminato)")
        for chat_id, mid in sent:
            await self._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=mid,
                           reply_markup={"inline_keyboard": []})
            await self._tg(token, "sendMessage", chat_id=chat_id, reply_to_message_id=mid,
                           text=f"{label}" + (f": {note}" if note else ""))

    async def _poll(self, token: str) -> None:
        me = await self._tg(token, "getMe")
        if me.get("ok"):
            self.tg_username = me["result"].get("username")
        else:
            self.tg_error = me.get("description") or "token non valido"
        offset: int | None = None
        backoff = 2
        while True:
            res = await self._tg(token, "getUpdates", timeout=25, offset=offset,
                                 allowed_updates=["message", "callback_query"])
            if not res.get("ok"):
                self.tg_error = (res.get("description") or "errore")[:200]
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            self.tg_error, backoff, self.last_poll = None, 2, time.time()
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                try:
                    await self._handle(token, u)
                except Exception:
                    log.exception("telegram update failed")

    def _authorized(self, chat_id: int) -> bool:
        return any(c["id"] == chat_id for c in AS.load_prefs()["telegram"]["chats"])

    async def _reply(self, token: str, chat_id: int, text: str, markup: dict | None = None) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML",
                                   "disable_web_page_preview": True}
        if markup:
            payload["reply_markup"] = markup
        await self._tg(token, "sendMessage", **payload)

    async def _handle(self, token: str, u: dict) -> None:
        if "callback_query" in u:
            cq = u["callback_query"]
            chat_id = cq.get("message", {}).get("chat", {}).get("id")
            data = cq.get("data") or ""
            answer = "Decisione non più valida"
            if chat_id is not None and self._authorized(chat_id) and data[:2] in ("a:", "r:"):
                target = self._buttons.get(data[2:])
                if target:
                    who = cq.get("from", {}).get("username") or cq.get("from", {}).get("first_name") or "telegram"
                    decision = "approve" if data[0] == "a" else "reject"
                    ok = self.runner.decide(target[0], target[1], decision, f"via Telegram ({who})")
                    answer = ("Approvato" if decision == "approve" else "Rifiutato") if ok else answer
            elif chat_id is not None and not self._authorized(chat_id):
                answer = "Chat non autorizzata"
            await self._tg(token, "answerCallbackQuery", callback_query_id=cq["id"], text=answer)
            return

        msg = u.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None or not text.startswith("/"):
            return
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        rest = rest.strip()

        if cmd == "/pair":
            await self._pair(token, chat, rest)
            return
        if not self._authorized(chat_id):
            await self._reply(token, chat_id,
                              "Questa chat non è collegata. In aiFactory apri Impostazioni → Messaggistica, "
                              "genera un codice e invia <code>/pair CODICE</code> qui.")
            return

        if cmd in ("/start", "/help"):
            await self._reply(token, chat_id, HELP)
        elif cmd == "/status":
            await self._reply(token, chat_id, self._status_text())
        elif cmd == "/runs":
            rows = self.db.list_runs(8)
            lines = [f"<code>{r['id'][-4:]}</code> {html.escape(r['pipeline'])} · {r['status']} · {_usd(r['cost_usd'])}"
                     for r in rows]
            await self._reply(token, chat_id, "<b>Ultimi run</b>\n" + ("\n".join(lines) or "nessuno"))
        elif cmd == "/pending":
            pend = list(self.runner.approvals.keys())
            if not pend:
                await self._reply(token, chat_id, "Nessuna decisione in attesa.")
            for rid, sid in pend:
                row = next((a for a in self.db.approvals(rid) if a["step_id"] == sid), None)
                label, _ = self._run_label(rid)
                await self._tg_note(token, chat_id, Note(f"⏸ {label}", [f"step {sid}"],
                                                         detail=(row or {}).get("message", "")[:1500],
                                                         run_id=rid, approval=(rid, sid)))
        elif cmd in ("/approve", "/reject"):
            ref, _, note = rest.partition(" ")
            rid = self._find_run(ref)
            pend = [k for k in self.runner.approvals if k[0] == rid] if rid else []
            if not pend:
                await self._reply(token, chat_id, "Nessuna decisione in attesa per quel run. Usa /pending.")
                return
            decision = "approve" if cmd == "/approve" else "reject"
            who = (msg.get("from") or {}).get("username") or "telegram"
            ok = self.runner.decide(rid, pend[0][1], decision, (note or "") + f" (via Telegram {who})")
            await self._reply(token, chat_id, ("Fatto." if ok else "Non riuscito."))
        elif cmd == "/stop":
            rid = self._find_run(rest)
            ok = bool(rid) and self.runner.cancel(rid)
            await self._reply(token, chat_id, f"Fermato {rid}." if ok else "Run non attivo o non trovato.")
        else:
            await self._reply(token, chat_id, HELP)

    async def _pair(self, token: str, chat: dict, code: str) -> None:
        chat_id = chat["id"]
        if not self.pair_code or time.time() > self.pair_expires:
            await self._reply(token, chat_id, "Nessun codice attivo. Generane uno in Impostazioni → Messaggistica.")
            return
        if not secrets.compare_digest(code.strip(), self.pair_code):
            self.pair_attempts += 1
            if self.pair_attempts >= PAIR_MAX_ATTEMPTS:
                self.pair_code = None
            await self._reply(token, chat_id, "Codice errato.")
            return
        title = chat.get("title") or chat.get("username") or chat.get("first_name") or str(chat_id)
        AS.add_chat(chat_id, title)
        self.pair_code = None
        extra = " Attenzione: è un gruppo, chiunque nel gruppo può approvare." if chat.get("type") != "private" else ""
        await self._reply(token, chat_id, "Chat collegata ad aiFactory." + extra + "\n\n" + HELP)

    def _find_run(self, ref: str) -> str | None:
        ref = ref.strip()
        if not ref:
            active = self.runner.active()
            return active[0] if len(active) == 1 else None
        if self.db.get_run(ref):
            return ref
        hits = [r["id"] for r in self.db.list_runs(200) if r["id"].endswith(ref)]
        return hits[0] if len(hits) == 1 else None

    def _status_text(self) -> str:
        g = limits_config().get("global", {})
        today = self.db.spend_since(start_of_day())
        lines = [f"<b>Spesa oggi</b> {_usd(today)} / {_usd(g.get('daily_usd'))}"]
        for rid in self.runner.active():
            r = self.db.get_run(rid)
            if r:
                lines.append(f"<code>{rid[-4:]}</code> {html.escape(r['pipeline'])} · {r['status']} · {_usd(r['cost_usd'])}")
        if len(lines) == 1:
            lines.append("Nessun run attivo.")
        return "\n".join(lines)

    # -- Discord ---------------------------------------------------------------------
    async def _discord_note(self, hook: str, note: Note) -> bool:
        if not AS.DISCORD_WEBHOOK.match(hook):
            return False
        parts = [f"**{note.title}**"] + [x for x in note.lines if x]
        if note.detail:
            parts.append("```\n" + note.detail.replace("```", "ˋˋˋ")[:1500] + "\n```")
        link = self._link(note.run_id)
        if link:
            parts.append(link)
        if note.approval:
            parts.append("Decidi dalla UI o da Telegram.")
        body = {"content": "\n".join(parts)[:1990], "allowed_mentions": {"parse": []}}
        try:
            r = await self._client.post(hook, json=body)
            return r.status_code in (200, 204)
        except httpx.HTTPError:
            return False
