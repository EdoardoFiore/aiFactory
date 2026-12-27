"""Local model servers (OpenAI-compatible or Ollama) and model profiles (prod, local, hybrid)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from factory import appsettings as AS
from factory import config as C
from factory import llm as L


@pytest.fixture
def local(monkeypatch):
    """A fake OpenAI-compatible server (what Unsloth Studio, llama-server or vLLM expose) and an endpoint for it."""
    seen: list[dict] = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            seen.append({"path": self.path, "auth": self.headers.get("Authorization")})
            if self.path == "/v1/models":
                self._send({"object": "list", "data": [{"id": "qwen3-14b"}, {"id": "gemma-3-12b"}]})
            elif self.path == "/api/tags":
                self._send({"models": [{"name": "qwen3:14b"}]})
            else:
                self._send({"error": "no"}, 404)

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": req})
            msg = {"role": "assistant", "content": "ciao dal modello locale"}
            if req.get("tools"):
                msg = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})}}]}
            self._send({"id": "x", "object": "chat.completion", "created": 1, "model": req["model"],
                        "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128}})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    AS.save_local_models([{"name": "local", "kind": "openai", "base_url": url, "model": "qwen3-14b",
                           "context": 65536, "output": 8192}])
    AS.set_secret(C.LOCAL_KEY, "sk-local-test")  # as the panel stores it (secrets.json → environment)
    yield SimpleNamespace(url=url, seen=seen)
    srv.shutdown()
    AS.set_secret(C.LOCAL_KEY, None)
    AS.save_local_models([])
    AS.set_model_profile(C.PROD)


def test_endpoint_settings_are_validated():
    for bad in ({"name": "anthropic", "base_url": "http://x:1/v1"}, {"name": "ok", "base_url": "file:///etc"},
                {"name": "Bad Name", "base_url": "http://x:1/v1"}, {"name": "ok", "kind": "grpc", "base_url": "http://x"}):
        with pytest.raises(ValueError):
            AS.save_local_models([bad])
    with pytest.raises(ValueError, match="stesso nome"):
        AS.save_local_models([{"name": "a1", "base_url": "http://x:1"}, {"name": "a1", "base_url": "http://y:1"}])
    out = AS.save_local_models([{"name": "gpu", "base_url": "http://192.168.1.20:8888/v1/", "model": "m",
                                 "context": 8192, "output": 99999, "concurrency": 50}])
    assert out[0]["base_url"] == "http://192.168.1.20:8888/v1" and out[0]["output"] == 4096  # half the context
    assert out[0]["concurrency"] == 16
    AS.save_local_models([])


def test_profiles_replace_models_and_never_fall_back_to_paid_ones(local):
    assert C.role_config("builder")["model"] == "anthropic/claude-haiku-5-5"  # prod: as written
    AS.set_model_profile("local")
    for role in ("planner", "builder", "reviewer_security", "summarizer"):
        rc = C.role_config(role)
        assert rc["model"] == "local/qwen3-14b" and rc["fallback"] == [] and rc["params"] == {}
        assert not rc.get("escalate") and not rc.get("light")
    hybrid = C.profile_models("hybrid")
    assert hybrid["builder"] == "local/qwen3-14b" and hybrid["planner"].startswith("anthropic/")
    token = C.RUN_PROFILE.set(C.PROD)  # a run pinned to another profile than the panel's
    try:
        assert C.role_config("builder")["model"] == "anthropic/claude-haiku-5-5"
    finally:
        C.RUN_PROFILE.reset(token)
    assert C.profile_problems("local") == []
    AS.save_local_models([])
    assert C.profile_problems("local") and C.profile_problems("nope") == ["profilo sconosciuto: nope"]
    with pytest.raises(ValueError):
        AS.set_model_profile("nope")


def test_a_local_model_costs_nothing_and_respects_its_context(local):
    m = "local/qwen3-14b"
    assert C.price_for(m) == (0.0, 0.0, 0.0)
    assert C.model_limits(m) == {"output": 8192, "context": 65536}
    assert C.compact_chars(m, 250000) == int(65536 * C.CHARS_PER_TOKEN * 0.6)
    assert C.compact_chars("anthropic/claude-sonnet-5-6", 250000) == 250000  # a 1M context changes nothing
    target, kw = C.litellm_target(m)
    assert target == "openai/qwen3-14b" and kw == {"api_base": local.url, "api_key": "sk-local-test"}
    AS.save_local_models([{"name": "ol", "kind": "ollama", "base_url": "http://127.0.0.1:11434", "model": "qwen3:14b"}])
    assert C.litellm_target("ol/qwen3:14b") == ("ollama_chat/qwen3:14b",
                                                {"api_base": "http://127.0.0.1:11434", "num_ctx": 32768})
    assert C.provider_keys()["ol"] is True


async def test_a_call_goes_to_the_local_server(local, monkeypatch):
    monkeypatch.setattr(L, "mock_enabled", lambda: False)
    AS.set_model_profile("local")
    usage: list = []
    events: list = []

    async def gate(est):
        assert est == 0.0

    ctx = SimpleNamespace(
        run_id="r", project_id=None, limits={},
        budget=SimpleNamespace(gate=gate, record=lambda c: usage.append(c), spent=0.0),
        db=SimpleNamespace(add_usage=lambda *a: usage.append(a), add_run_usage=lambda *a: None,
                           add_step_usage=lambda *a: None),
        bus=SimpleNamespace(publish=lambda *a, **k: events.append((a, k))))
    res = await L.LLM(ctx).call("planner", [{"role": "system", "content": "s"}, {"role": "user", "content": "ciao"}],
                                step_id="plan")
    assert res.text == "ciao dal modello locale" and res.cost == 0.0 and res.model == "local/qwen3-14b"
    post = [s for s in local.seen if s["path"] == "/v1/chat/completions"][-1]
    body = post["body"]
    assert post["auth"] == "Bearer sk-local-test" and body["model"] == "qwen3-14b"
    assert "reasoning_effort" not in body and body["max_tokens"] <= 8192
    assert not any(k[0][1] == "warning" for k in events)  # no "no price" warning
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {}}}}]
    res = await L.LLM(ctx).call("builder", [{"role": "user", "content": "leggi"}], tools=tools, step_id="build")
    assert res.tool_calls and res.tool_calls[0]["name"] == "read_file"


async def test_probe_lists_the_served_models(local):
    r = await AS.probe_endpoint({"kind": "openai", "base_url": local.url})
    assert r["ok"] and r["models"] == ["qwen3-14b", "gemma-3-12b"]
    assert [s["auth"] for s in local.seen if s["path"] == "/v1/models"] == ["Bearer sk-local-test"]
    r = await AS.probe_endpoint({"kind": "ollama", "base_url": local.url})  # .../v1 → /api/tags
    assert r["ok"] and r["models"] == ["qwen3:14b"]
    r = await AS.probe_endpoint({"kind": "openai", "base_url": "http://127.0.0.1:9/v1"})
    assert not r["ok"] and "non raggiungibile" in r["message"]


def test_api_for_local_models_and_profiles(local):
    from factory.api import app
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        j = c.get("/api/models/local").json()
        assert j["items"][0]["name"] == "local" and j["key_set"] is True and "ollama" in j["kinds"]
        assert c.put("/api/models/local", json={"items": [{"name": "openai", "base_url": "http://x"}]}).status_code == 400
        p = c.get("/api/models/profiles").json()
        assert p["active"] == "prod" and {x["name"] for x in p["profiles"]} >= {"prod", "local", "hybrid"}
        loc = next(x for x in p["profiles"] if x["name"] == "local")
        assert not loc["problems"] and "planner" in loc["changed"] and loc["models"]["planner"] == "local/qwen3-14b"
        assert c.put("/api/models/profile", json={"name": "local"}).json()["active"] == "local"
        assert c.get("/api/state").json()["model_profile"] == "local"
        assert c.put("/api/models/profile", json={"name": "zzz"}).status_code == 400
        assert c.post("/api/models/local/test", json={"kind": "openai", "base_url": local.url}).json()["ok"]


async def test_a_run_keeps_the_profile_it_started_with(local, sample_repo):
    from tests.test_pipelines import run_pipeline
    AS.set_model_profile("local")
    db, rid, run = await run_pipeline("code-review", sample_repo, {})
    limits = run["limits"] if isinstance(run["limits"], dict) else json.loads(run["limits"])
    assert run["status"] == "done" and limits["model_profile"] == "local"
    models = {r[0] for r in db.execute("SELECT model FROM usage WHERE run_id=?", (rid,)).fetchall()}
    assert models == {"mock:local/qwen3-14b"}
    # an explicit profile for one run
    db, rid, run = await run_pipeline("code-review", sample_repo, {}, limits={"model_profile": "prod"},
                                      pid=run["project_id"])
    models = {r[0] for r in db.execute("SELECT model FROM usage WHERE run_id=?", (rid,)).fetchall()}
    assert models and not any("local/" in m for m in models)


async def test_a_profile_whose_server_is_missing_is_refused_before_the_run(sample_repo, monkeypatch):
    import factory.runner as R
    from tests.test_pipelines import make_runner
    monkeypatch.setattr(R, "mock_enabled", lambda: False)
    AS.save_local_models([])
    db, bus, runner = make_runner()
    db.add_project("p-missing", "sample", str(sample_repo), {})
    with pytest.raises(ValueError, match="non è configurato"):
        await runner.start("p-missing", "code-review", {}, {"model_profile": "local"})
    with pytest.raises(ValueError, match="sconosciuto"):
        await runner.start("p-missing", "code-review", {}, {"model_profile": "nope"}, simulate=True)
