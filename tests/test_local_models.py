"""Local model servers (OpenAI-compatible or Ollama), each with its own API key, and model templates."""
from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from factory import appsettings as AS
from factory import config as C
from factory import llm as L

KEY = C.endpoint_key_name("local")


@pytest.fixture
def local(monkeypatch):
    """A fake OpenAI-compatible server (what Unsloth Studio, llama-server or vLLM expose), an endpoint for it
    with its key, and a template that runs every role there."""
    seen: list[dict] = []
    state = {"loaded": True}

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
            if self.headers.get("Authorization") == "Bearer wrong":
                self._send({"error": "Not authenticated"}, 401)
            elif self.path == "/v1/models":  # what Unsloth Studio adds: loaded, context, effort levels
                self._send({"object": "list", "data": [
                    {"id": "qwen3-14b", "loaded": state["loaded"], "context_length": 32768,
                     "capabilities": {"reasoning_effort_levels": ["low", "high", "xhigh"]}},
                    {"id": "gemma-3-12b", "loaded": False}]})
            elif self.path == "/api/tags":
                self._send({"models": [{"name": "qwen3:14b"}]})
            else:
                self._send({"error": "no"}, 404)

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": req})
            if self.path == "/api/inference/load":
                if self.headers.get("Authorization") == "Bearer sk-inference-only":
                    return self._send({"detail": "This API key is inference only"}, 403)
                state["loaded"] = True
                return self._send({"status": "loaded"})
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
    AS.set_secret(KEY, "sk-local-test")  # as the panel stores it (secrets.json → environment)
    tid = AS.save_template(None, {"label": "Tutto locale", "default": "local"})
    yield SimpleNamespace(url=url, seen=seen, tid=tid, state=state)
    srv.shutdown()
    AS.save_local_models([])  # drops the server's key too
    for t in list(AS.load_prefs().get("model_templates") or {}):
        AS.delete_template(t)
    AS.set_model_profile(C.PROD)


def test_endpoint_settings_are_validated():
    for bad in ({"name": "anthropic", "base_url": "http://x:1/v1"}, {"name": "ok", "base_url": "file:///etc"},
                {"name": "Bad Name", "base_url": "http://x:1/v1"}, {"name": "ok", "kind": "grpc", "base_url": "http://x"}):
        with pytest.raises(ValueError):
            AS.save_local_models([bad])
    with pytest.raises(ValueError, match="stesso nome"):
        AS.save_local_models([{"name": "a1", "base_url": "http://x:1"}, {"name": "a1", "base_url": "http://y:1"}])
    with pytest.raises(ValueError, match="stesso nome"):  # same secret name
        AS.save_local_models([{"name": "a-b", "base_url": "http://x:1"}, {"name": "a_b", "base_url": "http://y:1"}])
    out = AS.save_local_models([{"name": "gpu", "base_url": "http://192.168.1.20:8888/v1/", "model": "m",
                                 "context": 8192, "output": 99999, "concurrency": 50}])
    assert out[0]["base_url"] == "http://192.168.1.20:8888/v1" and out[0]["output"] == 4096  # half the context
    assert out[0]["concurrency"] == 16
    AS.save_local_models([])


def test_each_server_has_its_own_key_kept_across_renames():
    AS.save_local_models([{"name": "gpu", "base_url": "http://x:1/v1"}, {"name": "cpu", "base_url": "http://y:1/v1"}])
    AS.set_secret(C.endpoint_key_name("gpu"), "sk-gpu-1234567890")
    assert C.endpoint_key("gpu") == "sk-gpu-1234567890" and C.endpoint_key("cpu") == ""
    with pytest.raises(ValueError):  # only configured servers have a key slot
        AS.set_secret(C.endpoint_key_name("nope"), "x")
    rows = {k["name"]: k for k in AS.key_status() if k.get("server")}
    assert rows[C.endpoint_key_name("gpu")]["set"] and rows[C.endpoint_key_name("gpu")]["hint"] == "••••7890"
    assert not rows[C.endpoint_key_name("cpu")]["set"]
    AS.save_local_models([{"name": "gpu-3080", "was": "gpu", "base_url": "http://x:1/v1"}])  # renamed, cpu removed
    assert C.endpoint_key("gpu-3080") == "sk-gpu-1234567890" and C.endpoint_key("gpu") == ""
    assert set(AS.load_secrets()) == {C.endpoint_key_name("gpu-3080")}
    AS.save_local_models([])
    assert AS.load_secrets() == {}


