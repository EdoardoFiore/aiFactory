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

from ..config import DATA_DIR, PROMPTS_DIR, ROOT, SKILLS_DIR, role_config
from . import store
from .tasks import _cfg as _task_cfg, catalog_text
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


def _env(cfg_dir: Path, model: str | None = None) -> dict[str, str]:
    env = {k: "" for k in os.environ if SECRET_ENV.search(k) and k != "ANTHROPIC_API_KEY"}
    from ..config import context_step
    step = context_step(model) if model else None
    if step:  # compact before the long-prompt price step (the window's own buffer keeps it below)
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(step)
    env.update(CLAUDE_CONFIG_DIR=str(cfg_dir), CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_TELEMETRY="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1", DISABLE_ERROR_REPORTING="1",
               CLAUDE_AGENT_SDK_CLIENT_APP="aiFactory", BASH_DEFAULT_TIMEOUT_MS="600000",
               BASH_MAX_TIMEOUT_MS="1800000",
               # a turn ends when the agent stops: nothing may wait in the background or wake it later
               CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1", CLAUDE_CODE_DISABLE_CRON="1",
               # TodoWrite (one list, rewritten whole) is the plan the panel shows beside the chat
               CLAUDE_CODE_ENABLE_TASKS="0", CLAUDE_CODE_ENABLE_TODO_TOOLS="1",
               # task_wait and deliver block while goldfish runs work: allow long factory tool calls
               MCP_TOOL_TIMEOUT="5400000")
    if cache_ttl() == "1h":
        # the agent waits for goldfish in long tool calls (task_wait, deliver): with the 5-minute cache every wait
        # rewrites the whole context at 1.25x; the 1-hour one costs 2x on writes but a wait then reads at 0.1x
        env["ENABLE_PROMPT_CACHING_1H"] = "1"
    return env


def cache_ttl() -> str:
    """The prompt cache lifetime of the overseer's calls (limits.yaml overseer.cache_ttl): 1h or 5m."""
    from ..config import limits_config
    return "5m" if str((limits_config().get("overseer") or {}).get("cache_ttl") or "1h") == "5m" else "1h"


def wait_cap() -> float:
    """Longest single wait of a tool call, in minutes: under the cache lifetime, so the next call still reads it."""
    return 50.0 if cache_ttl() == "1h" else 90.0


