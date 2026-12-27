"""How an overseer turn runs: the Claude Agent SDK with Claude Code's own prompt and tools (RealEngine), or a
scripted stand-in for mock mode and tests (MockEngine).

The real engine resumes the conversation's SDK session, so each message continues the same agent. Its file
tools stay in the conversation's directories (a PreToolUse hook), its Bash commands are rewritten to run in
the dev box, and the factory's tools come from an in-process MCP server. The SDK's own budget stop is what the
conversation has left; the cost it reports is recorded in the usage table.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, Callable

from ..config import PROMPTS_DIR, ROOT, SKILLS_DIR, role_config
from . import store
from .tools import ToolBox

SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|WEBHOOK|CREDENTIAL", re.I)
FILE_TOOLS = {"Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "NotebookEdit", "NotebookRead", "LS"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
PATH_KEYS = ("file_path", "path", "notebook_path")
# Claude Code tools that do not fit a turn of the overseer: waking up later, background watchers, the CLI's own
# question dialog (questions go through ask_user cards), worktrees and plan mode of the CLI.
DISALLOWED = ["ScheduleWakeup", "CronCreate", "CronDelete", "CronList", "RemoteTrigger", "Monitor",
              "PushNotification", "AskUserQuestion", "EnterWorktree", "ExitWorktree", "EnterPlanMode",
              "ExitPlanMode", "SendMessage", "TaskStop", "KillShell"]
Emit = Callable[[str, dict[str, Any]], None]


def plugin_dirs() -> list[Path]:
    """Claude Code plugins the overseer loads: the factory's workflows and the vendored ones."""
    out = []
    for p in [SKILLS_DIR / "overseer", *sorted((SKILLS_DIR / "vendor").glob("*"))]:
        if (p / ".claude-plugin" / "plugin.json").is_file():
            out.append(p)
    return out


def check_path(tool: str, args: dict[str, Any], write_roots: list[Path], read_roots: list[Path]) -> str | None:
    """Why a file tool call is refused, or None: writes stay in the conversation's directories, reads may also
    go to the read roots; never the factory's data (keys, database) or git internals."""
    for k in PATH_KEYS:
        v = args.get(k)
        if not v:
            continue
        full = Path(str(v)).expanduser()
        if not full.is_absolute():
            continue  # relative to the session's cwd, which is a write root
        full = full.resolve()
        inside_w = any(full.is_relative_to(r.resolve()) for r in write_roots)
        inside_r = inside_w or any(full.is_relative_to(r.resolve()) for r in read_roots)
        if ".git" in full.parts and not str(full).endswith(".gitignore"):
            if tool in WRITE_TOOLS:
                return f"{v}: git internals are not editable (use git commands)"
        if tool in WRITE_TOOLS and not inside_w:
            return f"{v}: outside the conversation's workspace"
        if not inside_r:
            return f"{v}: outside the directories this conversation can read"
    return None


def _env(cfg_dir: Path) -> dict[str, str]:
    env = {k: "" for k in os.environ if SECRET_ENV.search(k) and k != "ANTHROPIC_API_KEY"}
    env.update(CLAUDE_CONFIG_DIR=str(cfg_dir), CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_TELEMETRY="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1", DISABLE_ERROR_REPORTING="1",
               CLAUDE_AGENT_SDK_CLIENT_APP="aiFactory", BASH_DEFAULT_TIMEOUT_MS="600000",
               BASH_MAX_TIMEOUT_MS="1800000",
               # a turn ends when the agent stops: nothing may wait in the background or wake it later
               CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1", CLAUDE_CODE_DISABLE_CRON="1",
               # TodoWrite (one list, rewritten whole) is the plan the panel shows beside the chat
               CLAUDE_CODE_ENABLE_TASKS="0", CLAUDE_CODE_ENABLE_TODO_TOOLS="1")
    return env


