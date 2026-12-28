"""Multi-provider LLM layer on LiteLLM: budget gate, fallbacks, prompt caching, cost accounting."""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import mock
from .budget import BudgetExceeded
from .config import (endpoint_body, endpoint_of, limits_config, litellm_target, mock_enabled, model_limits,
                     models_config, price_for, role_config)

if TYPE_CHECKING:
    from .pipeline import RunContext

_sem: asyncio.Semaphore | None = None
_cache_injection_supported = True
_litellm = None


# LLM calls in progress, for the live monitor: call id -> run, step, role, model, start time
INFLIGHT: dict[str, dict[str, Any]] = {}

def _lite():
    global _litellm
    if _litellm is None:
        import litellm  # heavy import: load lazily

        litellm.drop_params = True
        litellm.suppress_debug_info = True
        _litellm = litellm
    return _litellm


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        n = int(limits_config().get("global", {}).get("max_parallel_llm_calls", 6))
        _sem = asyncio.Semaphore(max(1, n))
    return _sem


_endpoint_sems: dict[tuple[str, int], asyncio.Semaphore] = {}


def _endpoint_semaphore(name: str, n: int) -> asyncio.Semaphore:
    """Calls in flight per local server: one GPU serves one or two at a time, the rest would time out."""
    key = (name, max(1, n))
    if key not in _endpoint_sems:
        _endpoint_sems[key] = asyncio.Semaphore(key[1])
    return _endpoint_sems[key]


class OutputTruncated(RuntimeError):
    """The reply was cut at the model's maximum output: never use it as if it were complete."""


class PromptTooLarge(ValueError):
    """No model of the role can hold the whole prompt."""


@dataclass
class LLMResult:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cached_in: int = 0
    cost: float = 0.0
    finish: str = "stop"
    # Anthropic thinking blocks, sent back unchanged with the next request of a tool loop (required by
    # models with adaptive thinking; a changed history before them is refused, so loops never edit it)
    thinking_blocks: list[dict] = field(default_factory=list)

    @property
    def message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": self.text or ""}
        if self.thinking_blocks:
            msg["thinking_blocks"] = self.thinking_blocks
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": tc["id"], "type": "function",
                 "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"}}
                for tc in self.tool_calls
            ]
        return msg


def _without_thinking(messages: list[dict]) -> list[dict]:
    """Thinking blocks are Anthropic's: other providers get the history without them."""
    return [{k: v for k, v in m.items() if k != "thinking_blocks"} if "thinking_blocks" in m else m for m in messages]


def _thinking_of(msg: Any) -> list[dict]:
    out = []
    blocks = getattr(msg, "thinking_blocks", None) or (getattr(msg, "provider_specific_fields", None) or {}).get("thinking_blocks")
    for b in blocks or []:
        d = dict(b) if isinstance(b, dict) else (b.model_dump() if hasattr(b, "model_dump") else dict(vars(b)))
        out.append({k: v for k, v in d.items() if v is not None})
    return out


def _flatten(messages: list[dict]) -> list[dict]:
    """Providers without explicit cache blocks get each message's text blocks joined into one string."""
    out = []
    for m in _without_thinking(messages):
        c = m.get("content")
        if isinstance(c, list) and all(isinstance(x, dict) and x.get("type") == "text" for x in c):
            m = {**m, "content": "\n\n".join(str(x.get("text", "")) for x in c)}
        out.append(m)
    return out


def _chars(messages: list[dict]) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            n += len(c)
        elif isinstance(c, list):
            n += sum(len(str(x.get("text", ""))) for x in c if isinstance(x, dict))
        for tc in m.get("tool_calls") or []:
            n += len(tc.get("function", {}).get("arguments", ""))
    return n


def estimate_cost(model: str, messages: list[dict], max_tokens: int) -> float:
    tin = _chars(messages) / 3.5
    p = price_for(model, int(tin), estimate=True)
    if not p:
        return 0.0
    # assume a share of the input is a cache hit on Anthropic multi-turn loops
    return (tin * p[0] + min(max_tokens, 8000) * 0.5 * p[1]) / 1e6


CACHE_WRITE_PREMIUM = 0.25  # Anthropic bills tokens written to the 5-minute prompt cache at 1.25x input


def compute_cost(model: str, tin: int, tout: int, cached: int, resp: Any = None,
                 created: int = 0) -> tuple[float, bool]:
    p = price_for(model, tin)  # the price of this prompt's size, at this hour
    if p:
        fresh = max(0, tin - cached)
        write = created * p[0] * CACHE_WRITE_PREMIUM if _is_anthropic(model) else 0.0
        return (fresh * p[0] + cached * p[2] + tout * p[1] + write) / 1e6, True
    try:
        return float(_lite().completion_cost(completion_response=resp)), True
    except Exception:
        return 0.0, False