def test_templates_set_every_role_and_never_fall_back_to_paid_models(local):
    assert C.role_config("builder")["model"] == "anthropic/claude-haiku-5-5"  # Produzione: as written
    AS.set_model_profile(local.tid)
    for role in ("planner", "builder", "reviewer_security", "summarizer"):
        rc = C.role_config(role)
        assert rc["model"] == "local/qwen3-14b" and rc["fallback"] == [] and rc["params"] == {}
        assert not rc.get("escalate") and not rc.get("light")
    # a template that sets some roles in full and leaves the rest as in Produzione
    cheap = AS.save_template(None, {"label": "Economico", "roles": {"builder": {
        "model": "deepseek/deepseek-flash", "fallback": "anthropic/claude-haiku-5-5", "escalate": ["local"],
        "params": {"reasoning_effort": "low"}, "max_tokens": 3000}}})
    assert cheap == "economico"
    roles = C.template_roles(cheap)
    assert roles["builder"] == {"model": "deepseek/deepseek-flash", "fallback": ["anthropic/claude-haiku-5-5"],
                                "params": {"reasoning_effort": "low"}, "escalate": ["local/qwen3-14b"],
                                "max_tokens": 3000}
    assert roles["planner"] == C.template_roles(C.PROD)["planner"]
    token = C.RUN_PROFILE.set(C.PROD)  # a run pinned to another template than the panel's
    try:
        assert C.role_config("builder")["model"] == "anthropic/claude-haiku-5-5"
    finally:
        C.RUN_PROFILE.reset(token)
    token = C.RUN_TEMPLATE.set(AS.clean_template(C.templates()[cheap]))  # a run's own copy
    try:
        assert C.role_config("builder")["model"] == "deepseek/deepseek-flash"
    finally:
        C.RUN_TEMPLATE.reset(token)
    assert C.template_problems(local.tid) == [] and C.template_problems("nope") == ["template sconosciuto: nope"]
    bad = {"label": "x", "roles": {"builder": "gpu", "planner": "nowhere/qwen"}}
    assert len(C.template_problems(bad)) == 2
    for wrong in ({"label": ""}, {"label": "x", "roles": {"no_such_role": "a/b"}},
                  {"label": "x", "roles": {"builder": {"model": "a/b", "params": {"reasoning_effort": "huge"}}}},
                  {"label": "x", "roles": {"builder": "has space/x"}}):
        with pytest.raises(ValueError):
            AS.save_template(None, wrong)
    with pytest.raises(ValueError):
        AS.save_template(C.PROD, {"label": "x"})
    AS.delete_template(local.tid)  # the active one: Produzione takes over
    assert C.active_template() == C.PROD
    with pytest.raises(ValueError):
        AS.set_model_profile("nope")


def test_a_local_model_costs_nothing_and_respects_its_context(local, monkeypatch):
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
    AS.save_local_models([{"name": "vllm", "base_url": "http://127.0.0.1:8000/v1"}])
    monkeypatch.setenv(C.LOCAL_KEY, "sk-shared")  # .env: the key of servers without their own
    assert C.litellm_target("vllm/x")[1]["api_key"] == "sk-shared"


async def test_a_call_goes_to_the_local_server(local, monkeypatch):
    monkeypatch.setattr(L, "mock_enabled", lambda: False)
    AS.set_model_profile(local.tid)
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
    r = await AS.probe_endpoint({"name": "local", "kind": "openai", "base_url": local.url})
    assert r["ok"] and r["models"] == ["qwen3-14b", "gemma-3-12b"]
    assert [s["auth"] for s in local.seen if s["path"] == "/v1/models"] == ["Bearer sk-local-test"]
    r = await AS.probe_endpoint({"name": "local", "kind": "openai", "base_url": local.url, "api_key": "wrong"})
    assert not r["ok"] and "401" in r["message"]  # the key typed in the form, before saving it
    r = await AS.probe_endpoint({"kind": "ollama", "base_url": local.url})  # .../v1 → /api/tags
    assert r["ok"] and r["models"] == ["qwen3:14b"]
    r = await AS.probe_endpoint({"kind": "openai", "base_url": "http://127.0.0.1:9/v1"})
    assert not r["ok"] and "non raggiungibile" in r["message"]
    assert (await AS.verify(KEY))["ok"]  # Chiavi API → Verifica on a server key probes that server


