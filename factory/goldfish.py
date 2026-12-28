"""A goldfish builder: a fresh Claude Code session (Claude Agent SDK) that implements one slice of a plan in the
run's own worktree, with a dev box of its own for every shell command (network on, like the overseer's).

It knows only its brief: no conversation, no memory. Its file tools stay in the worktree (reads may also go to
the skills and the other registered projects), git internals are not editable, Bash runs in the box, and the
factory's secrets are blanked from the CLI's environment. Cost goes to the run's budget and the usage table.
The box is removed when the step ends.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .config import PROMPTS_DIR, SKILLS_DIR, role_config


async def run(ctx: Any, *, role: str, system: str, user: str, step_id: str, model: str, max_turns: int,
              read_roots: list[Path] | None = None) -> dict[str, Any]:
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage, TextBlock,
                                  ToolUseBlock, query)
    from .overseer.devbox import DevBox
    from .overseer.engine import DISALLOWED, FILE_TOOLS, _deny, _env, _target, check_path, plugin_dirs
    ws: Path = ctx.ws
    box = DevBox(f"t{ctx.run_id}")
    proj = ctx.project or {}
    mounts = [ws]
    if proj.get("path") and (Path(proj["path"]) / ".git").is_dir():
        mounts.append(Path(proj["path"]) / ".git")
    others = [Path(p["path"]) for p in ctx.db.list_projects() if p["id"] != proj.get("id")]
    st = proj.get("settings") or {}
    image = st.get("devbox_image") or None
    if not image:  # the same runtime as the overseer's box: the detected one, in its full variant
        from .detect import detect
        from .overseer.devbox import image_for
        try:
            image = image_for(st.get("sandbox_image") or (detect(ws).get("suggestions") or {}).get("sandbox_image"))
        except Exception:  # noqa: BLE001 - nothing detected: the default box
            image = None
    ctx.bus.publish(ctx.run_id, "log", step_id, message=f"dev box del costruttore: avvio ({image or 'immagine predefinita'})")
    err = await box.ensure(mounts, image, others)
    if err:
        from .sandbox import EnvUnavailable
        raise EnvUnavailable(f"dev box: {err}")
    from . import projectdata
    spec = projectdata.get(proj["id"], "environment") if proj.get("id") else None
    if spec and (spec.get("services") or spec.get("app_env")):
        ctx.bus.publish(ctx.run_id, "log", step_id, message="servizi dell'ambiente del progetto: " +
                        (", ".join(x["name"] for x in spec.get("services") or []) or "solo variabili"))
        _, err = await box.services_up(spec)
        if err:
            from .sandbox import EnvUnavailable
            raise EnvUnavailable(f"servizi dell'ambiente: {err}")
    reads = [SKILLS_DIR, PROMPTS_DIR.parent / "docs", *others, *(read_roots or [])]
    files: set[str] = set()
    commands = 0

    async def pre_tool(inp: Any, tool_use_id: str | None, context: Any) -> dict[str, Any]:
        nonlocal commands
        name = inp.get("tool_name", "")
        args = dict(inp.get("tool_input") or {})
        if name == "Bash":
            commands += 1
            cmd = str(args.get("command") or "")
            ctx.bus.publish(ctx.run_id, "log", step_id, message=f"$ {cmd[:600]}")
            args["command"] = box.wrap(cmd, str(ws))
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                           "updatedInput": args}}
        if name in FILE_TOOLS:
            why = check_path(name, args, [ws], reads)
            if why:
                ctx.bus.publish(ctx.run_id, "warning", step_id, message=f"refused {name}: {why}")
                return _deny(why)
            p = args.get("file_path")
            if p and name in ("Write", "Edit", "MultiEdit"):
                full = (Path(p) if Path(p).is_absolute() else ws / p).resolve()
                if full.is_relative_to(ws.resolve()):
                    files.add(full.relative_to(ws.resolve()).as_posix())
        return {}

    left = max(0.05, ctx.budget.max_usd - ctx.budget.spent) if getattr(ctx.budget, "max_usd", None) else 2.0
    await ctx.budget.gate(min(left, 0.05))
    cfg_dir = ctx.run_dir / "sdk" / step_id.replace("/", "_")
    cfg_dir.mkdir(parents=True, exist_ok=True)
    rc = role_config(role)
    fallback = next((m for m in rc.get("fallback") or [] if str(m).startswith("anthropic/")), None)
    opts = ClaudeAgentOptions(
        system_prompt={"type": "preset", "preset": "claude_code", "append": system},
        model=model.removeprefix("anthropic/"), fallback_model=fallback.removeprefix("anthropic/") if fallback else None,
        cwd=str(ws), permission_mode="bypassPermissions",
        disallowed_tools=[*DISALLOWED, "Agent", "Task", "TodoWrite"], setting_sources=[],
        plugins=[{"type": "local", "path": str(p)} for p in plugin_dirs() if p.name != "overseer"],
        max_turns=max_turns, max_budget_usd=round(left, 3), env=_env(cfg_dir, model), effort="high",
        settings=json.dumps({"autoMemoryEnabled": False}),
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool])]}, stderr=lambda line: None)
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
                    elif isinstance(b, ToolUseBlock) and b.name != "ToolSearch":
                        inp = b.input if isinstance(b.input, dict) else {}
                        ctx.bus.publish(ctx.run_id, "tool", step_id, name=b.name, target=_target(b.name, inp)[:300])
            elif isinstance(m, ResultMessage):
                result = m
    finally:
        shutil.rmtree(cfg_dir, ignore_errors=True)
        await box.stop()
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
                    cached_in=cached, cost=round(cost, 6),
                    seconds=round((getattr(result, "duration_ms", 0) or 0) / 1000, 2), tool_calls=[],
                    run_cost=round(ctx.budget.spent, 5), engine="claude-agent-sdk",
                    turns=getattr(result, "num_turns", None))
    final = (getattr(result, "result", None) or (texts[-1] if texts else "")).strip()
    sub = getattr(result, "subtype", "") or ""
    stopped = {"error_max_turns": "maximum turns reached", "error_max_budget_usd": "run budget reached"}.get(sub)
    if result is None or (getattr(result, "is_error", False) and not stopped):
        raise RuntimeError(f"Claude Agent SDK: {final[:500] or sub or 'no result'}")
    return {"text": final, "stopped": stopped, "files": sorted(files), "turns": getattr(result, "num_turns", None),
            "commands": commands, "cost_usd": round(cost, 5)}