def system_text(conv: dict[str, Any], tb: ToolBox) -> str:
    from ..templating import render_file
    proj = tb.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
    return render_file("overseer/system.md", {
        "conv": conv, "project": proj, "scratch": str(store.cdir(conv["id"]) / "scratch"),
        "workdir": tb.workdir(), "autonomy": conv.get("autonomy") or "guided",
        "projects": [{"id": p["id"], "name": p["name"]} for p in tb.svc.db.list_projects()][:40],
    })


def _model(role: str) -> tuple[str, str | None]:
    """The role's model under the active template; the SDK speaks only to Anthropic, so a template that sets
    another provider (a local server, another API) leaves this role on its «Produzione» model."""
    from ..config import _base_role
    rc = role_config(role)
    if not str(rc.get("model", "")).startswith("anthropic/"):
        rc = _base_role(role)
    m = str(rc["model"])
    fb = next((x for x in rc.get("fallback") or [] if str(x).startswith("anthropic/")), None)
    return m.removeprefix("anthropic/"), (fb.removeprefix("anthropic/") if fb else None)


def _target(name: str, inp: dict[str, Any]) -> str:
    for k in (*PATH_KEYS, "command", "pattern", "url", "query", "description", "prompt", "skill"):
        if inp.get(k):
            return str(inp[k])[:400]
    return ""