def system_text(conv: dict[str, Any], tb: ToolBox) -> str:
    from ..templating import render_file
    proj = tb.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
    return render_file("overseer/system.md", {
        "conv": conv, "project": proj, "knowledge": tb.knowledge(proj), "scratch": str(store.cdir(conv["id"]) / "scratch"),
        "workdir": tb.workdir(), "autonomy": conv.get("autonomy") or "guided",
        "projects": [{"id": p["id"], "name": p["name"]} for p in tb.svc.db.list_projects()][:40],
        "tasks": catalog_text(), "limits": _task_cfg(),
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

        obj = {"type": "object"}

        @tool("task_start", "Start a goldfish task: a run of its own with a fresh context (see «Goldfish tasks» in your "
              "instructions for the catalog and the inputs of each). Returns its id at once; start independent tasks "
              "one after the other, then wait for them together with task_wait. `label`: a short name (the slice).",
              {"type": "object", "properties": {"task": {"type": "string"}, "inputs": obj, "label": {"type": "string"}},
               "required": ["task", "inputs"]})
        async def task_start(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.task_start(str(a.get("task") or ""), a.get("inputs") or {}, str(a.get("label") or "")))

        @tool("task_wait", "Wait until the given tasks end (or timeout_min passes, default 20) and return their results: "
              "status, cost, the result (JSON or Markdown), and for build tasks the merge into your branch. No ids: all "
              "running tasks of this conversation.",
              {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"}},
                                                "timeout_min": {"type": "number"}}})
        async def task_wait(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.task_wait([str(x) for x in a.get("ids") or []],
                                         min(float(a.get("timeout_min") or 20), wait_cap())))

        @tool("task_status", "The tasks of this conversation: status, cost, merge.", {})
        async def task_status(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.task_status())

        @tool("task_cancel", "Stop a running task.", {"id": str})
        async def task_cancel(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.task_cancel(str(a.get("id") or "")))

        @tool("plan_submit", "Submit the build plan for approval before any build task. The spec, glossary and plan "
              "files must be committed. A critic of another provider approves or asks for revisions (two rounds at "
              "most); then, in guided mode, the user gives the go on a card. `request`: what the user asked and every "
              "decision taken (the critic checks the plan against it); `plan`: the plan in Markdown (slices with scope, "
              "files, acceptance criteria and how each is verified, order, checks, review, demo); `slices`: [{id, "
              "title, depends: [ids], parallel}]; `estimate_usd`; `answers`: in round 2, your answer to each finding.",
              {"type": "object", "properties": {"request": {"type": "string"}, "plan": {"type": "string"},
                                                "slices": {"type": "array", "items": obj},
                                                "estimate_usd": {"type": "number"}, "answers": {"type": "string"}},
               "required": ["request", "plan", "slices"]})
        async def plan_submit(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.plan_submit(str(a.get("request") or ""), str(a.get("plan") or ""), a.get("slices") or [],
                                           float(a.get("estimate_usd") or 0), str(a.get("answers") or "")))

        @tool("checks_run", "Run the project's checks now, as the factory runs them at delivery (lint, typecheck, test, "
              "build from the project's settings, CI and manifests, plus the extra checks): on a copy of the workspace "
              "at its last commit, in the dev box. Returns each command with exit code and output tail.", {})
        async def checks_run(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.checks_run())

        @tool("environment", "The project's environment as data: backing services (databases, cache, fake SMTP or S3), "
              "test variables, seed, and the level (A Docker, B Docker + services, C needs an external system). "
              "action: show (confirmed, found in the repository or proposed from its manifests, running), up (start "
              "the services in the dev box: every command then has the app's variables; each service answers on its "
              "name), down, propose (a card: on the user's yes the environment is recorded for the project and its "
              "files, e.g. compose.yaml and .env.example, are committed on this branch). The confirmed one starts by "
              "itself for commands, demo and checks.",
              {"type": "object", "properties": {"action": {"type": "string", "enum": ["show", "up", "down", "propose"]}}})
        async def environment(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.environment(str(a.get("action") or "show")))

        @tool("deploy", "Where the product goes and proof that it installs there. action: show (the decided target, "
              "what the repository suggests, the typical targets, deploy/target.json and its problems, the last "
              "install trial), set (record the target the USER chose: target docker|web-hosting|vm|static|paas|other "
              "and why; decide it in the design, it shapes the stack), trial (the factory installs the last commit "
              "as deploy/target.json says, in a dedicated container with the environment's services and no DEMO, and "
              "checks the health URL). The `package` task writes the manifest, configuration and INSTALL.md; at "
              "delivery the trial is a gate.",
              {"type": "object", "properties": {"action": {"type": "string", "enum": ["show", "set", "trial"]},
                                                "target": {"type": "string"}, "why": {"type": "string"}}})
        async def deploy(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.deploy(str(a.get("action") or "show"), str(a.get("target") or ""), str(a.get("why") or "")))

        @tool("demo_env", "An external demo server the user declared (SSH run by the factory: you never see a key). "
              "action: list, sync (the last commit to <workdir>/app: the only way code gets there), run (one of the "
              "declared commands: install, migrate, start, stop, test, deploy, logs), exec (a free command: only on a "
              "server declared disposable in agent mode), logs, check (HTTP of its public URL + path), snapshot, "
              "restore, deploy (a card: sync and the declared deploy after the user's yes). Every call is recorded "
              "and counted. Fixes go through the workspace and a commit, then sync: the branch is the truth.",
              {"type": "object", "properties": {"action": {"type": "string"}, "env": {"type": "string"},
                                                "command": {"type": "string"}, "path": {"type": "string"}}})
        async def demo_env(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.demo_env(str(a.get("action") or "list"), str(a.get("env") or ""),
                                        str(a.get("command") or ""), str(a.get("path") or "/")))

        @tool("checks_list", "The check commands the factory will run for this project.", {})
        async def checks_list(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.checks_list())

        @tool("checks_set", "Record extra checks for the project (kept in its settings, run at every delivery): "
              "[{name, cmd, dir}], e.g. the end-to-end suite. Replaces the previous extra checks.",
              {"type": "object", "properties": {"checks": {"type": "array", "items": obj}}, "required": ["checks"]})
        async def checks_set(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.checks_set(a.get("checks") or []))

        @tool("factory_status", "The factory now: spend today and this month against the caps, the budget this "
              "conversation has left, the model template, projects (and whether they have knowledge), conversations, "
              "active runs, limits, the task names.", {})
        async def factory_status(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.factory_status())

        @tool("project_settings", "Read a project's settings (check commands, sandbox, dev box image `devbox_image`), "
              "or change them with `changes` (a dict of keys to set; secrets are never settable).",
              {"type": "object", "properties": {"project_id": {"type": "string"}, "changes": obj}})
        async def project_settings(a: dict[str, Any]) -> dict[str, Any]:
            return ok(tb.project_settings(str(a.get("project_id") or ""), a.get("changes") or None))

        @tool("project_clone", "Clone a git repository (GitHub URL or owner/repo) and register it as a project; waits "
              "for the clone and returns the project id.",
              {"type": "object", "properties": {"url": {"type": "string"}, "name": {"type": "string"},
                                                "branch": {"type": "string"}}, "required": ["url"]})
        async def project_clone(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.project_clone(str(a.get("url") or ""), str(a.get("name") or ""), str(a.get("branch") or "")))

        @tool("request_action", "Ask the user to approve an action outside this conversation's own work; the factory "
              "runs it after approval and tells you the outcome. action: publish (push the branch to origin), pr (open "
              "a pull request: args.title, args.body, args.draft), merge_local (merge the branch into the main branch), "
              "delete_branch (args.branch), pull (update the main branch from origin), budget (args.max_usd: raise this "
              "conversation's budget). `why`: one paragraph for the user. Then end your turn.",
              {"type": "object", "properties": {"action": {"type": "string"}, "args": obj, "why": {"type": "string"}},
               "required": ["action", "why"]})
        async def request_action(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.request_action(str(a.get("action") or ""), a.get("args") or {}, str(a.get("why") or "")))

        @tool("deliver", "Hand the finished work to the user. The factory checks it first: committed, plan approved, "
              "the project's checks passing on the last commit (it runs them), a review task and screenshots of that "
              "commit, then a verifier of another provider checks your claims. A refusal says what is missing. "
              "summary: Markdown in Italian (what was built, how to use it, decisions taken); claims: each thing you "
              "say is done, one per item; criteria: the acceptance criteria; open_points; waivers: [{check: "
              "plan|checks|<check name>|deploy|review|screenshots, reason}] for a gate that cannot apply; answers: [{finding, "
              "reason}] for a verifier finding you reject. Work with no code change (an analysis) is delivered as is.",
              {"type": "object", "properties": {"summary": {"type": "string"},
                                                "claims": {"type": "array", "items": {"type": "string"}},
                                                "criteria": {"type": "array", "items": {"type": "string"}},
                                                "open_points": {"type": "array", "items": {"type": "string"}},
                                                "waivers": {"type": "array", "items": obj},
                                                "answers": {"type": "array", "items": obj}},
               "required": ["summary"]})
        async def deliver(a: dict[str, Any]) -> dict[str, Any]:
            return ok(await tb.deliver(str(a.get("summary") or ""), a.get("claims") or [], a.get("criteria") or [],
                                       a.get("open_points") or [], a.get("waivers") or [], a.get("answers") or []))

        tools = [ask_user, project_list, project_create, project_open, demo, demo_stop, screenshot, set_autonomy,
                 budget, deliver, task_start, task_wait, task_status, task_cancel, plan_submit, checks_run, checks_list,
                 checks_set, environment, deploy, demo_env, factory_status, project_settings, project_clone, request_action]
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
                reads = [SKILLS_DIR, PROMPTS_DIR.parent / "docs", store.cdir(cid) / "shots", DATA_DIR / "knowledge",
                         *[Path(p["path"]) for p in tb.svc.db.list_projects()]]
                why = check_path(name, args, writes, reads)
                if why:
                    return _deny(why)
            return {}

        model, fallback = _model("overseer")
        agents = {
            "explorer": AgentDefinition(
                description="Fast reader for large code bases or documents: finds where things are and summarises. "
                            "For building, reviewing or verifying use the goldfish tasks, not subagents.",
                prompt="You read code and documents quickly and report precisely where things are, with paths and "
                       "line numbers. You never edit files.",
                model=_model("overseer_explorer")[0], tools=["Read", "Glob", "Grep", "Bash"]),
        }
        cfg_dir = store.cdir(cid) / "claude"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        left = max(0.05, float(conv.get("turn_cap") or (float(conv.get("max_usd") or 10) - float(conv.get("spent") or 0))))
        # a resumed session reports its cost since its start: the cap of this turn sits above what it already spent
        before = prior(conv) if conv.get("sdk_session") else None
        cap = left + (before[0] if before else 0.0)
        opts = ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": system_text(conv, tb)},
            model=model, fallback_model=fallback, cwd=tb.workdir(), permission_mode="bypassPermissions",
            disallowed_tools=DISALLOWED,
            setting_sources=[], plugins=[{"type": "local", "path": str(p)} for p in plugin_dirs()],
            agents=agents, mcp_servers={"factory": server}, resume=conv.get("sdk_session") or None,
            max_turns=600, max_budget_usd=round(cap, 3), env=_env(cfg_dir, model), effort="high",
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
        turn_tokens = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                     "cache_creation_input_tokens"))
        raw_cost = float(getattr(result, "total_cost_usd", 0) or 0)
        st = stats.finish(getattr(result, "model_usage", None))
        cost, st["models"], raw = turn_cost(before, raw_cost, st["models"], turn_tokens)
        return {"cost": cost, "sdk_cost": raw_cost, "sdk_models": raw, "session_id": result.session_id,
                "subtype": getattr(result, "subtype", ""), "is_error": bool(getattr(result, "is_error", False)),
                "turns": getattr(result, "num_turns", None), "model": model,
                "tokens_in": int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0),
                "tokens_out": int(u.get("output_tokens") or 0), "cached_in": int(u.get("cache_read_input_tokens") or 0),
                "cache_write": int(u.get("cache_creation_input_tokens") or 0),
                "cache_write_1h": int((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0),
                "result": str(getattr(result, "result", "") or ""),
                "duration_ms": int(getattr(result, "duration_ms", 0) or 0),
                "stats": st}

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