# a cloud call streams its answer: no token for IDLE_S seconds means a stalled call, which goes to the fallback.
# Providers that think without streaming their reasoning get the whole deadline instead.
IDLE_S = 180
SILENT_THINKERS = ("gemini/", "openai/", "vertex_ai/", "azure/")


async def _streamed(litellm: Any, kw: dict[str, Any], sent: list[dict], idle: float, total: float) -> Any:
    """One streamed completion, rebuilt into a normal response (usage, tool calls, thinking blocks)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + total
    stream = await asyncio.wait_for(litellm.acompletion(**kw, stream=True, stream_options={"include_usage": True},
                                                        timeout=total), min(idle, total))
    chunks: list[Any] = []
    it = stream.__aiter__()
    try:
        while True:
            left = end - loop.time()
            if left <= 0:
                raise asyncio.TimeoutError(f"no complete answer in {int(total)} s")
            try:
                chunks.append(await asyncio.wait_for(it.__anext__(), min(idle, left)))
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                raise asyncio.TimeoutError(f"stalled: no token for {int(min(idle, left))} s") from None
    finally:
        close = getattr(stream, "aclose", None)
        if close and len(chunks) and not getattr(stream, "_done", False):
            with contextlib.suppress(Exception):
                await close()
    resp = litellm.stream_chunk_builder(chunks, messages=sent) if chunks else None
    if resp is None or not getattr(resp, "choices", None):
        raise RuntimeError("empty streamed answer")
    return resp


def _transient(e: Exception) -> bool:
    """A provider error worth sending again to the same model: rate limits, overload, a dropped connection.
    A timeout is not: a stalled call goes to the fallback model."""
    name = type(e).__name__
    if "Timeout" in name or isinstance(e, asyncio.TimeoutError):
        return False
    return any(x in name for x in ("RateLimit", "InternalServer", "ServiceUnavailable", "APIConnection", "Overloaded")) \
        or getattr(e, "status_code", None) in (429, 500, 502, 503, 529)


def _is_anthropic(model: str) -> bool:
    if endpoint_of(model):  # a local server, whatever the model is called
        return False
    return model.startswith("anthropic/") or "claude" in model


_OUTER_FENCE = re.compile(r"^```[A-Za-z0-9_-]*[ \t]*\n(.*)\n```[ \t]*$", re.S)


def parse_json(text: str) -> Any:
    """The JSON value of a model reply: the whole reply, the reply inside ONE fence that wraps all of it, or
    the first complete JSON value in the text. A fence inside the JSON (```bash in a Markdown string) is
    content, never the reply: taking the first fence found broke every reply whose strings hold code blocks."""
    t = text.strip()
    candidates = [t]
    outer = _OUTER_FENCE.match(t)
    if outer:
        candidates.insert(0, outer.group(1).strip())
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            pass
    # prose around the value ("Here it is: {...}"), or a fenced block after some prose: the first opening
    # bracket that starts a complete value. Objects first, so "[1] see below {...}" finds the object.
    dec = json.JSONDecoder()
    last: json.JSONDecodeError | None = None
    for c in candidates:
        for opener in "{[":
            pos, tries = c.find(opener), 0
            while pos >= 0 and tries < 200:
                try:
                    return dec.raw_decode(c, pos)[0]
                except json.JSONDecodeError as e:
                    last = last or e
                pos, tries = c.find(opener, pos + 1), tries + 1
    if last:
        raise last
    raise ValueError("no JSON object in reply")


def validate(obj: Any, schema: dict) -> None:
    try:
        import jsonschema
    except ImportError:  # pragma: no cover
        return
    jsonschema.validate(obj, schema)


def schema_instruction(schema: dict) -> str:
    return (
        "\n\nReply with exactly one JSON object that conforms to this JSON Schema. "
        "No prose before or after it, no code fences.\n"
        f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False)}"
    )


class LLM:
    def __init__(self, ctx: "RunContext"):
        self.ctx = ctx
        self._warned_price: set[str] = set()

    def resolve(self, role: str, model_override: str | None = None) -> tuple[list[str], dict, int]:
        rc = role_config(role)
        models = [model_override or rc["model"]]
        for fb in rc.get("fallback") or []:
            if fb not in models:
                models.append(fb)
        return models, dict(rc.get("params") or {}), int(rc.get("max_tokens", 32000))

    async def call(self, role: str, messages: list[dict], *, tools: list[dict] | None = None,
                   max_tokens: int | None = None, step_id: str | None = None,
                   model_override: str | None = None, _schema: dict | None = None) -> LLMResult:
        ctx = self.ctx
        models, params, default_max = self.resolve(role, model_override)
        max_tokens = min(max_tokens or default_max, model_limits(models[0])["output"])
        is_mock = mock_enabled() or bool(ctx.limits.get("mock")) or models[0].startswith("mock/")
        if not is_mock:
            # a model whose context cannot hold the whole prompt is skipped, never fed a cut prompt
            need = int(_chars(messages) / 3.0) + max_tokens
            fit = [m for m in models if model_limits(m)["context"] >= need]
            if not fit:
                raise PromptTooLarge(
                    f"the prompt (~{need // 1000}k tokens with the reply) exceeds the context of every model "
                    f"for role {role} ({', '.join(models)}): split the input or give the role a larger model")
            if fit != models:
                dropped = ", ".join(m for m in models if m not in fit)
                if fit[0] != models[0]:  # the role's own model cannot take it: worth a warning
                    ctx.bus.publish(ctx.run_id, "warning", step_id,
                                    message=f"{dropped}: context too small for this prompt (~{need // 1000}k "
                                            f"tokens), using {fit[0]}")
                else:  # only a fallback is out of the running for this call
                    ctx.bus.publish(ctx.run_id, "log", step_id,
                                    message=f"fallback {dropped} skipped for this call: its context cannot hold "
                                            f"the prompt (~{need // 1000}k tokens)")
            models = fit
        while True:
            res = await self._call_once(role, models, messages, tools, max_tokens, params, step_id, is_mock, _schema)
            if res.finish != "length":
                return res
            top = model_limits(res.model.removeprefix("mock:"))["output"]
            if max_tokens >= top:
                raise OutputTruncated(
                    f"{res.model} stopped at its maximum output ({top} tokens) before finishing: "
                    "the step is failed instead of keeping a partial result; split the work into smaller steps")
            new = min(top, max_tokens * 2)
            ctx.bus.publish(ctx.run_id, "warning", step_id,
                            message=f"{res.model}: reply cut at {max_tokens} tokens, retrying with {new}")
            max_tokens = new

    async def _call_once(self, role: str, models: list[str], messages: list[dict], tools: list[dict] | None,
                         max_tokens: int, params: dict, step_id: str | None, is_mock: bool,
                         _schema: dict | None) -> LLMResult:
        ctx = self.ctx

        est = estimate_cost(models[0], messages, max_tokens)
        await ctx.budget.gate(est)
        ctx.bus.publish(ctx.run_id, "llm_start", step_id, role=role, model=models[0],
                        est_usd=round(est, 5), mock=is_mock)
        t0 = time.time()
        call_id = uuid.uuid4().hex[:12]
        INFLIGHT[call_id] = {"id": call_id, "run_id": ctx.run_id, "step_id": step_id, "role": role,
                             "model": f"mock:{models[0]}" if is_mock else models[0], "started": t0,
                             "est_usd": round(est, 5)}
        try:
            if is_mock:
                r = await mock.respond(role, _flatten(messages), tools, _schema)
                model = f"mock:{models[0]}"
                p = price_for(models[0])
                cost = ((r["tokens_in"] * p[0] + r["tokens_out"] * p[1]) / 1e6) if p else 0.0
                res = LLMResult(r["text"], r["tool_calls"], model, r["tokens_in"], r["tokens_out"], 0, cost,
                                r.get("finish", "stop"))
            else:
                res = await self._real_call(role, models, messages, tools, max_tokens, params, step_id)
        finally:
            INFLIGHT.pop(call_id, None)

        ctx.budget.record(res.cost)
        ctx.db.add_usage(ctx.run_id, ctx.project_id, step_id, role, res.model, res.tokens_in,
                         res.tokens_out, res.cached_in, res.cost, is_mock)
        ctx.db.add_run_usage(ctx.run_id, res.cost, res.tokens_in, res.tokens_out)
        if step_id:
            ctx.db.add_step_usage(ctx.run_id, step_id, res.model, res.cost, res.tokens_in, res.tokens_out)
        ctx.bus.publish(ctx.run_id, "llm_end", step_id, role=role, model=res.model,
                        tokens_in=res.tokens_in, tokens_out=res.tokens_out, cached_in=res.cached_in,
                        cost=round(res.cost, 6), seconds=round(time.time() - t0, 2),
                        tool_calls=[tc["name"] for tc in res.tool_calls],
                        run_cost=round(ctx.budget.spent, 5))
        return res

    async def _real_call(self, role: str, models: list[str], messages: list[dict], tools: list[dict] | None,
                         max_tokens: int, params: dict, step_id: str | None) -> LLMResult:
        global _cache_injection_supported
        litellm = _lite()
        ctx = self.ctx
        last_err: Exception | None = None
        for i, model in enumerate(models):
            if (getattr(ctx, "limits", None) or {}).get("batch"):
                from . import batchapi as BA
                if BA.eligible(model, tools, params, messages):
                    try:
                        return await self._batched(model, messages, max_tokens, params, step_id)
                    except (BudgetExceeded, asyncio.CancelledError):
                        raise
                    except Exception as e:  # noqa: BLE001 - the same call, sent the usual way
                        ctx.bus.publish(ctx.run_id, "warning", step_id,
                                        message=f"{model}: batch non riuscito ({type(e).__name__}: {str(e)[:200]}), "
                                                "invio diretto")
            kwargs: dict[str, Any] = dict(params)
            if tools:
                kwargs["tools"] = tools
            sent = messages if _is_anthropic(model) else _flatten(messages)
            if _is_anthropic(model) and _cache_injection_supported:
                # cache the stable system prompt; in a tool loop also the growing conversation (each turn
                # re-reads it). A single call caches only blocks a step marked as shared (`context`):
                # writing a cache entry costs 25% more and a one-off prompt is never read again.
                points: list[dict] = [{"location": "message", "role": "system"}]
                if tools:
                    points.append({"location": "message", "index": -1})
                kwargs["cache_control_injection_points"] = points
            target, extra = litellm_target(model)
            ep = endpoint_of(model)
            # cloud calls stream and stop when no token arrives for IDLE_S (or, for providers that think silently,
            # past the longest answer allowed at 30 tokens/s: the slowest cloud model measured runs ~45/s). A
            # stalled call goes to the fallback instead of being sent again to the same model.
            timeout = max(300, max_tokens // 30)
            retries = 2
            if ep:  # a local server: its own limits, fields and effort levels
                # no blind retry: a server that timed out is usually still generating the abandoned
                # request (it does not stop when the client leaves), and a copy would queue behind it
                retries = 0
                body = endpoint_body(ep, kwargs.pop("reasoning_effort", None))
                if body and ep.get("kind") != "ollama":
                    kwargs["extra_body"] = body
                timeout = int(ep["timeout_s"])
            try:
                # the local server's queue first: waiting for a GPU must not hold a slot cloud calls need
                async with (_endpoint_semaphore(model.split("/", 1)[0], int(ep["concurrency"])) if ep
                            else contextlib.nullcontext()):
                    async with _semaphore():
                        for attempt in range(retries + 1):
                            try:
                                call = dict(model=target, messages=sent,
                                            max_tokens=min(max_tokens, model_limits(model)["output"]),
                                            num_retries=0, **extra, **kwargs)
                                if ep:  # a local server: one plain request with its own deadline
                                    resp = await litellm.acompletion(**call, timeout=timeout)
                                else:
                                    silent = model.startswith(SILENT_THINKERS)
                                    resp = await _streamed(litellm, call, sent, timeout if silent else IDLE_S,
                                                           max(timeout, 900))
                                break
                            except Exception as e:  # noqa: BLE001 - retried only when transient, never on a timeout
                                if attempt >= retries or not _transient(e):
                                    raise
                                await asyncio.sleep(2 * (attempt + 1))
            except BudgetExceeded:
                raise
            except Exception as e:  # provider error → next fallback
                if "cache_control_injection_points" in str(e) and _cache_injection_supported:
                    _cache_injection_supported = False
                    return await self._real_call(role, models[i:], messages, tools, max_tokens, params, step_id)
                last_err = e
                ctx.bus.publish(ctx.run_id, "warning", step_id,
                                message=f"{model} failed: {type(e).__name__}: {str(e)[:300]}",
                                next_model=models[i + 1] if i + 1 < len(models) else None)
                continue
            msg = resp.choices[0].message
            text = msg.content or ""
            tcs = [{"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments or "{}"}
                   for tc in (getattr(msg, "tool_calls", None) or [])]
            u = resp.usage
            tin = int(getattr(u, "prompt_tokens", 0) or 0)
            tout = int(getattr(u, "completion_tokens", 0) or 0)
            cached = 0
            det = getattr(u, "prompt_tokens_details", None)
            if det is not None:
                cached = int(getattr(det, "cached_tokens", 0) or 0)
            cached = cached or int(getattr(u, "cache_read_input_tokens", 0) or 0)
            created = int(getattr(det, "cache_creation_tokens", 0) or 0) if det is not None else 0
            created = created or int(getattr(u, "cache_creation_input_tokens", 0) or 0)
            cost, known = compute_cost(model, tin, tout, cached, resp, created)
            if not known and model not in self._warned_price:
                self._warned_price.add(model)
                ctx.bus.publish(ctx.run_id, "warning", step_id,
                                message=f"no price for {model}: add it under prices in config/models.yaml")
            finish = str(getattr(resp.choices[0], "finish_reason", None) or "stop")
            if finish == "max_tokens":
                finish = "length"
            return LLMResult(text, tcs, model, tin, tout, cached, cost, finish,
                             _thinking_of(msg) if _is_anthropic(model) else [])
        raise RuntimeError(f"all models failed for role {role}: {last_err}")

    async def _batched(self, model: str, messages: list[dict], max_tokens: int, params: dict,
                       step_id: str | None) -> LLMResult:
        """One call through the Message Batches API, at half price (batchapi.py)."""
        from . import batchapi as BA
        ctx = self.ctx
        req = BA.request(model, messages, min(max_tokens, model_limits(model)["output"]), params)
        deadline = time.time() + float(ctx.limits.get("max_wall_minutes") or 90) * 60
        msg = await BA.run(req, deadline, lambda m: ctx.bus.publish(ctx.run_id, "log", step_id, message=m))
        tin, tout, cached, created = BA.usage_of(msg)
        cost, _ = compute_cost(model, tin, tout, cached, None, created)
        text, thinking = BA.text_of(msg)
        finish = "length" if msg.get("stop_reason") == "max_tokens" else "stop"
        return LLMResult(text, [], model, tin, tout, cached, cost * BA.DISCOUNT, finish, thinking)

    async def repair_json(self, role: str, task: list[dict], bad: LLMResult, error: Exception, schema: dict,
                          step_id: str | None) -> tuple[Any, LLMResult]:
        """A model failed twice to give a valid reply: one stronger model (models.yaml → repair) gets the task,
        the broken reply and the error, only to fix it. If it fails too the step fails: no further attempts."""
        made_by = bad.model.removeprefix("mock:")
        stronger = (models_config().get("repair") or {}).get(made_by)
        if not stronger:
            raise ValueError(f"{made_by} did not return valid JSON and has no stronger model to repair it: {error}")
        self.ctx.bus.publish(self.ctx.run_id, "warning", step_id,
                             message=f"{made_by} could not return a valid reply ({str(error)[:160]}): asking "
                                     f"{stronger} once to fix it")
        # a new conversation for another model: the broken reply as plain text, without its thinking blocks
        # (they are bound to the history that produced them, which is not sent here)
        msgs = [*_without_thinking(task), {"role": "assistant", "content": bad.text or ""}, {
            "role": "user",
            "content": f"The reply above is not valid against the schema: {str(error)[:800]}. Fix it: keep its "
                       "content and facts, correct only what makes it invalid (fill a missing required field from the "
                       "task above). Reply with only the corrected JSON object."}]
        res = await self.call(role, msgs, _schema=schema, model_override=stronger, step_id=step_id)
        try:
            obj = parse_json(res.text)
            validate(obj, schema)
        except Exception as e2:
            raise ValueError(f"no valid JSON: {made_by} failed ({str(error)[:200]}), and so did {stronger} "
                             f"asked to fix it ({str(e2)[:200]}); not retried further") from e2
        return obj, res

    async def call_json(self, role: str, messages: list[dict], schema: dict, **kw: Any) -> tuple[Any, LLMResult]:
        msgs = [dict(m) for m in messages]
        if msgs and msgs[0]["role"] == "system":
            msgs[0]["content"] = str(msgs[0]["content"]) + schema_instruction(schema)
        else:
            msgs.insert(0, {"role": "system", "content": schema_instruction(schema).strip()})
        res = await self.call(role, msgs, _schema=schema, **kw)
        for attempt in range(2):
            try:
                obj = parse_json(res.text)
                validate(obj, schema)
                return obj, res
            except Exception as e:
                if attempt == 1:
                    obj, fixed = await self.repair_json(role, msgs[:2], res, e, schema, kw.get("step_id"))
                    return obj, fixed
                msgs = msgs + [res.message, {
                    "role": "user",
                    "content": f"Your reply was not valid against the schema: {str(e)[:500]}. "
                               "Reply again with only the corrected JSON object.",
                }]
                res = await self.call(role, msgs, _schema=schema, **kw)
        raise AssertionError("unreachable")
