"""The factory's eval suite (evals/suite.yaml): real requests on small fixture apps, run end to end by the overseer
in delegated mode, measured, then deleted. A run is a job (the panel shows and stops it); its results are kept in
DATA_DIR/evals/<id>.json and compared with the previous run of the same scenario.

Simulated runs use the offline engine and goldfish: they check the harness at no cost. Real runs spend money (each
scenario is capped by its own budget and time, and the factory's daily cap still holds) and only the user starts them.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

import yaml

from .config import DATA_DIR, ROOT

SUITE = ROOT / "evals" / "suite.yaml"
POLL_S = 3.0


def suite() -> dict[str, Any]:
    d = yaml.safe_load(SUITE.read_text(encoding="utf-8")) or {}
    apps = d.get("apps") or {}
    out = []
    for s in d.get("scenarios") or []:
        if s.get("app") not in apps:
            raise ValueError(f"eval {s.get('id')}: unknown app {s.get('app')}")
        out.append({"id": str(s["id"]), "app": s["app"], "request": str(s["request"]).strip(),
                    "target": s.get("target"), "budget": float(s.get("budget") or 3),
                    "minutes": float(s.get("minutes") or 60), "expect": list(s.get("expect") or ["delivered"])})
    return {"apps": apps, "scenarios": out}


def results_dir() -> Path:
    d = DATA_DIR / "evals"
    d.mkdir(parents=True, exist_ok=True)
    return d


def results(limit: int = 30) -> list[dict[str, Any]]:
    """The latest runs, newest first, without the per-scenario detail."""
    out = []
    for f in sorted(results_dir().glob("*.json"), key=lambda p: -p.stat().st_mtime)[:limit]:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({k: r.get(k) for k in ("id", "started", "ended", "simulate", "template", "status", "totals")}
                   | {"scenarios": [{k: s.get(k) for k in ("id", "outcome", "ok", "cost", "minutes", "verify_rounds",
                                                            "delta")} for s in r.get("scenarios") or []]})
    return out


def result(rid: str) -> dict[str, Any]:
    f = results_dir() / f"{Path(rid).name}.json"
    return json.loads(f.read_text(encoding="utf-8"))


def _previous(sid: str, simulate: bool, template: str, before: str) -> dict[str, Any] | None:
    """The same scenario in the latest earlier run with the same mode and model template."""
    for r in results(200):
        if r["id"] == before or bool(r.get("simulate")) != simulate or (r.get("template") or "") != template:
            continue
        try:
            full = result(r["id"])
        except (OSError, ValueError):
            continue
        for s in full.get("scenarios") or []:
            if s.get("id") == sid and s.get("outcome") not in ("error", "skipped"):
                return s
    return None


def estimate(ids: list[str] | None = None) -> float:
    """The most a real run can spend: the sum of the chosen scenarios' budgets."""
    return round(sum(s["budget"] for s in suite()["scenarios"] if not ids or s["id"] in ids), 2)


# -- one scenario ------------------------------------------------------------------------------------------------
async def _make_project(db: Any, sc: dict[str, Any], apps: dict[str, Any], tag: str) -> str:
    from . import workspace as W
    src = ROOT / str(apps[sc["app"]]["path"])
    path = DATA_DIR / "repos" / f"eval-{sc['id']}-{tag}"
    shutil.copytree(src, path, ignore=shutil.ignore_patterns("__pycache__", ".venv", "*.db", ".pytest_cache"))
    await W.git("init", "-q", "-b", "main", cwd=path)
    await W.git("add", "-A", cwd=path)
    await W.git(*W.GIT_ID, "commit", "-q", "-m", "Initial commit", cwd=path)
    pid = secrets.token_hex(6)
    db.add_project(pid, f"eval-{sc['id']}-{tag}", str(path), {})
    if sc.get("target"):
        from . import deploy as D
        D.record(pid, type=sc["target"], why="eval: target of the scenario", at=time.time(), by="eval")
    return pid


