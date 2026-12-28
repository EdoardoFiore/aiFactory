"""Ready-made reports for monitoring, shared by Telegram's commands and the panel's quick commands: what is going
on now (/stato), what went wrong (/errori), what was done today (/oggi). Plain text, Italian."""
from __future__ import annotations

import time
from typing import Any

from ..budget import start_of_day, start_of_month
from ..config import limits_config
from . import store

ST = {"idle": "pronto", "queued": "in coda", "working": "al lavoro", "waiting_user": "attende te",
      "interrupted": "interrotto", "error": "errore"}


def _usd(v: float | None) -> str:
    return f"${float(v or 0):.2f}"


def status(svc: Any) -> str:
    db = svc.db
    g = limits_config().get("global") or {}
    lines = [f"Spesa oggi {_usd(db.spend_since(start_of_day()))} / {_usd(g.get('daily_usd'))} · "
             f"mese {_usd(db.spend_since(start_of_month()))} / {_usd(g.get('monthly_usd'))}"]
    active = [c for c in store.list_all() if c["status"] in ("working", "queued", "waiting_user")]
    if not active:
        lines.append("Nessuna conversazione al lavoro.")
    for c in active[:12]:
        full = store.load(c["id"])
        running = [t for t in full.get("tasks") or [] if t.get("status") == "running"]
        todo = full.get("todos") or []
        done = sum(1 for t in todo if t.get("status") == "completed")
        lines.append(f"• {c['title'][:60]} — {ST.get(c['status'], c['status'])}, {_usd(c.get('spent'))}"
                     + (f", piano {done}/{len(todo)}" if todo else "")
                     + (f", goldfish: {', '.join(t['task'] + (' ' + t['label'][:30] if t.get('label') else '') for t in running)}"
                        if running else ""))
    runs = [r for r in db.list_runs(limit=60) if r["status"] in ("queued", "running", "waiting")]
    if runs:
        lines.append(f"Run attivi: {len(runs)} ({', '.join(sorted({r['pipeline'] for r in runs}))})")
    return "\n".join(lines)


def errors(svc: Any, hours: float = 24) -> str:
    act = svc.activity(since=time.time() - hours * 3600)
    errs = act["errors"]
    if not errs:
        return f"Nessun errore nelle ultime {int(hours)} ore."
    lines = [f"{len(errs)} problemi nelle ultime {int(hours)} ore:"]
    for e in errs[:15]:
        when = time.strftime("%H:%M", time.localtime(e.get("ts") or 0))
        lines.append(f"• {when} {e['title'][:40]} — {e['source']}: {str(e['text'])[:160]}")
    return "\n".join(lines)


def today(svc: Any) -> str:
    act = svc.activity(since=start_of_day())
    t = act["totals"]
    lines = [f"Oggi: {_usd(t['cost'])} (sovrintendente {_usd(t['elephant'])}, goldfish {_usd(t['goldfish'])}) · "
             f"{t['turns']} turni · {t['tasks']} goldfish · {t['deliveries']} consegne · {t['errors']} problemi"]
    for m, u in sorted(act["by_model"].items(), key=lambda kv: -kv[1]["cost"])[:6]:
        lines.append(f"  {m.split('/')[-1]}: {_usd(u['cost'])}")
    for k, v in sorted(act["by_task"].items(), key=lambda kv: -kv[1]["count"]):
        lines.append(f"  {k} × {v['count']}: {_usd(v['cost'])}" + (f", {v['failed']} falliti" if v["failed"] else ""))
    for c in act["conversations"][:8]:
        lines.append(f"• {c['title'][:50]}: {_usd(c['spent'])}, {c['turns']} turni, {c['tasks']} goldfish, "
                     f"{c['commits']} commit" + (", consegnato" if c["delivered"] else ""))
    return "\n".join(lines)


def period(svc: Any, days: int = 1) -> str:
    """Spend, work and problems since the start of today (days=1) or over the last `days` days."""
    since = start_of_day() if days <= 1 else time.time() - days * 86400
    act = svc.activity(since=since)
    t = act["totals"]
    lines = [f"Spesa {_usd(t['cost'])}: sovrintendente {_usd(t['elephant'])}, goldfish {_usd(t['goldfish'])}",
             f"{t['turns']} turni · {t['tasks']} goldfish · {t['deliveries']} consegne · {t['errors']} problemi"]
    for k, v in sorted(act["by_task"].items(), key=lambda kv: -kv[1]["cost"])[:8]:
        lines.append(f"  {k} × {v['count']}: {_usd(v['cost'])}" + (f", {v['failed']} falliti" if v["failed"] else ""))
    for c in act["conversations"][:8]:
        lines.append(f"• {c['title'][:40]}: {_usd(c['spent'])}" + (", consegnato" if c["delivered"] else ""))
    return "\n".join(lines)


REPORTS = {"stato": status, "errori": errors, "oggi": today}
