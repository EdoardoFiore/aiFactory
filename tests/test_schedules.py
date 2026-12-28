"""Scheduled runs and the batch path of plain LLM calls."""
import asyncio
import json
import time
from datetime import datetime

import pytest

from factory import batchapi as BA
from factory import schedules as SC
from factory.db import DB
from factory import config as C


class Bus:
    def __init__(self):
        self.events = []

    def publish(self, rid, kind, step, **kw):
        self.events.append((rid, kind, kw))


class Runner:
    def __init__(self):
        self.started, self.running = [], set()

    async def start(self, pid, pipeline, inputs, limits):
        rid = f"run{len(self.started)}"
        self.started.append((pid, pipeline, inputs, limits))
        return rid

    def active(self):
        return list(self.running)


def _ts(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi).timestamp()


def test_a_schedule_runs_when_due_once_and_skips_while_the_last_run_works(tmp_path):
    db = DB(C.DATA_DIR / "sched.db")
    db.add_project("p1", "p", str(tmp_path), {})
    with pytest.raises(ValueError):
        SC.create(db, {"project_id": "p1", "pipeline": "build"})  # a chat task, not a scheduled run
    with pytest.raises(ValueError):
        SC.create(db, {"project_id": "p1", "pipeline": "feature"})  # writes code
    assert {"security-audit", "onboarding", "code-review"} <= set(SC.allowed()) and "review" not in SC.allowed()
    e = SC.create(db, {"project_id": "p1", "pipeline": "security-audit", "at": "03:00", "days": [0, 2]})
    # created on a Monday at noon: next is Wednesday 03:00
    mon_noon = _ts(2026, 12, 28, 12, 0)
    SC.update(db, e["id"], {})
    items = SC.load()
    items[0]["created"] = mon_noon
    SC._save(items)
    assert datetime.fromtimestamp(SC.next_after(items[0], mon_noon)).strftime("%a %H:%M") == "Wed 03:00"
    r, bus = Runner(), Bus()
    assert asyncio.run(SC.tick(r, bus, _ts(2026, 12, 29, 4, 0))) == []  # Tuesday: not a chosen day
    assert asyncio.run(SC.tick(r, bus, _ts(2026, 12, 30, 3, 1))) == ["run0"]
    pid, pipe, _, limits = r.started[0]
    assert limits["batch"] and limits["pause_on_warn"] is False and limits["max_wall_minutes"] == 600
    assert asyncio.run(SC.tick(r, bus, _ts(2026, 12, 30, 3, 2))) == []  # once per occurrence
    r.running.add("run0")
    assert asyncio.run(SC.tick(r, bus, _ts(2027, 1, 4, 3, 5))) == []  # still working: skipped, with a warning
    assert any("saltato" in ev[2].get("message", "") for ev in bus.events)
    SC.drop_project("p1")
    assert SC.load() == []


def test_a_plain_call_goes_through_the_batch_api_at_half_price(monkeypatch):
    import httpx
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(BA, "POLL_S", 0.01)
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path))
        if req.method == "POST" and req.url.path.endswith("/batches"):
            body = json.loads(req.content)
            p = body["requests"][0]["params"]
            assert p["model"] == "claude-haiku-5-5" and p["system"][-1]["cache_control"] and p["output_config"] == {"effort": "low"}
            return httpx.Response(200, json={"id": "b1", "processing_status": "in_progress"})
        if req.url.path.endswith("/b1"):
            return httpx.Response(200, json={"id": "b1", "processing_status": "ended", "results_url": "https://api.anthropic.com/v1/messages/batches/b1/results"})
        if req.url.path.endswith("/results"):
            msg = {"content": [{"type": "text", "text": "fatto"}], "stop_reason": "end_turn",
                   "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 0}}
            return httpx.Response(200, text=json.dumps({"custom_id": "c1", "result": {"type": "succeeded", "message": msg}}))
        return httpx.Response(404)
    msgs = [{"role": "system", "content": "sei un revisore"}, {"role": "user", "content": "rivedi"}]
    assert BA.eligible("anthropic/claude-haiku-5-5", None, {"reasoning_effort": "low"}, msgs)
    assert not BA.eligible("anthropic/claude-haiku-5-5", [{"name": "t"}], {}, msgs)
    assert not BA.eligible("deepseek/deepseek-v4-pro", None, {}, msgs)
    req = BA.request("anthropic/claude-haiku-5-5", msgs, 2000, {"reasoning_effort": "low"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as cl:
            return await BA.run(req, time.time() + 60, client=cl)
    msg = asyncio.run(go())
    assert BA.text_of(msg)[0] == "fatto" and BA.usage_of(msg)[:2] == (1000, 100)
    assert ("POST", "/v1/messages/batches") in seen


def test_a_batch_past_the_deadline_is_cancelled(monkeypatch):
    import httpx
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(BA, "POLL_S", 0.01)
    seen = []

    def handler(req):
        seen.append(req.url.path)
        return httpx.Response(200, json={"id": "b2", "processing_status": "in_progress"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as cl:
            await BA.run({"model": "m", "max_tokens": 1, "messages": []}, time.time() + 0.05, client=cl)
    with pytest.raises(TimeoutError):
        asyncio.run(go())
    assert seen[-1].endswith("/b2/cancel")


def test_a_batch_run_sends_its_plain_calls_as_batches_and_tool_calls_directly(monkeypatch):
    from types import SimpleNamespace
    from factory import llm as L
    monkeypatch.setattr(L, "mock_enabled", lambda: False)
    sent = []

    async def fake_run(params, deadline, on_status=None, client=None):
        sent.append(params)
        return {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 1000, "output_tokens": 1000}}
    monkeypatch.setattr(BA, "run", fake_run)
    usage = []

    async def gate(est):
        return None
    ctx = SimpleNamespace(
        run_id="r", project_id=None, limits={"batch": True},
        budget=SimpleNamespace(gate=gate, record=lambda c: None, spent=0.0),
        db=SimpleNamespace(add_usage=lambda *a: usage.append(a), add_run_usage=lambda *a: None, add_step_usage=lambda *a: None),
        bus=SimpleNamespace(publish=lambda *a, **k: None))
    res = asyncio.run(L.LLM(ctx).call("summarizer", [{"role": "user", "content": "riassumi"}], step_id="s",
                                      model_override="anthropic/claude-haiku-5-5"))
    assert res.text == "ok" and len(sent) == 1
    full, _ = L.compute_cost("anthropic/claude-haiku-5-5", 1000, 1000, 0)
    assert res.cost == pytest.approx(full / 2)  # half price
