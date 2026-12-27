"""Cost report from the usage table (real calls only, mock=0): by pipeline, by role and model, by run.

    .venv/bin/python scripts/usage_report.py [--db data/factory.db] [--since YYYY-MM-DD] [--until YYYY-MM-DD]

Prints Markdown. Save one as a baseline and compare a later report against it: the per-run figures
(cost per run of each pipeline, cost per call of each role) are the ones to compare, since the number
of runs changes between periods. The database is opened read-only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ts(day: str | None) -> float | None:
    return dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp() if day else None


def _table(rows: list[sqlite3.Row], cols: list[str]) -> str:
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if r[c] is None else f"{r[c]:,.3f}" if isinstance(r[c], float)
                                     else f"{r[c]:,}" if isinstance(r[c], int) else str(r[c]) for c in cols) + " |")
    return "\n".join(out)


def report(db: Path, since: str | None = None, until: str | None = None) -> str:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    where, args = ["u.mock=0"], []
    if since:
        where.append("u.ts>=?")
        args.append(_ts(since))
    if until:
        where.append("u.ts<?")
        args.append(_ts(until) + 86400)
    w = " AND ".join(where)
    q = lambda sql: con.execute(sql.replace("{W}", w), args).fetchall()  # noqa: E731
    tot = q("SELECT COUNT(*) calls, COALESCE(SUM(cost_usd),0) usd, MIN(ts) a, MAX(ts) b, COUNT(DISTINCT run_id) runs "
            "FROM usage u WHERE {W}")[0]
    if not tot["calls"]:
        return "No real (mock=0) usage in the period.\n"
    day = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    parts = [f"# Usage report ({day(tot['a'])} → {day(tot['b'])} UTC)\n",
             f"{tot['calls']:,} real calls, ${tot['usd']:.3f}. `(no run)`: calls whose run id has no run row "
             "(setup assistant sessions, detection, plan supervisor, deleted runs).\n",
             "Tokens: `in` is the whole prompt including `cached` reads; `max_in` is the largest single prompt.\n"]
    parts.append("## By pipeline\n")
    parts.append(_table(q(
        "SELECT COALESCE(r.pipeline,'(no run)') pipeline, COUNT(DISTINCT u.run_id) runs, COUNT(*) calls, "
        "SUM(u.cost_usd) usd, SUM(u.cost_usd)/MAX(COUNT(DISTINCT u.run_id),1) usd_per_run, SUM(u.tokens_in) tin, "
        "SUM(u.cached_in) cached, SUM(u.tokens_out) tout FROM usage u LEFT JOIN runs r ON r.id=u.run_id "
        "WHERE {W} GROUP BY 1 ORDER BY usd DESC"),
        ["pipeline", "runs", "calls", "usd", "usd_per_run", "tin", "cached", "tout"]))
    parts.append("\n## By role and model\n")
    parts.append(_table(q(
        "SELECT u.role, u.model, COUNT(*) calls, SUM(u.cost_usd) usd, SUM(u.cost_usd)/COUNT(*) usd_per_call, "
        "SUM(u.tokens_in) tin, SUM(u.cached_in) cached, SUM(u.tokens_out) tout, MAX(u.tokens_in) max_in "
        "FROM usage u WHERE {W} GROUP BY 1,2 ORDER BY usd DESC"),
        ["role", "model", "calls", "usd", "usd_per_call", "tin", "cached", "tout", "max_in"]))
    parts.append("\n## By pipeline, role and model\n")
    parts.append(_table(q(
        "SELECT COALESCE(r.pipeline,'(no run)') pipeline, u.role, u.model, COUNT(*) calls, SUM(u.cost_usd) usd "
        "FROM usage u LEFT JOIN runs r ON r.id=u.run_id WHERE {W} GROUP BY 1,2,3 ORDER BY 1, usd DESC"),
        ["pipeline", "role", "model", "calls", "usd"]))
    parts.append("\n## Prompt size of cheap models (price tiers)\n")
    parts.append(_table(q(
        "SELECT u.model, COUNT(*) calls, SUM(u.tokens_in>100000) over_100k, SUM(u.tokens_in BETWEEN 70000 AND 100000) "
        "k70_100k, MAX(u.tokens_in) max_in FROM usage u WHERE {W} AND (u.model LIKE '%haiku%' OR u.model LIKE '%flash%') "
        "GROUP BY 1"), ["model", "calls", "over_100k", "k70_100k", "max_in"]))
    parts.append("\n## By run\n")
    parts.append(_table(q(
        "SELECT u.run_id run, r.pipeline, r.status, COUNT(*) calls, SUM(u.cost_usd) usd FROM usage u "
        "JOIN runs r ON r.id=u.run_id WHERE {W} GROUP BY 1 ORDER BY MIN(u.ts)"),
        ["run", "pipeline", "status", "calls", "usd"]))
    return "\n".join(parts) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(ROOT / "data" / "factory.db"))
    ap.add_argument("--since")
    ap.add_argument("--until")
    a = ap.parse_args()
    sys.stdout.write(report(Path(a.db), a.since, a.until))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
