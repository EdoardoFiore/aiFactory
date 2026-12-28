"""Anthropic's Message Batches API for calls that can wait (run limit `batch: true`, set on scheduled runs): the same
request at half price, answered within minutes to hours instead of seconds. Only plain calls go through it (no tools:
an agent's tool loop would wait for every turn), with Anthropic models and the parameters it can carry; anything else,
or a batch that fails, is sent the usual way. A cancelled run cancels its batch."""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

API = "https://api.anthropic.com/v1/messages/batches"
VERSION = "2026-10-21"
POLL_S = 30.0
DISCOUNT = 0.5
PARAMS = {"reasoning_effort", "temperature"}


def eligible(model: str, tools: list | None, params: dict[str, Any], messages: list[dict]) -> bool:
    from .config import endpoint_of
    if not model.startswith("anthropic/") or endpoint_of(model) or tools or set(params) - PARAMS:
        return False
    for m in messages:
        c = m.get("content")
        if m.get("role") not in ("system", "user", "assistant"):
            return False
        if isinstance(c, list) and any(not isinstance(b, dict) or b.get("type") != "text" for b in c):
            return False
        if not isinstance(c, (str, list)):
            return False
    return True


def _blocks(c: Any) -> list[dict[str, Any]]:
    if isinstance(c, str):
        return [{"type": "text", "text": c}]
    return [{k: v for k, v in b.items() if k in ("type", "text", "cache_control")} for b in c]


def request(model: str, messages: list[dict], max_tokens: int, params: dict[str, Any]) -> dict[str, Any]:
    """The Messages API params for one call: system text apart, the shared system prompt cached."""
    system = [b for m in messages if m["role"] == "system" for b in _blocks(m["content"])]
    if system and not any("cache_control" in b for b in system):
        system[-1] = {**system[-1], "cache_control": {"type": "ephemeral"}}
    msgs = [{"role": m["role"], "content": _blocks(m["content"])} for m in messages if m["role"] != "system"]
    p: dict[str, Any] = {"model": model.removeprefix("anthropic/"), "max_tokens": int(max_tokens), "messages": msgs}
    if system:
        p["system"] = system
    if params.get("temperature") is not None:
        p["temperature"] = params["temperature"]
    if params.get("reasoning_effort"):
        p["output_config"] = {"effort": str(params["reasoning_effort"])}
    return p


def _headers() -> dict[str, str]:
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    return {"x-api-key": key, "anthropic-version": VERSION, "content-type": "application/json"}


async def run(params: dict[str, Any], deadline: float, on_status: Any = None,
              client: Any = None) -> dict[str, Any]:
    """Send one request as a batch, wait for it (polling), return its message. Raises on error or past the deadline
    (the batch is then cancelled: nothing is billed for a request not yet processed)."""
    import httpx
    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    bid = None
    try:
        r = await client.post(API, headers=_headers(), json={"requests": [{"custom_id": "c1", "params": params}]})
        r.raise_for_status()
        b = r.json()
        bid = b["id"]
        if on_status:
            on_status(f"batch {bid} inviato")
        while b.get("processing_status") != "ended":
            if time.time() > deadline:
                raise TimeoutError(f"batch {bid} not ended before the run's deadline")
            await asyncio.sleep(POLL_S)
            r = await client.get(f"{API}/{bid}", headers=_headers())
            r.raise_for_status()
            b = r.json()
        r = await client.get(b.get("results_url") or f"{API}/{bid}/results", headers=_headers())
        r.raise_for_status()
        for line in r.text.splitlines():
            if not line.strip():
                continue
            res = json.loads(line).get("result") or {}
            if res.get("type") == "succeeded":
                bid = None  # ended: nothing to cancel
                return res["message"]
            raise RuntimeError(f"batch request {res.get('type')}: {json.dumps(res.get('error'))[:300]}")
        raise RuntimeError("batch ended without a result")
    except BaseException:
        if bid:  # cancelled run, timeout or error while it was still processing: stop it
            try:
                await asyncio.shield(client.post(f"{API}/{bid}/cancel", headers=_headers()))
            except Exception:  # noqa: BLE001
                pass
        raise
    finally:
        if own:
            await client.aclose()


def usage_of(msg: dict[str, Any]) -> tuple[int, int, int, int]:
    """(prompt tokens with the cached ones, output, cache read, cache written)."""
    u = msg.get("usage") or {}
    read, created = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
    return int(u.get("input_tokens") or 0) + read + created, int(u.get("output_tokens") or 0), read, created


def text_of(msg: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    text = "".join(b.get("text", "") for b in msg.get("content") or [] if b.get("type") == "text")
    thinking = [b for b in msg.get("content") or [] if b.get("type") in ("thinking", "redacted_thinking")]
    return text, thinking