def test_api_for_local_servers_and_templates(local, tmp_path, monkeypatch):
    from factory.api import app
    shutil.copy(C.CONFIG_DIR / "models.yaml", tmp_path / "models.yaml")
    monkeypatch.setattr(C, "CONFIG_DIR", tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        j = c.get("/api/models/local").json()
        assert j["items"][0]["name"] == "local" and "ollama" in j["kinds"]
        assert j["keys"]["local"] == {"set": True, "hint": "••••test", "name": KEY}
        assert c.put("/api/models/local", json={"items": [{"name": "openai", "base_url": "http://x"}]}).status_code == 400
        keys = {k["name"]: k for k in c.get("/api/settings/keys").json()}
        assert keys[KEY]["server"] == "local" and "sk-local" not in json.dumps(keys)  # never the value
        assert c.put(f"/api/settings/keys/{C.endpoint_key_name('zzz')}", json={"value": "x"}).status_code == 400
        assert c.post(f"/api/settings/keys/{KEY}/verify").json()["ok"]

        t = c.get("/api/models/templates").json()
        assert t["active"] == "prod" and [x["id"] for x in t["templates"]] == ["prod", local.tid]
        loc = t["templates"][1]
        assert not loc["problems"] and "planner" in loc["changed"] and loc["effective"]["planner"] == "local/qwen3-14b"
        assert t["servers"] == {"local": "qwen3-14b"} and "anthropic/claude-opus-5-6" in t["known_models"]
        # a copy of Produzione, then edited
        j = c.post("/api/models/templates", json={"label": "Potente", "copy_from": "prod"}).json()
        new = next(x for x in j["templates"] if x["id"] == j["created"])
        assert set(new["roles"]) == set(t["roles"]) and new["roles"]["builder"]["escalate"]
        roles = {**new["roles"], "builder": {"model": "anthropic/claude-sonnet-5-6", "params": {"reasoning_effort": "high"}}}
        j = c.put(f"/api/models/templates/{new['id']}", json={"label": "Potente", "roles": roles}).json()
        assert next(x for x in j["templates"] if x["id"] == new["id"])["effective"]["builder"] == "anthropic/claude-sonnet-5-6"
        assert c.put(f"/api/models/templates/{new['id']}", json={"label": "Potente",
                     "roles": {"builder": "bad model"}}).status_code == 400
        # Produzione writes models.yaml in place: comments and the other roles stay
        before = (tmp_path / "models.yaml").read_text()
        r = c.put("/api/models/templates/prod", json={"roles": {"builder": {
            "model": "anthropic/claude-sonnet-5-6", "fallback": [], "params": {"reasoning_effort": "high"}}}})
        assert r.status_code == 200
        after = (tmp_path / "models.yaml").read_text()
        assert yaml.safe_load(after)["roles"]["builder"] == {"model": "anthropic/claude-sonnet-5-6",
                                                             "params": {"reasoning_effort": "high"}}
        assert after.count("#") == before.count("#")
        assert c.put("/api/models/profile", json={"name": local.tid}).json()["active"] == local.tid
        st = c.get("/api/state").json()
        assert st["model_profile"] == local.tid and st["model_profile_label"] == "Tutto locale"
        assert c.put("/api/models/profile", json={"name": "zzz"}).status_code == 400
        assert c.delete("/api/models/templates/prod").status_code == 400
        assert c.delete(f"/api/models/templates/{new['id']}").status_code == 200
        assert c.post("/api/models/local/test", json={"name": "local", "kind": "openai", "base_url": local.url}).json()["ok"]


async def test_a_run_keeps_the_template_it_started_with(local, sample_repo):
    from tests.test_pipelines import run_pipeline
    AS.set_model_profile(local.tid)
    db, rid, run = await run_pipeline("code-review", sample_repo, {})
    limits = run["limits"] if isinstance(run["limits"], dict) else json.loads(run["limits"])
    assert run["status"] == "done" and limits["model_profile"] == local.tid
    assert limits["model_template"]["default"]["model"] == "local"  # its own copy
    models = {r[0] for r in db.execute("SELECT model FROM usage WHERE run_id=?", (rid,)).fetchall()}
    assert models == {"mock:local/qwen3-14b"}
    # an explicit template for one run
    db, rid, run = await run_pipeline("code-review", sample_repo, {}, limits={"model_profile": "prod"},
                                      pid=run["project_id"])
    models = {r[0] for r in db.execute("SELECT model FROM usage WHERE run_id=?", (rid,)).fetchall()}
    assert models and not any("local/" in m for m in models)


async def test_a_template_whose_server_is_missing_is_refused_before_the_run(local, sample_repo, monkeypatch):
    import factory.runner as R
    from tests.test_pipelines import make_runner
    monkeypatch.setattr(R, "mock_enabled", lambda: False)
    AS.save_local_models([])
    db, bus, runner = make_runner()
    db.add_project("p-missing", "sample", str(sample_repo), {})
    with pytest.raises(ValueError, match="non è un server locale"):
        await runner.start("p-missing", "code-review", {}, {"model_profile": local.tid})
    with pytest.raises(ValueError, match="sconosciuto"):
        await runner.start("p-missing", "code-review", {}, {"model_profile": "nope"}, simulate=True)


def test_the_shared_key_of_an_older_panel_moves_to_each_server():
    AS.save_local_models([{"name": "gpu", "base_url": "http://x:1/v1"}])
    path = C.DATA_DIR / "secrets.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**data, C.LOCAL_KEY: "sk-shared-123456"}))
    AS.apply_secrets()
    assert C.endpoint_key("gpu") == "sk-shared-123456"
    assert C.LOCAL_KEY not in json.loads(path.read_text())
    AS.save_local_models([])


def test_server_fields_are_checked_and_tools_on_the_server_stay_off():
    base = {"name": "studio", "kind": "unsloth", "base_url": "http://x:8888/v1", "model": "qwen"}
    for bad in ({"extra_body": {"enable_tools": True}}, {"extra_body": {"bypass_permissions": True}},
                {"extra_body": {"enabled_tools": ["terminal"]}}, {"extra_body": {"model": "x"}},
                {"extra_body": "{not json"}, {"extra_body": [1]}, {"load": {"trust_remote_code": True}},
                {"load": {"hf_token": "x"}}, {"effort_default": "huge"}):
        with pytest.raises(ValueError):
            AS.save_local_models([{**base, **bad}])
    out = AS.save_local_models([{**base, "extra_body": '{"preserve_thinking": false}', "effort_default": "low",
                                 "effort_levels": ["low", "high", "bogus"], "web_search": True,
                                 "load": {"cache_ram": 1024, "ctx_checkpoints": 4, "reasoning_budget": 4096}}])[0]
    assert out["extra_body"] == {"preserve_thinking": False} and out["effort_levels"] == ["low", "high"]
    assert out["send_effort"] and out["web_search"] and out["load"]["cache_ram"] == 1024
    ep = C.endpoints()["studio"]
    assert C.endpoint_body(ep) == {"preserve_thinking": False, "reasoning_effort": "low", "enable_tools": False,
                                   "mcp_enabled": False}
    assert C.endpoint_body(ep, "medium")["reasoning_effort"] == "low"  # nearest supported, the lower on a tie
    assert C.endpoint_body(ep, "max")["reasoning_effort"] == "high"
    web = C.endpoint_body(ep, web=True)
    assert web["enable_tools"] is True and web["enabled_tools"] == ["web_search"]
    plain = AS.save_local_models([{"name": "llama", "base_url": "http://x:1/v1", "effort_default": "low"}])[0]
    assert not plain["send_effort"] and "web_search" not in plain  # an OpenAI-compatible server: no effort field
    assert C.endpoint_body(C.endpoints()["llama"], "high") == {}
    AS.save_local_models([])


async def test_studio_fields_reach_the_server_and_the_probe_reads_its_models(local, monkeypatch):
    monkeypatch.setattr(L, "mock_enabled", lambda: False)
    AS.save_local_models([{"name": "local", "kind": "unsloth", "base_url": local.url, "model": "qwen3-14b",
                           "context": 32768, "output": 8192, "extra_body": {"preserve_thinking": False},
                           "effort_default": "low", "effort_levels": ["low", "high", "xhigh"]}])
    AS.set_secret(KEY, "sk-local-test")
    r = await AS.probe_endpoint({"name": "local", "kind": "unsloth", "base_url": local.url})
    assert r["details"]["qwen3-14b"] == {"loaded": True, "context": 32768, "effort_levels": ["low", "high", "xhigh"]}
    assert "caricato: qwen3-14b" in r["message"]
    AS.set_model_profile(local.tid)
    ctx = SimpleNamespace(
        run_id="r", project_id=None, limits={},
        budget=SimpleNamespace(gate=lambda est: _noop(), record=lambda c: None, spent=0.0),
        db=SimpleNamespace(add_usage=lambda *a: None, add_run_usage=lambda *a: None, add_step_usage=lambda *a: None),
        bus=SimpleNamespace(publish=lambda *a, **k: None))
    await L.LLM(ctx).call("summarizer", [{"role": "user", "content": "ciao"}], step_id="s")
    body = [s for s in local.seen if s["path"] == "/v1/chat/completions"][-1]["body"]
    assert body["preserve_thinking"] is False and body["reasoning_effort"] == "low"
    assert body["enable_tools"] is False and "enabled_tools" not in body
    sent = {}
    import litellm
    real = litellm.acompletion

    async def spy(**kw):
        sent.update(kw)
        return await real(**kw)
    monkeypatch.setattr(litellm, "acompletion", spy)
    await L.LLM(ctx).call("summarizer", [{"role": "user", "content": "ciao"}], step_id="s")
    assert sent["num_retries"] == 0  # a timed-out local server is still busy: no copy queued behind it


async def _noop():
    return None


async def test_a_run_checks_that_the_model_is_loaded_and_loads_it_when_allowed(local):
    from factory import localsrv
    logs: list[str] = []
    srv = {"name": "local", "kind": "unsloth", "base_url": local.url, "model": "qwen3-14b",
           "load": {"cache_ram": 1024, "ctx_checkpoints": 4}}
    AS.save_local_models([srv])
    AS.set_secret(KEY, "sk-local-test")
    assert localsrv.servers_in(local.tid) == {"local": {"qwen3-14b"}}
    await localsrv.ensure_loaded(local.tid, logs.append)  # loaded: nothing to do
    local.state["loaded"] = False
    with pytest.raises(RuntimeError, match="non è caricato"):
        await localsrv.ensure_loaded(local.tid, logs.append)
    AS.save_local_models([{**srv, "auto_load": True}])
    AS.set_secret(KEY, "sk-inference-only")
    with pytest.raises(RuntimeError, match="solo per l'inferenza"):
        await localsrv.ensure_loaded(local.tid, logs.append)
    AS.set_secret(KEY, "sk-local-test")
    await localsrv.ensure_loaded(local.tid, logs.append)
    load = [s for s in local.seen if s["path"] == "/api/inference/load"][-1]["body"]
    assert load == {"cache_ram": 1024, "ctx_checkpoints": 4, "model_path": "qwen3-14b"}
    assert local.state["loaded"] and any("caricato" in m for m in logs)


async def test_web_questions_go_to_the_studio_web_search_only_with_open_web_access(local, monkeypatch):
    from factory import webserver as W
    monkeypatch.setattr(C, "mock_enabled", lambda: False)
    AS.save_local_models([{"name": "local", "kind": "unsloth", "base_url": local.url, "model": "qwen3-14b",
                           "web_search": True}])
    AS.set_model_profile(local.tid)
    ctx = SimpleNamespace(
        run_id="r", project_id=None, limits={}, web_used={},
        project={"settings": {"web_access": "docs"}},
        budget=SimpleNamespace(spent=0.0),
        db=SimpleNamespace(add_usage=lambda *a: None, add_run_usage=lambda *a: None, add_step_usage=lambda *a: None),
        bus=SimpleNamespace(publish=lambda *a, **k: None))
    assert "open" in await W.ask(ctx, "ultima versione di httpx?")
    ctx.project = {"settings": {"web_access": "open"}}
    out = await W.ask(ctx, "ultima versione di httpx?")
    assert out.startswith("[web content") and "ciao dal modello locale" in out
    body = [s for s in local.seen if s["path"] == "/v1/chat/completions"][-1]["body"]
    assert body["enable_tools"] is True and body["enabled_tools"] == ["web_search"] and body["mcp_enabled"] is False


def test_a_small_context_leaves_room_for_the_system_prompt_and_the_reply(local):
    from factory.pipeline import FIT_CHARS_PER_TOKEN, prompt_budget
    ctx = SimpleNamespace(tctx=lambda scope: {})
    step = {"role": "planner", "max_tokens": 16000}
    cloud = prompt_budget(step, ctx, reserve_chars=40000)  # Produzione: a 1M context, the usual budget
    AS.save_local_models([{"name": "local", "base_url": local.url, "model": "qwen3-14b", "context": 32768,
                           "output": 8192}])
    AS.set_model_profile(local.tid)
    for reserve in (0, 20000, 40000):  # e.g. a system prompt with a long skill
        budget = prompt_budget(step, ctx, reserve_chars=reserve)
        assert budget < cloud
        assert (budget + reserve) / FIT_CHARS_PER_TOKEN + 8192 <= 32768  # what the LLM layer will check
    assert prompt_budget(step, ctx) == 16384 * FIT_CHARS_PER_TOKEN  # nothing reserved: half the context


class _Stream:
    """A streamed answer: the chunks, or a stall after the first one."""
    def __init__(self, resp, stall=False):
        self.resp, self.stall, self.sent = resp, stall, 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        import asyncio
        if self.sent and self.stall:
            await asyncio.sleep(30)
        if self.sent:
            raise StopAsyncIteration
        self.sent += 1
        return self.resp


def _answer(text):
    msg = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                           usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2, prompt_tokens_details=None))


