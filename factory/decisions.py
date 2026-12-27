"""Everything that waits for the user, in one shape, wherever it comes from: a run's approval or questions,
a plan's question or proposed step, a proposal or question of the setup assistant.

Each decision: {id, source, kind, title, text, options, form?, run_id?, plan_id?, session_id?,
project_id?, created_at, where}. `options` are the buttons ({id, label, style}); `form` says what else an
answer carries (questions: the run's question list; text: a free answer). The panel, Telegram and the
assistant list them from here and answer through `decide`, which hands the answer to the part that owns
it (runner, plans, assistant): one list, one way to answer, the same everywhere.
"""
from __future__ import annotations

import json
from typing import Any

APPROVE = [{"id": "approve", "label": "Approva", "style": "primary"}, {"id": "reject", "label": "Rifiuta", "style": "bad"}]


def _project_name(db: Any, pid: str | None) -> str:
    return ((db.get_project(pid) if pid else None) or {}).get("name", "")


def pending(db: Any, plans: Any = None, assistant: Any = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for a in db.pending_approvals():
        run = db.get_run(a["run_id"]) or {}
        proj = _project_name(db, run.get("project_id"))
        title = f"{run.get('pipeline', '?')}" + (f" · {proj}" if proj else "")
        base = {"source": "run", "run_id": a["run_id"], "project_id": run.get("project_id"),
                "created_at": a.get("created_at"), "where": f"#runs/{a['run_id']}", "step_id": a["step_id"]}
        if a.get("kind") == "questions":
            qs = (a.get("payload") or {}).get("questions") or []
            out.append({**base, "id": f"run:{a['run_id']}:{a['step_id']}", "kind": "questions",
                        "title": f"Domande · {title}", "text": a.get("message") or "",
                        "options": [{"id": "answer", "label": "Rispondi", "style": "primary"},
                                    {"id": "delegate", "label": "Decidi tu (opzioni consigliate)", "style": ""}],
                        "form": {"type": "questions", "questions": qs}})
        else:
            budget = a["step_id"] == "budget"
            out.append({**base, "id": f"run:{a['run_id']}:{a['step_id']}", "kind": "budget" if budget else "approval",
                        "title": ("Budget · " if budget else "Approvazione · ") + title, "text": a.get("message") or "",
                        "options": [{"id": "approve", "label": "Continua" if budget else "Approva", "style": "primary"},
                                    {"id": "reject", "label": "Ferma" if budget else "Rifiuta", "style": "bad"}],
                        "form": {"type": "note"}})
    if plans is not None:
        from .plans import PLAN_END
        for p in plans.list(100):
            if p.get("status") in PLAN_END:
                continue
            base = {"source": "plan", "plan_id": p["id"], "project_id": p.get("project_id"), "where": "#plans"}
            q = p.get("question")
            if q:
                opts = [{"id": f"opt:{i}", "label": o, "style": ""} for i, o in enumerate(q.get("options") or [])]
                out.append({**base, "id": f"plan:{p['id']}:question", "kind": "plan_question",
                            "title": f"Piano · {p['title']}", "text": q["text"], "created_at": q.get("at"),
                            "options": opts + [{"id": "answer", "label": "Rispondi", "style": "primary"}],
                            "form": {"type": "text"}})
            for s in p.get("steps") or []:
                if s.get("status") == "proposed":
                    out.append({**base, "id": f"plan:{p['id']}:step:{s['id']}", "kind": "plan_step",
                                "title": f"Passo proposto · {p['title']}",
                                "text": f"«{s['title']}» ({s['pipeline']})\n\n" + str(s.get("why") or s.get("note") or ""),
                                "created_at": s.get("proposed_at") or p.get("created_at"), "options": APPROVE})
    if assistant is not None:
        for row in assistant.db.query("SELECT id,title,data FROM assistant_sessions ORDER BY updated_at DESC LIMIT 50"):
            try:
                data = json.loads(row["data"] or "{}")
            except ValueError:
                continue
            if data.get("busy"):
                continue
            for it in data.get("items") or []:
                if it.get("status") != "pending" or it.get("type") not in ("proposal", "question"):
                    continue
                base = {"source": "assistant", "session_id": row["id"], "card_id": it["id"], "created_at": it.get("ts"),
                        "where": "#assistant"}
                if it["type"] == "question":
                    opts = [{"id": f"opt:{i}", "label": str(o), "style": ""} for i, o in enumerate(it.get("options") or [])]
                    out.append({**base, "id": f"asst:{row['id']}:{it['id']}", "kind": "assistant_question",
                                "title": f"Assistente · {row.get('title') or ''}",
                                "text": ((it.get("details") or "") + "\n\n" + (it.get("question") or "")).strip(),
                                "options": opts + [{"id": "answer", "label": "Rispondi", "style": "primary"}],
                                "form": {"type": "text"}})
                else:
                    out.append({**base, "id": f"asst:{row['id']}:{it['id']}", "kind": "proposal",
                                "title": it.get("title") or "Proposta", "text": it.get("explanation") or "",
                                "proposal": it.get("kind"), "options": APPROVE, "form": {"type": "note"}})
    out += _chat_cards()
    out.sort(key=lambda d: float(d.get("created_at") or 0))
    return out


def _chat_cards() -> list[dict[str, Any]]:
    """Cards of the chat waiting for the user (questions, plan, action): answered in the chat itself."""
    from .overseer import store
    out = []
    for c in store.list_all()[:60]:
        if c.get("status") != "waiting_user":
            continue
        try:
            full = store.load(c["id"])
        except (KeyError, ValueError, OSError):
            continue
        for it in full["items"][-40:]:
            if it.get("kind") != "card" or it.get("answered"):
                continue
            kind = it.get("card") or "questions"
            title = {"questions": "Domande", "plan": "Piano da avviare", "action": "Azione da approvare"}.get(kind, kind)
            out.append({"source": "chat", "id": f"chat:{c['id']}:{it['id']}", "kind": f"chat_{kind}",
                        "title": f"{title} · {c['title']}", "created_at": it.get("ts"), "where": f"#chat/{c['id']}",
                        "text": str(it.get("intro") or it.get("why") or "")[:500], "options": [], "form": {"type": "none"}})
    return out


async def decide(did: str, body: dict[str, Any], runner: Any, plans: Any = None, assistant: Any = None,
                 via: str = "pannello") -> dict[str, Any]:
    """Answer one decision. body: {option, note?, answers?, value?}."""
    opt = str(body.get("option") or "")
    note = str(body.get("note") or "")[:2000] or None
    parts = did.split(":")
    if parts[0] == "run" and len(parts) >= 3:
        rid, sid = parts[1], ":".join(parts[2:])
        if opt in ("answer", "delegate"):
            ok = runner.answer(rid, sid, {} if opt == "delegate" else dict(body.get("answers") or {}),
                               False, note, via=via)
        elif opt in ("approve", "reject"):
            ok = runner.decide(rid, sid, opt, note)
        else:
            raise ValueError("opzione sconosciuta")
        if not ok:
            raise LookupError("questa decisione non è più in attesa")
        return {"ok": True}
    if parts[0] == "plan" and plans is not None and len(parts) >= 3:
        pid = parts[1]
        if parts[2] == "question":
            plan = plans.get(pid)
            q = plan.get("question") or {}
            if opt.startswith("opt:"):
                i = int(opt[4:])
                text = (q.get("options") or [])[i] if i < len(q.get("options") or []) else ""
            else:
                text = str(body.get("value") or "").strip()
            if not text:
                raise ValueError("risposta vuota")
            await plans.answer(pid, text, f" via {via}")
            return {"ok": True}
        if parts[2] == "step" and len(parts) == 4 and opt in ("approve", "reject"):
            await plans.approve_step(pid, parts[3], opt == "approve", f" via {via}")
            return {"ok": True}
    if parts[0] == "asst" and assistant is not None and len(parts) == 3:
        sid, card = parts[1], parts[2]
        if opt.startswith("opt:") or opt == "answer":
            s = assistant.get(sid)
            it = next((x for x in s["items"] if x["id"] == card), {})
            value = (it.get("options") or [])[int(opt[4:])] if opt.startswith("opt:") else str(body.get("value") or "")
            assistant.answer(sid, card, {"value": value})
        elif opt in ("approve", "reject"):
            assistant.answer(sid, card, {"action": opt, "note": note or ""})
        else:
            raise ValueError("opzione sconosciuta")
        return {"ok": True}
    raise LookupError("decisione sconosciuta")
