"""Telegram as a second window on the chat: the same conversations as the panel, not a copy.

Each paired Telegram chat has a current conversation: what the user writes (or says, transcribed) goes to it, and
what the overseer writes in it comes back. Cards become messages with buttons: questions one at a time (options,
the recommended one marked, «decidi tu»), the plan's go, the approval of an action. Conversations that are not
current in a chat still notify the primary chat when they need the user (cards), deliver, fail or reach 80% of
their budget. Goldfish runs never notify on their own: they are part of their conversation.
"""
from __future__ import annotations

import html
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from ..config import DATA_DIR
from . import store

STATE = DATA_DIR / "overseer" / "telegram.json"
COMMANDS = [
    ("chats", "conversazioni: riprendine una", "/chats"),
    ("new", "nuova conversazione (anche con la richiesta)", "/new [richiesta]"),
    ("stato", "cosa sta facendo la factory e quanto ha speso", "/stato"),
    ("errori", "problemi delle ultime 24 ore", "/errori"),
    ("oggi", "cosa è stato fatto oggi: consegne, goldfish, costi", "/oggi"),
    ("stop", "ferma il lavoro della conversazione corrente", "/stop"),
    ("help", "comandi disponibili", "/help"),
]
HELP = ("<b>aiFactory</b>\nScrivi (o registra un vocale) per parlare con il sovrintendente nella conversazione "
        "corrente: la stessa che vedi nel pannello.\n\n" + "\n".join(f"{u}: {d}" for _, d, u in COMMANDS)
        + "\n\nAlle domande rispondi con i pulsanti; un testo libero mentre c'è una domanda aperta vale come risposta.")


@dataclass
class Ask:
    """A question card being answered in a chat, one question at a time."""
    cid: str
    card: int
    chat_id: int
    message_id: int
    questions: list[dict]
    index: int = 0
    answers: dict[str, Any] = field(default_factory=dict)
    picked: list[str] = field(default_factory=list)
    key: str = field(default_factory=lambda: secrets.token_urlsafe(5))


def _esc(s: Any) -> str:
    return html.escape(str(s or ""))


def _md(text: str, limit: int = 3500) -> str:
    """The overseer's Markdown, readable in Telegram HTML: bold and code kept, the rest plain."""
    import re
    t = _esc(text[:limit])
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
    t = re.sub(r"^#{1,4} (.+)$", r"<b>\1</b>", t, flags=re.M)
    return t + ("…" if len(text) > limit else "")


