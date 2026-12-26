import os
import stat

import pytest
from fastapi.testclient import TestClient

from factory import appsettings as AS
from factory import config as C


def test_secrets_roundtrip(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    AS.set_secret("DEEPSEEK_API_KEY", "sk-test-1234567890abcd")
    assert os.environ["DEEPSEEK_API_KEY"] == "sk-test-1234567890abcd"
    mode = stat.S_IMODE((C.DATA_DIR / "secrets.json").stat().st_mode)
    assert mode == 0o600
    row = next(k for k in AS.key_status() if k["name"] == "DEEPSEEK_API_KEY")
    assert row["set"] and row["source"] == "app" and row["hint"] == "••••abcd"
    assert "sk-test" not in str(AS.key_status())
    AS.set_secret("DEEPSEEK_API_KEY", None)
    assert "DEEPSEEK_API_KEY" not in os.environ


def test_secret_validation():
    with pytest.raises(ValueError):
        AS.set_secret("LD_PRELOAD", "/tmp/x.so")
    with pytest.raises(ValueError):
        AS.set_secret("DISCORD_WEBHOOK_URL", "http://169.254.169.254/latest")
    with pytest.raises(ValueError):
        AS.set_secret("OPENAI_API_KEY", "a\nb")


def _client():
    from factory.api import app
    return TestClient(app, base_url="http://127.0.0.1:8765")


def test_api_settings_and_host_check():
    with _client() as c:
        keys = c.get("/api/settings/keys").json()
        assert any(k["name"] == "ANTHROPIC_API_KEY" for k in keys)
        assert c.put("/api/settings/keys/NOPE", json={"value": "x"}).status_code == 400
        r = c.put("/api/settings/prefs", json={"prefs": {"base_url": "javascript:alert(1)"}})
        assert r.status_code == 400
        m = c.get("/api/metrics?minutes=15").json()
        assert m["n"] == 15 and "inflight" in m
        assert c.get("/api/state", headers={"host": "evil.example:8765"}).status_code == 421
        # another site's page can send requests here: refused when they would change anything
        evil = {"origin": "https://evil.example", "content-type": "text/plain"}
        assert c.post("/api/maintenance/cleanup", headers=evil).status_code == 403
        assert c.post("/api/assistant/sessions", headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert c.post("/api/assistant/sessions", headers={"origin": "null"}).status_code == 403
        assert c.get("/api/state", headers={"origin": "https://evil.example"}).status_code == 200
        own = {"origin": "http://127.0.0.1:8765", "sec-fetch-site": "same-origin"}
        assert c.post("/api/assistant/sessions", headers=own).status_code == 200


async def test_telegram_pairing_and_commands(monkeypatch):
    from factory.db import DB
    from factory.events import EventBus
    from factory.notify import Messenger
    from factory.runner import Runner
    from factory.skills import SkillRegistry

    db = DB(C.DATA_DIR / "t.db")
    bus = EventBus(db)
    runner = Runner(db, bus, SkillRegistry())
    m = Messenger(db, bus, runner)
    sent: list[tuple[str, dict]] = []

    async def fake_tg(token, method, **payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(m, "_tg", fake_tg)
    chat = {"id": 42, "type": "private", "first_name": "me"}

    await m._handle("T", {"message": {"text": "/status", "chat": chat}})
    assert "non è collegata" in sent[-1][1]["text"]

    code = m.new_pair_code()["code"]
    await m._handle("T", {"message": {"text": "/pair 000000" if code != "000000" else "/pair 111111", "chat": chat}})
    assert not m._authorized(42)
    await m._handle("T", {"message": {"text": f"/pair {code}", "chat": chat}})
    assert m._authorized(42) and m.pair_code is None

    await m._handle("T", {"message": {"text": "/status", "chat": chat}})
    assert "Spesa oggi" in sent[-1][1]["text"]

    # approval button → runner.decide
    import asyncio
    fut = asyncio.get_running_loop().create_future()
    runner.approvals[("r1", "plan_approval")] = fut
    m._buttons["k"] = ("r1", "plan_approval")
    db.insert_run("r1", None, "feature", {}, {})
    db.add_approval("r1", "plan_approval", "ok?")
    await m._handle("T", {"callback_query": {"id": "c", "data": "a:k", "message": {"chat": {"id": 42}},
                                             "from": {"username": "me"}}})
    assert fut.done() and fut.result()["decision"] == "approve"

    # unpaired chat cannot press buttons
    fut2 = asyncio.get_running_loop().create_future()
    runner.approvals[("r1", "s2")] = fut2
    m._buttons["k2"] = ("r1", "s2")
    await m._handle("T", {"callback_query": {"id": "c2", "data": "r:k2", "message": {"chat": {"id": 7}}}})
    assert not fut2.done()
    AS.remove_chat(42)
    await m._client.aclose()


async def test_web_isolation_and_quota(tmp_path):
    from factory import tools as T

    # a step with fetch_url gets no repository, and read tools fail
    ctx = T.ToolContext(ws=None, read=False, web=True)
    out, err = await T.execute(ctx, "read_file", '{"path": "/etc/hosts"}')
    assert err and "not enabled" in out
    # search-only steps cannot fetch pages
    ctx = T.ToolContext(ws=tmp_path, search=True)
    out, err = await T.execute(ctx, "fetch_url", '{"url": "https://example.org"}')
    assert err and "not enabled" in out
    assert [s["function"]["name"] for s in T.specs_for(["read", "search"])].count("fetch_url") == 0
    # quota
    used = {"n": 0}

    def quota(kind):
        used["n"] += 1
        if used["n"] > 1:
            raise T.ToolError("web search limit for this run reached (1)")

    ctx = T.ToolContext(ws=tmp_path, search=True, web_quota=quota)
    out, err = await T.execute(ctx, "web_search", '{"query": "x"}')
    assert not err and "mock" in out
    out, err = await T.execute(ctx, "web_search", '{"query": "y"}')
    assert err and "limit" in out


def test_pipeline_rejects_web_with_repo(tmp_path):
    import asyncio
    from factory.pipeline import StepFailed

    from factory.pipeline import Engine
    eng = Engine.__new__(Engine)

    class Ctx:
        skills = None
    step = {"tools": ["read", "web"], "role": "researcher", "prompt": "research/question.md"}
    eng.ctx = Ctx()
    import factory.pipeline as P
    orig = P.build_system
    P.build_system = lambda *a, **k: ("sys", [])
    try:
        with pytest.raises(StepFailed, match="cannot be combined"):
            asyncio.run(eng.h_agent(step, {}, "s", {}, "researcher"))
    finally:
        P.build_system = orig


def test_demo_and_simulated_run(monkeypatch):
    import time
    monkeypatch.delenv("FACTORY_MOCK", raising=False)
    AS.save_prefs({"mock": False})
    try:
        with _client() as c:
            p = c.post("/api/demo").json()
            assert p["name"] == "demo-shop" and c.post("/api/demo").json()["id"] == p["id"]
            rid = c.post("/api/runs", json={"project_id": p["id"], "pipeline": "onboarding",
                                            "inputs": {}, "simulate": True}).json()["id"]
            for _ in range(200):
                r = c.get(f"/api/runs/{rid}").json()["run"]
                if r["status"] not in ("queued", "running"):
                    break
                time.sleep(0.1)
            assert r["status"] == "done", r
            assert r["limits"]["mock"] is True
            models = {s["model"] for s in c.get(f"/api/runs/{rid}").json()["steps"] if s["model"]}
            assert models and all(m.startswith("mock:") for m in models)
    finally:
        AS.save_prefs({"mock": None})