def prior(conv: dict[str, Any]) -> tuple[float, dict[str, Any]] | None:
    """The SDK totals after the last turn of this session: (cost, per-model usage). Older entries kept the totals
    in cost and models (before turn_cost existed)."""
    for e in reversed(conv.get("log") or []):
        if e.get("sdk_cost") is not None:
            return float(e["sdk_cost"]), e.get("sdk_models") or {}
        if float(e.get("cost") or 0) > 0 and e.get("models"):
            return float(e["cost"]), e["models"]
    return None


def turn_cost(before: tuple[float, dict[str, Any]] | None, raw: float, models: dict[str, Any],
              turn_tokens: int) -> tuple[float, dict[str, Any], dict[str, Any]]:
    """This turn's cost and per-model usage from the SDK's figures. A resumed session's result counts from the
    session's start (the CLI replays the transcript's usage) while its `usage` covers this turn only, so the per-model
    tokens tell which: since the start they are the previous totals plus this turn. Returns (cost, models, raw models)."""
    raw_models = {m: dict(u) for m, u in models.items()}
    if not before:
        return round(raw, 5), models, raw_models
    prev_cost, prev_models = before
    total = sum(int(u.get("tokens_in") or 0) for u in models.values())
    prev = sum(int(u.get("tokens_in") or 0) for u in prev_models.values())
    if not prev or abs(total - prev - turn_tokens) > abs(total - turn_tokens) or raw + 1e-6 < prev_cost:
        return round(raw, 5), models, raw_models  # counted from zero: a new session
    out = {}
    for m, u in models.items():
        p = prev_models.get(m) or {}
        d = {k: round(float(u.get(k) or 0) - float(p.get(k) or 0), 5) if k == "cost"
             else int(u.get(k) or 0) - int(p.get(k) or 0) for k in ("cost", "tokens_in", "tokens_out")}
        if d["cost"] > 0 or d["tokens_in"] > 0:
            out[m] = d
    return round(max(0.0, raw - prev_cost), 5), out, raw_models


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
            await tb.deliver("(simulazione) Nessun lavoro reale: il motore simulato non scrive codice.",
                       ["simulazione"], [])
        return {"cost": 0.0, "session_id": conv.get("sdk_session") or f"mock-{conv['id']}", "subtype": "success",
                "is_error": False, "turns": 1, "model": "mock", "tokens_in": 0, "tokens_out": 0, "cached_in": 0,
                "result": ""}


def engine_for(mock: bool) -> Any:
    return MockEngine() if mock else RealEngine()