class OvTelegram:
    def __init__(self, messenger: Any, overseer: Any):
        self.m, self.ov = messenger, overseer
        self.asks: dict[str, Ask] = {}
        self.state = self._load()

    # -- state: current conversation per chat, last item sent per conversation ----------------------------
    def _load(self) -> dict[str, Any]:
        try:
            d = json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d.setdefault("current", {})
        d.setdefault("sent", {})
        return d

    def _save(self) -> None:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(STATE)

    def current(self, chat_id: int) -> str | None:
        cid = self.state["current"].get(str(chat_id))
        if cid:
            try:
                store.load(cid)
                return cid
            except (KeyError, ValueError, OSError):
                return None
        return None

    def set_current(self, chat_id: int, cid: str | None) -> None:
        if cid:
            self.state["current"][str(chat_id)] = cid
            self.state["sent"].setdefault(cid, int(store.load(cid).get("seq") or 0))
        else:
            self.state["current"].pop(str(chat_id), None)
        self._save()

    # -- incoming --------------------------------------------------------------------------------------
    async def text(self, token: str, chat_id: int, text: str) -> None:
        open_ask = next((a for a in self.asks.values() if a.chat_id == chat_id), None)
        if open_ask:  # a typed answer to the question on screen
            q = open_ask.questions[open_ask.index]
            open_ask.answers[q["id"]] = text
            await self._next(token, open_ask)
            return
        cid = self.current(chat_id)
        try:
            if cid:
                self.ov.post(cid, text, via="telegram")
            else:
                c = self.ov.create(text, via="telegram")
                cid = c["id"]
                self.set_current(chat_id, cid)
                self.state["sent"][cid] = int(store.load(cid).get("seq") or 0)
                self._save()
                await self.m._reply(token, chat_id, f"Nuova conversazione: <b>{_esc(c['title'])}</b>")
        except (ValueError, KeyError, RuntimeError) as e:
            await self.m._reply(token, chat_id, _esc(e))
            return
        await self.m._tg(token, "sendChatAction", chat_id=chat_id, action="typing")

    async def command(self, token: str, chat_id: int, cmd: str, rest: str) -> bool:
        """A command of the chat palette; False when it is not one of them."""
        from .reports import REPORTS
        if cmd in ("/start", "/help"):
            await self.m._reply(token, chat_id, HELP)
        elif cmd == "/chats":
            rows = self.ov.list()[:10]
            cur = self.current(chat_id)
            if not rows:
                await self.m._reply(token, chat_id, "Nessuna conversazione: scrivi la tua richiesta.")
                return True
            kb = [[{"text": ("● " if c["id"] == cur else "") + c["title"][:40] + f" · {_st(c['status'])}",
                    "callback_data": f"ovc:{c['id']}"}] for c in rows]
            kb.append([{"text": "+ nuova conversazione", "callback_data": "ovc:new"}])
            await self.m._reply(token, chat_id, "<b>Conversazioni</b> (● quella corrente)", {"inline_keyboard": kb})
        elif cmd == "/new":
            self.set_current(chat_id, None)
            if rest:
                await self.text(token, chat_id, rest)
            else:
                await self.m._reply(token, chat_id, "Scrivi la richiesta: apre una nuova conversazione.")
        elif cmd.lstrip("/") in REPORTS:
            await self.m._reply(token, chat_id, f"<pre>{_esc(REPORTS[cmd.lstrip('/')](self.ov))[:3800]}</pre>")
        elif cmd == "/stop":
            cid = self.current(chat_id)
            if not cid:
                await self.m._reply(token, chat_id, "Nessuna conversazione corrente.")
            else:
                await self.ov.stop(cid)
                await self.m._reply(token, chat_id, "Fermato.")
        else:
            return False
        return True

    async def callback(self, token: str, chat_id: int, message_id: int | None, data: str) -> str:
        kind, _, rest = data.partition(":")
        if kind == "ovc":
            if rest == "new":
                self.set_current(chat_id, None)
                return "Scrivi la richiesta"
            try:
                c = store.load(rest)
            except (KeyError, ValueError, OSError):
                return "Conversazione non trovata"
            self.set_current(chat_id, rest)
            last = next((i for i in reversed(c["items"]) if i.get("kind") in ("assistant", "delivery")), None)
            await self.m._reply(token, chat_id, f"Conversazione corrente: <b>{_esc(c['title'])}</b> ({_st(c['status'])})"
                                + (f"\n\n{_md(last.get('text') or last.get('summary') or '', 1500)}" if last else ""))
            for it in c["items"][-40:]:  # its open cards, here too
                if it.get("kind") == "card" and not it.get("answered"):
                    await self._card(token, chat_id, rest, it)
            return "Ok"
        if kind == "ovq":
            key, _, choice = rest.partition(":")
            a = self.asks.get(key)
            if not a:
                return "Domanda non più aperta"
            q = a.questions[a.index]
            if choice == "skip":
                a.answers[q["id"]] = "(decidi tu)"
            elif choice == "all":
                for qq in a.questions[a.index:]:
                    a.answers.setdefault(qq["id"], "(decidi tu)")
                a.index = len(a.questions) - 1
            elif choice == "done":
                a.answers[q["id"]] = list(a.picked)
            else:
                opt = q["options"][int(choice)]
                if q.get("multiple"):
                    a.picked = [x for x in a.picked if x != opt] if opt in a.picked else a.picked + [opt]
                    await self._show(token, a)
                    return opt
                a.answers[q["id"]] = opt
            await self._next(token, a)
            return "Ok"
        if kind in ("ovp", "ova"):  # plan go / action approval
            cid, _, rest2 = rest.partition(":")
            card, _, yes = rest2.partition(":")
            try:
                await self.ov.decide(cid, int(card), yes == "1", "", via="telegram")
            except (ValueError, KeyError) as e:
                return str(e)[:150]
            if message_id:
                await self.m._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                                 reply_markup={"inline_keyboard": []})
            return "Approvato" if yes == "1" else "Registrato"
        return "Non valido"

    # -- questions, one at a time -------------------------------------------------------------------------
    def _view(self, a: Ask) -> tuple[str, dict]:
        q = a.questions[a.index]
        head = f"❓ <b>{a.index + 1}/{len(a.questions)}</b> {_esc(q['question'])}"
        if q.get("why"):
            head += f"\n<i>{_esc(q['why'])}</i>"
        kb = []
        for i, o in enumerate(q.get("options") or []):
            mark = "☑ " if o in a.picked else ("☐ " if q.get("multiple") else "")
            kb.append([{"text": mark + o[:60] + (" ⭐" if o == q.get("recommended") else ""),
                        "callback_data": f"ovq:{a.key}:{i}"}])
        row = [{"text": "decidi tu", "callback_data": f"ovq:{a.key}:skip"}]
        if q.get("multiple"):
            row.insert(0, {"text": "✓ conferma", "callback_data": f"ovq:{a.key}:done"})
        if len(a.questions) - a.index > 1:
            row.append({"text": "decidi tu il resto", "callback_data": f"ovq:{a.key}:all"})
        kb.append(row)
        return head + "\n\n<i>oppure scrivi la risposta</i>", {"inline_keyboard": kb}

    async def _show(self, token: str, a: Ask) -> None:
        text, kb = self._view(a)
        await self.m._tg(token, "editMessageText", chat_id=a.chat_id, message_id=a.message_id, text=text,
                         parse_mode="HTML", reply_markup=kb)

    async def _next(self, token: str, a: Ask) -> None:
        a.index += 1
        a.picked = []
        if a.index < len(a.questions):
            q = a.questions[a.index]
            a.picked = [q["recommended"]] if q.get("multiple") and q.get("recommended") else []
            await self._show(token, a)
            return
        self.asks.pop(a.key, None)
        lines = "\n".join(f"• {_esc(q['question'])} → {_esc(', '.join(v) if isinstance(v, list) else v)}"
                          for q in a.questions for v in [a.answers.get(q["id"], "(decidi tu)")])
        await self.m._tg(token, "editMessageText", chat_id=a.chat_id, message_id=a.message_id,
                         text=f"✓ Risposte inviate\n{lines}"[:4000], parse_mode="HTML", reply_markup={"inline_keyboard": []})
        delegate = all(v == "(decidi tu)" for v in a.answers.values())
        try:
            self.ov.answer(a.cid, a.card, {k: ("" if v == "(decidi tu)" else v) for k, v in a.answers.items()},
                           delegate=delegate or any(v == "(decidi tu)" for v in a.answers.values()), via="telegram")
        except ValueError as e:
            await self.m._reply(token, a.chat_id, _esc(e))

    # -- outgoing ------------------------------------------------------------------------------------------
    async def _card(self, token: str, chat_id: int, cid: str, it: dict) -> None:
        if any(a.cid == cid and a.card == it["id"] for a in self.asks.values()):
            return
        sub = it.get("card") or "questions"
        if sub == "questions":
            qs = [q for q in it.get("questions") or [] if q.get("question")]
            if not qs:
                return
            if it.get("intro"):
                await self.m._reply(token, chat_id, _md(it["intro"], 1500))
            a = Ask(cid, it["id"], chat_id, 0, qs)
            q0 = qs[0]
            a.picked = [q0["recommended"]] if q0.get("multiple") and q0.get("recommended") else []
            text, kb = self._view(a)
            r = await self.m._tg(token, "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=kb)
            if r.get("ok"):
                a.message_id = r["result"]["message_id"]
                self.asks[a.key] = a
        elif sub == "plan":
            ck = it.get("check") or {}
            slices = "\n".join(f"{i}. {_esc(s.get('title'))}" for i, s in enumerate(it.get("slices") or [], 1))
            text = (f"📐 <b>Piano da avviare</b> (critico: {'approvato' if ck.get('verdict') == 'approve' else 'chiede revisioni'})"
                    + (f", stima ${float(it.get('estimate_usd') or 0):.2f}" if it.get("estimate_usd") else "")
                    + f"\n{slices}\n\n<i>{_esc(ck.get('summary') or '')[:800]}</i>")
            kb = {"inline_keyboard": [[{"text": "▶ Avvia la costruzione", "callback_data": f"ovp:{cid}:{it['id']}:1"},
                                       {"text": "Chiedi modifiche", "callback_data": f"ovp:{cid}:{it['id']}:0"}]]}
            await self.m._reply(token, chat_id, text[:4000], kb)
        elif sub == "action":
            d = it.get("detail") or {}
            text = (f"🔐 <b>Da approvare</b>: {_esc(d.get('title') or it.get('label'))}\n{_esc(it.get('why') or '')[:1200]}"
                    + "".join(f"\n⚠ {_esc(w)}" for w in d.get("warnings") or []))
            kb = {"inline_keyboard": [[{"text": "Approva", "callback_data": f"ova:{cid}:{it['id']}:1"},
                                       {"text": "Rifiuta", "callback_data": f"ova:{cid}:{it['id']}:0"}]]}
            await self.m._reply(token, chat_id, text[:4000], kb)

    def _panel_in_use(self) -> bool:
        import time as _t
        from ..notify import PANEL_ACTIVE_S
        return _t.time() - float(getattr(self.m, "panel_seen", 0) or 0) < PANEL_ACTIVE_S

    async def on_conv(self, token: str, cid: str) -> None:
        """New items of a conversation, sent where the user wrote the last message (no copy of what the panel
        already shows): written on Telegram, the replies come back to the chats it is current in; written in
        the panel, Telegram gets only what needs the user, deliveries, errors and the budget warning, and only
        while the panel is not in use."""
        from .. import appsettings as AS
        try:
            c = store.load(cid)
        except (KeyError, ValueError, OSError):
            return
        last = int(self.state["sent"].get(cid, 0))
        new = [i for i in c["items"] if i["id"] > last]
        if not new:
            return
        self.state["sent"][cid] = max(i["id"] for i in new)
        self._save()
        chats = [ch["id"] for ch in AS.load_prefs()["telegram"]["chats"]]
        from_telegram = c.get("via") == "telegram"
        if not from_telegram and self._panel_in_use():
            return  # the user is looking at it in the panel
        watching = [ch for ch in chats if self.current(ch) == cid] if from_telegram else []
        targets = watching or chats[:1]
        quiet = self.m._quiet() if hasattr(self.m, "_quiet") else False
        for chat_id in targets:
            full = chat_id in watching
            for it in new:
                k = it.get("kind")
                if k == "assistant" and full:
                    await self.m._tg(token, "sendMessage", chat_id=chat_id, text=_md(it.get("text") or ""),
                                     parse_mode="HTML", disable_web_page_preview=True, disable_notification=True)
                elif k == "card" and not it.get("answered"):
                    if not full:
                        await self.m._reply(token, chat_id, f"💬 <b>{_esc(c['title'])}</b> ti aspetta:")
                    await self._card(token, chat_id, cid, it)
                    if not full and not self.current(chat_id):
                        self.set_current(chat_id, cid)
                elif k == "delivery":
                    demo = f"\n\n🔗 {_esc(it.get('demo'))}" if it.get("demo") else ""
                    v = (it.get("verify") or {}).get("verdict")
                    await self.m._tg(token, "sendMessage", chat_id=chat_id, parse_mode="HTML",
                                     text=(f"📦 <b>Consegna: {_esc(c['title'])}</b>"
                                           + (" (verificatore: rilievi aperti)" if v == "fail" else "")
                                           + f"\n\n{_md(it.get('summary') or '', 3000)}{demo}")[:4000],
                                     disable_notification=quiet)
                elif k in ("error", "budget"):
                    await self.m._tg(token, "sendMessage", chat_id=chat_id, parse_mode="HTML",
                                     text=f"{'⚠' if k == 'budget' else '❌'} <b>{_esc(c['title'])}</b>: {_esc(it.get('text'))[:1500]}",
                                     disable_notification=quiet)


def _st(s: str) -> str:
    return {"idle": "pronto", "queued": "in coda", "working": "al lavoro", "waiting_user": "attende te",
            "interrupted": "interrotto", "error": "errore"}.get(s, s)


def is_task_run(run: dict | None) -> bool:
    """A goldfish run (started by a conversation): it never notifies on its own."""
    if not run:
        return False
    lim = run.get("limits")
    if isinstance(lim, str):
        try:
            lim = json.loads(lim or "{}")
        except ValueError:
            return False
    return bool((lim or {}).get("conversation"))


def since(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))
