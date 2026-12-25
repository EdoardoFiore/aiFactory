"""Telegram shows the same objects as the panel: one live message per run, questions answered with
buttons or replies, decisions closed in place, every action message sent once."""
import asyncio

import pytest

from factory import appsettings as AS
from factory import config as C
from factory import notify as N
from factory.db import DB
from factory.events import EventBus
from factory.runner import Runner
from factory.skills import SkillRegistry


@pytest.fixture
def tg(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "T")
    monkeypatch.setattr(N, "CARD_EDIT_GAP", 0.0)
    AS.save_prefs({"telegram": {"enabled": True}})
    AS.add_chat(42, "me")
    db = DB(C.DATA_DIR / "tg.db")
    bus = EventBus(db)
    runner = Runner(db, bus, SkillRegistry())
    m = N.Messenger(db, bus, runner)
    sent: list[tuple[str, dict]] = []
    mid = [100]

    async def fake_tg(token, method, **payload):
        sent.append((method, payload))
        mid[0] += 1
        return {"ok": True, "result": {"message_id": mid[0]}}

    monkeypatch.setattr(m, "_tg", fake_tg)
    yield db, runner, m, sent
    AS.remove_chat(42)
    AS.save_prefs({"telegram": {"enabled": False}})


def _questions(db, runner, rid, sid, qs):
    db.insert_run(rid, None, "feature", {}, {"max_usd": 2})
    fut = asyncio.get_running_loop().create_future()
    runner.approvals[(rid, sid)] = fut
    db.add_approval(rid, sid, "2 domande", kind="questions", payload={"round": 1, "title": "Domande", "questions": qs})
    return fut


QS = [
    {"id": "r1-a", "question": "Chi lo usa?", "type": "choice", "options": ["Io", "Il team"], "recommended": "Il team",
     "why": ""},
    {"id": "r1-b", "question": "Quanti utenti?", "type": "number", "options": [], "recommended": "10", "why": ""},
    {"id": "r1-c", "question": "Cosa esportare?", "type": "multi", "options": ["CSV", "PDF"], "recommended": "CSV",
     "why": ""},
]


async def test_questions_are_answered_from_telegram(tg):
    db, runner, m, sent = tg
    fut = _questions(db, runner, "rq1", "clarify", QS)
    await m._tg_questions("rq1", "clarify")
    await m._tg_questions("rq1", "clarify")  # a second event for the same round: no second message
    assert [x[0] for x in sent] == ["sendMessage"]
    assert "Chi lo usa?" in sent[0][1]["text"] and "⭐ Il team" in str(sent[0][1]["reply_markup"])
    key = next(iter(m._asking))
    q = {"id": "c", "message": {"chat": {"id": 42}}, "from": {"username": "me"}}
    await m._handle("T", {"callback_query": {**q, "data": f"q:{key}:o0"}})           # choice → "Io"
    assert "Quanti utenti?" in sent[-2][1]["text"]                                    # same message, edited
    st = m._asking[key]
    await m._handle("T", {"message": {"text": "25", "chat": {"id": 42}, "from": {"username": "me"},
                                      "reply_to_message": {"message_id": st.message_id}}})
    await m._handle("T", {"callback_query": {**q, "data": f"q:{key}:m1"}})           # tick PDF
    await m._handle("T", {"callback_query": {**q, "data": f"q:{key}:c"}})            # confirm
    assert fut.done()
    res = fut.result()["answers"]
    assert res["r1-a"]["value"] == "Io" and res["r1-b"]["value"] == 25 and res["r1-c"]["value"] == ["PDF"]
    assert fut.result()["via"] == "Telegram (me)"
    assert not [x for x in sent if x[0] == "sendMessage"][1:]                         # never a second message
    edit = [x for x in sent if x[0] == "editMessageText"][-1]
    assert "Risposte inviate" in edit[1]["text"] and edit[1]["reply_markup"] == {"inline_keyboard": []}


async def test_stop_and_panel_answers_close_the_telegram_message(tg):
    db, runner, m, sent = tg
    fut = _questions(db, runner, "rq2", "clarify", QS)
    await m._tg_questions("rq2", "clarify")
    key = next(k for k, a in m._asking.items() if a.run_id == "rq2")
    await m._handle("T", {"callback_query": {"id": "c", "data": f"q:{key}:s", "message": {"chat": {"id": 42}},
                                             "from": {"username": "me"}}})
    assert fut.done() and fut.result()["stop"] and all(v["delegated"] for v in fut.result()["answers"].values())

    _questions(db, runner, "rq3", "clarify", QS)
    await m._tg_questions("rq3", "clarify")
    runner.answer("rq3", "clarify", {}, via="pannello")
    await m._close_questions("rq3", "clarify", "answered", "pannello")
    assert sent[-1][0] == "editMessageText" and "pannello" in sent[-1][1]["text"]
    assert not m._asking_for("rq3", "clarify")