class RealEngine:
    def __init__(self) -> None:
        self.clients: dict[str, Any] = {}

    async def run(self, conv: dict[str, Any], text: str, tb: ToolBox, emit: Emit) -> dict[str, Any]:
        from claude_agent_sdk import (AgentDefinition, AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient,
                                      HookMatcher, ResultMessage, SystemMessage, TextBlock, ToolUseBlock,
                                      create_sdk_mcp_server, tool)
        cid = conv["id"]

        def ok(t: str) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": t}], "is_error": t.startswith("error:")}

        @tool("ask_user", "Show the user a card of questions (interview, choices to confirm) and end your turn. "
              "Each question: id, question, options (short choices, the best first), recommended (one of the "
              "options), multiple (several options allowed), why (one line: what the answer changes). The user can "
              "also answer in free text or tell you to decide.",
              {"type": "object", "properties": {
                  "intro": {"type": "string"},
                  "questions": {"type": "array", "items": {"type": "object", "properties": {
                      "id": {"type": "string"}, "question": {"type": "string"},
                      "options": {"type": "array", "items": {"type": "string"}}, "recommended": {"type": "string"},
                      "multiple": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["question"]}}},
               "required": ["questions"]})
        async def ask_user(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.ask_user(str(a.get("intro") or ""), a.get("questions") or []))

        @tool("project_list", "The factory's registered projects (id, name, repository path).", {})
        async def project_list(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.project_list())

        @tool("project_create", "Create a new project for a product that does not exist yet: an empty git repository "
              "registered in the factory, opened in this conversation (workspace on its own branch, dev box ready).",
              {"name": str, "description": str})
        async def project_create(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.project_create(str(a.get("name") or "Progetto"), str(a.get("description") or "")))

        @tool("project_open", "Open a registered project in this conversation: a git worktree on a new branch "
              "factory/ov-<id> from base_branch (default: the current branch), and the dev box with it mounted.",
              {"type": "object", "properties": {"project_id": {"type": "string"},
                                                "base_branch": {"type": "string"}}, "required": ["project_id"]})
        async def project_open(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.project_open(str(a["project_id"]), a.get("base_branch") or None))

        @tool("demo", "Start the app in the dev box and publish it for the user: `command` runs detached from the "
              "workspace with PORT and HOST=0.0.0.0 set (the server must listen on 0.0.0.0:`port`), the tool waits "
              "until it answers and returns the URL the user opens. Without `command`, publishes a server already "
              "running on `port`. Log: /tmp/aifactory-demo-<port>.log in the box.",
              {"type": "object", "properties": {"port": {"type": "integer"}, "command": {"type": "string"},
                                                "path": {"type": "string"}}, "required": ["port"]})
        async def demo(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.demo(int(a.get("port") or 3000), str(a.get("command") or ""), str(a.get("path") or "/")))

        @tool("demo_stop", "Stop publishing the demo.", {})
        async def demo_stop(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.demo_stop())

        @tool("screenshot", "Look at a page of the running demo in a real browser (Chromium): returns the image, the "
              "HTTP status, the title and the page's JavaScript errors. path: e.g. /login; width/height: viewport "
              "(375x812 for a phone); full_page: the whole page.",
              {"type": "object", "properties": {"path": {"type": "string"}, "width": {"type": "integer"},
                                                "height": {"type": "integer"}, "full_page": {"type": "boolean"}}})
        async def screenshot(a: dict[str, Any]) -> dict[str, Any]:
            content = await tb.screenshot(str(a.get("path") or "/"), int(a.get("width") or 1366),
                                          int(a.get("height") or 860), bool(a.get("full_page")))
            return {"content": content, "is_error": content[0].get("text", "").startswith("error:")}

        @tool("set_autonomy", "Record how much the user delegates: guided (ask before choices that change the "
              "result) or delegated (decide, record decisions, ask only when blocked).", {"mode": str, "note": str})
        async def set_autonomy(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.set_autonomy(str(a.get("mode") or ""), str(a.get("note") or "")))

        @tool("budget", "Money spent by this conversation, its budget, and today's spend of the whole factory.", {})
        async def budget(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.budget())

        @tool("deliver", "Hand the finished work to the user: a card with the summary (Markdown, Italian: what was "
              "built, how to use it, decisions taken), the checks run with their result, and the open points. The "
              "branch and the demo link are added by the factory.",
              {"type": "object", "properties": {"summary": {"type": "string"},
                                                "checks": {"type": "array", "items": {"type": "string"}},
                                                "open_points": {"type": "array", "items": {"type": "string"}}},
               "required": ["summary"]})
        async def deliver(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.deliver(str(a.get("summary") or ""), a.get("checks") or [], a.get("open_points") or []))

        tools = [ask_user, project_list, project_create, project_open, demo, demo_stop, screenshot, set_autonomy,
                 budget, deliver]
        server = create_sdk_mcp_server("factory", tools=tools)

        async def pre_tool(inp: Any, tool_use_id: str | None, context: Any) -> dict[str, Any]:
            name = inp.get("tool_name", "")
            args = dict(inp.get("tool_input") or {})
            if name == "Bash":
                err = await tb.ensure_box()
                if err:
                    return _deny(f"the dev box is not available: {err}")
                args["command"] = tb.box.wrap(str(args.get("command") or ""), tb.workdir())
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                               "updatedInput": args}}
            if name in FILE_TOOLS:
                c = tb.conv()
                writes = [store.cdir(cid) / "scratch"] + ([Path(c["workspace"])] if c.get("workspace") else [])
                reads = [SKILLS_DIR, PROMPTS_DIR.parent / "docs", store.cdir(cid) / "shots",
                         *[Path(p["path"]) for p in tb.svc.db.list_projects()]]
                why = check_path(name, args, writes, reads)
                if why:
                    return _deny(why)
            return {}

        role_models = {r: _model(r) for r in ("overseer", "overseer_worker", "overseer_reviewer", "overseer_explorer")}
        model, fallback = role_models["overseer"]
        agents = {
            "goldfish": AgentDefinition(
                description="Fresh-eyes reviewer with no memory of this conversation. Give it only what a reviewer "
                            "needs (the request in one paragraph, paths of the spec and the code, the demo URL "
                            "path list) and ask for findings by severity. Use it before delivering.",
                prompt=(PROMPTS_DIR / "overseer" / "goldfish.md").read_text(encoding="utf-8"),
                model=role_models["overseer_reviewer"][0], mcpServers=["factory"]),
            "worker": AgentDefinition(
                description="Implements one self-contained part of a plan (a module, a page, a set of tests) when "
                            "the parts are independent and can be built in parallel. Give it the exact scope, the "
                            "files it owns, the conventions and how to check its work.",
                prompt=(PROMPTS_DIR / "overseer" / "worker.md").read_text(encoding="utf-8"),
                model=role_models["overseer_worker"][0]),
            "explorer": AgentDefinition(
                description="Fast reader for large code bases or documents: finds where things are and summarises.",
                prompt="You read code and documents quickly and report precisely where things are, with paths and "
                       "line numbers. You never edit files.",
                model=role_models["overseer_explorer"][0], tools=["Read", "Glob", "Grep", "Bash"]),
        }
        cfg_dir = store.cdir(cid) / "claude"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        left = max(0.05, float(conv.get("turn_cap") or (float(conv.get("max_usd") or 10) - float(conv.get("spent") or 0))))
        opts = ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": system_text(conv, tb)},
            model=model, fallback_model=fallback, cwd=tb.workdir(), permission_mode="bypassPermissions",
            disallowed_tools=DISALLOWED,
            setting_sources=[], plugins=[{"type": "local", "path": str(p)} for p in plugin_dirs()],
            agents=agents, mcp_servers={"factory": server}, resume=conv.get("sdk_session") or None,
            max_turns=600, max_budget_usd=round(left, 3), env=_env(cfg_dir), effort="high",
            settings=json.dumps({"autoMemoryEnabled": False}),
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool])]},
            add_dirs=[str(store.cdir(cid) / "scratch")], stderr=lambda line: None)
        result: Any = None
        stats = TurnStats()
        async with ClaudeSDKClient(options=opts) as client:
            self.clients[cid] = client
            try:
                await client.query(text)
                seen = False
                async for m in client.receive_messages():
                    if isinstance(m, AssistantMessage):
                        seen = True
                        stats.message(getattr(m, "parent_tool_use_id", None), getattr(m, "model", None), m.content)
                    if isinstance(m, ResultMessage) and not seen and stale(m):
                        continue  # a resumed session first replays the previous turn's result: not this turn's end
                    result = self._handle(m, emit, result, AssistantMessage, TextBlock, ToolUseBlock, SystemMessage,
                                          ResultMessage)
                    if isinstance(m, ResultMessage):
                        break
            finally:
                self.clients.pop(cid, None)
        if result is None:
            raise RuntimeError("the agent ended without a result")
        u = getattr(result, "usage", None) or {}
        return {"cost": float(getattr(result, "total_cost_usd", 0) or 0), "session_id": result.session_id,
                "subtype": getattr(result, "subtype", ""), "is_error": bool(getattr(result, "is_error", False)),
                "turns": getattr(result, "num_turns", None), "model": model,
                "tokens_in": int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0),
                "tokens_out": int(u.get("output_tokens") or 0), "cached_in": int(u.get("cache_read_input_tokens") or 0),
                "result": str(getattr(result, "result", "") or ""),
                "duration_ms": int(getattr(result, "duration_ms", 0) or 0),
                "stats": stats.finish(getattr(result, "model_usage", None))}

    async def interrupt(self, cid: str) -> bool:
        """Ask the running turn to stop: the SDK then ends it with a result (and its cost)."""
        c = self.clients.get(cid)
        if not c:
            return False
        await c.interrupt()
        return True

    @staticmethod
    def _handle(m: Any, emit: Emit, result: Any, AssistantMessage: Any, TextBlock: Any, ToolUseBlock: Any,
                SystemMessage: Any, ResultMessage: Any) -> Any:
        if isinstance(m, AssistantMessage):
            sub = bool(getattr(m, "parent_tool_use_id", None))
            for b in m.content:
                if isinstance(b, TextBlock) and b.text.strip() and not sub:
                    emit("text", {"text": b.text})
                elif isinstance(b, ToolUseBlock) and b.name != "ToolSearch":  # loading tool schemas: noise
                    inp = b.input if isinstance(b.input, dict) else {}
                    emit("tool", {"name": b.name.removeprefix("mcp__factory__"), "target": _target(b.name, inp),
                                  "sub": sub})
                    if b.name == "TodoWrite" and not sub:
                        emit("todos", {"todos": inp.get("todos") or []})
        elif isinstance(m, SystemMessage) and getattr(m, "subtype", "") == "init":
            sid = (getattr(m, "data", None) or {}).get("session_id")
            if sid:
                emit("session", {"session_id": sid})
        elif isinstance(m, ResultMessage):
            result = m
        return result


