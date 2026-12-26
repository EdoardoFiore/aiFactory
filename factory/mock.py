"""Offline mock provider: deterministic fake replies, for tests and UI demos without API cost."""
from __future__ import annotations

import asyncio
import json
import random
import re
from typing import Any


def from_schema(schema: dict[str, Any] | None, name: str = "value", depth: int = 0) -> Any:
    if not schema or depth > 6:
        return f"mock {name}"
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), t[0])
    if t == "object" or "properties" in schema:
        return {k: from_schema(v, k, depth + 1) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        n = max(1, int(schema.get("minItems", 1)))
        return [from_schema(schema.get("items") or {}, name, depth + 1) for _ in range(n)]
    if t in ("integer", "number"):
        return schema.get("minimum", 1)
    if t == "boolean":
        return False
    return f"mock {name}"


def _chars(messages: list[dict]) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            n += len(c)
        elif isinstance(c, list):
            n += sum(len(str(x.get("text", ""))) for x in c if isinstance(x, dict))
    return n


async def respond(role: str, messages: list[dict], tools: list[dict] | None,
                  schema: dict | None) -> dict[str, Any]:
    await asyncio.sleep(random.uniform(0.15, 0.6))
    if role == "assistant" and tools:
        return _assistant(messages)
    if role == "detector" and schema:
        prompt = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        mk = "### `Makefile`" in prompt
        obj = {"sandbox_image": "python:3.12-slim", "install_command": "pip install -q -e . pytest",
               "test_command": "make test" if mk else "pytest -q", "lint_command": "", "typecheck_command": "",
               "components": [], "confidence": "medium", "notes": ["simulated proposal"],
               "evidence": [{"field": "test_command", "file": "Makefile" if mk else "pyproject.toml",
                             "why": "simulated"}]}
        return {"text": json.dumps(obj), "tool_calls": [], "tokens_in": _chars(messages) // 4 + 50, "tokens_out": 120}
    tool_turns = sum(1 for m in messages if m.get("role") == "tool")
    tool_calls: list[dict] = []
    text = ""
    if tools and tool_turns < 1:
        names = [t["function"]["name"] for t in tools]
        pick = next((n for n in ("http_request", "list_dir", "read_file", "search", "web_search") if n in names),
                    names[0])
        args = {"list_dir": {"path": "."}, "read_file": {"path": "README.md"},
                "search": {"pattern": "TODO"}, "web_search": {"query": "mock query"}}.get(pick, {})
        if pick == "http_request":
            prompt = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
            m = re.search(r"Connection id: ([a-z0-9-]+)", prompt)
            if not m:
                pick, args = "list_connections", {}
            else:
                args = {"connection": m.group(1), "method": "GET", "path": "", "query": "$top=2",
                        "purpose": "simulated first read"}
        tool_calls = [{"id": f"mock_{random.randrange(1 << 30):x}", "name": pick, "arguments": json.dumps(args)}]
    elif schema:
        obj = from_schema(schema)
        if isinstance(obj, dict) and "requirements" in (schema.get("properties") or {}):
            # a simulated run cannot prove anything: each clause of the ledger takes a stated default
            prompt = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
            obj["requirements"] = [{"clause": f"R{n}", "state": "DEFAULTED", "kind": "behaves", "evidence": [],
                                    "note": "simulazione: nessuna prova reale"}
                                   for n in re.findall(r"^R(\d+)\. ", prompt, re.M)]
        text = json.dumps(obj, ensure_ascii=False)
    else:
        last = next((m for m in reversed(messages) if m.get("role") == "user"), {})
        c = last.get("content", "")
        c = c if isinstance(c, str) else json.dumps(c)[:400]
        text = f"[mock {role}] Simulated reply.\n\n> {c[:300].strip()}"
    return {
        "text": text,
        "tool_calls": tool_calls,
        "tokens_in": _chars(messages) // 4 + 50,
        "tokens_out": len(text) // 4 + 40,
    }


def _assistant(messages: list[dict]) -> dict[str, Any]:
    """A scripted setup wizard: read the state, ask one question, propose a simulated run, then explain."""
    def call(name: str, args: dict) -> list[dict]:
        return [{"id": f"mock_{random.randrange(1 << 30):x}", "name": name, "arguments": json.dumps(args)}]

    last = messages[-1] if messages else {}
    asked = any(tc.get("function", {}).get("name") == "ask_user" or tc.get("name") == "ask_user"
                for m in messages for tc in (m.get("tool_calls") or []))
    text, tcs = "", []
    if last.get("role") == "user" and str(last.get("content", "")).startswith("I approved"):
        text = ("[mock] Fatto. Il run è partito in simulazione: seguilo nella scheda **Run**. "
                "Quando arriva a un punto di approvazione te lo chiedo lì.")
    elif last.get("role") == "user":
        tcs = call("overview", {})
    elif last.get("role") == "tool" and last.get("name") == "overview":
        try:
            ov = json.loads(last.get("content") or "{}")
        except ValueError:
            ov = {}
        projects = ov.get("projects") or []
        if not projects:
            text = ("[mock] Non c'è ancora nessun progetto. Aggiungine uno da **Progetti** (cartella locale o clone "
                    "da GitHub) e poi riscrivimi.")
        elif not asked:
            tcs = call("ask_user", {"question": "Su quale progetto vuoi lavorare e cosa ti serve per primo?",
                                    "options": [f"Onboarding di {p['name']}" for p in projects[:3]]
                                    + ["Una nuova feature"]})
        else:
            p = projects[0]
            text = (f"[mock] Propongo di partire dall'onboarding di **{p['name']}**: gli agenti studiano il codice "
                    "e scrivono PROJECT.md, comandi e threat model. In simulazione non costa nulla.")
            tcs = call("propose_run", {"title": f"Onboarding di {p['name']}", "explanation": "Primo passo per il progetto.",
                                       "pipeline": "onboarding", "project_id": p["id"], "inputs_json": "{}",
                                       "simulate": True})
    else:
        text = "[mock] Ok. Dimmi come vuoi proseguire."
    return {"text": text, "tool_calls": tcs, "tokens_in": _chars(messages) // 4 + 50, "tokens_out": len(text) // 4 + 40}