async def test_approval_closes_in_place_without_a_second_message(tg):
    db, runner, m, sent = tg
    db.insert_run("ra1", None, "feature", {}, {})
    db.add_approval("ra1", "plan_approval", "ok?")
    note = m._note_for({"kind": "approval", "run_id": "ra1", "step_id": "plan_approval", "ts": 0,
                        "data": {"status": "pending", "message": "ok?"}})
    assert note and note.primary
    again = m._note_for({"kind": "approval", "run_id": "ra1", "step_id": "plan_approval", "ts": 0,
                         "data": {"status": "pending", "message": "ok?"}})
    assert again is None  # deduplicated
    await m.send(note)
    await m._close_buttons("ra1", "plan_approval", "approve", "via pannello")
    assert [x[0] for x in sent] == ["sendMessage", "editMessageText"]
    assert "approvato" in sent[-1][1]["text"] and sent[-1][1]["reply_markup"] == {"inline_keyboard": []}


async def test_live_message_is_edited_and_becomes_the_final_message(tg):
    db, runner, m, sent = tg
    db.insert_run("rl1", None, "feature", {}, {"max_usd": 3})
    db.upsert_step("rl1", "plan", name="Piano", type="llm", status="running")
    await m._card_event("rl1", "run", "queued")
    assert sent[0][0] == "sendMessage" and sent[0][1]["disable_notification"] is True
    db.update_run("rl1", status="running", started_at=1)
    await m._card_event("rl1", "step", "running")
    assert sent[-1][0] == "editMessageText" and "Piano" in sent[-1][1]["text"]
    n = len(sent)
    await m._card_event("rl1", "step", "running")  # nothing changed: no edit
    assert len(sent) == n
    db.update_run("rl1", status="done", finished_at=5)
    await m._card_event("rl1", "run", "done")      # 'done' notifications on: fresh message, live one deleted
    assert [x[0] for x in sent[-2:]] == ["sendMessage", "deleteMessage"]
    assert "completato" in sent[-2][1]["text"] and "rl1" not in m._cards
    # in live mode the run lifecycle never produces separate Telegram notes
    note = m._note_for({"kind": "run", "run_id": "rl1", "step_id": None, "ts": 5, "data": {"status": "done"}})
    assert note is None or not note.telegram


async def test_panel_in_use_makes_messages_silent(tg):
    db, runner, m, sent = tg
    assert not m._quiet()
    m.panel_heartbeat()
    assert m._quiet()
    db.insert_run("rs1", None, "feature", {}, {})
    await m.send(N.Note("x", run_id="rs1"))
    assert sent[-1][1]["disable_notification"] is True


