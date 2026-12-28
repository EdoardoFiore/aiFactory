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


# -- detailed views: the monitor (now) and the summary (a period), one section at a time ---------------------

def _ago(ts: float | None) -> str:
    if not ts:
        return "?"
    return _dur(time.time() - float(ts))


def _dur(s: float | None) -> str:
    s = int(max(0, float(s or 0)))
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}" if s < 86400 \
        else f"{s // 86400}g{(s % 86400) // 3600}h"


def _tok(n: float | None) -> str:
    n = float(n or 0)
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(int(n))


def _by_short(by_model: dict[str, dict]) -> dict[str, dict]:
    """The same model under its provider's prefix and without it, counted once."""
    out: dict[str, dict] = {}
    for m, u in by_model.items():
        t = out.setdefault(m.split("/")[-1], {"cost": 0.0, "tokens_in": 0, "tokens_out": 0, "calls": 0})
        for k in t:
            t[k] += u.get(k) or 0
    return out


def _lim(run: dict) -> dict:
    import json
    try:
        return json.loads(run.get("limits") or "{}") if isinstance(run.get("limits"), str) else (run.get("limits") or {})
    except ValueError:
        return {}


def _active_runs(svc: Any) -> list[dict]:
    return [r for r in svc.db.list_runs(limit=80) if r["status"] in ("queued", "running", "waiting")]


def _sweep() -> dict | None:
    try:
        from .. import api
        return getattr(api.S, "janitor_report", None)
    except Exception:  # noqa: BLE001 - no API in this process
        return None


def overview(svc: Any, docker: dict | None = None) -> str:
    from .. import llm as L
    db = svc.db
    g = limits_config().get("global") or {}
    day, month = db.spend_since(start_of_day()), db.spend_since(start_of_month())
    convs = store.list_all()
    by_st: dict[str, int] = {}
    for c in convs:
        by_st[c["status"]] = by_st.get(c["status"], 0) + 1
    runs = _active_runs(svc)
    gold = [r for r in runs if _lim(r).get("conversation")]
    jobs = svc.jobs.list(limit=30, active=True) if getattr(svc, "jobs", None) else []
    lines = [f"Spesa oggi  {_usd(day)} / {_usd(g.get('daily_usd'))} ({100 * day / max(1e-9, float(g.get('daily_usd') or 1)):.0f}%)",
             f"Spesa mese  {_usd(month)} / {_usd(g.get('monthly_usd'))}",
             "",
             "Conversazioni  " + (", ".join(f"{n} {ST.get(s, s)}" for s, n in sorted(by_st.items(), key=lambda kv: kv[0] != "working"))
                                  or "nessuna"),
             f"Goldfish attivi  {len(gold)}" + (f" ({', '.join(sorted({r['pipeline'] for r in gold}))})" if gold else ""),
             f"Altri run      {len(runs) - len(gold)}",
             f"Chiamate LLM in corso  {len(L.INFLIGHT)}",
             f"Attività in corso  {len(jobs)}" + (f" ({', '.join(j['kind'] for j in jobs[:4])})" if jobs else "")]
    if docker is not None:
        cs = [c for c in docker.get("containers") or [] if c.get("state") == "running"]
        kinds: dict[str, int] = {}
        for c in cs:
            kinds[c.get("kind") or "altro"] = kinds.get(c.get("kind") or "altro", 0) + 1
        lines.append(f"Container attivi  {len(cs)}" + (f" ({', '.join(f'{n} {k}' for k, n in kinds.items())})" if kinds else "")
                     if docker.get("available") else "Docker  non raggiungibile")
    sw = _sweep()
    if sw:
        lines.append(f"Ultima pulizia  {_ago(sw.get('at'))} fa: {len(sw.get('containers') or [])} container, "
                     f"{len(sw.get('workspaces') or [])} copie di lavoro, {len(sw.get('images') or [])} immagini")
    return "\n".join(lines)


def conversations_now(svc: Any) -> str:
    rows = [c for c in store.list_all() if c["status"] in ("working", "queued", "waiting_user", "error", "interrupted")]
    if not rows:
        rows = store.list_all()[:5]
        head = "Nessuna conversazione al lavoro. Le ultime:"
    else:
        head = f"{len(rows)} conversazioni attive:"
    lines = [head]
    for c in rows[:8]:
        try:
            full = store.load(c["id"])
        except (KeyError, ValueError, OSError):
            continue
        proj = svc.db.get_project(full["project_id"]) if full.get("project_id") else None
        todo = full.get("todos") or []
        done = sum(1 for t in todo if t.get("status") == "completed")
        last = next((i for i in reversed(full["items"]) if i.get("kind") == "activity"), None)
        cards = [i for i in full["items"] if i.get("kind") == "card" and not i.get("answered")]
        lines.append("")
        lines.append(f"■ {c['title'][:60]}")
        lines.append(f"  {ST.get(c['status'], c['status'])} da {_ago(full.get('updated_at'))} · {_usd(c.get('spent'))} / "
                     f"{_usd(c.get('max_usd'))} · autonomia {full.get('autonomy') or 'guided'}")
        if proj:
            lines.append(f"  progetto {proj.get('name')}" + (f", branch {full.get('branch')}" if full.get("branch") else ""))
        if todo:
            cur = next((t for t in todo if t.get("status") == "in_progress"), None)
            lines.append(f"  piano {done}/{len(todo)}" + (f": ora «{str(cur.get('content') or '')[:50]}»" if cur else ""))
        for t in [t for t in full.get("tasks") or [] if t.get("status") == "running"
                  and (svc.db.get_run(t["id"]) or {}).get("status") in ("queued", "running", "waiting")][:4]:
            lines.append(f"  🐟 {t['task']} {str(t.get('label') or '')[:40]} da {_ago(t.get('started'))}")
        if last and c["status"] == "working":
            lines.append(f"  ultima azione: {last.get('tool')} {str(last.get('target') or '')[:60]}")
        if cards:
            lines.append(f"  attende te: {len(cards)} schede")
        if (full.get("demo") or {}).get("url") and c["status"] != "idle":
            lines.append(f"  demo {full['demo']['url']}")
    return "\n".join(lines)


def runs_now(svc: Any) -> str:
    db = svc.db
    act = _active_runs(svc)
    lines = [f"In corso: {len(act)}"]
    for r in act[:10]:
        st = db.one("SELECT name, model, started_at FROM steps WHERE run_id=? AND status='running' ORDER BY seq DESC LIMIT 1",
                    (r["id"],))
        lim = _lim(r)
        lines.append(f"▶ {r['pipeline']} …{r['id'][-4:]} · {r['status']} · {_usd(r['cost_usd'])} / {_usd(lim.get('max_usd'))}"
                     f" · {_dur(time.time() - float(r.get('started_at') or r.get('created_at') or time.time()))}"
                     + (" · goldfish" if lim.get("conversation") else ""))
        if st:
            lines.append(f"    passo {st['name'][:40]}" + (f" ({str(st['model']).split('/')[-1]})" if st.get("model") else "")
                         + f" da {_ago(st.get('started_at'))}")
        lines.append(f"    {r['llm_calls'] or 0} chiamate, {_tok(r['tokens_in'])} in / {_tok(r['tokens_out'])} out")
    done = [r for r in db.list_runs(limit=40) if r["status"] not in ("queued", "running", "waiting")][:10]
    if done:
        lines.append("")
        lines.append("Ultimi conclusi:")
    for r in done:
        dur = (float(r.get("finished_at") or 0) - float(r.get("started_at") or 0)) if r.get("finished_at") and r.get("started_at") else 0
        icon = {"done": "✓", "failed": "✗", "cancelled": "■", "budget_exceeded": "$"}.get(r["status"], "·")
        lines.append(f"{icon} {r['pipeline'][:22]} {_ago(r.get('finished_at') or r.get('created_at'))} fa · {_usd(r['cost_usd'])}"
                     + (f" · {_dur(dur)}" if dur else "") + (f" · {str(r.get('error'))[:60]}" if r.get("error") else ""))
    return "\n".join(lines)


def llm_now(svc: Any) -> str:
    from .. import llm as L
    db = svc.db
    fl = sorted(L.INFLIGHT.values(), key=lambda x: x["started"])
    lines = [f"Chiamate in corso: {len(fl)}"]
    for x in fl[:10]:
        lines.append(f"  {str(x.get('model')).split('/')[-1]} · {x.get('role')} · da {_ago(x.get('started'))}"
                     f" · stima {_usd(x.get('est_usd'))}")
    h = db.one("SELECT COUNT(*) n, SUM(cost_usd) c, SUM(tokens_in) i, SUM(tokens_out) o FROM usage WHERE ts>=?",
               (time.time() - 3600,)) or {}
    lines.append(f"Ultima ora: {h.get('n') or 0} chiamate, {_usd(h.get('c'))}, {_tok(h.get('i'))} in / {_tok(h.get('o'))} out")
    rows = db.query("SELECT model, COUNT(*) n, SUM(cost_usd) c, SUM(tokens_in) i, SUM(tokens_out) o, SUM(cached_in) k"
                    " FROM usage WHERE ts>=? GROUP BY model ORDER BY c DESC", (start_of_day(),))
    lines.append("")
    lines.append("Oggi per modello, tutte le chiamate registrate:" if rows else "Oggi nessuna chiamata registrata.")
    for r in rows[:10]:
        lines.append(f"  {str(r['model']).split('/')[-1][:28]}: {r['n']} chiamate, {_usd(r['c'])}, "
                     f"{_tok(r['i'])} in ({_tok(r['k'])} in cache) / {_tok(r['o'])} out")
    act = svc.activity(since=start_of_day())
    el = [(m, u) for m, u in _by_short(act["by_model"]).items() if u.get("cost")]
    t = act["totals"]
    lines.append("")
    lines.append(f"Sovrintendente oggi: {t['turns']} turni, {_usd(t['elephant'])}, {t['calls']} chiamate API, "
                 f"{t['actions']} azioni")
    for m, u in sorted(el, key=lambda kv: -kv[1]["cost"])[:6]:
        lines.append(f"  {m.split('/')[-1][:28]}: {_usd(u['cost'])}, {_tok(u['tokens_in'])} in / {_tok(u['tokens_out'])} out")
    return "\n".join(lines)


def jobs_now(svc: Any) -> str:
    if not getattr(svc, "jobs", None):
        return "Attività non disponibili."
    rows = svc.jobs.list(limit=14)
    if not rows:
        return "Nessuna attività registrata."
    lines = []
    for j in rows:
        run = j["status"] == "running"
        icon = "▶" if run else {"done": "✓", "failed": "✗", "cancelled": "■"}.get(j["status"], "·")
        lines.append(f"{icon} {j['kind']}: {str(j.get('title') or '')[:50]}")
        if run:
            lines.append(f"    da {_ago(j.get('started'))}" + (f" · {str(j.get('step'))[:50]}" if j.get("step") else ""))
            if j.get("log"):
                lines.append(f"    {str(j['log'][-1])[:80]}")
        else:
            lines.append(f"    {_ago(j.get('finished') or j.get('started'))} fa"
                         + (f" · {str(j.get('error'))[:70]}" if j.get("error") else ""))
    return "\n".join(lines)


def docker_now(d: dict) -> str:
    if not d.get("available"):
        return f"Docker non raggiungibile: {str(d.get('error') or '')[:200]}"
    cs = d.get("containers") or []
    lines = [f"Container della factory: {len(cs)} ({sum(1 for c in cs if c.get('state') == 'running')} attivi)"]
    groups: dict[str, list] = {}
    for c in cs:
        groups.setdefault(c.get("kind") or "altro", []).append(c)
    for k, items in groups.items():
        lines.append("")
        lines.append(f"{k} ({len(items)})")
        for c in items[:6]:
            lines.append(f"  {'●' if c.get('state') == 'running' else '○'} {c['name'][:40]}")
            lines.append(f"    {str(c.get('status') or '')[:30]}" + (f" · cpu {c['cpu']}" if c.get("cpu") else "")
                         + (f" · ram {str(c['mem']).split(' /')[0]}" if c.get("mem") else ""))
    imgs = d.get("images") or []
    ours = [i for i in imgs if i.get("factory")]
    lines.append("")
    lines.append(f"Immagini: {len(imgs)} ({len(ours)} della factory, {sum(1 for i in imgs if i.get('pulled'))} basi scaricate,"
                 f" {sum(1 for i in imgs if not i.get('in_use'))} non in uso)")
    for x in d.get("disk") or []:
        lines.append(f"  {x['type']}: {x['size']} (recuperabili {x['reclaimable']})")
    return "\n".join(lines)


def budget_now(svc: Any) -> str:
    db = svc.db
    g = limits_config().get("global") or {}
    ov = limits_config().get("overseer") or {}
    lines = [f"Giorno  {_usd(db.spend_since(start_of_day()))} / {_usd(g.get('daily_usd'))}",
             f"Mese    {_usd(db.spend_since(start_of_month()))} / {_usd(g.get('monthly_usd'))}",
             f"Per progetto al giorno: {_usd(g.get('project_daily_usd'))} · conversazione: {_usd(ov.get('max_usd'))} predefinito",
             f"Run contemporanei max {g.get('max_concurrent_runs', '?')}"]
    projs = []
    for p in db.list_projects():
        s = db.spend_since(start_of_day(), p["id"])
        if s:
            projs.append((s, p["name"]))
    if projs:
        lines.append("")
        lines.append("Oggi per progetto:")
        for s, n in sorted(projs, reverse=True)[:8]:
            lines.append(f"  {n[:30]}: {_usd(s)} / {_usd(g.get('project_daily_usd'))}")
    convs = [c for c in store.list_all() if float(c.get("spent") or 0) > 0]
    if convs:
        lines.append("")
        lines.append("Conversazioni (speso / budget):")
        for c in sorted(convs, key=lambda c: -float(c.get("spent") or 0) / max(0.01, float(c.get("max_usd") or 1)))[:8]:
            sp, mx = float(c.get("spent") or 0), float(c.get("max_usd") or 0)
            lines.append(f"  {'⚠' if mx and sp >= 0.8 * mx else ' '} {c['title'][:34]}: {_usd(sp)} / {_usd(mx)}")
    return "\n".join(lines)


def system_now(svc: Any) -> str:
    import os
    import shutil
    from ..config import DATA_DIR
    lines = []
    try:
        la = os.getloadavg()
        lines.append(f"Carico  {la[0]:.1f} {la[1]:.1f} {la[2]:.1f} su {os.cpu_count()} CPU")
    except OSError:
        pass
    du = shutil.disk_usage(DATA_DIR)
    lines.append(f"Disco   {du.free / 1e9:.0f} GB liberi su {du.total / 1e9:.0f} GB")

    def count(p: str) -> int:
        try:
            return sum(1 for _ in (DATA_DIR / p).iterdir())
        except OSError:
            return 0
    lines.append(f"Dati    {count('repos')} repository, {count('workspaces')} copie di lavoro, {count('runs')} cartelle di run, "
                 f"{count('overseer/conversations') or len(store.list_all())} conversazioni")
    sw = _sweep()
    if sw:
        lines.append("")
        lines.append(f"Ultima pulizia automatica {_ago(sw.get('at'))} fa:")
        lines.append(f"  {len(sw.get('containers') or [])} container, {len(sw.get('workspaces') or [])} copie di lavoro, "
                     f"{len(sw.get('images') or [])} immagini, {len(sw.get('base_images') or [])} basi, "
                     f"{sw.get('events_removed') or 0} eventi, {sw.get('jobs_removed') or 0} attività")
        if sw.get("freed_bytes"):
            lines.append(f"  liberati {float(sw['freed_bytes']) / 1e6:.0f} MB")
    else:
        lines.append("Pulizia automatica: non ancora eseguita da questo avvio.")
    return "\n".join(lines)


MONITOR = {"live": "Panoramica", "conv": "Conversazioni", "runs": "Goldfish e run", "llm": "Modelli LLM",
           "jobs": "Attività", "docker": "Docker", "budget": "Budget", "err": "Errori", "sys": "Sistema"}


async def monitor(svc: Any, section: str) -> str:
    if section in ("live", "docker"):
        from .. import dockerinfo
        try:
            d = await dockerinfo.snapshot()
        except Exception:  # noqa: BLE001 - no docker
            d = {"available": False, "error": "docker non risponde"}
        return overview(svc, d) if section == "live" else docker_now(d)
    fn = {"conv": conversations_now, "runs": runs_now, "llm": llm_now, "jobs": jobs_now, "budget": budget_now,
          "err": errors, "sys": system_now}.get(section, conversations_now)
    return fn(svc)


SUMMARY = {"all": "Panoramica", "cost": "Costi", "deliv": "Consegne", "conv": "Conversazioni", "gold": "Goldfish",
           "err": "Problemi"}


def summary(svc: Any, days: int, section: str) -> str:
    since = start_of_day() if days <= 1 else time.time() - days * 86400
    act = svc.activity(since=since)
    t = act["totals"]
    if section == "cost":
        lines = [f"Totale {_usd(t['cost'])}: sovrintendente {_usd(t['elephant'])}, goldfish {_usd(t['goldfish'])}", "",
                 "Per modello:"]
        for m, u in sorted(_by_short(act["by_model"]).items(), key=lambda kv: -kv[1]["cost"])[:10]:
            lines.append(f"  {m.split('/')[-1][:28]}: {_usd(u['cost'])}, {_tok(u['tokens_in'])} in / {_tok(u['tokens_out'])} out")
        if days > 1 and act["daily"]:
            lines += ["", "Per giorno (sovrintendente + goldfish):"]
            for d in act["daily"][-min(days, 14):]:
                lines.append(f"  {d['day'][5:]}: {_usd(d['elephant'] + d['goldfish'])} ({_usd(d['elephant'])} + {_usd(d['goldfish'])})")
        return "\n".join(lines)
    if section == "deliv":
        dl = [e for e in act["events"] if e["kind"] == "delivery"]
        if not dl:
            return "Nessuna consegna nel periodo."
        lines = [f"{len(dl)} consegne:"]
        for e in dl[:12]:
            lines.append(f"• {time.strftime('%d/%m %H:%M', time.localtime(e['ts']))} {e['title'][:40]}"
                         + (f": {str(e.get('text') or '')[:90]}" if e.get("text") else ""))
        return "\n".join(lines)
    if section == "conv":
        if not act["conversations"]:
            return "Nessuna conversazione nel periodo."
        lines = []
        for c in sorted(act["conversations"], key=lambda c: -(c["turns"] + c["tasks"]))[:10]:
            if not (c["turns"] or c["tasks"]):
                continue
            lines.append(f"■ {c['title'][:50]}" + (f" ({c['project']})" if c.get("project") else ""))
            lines.append(f"  {c['turns']} turni, {c['tasks']} goldfish, {c['actions']} azioni, {c['commits']} commit, "
                         f"{_usd(c['spent'])}" + (", consegnato" if c["delivered"] else "") + (", attende te" if c["waiting"] else ""))
        return "\n".join(lines) or "Nessuna attività nel periodo."
    if section == "gold":
        if not act["tasks"]:
            return "Nessun goldfish nel periodo."
        lines = ["Per tipo:"]
        for k, v in sorted(act["by_task"].items(), key=lambda kv: -kv[1]["cost"]):
            lines.append(f"  {k} × {v['count']}: {_usd(v['cost'])}" + (f", {v['failed']} falliti" if v["failed"] else ""))
        lines += ["", "Ultimi:"]
        for x in act["tasks"][:10]:
            dur = (float(x["ended"]) - float(x["started"])) if x.get("ended") and x.get("started") else 0
            lines.append(f"  {x['task']} {str(x.get('label') or '')[:28]} · {x['status']} · {_usd(x['cost'])}"
                         + (f" · {_dur(dur)}" if dur else ""))
        return "\n".join(lines)
    if section == "err":
        if not act["errors"]:
            return "Nessun problema nel periodo."
        lines = [f"{len(act['errors'])} problemi:"]
        for e in act["errors"][:14]:
            lines.append(f"• {time.strftime('%d/%m %H:%M', time.localtime(e.get('ts') or 0))} {e['title'][:30]} — "
                         f"{e['source']}: {str(e['text'])[:120]}")
        return "\n".join(lines)
    return (f"Spesa {_usd(t['cost'])} (sovrintendente {_usd(t['elephant'])}, goldfish {_usd(t['goldfish'])})\n"
            f"Turni {t['turns']} · chiamate API {t['calls']} · azioni {t['actions']}\n"
            f"Goldfish {t['tasks']} · agenti {t['agents']} · consegne {t['deliveries']} · problemi {t['errors']}\n"
            f"Conversazioni attive nel periodo: {sum(1 for c in act['conversations'] if c['turns'] or c['tasks'])}")


def status_full(svc: Any) -> str:
    """/stato for the panel's quick command: the overview and the conversations at work."""
    return overview(svc) + "\n\n" + conversations_now(svc)


REPORTS["stato"] = status_full
