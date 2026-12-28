"""Telegram as a clean menu on the same conversations as the panel.

The chat shows one context at a time, never a mixed history:

- **Menus** (home, conversations, summary, live monitor) are a single message edited in place. Home opens with
  the highlights: what waits for the user, errors, alarms, work in progress.
- **A conversation** opened from the menu is replayed as if it had started on Telegram: a header, its recent
  history in one or two messages, then its open cards. The user writes (or speaks) to it. The latest message
  carries the 🏠 home and ⬅ back buttons (also /home and /back).
- Leaving a context deletes its messages, the user's own included (bots may delete incoming messages in private
  chats), and shows the next one.
- **Questions** come one at a time, with options, ⬅ ➡ to move between them (answers kept), «decidi tu», «decidi
  tu il resto» and ✖ to close the card. A typed text answers the question on screen («scrivendo scelgo io»).
  A final screen sends the answers.
- **Notices** ring the phone: a card, a delivery, an error or the budget alarm of a conversation that is not open
  in the chat, while the panel is not in use, arrives as a short message with «Apri». It is deleted when the user
  opens it or goes home; the item stays in the home highlights. Goldfish runs never notify on their own.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from ..config import DATA_DIR
from . import store

STATE = DATA_DIR / "overseer" / "telegram.json"
COMMANDS = [
    ("home", "menu: in evidenza, conversazioni, riepilogo, monitor", "/home"),
    ("back", "indietro di un livello", "/back"),
    ("chats", "conversazioni: riprendine una", "/chats"),
    ("new", "nuova conversazione (anche con la richiesta)", "/new [richiesta]"),
    ("stato", "monitor: conversazioni, goldfish, modelli, Docker, budget, sistema", "/stato"),
    ("errori", "problemi delle ultime 24 ore", "/errori"),
    ("oggi", "riepilogo: costi, consegne, conversazioni, goldfish (oggi, 7 o 30 giorni)", "/oggi"),
    ("stop", "ferma il lavoro della conversazione aperta", "/stop"),
    ("help", "comandi disponibili", "/help"),
]
HELP = ("<b>aiFactory</b>\nIl menu (🏠 /home) mostra cosa ti aspetta, le conversazioni, il riepilogo e il monitor. "
        "Aperta una conversazione, scrivi (o registra un vocale) per parlare con il sovrintendente: è la stessa "
        "del pannello.\n\n" + "\n".join(f"{u}: {d}" for _, d, u in COMMANDS)
        + "\n\nAlle domande rispondi con i pulsanti; un testo scritto mentre c'è una domanda aperta vale come risposta.")
MONITOR_S = 6       # live monitor: refresh interval
MONITOR_FOR_S = 180  # and for how long after it was opened
NAV = [{"text": "🏠 Home", "callback_data": "ovm:home"}, {"text": "⬅ Indietro", "callback_data": "ovm:back"}]


@dataclass
class Ask:
    """A question card being answered in a chat, one question at a time; answers kept moving back and forth."""
    cid: str
    card: int
    chat_id: int
    message_id: int
    questions: list[dict]
    index: int = 0
    answers: dict[str, Any] = field(default_factory=dict)
    picked: list[str] = field(default_factory=list)
    key: str = field(default_factory=lambda: secrets.token_urlsafe(5))

    def review(self) -> bool:
        return self.index >= len(self.questions)


def _esc(s: Any) -> str:
    return html.escape(str(s or ""))


def _md(text: str, limit: int = 3500) -> str:
    """The overseer's Markdown, readable in Telegram HTML: bold and code kept, the rest plain."""
    t = _esc(text[:limit])
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
    t = re.sub(r"^#{1,4} (.+)$", r"<b>\1</b>", t, flags=re.M)
    return t + ("…" if len(text) > limit else "")


def _st(s: str) -> str:
    return {"idle": "pronto", "queued": "in coda", "working": "al lavoro", "waiting_user": "attende te",
            "interrupted": "interrotto", "error": "errore"}.get(s, s)


def _card_label(it: dict) -> str:
    sub = it.get("card") or "questions"
    if sub == "plan":
        return "piano da avviare"
    if sub == "action":
        return f"da approvare: {(it.get('detail') or {}).get('title') or it.get('label') or ''}"[:60]
    n = len(it.get("questions") or [])
    return f"{n} domand{'a' if n == 1 else 'e'}"