AGENT_TOOLS = ("Agent", "Task")


class TurnStats:
    """What one turn did, for the record the user reads afterwards: tool calls of the overseer, every subagent
    it started (type, task, model, its tool calls), the models used with their cost."""

    def __init__(self) -> None:
        self.tools: dict[str, int] = {}
        self.agents: dict[str, dict[str, Any]] = {}
        self.models: dict[str, dict[str, float]] = {}
        self.skills: list[str] = []

    def message(self, parent: str | None, model: str | None, blocks: list[Any]) -> None:
        owner = self.agents.get(parent or "")
        if owner is not None and model and not owner.get("model"):
            owner["model"] = model
        for b in blocks:
            name, inp, bid = getattr(b, "name", None), getattr(b, "input", None), getattr(b, "id", "")
            if not name:
                continue
            name = name.removeprefix("mcp__factory__")
            if name == "ToolSearch":
                continue
            inp = inp if isinstance(inp, dict) else {}
            if owner is not None:
                owner["tools"] = owner.get("tools", 0) + 1
            else:
                self.tools[name] = self.tools.get(name, 0) + 1
            if name in AGENT_TOOLS:
                self.agents[bid] = {"type": str(inp.get("subagent_type") or "general-purpose"),
                                    "task": str(inp.get("description") or "")[:200], "model": "", "tools": 0,
                                    "parent": parent or ""}
            if name == "Skill" and inp.get("skill"):
                self.skills.append(str(inp["skill"]))

    def finish(self, model_usage: dict[str, Any] | None) -> dict[str, Any]:
        for m, u in (model_usage or {}).items():
            u = u if isinstance(u, dict) else {}
            self.models[m] = {"cost": round(float(u.get("costUSD") or u.get("cost_usd") or 0), 5),
                              "tokens_in": int(u.get("inputTokens") or 0) + int(u.get("cacheReadInputTokens") or 0)
                              + int(u.get("cacheCreationInputTokens") or 0),
                              "tokens_out": int(u.get("outputTokens") or 0)}
        return {"tools": self.tools, "agents": list(self.agents.values()), "models": self.models,
                "skills": self.skills}


