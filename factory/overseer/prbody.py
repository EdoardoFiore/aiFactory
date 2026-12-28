"""The body of a pull request for a conversation's delivery: what was done and how the factory checked it (the
project's checks, the reviews, the install trial, the verifier), written by the factory from its own records, not
by the agent. GitHub caps a body at 65536 characters: each part is trimmed to fit."""
from __future__ import annotations

from typing import Any

MAX = 60000


def _lines(xs: list[Any], bullet: str = "- ") -> str:
    return "\n".join(f"{bullet}{str(x).strip()}" for x in xs if str(x).strip())


def delivery_body(conv: dict[str, Any], agent_body: str = "") -> str:
    """The latest delivery of the conversation as a Markdown PR body; the agent's own text (if any) first."""
    from .tasks import result_of
    d = next((i for i in reversed(conv.get("items") or []) if i.get("kind") == "delivery"), None)
    if not d:
        return agent_body or f"Branch `{conv.get('branch')}`."
    parts: list[str] = []
    if agent_body.strip():
        parts.append(agent_body.strip())
    parts.append("## Consegna\n\n" + str(d.get("summary") or "").strip())
    if d.get("claims"):
        parts.append("### Cosa fa\n\n" + _lines(d["claims"]))
    if d.get("criteria"):
        parts.append("### Criteri di accettazione\n\n" + _lines(d["criteria"], "- [x] "))
    checks = d.get("checks") or []
    v = d.get("verify") or {}
    gate = [f"Commit verificato: `{str(d.get('head') or '')[:12]}` (commit successivi a questo non sono stati verificati)"]
    if checks:
        gate.append("Controlli del progetto e prova di installazione:\n\n```\n" + "\n".join(checks)[:6000] + "\n```")
    if v:
        gate.append(f"Verificatore indipendente: **{v.get('verdict', '?')}**" + (f" · {v.get('summary')}" if v.get("summary") else ""))
    parts.append("## Come l'ha verificata la factory\n\n" + "\n\n".join(gate))
    reviews = []
    for rid in (d.get("reviews") or [])[:4]:
        rep = result_of(rid, "report")
        if rep:
            reviews.append(str(rep).strip()[:12000])
    if reviews:
        parts.append("## Revisioni\n\n<details><summary>Rilievi dei revisori</summary>\n\n" + "\n\n---\n\n".join(reviews)
                     + "\n\n</details>")
    if d.get("answers"):
        parts.append("### Rilievi respinti, con il motivo\n\n" + _lines(f"{a.get('finding')} → {a.get('reason')}"
                                                                         for a in d["answers"]))
    if d.get("waivers"):
        parts.append("### Controlli saltati, con il motivo\n\n" + _lines(f"{w.get('check')}: {w.get('reason')}"
                                                                         for w in d["waivers"]))
    if d.get("open_points"):
        parts.append("### Punti aperti\n\n" + _lines(d["open_points"]))
    parts.append(f"<sub>Preparata da aiFactory · conversazione «{conv.get('title') or conv.get('id')}» · "
                 f"costo {float(conv.get('spent') or 0) + float(conv.get('tasks_spent') or 0):.2f} $</sub>")
    body = "\n\n".join(parts)
    if len(body) > MAX:
        body = body[:MAX - 40] + "\n\n…(troncato)"
    return body