class OvTelegram:
    def __init__(self, messenger: Any, overseer: Any):
        self.m, self.ov = messenger, overseer
        self.asks: dict[str, Ask] = {}
        self.state = self._load()
        self._monitors: dict[int, asyncio.Task] = {}

    # -- state ---------------------------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        try:
            d = json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d.setdefault("current", {})   # chat → open conversation
        d.setdefault("sent", {})      # conversation → last item handled
        d.setdefault("chats", {})     # chat → screen state
        return d

    def _save(self) -> None:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(STATE)

    def _ch(self, chat_id: int) -> dict[str, Any]:
        st = self.state["chats"].setdefault(str(chat_id), {})
        st.setdefault("view", "home")
        st.setdefault("stack", [])
        st.setdefault("screen", None)   # the menu message, edited in place
        st.setdefault("msgs", [])       # messages of the open conversation (and the user's own), deleted on leaving
        st.setdefault("footer", None)   # the message that carries the navigation buttons
        st.setdefault("notices", {})    # conversation → notice message
        st.setdefault("period", 1)
        st.setdefault("msec", "live")   # monitor section
        st.setdefault("ssec", "all")    # summary section
        return st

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

    # -- low level -------------------------------------------------------------------------------------------
    async def _send(self, token: str, chat_id: int, text: str, kb: list | None = None, silent: bool = True,
                    keep: bool = True) -> int | None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML",
                                   "disable_web_page_preview": True, "disable_notification": silent}
        if kb is not None:
            payload["reply_markup"] = {"inline_keyboard": kb}
        r = await self.m._tg(token, "sendMessage", **payload)
        mid = (r.get("result") or {}).get("message_id") if r.get("ok") else None
        if mid and keep:
            self._ch(chat_id)["msgs"].append(mid)
        return mid

    async def _delete(self, token: str, chat_id: int, mids: list[int]) -> None:
        for mid in mids:
            if mid:
                await self.m._tg(token, "deleteMessage", chat_id=chat_id, message_id=mid)

    async def _clear(self, token: str, chat_id: int) -> None:
        """Remove what the chat shows: the open conversation's messages, the menu screen, the notices."""
        st = self._ch(chat_id)
        for a in [a for a in self.asks.values() if a.chat_id == chat_id]:
            self.asks.pop(a.key, None)
        await self._delete(token, chat_id, [*st["msgs"], st["screen"], *st["notices"].values()])
        st.update(msgs=[], screen=None, footer=None, notices={})
        self._stop_monitor(chat_id)

    async def _screen(self, token: str, chat_id: int, text: str, kb: list) -> None:
        """Show a menu: edit the screen message in place, or replace whatever the chat shows with it."""
        st = self._ch(chat_id)
        if st["notices"]:  # every navigation cleans the notices: their items stay in the home highlights
            await self._delete(token, chat_id, list(st["notices"].values()))
            st["notices"] = {}
        fresh = st.pop("fresh", False)
        if st["screen"] and not st["msgs"] and not fresh:
            r = await self.m._tg(token, "editMessageText", chat_id=chat_id, message_id=st["screen"], text=text[:4000],
                                 parse_mode="HTML", disable_web_page_preview=True, reply_markup={"inline_keyboard": kb})
            if r.get("ok") or "not modified" in str(r.get("description") or ""):
                self._save()
                return
        await self._clear(token, chat_id)
        st["screen"] = await self._send(token, chat_id, text, kb, keep=False)
        self._save()

    async def _go(self, token: str, chat_id: int, view: str, push: bool = True, **args: Any) -> None:
        st = self._ch(chat_id)
        if push and st["view"] != view:
            st["stack"] = (st["stack"] + [{"view": st["view"], "cid": self.current(chat_id), "period": st["period"]}])[-8:]
        st["view"] = view
        if view == "home":
            st["stack"] = []
        if view != "conv":
            self.set_current(chat_id, None)
        await self._render(token, chat_id, **args)

    async def back(self, token: str, chat_id: int) -> None:
        st = self._ch(chat_id)
        prev = st["stack"].pop() if st["stack"] else {"view": "home"}
        if prev["view"] == "conv" and prev.get("cid"):
            await self.open_conv(token, chat_id, prev["cid"], push=False)
            return
        st["period"] = prev.get("period") or st["period"]
        await self._go(token, chat_id, prev["view"], push=False)

    async def home(self, token: str, chat_id: int) -> None:
        await self._go(token, chat_id, "home")

    # -- menus ------------------------------------------------------------------------------------------------
    def highlights(self) -> list[tuple[str, str]]:
        """(line, conversation id) of what needs the user first, then errors and alarms, then work in progress."""
        out: list[tuple[int, str, str]] = []
        for c in store.list_all()[:40]:
            try:
                full = store.load(c["id"])
            except (KeyError, ValueError, OSError):
                continue
            title = _esc(c["title"][:40])
            cards = [i for i in full["items"] if i.get("kind") == "card" and not i.get("answered")]
            if cards:
                out.append((0, f"❓ <b>{title}</b>: {_esc(_card_label(cards[-1]))}", c["id"]))
            if c["status"] in ("error", "interrupted"):
                out.append((1, f"❌ <b>{title}</b>: {_st(c['status'])}", c["id"]))
            mx, sp = float(c.get("max_usd") or 0), float(c.get("spent") or 0)
            if mx and sp >= 0.8 * mx and c["status"] != "idle":
                out.append((1, f"⚠ <b>{title}</b>: budget {sp:.2f}/{mx:.2f} $", c["id"]))
            last = next((i for i in reversed(full["items"]) if i.get("kind") == "delivery"), None)
            if last and time.time() - float(last.get("ts") or 0) < 86400:
                out.append((2, f"📦 <b>{title}</b>: consegnato", c["id"]))
            if c["status"] in ("working", "queued"):
                run = [t for t in full.get("tasks") or [] if t.get("status") == "running"]
                out.append((3, f"⚙ <b>{title}</b>: al lavoro" + (f", {len(run)} goldfish" if run else ""), c["id"]))
        out.sort(key=lambda x: x[0])
        seen, res = set(), []
        for _, line, cid in out:
            if (line, cid) not in seen:
                seen.add((line, cid))
                res.append((line, cid))
        return res[:10]

    def _home_view(self) -> tuple[str, list]:
        from ..budget import start_of_day
        from ..config import limits_config
        hl = self.highlights()
        g = limits_config().get("global") or {}
        spent = self.ov.db.spend_since(start_of_day()) if hasattr(self.ov, "db") else 0
        text = (f"🏭 <b>aiFactory</b> · oggi ${float(spent or 0):.2f} / ${float(g.get('daily_usd') or 0):.0f}\n\n"
                + ("<b>In evidenza</b>\n" + "\n".join(line for line, _ in hl) if hl else "Niente in sospeso."))
        kb: list = []
        for line, cid in hl[:6]:
            plain = re.sub(r"<[^>]+>", "", html.unescape(line))
            kb.append([{"text": plain[:60], "callback_data": f"ovm:open:{cid}"}])
        kb.append([{"text": "💬 Conversazioni", "callback_data": "ovm:chats"},
                   {"text": "＋ Nuova", "callback_data": "ovm:new"}])
        kb.append([{"text": "📊 Riepilogo", "callback_data": "ovm:sum:1"},
                   {"text": "📡 Monitor", "callback_data": "ovm:mon:live"}])
        return text, kb

    def _chats_view(self) -> tuple[str, list]:
        rows = self.ov.list()[:12]
        kb = [[{"text": f"{c['title'][:38]} · {_st(c['status'])}", "callback_data": f"ovm:open:{c['id']}"}] for c in rows]
        kb.append([{"text": "＋ Nuova conversazione", "callback_data": "ovm:new"}])
        kb.append(NAV)
        return ("<b>Conversazioni</b>" if rows else "<b>Conversazioni</b>\nNessuna: scrivi la tua richiesta."), kb

    @staticmethod
    def _grid(items: list[tuple[str, str]], cur: str, prefix: str, per_row: int) -> list:
        btn = [{"text": ("• " if k == cur else "") + label, "callback_data": f"{prefix}{k}"} for k, label in items]
        return [btn[i:i + per_row] for i in range(0, len(btn), per_row)]

    def _summary_view(self, days: int, section: str) -> tuple[str, list]:
        from .reports import SUMMARY, summary
        label = {1: "oggi", 7: "ultimi 7 giorni", 30: "ultimi 30 giorni"}.get(days, f"{days} giorni")
        text = (f"📊 <b>Riepilogo · {label} · {SUMMARY.get(section, '')}</b>\n"
                f"<pre>{_esc(summary(self.ov, days, section))[:3500]}</pre>")
        kb = [[{"text": ("• " if d == days else "") + n, "callback_data": f"ovm:sum:{d}"}
               for d, n in ((1, "Oggi"), (7, "7 giorni"), (30, "30 giorni"))]]
        kb += self._grid(list(SUMMARY.items()), section, "ovm:ss:", 3)
        kb.append(NAV)
        return text, kb

    async def _monitor_view(self, section: str = "live") -> tuple[str, list]:
        from .reports import MONITOR, monitor
        body = await monitor(self.ov, section)
        text = (f"📡 <b>Monitor · {MONITOR.get(section, '')}</b> · {time.strftime('%H:%M:%S')}\n"
                f"<pre>{_esc(body)[:3500]}</pre>")
        kb: list = []
        if section == "conv":
            act = [c for c in store.list_all() if c["status"] in ("working", "queued", "waiting_user", "error", "interrupted")]
            kb += [[{"text": f"💬 {c['title'][:40]}", "callback_data": f"ovm:open:{c['id']}"}] for c in act[:5]]
        kb += self._grid(list(MONITOR.items()), section, "ovm:mon:", 3)
        kb.append([{"text": "🔄 Aggiorna", "callback_data": f"ovm:mon:{section}"}])
        kb.append(NAV)
        return text, kb

    async def _render(self, token: str, chat_id: int, **args: Any) -> None:
        st = self._ch(chat_id)
        v = st["view"]
        if v == "chats":
            text, kb = self._chats_view()
        elif v == "summary":
            text, kb = self._summary_view(int(st["period"] or 1), st["ssec"])
        elif v == "monitor":
            text, kb = await self._monitor_view(st["msec"])
        elif v == "new":
            text, kb = "✏️ <b>Nuova conversazione</b>\nScrivi (o registra) la richiesta.", [NAV]
        else:
            text, kb = self._home_view()
        await self._screen(token, chat_id, text, kb)
        if v == "monitor":
            self._start_monitor(token, chat_id)

    def _start_monitor(self, token: str, chat_id: int) -> None:
        self._stop_monitor(chat_id)

        async def loop() -> None:
            until = time.time() + MONITOR_FOR_S
            while time.time() < until:
                await asyncio.sleep(MONITOR_S)
                st = self._ch(chat_id)
                if st["view"] != "monitor" or not st["screen"]:
                    return
                text, kb = await self._monitor_view(st["msec"])
                await self.m._tg(token, "editMessageText", chat_id=chat_id, message_id=st["screen"], text=text,
                                 parse_mode="HTML", reply_markup={"inline_keyboard": kb})
        try:
            self._monitors[chat_id] = asyncio.get_running_loop().create_task(loop())
        except RuntimeError:
            pass

    def _stop_monitor(self, chat_id: int) -> None:
        t = self._monitors.pop(chat_id, None)
        if t and not t.done() and t is not asyncio.current_task():
            t.cancel()

    # -- a conversation, replayed ----------------------------------------------------------------------------------
    async def open_conv(self, token: str, chat_id: int, cid: str, push: bool = True) -> None:
        try:
            c = store.load(cid)
        except (KeyError, ValueError, OSError):
            await self.home(token, chat_id)
            return
        st = self._ch(chat_id)
        if push and not (st["view"] == "conv" and self.current(chat_id) == cid):
            st["stack"] = (st["stack"] + [{"view": st["view"], "cid": self.current(chat_id), "period": st["period"]}])[-8:]
        await self._clear(token, chat_id)
        st["view"] = "conv"
        self.set_current(chat_id, cid)
        self.state["sent"][cid] = int(c.get("seq") or 0)
        await self._send(token, chat_id, f"💬 <b>{_esc(c['title'])}</b> · {_st(c['status'])}"
                         + (f" · ${float(c.get('spent') or 0):.2f}" if c.get("spent") else ""))
        # the recent history in as few messages as possible
        chunks, cur = [], ""
        for it in c["items"][-30:]:
            k = it.get("kind")
            if k == "user" and not it.get("auto"):
                part = f"👤 {_esc(it.get('text'))[:800]}"
            elif k == "assistant":
                part = f"🤖 {_md(it.get('text') or '', 1500)}"
            elif k == "delivery":
                part = f"📦 <b>Consegna</b>\n{_md(it.get('summary') or '', 1200)}"
            elif k == "error":
                part = f"❌ {_esc(it.get('text'))[:400]}"
            else:
                continue
            if len(cur) + len(part) > 3500 and cur:
                chunks.append(cur)
                cur = ""
            cur += ("\n\n" if cur else "") + part
        if cur:
            chunks.append(cur)
        for ch in chunks[-2:]:
            await self._send(token, chat_id, ch)
        cards = [i for i in c["items"] if i.get("kind") == "card" and not i.get("answered")]
        for it in cards[-3:]:
            await self._card(token, chat_id, cid, it)
        if not cards:
            await self._footer(token, chat_id, None)
        self._save()

    async def _footer(self, token: str, chat_id: int, mid: int | None, kb: list | None = None) -> None:
        """Navigation buttons on the newest message only."""
        st = self._ch(chat_id)
        if st["footer"] and st["footer"] != mid:
            await self.m._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=st["footer"],
                             reply_markup={"inline_keyboard": []})
        if mid is None:
            mid = await self._send(token, chat_id, "<i>scrivi qui per parlare con il sovrintendente</i>", [NAV])
        else:
            await self.m._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=mid,
                             reply_markup={"inline_keyboard": (kb or []) + [NAV]})
        st["footer"] = mid

    # -- incoming --------------------------------------------------------------------------------------------
    async def text(self, token: str, chat_id: int, text: str, message_id: int | None = None) -> None:
        st = self._ch(chat_id)
        if message_id:
            st["msgs"].append(message_id)  # the user's own message: removed with the context
        if text.strip().lower() in ("home", "🏠", "🏠 home", "menu"):
            st["fresh"] = True
            await self.home(token, chat_id)
            return
        open_ask = next((a for a in self.asks.values() if a.chat_id == chat_id and not a.review()), None)
        if open_ask:  # a typed answer to the question on screen
            q = open_ask.questions[open_ask.index]
            open_ask.answers[q["id"]] = text
            await self._move(token, open_ask, +1)
            return
        cid = self.current(chat_id) if st["view"] == "conv" else None
        try:
            if cid:
                self.ov.post(cid, text, via="telegram")
            else:
                c = self.ov.create(text, via="telegram")
                cid = c["id"]
                await self.open_conv(token, chat_id, cid)
        except (ValueError, KeyError, RuntimeError) as e:
            await self._send(token, chat_id, _esc(e))
            return
        self._save()
        await self.m._tg(token, "sendChatAction", chat_id=chat_id, action="typing")

    async def command(self, token: str, chat_id: int, cmd: str, rest: str, message_id: int | None = None) -> bool:
        """A command of the chat palette; False when it is not one of them. A typed command always shows its
        screen anew at the bottom of the chat (the previous one may be gone from the user's side), and the
        command message itself is removed."""
        st = self._ch(chat_id)
        st["fresh"] = True
        if message_id:
            await self._delete(token, chat_id, [message_id])
        if cmd in ("/start", "/home", "/menu"):
            await self.home(token, chat_id)
        elif cmd == "/help":
            await self._screen(token, chat_id, HELP, [NAV])
        elif cmd == "/back":
            await self.back(token, chat_id)
        elif cmd == "/chats":
            await self._go(token, chat_id, "chats")
        elif cmd == "/new":
            if rest:
                st["view"] = "new"
                await self.text(token, chat_id, rest)
            else:
                await self._go(token, chat_id, "new")
        elif cmd in ("/stato", "/monitor", "/errori"):
            st["msec"] = {"/errori": "err"}.get(cmd, "live")
            await self._go(token, chat_id, "monitor")
        elif cmd == "/oggi":
            st["period"], st["ssec"] = 1, "all"
            await self._go(token, chat_id, "summary")
        elif cmd == "/stop":
            cid = self.current(chat_id)
            if not cid:
                await self._screen(token, chat_id, "Nessuna conversazione aperta.", [NAV])
            else:
                await self.ov.stop(cid)
                await self._send(token, chat_id, "■ Fermato.")
        else:
            return False
        return True

    async def callback(self, token: str, chat_id: int, message_id: int | None, data: str) -> str:
        kind, _, rest = data.partition(":")
        st = self._ch(chat_id)
        if message_id and message_id != st["screen"]:
            st["fresh"] = True  # a button of another message: the menu comes back at the bottom
        if kind == "ovm":
            what, _, arg = rest.partition(":")
            if what == "home":
                await self.home(token, chat_id)
            elif what == "back":
                await self.back(token, chat_id)
            elif what == "chats":
                await self._go(token, chat_id, "chats")
            elif what == "new":
                await self._go(token, chat_id, "new")
            elif what == "sum":
                st["period"] = int(arg or 1)
                await self._go(token, chat_id, "summary")
            elif what == "ss":
                st["ssec"] = arg or "all"
                await self._go(token, chat_id, "summary")
            elif what == "mon":
                st["msec"] = arg or st["msec"]
                await self._go(token, chat_id, "monitor")
            elif what == "open":
                await self.open_conv(token, chat_id, arg)
            return "Ok"
        if kind == "ovc":  # older buttons: open a conversation
            if rest == "new":
                await self._go(token, chat_id, "new")
                return "Scrivi la richiesta"
            await self.open_conv(token, chat_id, rest)
            return "Ok"
        if kind == "ovq":
            key, _, choice = rest.partition(":")
            a = self.asks.get(key)
            if not a:
                return "Domanda non più aperta"
            if choice == "send":
                await self._submit(token, a)
                return "Inviate"
            if choice == "close":
                return await self._close(token, chat_id, a.cid, a.card, a)
            if choice == "prev":
                await self._move(token, a, -1)
                return "Ok"
            if choice == "next":
                await self._move(token, a, +1)
                return "Ok"
            q = a.questions[a.index]
            if choice == "skip":
                a.answers[q["id"]] = "(decidi tu)"
            elif choice == "all":
                for qq in a.questions[a.index:]:
                    a.answers.setdefault(qq["id"], "(decidi tu)")
                a.index = len(a.questions)
                await self._show(token, a)
                return "Ok"
            elif choice == "done":
                a.answers[q["id"]] = list(a.picked)
            else:
                opt = q["options"][int(choice)]
                if q.get("multiple"):
                    a.picked = [x for x in a.picked if x != opt] if opt in a.picked else a.picked + [opt]
                    await self._show(token, a)
                    return opt
                a.answers[q["id"]] = opt
            await self._move(token, a, +1)
            return "Ok"
        if kind == "ovx":  # close a plan or action card without a turn
            cid, _, card = rest.partition(":")
            return await self._close(token, chat_id, cid, int(card), None, message_id)
        if kind in ("ovp", "ova"):  # plan go / action approval
            cid, _, rest2 = rest.partition(":")
            card, _, yes = rest2.partition(":")
            try:
                await self.ov.decide(cid, int(card), yes == "1", "", via="telegram")
            except (ValueError, KeyError) as e:
                return str(e)[:150]
            if message_id:
                await self.m._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                                 reply_markup={"inline_keyboard": [NAV]})
            return "Approvato" if yes == "1" else "Registrato"
        return "Non valido"

    async def _close(self, token: str, chat_id: int, cid: str, card: int, a: Ask | None,
                     message_id: int | None = None) -> str:
        try:
            self.ov.close_card(cid, card)
        except (ValueError, KeyError) as e:
            return str(e)[:150]
        if a:
            self.asks.pop(a.key, None)
            await self.m._tg(token, "editMessageText", chat_id=a.chat_id, message_id=a.message_id,
                             text="✖ Domande chiuse senza risposta", reply_markup={"inline_keyboard": [NAV]})
        elif message_id:
            await self.m._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                             reply_markup={"inline_keyboard": [NAV]})
        return "Chiusa"

    # -- questions, one at a time ------------------------------------------------------------------------------
    def _view(self, a: Ask) -> tuple[str, list]:
        if a.review():
            lines = "\n".join(f"• {_esc(q['question'])}\n  → <b>{_esc(', '.join(v) if isinstance(v, list) else v)}</b>"
                              for q in a.questions for v in [a.answers.get(q["id"], "(decidi tu)")])
            kb = [[{"text": "✓ Invia le risposte", "callback_data": f"ovq:{a.key}:send"}],
                  [{"text": "⬅ Modifica", "callback_data": f"ovq:{a.key}:prev"},
                   {"text": "✖ Chiudi", "callback_data": f"ovq:{a.key}:close"}]]
            return f"📝 <b>Le tue risposte</b>\n{lines}"[:4000], kb
        q = a.questions[a.index]
        head = f"❓ <b>{a.index + 1}/{len(a.questions)}</b> {_esc(q['question'])}"
        if q.get("why"):
            head += f"\n<i>{_esc(q['why'])}</i>"
        given = a.answers.get(q["id"])
        if given and not q.get("options") or (given and given not in (q.get("options") or []) and not q.get("multiple")):
            head += f"\n\n✏️ {_esc(given)}"
        kb = []
        for i, o in enumerate(q.get("options") or []):
            chosen = o in a.picked if q.get("multiple") else given == o
            mark = ("☑ " if chosen else "☐ ") if q.get("multiple") else ("● " if chosen else "")
            kb.append([{"text": mark + o[:58] + (" ⭐" if o == q.get("recommended") else ""),
                        "callback_data": f"ovq:{a.key}:{i}"}])
        row = [{"text": "decidi tu", "callback_data": f"ovq:{a.key}:skip"}]
        if q.get("multiple"):
            row.insert(0, {"text": "✓ conferma", "callback_data": f"ovq:{a.key}:done"})
        if len(a.questions) - a.index > 1:
            row.append({"text": "decidi tu il resto", "callback_data": f"ovq:{a.key}:all"})
        kb.append(row)
        nav = []
        if a.index > 0:
            nav.append({"text": "⬅", "callback_data": f"ovq:{a.key}:prev"})
        nav.append({"text": "✖ chiudi", "callback_data": f"ovq:{a.key}:close"})
        nav.append({"text": "➡", "callback_data": f"ovq:{a.key}:next"})
        nav.append({"text": "🏠", "callback_data": "ovm:home"})
        kb.append(nav)
        return head + "\n\n<i>oppure scrivi la risposta</i>", kb

    async def _show(self, token: str, a: Ask) -> None:
        text, kb = self._view(a)
        await self.m._tg(token, "editMessageText", chat_id=a.chat_id, message_id=a.message_id, text=text,
                         parse_mode="HTML", reply_markup={"inline_keyboard": kb})

    async def _move(self, token: str, a: Ask, step: int) -> None:
        a.index = max(0, min(len(a.questions), a.index + step))
        a.picked = []
        if not a.review():
            q = a.questions[a.index]
            given = a.answers.get(q["id"])
            if q.get("multiple"):
                a.picked = list(given) if isinstance(given, list) else ([q["recommended"]] if q.get("recommended") else [])
        await self._show(token, a)

    async def _submit(self, token: str, a: Ask) -> None:
        self.asks.pop(a.key, None)
        lines = "\n".join(f"• {_esc(q['question'])} → {_esc(', '.join(v) if isinstance(v, list) else v)}"
                          for q in a.questions for v in [a.answers.get(q["id"], "(decidi tu)")])
        await self.m._tg(token, "editMessageText", chat_id=a.chat_id, message_id=a.message_id,
                         text=f"✓ Risposte inviate\n{lines}"[:4000], parse_mode="HTML",
                         reply_markup={"inline_keyboard": [NAV]})
        self._ch(a.chat_id)["footer"] = a.message_id
        vals = {q["id"]: a.answers.get(q["id"], "(decidi tu)") for q in a.questions}
        try:
            self.ov.answer(a.cid, a.card, {k: ("" if v == "(decidi tu)" else v) for k, v in vals.items()},
                           delegate=any(v == "(decidi tu)" for v in vals.values()), via="telegram")
        except ValueError as e:
            await self._send(token, a.chat_id, _esc(e))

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
                await self._send(token, chat_id, _md(it["intro"], 1500))
            a = Ask(cid, it["id"], chat_id, 0, qs)
            q0 = qs[0]
            a.picked = [q0["recommended"]] if q0.get("multiple") and q0.get("recommended") else []
            text, kb = self._view(a)
            mid = await self._send(token, chat_id, text, kb, silent=False)
            if mid:
                a.message_id = mid
                self.asks[a.key] = a
                st = self._ch(chat_id)
                if st["footer"] and st["footer"] != mid:
                    await self.m._tg(token, "editMessageReplyMarkup", chat_id=chat_id, message_id=st["footer"],
                                     reply_markup={"inline_keyboard": []})
                st["footer"] = None
        elif sub == "plan":
            ck = it.get("check") or {}
            slices = "\n".join(f"{i}. {_esc(s.get('title'))}" for i, s in enumerate(it.get("slices") or [], 1))
            text = (f"📐 <b>Piano da avviare</b> (critico: {'approvato' if ck.get('verdict') == 'approve' else 'chiede revisioni'})"
                    + (f", stima ${float(it.get('estimate_usd') or 0):.2f}" if it.get("estimate_usd") else "")
                    + f"\n{slices}\n\n<i>{_esc(ck.get('summary') or '')[:800]}</i>")
            kb = [[{"text": "▶ Avvia la costruzione", "callback_data": f"ovp:{cid}:{it['id']}:1"},
                   {"text": "Chiedi modifiche", "callback_data": f"ovp:{cid}:{it['id']}:0"}],
                  [{"text": "✖ Chiudi", "callback_data": f"ovx:{cid}:{it['id']}"}]]
            mid = await self._send(token, chat_id, text[:4000], None, silent=False)
            await self._footer(token, chat_id, mid, kb)
        elif sub == "action":
            d = it.get("detail") or {}
            text = (f"🔐 <b>Da approvare</b>: {_esc(d.get('title') or it.get('label'))}\n{_esc(it.get('why') or '')[:1200]}"
                    + "".join(f"\n• {_esc(x)}" for x in (d.get("steps") or [])[:8])
                    + "".join(f"\n⚠ {_esc(w)}" for w in d.get("warnings") or []))
            kb = [[{"text": "Approva", "callback_data": f"ova:{cid}:{it['id']}:1"},
                   {"text": "Rifiuta", "callback_data": f"ova:{cid}:{it['id']}:0"},
                   {"text": "✖ Chiudi", "callback_data": f"ovx:{cid}:{it['id']}"}]]
            mid = await self._send(token, chat_id, text[:4000], None, silent=False)
            await self._footer(token, chat_id, mid, kb)

    def _panel_in_use(self) -> bool:
        from ..notify import PANEL_ACTIVE_S
        return time.time() - float(getattr(self.m, "panel_seen", 0) or 0) < PANEL_ACTIVE_S

    async def _notice(self, token: str, chat_id: int, c: dict, text: str, silent: bool) -> None:
        """One ringing notice per conversation: the newer replaces the older; deleted on opening or at home."""
        st = self._ch(chat_id)
        old = st["notices"].pop(c["id"], None)
        if old:
            await self._delete(token, chat_id, [old])
        mid = await self._send(token, chat_id, text, [[{"text": "Apri", "callback_data": f"ovm:open:{c['id']}"},
                                                      {"text": "🏠", "callback_data": "ovm:home"}]],
                               silent=silent, keep=False)
        if mid:
            st["notices"][c["id"]] = mid
        if st["view"] == "home" and st["screen"]:  # the highlights change with it
            text2, kb = self._home_view()
            await self.m._tg(token, "editMessageText", chat_id=chat_id, message_id=st["screen"], text=text2,
                             parse_mode="HTML", reply_markup={"inline_keyboard": kb})

    async def on_conv(self, token: str, cid: str) -> None:
        """New items of a conversation. In the chats where it is open they appear in place (silently when the
        user wrote in the panel); elsewhere what needs the user, deliveries, errors and the budget alarm ring a
        notice, unless the user is at the panel."""
        from .. import appsettings as AS
        try:
            c = store.load(cid)
        except (KeyError, ValueError, OSError):
            return
        if c.get("eval"):
            return  # an eval run's conversation: the factory answers it, nobody's phone rings
        last = int(self.state["sent"].get(cid, 0))
        new = [i for i in c["items"] if i["id"] > last]
        if not new:
            return
        self.state["sent"][cid] = max(i["id"] for i in new)
        self._save()
        chats = [ch["id"] for ch in AS.load_prefs()["telegram"]["chats"]]
        from_telegram = c.get("via") == "telegram"
        quiet = self.m._quiet() if hasattr(self.m, "_quiet") else False
        for chat_id in chats:
            st = self._ch(chat_id)
            if st["view"] == "conv" and self.current(chat_id) == cid:
                for it in new:
                    await self._in_place(token, chat_id, cid, it, silent=not from_telegram or quiet)
                continue
            if not from_telegram and self._panel_in_use():
                continue  # the user is looking at it in the panel
            wanted = [it for it in new if (it.get("kind") == "card" and not it.get("answered"))
                      or it.get("kind") in ("delivery", "error", "budget")]
            if not wanted:
                continue
            it = wanted[-1]
            k = it["kind"]
            title = _esc(c["title"][:50])
            text = (f"❓ <b>{title}</b> ti aspetta: {_esc(_card_label(it))}" if k == "card" else
                    f"📦 <b>{title}</b>: consegnato" + (" (rilievi aperti)" if (it.get("verify") or {}).get("verdict") == "fail" else "")
                    if k == "delivery" else
                    f"⚠ <b>{title}</b>: {_esc(it.get('text'))[:300]}" if k == "budget" else
                    f"❌ <b>{title}</b>: {_esc(it.get('text'))[:300]}")
            await self._notice(token, chat_id, c, text, silent=quiet)
        self._save()

    async def _in_place(self, token: str, chat_id: int, cid: str, it: dict, silent: bool) -> None:
        k = it.get("kind")
        if k == "assistant":
            mid = await self._send(token, chat_id, _md(it.get("text") or ""), None, silent=silent)
            if mid and not any(a.chat_id == chat_id for a in self.asks.values()):
                await self._footer(token, chat_id, mid)
        elif k == "user" and it.get("via") != "telegram" and not it.get("auto"):
            await self._send(token, chat_id, f"👤 <i>dal pannello:</i> {_esc(it.get('text'))[:1500]}")
        elif k == "card" and not it.get("answered"):
            await self._card(token, chat_id, cid, it)
        elif k == "delivery":
            demo = f"\n\n🔗 {_esc(it.get('demo'))}" if it.get("demo") else ""
            v = (it.get("verify") or {}).get("verdict")
            mid = await self._send(token, chat_id, (f"📦 <b>Consegna</b>" + (" (verificatore: rilievi aperti)" if v == "fail" else "")
                                                    + f"\n\n{_md(it.get('summary') or '', 3000)}{demo}")[:4000], None, silent=False)
            await self._footer(token, chat_id, mid)
        elif k in ("error", "budget"):
            mid = await self._send(token, chat_id, f"{'⚠' if k == 'budget' else '❌'} {_esc(it.get('text'))[:1500]}",
                                   None, silent=False)
            await self._footer(token, chat_id, mid)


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