async def test_free_text_talks_to_the_assistant_with_buttons(tg, sample_repo):
    from factory.assistant import Assistant
    db, runner, m, sent = tg
    db.add_project("tgp1", "demo-tg", str(sample_repo), {})
    asst = Assistant(db, runner)
    m.attach_assistant(asst)

    async def settle():
        for _ in range(200):
            if not asst.tasks:
                return
            await asyncio.gather(*list(asst.tasks.values()), return_exceptions=True)

    chat = {"id": 42, "type": "private", "first_name": "me"}
    await m._handle("T", {"message": {"text": "come va?", "chat": chat, "from": {"username": "me"}}})
    await settle()
    s = asst.for_channel("telegram", 42, "x")
    assert s["title"].startswith("Telegram") and s["delivered"] == len(s["items"])
    q = next(x for x in sent if x[0] == "sendMessage" and "as:" in str(x[1].get("reply_markup")))
    assert "❔" in q[1]["text"]  # the mock wizard asks which project
    key = q[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    await m._handle("T", {"callback_query": {"id": "c", "data": key, "message": {"chat": {"id": 42}},
                                             "from": {"username": "me"}}})
    await settle()
    card = next(x for x in reversed(sent) if x[0] == "sendMessage" and "Approva" in str(x[1].get("reply_markup")))
    assert "pipeline <code>onboarding</code>" in card[1]["text"] and "simulazione" in card[1]["text"]
    approve = card[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    await m._handle("T", {"callback_query": {"id": "c2", "data": approve, "message": {"chat": {"id": 42}},
                                             "from": {"username": "me"}}})
    await settle()
    s = asst.get(s["id"])
    prop = next(i for i in s["items"] if i["type"] == "proposal")
    assert prop["status"] == "done" and prop["result"]["run_id"]
    assert any(x[0] == "editMessageText" and "eseguita" in x[1]["text"] for x in sent)  # card closed in place
    runner.cancel(prop["result"]["run_id"])
    await asyncio.gather(*list(runner.tasks.values()), return_exceptions=True)


async def test_digest_and_markdown(tg):
    db, runner, m, sent = tg
    text = m._digest_text()
    assert "ultime 24 ore" in text and "spesa" in text
    assert N.Messenger._tg_md("**ok** `x<y>`\n# Titolo") == "<b>ok</b> <code>x&lt;y&gt;</code>\n<b>Titolo</b>"


async def test_after_run_buttons_on_the_final_message(tg):
    db, runner, m, sent = tg
    db.insert_run("rfu1", None, "feature", {"request": "x"}, {})
    opened = []

    class FakeFollowups:
        async def state(self, rid):
            return {"pr": {"available": True, "commits": 2, "branch": "factory/rfu1", "pr": None},
                    "detect": {"suggestions": {"test_command": "npm test"}, "applied": False}}

        def open_pr(self, rid, draft=False):
            opened.append(rid)
            return {"id": "j1"}

        async def apply_detect(self, rid, prepare=False):
            opened.append(("apply", prepare))
            return {}

    m.followups = FakeFollowups()
    m._finals["rfu1"] = (42, 555, "✅ fine")
    await m._followup_card("rfu1")
    ed = [x for x in sent if x[0] == "editMessageText" and x[1]["message_id"] == 555][-1][1]
    assert "pronta per una PR" in ed["text"] and "npm test" in ed["text"]
    datas = [b["callback_data"] for row in ed["reply_markup"]["inline_keyboard"] for b in row]
    assert datas == ["fu:pr:rfu1", "fu:det:rfu1", "fu:detp:rfu1"]
    for d in ("fu:pr:rfu1", "fu:detp:rfu1"):
        await m._handle("T", {"callback_query": {"id": "c", "data": d, "message": {"chat": {"id": 42}},
                                                 "from": {"username": "me"}}})
    assert opened == ["rfu1", ("apply", True)]


async def test_voice_message_is_transcribed_then_handled_as_text(tg, monkeypatch):
    db, runner, m, sent = tg
    from factory import voice as V
    got: dict = {}

    class Resp:
        status_code = 200
        content = b"OggS..."

    async def fake_get(url, timeout=None):
        got["url"] = url
        return Resp()

    async def fake_transcribe(db_, audio, name, seconds):
        got.update(audio=audio, name=name, seconds=seconds)
        return {"text": "/status", "model": "openai/gpt-4o-mini-transcribe", "cost_usd": 0.0002}

    orig_tg = m._tg

    async def tg_with_file(token, method, **payload):
        if method == "getFile":
            return {"ok": True, "result": {"file_path": "voice/file_7.oga"}}
        return await orig_tg(token, method, **payload)

    monkeypatch.setattr(m, "_tg", tg_with_file)
    monkeypatch.setattr(m._client, "get", fake_get)
    monkeypatch.setattr(V, "transcribe", fake_transcribe)
    voice = {"message": {"chat": {"id": 42}, "voice": {"file_id": "F1", "duration": 4, "file_size": 9000}}}
    # off by default: nothing is downloaded or paid
    await m._handle("T", voice)
    assert "url" not in got and "spenti" in sent[-1][1]["text"]
    AS.save_prefs({"telegram": {"voice": True}})
    try:
        await m._handle("T", voice)
    finally:
        AS.save_prefs({"telegram": {"voice": False}})
    assert got["url"].endswith("/voice/file_7.oga") and got["name"] == "file_7.ogg" and got["seconds"] == 4.0
    texts = [p.get("text", "") for meth, p in sent if meth == "sendMessage"]
    assert any(t.startswith("🎙 <i>/status</i>") for t in texts)  # the user sees what was understood
    assert "aiFactory" in texts[-1] or "run" in texts[-1].lower()  # then handled like the typed command


async def test_voice_limits_and_mock(monkeypatch):
    from factory import voice as V
    db = DB(C.DATA_DIR / "voice.db")
    with pytest.raises(ValueError):
        await V.transcribe(db, b"x", "a.ogg", 10_000)
    r = await V.transcribe(db, b"x", "a.ogg", 3)  # tests run in mock mode: no provider call, no cost
    assert r["cost_usd"] == 0 and "simulata" in r["text"]
    assert V.price_per_second("openai/gpt-4o-mini-transcribe") == pytest.approx(0.00005)


async def test_digest_summary_is_optional_and_priced(tg):
    db, runner, m, sent = tg
    plain = await m._digest_full(False)
    assert "ultime 24 ore" in plain and "sintesi" not in plain
    full = await m._digest_full(True)
    assert "sintesi mock:" in full and plain in full
    u = db.one("SELECT COUNT(*) n FROM usage WHERE run_id='assistant-digest'")
    assert u["n"] == 1
