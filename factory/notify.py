"""Messaging: run notifications, remote approvals and answers to interview questions.

Telegram is two-way and shows the same objects as the panel, not a second stream of messages:
- one live message per run and chat, edited as the run goes (silent), replaced by one final message;
- a new message only when something needs the human (approval, questions, budget pause); it is
  edited in place when the decision is taken, here or in the panel;
- every action message is sent once (deduplicated), silently while the panel is open and in use.
Telegram uses long polling, so no public URL is needed. Only chats paired with a one-time code from
the UI may give commands or answers. Discord is one-way, through a channel webhook.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from . import appsettings as AS
from .db import INTERRUPTED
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
CARD_EDIT_GAP = 4.0      # seconds between two edits of a run's live message
PANEL_ACTIVE_S = 90      # the panel counts as in use this long after its last heartbeat
FINAL = ("done", "failed", "budget_exceeded", "cancelled", "interrupted")

COMMANDS = [  # (command, description for Telegram's "/" menu, usage shown by /help)
    ("help", "comandi disponibili", "/help"),
    ("status", "run attivi e spesa di oggi", "/status"),
    ("runs", "ultimi run", "/runs"),
    ("pending", "decisioni e domande in attesa", "/pending"),
    ("approve", "approva un run in attesa", "/approve &lt;run&gt; [nota]"),
    ("reject", "rifiuta un run in attesa", "/reject &lt;run&gt; [nota]"),
    ("stop", "ferma un run", "/stop &lt;run&gt;"),
    ("after", "cosa fare dopo un run: PR, unione, anteprima", "/after &lt;run&gt;"),
    ("digest", "riepilogo delle ultime 24 ore", "/digest [ai|base]"),
    ("projects", "progetti: onboarding, GitHub, run attivi", "/projects"),
    ("piani", "piani di lavoro: avanzamento, spesa, decisioni", "/piani"),
    ("issues", "issue aperte di un progetto, da verificare e correggere", "/issues [progetto] [filtro]"),
    ("new", "nuova conversazione con l'assistente", "/new"),
    ("project", "progetto della conversazione", "/project [nome]"),
    ("model", "modello che risponde", "/model [nome]"),
]
HELP = (
    "<b>aiFactory: comandi</b>\n"
    + "\n".join(f"{usage}: {desc}" for _, desc, usage in COMMANDS)
    + "\n\n&lt;run&gt; può essere la parte finale dell'id, es. 9aaa.\n"
    "Scrivi liberamente per parlare con l'assistente (stato dei lavori, verifiche, operazioni git, avvio di "
    "ricerche e progettazioni: ogni azione chiede conferma). Alle domande degli agenti rispondi con i pulsanti "
    "o rispondendo al messaggio.\n"
    "Dopo un run con commit, il suo messaggio ha i pulsanti per PR, unione nel principale, anteprima e scarto "
    "del branch: spariscono quando la cosa è già fatta, anche dal pannello o da GitHub."
)


@dataclass
class Note:
    title: str
    lines: list[str] = field(default_factory=list)
    detail: str = ""
    run_id: str | None = None
    approval: tuple[str, str] | None = None  # (run_id, step_id) → buttons
    telegram: bool = True   # False: Discord only (Telegram shows it in the run's live message)
    primary: bool = False   # Telegram: only the first paired chat (where actions are taken)


@dataclass
class Card:
    """A run's live message in one chat."""
    message_id: int
    text: str = ""
    at: float = 0.0


