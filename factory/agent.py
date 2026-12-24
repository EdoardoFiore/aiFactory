"""Tool-use agent loop, provider-agnostic."""
from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from . import tools as T
from .llm import parse_json, schema_instruction, validate

if TYPE_CHECKING:
    from .pipeline import RunContext

ELIDED = "[older tool output elided to save context; call the tool again if you need it]"


def _compact(messages: list[dict], soft_limit: int) -> None:
    """Replace the oldest tool outputs with a marker once the conversation grows past soft_limit chars."""
    total = sum(len(str(m.get("content") or "")) for m in messages)
    if total <= soft_limit:
        return
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool" and m.get("content") != ELIDED]
    for i in tool_idx[:-6]:  # keep the 6 most recent outputs
        total -= len(str(messages[i]["content"])) - len(ELIDED)
        messages[i]["content"] = ELIDED
        if total <= soft_limit * 0.7:
            break


async def run_agent(ctx: "RunContext", *, role: str, system: str, user: str, tctx: T.ToolContext,
                    groups: list[str], max_steps: int, step_id: str, final_schema: dict | None = None,
                    model_override: str | None = None, soft_limit: int = 400000) -> Any:
    specs = T.specs_for(groups)
    sys = system + (schema_instruction(final_schema) + "\nUse the tools first; give the JSON only as your final reply."
                    if final_schema else "")
    messages: list[dict] = [{"role": "system", "content": sys}, {"role": "user", "content": user}]
    tool_count = 0

    async def finish(res_text: str) -> Any:
        if not final_schema:
            return res_text
        text = res_text
        last = None
        for attempt in range(2):
            try:
                obj = parse_json(text)
                validate(obj, final_schema)
                return obj
            except Exception as e:
                if attempt == 1:
                    # the task (system + request) and the broken answer go once to a stronger model;
                    # the tool transcript stays out: the facts the agent found are in its answer
                    obj, _ = await ctx.llm.repair_json(role, messages[:2], last, e, final_schema, step_id)
                    return obj
                messages.append({"role": "user", "content":
                                 f"Your final reply is not valid against the schema: {str(e)[:400]}. "
                                 "Reply with only the corrected JSON object."})
                r = await ctx.llm.call(role, messages, tools=specs, step_id=step_id,
                                       model_override=model_override, _schema=final_schema)
                messages.append(r.message)
                text, last = r.text, r
        raise AssertionError("unreachable")

    for i in range(max_steps):
        if i == max_steps - 1:
            messages.append({"role": "user", "content":
                             "This is your last step: do not call tools, give your final answer now."})
        res = await ctx.llm.call(role, messages, tools=specs, step_id=step_id,
                                 model_override=model_override, _schema=final_schema)
        messages.append(res.message)
        if not res.tool_calls:
            return await finish(res.text)
        if i == max_steps - 1:
            for tc in res.tool_calls:  # every tool call needs a result before the next request
                messages.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"],
                                 "content": "not run: the step budget is exhausted"})
            ctx.bus.publish(ctx.run_id, "warning", step_id, message=f"agent hit max_steps={max_steps}")
            return await finish(res.text)

        async def one(tc: dict) -> tuple[dict, str, bool]:
            out, err = await T.execute(tctx, tc["name"], tc["arguments"])
            return tc, out, err

        results = await asyncio.gather(*(one(tc) for tc in res.tool_calls))
        for tc, out, err in results:
            tool_count += 1
            messages.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"], "content": out})
            try:
                args = json.loads(tc["arguments"] or "{}")
            except Exception:
                args = tc["arguments"]
            ctx.bus.publish(ctx.run_id, "tool", step_id, tool=tc["name"], args=args,
                            output=out[:1500], error=err, n=tool_count)
        _compact(messages, soft_limit)
    return await finish("")
