"""The requirements ledger of a run: each clause of the request with its state and the proof behind it.

Adapted from the TASKS.md build-ledger format (github.com/taskade/tasks.md, Apache-2.0): a clause starts
OPEN and leaves it only with evidence; a choice the run made by itself is DEFAULTED (and says which
default); what only the user can supply is DECLARED (and says what is missing). Unlike a model's own
summary, the evidence is checked here against what actually ran in the run:

- `gate:<name>`   a deterministic gate of this run that passed (name as in the gates summary)
- `cmd:<n>`       command n run by the agent in the sandbox, exit code 0
- `check:<step>`  a verification step of the pipeline (shell step, e.g. a reproduction test) that passed
- `test:<name>`   a test name that appears in the output of a gate, command or check that passed
- `file:<path>`   a file changed by the run: proof that something exists, never that it works

A clause of kind `behaves` (something happens) needs observed evidence; `exists` (something is there)
may rest on a changed file. A BUILT claim without valid evidence goes back to OPEN; a `behaves` clause
proved only by files is WRITTEN (written, not observed). `complete` only when every clause is BUILT or
DEFAULTED. The ledger is saved in the run directory (ledger.json, LEDGER.md) for the report, the panel
and the plan supervisor.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

STATES = ("OPEN", "BUILT", "WRITTEN", "DEFAULTED", "DECLARED")
LABEL = {"OPEN": "aperto", "BUILT": "fatto, con prova", "WRITTEN": "scritto, non osservato",
         "DEFAULTED": "default scelto", "DECLARED": "serve l'utente"}
MAX_CLAUSES = 30


def clauses(items: Any) -> list[str]:
    """Clauses from a list of strings (acceptance criteria, a request…): trimmed, deduplicated, capped."""
    if isinstance(items, str):
        items = [items]
    out: list[str] = []
    for x in items or []:
        s = " ".join(str(x.get("text") if isinstance(x, dict) else x).split())[:400]
        if s and s not in out:
            out.append(s)
    return out[:MAX_CLAUSES]


def evidence_index(gates: Any, commands: list[dict] | None, observed: dict | None,
                   changed: list[str] | None) -> dict[str, Any]:
    """What the run observed, by reference: only passing results count as proof."""
    idx: dict[str, Any] = {"gate": {}, "cmd": {}, "check": {}, "files": set(changed or []), "texts": []}
    for r in (gates or {}).get("results", []) if isinstance(gates, dict) else []:
        if r.get("skipped"):
            continue
        idx["gate"][str(r.get("gate"))] = bool(r.get("ok"))
        if r.get("ok"):
            idx["texts"].append(str(r.get("output") or ""))
    for c in commands or []:
        idx["cmd"][str(c.get("n"))] = c.get("code") == 0 and not c.get("timed_out")
        if idx["cmd"][str(c.get("n"))]:
            idx["texts"].append(str(c.get("output") or ""))
    for name, r in (observed or {}).items():
        if isinstance(r, dict) and not r.get("skipped"):
            idx["check"][str(name)] = bool(r.get("ok"))
            if r.get("ok"):
                idx["texts"].append(str(r.get("output") or ""))
    return idx


def _ref_ok(ref: str, idx: dict[str, Any]) -> tuple[bool, bool, str]:
    """(valid, observed, why not) for one evidence reference."""
    kind, _, val = ref.partition(":")
    kind, val = kind.strip().lower(), val.strip()
    if not val:
        return False, False, f"«{ref}» senza valore"
    if kind in ("gate", "cmd", "check"):
        table = idx[kind]
        if val not in table:
            return False, False, f"{kind} «{val}» non è stato eseguito in questo run"
        return (True, True, "") if table[val] else (False, False, f"{kind} «{val}» è fallito")
    if kind == "test":
        return (True, True, "") if any(val in t for t in idx["texts"]) else \
            (False, False, f"il test «{val}» non compare nell'output di nulla che sia passato")
    if kind == "file":
        v = val.lstrip("./")
        return (True, False, "") if v in idx["files"] else (False, False, f"il file «{val}» non è cambiato")
    return False, False, f"prova di tipo sconosciuto «{ref}»"


def check(items: list[str], claims: Any, idx: dict[str, Any]) -> dict[str, Any]:
    by_text: dict[str, dict] = {}
    by_n: dict[int, dict] = {}
    for c in claims or []:
        if isinstance(c, dict) and c.get("clause"):
            key = " ".join(str(c["clause"]).split())[:400]
            m = re.match(r"R(\d+)\b", key)
            if m:
                by_n.setdefault(int(m.group(1)), c)
            by_text.setdefault(key, c)
    rows = []
    for i, text in enumerate(items):
        c = by_n.get(i + 1) or by_text.get(text) or next((v for k, v in by_text.items() if k[:60] == text[:60]), None) or {}
        state = str(c.get("state") or "OPEN").upper()
        state = state if state in STATES else "OPEN"
        kind = "exists" if str(c.get("kind") or "").lower() == "exists" else "behaves"
        refs = [str(r) for r in (c.get("evidence") or []) if str(r).strip()][:8]
        note = str(c.get("note") or "")[:500]
        problems: list[str] = []
        if state in ("BUILT", "WRITTEN"):
            good = [(r, *_ref_ok(r, idx)) for r in refs]
            valid = [g for g in good if g[1]]
            problems = [g[3] for g in good if not g[1]]
            if not valid:
                state = "OPEN"
                problems.append("nessuna prova valida")
            elif kind == "behaves" and not any(g[2] for g in valid):
                state = "WRITTEN"
            else:
                state = "BUILT"
            refs = [g[0] for g in valid]
        elif state == "DEFAULTED" and not note:
            state, problems = "OPEN", ["default non indicato"]
        elif state == "DECLARED" and not note:
            state, problems = "OPEN", ["non dice cosa serve all'utente"]
        rows.append({"n": i + 1, "clause": text, "state": state, "kind": kind, "evidence": refs, "note": note,
                     "problems": problems})
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in STATES}
    done = counts["BUILT"] + counts["DEFAULTED"]
    return {"clauses": rows, "counts": counts, "done": done, "total": len(rows),
            "complete": bool(rows) and done == len(rows),
            "open": [r["clause"] for r in rows if r["state"] in ("OPEN", "WRITTEN")],
            "declared": [f"{r['clause']}: {r['note']}" for r in rows if r["state"] == "DECLARED"],
            "summary": summary_line(rows, counts, done)}


def summary_line(rows: list[dict], counts: dict[str, int], done: int) -> str:
    if not rows:
        return "nessun requisito"
    extra = [f"{counts[s]} {LABEL[s]}" for s in ("WRITTEN", "OPEN", "DECLARED") if counts[s]]
    return f"requisiti {done}/{len(rows)} con prova" + (f" ({', '.join(extra)})" if extra else "")


def markdown(ledger: dict[str, Any], title: str = "") -> str:
    lines = [f"# Requisiti{(' — ' + title) if title else ''}", "", f"{ledger['summary']}", ""]
    for r in ledger["clauses"]:
        tail = ""
        if r["evidence"]:
            tail = " — prove: " + ", ".join(f"`{e}`" for e in r["evidence"])
        if r["note"]:
            tail += f" — {r['note']}"
        if r["problems"]:
            tail += " — ⚠ " + "; ".join(r["problems"])
        lines.append(f"- {r['clause']}: **{r['state']}** ({LABEL[r['state']]}){tail}")
    return "\n".join(lines) + "\n"


def save(run_dir: Path, ledger: dict[str, Any], title: str = "") -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "ledger.json").write_text(json.dumps({**ledger, "at": time.time()}, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    (run_dir / "LEDGER.md").write_text(markdown(ledger, title), encoding="utf-8")


def load(run_dir: Path) -> dict[str, Any] | None:
    try:
        return json.loads((run_dir / "ledger.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# -- commands the agents ran: evidence `cmd:<n>` ------------------------------------------------
def save_commands(run_dir: Path, step_id: str, commands: list[dict]) -> None:
    if not commands:
        return
    d = run_dir / "commands"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{_safe(step_id)}.json").write_text(json.dumps(commands[-60:], ensure_ascii=False), encoding="utf-8")


def load_commands(dirs: list[Path], step: str) -> list[dict]:
    """The latest command log of the agent step named `step` (its last loop round), in the first directory
    that has one (the run's own, then the run it resumed)."""
    for base in dirs:
        d = base / "commands"
        if not d.is_dir():
            continue
        files = [f for f in d.glob("*.json") if f.stem == step or f.stem.endswith("." + step)
                 or f.stem.split(".")[-1] == step]
        if files:
            try:
                return json.loads(max(files, key=lambda f: f.stat().st_mtime).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
    return []


def record(commands: list[dict], cmd: str, res: dict[str, Any]) -> None:
    commands.append({"n": len(commands) + 1, "cmd": cmd[:500], "code": res.get("code"),
                     "timed_out": bool(res.get("timed_out")), "output": str(res.get("output") or "")[-1500:]})


def _safe(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in s)[:120]