def stale(result: Any) -> bool:
    """A successful result with no tokens at all: replayed from the transcript, not produced by this turn."""
    u = getattr(result, "usage", None) or {}
    used = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                             "cache_creation_input_tokens"))
    return getattr(result, "subtype", "") == "success" and used == 0


def _deny(why: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": why}}


class MockEngine:
    """Offline stand-in: interviews once, then delivers. Exercises the cards and the delivery without cost."""

    async def run(self, conv: dict[str, Any], text: str, tb: ToolBox, emit: Emit) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        asked = any(i.get("kind") == "card" for i in conv.get("items") or [])
        if not asked:
            emit("text", {"text": "(simulazione) Prima di iniziare mi servono alcuni dettagli."})
            emit("tool", {"name": "ask_user", "target": "intervista", "sub": False})
            tb.ask_user("Intervista (simulazione)", [
                {"id": "users", "question": "Chi userà il prodotto?", "options": ["Solo lo staff", "Staff e clienti"],
                 "recommended": "Solo lo staff"},
                {"id": "scope", "question": "Cosa serve nella prima versione?", "options": ["Agenda", "Anagrafica",
                                                                                           "Fatture"], "multiple": True}])
        else:
            emit("text", {"text": f"(simulazione) Ricevuto: {text[:200]}"})
            emit("tool", {"name": "deliver", "target": "consegna", "sub": False})
            tb.deliver("(simulazione) Nessun lavoro reale: il motore simulato non scrive codice.",
                       ["simulazione"], [])
        return {"cost": 0.0, "session_id": conv.get("sdk_session") or f"mock-{conv['id']}", "subtype": "success",
                "is_error": False, "turns": 1, "model": "mock", "tokens_in": 0, "tokens_out": 0, "cached_in": 0,
                "result": ""}


def engine_for(mock: bool) -> Any:
    return MockEngine() if mock else RealEngine()
