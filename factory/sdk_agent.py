"""Coding agent on the Claude Agent SDK (the engine of Claude Code), inside the factory's rules.

- Built-in tools: only Read, Edit, Write, Glob and Grep, in the run's worktree. Bash, WebFetch,
  WebSearch, Task/Agent, Skill and notebooks are not offered. A PreToolUse hook refuses any path
  outside the worktree, `.git`, and the write-protected patterns of limits.yaml.
- Commands: one tool, `run_command`, runs them in the project's Docker sandbox (a container kept for
  the step, no network after the prepared install).
- Web: one tool, `web`, asks a separate call with Anthropic's server-side web tools; it receives the
  question only (factory.webserver). Off when the project's web access is off.
- Isolation: no filesystem settings (`setting_sources=[]`: a repository's .claude/settings.json could
  run hooks), no MCP config from the repository, a private configuration directory per step, auto
  memory off, telemetry off. Every secret variable of this server is blanked in the CLI's environment
  except ANTHROPIC_API_KEY, which the CLI needs to call the model.
- Costs: the SDK's own budget stop is set to what the run has left; the cost it reports is recorded
  in RunBudget and the usage table. Each tool call is a run event.
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from . import sandbox
from .sandbox import EnvUnavailable
from .tools import ENV_UNAVAILABLE
from . import webserver
from .config import limits_config, role_config

SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|WEBHOOK|CREDENTIAL", re.I)
BUILTIN = ["Read", "Edit", "Write", "Glob", "Grep"]
PATH_KEYS = ("file_path", "path", "notebook_path")


def available() -> bool:
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        return False
    return True


def wants_sdk(model: str) -> bool:
    engine = str(limits_config().get("quick", {}).get("engine", "auto"))
    if engine == "native":
        return False
    return available() and (model.startswith("anthropic/") or model.startswith("claude"))


def guard(ws: Path, protect: list[str], tool: str, args: dict[str, Any],
          read_roots: list[Path] | None = None) -> str | None:
    """Why a built-in tool call is refused, or None. Paths must stay in the worktree; reads may also go to the
    read roots (knowledge, related projects, repositories and sites), never writes."""
    root = ws.resolve()
    for k in PATH_KEYS:
        v = args.get(k)
        if not v:
            continue
        p = Path(str(v))
        full = (p if p.is_absolute() else root / p).resolve()
        if not full.is_relative_to(root):
            if tool not in ("Edit", "Write") and any(full.is_relative_to(r.resolve()) for r in read_roots or []):
                if ".git" in full.parts:
                    return f"{v}: git internals are not accessible"
                continue
            return f"{v}: outside the repository" + (" (other directories are read-only)"
                                                      if tool in ("Edit", "Write") and read_roots else "")
        rel = full.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            return f"{v}: git internals are not accessible"
        if tool in ("Edit", "Write") and any(fnmatch.fnmatch(rel, pat) for pat in protect):
            return f"{rel} is write-protected by the factory limits"
    if tool in ("Glob", "Grep"):
        pat = str(args.get("pattern") or "")
        if pat.startswith("/") or ".." in pat.split("/"):
            return "patterns must be relative to the repository"
    return None


def _env(cfg_dir: Path) -> dict[str, str]:
    env = {k: "" for k in os.environ if SECRET_ENV.search(k) and k != "ANTHROPIC_API_KEY"}
    env.update(CLAUDE_CONFIG_DIR=str(cfg_dir), CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_TELEMETRY="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1", DISABLE_ERROR_REPORTING="1",
               CLAUDE_AGENT_SDK_CLIENT_APP="aiFactory")
    return env


async def run(ctx: Any, *, role: str, system: str, user: str, step_id: str, model: str, max_turns: int,
              web: bool, session: "sandbox.Session", sandboxes: dict[str, dict[str, Any]],
              protect: list[str], max_output: int = 20000, read_roots: list[Path] | None = None,
              commands: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage, TextBlock,
                                  ToolUseBlock, create_sdk_mcp_server, query, tool)
    ws: Path = ctx.ws
    written: set[str] = set()
    env_error: list[str] = []

    @tool("run_command", "Run a shell command in the project's sandbox at the repository root (no network; git works read-only: status, diff, log). "
          "Use it for tests, linters and builds. `component`: run in that component's image and directory.",
          {"command": str, "component": str})
    async def run_command(args: dict[str, Any]) -> dict[str, Any]:
        cmd = str(args.get("command") or "")
        comp = str(args.get("component") or "")
        ctx.bus.publish(ctx.run_id, "log", step_id, message=f"$ {cmd[:600]}")
        if comp:
            if comp not in sandboxes:
                return {"content": [{"type": "text", "text": f"unknown component {comp}"}], "is_error": True}
            res = await sandbox.run(cmd, ws, sandboxes[comp], timeout=600, max_output=max_output)
        else:
            res = await session.run(cmd, timeout=600, max_output=max_output)
        if res.get("env_error"):
            env_error.append(res["env_error"])
            ctx.bus.publish(ctx.run_id, "warning", step_id, message=f"ambiente non disponibile: {res['env_error'][-300:]}")
            return {"content": [{"type": "text", "text": ENV_UNAVAILABLE.format(res["env_error"][-300:])}],
                    "is_error": True}
        status = "timed out" if res["timed_out"] else f"exit code {res['code']}"
        ctx.bus.publish(ctx.run_id, "log", step_id, message=status, output=res["output"][-2000:])
        tag = ""
        if commands is not None:  # evidence `cmd:<n>` for the requirements ledger
            from .ledger import record
            record(commands, cmd, res)
            tag = f"[cmd {len(commands)}] "
        return {"content": [{"type": "text", "text": f"{tag}[{status}]\n{res['output']}"}]}

    @tool("web", "Ask the web a question (documentation, versions, error messages, APIs). A separate model "
          "searches and reads pages and answers with sources. Never put code, secrets, file paths or "
          "internal names in the question.", {"question": str})
    async def web_tool(args: dict[str, Any]) -> dict[str, Any]:
        out = await webserver.ask(ctx, str(args.get("question") or ""), step_id)
        return {"content": [{"type": "text", "text": out}], "is_error": out.startswith("error:")}

    tools = [run_command] + ([web_tool] if web else [])
    server = create_sdk_mcp_server("factory", tools=tools)
    names = [f"mcp__factory__{t.name}" for t in tools]

    async def pre_tool(inp: Any, tool_use_id: str | None, context: Any) -> dict[str, Any]:
        name = inp.get("tool_name", "")
        args = inp.get("tool_input") or {}
        if env_error:  # the sandbox is gone: every further tool call is refused, so the agent ends its turn
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": ENV_UNAVAILABLE.format(env_error[0][-300:])}}
        if name.startswith("mcp__factory__"):
            return {}
        if name not in BUILTIN:
            why = f"{name} is not available here"
        else:
            why = guard(ws, protect, name, args, read_roots)
        if why:
            ctx.bus.publish(ctx.run_id, "warning", step_id, message=f"refused {name}: {why}")
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": why}}
        if name in ("Edit", "Write"):
            p = Path(str(args.get("file_path")))
            written.add((p if p.is_absolute() else ws / p).resolve().relative_to(ws.resolve()).as_posix())
        return {}

    left = max(0.01, ctx.budget.max_usd - ctx.budget.spent) if getattr(ctx.budget, "max_usd", None) else 1.0
    await ctx.budget.gate(min(left, 0.05))
    cfg_dir = ctx.run_dir / "sdk" / re.sub(r"[^\w.-]+", "_", step_id)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    rc = role_config(role)
    fallback = next((m for m in rc.get("fallback") or [] if m.startswith("anthropic/")), None)
    opts = ClaudeAgentOptions(
        tools=list(BUILTIN), allowed_tools=[*BUILTIN, *names],
        disallowed_tools=["Bash", "WebFetch", "WebSearch", "Task", "Agent", "Skill", "NotebookEdit"],
        setting_sources=[], strict_mcp_config=True, skills=[], mcp_servers={"factory": server},
        permission_mode="dontAsk", cwd=str(ws), add_dirs=[str(r) for r in read_roots or []], max_turns=max_turns, max_budget_usd=round(left, 4),
        model=model.removeprefix("anthropic/"), fallback_model=fallback.removeprefix("anthropic/") if fallback else None,
        system_prompt=system, env=_env(cfg_dir), settings=json.dumps({"autoMemoryEnabled": False}),
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool], on_failure="block")]},
        stderr=lambda line: None,
    )
    texts: list[str] = []
    result: Any = None
    ctx.bus.publish(ctx.run_id, "llm_start", step_id, role=role, model=model, engine="claude-agent-sdk",
                    est_usd=round(min(left, 0.05), 5), mock=False)
    try:
        async for m in query(prompt=user, options=opts):
            if isinstance(m, AssistantMessage):
                for b in m.content:
                    if isinstance(b, TextBlock) and b.text.strip():
                        texts.append(b.text)
                    elif isinstance(b, ToolUseBlock):
                        target = next((str(b.input.get(k)) for k in (*PATH_KEYS, "pattern", "command", "question")
                                       if b.input.get(k)), "")
                        ctx.bus.publish(ctx.run_id, "tool", step_id, name=b.name.removeprefix("mcp__factory__"),
                                        target=target[:300])
            elif isinstance(m, ResultMessage):
                result = m
    finally:
        shutil.rmtree(cfg_dir, ignore_errors=True)
    cost = float(getattr(result, "total_cost_usd", 0) or 0)
    u = getattr(result, "usage", None) or {}
    cached = int(u.get("cache_read_input_tokens") or 0)
    tin = int(u.get("input_tokens") or 0) + cached + int(u.get("cache_creation_input_tokens") or 0)
    tout = int(u.get("output_tokens") or 0)
    ctx.budget.record(cost)
    ctx.db.add_usage(ctx.run_id, ctx.project_id, step_id, role, model, tin, tout, cached, cost, False)
    ctx.db.add_run_usage(ctx.run_id, cost, tin, tout)
    ctx.db.add_step_usage(ctx.run_id, step_id, model, cost, tin, tout)
    ctx.bus.publish(ctx.run_id, "llm_end", step_id, role=role, model=model, tokens_in=tin, tokens_out=tout,
                    cached_in=cached, cost=round(cost, 6), seconds=round((getattr(result, "duration_ms", 0) or 0) / 1000, 2),
                    tool_calls=[], run_cost=round(ctx.budget.spent, 5), engine="claude-agent-sdk",
                    turns=getattr(result, "num_turns", None))
    if env_error:
        raise EnvUnavailable(env_error[0])
    final = (getattr(result, "result", None) or (texts[-1] if texts else "")).strip()
    sub = getattr(result, "subtype", "") or ""
    stopped = {"error_max_turns": "maximum turns reached", "error_max_budget_usd": "run budget reached"}.get(sub)
    if result is None or (getattr(result, "is_error", False) and not stopped):
        raise RuntimeError(f"Claude Agent SDK: {final[:500] or sub or 'no result'}")
    return {"text": final, "stopped": stopped, "files": sorted(written), "turns": getattr(result, "num_turns", None),
            "cost_usd": round(cost, 5)}