def _metrics(db: Any, conv: dict[str, Any], pid: str, started: float) -> dict[str, Any]:
    items = conv.get("items") or []
    turns = conv.get("log") or []
    tasks = conv.get("tasks") or []
    by_role: dict[str, dict[str, float]] = {}
    for r in db.query("SELECT role, model, SUM(cost_usd) c, SUM(tokens_in) i, SUM(tokens_out) o, SUM(cached_in) k "
                      "FROM usage WHERE project_id=? AND ts>=? GROUP BY role, model", (pid, started - 1)):
        by_role[f"{r['role']} · {r['model']}"] = {"cost": round(float(r["c"] or 0), 4), "tokens_in": int(r["i"] or 0),
                                                   "tokens_out": int(r["o"] or 0), "cached_in": int(r["k"] or 0)}
    kinds: dict[str, int] = {}
    for t in tasks:
        kinds[t["task"]] = kinds.get(t["task"], 0) + 1
    trials = [i for i in items if i.get("kind") == "deploy" and i.get("what") == "trial"]
    delivered = any(i.get("kind") == "delivery" for i in items)
    return {
        "delivered": delivered,
        "trial": bool(trials and trials[-1].get("ok")), "trials": len(trials),
        "trials_ok": sum(1 for i in trials if i.get("ok")),
        "cost": round(float(conv.get("spent") or 0) + float(conv.get("tasks_spent") or 0), 4),
        "cost_overseer": round(float(conv.get("spent") or 0), 4),
        "cost_tasks": round(float(conv.get("tasks_spent") or 0), 4),
        "by_role": by_role,
        "turns": len(turns), "api_calls": sum(int(t.get("api_calls") or 0) for t in turns),
        "cache_read": sum(int(t.get("cache_read") or 0) for t in turns),
        "cache_write": sum(int(t.get("cache_write") or 0) for t in turns),
        "deliver_calls": sum(int((t.get("tools") or {}).get("deliver", 0)) for t in turns),
        "tasks": kinds, "plan_rounds": int((conv.get("plan") or {}).get("round") or 0),
        "verify_rounds": int(conv.get("verify_round") or 0),
        "questions": sum(1 for i in items if i.get("kind") == "card" and i.get("card") != "plan"),
    }


async def run_scenario(svc: Any, db: Any, runner: Any, jobs: Any, sc: dict[str, Any], apps: dict[str, Any],
                       simulate: bool, template: str, log: Any) -> dict[str, Any]:
    """One scenario end to end; stopping the job stops its conversation and still deletes what it made."""
    from . import projects as P
    from .overseer.tools import ToolBox
    tag = secrets.token_hex(3)
    started = time.time()
    out: dict[str, Any] = {"id": sc["id"], "app": sc["app"], "target": sc.get("target"), "started": started,
                           "budget": sc["budget"], "expect": sc["expect"]}
    pid = cid = None
    try:
        pid = await _make_project(db, sc, apps, tag)
        conv = svc.create(title=f"eval · {sc['id']}", max_usd=sc["budget"], mock=simulate)
        cid = conv["id"]
        svc.settings(cid, autonomy="delegated")
        svc.update_conv(cid, lambda c: c.update(eval=sc["id"], **({"model_profile": template} if template else {})))
        opened = await ToolBox(svc, cid).project_open(pid)
        if str(opened).startswith("error"):
            raise RuntimeError(opened)
        svc.post(cid, sc["request"])
        log(f"{sc['id']}: conversazione {cid}, progetto {pid}")
        deadline = started + sc["minutes"] * 60
        outcome, idle_seen = "", 0
        while not outcome:
            await asyncio.sleep(POLL_S)
            c = svc.get(cid)
            if time.time() > deadline:
                outcome = "timeout"
                break
            if c.get("busy") or c.get("status") in ("working", "queued"):
                idle_seen = 0
                continue
            if any(i.get("kind") == "delivery" for i in c["items"]):
                outcome = "delivered"
                break
            if c.get("status") == "error":
                outcome = "error"
                out["error"] = str(c.get("error") or "")[:2000]
                break
            card = next((i for i in c["items"] if i.get("kind") == "card" and not i.get("answered")), None)
            if card and card.get("card") == "plan":
                await svc.decide(cid, card["id"], True, note="eval: approvato", via="eval")
                idle_seen = 0
                continue
            if card:  # questions: nobody to ask in an eval, the overseer decides
                svc.answer(cid, card["id"], {}, delegate=True, via="eval")
                idle_seen = 0
                continue
            spent = float(c.get("spent") or 0) + float(c.get("tasks_spent") or 0)
            if spent >= float(c.get("max_usd") or sc["budget"]) - 0.02:
                outcome = "budget"
                break
            idle_seen += 1
            if idle_seen >= 3:  # idle with nothing to answer and no delivery (the delegated nudge already ran)
                outcome = "stalled"
        await _halt(svc, runner, cid)
        m = _metrics(db, svc.get(cid), pid, started)
        out.update(m, outcome=outcome)
        # the offline engine writes no code: in simulation an install trial cannot happen, only the delivery counts
        expect = [e for e in sc["expect"] if not simulate or e == "delivered"]
        out["expect_skipped"] = [e for e in sc["expect"] if e not in expect]
        out["ok"] = all(bool(m.get(e)) for e in expect)
    except asyncio.CancelledError:
        out.update(outcome="stopped", ok=False)
        if cid:
            await _halt(svc, runner, cid)
            out.update(_metrics(db, svc.get(cid), pid, started), outcome="stopped", ok=False)
        raise
    except Exception as e:  # noqa: BLE001 - one scenario's failure is its result, the suite goes on
        out.update(outcome="error", ok=False, error=f"{type(e).__name__}: {e}"[:2000])
        if cid:
            await _halt(svc, runner, cid)
    finally:
        out["minutes"] = round((time.time() - started) / 60, 1)
        if pid:
            for _ in range(20):  # the conversation's last tasks and its box take a moment to end
                try:
                    out["purged"] = await P.purge(db, svc, set(runner.active()), set(jobs.active_ids()), pid)
                    break
                except RuntimeError:
                    await asyncio.sleep(3)
            else:
                out["purged"] = None
                log(f"{sc['id']}: pulizia non riuscita (progetto {pid} ancora al lavoro)")
    return out