@dataclass
class Asking:
    """A round of interview questions being answered in a Telegram chat, one question at a time."""
    run_id: str
    step_id: str
    chat_id: int
    message_id: int
    questions: list[dict]
    title: str = ""
    index: int = 0
    answers: dict[str, Any] = field(default_factory=dict)
    selected: list[str] = field(default_factory=list)  # multi-choice: options ticked so far
    key: str = field(default_factory=lambda: secrets.token_urlsafe(6))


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
        self._sent_approvals: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
        self._cards: dict[str, dict[int, Card]] = {}
        self._card_dirty: set[str] = set()
        self._card_lock: dict[str, asyncio.Lock] = {}
        self._asking: dict[str, Asking] = {}          # key → state
        self._sent_keys: set[tuple] = set()
        self.panel_seen = 0.0
        self.assistant: Any = None
        self.followups: Any = None
        self._finals: dict[str, tuple[int, int, str]] = {}  # run → (primary chat, final message, text)
        self._git_pending: dict[str, dict[str, Any]] = {}  # key → a git operation waiting for its confirmation
        self._issue_pending: dict[str, dict[str, Any]] = {}  # key → an issue run waiting for its confirmation
        self.plans: Any = None  # factory.plans.Plans
        self._task_runs: dict[str, bool] = {}
        self.ov: Any = None     # factory.overseer.telegram.OvTelegram: the chat on Telegram
        self._plan_q: dict[tuple[int, int], str] = {}  # (chat, message) of a plan's question → plan id
        self._dc: dict[str, dict] = {}  # short key of a decision message (factory.decisions) → its id and options
        self._asst_cards: dict[str, tuple[str, str, list[str]]] = {}       # key → (session, card, options)
        self._asst_msgs: dict[tuple[str, str], tuple[int, int, str]] = {}  # (session, card) → (chat, msg, text)
        self._digest_task: asyncio.Task | None = None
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
        self._digest_task = asyncio.create_task(self._digest_loop())
        self.reload()

    def attach_assistant(self, assistant: Any) -> None:
        """Free text from a linked chat goes to the assistant; its replies, questions and proposals come back."""
        self.assistant = assistant
        assistant.listeners.append(self._asst_update)

    async def stop(self) -> None:
        for t in [self._events_task, self._poll_task, self._digest_task, *self._tasks]:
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
                if e["kind"] == "ov" or str(e.get("run_id") or "").startswith("ov-"):
                    if e["kind"] == "ov" and self.ov:
                        token = os.environ.get("TELEGRAM_BOT_TOKEN")
                        if token and AS.load_prefs()["telegram"]["enabled"]:
                            self._spawn(self._ov_conv(token, e["run_id"][3:]))
                    continue
                try:
                    if e.get("run_id") and self._is_task(e["run_id"]):
                        continue  # a goldfish: its conversation reports it
                    note = self._note_for(e)
                except Exception:  # never let a formatting bug stop notifications
                    log.exception("notification formatting failed")
                    continue
                if note:
                    self._spawn(self.send(note))
                kind, st = e["kind"], e["data"].get("status")
                if kind == "approval" and st in ("approve", "reject", "expired"):
                    self._spawn(self._close_buttons(e["run_id"], e["step_id"], st, e["data"].get("note")))
                if kind == "questions" and st == "pending":
                    self._spawn(self._tg_questions(e["run_id"], e["step_id"]))
                if kind == "questions" and st in ("answered", "expired"):
                    self._spawn(self._close_questions(e["run_id"], e["step_id"], st, e["data"].get("via")))
                if e.get("run_id") and kind in ("run", "step", "approval", "questions"):
                    self._spawn(self._card_event(e["run_id"], kind, st))
                if kind == "job" and e["data"].get("job_kind") in ("git", "pr") and \
                        e["data"].get("status") in ("done", "failed") and e["data"].get("project_id"):
                    # a merge, PR or deletion from the panel or the assistant: the run messages of that
                    # project lose the buttons that no longer apply
                    for rid in list(self._finals):
                        r = self.db.get_run(rid)
                        if r and r.get("project_id") == e["data"]["project_id"]:
                            if self.followups:
                                self.followups._pr_checked.pop(rid, None)
                            self._spawn(self._followup_card(rid))
                if kind == "followup" and e.get("run_id") and e["data"].get("what") in ("ready", "detect", "pr", "applied", "preview",
                                                                                      "pr_state", "issue_comment"):
                    self._spawn(self._followup_card(e["run_id"]))
                if kind == "plan" and e["data"].get("what") in ("created", "decision", "finished", "stopped", "ci"):
                    self._spawn(self._plan_note(e["data"]))
                if kind == "followup" and e["data"].get("what") == "pr_failed":
                    self._spawn(self._followup_failed(e["run_id"], e["data"].get("error") or ""))
                if kind == "followup" and e["data"].get("what") in ("ci", "ci_autofix", "ci_autofix_skipped"):
                    self._spawn(self._ci_note(e["run_id"], e["data"]))
        finally:
            self.bus.unsubscribe(q)

    def _is_task(self, rid: str) -> bool:
        if rid not in self._task_runs:
            from .overseer.telegram import is_task_run
            r = self.db.get_run(rid)
            if r is None:
                return False
            self._task_runs[rid] = is_task_run(r)
        return self._task_runs[rid]

    async def _ov_conv(self, token: str, cid: str) -> None:
        lock = self._card_lock.setdefault(f"ov-{cid}", asyncio.Lock())
        async with lock:  # one conversation's items in order, each once
            try:
                await self.ov.on_conv(token, cid)
            except Exception:  # noqa: BLE001 - a Telegram hiccup never touches the conversation
                log.exception("telegram: conversation update failed")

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
        live = bool(prefs["notify"].get("live", True))
        if kind == "run":
            st = d.get("status")
            spent = f"spesa {_usd(d.get('spent'))}" if d.get("spent") is not None else ""
            if st == "running" and ev.get("started") and run and not run.get("finished_at") \
                    and abs((run.get("started_at") or 0) - e["ts"]) < 5:
                return Note(f"▶ Avviato: {label}", run_id=rid, telegram=not live)
            oc = d.get("outcome") or (run or {}).get("outcome")
            if st == "done" and ev.get("done"):
                head = {"no_change": "✅ Completato senza modifiche", "rejected": "✋ Rifiutato da te",
                        "changed": "✅ Completato con modifiche"}.get(oc, "✅ Completato")
                return Note(f"{head}: {label}", [spent], run_id=rid, telegram=not live)
            if st == "interrupted" and d.get("error") == INTERRUPTED:
                return None  # a restart: the run starts again by itself, its end is the one to report
            if st in ("failed", "budget_exceeded", "interrupted") and ev.get("failed"):
                why = ("budget superato" if st == "budget_exceeded" else "ambiente non disponibile"
                       if oc == "blocked_env" else "rifiutato" if oc == "rejected" else "fallito")
                return Note(f"❌ {why.capitalize()}: {label}", [spent],
                            detail=(d.get("error") or "")[:800] if details else "", run_id=rid, telegram=not live)
            if st == "cancelled" and ev.get("cancelled"):
                return Note(f"■ Fermato: {label}", [spent], run_id=rid, telegram=not live)
            return None
        if kind == "questions" and d.get("status") == "pending" and ev.get("questions", True):
            # Telegram gets the questions themselves, with buttons (_tg_questions); Discord a pointer
            row = next((a for a in self.db.approvals(rid) if a["step_id"] == e["step_id"]), None)
            qs = ((row or {}).get("payload") or {}).get("questions") or []
            detail = "\n".join(f"{i}. {q['question']}" for i, q in enumerate(qs, 1))[:1500] if details else ""
            return Note(f"❓ Domande in attesa: {label}", [d.get("message") or "", "Rispondi dal pannello o da Telegram."],
                        detail=detail, run_id=rid, telegram=False)
        if kind == "approval" and d.get("status") == "pending" and ev.get("approval"):
            budget = e["step_id"] == "budget"
            if budget and not ev.get("budget_warning"):
                return None
            row = next((a for a in self.db.approvals(rid) if a["step_id"] == e["step_id"]), None)
            once = (rid, e["step_id"], "approval", (row or {}).get("created_at"))
            if once in self._sent_keys:
                return None
            self._sent_keys.add(once)
            title = ("💰 Soglia di spesa raggiunta" if budget else "⏸ Serve una decisione") + f": {label}"
            return Note(title, [f"step {e['step_id']}"], detail=(d.get("message") or "")[:1500] if details else "",
                        run_id=rid, approval=(rid, e["step_id"]), primary=True)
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
            if prefs["telegram"]["enabled"] and token and note.telegram:
                chats = prefs["telegram"]["chats"][:1] if note.primary else prefs["telegram"]["chats"]
                for chat in chats:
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
                                   "disable_web_page_preview": True, "disable_notification": self._quiet()}
        if note.approval:
            key = secrets.token_urlsafe(6)
            self._buttons[key] = note.approval
            payload["reply_markup"] = {"inline_keyboard": [[
                {"text": "✅ Approva", "callback_data": f"a:{key}"},
                {"text": "✖ Rifiuta", "callback_data": f"r:{key}"},
            ]]}
        res = await self._tg(token, "sendMessage", **payload)
        if res.get("ok") and note.approval:
            self._sent_approvals.setdefault(note.approval, []).append(
                (chat_id, res["result"]["message_id"], payload["text"]))
        return bool(res.get("ok"))

    async def _close_buttons(self, rid: str, sid: str, decision: str, note: str | None) -> None:
        """The decision was taken (here, in the panel, or the run ended): the message says so, in place."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        sent = self._sent_approvals.pop((rid, sid), [])
        self._buttons = {k: v for k, v in self._buttons.items() if v != (rid, sid)}
        if not token:
            return
        label = {"approve": "✅ approvato", "reject": "✖ rifiutato"}.get(decision, "⌛ scaduto (run terminato)")
        for chat_id, mid, text in sent:
            await self._tg(token, "editMessageText", chat_id=chat_id, message_id=mid, parse_mode="HTML",
                           disable_web_page_preview=True, reply_markup={"inline_keyboard": []},
                           text=(text + f"\n\n<b>{label}</b>" + (f": {html.escape(note)}" if note else ""))[:4000])

    # -- Telegram: the live message of a run ---------------------------------------------
    def attach_overseer(self, overseer: Any) -> None:
        from .overseer.telegram import OvTelegram
        self.ov = OvTelegram(self, overseer)

    def _quiet(self) -> bool:
        """Panel open and in use: Telegram messages arrive without a sound."""
        return bool(AS.load_prefs()["notify"].get("quiet_when_panel", True)) \
            and time.time() - self.panel_seen < PANEL_ACTIVE_S

    def panel_heartbeat(self) -> None:
        self.panel_seen = time.time()

    def _card_text(self, rid: str) -> tuple[str, str | None]:
        """(text, final status or None) of a run's live message, from the database."""
        label, run = self._run_label(rid)
        if not run:
            return "", None
        st = run["status"]
        steps = self.db.list_steps(rid)
        done = sum(1 for x in steps if x["status"] in ("done", "reused", "skipped"))
        icon = {"queued": "…", "running": "▶", "waiting": "⏸", "done": "✅", "failed": "❌",
                "budget_exceeded": "💰", "cancelled": "■", "interrupted": "⚠"}.get(st, "·")
        word = {"queued": "in coda", "running": "in corso", "waiting": "in attesa di te", "done": "completato",
                "failed": "fallito", "budget_exceeded": "budget superato", "cancelled": "fermato",
                "interrupted": "interrotto"}.get(st, st)
        lines = [f"<b>{icon} {html.escape(label)}</b> · {word}"]
        running = [x for x in steps if x["status"] in ("running", "waiting")]
        if running and st not in FINAL:
            cur = running[-1]
            lines.append(f"passo: {html.escape(cur.get('name') or cur['step_id'])} · {done}/{len(steps)} completati")
        else:
            lines.append(f"{done}/{len(steps)} passi")
        cap = (run.get("limits") or {}).get("max_usd")
        start = run.get("started_at") or run.get("created_at")
        took = int((run.get("finished_at") or time.time()) - start) if start else 0
        lines.append(f"spesa {_usd(run.get('cost_usd'))}" + (f" / {_usd(cap)}" if cap else "")
                     + f" · {took // 60}m {took % 60:02d}s")
        pend = [a for a in self.db.approvals(rid) if a["status"] == "pending"]
        if pend and st not in FINAL:
            a = pend[0]
            lines.append("⏸ " + ("domande in attesa: rispondi qui sotto o dal pannello" if a["kind"] == "questions"
                                 else f"decisione in attesa ({html.escape(a['step_id'])})"))
        if run.get("error") and st in FINAL:
            lines.append(f"<pre>{html.escape(str(run['error'])[:600])}</pre>")
        link = self._link(rid)
        if link:
            lines.append(html.escape(link))
        return "\n".join(lines)[:4000], st if st in FINAL else None

    async def _card_event(self, rid: str, kind: str, status: str | None) -> None:
        prefs = AS.load_prefs()
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not (prefs["telegram"]["enabled"] and token and prefs["notify"].get("live", True)):
            return
        if prefs["notify"]["skip_mock"] and self._is_mock_run(rid):
            return
        lock = self._card_lock.setdefault(rid, asyncio.Lock())
        async with lock:
            if rid not in self._cards:
                if kind != "run" or status in FINAL:
                    return  # the card starts with the run; a run that ended before it had one needs none
                text, _ = self._card_text(rid)
                cards: dict[int, Card] = {}
                for chat in prefs["telegram"]["chats"]:
                    res = await self._tg(token, "sendMessage", chat_id=chat["id"], text=text, parse_mode="HTML",
                                         disable_web_page_preview=True, disable_notification=True)
                    if res.get("ok"):
                        cards[chat["id"]] = Card(res["result"]["message_id"], text, time.time())
                self._cards[rid] = cards
                return
        if kind == "run" and status in FINAL:
            await self._card_final(rid, token)
            return
        if rid in self._card_dirty:
            return
        self._card_dirty.add(rid)
        try:
            last = max((c.at for c in self._cards.get(rid, {}).values()), default=0.0)
            await asyncio.sleep(max(0.0, CARD_EDIT_GAP - (time.time() - last)))
        finally:
            self._card_dirty.discard(rid)
        async with lock:
            text, final = self._card_text(rid)
            if final or rid not in self._cards:
                return
            for chat_id, card in self._cards[rid].items():
                if text != card.text:
                    await self._tg(token, "editMessageText", chat_id=chat_id, message_id=card.message_id,
                                   text=text, parse_mode="HTML", disable_web_page_preview=True)
                    card.text, card.at = text, time.time()

    async def _card_final(self, rid: str, token: str) -> None:
        """The run ended: its live message becomes one final message. A fresh message (with sound,
        unless the panel is in use) when that outcome is on in the notification settings, else an edit."""
        async with self._card_lock.setdefault(rid, asyncio.Lock()):
            cards = self._cards.pop(rid, {})
            text, final = self._card_text(rid)
            ev = AS.load_prefs()["notify"]["events"]
            loud = bool(final and ev.get({"done": "done", "cancelled": "cancelled"}.get(final, "failed")))
            chats = AS.load_prefs()["telegram"]["chats"]
            primary = chats[0]["id"] if chats else None
            for chat_id, card in cards.items():
                mid = card.message_id
                if loud:
                    res = await self._tg(token, "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                                         disable_web_page_preview=True, disable_notification=self._quiet())
                    if res.get("ok"):
                        await self._tg(token, "deleteMessage", chat_id=chat_id, message_id=card.message_id)
                        mid = res["result"]["message_id"]
                    else:
                        loud = False
                if not loud:
                    await self._tg(token, "editMessageText", chat_id=chat_id, message_id=card.message_id, text=text,
                                   parse_mode="HTML", disable_web_page_preview=True)
                if chat_id == primary:
                    self._finals[rid] = (chat_id, mid, text)
                    while len(self._finals) > 50:
                        self._finals.pop(next(iter(self._finals)))
        self._card_lock.pop(rid, None)

    # -- Telegram: after a run (PR, detected commands) ---------------------------------
    async def _followup_card(self, rid: str, force: bool = False) -> None:
        """Buttons on the run's final message: open a PR, apply commands detected on its branch.
        Edited in place as things change; a new message only if the final one is not known."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        prefs = AS.load_prefs()
        if not (self.followups and token and prefs["telegram"]["enabled"] and prefs["telegram"]["chats"]):
            return
        if prefs["notify"]["skip_mock"] and self._is_mock_run(rid):
            return
        if not force:
            await asyncio.sleep(0.5)  # let the run's final message go first
        async with self._card_lock.setdefault(f"fu:{rid}", asyncio.Lock()):
            st = await self.followups.state(rid)
            pr, det = st["pr"], st.get("detect") or {}
            lines, rows = [], []
            row: list[dict] = []
            known = pr.get("pr") or {}
            if known:
                link = f'<a href="{html.escape(known.get("url") or "")}">#{known.get("number")}</a>'
                if known.get("merged"):
                    lines.append(f"🔀 PR {link} unita")
                elif known.get("state") == "closed":
                    lines.append(f"🔀 PR {link} chiusa senza merge")
                else:
                    lines.append(f"🔀 PR {link} aperta" + (" (bozza)" if known.get("draft") else ""))
                    rows.append([{"text": "✅ Unisci la PR", "callback_data": f"fu:mpr:{rid}"},
                                 {"text": "🔄 Aggiorna", "callback_data": f"fu:ref:{rid}"}])
            elif pr.get("available"):
                lines.append(f"🔀 {pr['commits']} commit su <code>{html.escape(pr['branch'])}</code>: pronta per una PR")
                rows.append([{"text": "🔀 Apri PR", "callback_data": f"fu:pr:{rid}"},
                             {"text": "📝 PR in bozza", "callback_data": f"fu:prd:{rid}"}])
                rows.append([{"text": "⤵ Unisci in locale", "callback_data": f"fu:ml:{rid}"},
                             {"text": "⤵ Unisci e pubblica", "callback_data": f"fu:mlp:{rid}"}])
                rows.append([{"text": "📄 Descrizione", "callback_data": f"fu:body:{rid}"},
                             {"text": "🗑 Scarta il branch", "callback_data": f"fu:del:{rid}"}])
            elif pr.get("merged_into"):
                lines.append(f"✓ Branch già unito in <code>{html.escape(pr['merged_into'])}</code>")
            ci = st.get("ci") or {}
            if ci.get("state") in ("success", "failure"):
                lines.append(("✓ CI passata" if ci["state"] == "success" else "✕ CI fallita") +
                             f" su <code>{html.escape(str(ci.get('branch') or ''))}</code>")
            sug = det.get("suggestions") or {}
            if sug and not det.get("applied"):
                lines.append("⚙ Comandi rilevati dal branch: " + ", ".join(
                    f"{k.replace('_command', '')} <code>{html.escape(str(v)[:60])}</code>" if k != "components"
                    else f"{len(v)} componenti" for k, v in sug.items()))
                row.append({"text": "⚙ Applica", "callback_data": f"fu:det:{rid}"})
                row.append({"text": "⚙ Applica e prepara", "callback_data": f"fu:detp:{rid}"})
            elif sug:
                lines.append("⚙ Comandi del progetto aggiornati")
            iss = st.get("issue") or {}
            if iss.get("posted"):
                lines.append(f'💬 <a href="{html.escape(iss["posted"]["url"])}">Commento pubblicato</a> sulla issue #{iss["number"]}')
            elif iss.get("available"):
                lines.append(f"💬 Commento pronto per la issue #{iss['number']} (pubblico su GitHub)")
                rows.append([{"text": f"💬 Commenta la issue #{iss['number']}", "callback_data": f"fu:ic:{rid}"}])
            prev, plan = st.get("preview") or {}, st.get("preview_plan") or {}
            if prev.get("status") == "ready":
                lines.append(f"▶ Anteprima accesa sul computer del pannello: <code>{html.escape(prev['url'])}</code> "
                             f"(fino alle {time.strftime('%H:%M', time.localtime(prev.get('until') or 0))})")
            elif prev.get("status") == "failed":
                lines.append(f"▶ Anteprima non riuscita: {html.escape(str(prev.get('error'))[:200])}")
            if plan.get("available") and prev.get("status") != "ready":
                row.append({"text": "▶ Anteprima", "callback_data": f"fu:prev:{rid}"})
            if row:
                rows.append(row[:1])
                if row[1:]:
                    rows.append(row[1:])
            if not lines and not rows:
                return
            extra = "\n\n" + "\n".join(lines)
            markup = {"inline_keyboard": rows}
            final = self._finals.get(rid)
            if final:
                chat_id, mid, text = final
                await self._tg(token, "editMessageText", chat_id=chat_id, message_id=mid, parse_mode="HTML",
                               text=(text + extra)[:4000], disable_web_page_preview=True, reply_markup=markup)
            elif rows or force:
                label, _ = self._run_label(rid)
                chat_id = prefs["telegram"]["chats"][0]["id"]
                text = f"<b>Dopo il run</b> {html.escape(label)}"
                res = await self._tg(token, "sendMessage", chat_id=chat_id, text=(text + extra)[:4000],
                                     parse_mode="HTML", disable_web_page_preview=True, reply_markup=markup,
                                     disable_notification=self._quiet())
                if res.get("ok"):
                    self._finals[rid] = (chat_id, res["result"]["message_id"], text)

    async def _followup_failed(self, rid: str, error: str) -> None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        chats = AS.load_prefs()["telegram"]["chats"]
        if token and chats and AS.load_prefs()["telegram"]["enabled"]:
            label, _ = self._run_label(rid)
            await self._reply(token, chats[0]["id"], f"⚠ PR non aperta per {html.escape(label)}: {html.escape(error)}")

    async def _ci_note(self, rid: str, d: dict) -> None:
        """The CI of a pushed branch: only failures and their follow-up reach Telegram (success stays in the panel)."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        prefs = AS.load_prefs()
        chats = prefs["telegram"]["chats"]
        what, state = d.get("what"), d.get("state")
        if not (token and chats and prefs["telegram"]["enabled"]) or (what == "ci" and state != "failure"):
            return
        label, _ = self._run_label(rid)
        br = html.escape(str(d.get("branch") or ""))
        if what == "ci":
            text = (f"✕ CI fallita su <code>{br}</code> ({html.escape(label)}): "
                    f"{html.escape(', '.join(d.get('failed') or []))}. Nel pannello: Progetti → Branch → «Correggi la CI»; "
                    "o chiedi all'assistente.")
        elif what == "ci_autofix":
            text = f"🔧 CI fallita su <code>{br}</code>: avviato ci-fix (run {html.escape(str(d.get('fix_run')))})."
        else:
            text = f"✕ CI ancora fallita su <code>{br}</code>: tentativi automatici esauriti, serve una tua decisione."
        await self._reply(token, chats[0]["id"], text)

    async def _followup_callback(self, token: str, chat_id: int, data: str) -> str:
        _, what, rid = (data.split(":", 2) + ["", ""])[:3]
        run = self.db.get_run(rid)
        if not self.followups or not run:
            return "Run non trovato"
        try:
            if what == "ref":
                self.followups._pr_checked.pop(rid, None)
                self._spawn(self._followup_card(rid, force=True))
                return "Stato aggiornato"
            if what in ("pr", "prd", "ml", "mlp", "del", "body"):
                info = await self.followups.pr_info(rid)
                if not info.get("available"):
                    # the button is stale (PR opened or branch merged elsewhere): show the current state
                    self._spawn(self._followup_card(rid, force=True))
                    return (info.get("reason") or "non più disponibile")[:180]
                if what == "body":
                    await self._reply(token, chat_id, f"<b>{html.escape(info['title'])}</b>\n\n"
                                      + html.escape(info.get("body") or "")[:3500])
                    return "Descrizione inviata"
                if what in ("pr", "prd"):
                    self.followups.open_pr(rid, draft=what == "prd")
                    return "PR in preparazione…" + (" (bozza)" if what == "prd" else "")
            if what in ("ml", "mlp", "del", "mpr"):
                return await self._git_ask(token, chat_id, rid, run, what)
            if what in ("ic", "icy"):
                info = await self.followups.issue_info(rid)
                if not info or not info.get("available"):
                    self._spawn(self._followup_card(rid, force=True))
                    return ((info or {}).get("reason") or "non più disponibile")[:180]
                if what == "ic":  # show the exact text first: it is public
                    await self._reply(token, chat_id,
                                      f"<b>Commento per la issue #{info['number']}</b> di {html.escape(info['owner'])}/"
                                      f"{html.escape(info['repo'])}:\n\n{html.escape(info['text'][:3200])}",
                                      {"inline_keyboard": [[{"text": "✅ Pubblica", "callback_data": f"fu:icy:{rid}"}]]})
                    return "Controlla il testo e conferma"
                self.followups.comment_issue(rid)
                return "Commento in pubblicazione…"
            if what == "prev":
                await self.followups.start_preview(rid)
                return "Anteprima in avvio: il link arriva qui"
            if what in ("det", "detp"):
                await self.followups.apply_detect(rid, prepare=what == "detp")
                return "Impostazioni applicate" + (", preparazione avviata" if what == "detp" else "")
        except (ValueError, RuntimeError) as e:
            return str(e)[:180]
        return "?"

    # -- Telegram: work plans ------------------------------------------------------------
    @staticmethod
    def _plan_line(p: dict) -> str:
        icon = {"active": "▶", "waiting_user": "❔", "paused": "⏸", "done": "✓", "stopped": "■", "cancelled": "✖",
                "failed": "✕"}.get(p["status"], "·")
        n = len(p["steps"])
        ok = sum(1 for s in p["steps"] if s["status"] == "done")
        run = [s for s in p["steps"] if s["status"] in ("running", "waiting")]
        return (f"{icon} <b>{html.escape(p['title'][:80])}</b> · {ok}/{n} passi · {_usd(p.get('spent'))} di "
                f"{_usd(p['max_usd'])}" + (f"\n   in corso: " + ", ".join(
                    f"{html.escape(s['title'][:50])} <code>{(s.get('run_id') or '')[-4:]}</code>" for s in run) if run else ""))

    def _plan_buttons(self, p: dict) -> list[list[dict]]:
        rows: list[list[dict]] = []
        q = p.get("question")
        if q:
            rows += [[{"text": o[:60], "callback_data": f"pl:a:{p['id']}:{i}"}] for i, o in enumerate(q.get("options") or [])]
        for s in p["steps"]:
            if s["status"] == "proposed":
                rows.append([{"text": f"✅ {s['title'][:40]}", "callback_data": f"pl:y:{p['id']}:{s['id']}"},
                             {"text": "✖ No", "callback_data": f"pl:n:{p['id']}:{s['id']}"}])
        if p["status"] in ("active", "waiting_user"):
            rows.append([{"text": "⏸ Pausa", "callback_data": f"pl:p:{p['id']}"},
                         {"text": "⏹ Ferma", "callback_data": f"pl:s:{p['id']}"}])
        elif p["status"] == "paused":
            rows.append([{"text": "▶ Riprendi", "callback_data": f"pl:r:{p['id']}"},
                         {"text": "⏹ Ferma", "callback_data": f"pl:s:{p['id']}"}])
        return rows

    async def _plan_note(self, d: dict) -> None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        prefs = AS.load_prefs()
        if not (self.plans and token and prefs["telegram"]["enabled"] and prefs["telegram"]["chats"]):
            return
        try:
            p = self.plans.get(d["plan_id"])
        except KeyError:
            return
        if p.get("simulate") and prefs["notify"]["skip_mock"]:
            return
        chat_id = prefs["telegram"]["chats"][0]["id"]
        head = {"created": "📋 Piano avviato", "finished": "📋 Piano concluso", "stopped": "📋 Piano fermato",
                "ci": "📋 CI fallita", "decision": "📋 Piano"}.get(d.get("what"), "📋 Piano")
        text = f"{head}\n{self._plan_line(p)}\n\n{html.escape(str(d.get('message') or d.get('text') or '')[:1500])}"
        q = p.get("question")
        if q:
            text += f"\n\n❔ <b>{html.escape(q['text'])}</b>\n<i>Scegli un'opzione o rispondi a questo messaggio.</i>"
        if any(s["status"] == "proposed" for s in p["steps"]):
            text += "\n\nPassi proposti che aspettano la tua approvazione:\n" + "\n".join(
                f"• {html.escape(s['title'])} ({s['pipeline']}): {html.escape(s.get('why') or '')[:200]}"
                for s in p["steps"] if s["status"] == "proposed")
        res = await self._tg(token, "sendMessage", chat_id=chat_id, text=text[:4000], parse_mode="HTML",
                             disable_web_page_preview=True, reply_markup={"inline_keyboard": self._plan_buttons(p)},
                             disable_notification=self._quiet() and not q)
        if q and res.get("ok"):
            self._plan_q[(chat_id, res["result"]["message_id"])] = p["id"]

    async def _plans_cmd(self, token: str, chat_id: int) -> None:
        if not self.plans:
            await self._reply(token, chat_id, "Piani non disponibili.")
            return
        plans = self.plans.list(30)
        live = [p for p in plans if p["status"] in ("active", "waiting_user", "paused")]
        done = [p for p in plans if p not in live][:5]
        if not plans:
            await self._reply(token, chat_id, "Nessun piano. Chiedi all'assistente di prepararne uno per un obiettivo "
                              "che richiede più run (es. onboarding, poi la funzione, poi la documentazione).")
            return
        for p in live:
            text = self._plan_line(p)
            if p.get("question"):
                text += f"\n❔ {html.escape(p['question']['text'])}"
            res = await self._tg(token, "sendMessage", chat_id=chat_id, text=text[:4000], parse_mode="HTML",
                                 reply_markup={"inline_keyboard": self._plan_buttons(p)})
            if p.get("question") and res.get("ok"):
                self._plan_q[(chat_id, res["result"]["message_id"])] = p["id"]
        if done:
            await self._reply(token, chat_id, "<b>Piani conclusi</b>\n" + "\n".join(self._plan_line(p) for p in done))

    async def _plan_reply(self, token: str, msg: dict) -> bool:
        """A text reply to a plan's question message answers it."""
        chat_id = (msg.get("chat") or {}).get("id")
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        pid = self._plan_q.get((chat_id, reply_to)) if reply_to else None
        if not pid or not self.plans:
            return False
        who = (msg.get("from") or {}).get("username") or "telegram"
        try:
            await self.plans.answer(pid, msg.get("text") or "", f" da Telegram ({who})")
        except (KeyError, ValueError) as e:
            await self._reply(token, chat_id, f"⚠ {html.escape(str(e))}")
            return True
        self._plan_q.pop((chat_id, reply_to), None)
        await self._reply(token, chat_id, "Risposta inviata al supervisore del piano.")
        return True

    async def _tg_decision(self, token: str, chat_id: int, d: dict) -> None:
        """One decision (factory.decisions) as a message with a button per option it can take without a form."""
        key = secrets.token_hex(4)
        opts = [o for o in d["options"] if o["id"] not in ("answer",)]
        self._dc[key] = {"id": d["id"], "options": [o["id"] for o in opts], "until": time.time() + 86400}
        text = f"<b>{html.escape(d['title'])}</b>\n{html.escape(d['text'][:3000])}"
        if any(o["id"] == "answer" for o in d["options"]):
            text += "\n<i>Per una risposta libera: rispondi a questo messaggio" + (
                "" if d["kind"] == "plan_question" else " dal pannello") + ".</i>"
        rows = [[{"text": o["label"][:60], "callback_data": f"dc:{key}:{i}"}] for i, o in enumerate(opts)]
        res = await self._tg(token, "sendMessage", chat_id=chat_id, text=text[:4000], parse_mode="HTML",
                             reply_markup={"inline_keyboard": rows})
        if d["kind"] == "plan_question" and res.get("ok"):
            self._plan_q[(chat_id, res["result"]["message_id"])] = d["plan_id"]

    async def _decision_callback(self, token: str, chat_id: int, message_id: int | None, data: str, who: str) -> str:
        from . import decisions
        _, key, i = (data.split(":") + ["", "", ""])[:3]
        st = self._dc.get(key)
        if not st or st["until"] < time.time() or not i.isdigit() or int(i) >= len(st["options"]):
            return "Decisione non più valida"
        try:
            await decisions.decide(st["id"], {"option": st["options"][int(i)]}, self.runner, self.plans,
                                   self.assistant, via=f"Telegram ({who})")
        except (LookupError, ValueError, KeyError, RuntimeError) as e:
            return str(e)[:180]
        self._dc.pop(key, None)
        if message_id:
            await self._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                           reply_markup={"inline_keyboard": []})
        return "Fatto"

    async def _plan_callback(self, token: str, chat_id: int, message_id: int | None, data: str, who: str) -> str:
        parts = data.split(":")
        if not self.plans or len(parts) < 3:
            return "?"
        op, pid = parts[1], parts[2]
        by = f" da Telegram ({who})"
        try:
            if op == "s":  # stopping also stops the plan's running runs: ask first
                await self._reply(token, chat_id, "Fermare il piano? I suoi run in corso vengono fermati; i branch già "
                                  "fatti restano.", {"inline_keyboard": [[{"text": "⏹ Sì, ferma", "callback_data": f"pl:S:{pid}"}]]})
                return "Conferma"
            if op in ("S", "p", "r"):
                await self.plans.control(pid, {"S": "stop", "p": "pause", "r": "resume"}[op], by)
                done = {"S": "Piano fermato", "p": "In pausa", "r": "Ripreso"}[op]
            elif op == "a" and len(parts) == 4:
                q = (self.plans.get(pid).get("question") or {})
                opts = q.get("options") or []
                i = int(parts[3]) if parts[3].isdigit() else -1
                if not 0 <= i < len(opts):
                    return "Domanda non più attiva"
                await self.plans.answer(pid, opts[i], by)
                done = f"→ {opts[i][:60]}"
            elif op in ("y", "n") and len(parts) == 4:
                await self.plans.approve_step(pid, parts[3], op == "y", by)
                done = "Passo approvato" if op == "y" else "Passo rifiutato"
            else:
                return "?"
        except KeyError:
            return "Piano non trovato"
        except ValueError as e:
            return str(e)[:180]
        if message_id:
            try:
                p = self.plans.get(pid)
                await self._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                               reply_markup={"inline_keyboard": self._plan_buttons(p)})
            except KeyError:
                pass
        return done

    # -- Telegram: projects and GitHub issues ---------------------------------------------
    async def _projects_text(self) -> str:
        from . import github as GH
        active = {r["project_id"] for r in self.db.list_runs(100) if r["status"] in ("queued", "running", "waiting")}
        lines = ["<b>Progetti</b>"]
        for p in self.db.list_projects():
            onb = (self.runner.knowledge_dir(p) / "PROJECT.md").is_file()
            gh = await GH.project_repo(p)
            lines.append(f"• <b>{html.escape(p['name'])}</b> · " + ("onboarding ✓" if onb else "senza onboarding")
                         + (f" · {html.escape('/'.join(gh))}" if gh else " · senza GitHub")
                         + (" · run attivo" if p["id"] in active else ""))
        if len(lines) == 1:
            return "Nessun progetto: aggiungilo dal pannello (Progetti) o chiedilo all'assistente."
        return "\n".join(lines) + "\n\n/issues NOME per le issue aperte · /project NOME per parlarne con l'assistente"

    def _project_named(self, word: str) -> dict | None:
        w = word.strip().lower()
        if not w:
            return None
        projs = self.db.list_projects()
        return next((p for p in projs if w in (p["id"].lower(), p["name"].lower())), None)

    async def _issues_cmd(self, token: str, chat_id: int, chat: dict, rest: str) -> None:
        """/issues [project] [filter]: the open issues, each with a button to verify and fix it."""
        from . import github as GH
        first, _, tail = rest.strip().partition(" ")
        proj = self._project_named(first)
        query = tail if proj else rest.strip()
        if not proj and self.assistant:  # the project of this chat's conversation with the assistant
            title = chat.get("title") or chat.get("username") or chat.get("first_name") or str(chat_id)
            sess = self.assistant.for_channel("telegram", chat_id, f"Telegram · {title}")
            proj = self.db.get_project(sess.get("project_id") or "") if sess.get("project_id") else None
        if not proj:
            names = ", ".join(html.escape(p["name"]) for p in self.db.list_projects()[:30])
            await self._reply(token, chat_id, f"Di quale progetto? /issues NOME [filtro] — progetti: {names or 'nessuno'}")
            return
        try:
            res = await GH.project_issues(self.db, proj, "open", "", query, 10)
        except RuntimeError as e:
            await self._reply(token, chat_id, f"⚠ {html.escape(str(e))}")
            return
        if not res["available"]:
            await self._reply(token, chat_id, f"{html.escape(proj['name'])}: {html.escape(res['reason'])}")
            return
        if not res["issues"]:
            await self._reply(token, chat_id, f"Nessuna issue aperta su {html.escape(res['repo'])}"
                              + (f" per «{html.escape(query)}»." if query else "."))
            return
        lines = [f"<b>Issue aperte</b> · {html.escape(res['repo'])}" + (f" · «{html.escape(query)}»" if query else "")]
        rows = []
        for i in res["issues"]:
            run = i.get("run")
            lines.append(f'• <a href="{html.escape(i["url"])}">#{i["number"]}</a> {html.escape(i["title"][:120])}'
                         + (f" [{html.escape(', '.join(i['labels'][:3]))}]" if i["labels"] else "")
                         + (f" · run <code>{run['id'][-4:]}</code> {run['status']}" if run else ""))
            rows.append({"text": f"🔎 #{i['number']}", "callback_data": f"is:{proj['id']}:{i['number']}"})
        lines.append("\n🔎 = verifica sul codice con un test e, se confermata, correzione da approvare.")
        await self._reply(token, chat_id, "\n".join(lines)[:4000],
                          {"inline_keyboard": [rows[k:k + 4] for k in range(0, len(rows), 4)]})

    async def _issue_callback(self, token: str, chat_id: int, message_id: int | None, data: str, who: str) -> str:
        """is:<project>:<n> asks for a confirmation; isk:<key>:y|n starts (or drops) the issue run."""
        from .config import limits_for
        parts = data.split(":")
        if parts[0] == "is" and len(parts) == 3 and parts[2].isdigit():
            proj = self.db.get_project(parts[1])
            if not proj:
                return "Progetto non trovato"
            key = secrets.token_hex(4)
            self._issue_pending[key] = {"project_id": proj["id"], "number": int(parts[2]), "until": time.time() + 900}
            for k in [k for k, v in self._issue_pending.items() if v["until"] < time.time()]:
                self._issue_pending.pop(k, None)
            cap = limits_for("issue").get("max_usd")
            await self._reply(token, chat_id,
                              f"<b>Verifica e correggi la issue #{parts[2]}</b> · {html.escape(proj['name'])}\n"
                              "• un agente la confronta con il codice e scrive un test che la riproduce\n"
                              "• se il test fallisce davvero, ti chiede di approvare la correzione\n"
                              "• correzione, altri test, gate e revisione; PR e commento solo con la tua conferma\n"
                              f"Spesa massima {_usd(cap)}.",
                              {"inline_keyboard": [[{"text": "✅ Avvia", "callback_data": f"isk:{key}:y"},
                                                    {"text": "✖ Annulla", "callback_data": f"isk:{key}:n"}]]})
            return "Controlla e conferma"
        if parts[0] == "isk" and len(parts) == 3:
            p = self._issue_pending.pop(parts[1], None)
            if message_id:
                await self._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                               reply_markup={"inline_keyboard": []})
            if not p or p["until"] < time.time():
                return "Richiesta scaduta: ripeti con /issues"
            if parts[2] != "y":
                return "Annullato"
            try:
                rid = await self.runner.start(p["project_id"], "issue", {"issue": p["number"]})
            except Exception as e:  # noqa: BLE001 - branch limit, missing keys, ...: said to the user
                await self._reply(token, chat_id, f"⚠ {html.escape(str(e)[:400])}")
                return "Non avviato"
            await self._reply(token, chat_id, f"▶ Avviato <code>{rid[-4:]}</code> (issue #{p['number']}, da {html.escape(who)}): "
                              "le domande e l'esito arrivano qui.")
            return "Avviato"
        return "?"

    async def _git_ask(self, token: str, chat_id: int, rid: str, run: dict, what: str) -> str:
        """A git operation on the run's branch: the plan first (what it will do, warnings), then a confirmation."""
        from . import gitops
        proj = self.db.get_project(run.get("project_id") or "")
        if not proj:
            return "Progetto non trovato"
        if what == "mpr":
            from .followups import load as followup_state
            known = followup_state(rid).get("pr") or {}
            op, args = "merge_pr", {"number": known.get("number"), "branch": run["branch"]}
        elif what == "del":
            op, args = "delete_branch", {"branch": run["branch"], "remote": True}
        else:
            op, args = "merge_local", {"branch": run["branch"], "push": what == "mlp"}
        plan = await gitops.plan(self.db, proj, op, args)
        if plan.get("blocked"):
            await self._reply(token, chat_id, f"⛔ {html.escape(plan['title'])}: {html.escape(plan['blocked'])}")
            return "Non si può fare ora"
        key = secrets.token_hex(4)
        self._git_pending[key] = {"rid": rid, "project_id": proj["id"], "op": op, "args": plan["args"],
                                  "title": plan["title"], "until": time.time() + 900}
        for k in [k for k, v in self._git_pending.items() if v["until"] < time.time()]:
            self._git_pending.pop(k, None)
        text = (f"<b>{html.escape(plan['title'])}</b> · {html.escape(proj['name'])}\n"
                + "\n".join(f"• {html.escape(x)}" for x in plan["steps"])
                + "".join(f"\n⚠ {html.escape(w)}" for w in plan["warnings"]))
        await self._reply(token, chat_id, text, {"inline_keyboard": [[
            {"text": "✅ Conferma", "callback_data": f"gk:{key}:y"}, {"text": "✖ Annulla", "callback_data": f"gk:{key}:n"}]]})
        return "Controlla e conferma"

    async def _git_confirm(self, token: str, chat_id: int, message_id: int | None, data: str, who: str) -> str:
        from . import gitops
        _, key, yes = (data.split(":", 2) + ["", ""])[:3]
        p = self._git_pending.pop(key, None)
        if not p or p["until"] < time.time():
            return "Richiesta scaduta: ripeti dal messaggio del run"
        proj = self.db.get_project(p["project_id"])
        if yes != "y" or not proj:
            note = "✖ annullato"
        else:
            try:
                job = gitops.start_job(self.followups.jobs, self.db, proj, p["op"], p["args"], p["title"],
                                       origin=f" (Telegram {who})")
                note = f"▶ avviato (attività {job['id'][-6:]}): l'esito arriva nel messaggio del run"
            except (ValueError, RuntimeError) as e:
                note = f"⚠ {e}"
        if message_id:
            await self._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                           reply_markup={"inline_keyboard": []})
        await self._reply(token, chat_id, html.escape(note))
        return note[:180]

    # -- Telegram: interview questions -------------------------------------------------
    def _asking_for(self, rid: str, sid: str) -> Asking | None:
        return next((a for a in self._asking.values() if a.run_id == rid and a.step_id == sid), None)

    async def _tg_questions(self, rid: str, sid: str) -> None:
        prefs = AS.load_prefs()
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not (prefs["telegram"]["enabled"] and token and prefs["telegram"]["chats"]) \
                or not prefs["notify"]["events"].get("questions", True):
            return
        if prefs["notify"]["skip_mock"] and self._is_mock_run(rid):
            return
        row = next((a for a in self.db.approvals(rid) if a["step_id"] == sid and a["status"] == "pending"), None)
        payload = (row or {}).get("payload") or {}
        once = (rid, sid, "questions", payload.get("round"), (row or {}).get("created_at"))
        if not row or not payload.get("questions") or once in self._sent_keys or self._asking_for(rid, sid):
            return
        self._sent_keys.add(once)
        label, _ = self._run_label(rid)
        st = Asking(rid, sid, prefs["telegram"]["chats"][0]["id"], 0, payload["questions"],
                    title=f"{payload.get('title') or 'Domande'} · {label} · turno {payload.get('round', 1)}")
        text, markup = self._question_view(st)
        res = await self._tg(token, "sendMessage", chat_id=st.chat_id, text=text, parse_mode="HTML",
                             disable_web_page_preview=True, reply_markup=markup,
                             disable_notification=self._quiet())
        if res.get("ok"):
            st.message_id = res["result"]["message_id"]
            self._asking[st.key] = st

    def _question_view(self, st: Asking) -> tuple[str, dict]:
        q = st.questions[st.index]
        head = f"❓ <b>{html.escape(st.title)}</b>\nDomanda {st.index + 1} di {len(st.questions)}"
        lines = [head, "", f"<b>{html.escape(q['question'])}</b>"]
        if q.get("why"):
            lines.append(f"<i>{html.escape(q['why'])}</i>")
        rows: list[list[dict]] = []
        if q["type"] == "choice":
            rows = [[{"text": ("⭐ " if o == q.get("recommended") else "") + o[:60], "callback_data": f"q:{st.key}:o{i}"}]
                    for i, o in enumerate(q["options"])]
            lines.append("\nScegli, oppure rispondi a questo messaggio con un testo.")
        elif q["type"] == "multi":
            rows = [[{"text": ("☑ " if o in st.selected else "☐ ") + ("⭐ " if o == q.get("recommended") else "") + o[:56],
                      "callback_data": f"q:{st.key}:m{i}"}] for i, o in enumerate(q["options"])]
            rows.append([{"text": "✓ Conferma la scelta", "callback_data": f"q:{st.key}:c"}])
        else:
            lines.append("\nRispondi a questo messaggio con la tua risposta"
                         + (f" (consigliata: {html.escape(q['recommended'][:200])})." if q.get("recommended") else "."))
        rows.append([{"text": "🤷 Decidi tu", "callback_data": f"q:{st.key}:d"},
                     {"text": "⏹ Basta domande", "callback_data": f"q:{st.key}:s"}])
        return "\n".join(lines)[:4000], {"inline_keyboard": rows}

    async def _question_answered(self, token: str, st: Asking, value: Any, who: str, stop: bool = False) -> str:
        """Record the answer to the current question and show the next one, or send the round."""
        q = st.questions[st.index]
        st.answers[q["id"]] = value
        st.selected = []
        st.index += 1
        if stop or st.index >= len(st.questions):
            self._asking.pop(st.key, None)
            ok = self.runner.answer(st.run_id, st.step_id, st.answers, stop=stop, via=f"Telegram ({who})")
            given = sum(1 for v in st.answers.values() if not (isinstance(v, dict) and v.get("delegated")))
            text = (f"❓ <b>{html.escape(st.title)}</b>\n\n"
                    + (f"✓ Risposte inviate: {given} tue, le altre decise dagli agenti"
                       + (" · intervista chiusa" if stop else "") if ok else "⌛ Domande non più valide"))
            await self._tg(token, "editMessageText", chat_id=st.chat_id, message_id=st.message_id, text=text,
                           parse_mode="HTML", reply_markup={"inline_keyboard": []})
            return "Inviate" if ok else "Non più valide"
        text, markup = self._question_view(st)
        await self._tg(token, "editMessageText", chat_id=st.chat_id, message_id=st.message_id, text=text,
                       parse_mode="HTML", disable_web_page_preview=True, reply_markup=markup)
        return "Ok"

    async def _close_questions(self, rid: str, sid: str, status: str, via: str | None) -> None:
        st = self._asking_for(rid, sid)
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not st or not token:
            return
        self._asking.pop(st.key, None)
        word = f"✓ risposte date da {html.escape(via or 'pannello')}" if status == "answered" else "⌛ scadute (run terminato)"
        await self._tg(token, "editMessageText", chat_id=st.chat_id, message_id=st.message_id, parse_mode="HTML",
                       text=f"❓ <b>{html.escape(st.title)}</b>\n\n{word}", reply_markup={"inline_keyboard": []})

    async def _question_callback(self, token: str, chat_id: int, data: str, who: str) -> str:
        _, key, action = (data.split(":", 2) + ["", ""])[:3]
        st = self._asking.get(key)
        if not st or st.chat_id != chat_id:
            return "Domande non più valide"
        q = st.questions[st.index]
        if action == "d":
            return await self._question_answered(token, st, {"delegated": True}, who)
        if action == "s":
            return await self._question_answered(token, st, {"delegated": True}, who, stop=True)
        if action[:1] in ("o", "m") and action[1:].isdigit() and int(action[1:]) < len(q["options"]):
            opt = q["options"][int(action[1:])]
            if action[0] == "o":
                return await self._question_answered(token, st, opt, who)
            st.selected = [x for x in st.selected if x != opt] if opt in st.selected else [*st.selected, opt]
            text, markup = self._question_view(st)
            await self._tg(token, "editMessageReplyMarkup", chat_id=st.chat_id, message_id=st.message_id,
                           reply_markup=markup)
            return "Ok"
        if action == "c":
            return await self._question_answered(token, st, list(st.selected) or {"delegated": True}, who)
        return "?"

    async def _question_text(self, token: str, msg: dict) -> bool:
        """A text reply to a question message (or plain text while a free-text question waits) answers it."""
        chat_id = (msg.get("chat") or {}).get("id")
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        mine = [a for a in self._asking.values() if a.chat_id == chat_id]
        st = next((a for a in mine if a.message_id == reply_to), None) if reply_to else None
        if not st and not reply_to and len(mine) == 1 and mine[0].questions[mine[0].index]["type"] in ("text", "number"):
            st = mine[0]
        if not st:
            return False
        q = st.questions[st.index]
        value: Any = (msg.get("text") or "").strip()[:4000]
        if q["type"] == "number":
            try:
                value = float(value.replace(",", ".")) if "." in value or "," in value else int(value)
            except ValueError:
                pass  # kept as text: the interviewer reads it anyway
        who = (msg.get("from") or {}).get("username") or "telegram"
        await self._question_answered(token, st, value, who)
        return True

    # -- Telegram: the assistant -------------------------------------------------------
    @staticmethod
    def _tg_md(text: str) -> str:
        """The assistant's Markdown as Telegram HTML: escaped, with bold, code and headings kept."""
        out = html.escape(text)
        out = re.sub(r"```(?:\w+)?\n?(.*?)```", lambda m: f"<pre>{m.group(1)}</pre>", out, flags=re.S)
        out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
        out = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", out)
        out = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", out)
        return out[:4000]

    async def _asst_text(self, token: str, msg: dict) -> None:
        chat = msg.get("chat") or {}
        chat_id = chat["id"]
        prefs = AS.load_prefs()
        if not self.assistant or not prefs["telegram"].get("assistant", True):
            await self._reply(token, chat_id, HELP)
            return
        title = chat.get("title") or chat.get("username") or chat.get("first_name") or str(chat_id)
        s = self.assistant.for_channel("telegram", chat_id, f"Telegram · {title}")
        if s["busy"]:
            await self._reply(token, chat_id, "Sto ancora rispondendo al messaggio precedente…")
            return
        if s["delivered"] < len(s["items"]):
            self.assistant.set_delivered(s["id"], len(s["items"]))  # older items stay in the panel
        text = (msg.get("text") or "").strip()
        pending = next((i for i in reversed(s["items"]) if i["type"] == "question" and i["status"] == "pending"), None)
        try:
            if pending:  # a typed answer to the assistant's last question
                self.assistant.answer(s["id"], pending["id"], {"value": text})
                await self._asst_close(token, s["id"], pending["id"], f"→ {text[:200]}")
            else:
                self.assistant.post_message(s["id"], text)
        except (RuntimeError, ValueError) as e:
            await self._reply(token, chat_id, html.escape(str(e)))
            return
        await self._tg(token, "sendChatAction", chat_id=chat_id, action="typing")

    def _proposal_text(self, card: dict) -> str:
        p = card.get("payload") or {}
        lines = [f"🛠 <b>{html.escape(card.get('title') or 'Proposta')}</b>"]
        if card.get("explanation"):
            lines.append(self._tg_md(card["explanation"])[:1500])
        if card.get("kind") == "start_run":
            proj = self.db.get_project(p.get("project_id")) if p.get("project_id") else None
            from .config import limits_for
            cap = (p.get("limits") or {}).get("max_usd") or limits_for(p.get("pipeline", "")).get("max_usd")
            lines.append(f"pipeline <code>{html.escape(str(p.get('pipeline')))}</code>"
                         + (f" · progetto {html.escape(proj['name'])}" if proj else "")
                         + (" · simulazione (gratis)" if p.get("simulate") else f" · spesa massima {_usd(cap)}"))
            for k, v in list((p.get("inputs") or {}).items())[:8]:
                lines.append(f"• {html.escape(k)}: {html.escape(str(v)[:300])}")
        elif card.get("kind") == "issue_comment":
            from .followups import _artifact
            run = self.db.get_run(p.get("run_id", "")) or {}
            text = ((_artifact(run.get("id", ""), "approve.json") or {}).get("issue_comment") or "") if run else ""
            lines.append(f"commento pubblico sulla issue #{(run.get('inputs') or {}).get('issue', '?')} (run {html.escape(p.get('run_id', ''))})")
            lines.append(f"<blockquote>{html.escape(text[:1800])}</blockquote>")
        elif card.get("kind") == "work_plan":
            lines.append(f"📋 piano di lavoro · spesa massima {_usd(p.get('max_usd'))} · al massimo {p.get('max_runs')} run "
                         f"· {p.get('max_hours')} ore" + (" · simulazione" if p.get("simulate") else ""))
            if p.get("goal"):
                lines.append(f"obiettivo: {html.escape(str(p['goal'])[:400])}")
            for st in (p.get("steps") or [])[:15]:
                proj = self.db.get_project(st.get("project_id") or "") if st.get("project_id") else None
                lines.append(f"• <b>{html.escape(st.get('title', ''))}</b> ({html.escape(st.get('pipeline', ''))}"
                             + (f", {html.escape(proj['name'])}" if proj else "")
                             + (f", dopo {', '.join(st['depends_on'])}" if st.get("depends_on") else "") + ")")
            lines.append("<i>Dopo ogni passo un modello decide come proseguire: correzioni entro i limiti, altre pipeline "
                         "solo con il tuo ok. Push, PR e unioni restano a te.</i>")
        elif card.get("kind") == "git_op":
            proj = self.db.get_project(p.get("project_id")) if p.get("project_id") else None
            lines.append(f"git · {html.escape(p.get('op_title') or p.get('op', ''))}"
                         + (f" · progetto {html.escape(proj['name'])}" if proj else ""))
            for step in (p.get("steps") or [])[:10]:
                lines.append(f"• {html.escape(str(step)[:300])}")
        else:
            lines.append(f"<pre>{html.escape(json.dumps(p, ensure_ascii=False)[:1200])}</pre>")
        if card.get("warning"):
            lines.append(f"⚠ {html.escape(card['warning'])}")
        return "\n".join(lines)[:4000]

    async def _asst_update(self, sid: str) -> None:
        """After an assistant turn: send what is new in a Telegram conversation, close decided cards."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not self.assistant or not token:
            return
        s = self.assistant.get(sid)
        ch = s.get("channel") or {}
        if ch.get("kind") != "telegram" or not self._authorized(ch.get("ref")):
            return
        chat_id = ch["ref"]
        for (sess, cid), (c, mid, text) in list(self._asst_msgs.items()):
            card = next((i for i in s["items"] if i["id"] == cid), None) if sess == sid else None
            if card and card.get("status") not in ("pending", None):
                word = {"done": "✅ eseguita", "failed": f"⚠ non riuscita: {card.get('error', '')}",
                        "rejected": "✖ rifiutata", "running": "… in esecuzione", "answered": f"→ {card.get('answer', '')}",
                        "skipped": "superata"}.get(card["status"], card["status"])
                if card["status"] != "running":
                    self._asst_msgs.pop((sess, cid), None)
                    self._asst_cards = {k: v for k, v in self._asst_cards.items() if v[1] != cid}
                await self._tg(token, "editMessageText", chat_id=c, message_id=mid, parse_mode="HTML",
                               text=(text + f"\n\n<b>{html.escape(str(word)[:300])}</b>")[:4000],
                               reply_markup={"inline_keyboard": []})
        for it in s["items"][s["delivered"]:]:
            if it["type"] == "assistant":
                await self._reply(token, chat_id, self._tg_md(it["text"]))
            elif it["type"] == "error":
                await self._reply(token, chat_id, "⚠ " + html.escape(it["text"][:1500]))
            elif it["type"] in ("question", "proposal") and it.get("status") == "pending":
                key = secrets.token_urlsafe(6)
                if it["type"] == "question":
                    text = (self._tg_md(it["details"])[:2800] + "\n\n" if it.get("details") else "") \
                        + "❔ " + self._tg_md(it["question"])
                    opts = list(it.get("options") or [])
                    rows = [[{"text": o[:60], "callback_data": f"as:{key}:o{i}"}] for i, o in enumerate(opts)]
                    if it.get("allow_text", True):
                        text += "\n<i>Oppure scrivi la tua risposta.</i>"
                else:
                    text, opts = self._proposal_text(it), []
                    rows = [[{"text": "✅ Approva", "callback_data": f"as:{key}:a"},
                             {"text": "✖ Rifiuta", "callback_data": f"as:{key}:r"}]]
                res = await self._tg(token, "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                                     disable_web_page_preview=True, reply_markup={"inline_keyboard": rows})
                if res.get("ok"):
                    self._asst_cards[key] = (sid, it["id"], opts)
                    self._asst_msgs[(sid, it["id"])] = (chat_id, res["result"]["message_id"], text)
        self.assistant.set_delivered(sid, len(s["items"]))

    async def _asst_close(self, token: str, sid: str, card_id: str, word: str) -> None:
        sent = self._asst_msgs.pop((sid, card_id), None)
        self._asst_cards = {k: v for k, v in self._asst_cards.items() if v[1] != card_id}
        if sent:
            c, mid, text = sent
            await self._tg(token, "editMessageText", chat_id=c, message_id=mid, parse_mode="HTML",
                           text=(text + f"\n\n<b>{html.escape(word[:300])}</b>")[:4000],
                           reply_markup={"inline_keyboard": []})

    async def _asst_callback(self, token: str, data: str) -> str:
        _, key, action = (data.split(":", 2) + ["", ""])[:3]
        ref = self._asst_cards.get(key)
        if not ref or not self.assistant:
            return "Scheda non più valida"
        sid, card_id, opts = ref
        try:
            if action[:1] == "o" and action[1:].isdigit() and int(action[1:]) < len(opts):
                value = opts[int(action[1:])]
                self.assistant.answer(sid, card_id, {"value": value})
                await self._asst_close(token, sid, card_id, f"→ {value}")
                return "Ok"
            if action in ("a", "r"):
                self.assistant.answer(sid, card_id, {"action": "approve" if action == "a" else "reject"})
                if action == "r":
                    await self._asst_close(token, sid, card_id, "✖ rifiutata")
                return "Approvata" if action == "a" else "Rifiutata"
        except (RuntimeError, ValueError) as e:
            return str(e)[:180]
        return "?"

    # -- Telegram: voice messages ------------------------------------------------------------
    async def _voice_text(self, token: str, msg: dict) -> str:
        """Transcribe a voice message and echo the text, so the user sees what the assistant got.
        The audio stays in memory; only the text goes on, as if it had been typed."""
        from . import voice as V
        chat_id = msg["chat"]["id"]
        v = msg.get("voice") or msg.get("audio") or {}
        if not AS.load_prefs()["telegram"].get("voice"):
            await self._reply(token, chat_id, "I messaggi vocali sono spenti: attivali in Impostazioni → Messaggistica "
                              "(trascrizione a pagamento, al secondo) oppure scrivi il messaggio.")
            return ""
        if int(v.get("file_size") or 0) > 20_000_000:
            await self._reply(token, chat_id, "Audio troppo grande (massimo 20 MB).")
            return ""
        try:
            f = await self._tg(token, "getFile", file_id=v.get("file_id"))
            path = (f.get("result") or {}).get("file_path")
            if not f.get("ok") or not path:
                raise RuntimeError("file non disponibile")
            r = await self._client.get(f"https://api.telegram.org/file/bot{token}/{path}", timeout=60)
            if r.status_code != 200:
                raise RuntimeError(f"download non riuscito ({r.status_code})")
            await self._tg(token, "sendChatAction", chat_id=chat_id, action="typing")
            name = path.rsplit("/", 1)[-1] or "voice.ogg"
            if name.endswith(".oga"):
                name = name[:-4] + ".ogg"
            res = await V.transcribe(self.db, r.content, name, float(v.get("duration") or 0))
        except httpx.HTTPError as e:  # its message can carry the file URL, which holds the bot token
            await self._reply(token, chat_id, f"🎙 download non riuscito ({type(e).__name__})")
            return ""
        except (ValueError, RuntimeError) as e:
            await self._reply(token, chat_id, f"🎙 {html.escape(str(e)[:300])}")
            return ""
        text = res["text"].strip()
        if not text:
            await self._reply(token, chat_id, "🎙 Non ho sentito parole: riprova o scrivi.")
            return ""
        cost = f" · {_usd(res['cost_usd'])}" if res.get("cost_usd") else ""
        await self._reply(token, chat_id, f"🎙 <i>{html.escape(text[:1500])}</i>{cost}")
        return text

    # -- Telegram: daily digest (no model calls unless the summary is on) -------------------
    async def _digest_full(self, summary: bool) -> str:
        text = self._digest_text()
        if not summary:
            return text
        from . import voice as V
        facts = re.sub(r"<[^>]+>", "", text)
        for r in self.db.list_runs(40):
            if (r.get("created_at") or 0) >= time.time() - 86400:
                facts += f"\nrun {r['id']} {r['pipeline']} {r['status']} ${r.get('cost_usd') or 0:.2f} " \
                         f"{(r.get('title') or '')[:80]} {(r.get('error') or '')[:200]}"
        try:
            res = await V.summarize_digest(self.db, html.unescape(facts))
        except Exception as e:  # the plain digest always goes out
            return text + f"\n\n<i>sintesi non disponibile: {html.escape(str(e)[:120])}</i>"
        return (f"{html.escape(res['text'])}\n<i>sintesi {html.escape(res['model'])}, {_usd(res['cost_usd'])}</i>\n\n"
                + text)[:4000]

    def _digest_text(self, hours: int = 24) -> str:
        since = time.time() - hours * 3600
        runs = [r for r in self.db.list_runs(300) if (r.get("created_at") or 0) >= since]
        by: dict[str, int] = {}
        for r in runs:
            by[r["status"]] = by.get(r["status"], 0) + 1
        g = limits_config().get("global", {})
        lines = [f"<b>📋 aiFactory · ultime {hours} ore</b>",
                 f"run: {len(runs)}" + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(by.items())) + ")" if by else ""),
                 f"spesa: {_usd(sum(r.get('cost_usd') or 0 for r in runs))} · oggi {_usd(self.db.spend_since(start_of_day()))}"
                 f" / {_usd(g.get('daily_usd'))}"]
        for r in [r for r in runs if r["status"] in ("failed", "budget_exceeded", "interrupted")][:5]:
            label, _ = self._run_label(r["id"])
            lines.append(f"❌ {html.escape(label)}: {html.escape((r.get('error') or '')[:160])}")
        for rid in self.runner.active():
            label, _ = self._run_label(rid)
            lines.append(f"▶ {html.escape(label)}")
        pend = self.db.pending_approvals()
        if pend:
            lines.append(f"⏸ in attesa di te: {len(pend)} (" + ", ".join(
                f"{'domande' if a['kind'] == 'questions' else 'decisione'} {a['run_id'][-4:]}" for a in pend[:6]) + ") · /pending")
        return "\n".join(lines)[:4000]

    async def _digest_loop(self) -> None:
        from .config import DATA_DIR
        mark = DATA_DIR / "digest.json"
        while True:
            await asyncio.sleep(60)
            try:
                prefs = AS.load_prefs()
                d = prefs["telegram"].get("digest") or {}
                token = os.environ.get("TELEGRAM_BOT_TOKEN")
                today = time.strftime("%Y-%m-%d")
                if not (d.get("enabled") and prefs["telegram"]["enabled"] and token and prefs["telegram"]["chats"]):
                    continue
                if time.localtime().tm_hour != int(d.get("hour", 8)):
                    continue
                last = json.loads(mark.read_text()).get("date") if mark.exists() else None
                if last == today:
                    continue
                mark.write_text(json.dumps({"date": today}))
                await self._reply(token, prefs["telegram"]["chats"][0]["id"], await self._digest_full(bool(d.get("summary"))))
            except Exception:  # the digest must never stop the server
                log.exception("digest failed")

    async def _poll(self, token: str) -> None:
        me = await self._tg(token, "getMe")
        if me.get("ok"):
            self.tg_username = me["result"].get("username")
            # the "/" menu of the chat: the same list as /help
            from .overseer.telegram import COMMANDS as OV_COMMANDS
            menu = OV_COMMANDS if self.ov else COMMANDS
            await self._tg(token, "setMyCommands", commands=[{"command": c, "description": d} for c, d, _ in menu])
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
            if chat_id is not None and self._authorized(chat_id) and self.ov and data[:4] in ("ovc:", "ovq:", "ovp:", "ova:", "ovm:", "ovx:"):
                answer = await self.ov.callback(token, chat_id, cq.get("message", {}).get("message_id"), data)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith("fu:"):
                answer = await self._followup_callback(token, chat_id, data)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith("gk:"):
                who = cq.get("from", {}).get("username") or cq.get("from", {}).get("first_name") or "telegram"
                answer = await self._git_confirm(token, chat_id, cq.get("message", {}).get("message_id"), data, who)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith("dc:"):
                who = cq.get("from", {}).get("username") or cq.get("from", {}).get("first_name") or "telegram"
                answer = await self._decision_callback(token, chat_id, cq.get("message", {}).get("message_id"), data, who)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith("pl:"):
                who = cq.get("from", {}).get("username") or cq.get("from", {}).get("first_name") or "telegram"
                answer = await self._plan_callback(token, chat_id, cq.get("message", {}).get("message_id"), data, who)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith(("is:", "isk:")):
                who = cq.get("from", {}).get("username") or cq.get("from", {}).get("first_name") or "telegram"
                answer = await self._issue_callback(token, chat_id, cq.get("message", {}).get("message_id"), data, who)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith("as:"):
                answer = await self._asst_callback(token, data)
            elif chat_id is not None and self._authorized(chat_id) and data.startswith("q:"):
                who = cq.get("from", {}).get("username") or cq.get("from", {}).get("first_name") or "telegram"
                answer = await self._question_callback(token, chat_id, data, who)
            elif chat_id is not None and self._authorized(chat_id) and data[:2] in ("a:", "r:"):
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
        if chat_id is None:
            return
        if not text and (msg.get("voice") or msg.get("audio")) and self._authorized(chat_id):
            text = await self._voice_text(token, msg)
            if not text:
                return
            msg = {**msg, "text": text}
        if not text.startswith("/"):
            if text and self._authorized(chat_id) and await self._plan_reply(token, msg):
                return
            if text and self._authorized(chat_id) and not await self._question_text(token, msg):
                if self.ov:  # the chat: the same conversations as the panel
                    await self.ov.text(token, chat_id, text, msg.get("message_id"))
                else:
                    await self._asst_text(token, msg)
            elif text and not self._authorized(chat_id):
                await self._reply(token, chat_id, "Questa chat non è collegata. In aiFactory apri Impostazioni → "
                                  "Messaggistica, genera un codice e invia <code>/pair CODICE</code> qui.")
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

        if self.ov:
            if not await self.ov.command(token, chat_id, cmd, rest, msg.get("message_id")):
                from .overseer.telegram import HELP as OV_HELP
                await self._reply(token, chat_id, OV_HELP)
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
            from . import decisions
            others = [d for d in decisions.pending(self.db, self.plans, self.assistant) if d["source"] != "run"]
            if not pend and not others:
                await self._reply(token, chat_id, "Nessuna decisione in attesa.")
            for d in others:  # plans and the assistant: the same decisions as in the panel, same answers
                await self._tg_decision(token, chat_id, d)
            for rid, sid in pend:
                row = next((a for a in self.db.approvals(rid) if a["step_id"] == sid), None)
                label, _ = self._run_label(rid)
                if (row or {}).get("kind") == "questions":
                    old = self._asking_for(rid, sid)
                    if old:  # shown again at the bottom of the chat, from the question it had reached
                        self._asking.pop(old.key, None)
                        await self._tg(token, "editMessageText", chat_id=old.chat_id, message_id=old.message_id,
                                       text="❓ riaperte più sotto", reply_markup={"inline_keyboard": []})
                    self._sent_keys = {k for k in self._sent_keys if k[:3] != (rid, sid, "questions")}
                    await self._tg_questions(rid, sid)
                    continue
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
        elif cmd in ("/project", "/model"):
            if not self.assistant:
                await self._reply(token, chat_id, "Assistente non disponibile.")
                return
            title = chat.get("title") or chat.get("username") or chat.get("first_name") or str(chat_id)
            sess = self.assistant.for_channel("telegram", chat_id, f"Telegram · {title}")
            want = rest.strip()
            try:
                if cmd == "/project":
                    projs = self.db.list_projects()
                    if not want:
                        cur = next((p["name"] for p in projs if p["id"] == sess.get("project_id")), "nessuno")
                        await self._reply(token, chat_id, f"Progetto: <b>{html.escape(cur)}</b>. Scegli con /project NOME: "
                                          + ", ".join(html.escape(p["name"]) for p in projs[:30]))
                        return
                    hit = next((p for p in projs if want.lower() in (p["id"].lower(), p["name"].lower())), None) \
                        or next((p for p in projs if want.lower() in p["name"].lower()), None)
                    if not hit and want != "-":
                        await self._reply(token, chat_id, "Progetto non trovato.")
                        return
                    self.assistant.set_context(sess["id"], project_id=hit["id"] if hit else "")
                    await self._reply(token, chat_id, f"Progetto della conversazione: <b>{html.escape(hit['name']) if hit else 'nessuno'}</b>")
                else:
                    models = self.assistant.models()
                    if not want:
                        await self._reply(token, chat_id, f"Modello: <code>{html.escape(sess.get('model') or models[0])}</code>. "
                                          "Cambia con /model NOME (- = predefinito): " + ", ".join(
                                              f"<code>{html.escape(m.split('/')[-1])}</code>" for m in models[:12]))
                        return
                    hit = next((m for m in models if want in (m, m.split("/")[-1])), None)
                    if not hit and want != "-":
                        await self._reply(token, chat_id, "Modello non configurato.")
                        return
                    self.assistant.set_context(sess["id"], model=hit or "")
                    await self._reply(token, chat_id, f"Modello: <code>{html.escape(hit or models[0])}</code>")
            except ValueError as e:
                await self._reply(token, chat_id, html.escape(str(e)))
        elif cmd == "/new":
            if not self.assistant:
                await self._reply(token, chat_id, "Assistente non disponibile.")
                return
            title = chat.get("title") or chat.get("username") or chat.get("first_name") or str(chat_id)
            self.assistant.create(f"Telegram · {title}", {"kind": "telegram", "ref": chat_id})
            await self._reply(token, chat_id, "Nuova conversazione con l'assistente: scrivi pure.")
        elif cmd == "/digest":
            want = rest.lower() in ("ai", "sintesi") or bool((AS.load_prefs()["telegram"].get("digest") or {}).get("summary"))
            await self._reply(token, chat_id, await self._digest_full(want and rest.lower() != "base"))
        elif cmd == "/projects":
            await self._reply(token, chat_id, await self._projects_text())
        elif cmd in ("/piani", "/plans"):
            await self._plans_cmd(token, chat_id)
        elif cmd == "/issues":
            await self._issues_cmd(token, chat_id, chat, rest)
        elif cmd == "/after":
            rid = self._find_run(rest)
            if not rid:
                await self._reply(token, chat_id, "Run non trovato. Usa /runs e poi /after con la parte finale dell'id.")
                return
            self._finals.pop(rid, None)  # a new message at the bottom of the chat
            await self._followup_card(rid, force=True)
            if rid not in self._finals:
                await self._reply(token, chat_id, "Per questo run non c'è niente da fare: nessun commit sul suo branch.")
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
