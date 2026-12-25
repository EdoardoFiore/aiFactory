"""Direct changes: the Claude Agent SDK engine inside the factory's rules, server-side web, warm sandbox."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import config as C
from factory import sdk_agent as SA
from factory import webserver as WS


def test_guard_keeps_tools_in_the_worktree(tmp_path):
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    protect = [".github/**", "*.pem"]
    assert SA.guard(ws, protect, "Read", {"file_path": "src/a.py"}) is None
    assert SA.guard(ws, protect, "Read", {"file_path": str(ws / "src" / "a.py")}) is None
    assert "outside" in SA.guard(ws, protect, "Read", {"file_path": "/etc/passwd"})
    assert "outside" in SA.guard(ws, protect, "Read", {"file_path": "../../x"})
    assert "git internals" in SA.guard(ws, protect, "Edit", {"file_path": ".git/config"})
    assert "write-protected" in SA.guard(ws, protect, "Write", {"file_path": ".github/workflows/ci.yml"})
    assert SA.guard(ws, protect, "Read", {"file_path": ".github/workflows/ci.yml"}) is None
    assert "relative" in SA.guard(ws, protect, "Glob", {"pattern": "/Users/**"})
    assert "outside" in SA.guard(ws, protect, "Grep", {"pattern": "x", "path": "/"})


def test_env_blanks_every_secret_but_the_model_key(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_x")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    env = SA._env(tmp_path)
    assert env["GITHUB_TOKEN"] == "" and env["OPENAI_API_KEY"] == ""
    assert "ANTHROPIC_API_KEY" not in env  # inherited by the CLI, which needs it
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path) and env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"


def test_web_settings_per_project():
    assert WS.settings_for({"settings": {"web_access": "off"}})["mode"] == "off"
    docs = WS.settings_for({"settings": {"web_access": "docs", "web_domains": "example.dev"}})
    assert "pypi.org" in docs["allowed"] and "example.dev" in docs["allowed"]
    tools = WS.tools_for(docs, 2, 3)
    assert {t["name"] for t in tools} == {"web_search", "web_fetch"}
    assert all("allowed_domains" in t for t in tools) and tools[0]["max_uses"] == 2
    op = WS.settings_for({"settings": {"web_access": "open", "web_blocked": "evil.test"}})
    assert all(t.get("blocked_domains") == ["evil.test"] for t in WS.tools_for(op, 1, 1))
    assert WS.settings_for(None)["mode"] == "docs"  # limits.yaml default


def test_project_web_settings_are_validated():
    from factory import projects as P
    assert P.clean_settings({"web_access": "open", "web_blocked": "A.example, b.example"})["web_blocked"] == \
        "a.example\nb.example"
    with pytest.raises(ValueError):
        P.clean_settings({"web_access": "everything"})
    with pytest.raises(ValueError):
        P.clean_settings({"web_domains": "http://x/y"})


class _Budget:
    def __init__(self):
        self.max_usd, self.spent, self.gated = 0.5, 0.1, []

    async def gate(self, est):
        self.gated.append(est)

    def record(self, cost):
        self.spent += cost


def _ctx(tmp_path, db=None):
    from factory.db import DB
    events = []
    bus = SimpleNamespace(publish=lambda *a, **k: events.append((a, k)))
    import secrets
    db = db or DB(C.DATA_DIR / f"quick-unit-{secrets.token_hex(3)}.db")
    db.insert_run("rq1", None, "quick", {}, {})
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    ctx = SimpleNamespace(ws=ws, run_id="rq1", run_dir=tmp_path / "run", bus=bus, db=db, budget=_Budget(),
                          project=None, project_id=None, limits={}, web_used={"search": 0, "fetch": 0})
    ctx.run_dir.mkdir(exist_ok=True)
    return ctx, events


async def test_sdk_engine_options_and_costs(tmp_path, monkeypatch):
    import claude_agent_sdk as sdk
    ctx, events = _ctx(tmp_path)
    seen = {}

    async def fake_query(prompt, options):
        seen["options"] = options
        # the hook refuses a path outside the worktree and lets a normal edit through
        hook = options.hooks["PreToolUse"][0].hooks[0]
        seen["deny"] = await hook({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}, None, None)
        seen["bash"] = await hook({"tool_name": "Bash", "tool_input": {"command": "ls"}}, None, None)
        seen["ok"] = await hook({"tool_name": "Edit", "tool_input": {"file_path": "a.py"}}, None, None)
        yield sdk.AssistantMessage(content=[sdk.ToolUseBlock(id="t1", name="Edit", input={"file_path": "a.py"}),
                                            sdk.TextBlock(text='{"status": "done", "summary": "ok"}')],
                                   model="claude-sonnet-5-5")
        yield sdk.ResultMessage(subtype="success", duration_ms=1200, duration_api_ms=900, is_error=False,
                                num_turns=3, session_id="s", total_cost_usd=0.042,
                                usage={"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500},
                                result='{"status": "done", "summary": "ok"}')

    monkeypatch.setattr(sdk, "query", fake_query)

    class Sess:
        async def run(self, *a, **k):
            return {"code": 0, "output": "", "timed_out": False}

    out = await SA.run(ctx, role="quick", system="sys", user="do it", step_id="loop.r1.work",
                       model="anthropic/claude-sonnet-5-5", max_turns=7, web=False, session=Sess(),
                       sandboxes={}, protect=[])
    o = seen["options"]
    assert o.tools == SA.BUILTIN and "Bash" in o.disallowed_tools and "WebFetch" in o.disallowed_tools
    assert o.setting_sources == [] and o.strict_mcp_config and o.skills == []
    assert o.cwd == str(ctx.ws) and o.max_turns == 7 and o.model == "claude-sonnet-5-5"
    assert o.max_budget_usd == pytest.approx(0.4)  # what the run has left
    assert o.allowed_tools[-1] == "mcp__factory__run_command"  # no web tool when web is off
    assert seen["deny"]["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert seen["bash"]["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert seen["ok"] == {}
    assert out["files"] == ["a.py"] and json.loads(out["text"])["status"] == "done"
    assert ctx.budget.spent == pytest.approx(0.142)
    u = ctx.db.one("SELECT * FROM usage WHERE run_id='rq1' AND role='quick'")
    assert u["cost_usd"] == pytest.approx(0.042) and u["tokens_in"] == 1500 and u["cached_in"] == 500
    assert not (ctx.run_dir / "sdk").exists() or not any((ctx.run_dir / "sdk").iterdir())  # private config removed


async def test_server_web_is_simulated_in_mock(tmp_path):
    ctx, events = _ctx(tmp_path)
    ctx.limits = {"mock": True}
    out = await WS.ask(ctx, "latest version of library X?", "s")
    assert "simulated web" in out and ctx.web_used["search"] == 1
    ctx.project = {"settings": {"web_access": "off"}}
    assert (await WS.ask(ctx, "x", "s")).startswith("error: web access is off")


async def test_session_falls_back_without_docker(tmp_path):
    from factory import sandbox
    s = sandbox.Session(tmp_path, {"mode": "local"})
    r = await s.run("echo hi")
    assert r["code"] == 0 and "hi" in r["output"]
    await s.close()
