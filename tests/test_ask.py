"""Interviews: ask steps pause the run on rounds of questions, persist them and reuse answers on resume."""
import asyncio
import json

import pytest

from factory import config as C
from factory import pipeline as PL
from factory.db import DB
from factory.events import EventBus
from factory.runner import Runner
from factory.skills import SkillRegistry

ASK_PIPELINE = """
title: Interview test
needs_project: false
workspace: none
inputs:
  - {name: idea, type: text, required: true}
  - {name: auto, type: bool, default: false}
steps:
  - id: clarify
    type: ask
    max_rounds: 3
    per_round: 4
    auto_answer_if: "inputs.auto"
    prompt_text: "Idea: {{ inputs.idea }}"
  - id: echo
    type: builtin
    fn: set
    args: {value: "{{ a.clarify.text }}"}
"""


@pytest.fixture
def ask_pipeline(tmp_path, monkeypatch):
    d = tmp_path / "pipelines"
    d.mkdir()
    (d / "asktest.yaml").write_text(ASK_PIPELINE)
    monkeypatch.setattr(PL, "PIPELINES_DIR", d)
    return "asktest"


def _runner():
    db = DB(C.DATA_DIR / "factory.db")
    bus = EventBus(db)
    return db, bus, Runner(db, bus, SkillRegistry())


async def _drive(runner, bus, rid, on_questions):
    q = bus.subscribe(None)
    asked = []
    try:
        while True:
            e = await asyncio.wait_for(q.get(), timeout=60)
            if e["run_id"] != rid:
                continue
            if e["kind"] == "questions" and e["data"].get("status") == "pending":
                asked.append(e["step_id"])
                await on_questions(len(asked), e["step_id"])
            if e["kind"] == "run" and e["data"]["status"] not in ("queued", "running", "waiting"):
                return asked
    finally:
        bus.unsubscribe(q)


def _pending(db, rid, sid):
    return next(a for a in db.approvals(rid) if a["step_id"] == sid and a["status"] == "pending")


async def test_ask_rounds_until_the_human_stops(ask_pipeline):
    db, bus, runner = _runner()
    rid = await runner.start(None, ask_pipeline, {"idea": "a todo app"}, {"max_usd": 5})

    async def answer(n, sid):
        row = _pending(db, rid, sid)
        assert row["kind"] == "questions" and row["payload"]["round"] == n
        q = row["payload"]["questions"][0]
        assert q["id"].startswith(f"r{n}-") and q["recommended"]
        assert not runner.decide(rid, sid, "approve")  # questions are not approvals
        assert runner.answer(rid, sid, {q["id"]: "my answer"} if n == 1 else {}, stop=n == 2)

    asked = await _drive(runner, bus, rid, answer)
    run = db.get_run(rid)
    assert run["status"] == "done" and len(asked) == 2
    out = json.loads((C.DATA_DIR / "runs" / rid / "artifacts" / "clarify.json").read_text())
    assert out["stopped"] and out["rounds"] == 2
    assert out["qa"][0]["answer"] == "my answer" and not out["qa"][0]["delegated"]
    assert out["assumptions"] and all(x["delegated"] for x in out["assumptions"])
    assert "## Clarifications" in out["text"] and "- Q: " in out["text"]
    rows = [a for a in db.approvals(rid) if a["kind"] == "questions"]
    assert {a["status"] for a in rows} == {"answered"} and rows[0]["answer"]["answers"]


async def test_ask_auto_answers_with_recommended_options(ask_pipeline):
    db, bus, runner = _runner()
    rid = await runner.start(None, ask_pipeline, {"idea": "x", "auto": True}, {"max_usd": 5})

    async def never(n, sid):
        raise AssertionError("auto-answered interviews must not wait for a human")

    asked = await _drive(runner, bus, rid, never)
    assert asked == [] and db.get_run(rid)["status"] == "done"
    out = json.loads((C.DATA_DIR / "runs" / rid / "artifacts" / "clarify.json").read_text())
    assert out["rounds"] == 3 and len(out["assumptions"]) == len(out["qa"]) > 0


async def test_resume_does_not_ask_answered_rounds_again(ask_pipeline):
    db, bus, runner = _runner()
    rid = await runner.start(None, ask_pipeline, {"idea": "x"}, {"max_usd": 5})

    async def first(n, sid):
        if n == 1:
            runner.answer(rid, sid, {}, note="keep it small")
        else:
            runner.cancel(rid)

    assert len(await _drive(runner, bus, rid, first)) == 2
    assert db.get_run(rid)["status"] == "cancelled"
    assert any(a["status"] == "expired" for a in db.approvals(rid))

    new = await runner.resume(rid)

    async def second(n, sid):
        assert _pending(db, new, sid)["payload"]["round"] == 2  # round 1 came from the cache
        runner.answer(new, sid, {}, stop=True)

    assert len(await _drive(runner, bus, new, second)) == 1
    out = json.loads((C.DATA_DIR / "runs" / new / "artifacts" / "clarify.json").read_text())
    assert any(x["answer"] == "keep it small" for x in out["qa"])


def test_clean_questions_normalises_model_output():
    qs = PL._clean_questions([
        {"id": "Scope!", "question": "Which?", "type": "choice", "options": ["a", "b"], "recommended": "zzz"},
        {"id": "scope", "question": "Again?", "type": "choice", "options": ["only"], "recommended": "only"},
        {"id": "x", "question": "  "},
        {"question": "Free", "type": "weird"},
    ], 2, 10)
    assert [q["id"] for q in qs] == ["r2-scope", "r2-scopex", "r2-q4"]
    assert qs[0]["recommended"] == "a"  # a choice always recommends one of its options
    assert qs[1]["type"] == "text" and qs[1]["options"] == []  # one option is not a choice
    assert qs[2]["type"] == "text"


def test_pipeline_uses_marks_ask_as_approvals():
    got = PL.pipeline_uses({"steps": [{"id": "a", "type": "ask"}]})
    assert got["approvals"] is True and got["llm"] is True
