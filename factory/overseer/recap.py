"""A conversation that resumes after its prompt cache expired starts a new session from a recap.

Resuming the agent's session re-sends its whole context: once the cache has expired (overseer.cache_ttl, or the
model changed, whose cache another model cannot read) that context is written to the cache again at full price, and
a long session holds hundreds of thousands of tokens. Above `overseer.recap_min_tokens` the factory instead has a
cheap model (role overseer_recap) condense the session's transcript, and the next turn starts a fresh session with
that recap before the user's message. The recap is shown in the chat and counts towards the conversation's budget.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from . import store

MAX_CHARS = 160_000      # transcript text sent to the recap model; the latest part is kept
RESULT_CHARS = 600       # of each tool result
INPUT_CHARS = 300        # of each tool call's input


def settings() -> dict[str, Any]:
    from ..config import limits_config
    o = limits_config().get("overseer") or {}
    return {"min_tokens": int(o.get("recap_min_tokens", 60000) or 0),
            "ttl_s": 3600 if str(o.get("cache_ttl") or "1h") != "5m" else 300}


def transcript(cid: str, session: str) -> Path | None:
    root = store.cdir(cid) / "claude" / "projects"
    found = sorted(root.glob(f"*/{session}.jsonl")) if root.is_dir() else []
    return found[0] if found else None


def _entries(path: Path):
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") in ("user", "assistant") and not d.get("isSidechain"):
                yield d


def context_tokens(path: Path) -> int:
    """The prompt of the session's last call: what resuming it sends again."""
    last = 0
    for d in _entries(path):
        u = (d.get("message") or {}).get("usage") if d["type"] == "assistant" else None
        if u:
            last = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) \
                + int(u.get("cache_creation_input_tokens") or 0)
    return last


def _text(path: Path) -> str:
    out: list[str] = []
    for d in _entries(path):
        content = (d.get("message") or {}).get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for b in content or []:
            t = b.get("type") if isinstance(b, dict) else None
            if t == "text" and b.get("text", "").strip():
                who = "UTENTE" if d["type"] == "user" else "AGENTE"
                out.append(f"{who}: {b['text'].strip()}")
            elif t == "tool_use":
                inp = json.dumps(b.get("input") or {}, ensure_ascii=False)
                out.append(f"[strumento {b.get('name')}] {inp[:INPUT_CHARS]}")
            elif t == "tool_result":
                c = b.get("content")
                if isinstance(c, list):
                    c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                out.append(f"[risultato] {str(c or '')[:RESULT_CHARS]}")
    text = "\n".join(out)
    if len(text) > MAX_CHARS:  # the start (the request) and the latest work
        text = text[:20_000] + "\n[…]\n" + text[-(MAX_CHARS - 20_000):]
    return text


def due(conv: dict[str, Any], model: str) -> tuple[Path, int] | None:
    """The session to condense, if resuming it would rewrite a large expired cache."""
    s = settings()
    sid = conv.get("sdk_session")
    if not sid or not s["min_tokens"]:
        return None
    last = next((e for e in reversed(conv.get("log") or []) if e.get("ended") and e.get("model")), None)
    if not last:
        return None
    expired = time.time() - float(last["ended"]) > s["ttl_s"] or (model and last.get("model") != model)
    path = transcript(conv["id"], sid)
    if not expired or not path:
        return None
    tokens = context_tokens(path)
    return (path, tokens) if tokens >= s["min_tokens"] else None


SYSTEM = """You condense the transcript of a long session between a user and an AI agent that manages a software project,
so the agent can continue in a fresh session from your recap alone. Write in the language of the conversation.
Keep, precisely: what the user asked and decided (with their own constraints and preferences), the project, branch and
paths in play, what has been done and verified (commands, checks, results, commits, deliveries, pull requests), what was
tried and failed and why, open points and the next steps agreed. Keep names, paths, ids, URLs and numbers exactly.
Leave out tool chatter and file contents the agent can read again. Markdown, at most about 1200 words."""


async def make(conv: dict[str, Any], path: Path, db: Any, bus: Any) -> tuple[str, float]:
    """The recap and its cost, from the role overseer_recap under the conversation's budget."""
    from ..assistant import AssistantCtx, QuietBus
    from ..budget import RunBudget
    from ..llm import LLM
    from .service import bus_id
    left = max(0.05, float(conv.get("max_usd") or 10) - float(conv.get("spent") or 0))
    limits = {"max_usd": left, "max_llm_calls": 3, "max_wall_minutes": 10, "warn_ratio": 1.0, "pause_on_warn": False}
    ctx = AssistantCtx(run_id=bus_id(conv["id"]), project_id=conv.get("project_id"), limits=limits, db=db,
                       bus=QuietBus())
    ctx.budget = RunBudget(ctx.run_id, ctx.project_id, limits, db, ctx.bus)
    res = await LLM(ctx).call("overseer_recap", [  # type: ignore[arg-type]
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Titolo della conversazione: {conv.get('title') or ''}\n\nTrascrizione:\n\n{_text(path)}"}])
    return res.text.strip(), float(ctx.budget.spent)


def preface(recap: str) -> str:
    return ("(nota della factory: la sessione precedente è stata chiusa perché la sua cache era scaduta e riprenderla "
            "sarebbe costato la riscrittura di tutto il contesto. Questo è il riassunto di quanto fatto finora; i file, il "
            "branch e le attività sono quelli di prima, rileggili se ti servono dettagli.)\n\n" + recap + "\n\n---\n\n")