async def test_a_stalled_call_goes_to_the_fallback_and_a_rate_limit_is_retried(monkeypatch):
    import litellm
    calls: list[str] = []
    plan = {"deepseek/deepseek-v4-pro": ["stall"],
            "anthropic/claude-haiku-5-5": [litellm.RateLimitError("slow down", model="m", llm_provider="anthropic"), "ok"]}

    async def fake(model, **kw):
        assert kw.get("stream")
        key = next(k for k in plan if k.split("/", 1)[1] in model)
        calls.append(key)
        nxt = plan[key].pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _Stream(_answer("fatto"), stall=nxt == "stall")

    async def nosleep(_s):
        return None
    monkeypatch.setattr(litellm, "acompletion", fake)
    monkeypatch.setattr(litellm, "stream_chunk_builder", lambda chunks, messages=None: chunks[-1])
    monkeypatch.setattr(L, "IDLE_S", 0.2)
    real_sleep = L.asyncio.sleep
    monkeypatch.setattr(L.asyncio, "sleep", lambda s: nosleep(s) if s >= 1 and s < 10 else real_sleep(s))
    ctx = SimpleNamespace(run_id="r", bus=SimpleNamespace(publish=lambda *a, **k: None))
    llm = L.LLM.__new__(L.LLM)
    llm.ctx, llm._warned_price = ctx, set()
    res = await llm._real_call("critic", ["deepseek/deepseek-v4-pro", "anthropic/claude-haiku-5-5"],
                               [{"role": "user", "content": "x"}], None, 1000, {}, "s")
    assert res.text == "fatto"
    assert calls == ["deepseek/deepseek-v4-pro", "anthropic/claude-haiku-5-5", "anthropic/claude-haiku-5-5"]