async def _halt(svc: Any, runner: Any, cid: str | None) -> None:
    """Stop the conversation (if it still works) and the goldfish it started."""
    if not cid:
        return
    c = svc.get(cid)
    if c.get("busy") or c.get("status") in ("working", "queued"):
        await svc.stop(cid)
    active = set(runner.active())
    for t in c.get("tasks") or []:
        if t["id"] in active:
            runner.cancel(t["id"])


def _totals(scs: list[dict[str, Any]]) -> dict[str, Any]:
    done = [s for s in scs if s.get("outcome") not in (None, "skipped")]
    return {"scenarios": len(done), "ok": sum(1 for s in done if s.get("ok")),
            "cost": round(sum(float(s.get("cost") or 0) for s in done), 4),
            "minutes": round(sum(float(s.get("minutes") or 0) for s in done), 1),
            "verify_rounds": sum(int(s.get("verify_rounds") or 0) for s in done)}


def start(svc: Any, db: Any, runner: Any, jobs: Any, ids: list[str] | None = None, simulate: bool = True,
          template: str = "") -> dict[str, Any]:
    """Start a run of the suite (or of the chosen scenarios) as a job; scenarios run one after the other."""
    from .config import active_template, templates
    st = suite()
    chosen = [s for s in st["scenarios"] if not ids or s["id"] in ids]
    if not chosen:
        raise ValueError("nessuno scenario scelto")
    if template and template not in templates():
        raise ValueError(f"modello sconosciuto: {template}")
    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    rec: dict[str, Any] = {"id": rid, "started": time.time(), "ended": None, "simulate": simulate,
                           "template": template or active_template(), "pinned": bool(template), "status": "running",
                           "scenarios": [], "totals": {}}
    path = results_dir() / f"{rid}.json"

    def save() -> None:
        rec["totals"] = _totals(rec["scenarios"])
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    save()

    async def work(job: Any) -> dict[str, Any]:
        try:
            for n, sc in enumerate(chosen, 1):
                job.step(f"{n}/{len(chosen)} {sc['id']}")
                r = await run_scenario(svc, db, runner, jobs, sc, st["apps"], simulate, template, job.log)
                prev = _previous(sc["id"], simulate, rec["template"], rid)
                if prev:
                    r["delta"] = {k: round(float(r.get(k) or 0) - float(prev.get(k) or 0), 4)
                                  for k in ("cost", "minutes", "verify_rounds", "turns")}
                    r["delta"]["ok_before"] = prev.get("ok")
                rec["scenarios"].append(r)
                job.log(f"{sc['id']}: {r.get('outcome')} · {'ok' if r.get('ok') else 'non riuscito'} · "
                        f"{r.get('cost', 0):.2f} $ · {r.get('minutes')} min")
                save()
            rec["status"] = "done"
        except asyncio.CancelledError:
            rec["status"] = "stopped"
            raise
        except Exception as e:  # noqa: BLE001
            rec["status"] = "error"
            rec["error"] = f"{type(e).__name__}: {e}"[:2000]
            raise
        finally:
            rec["ended"] = time.time()
            save()
        return {"id": rid, **rec["totals"]}
    title = f"Eval {'simulata' if simulate else 'reale'} · {len(chosen)} scenari"
    job = jobs.start("eval", title, work, meta={"eval": rid, "simulate": simulate})
    return {"id": rid, "job": job, "estimate_usd": 0 if simulate else estimate([s["id"] for s in chosen])}
