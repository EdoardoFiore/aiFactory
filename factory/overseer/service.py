"""The overseer service: conversations, their turns, their dev boxes.

A message starts a turn (an asyncio task) or, while one runs, waits in the conversation's queue and starts the
next turn when the current one ends. Everything the turn does is an item of the conversation (text, tool
activity, cards, demo links, screenshots, the delivery) and an event on the bus (run id `ov-<id>`), so the panel
shows it live and after a reload.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import traceback
from typing import Any, Callable

from .. import procs
from ..budget import BudgetExceeded, RunBudget
from ..config import mock_enabled
from . import store
from .devbox import DevBox
from .engine import engine_for
from .tools import ToolBox


def bus_id(cid: str) -> str:
    return f"ov-{cid}"


class Overseer:
    def __init__(self, db: Any, bus: Any, engine: Any = None):
        self.db, self.bus = db, bus
        self._engine = engine
        self._engines: dict[str, Any] = {}
        self._stopping: set[str] = set()
        self._boxes: dict[str, DevBox] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._lock = threading.RLock()
        self.runner: Any = None  # set by the API: tasks are runs, clones are jobs
        self.jobs: Any = None
        self.start_clone: Any = None
        from ..config import limits_config
        self._slots = asyncio.Semaphore(int((limits_config().get("overseer") or {}).get("max_concurrent") or 4))
        from .devbox import adopt_running
        adopt_running({c["id"] for c in store.list_all()})
        for c in store.list_all():  # a turn cannot survive a restart: say so, the next message resumes the session
            if c.get("status") == "working":
                self.update_conv(c["id"], lambda x: (x.update(status="interrupted"),
                                                     store.add_item(x, "error", text="Il server è stato riavviato "
                                                                    "durante il lavoro: scrivi «continua» per "
                                                                    "riprendere da dove si era fermato.")))

    # -- state -----------------------------------------------------------------------------------------------
    def engine(self, conv: dict[str, Any]) -> Any:
        if self._engine:
            return self._engine
        mock = mock_enabled() or bool(conv.get("mock"))
        key = "mock" if mock else "real"
        if key not in self._engines:
            self._engines[key] = engine_for(mock)
        return self._engines[key]

    def box(self, cid: str) -> DevBox:
        if cid not in self._boxes:
            self._boxes[cid] = DevBox(cid)
        return self._boxes[cid]

    def update_conv(self, cid: str, fn: Callable[[dict[str, Any]], Any]) -> Any:
        with self._lock:
            conv = store.load(cid)
            out = fn(conv)
            cap = float(conv.get("max_usd") or 0)
            spent = float(conv.get("spent") or 0)
            if cap and spent >= 0.8 * cap and float(conv.get("warned_at") or 0) < cap:
                conv["warned_at"] = cap  # once per budget: raising it re-arms the warning
                store.add_item(conv, "budget", text=f"Speso ${spent:.2f} su ${cap:.2f} (80% del budget della conversazione).")
            store.save(conv)
        self.bus.notify(bus_id(cid), "ov", seq=conv.get("seq"), status=conv.get("status"))
        return out

    def list(self) -> list[dict[str, Any]]:
        return store.list_all()

    def activity(self, limit: int = 300, cid: str | None = None, project: str | None = None,
                 since: float | None = None) -> dict[str, Any]:
        """Everything the overseer and its goldfish did, for «Attività»: per conversation, turn and task; costs by
        model, by kind of task and by day (elephant vs goldfish); calls, actions, errors and one timeline. Filters:
        a conversation, a project, a start time."""
        import datetime as dt
        convs, turns, tasks, errors, events = [], [], [], [], []
        by_model: dict[str, dict[str, float]] = {}
        by_task: dict[str, dict[str, float]] = {}
        by_agent: dict[str, int] = {}
        daily: dict[str, dict[str, float]] = {}
        since = float(since or 0)

        def day(ts: float) -> str:
            return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

        def bump(m: str, cost: float, tin: int, tout: int, calls: int) -> None:
            t = by_model.setdefault(m or "?", {"cost": 0.0, "tokens_in": 0, "tokens_out": 0, "calls": 0})
            t["cost"] += cost
            t["tokens_in"] += tin
            t["tokens_out"] += tout
            t["calls"] += calls

        for summary in store.list_all():
            if cid and summary["id"] != cid:
                continue
            try:
                c = store.load(summary["id"])
            except (KeyError, ValueError, OSError):
                continue
            if project and c.get("project_id") != project:
                continue
            proj = self.db.get_project(c["project_id"]) if c.get("project_id") else None
            log = [e for e in c.get("log") or [] if (e.get("started") or 0) >= since]
            ctasks = []
            for t in c.get("tasks") or []:
                if (t.get("started") or 0) < since:
                    continue
                r = self.db.get_run(t["id"]) or {}
                steps = self.db.list_steps(t["id"]) if r else []
                models = sorted({s["model"] for s in steps if s.get("model")})
                cost = float(r.get("cost_usd") or t.get("cost") or 0)
                row = {"id": t["id"], "task": t["task"], "label": t.get("label") or "", "cid": c["id"],
                       "title": c["title"], "status": r.get("status") or t.get("status"), "outcome": r.get("outcome"),
                       "cost": round(cost, 5), "calls": int(r.get("llm_calls") or 0),
                       "tokens_in": int(r.get("tokens_in") or 0), "tokens_out": int(r.get("tokens_out") or 0),
                       "started": t.get("started"), "ended": r.get("finished_at") or t.get("ended"), "models": models,
                       "error": (r.get("error") or "")[:500] or None, "merge": t.get("merge"), "factory": t.get("factory")}
                ctasks.append(row)
                bt = by_task.setdefault(t["task"], {"count": 0, "cost": 0.0, "failed": 0})
                bt["count"] += 1
                bt["cost"] += cost
                if row["status"] in ("failed", "budget_exceeded"):
                    bt["failed"] += 1
                    errors.append({"ts": row["ended"] or row["started"], "cid": c["id"], "title": c["title"],
                                   "source": f"goldfish {t['task']}", "text": row["error"] or row["status"], "run": t["id"]})
                d = daily.setdefault(day(t.get("started") or time.time()), {"elephant": 0.0, "goldfish": 0.0})
                d["goldfish"] += cost
                for s in steps:
                    if s.get("model"):
                        bump(s["model"], float(s.get("cost_usd") or 0), int(s.get("tokens_in") or 0),
                             int(s.get("tokens_out") or 0), int(s.get("llm_calls") or 0))
            tasks += ctasks
            actions = 0
            for e in log:
                turns.append({**e, "cid": c["id"], "title": c["title"]})
                actions += sum((e.get("tools") or {}).values())
                d = daily.setdefault(day(e.get("started") or time.time()), {"elephant": 0.0, "goldfish": 0.0})
                d["elephant"] += float(e.get("cost") or 0)
                for m, u in (e.get("models") or {}).items():
                    bump(m, float(u.get("cost") or 0), int(u.get("tokens_in") or 0), int(u.get("tokens_out") or 0), 0)
                if e.get("models"):
                    first = max((e.get("models") or {}).items(), key=lambda kv: kv[1].get("cost") or 0)[0]
                    by_model.setdefault(first, {"cost": 0.0, "tokens_in": 0, "tokens_out": 0, "calls": 0})["calls"] += \
                        int(e.get("api_calls") or 0)
                for a in e.get("agents") or []:
                    by_agent[a.get("type") or "?"] = by_agent.get(a.get("type") or "?", 0) + 1
            for it in c["items"]:
                ts = it.get("ts") or 0
                if ts < since:
                    continue
                k = it.get("kind")
                if k == "error":
                    errors.append({"ts": ts, "cid": c["id"], "title": c["title"], "source": "conversazione",
                                   "text": str(it.get("text") or "")[:500]})
                elif k == "checks" and not it.get("ok"):
                    errors.append({"ts": ts, "cid": c["id"], "title": c["title"], "source": "controlli",
                                   "text": ", ".join(r["name"] for r in it.get("results") or [] if not r.get("ok"))
                                   or str(it.get("note") or "")})
                elif k == "verify" and it.get("verdict") == "fail":
                    errors.append({"ts": ts, "cid": c["id"], "title": c["title"], "source": "verifica",
                                   "text": "; ".join(it.get("blocking") or [])[:500], "run": it.get("run")})
                ev = _event(it)
                if ev:
                    events.append({"ts": ts, "cid": c["id"], "title": c["title"], **ev})
            spent = float(c.get("spent") or 0)
            convs.append({"id": c["id"], "title": c["title"], "status": c["status"], "spent": spent,
                          "tasks_spent": float(c.get("tasks_spent") or 0), "turns": len(log), "tasks": len(ctasks),
                          "actions": actions, "agents": sum(len(e.get("agents") or []) for e in log),
                          "commits": sum(len(e.get("commits") or []) for e in log),
                          "project": (proj or {}).get("name"), "project_id": c.get("project_id"),
                          "branch": c.get("branch"), "demo": (c.get("demo") or {}).get("url"),
                          "updated_at": c.get("updated_at"),
                          "delivered": any(i.get("kind") == "delivery" for i in c["items"]),
                          "last_delivery": next(({"ts": i.get("ts"), "head": i.get("head"),
                                                  "verify": (i.get("verify") or {}).get("verdict"),
                                                  "summary": str(i.get("summary") or "")[:600],
                                                  "waivers": len(i.get("waivers") or [])}
                                                 for i in reversed(c["items"]) if i.get("kind") == "delivery"), None),
                          "waiting": any(i.get("kind") == "card" and not i.get("answered") for i in c["items"][-40:])})
        turns.sort(key=lambda e: e.get("started") or 0, reverse=True)
        tasks.sort(key=lambda e: e.get("started") or 0, reverse=True)
        errors.sort(key=lambda e: e.get("ts") or 0, reverse=True)
        events.sort(key=lambda e: e.get("ts") or 0, reverse=True)
        el = sum(float(e.get("cost") or 0) for e in turns)
        gf = sum(t["cost"] for t in tasks)
        return {"conversations": convs, "turns": turns[:limit], "tasks": tasks[:limit], "errors": errors[:200],
                "events": events[:500], "by_model": by_model, "by_agent": by_agent, "by_task": by_task,
                "daily": [{"day": k, **v} for k, v in sorted(daily.items())][-60:],
                "totals": {"cost": round(el + gf, 4), "elephant": round(el, 4), "goldfish": round(gf, 4),
                           "turns": len(turns), "tasks": len(tasks), "agents": sum(by_agent.values()) + len(tasks),
                           "calls": sum(int(e.get("api_calls") or 0) for e in turns) + sum(t["calls"] for t in tasks),
                           "actions": sum(sum((e.get("tools") or {}).values()) for e in turns),
                           "errors": len(errors), "conversations": len(convs),
                           "deliveries": sum(1 for e in events if e["kind"] == "delivery")}}

    def get(self, cid: str) -> dict[str, Any]:
        conv = store.load(cid)
        conv["busy"] = cid in self._tasks and not self._tasks[cid].done()
        return conv

    def create(self, text: str = "", title: str = "", max_usd: float | None = None, mock: bool = False,
               via: str = "pannello") -> dict[str, Any]:
        from ..config import limits_config
        default = float((limits_config().get("overseer") or {}).get("max_usd") or 10)
        conv = store.new(title or (text.strip().splitlines()[0][:80] if text.strip() else ""), max_usd or default)
        if mock:
            conv["mock"] = True
            store.save(conv)
        if text.strip():
            self.post(conv["id"], text, via=via)
        return self.get(conv["id"])

    def settings(self, cid: str, title: str | None = None, autonomy: str | None = None,
                 max_usd: float | None = None) -> dict[str, Any]:
        def upd(c: dict[str, Any]) -> None:
            if title is not None and title.strip():
                c["title"] = title.strip()[:120]
            if autonomy is not None:
                if autonomy not in store.AUTONOMY:
                    raise ValueError(f"autonomia: {', '.join(store.AUTONOMY)}")
                if autonomy != c.get("autonomy"):
                    c["autonomy"] = autonomy
                    store.add_item(c, "autonomy", mode=autonomy, note="dal pannello")
            if max_usd is not None:
                if not 0 < float(max_usd) <= 500:
                    raise ValueError("budget fuori misura (0-500 $)")
                c["max_usd"] = float(max_usd)
        self.update_conv(cid, upd)
        return self.get(cid)

    # -- messages --------------------------------------------------------------------------------------------
    def post(self, cid: str, text: str, via: str = "pannello") -> dict[str, Any]:
        """A message to the agent. `via` (pannello, telegram) is where the user wrote it: the replies go back
        there, so a message written in the panel does not also ring the phone (overseer/telegram.py)."""
        text = str(text or "").strip()
        if not text:
            raise ValueError("messaggio vuoto")
        busy = cid in self._tasks and not self._tasks[cid].done()

        sent = [text]

        def add(c: dict[str, Any]) -> None:
            store.add_item(c, "user", text=text[:20000], queued=busy, via=via)
            c["via"] = via
            notes = c.pop("pending_notes", None) or []
            if notes:  # cards the user closed meanwhile: the agent reads it before the message
                sent[0] = "\n".join(notes) + "\n\n" + text
            if busy:
                c["queue"].append(sent[0][:20000])
            if c.get("title") in (None, "", "Nuova conversazione"):
                c["title"] = text.splitlines()[0][:80]
        self.update_conv(cid, add)
        if not busy:
            self._start(cid, sent[0])
        return self.get(cid)

    def answer(self, cid: str, card_id: int, answers: dict[str, Any], delegate: bool = False, note: str = "",
               via: str = "pannello") -> dict[str, Any]:
        """The user's answers to a question card, sent to the agent as the next message."""
        lines: list[str] = []

        def mark(c: dict[str, Any]) -> None:
            card = next((i for i in c["items"] if i.get("id") == card_id and i.get("kind") == "card"), None)
            if not card:
                raise ValueError("domande non trovate")
            if card.get("answered"):
                raise ValueError("domande già risposte")
            card["answered"] = True
            card["answers"] = answers
            card["delegated"] = bool(delegate)
            for q in card.get("questions") or []:
                a = answers.get(q["id"])
                if a in (None, "", []):
                    a = "(decidi tu)" if delegate else "(nessuna risposta)"
                lines.append(f"- {q['question']} → {', '.join(a) if isinstance(a, list) else a}")
        self.update_conv(cid, mark)
        text = "Risposte alle domande:\n" + "\n".join(lines)
        if delegate:
            text += "\n\nPer quello che non ho indicato decidi tu (scegli le opzioni consigliate o ciò che serve meglio l'obiettivo)."
        if note.strip():
            text += f"\n\nNota: {note.strip()}"
        return self.post(cid, text, via=via)

    def close_card(self, cid: str, card_id: int, note: str = "") -> dict[str, Any]:
        """Close a card without an answer and without starting a turn (nothing is spent). The agent learns it with
        the user's next message."""
        note = str(note or "").strip()[:2000]

        def mark(c: dict[str, Any]) -> None:
            card = next((i for i in c["items"] if i.get("id") == card_id and i.get("kind") == "card"), None)
            if not card:
                raise ValueError("scheda non trovata")
            if card.get("answered"):
                raise ValueError("scheda già chiusa")
            card.update(answered=True, closed=True, approved=False, note=note)
            what = {"plan": "il piano", "action": f"l'azione «{card.get('label') or ''}»"}.get(card.get("card"), "le domande")
            if card.get("card") == "plan" and c.get("plan"):
                c["plan"]["status"] = "closed_by_user"
            c.setdefault("pending_notes", []).append(
                f"(Nota della factory: l'utente ha chiuso senza decidere {what}"
                + (f", con la nota: {note}" if note else "") + ". Non riproporla se non te lo chiede.)")
            if c.get("status") == "waiting_user" and not any(
                    i.get("kind") == "card" and not i.get("answered") for i in c["items"]):
                c["status"] = "idle"
            store.add_item(c, "closed", card=card.get("card"), label=card.get("label") or "", note=note)
        self.update_conv(cid, mark)
        return self.get(cid)

    async def decide(self, cid: str, card_id: int, approve: bool, note: str = "", via: str = "pannello") -> dict[str, Any]:
        """The user's go or no on a plan card or an action card. An approved action is run by the factory (a job
        for git operations); the outcome goes to the agent as the next message."""
        note = str(note or "").strip()[:4000]
        found: dict[str, Any] = {}

        def mark(c: dict[str, Any]) -> None:
            card = next((i for i in c["items"] if i.get("id") == card_id and i.get("kind") == "card"), None)
            if not card or card.get("card") not in ("plan", "action"):
                raise ValueError("scheda non trovata")
            if card.get("answered"):
                raise ValueError("scheda già decisa")
            card.update(answered=True, approved=bool(approve), note=note)
            found.update(card)
            if card["card"] == "plan" and c.get("plan"):
                c["plan"]["status"] = "approved" if approve else "rejected_by_user"
                c["plan"]["user_note"] = note
        self.update_conv(cid, mark)
        if found["card"] == "plan":
            text = ("Piano approvato: avvia la costruzione." if approve else
                    "Piano da rivedere." ) + (f"\n\nNota: {note}" if note else "")
            return self.post(cid, text, via=via)
        if not approve:
            return self.post(cid, f"Azione «{found.get('label')}» rifiutata." + (f"\n\nNota: {note}" if note else ""), via=via)
        action, args = found.get("action"), dict((found.get("detail") or {}).get("args") or {})
        if action == "budget":
            self.settings(cid, max_usd=float(args["max_usd"]))
            return self.post(cid, f"Budget della conversazione portato a ${float(args['max_usd']):.2f}.", via=via)
        conv = store.load(cid)
        proj = self.db.get_project(conv["project_id"]) if conv.get("project_id") else None
        if action == "demo_deploy":
            from .. import demoenv as DE
            e = DE.get(str(args.get("env") or ""))
            ws = conv.get("workspace")
            if not e or not ws:
                return self.post(cid, "Pubblicazione approvata ma non eseguibile: ambiente o workspace mancante.", via=via)
            from .. import workspace as W
            head = (await W.git("rev-parse", "HEAD", cwd=Path(ws))).strip()
            log = []
            code, out = await DE.sync(e, Path(ws), head)
            log.append(f"sync {head[:10]} → exit {code}\n{out[-800:]}")
            for n in ("install", "migrate", "deploy", "start"):
                if code or not (e.get("commands") or {}).get(n):
                    continue
                code, out = await DE.run_named(e, n)
                log.append(f"{n} → exit {code}\n{out[-1200:]}")
            chk = DE.check(e) if e.get("url") and not code else None
            self.update_conv(cid, lambda c: store.add_item(c, "remote", env=e.get("name") or e["host"], what="pubblicazione",
                                                           code=code, tail="\n\n".join(log)[-1500:], seconds=0))
            return self.post(cid, f"Pubblicazione su {e.get('name') or e['host']} approvata ed eseguita dalla factory: "
                                  f"{'riuscita' if not code else 'fallita'}.\n" + "\n\n".join(log)[-5000:]
                             + (f"\nControllo di {chk.get('url')}: HTTP {chk.get('status')}" if chk else ""), via=via)
        if action == "environment" and proj:
            from .. import environment, projectdata
            from .. import workspace as W
            spec = dict(args.get("spec") or {})
            files = spec.pop("files", None) or {}
            projectdata.put(proj["id"], "environment", spec)
            note = "registrato per il progetto"
            if files and conv.get("workspace"):
                wrote = environment.write_files(Path(conv["workspace"]), files)
                sha = await W.commit(Path(conv["workspace"]), "Add the development environment (backing services, "
                                                              "test variables)") if wrote else None
                note += f"; {', '.join(wrote)} nel branch {conv.get('branch')}" + (f" (commit {sha[:10]})" if sha else "")
            self.box(cid).env_file.unlink(missing_ok=True)  # the next command starts the confirmed services
            return self.post(cid, f"Ambiente del progetto approvato: {note}. I controlli e la demo usano ora i servizi "
                                  f"dichiarati.", via=via)
        if not proj or self.jobs is None:
            return self.post(cid, f"Azione «{found.get('label')}» approvata ma non eseguibile qui (nessun progetto).", via=via)
        from .. import gitops
        if action == "pr":  # the body says how the factory checked the delivery, from its own records
            from .prbody import delivery_body
            args = {**args, "body": delivery_body(store.load(cid), str(args.get("body") or ""))}
        try:
            job = gitops.start_job(self.jobs, self.db, proj, action, args, (found.get("detail") or {}).get("title") or action)
        except Exception as e:  # noqa: BLE001
            return self.post(cid, f"Azione «{found.get('label')}» approvata ma non avviata: {e}", via=via)
        self.update_conv(cid, lambda c: store.add_item(c, "job", job=job["id"], title=job.get("title"), status="running"))

        async def follow() -> None:
            for _ in range(3600):
                await asyncio.sleep(1)
                j = self.jobs.get(job["id"]) or {}
                if j.get("status") in ("done", "failed", "cancelled"):
                    res = json.dumps(j.get("result"), ensure_ascii=False, default=str)[:3000]
                    self.post(cid, f"Azione «{found.get('label')}» approvata dall'utente ed eseguita dalla factory: "
                                   f"{j['status']}." + (f" Errore: {j.get('error')}" if j.get("error") else "")
                              + f"\nRisultato: {res}", via=via)
                    return
        asyncio.get_running_loop().create_task(follow())
        return self.get(cid)

    async def stop(self, cid: str) -> dict[str, Any]:
        """Stop the running turn: the engine is asked to interrupt (so the turn ends with its cost known); a turn
        that does not end within 30 seconds is cancelled."""
        self.update_conv(cid, lambda c: c.update(queue=[]))
        if self.runner is not None:
            for task in store.load(cid).get("tasks") or []:
                if task.get("status") not in ("done", "failed", "cancelled", "budget_exceeded", "interrupted"):
                    self.runner.cancel(task["id"])
        t = self._tasks.get(cid)
        if t and not t.done():
            self._stopping.add(cid)
            asked = False
            for e in [self._engine, *self._engines.values()]:
                if e is not None and hasattr(e, "interrupt"):
                    try:
                        asked = await e.interrupt(cid) or asked
                    except Exception:  # noqa: BLE001 - fall back to cancelling
                        pass
            if asked:
                try:
                    await asyncio.wait_for(asyncio.shield(t), 30)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            if not t.done():
                t.cancel()
        return self.get(cid)

    async def reap_idle_boxes(self, idle_s: float | None = None) -> list[str]:
        """Stop the dev box (with its demo) of every conversation quiet for idle_s: nothing keeps running for a
        chat nobody is using. The next turn starts the box again (DevBox.ensure)."""
        import time as _t
        from ..config import limits_config
        if idle_s is None:
            idle_s = float(((limits_config().get("overseer") or {}).get("devbox") or {}).get("idle_minutes") or 30) * 60
        busy = {r["conv"] for r in self.db.conn.execute(
            "SELECT json_extract(limits, '$.conversation') AS conv FROM runs WHERE status IN "
            "('running', 'queued', 'waiting', 'paused')").fetchall() if r["conv"]}
        stopped = []
        for c in store.list_all():
            cid = c["id"]
            box = self.box(cid)
            if box.name not in procs.CONTAINERS:
                continue
            working = (cid in self._tasks and not self._tasks[cid].done()) or c.get("status") in ("working", "queued")
            if working or cid in busy or _t.time() - float(c.get("updated_at") or 0) < idle_s:
                continue
            await box.stop()
            stopped.append(cid)
        return stopped

    async def delete(self, cid: str) -> None:
        await self.stop(cid)
        await self.box(cid).stop()
        self._boxes.pop(cid, None)
        import shutil
        conv = store.load(cid)
        if conv.get("workspace"):
            from ..janitor import release_workspace
            from pathlib import Path
            proj = self.db.get_project(conv["project_id"]) if conv.get("project_id") else None
            await release_workspace(Path(conv["workspace"]), (proj or {}).get("path"), conv.get("branch"),
                                    "conversation deleted")
        shutil.rmtree(store.cdir(cid), ignore_errors=True)

    async def restart_demo(self, cid: str) -> dict[str, Any]:
        conv = store.load(cid)
        demo = conv.get("demo") or {}
        if not demo.get("port"):
            raise ValueError("nessuna demo da riavviare")
        out = await ToolBox(self, cid).demo(int(demo["port"]), demo.get("command") or "", demo.get("path") or "/")
        if out.startswith("error:"):
            raise RuntimeError(out[6:].strip()[:1500])
        return self.get(cid)

    # -- turn records ----------------------------------------------------------------------------------------
    async def _head(self, conv: dict[str, Any]) -> str | None:
        from pathlib import Path

        from .. import workspace as W
        ws = conv.get("workspace")
        if not ws or not Path(ws).is_dir():
            return None
        try:
            return (await W.git("rev-parse", "HEAD", cwd=Path(ws), timeout=30)).strip() or None
        except Exception:  # noqa: BLE001
            return None

    async def _record_turn(self, cid: str, text: str, started: float, head0: str | None, res: dict[str, Any],
                           status: str) -> None:
        """What the turn did, kept with the conversation: duration, cost, models, the overseer's tool calls, the
        subagents with their model and work, the commits it added. Shown inline and in «Attività»."""
        from pathlib import Path

        from .. import workspace as W
        conv = store.load(cid)
        commits: list[str] = []
        shortstat = ""
        head1 = await self._head(conv)
        base = head0 or conv.get("base")
        if head1 and base and head1 != base:
            ws = Path(conv["workspace"])
            try:
                log = await W.git("log", "--format=%h %s", f"{base}..{head1}", cwd=ws, timeout=30)
                commits = [x for x in log.splitlines() if x.strip()][:50]
                shortstat = (await W.git("diff", "--shortstat", base, head1, cwd=ws, timeout=30)).strip()
            except Exception:  # noqa: BLE001
                pass
        stats = res.get("stats") or {}
        entry = {"n": int(conv.get("turns") or 0), "started": started, "ended": time.time(),
                 "request": text[:300], "auto": text.startswith("(messaggio automatico"),
                 "cost": round(float(res.get("cost") or 0), 5), "status": status,
                 "sdk_cost": res.get("sdk_cost"), "sdk_models": res.get("sdk_models") or {},
                 "api_calls": int(res.get("turns") or 0),
                 "cache_read": int(res.get("cached_in") or 0), "cache_write": int(res.get("cache_write") or 0),
                 "cache_write_1h": int(res.get("cache_write_1h") or 0),
                 "subtype": res.get("subtype") or "", "model": res.get("model") or "",
                 "tools": stats.get("tools") or {}, "agents": stats.get("agents") or [],
                 "models": stats.get("models") or {}, "skills": stats.get("skills") or [],
                 "commits": commits, "shortstat": shortstat}

        def add(c: dict[str, Any]) -> None:
            c.setdefault("log", []).append(entry)
            store.add_item(c, "turn", turn=entry)
        self.update_conv(cid, add)

    # -- turns -----------------------------------------------------------------------------------------------
    async def _recap(self, conv: dict[str, Any], text: str) -> tuple[dict[str, Any], str]:
        """A session whose cache expired and whose context is large restarts from a recap (recap.py)."""
        from . import recap
        from .engine import _model
        try:
            found = recap.due(conv, _model("overseer")[0])
        except Exception:  # noqa: BLE001 - never block a turn on this
            found = None
        if not found:
            return conv, text
        path, tokens = found
        self.update_conv(conv["id"], lambda c: store.add_item(c, "activity", tool="riassunto",
                                                              target=f"{tokens // 1000}k token di contesto", sub=False))
        try:
            summary, cost = await recap.make(conv, path, self.db, self.bus)
        except Exception as e:  # noqa: BLE001 - the session is resumed as it is
            self.update_conv(conv["id"], lambda c: store.add_item(
                c, "error", text=f"Riassunto non riuscito, riprendo la sessione com'è: {str(e)[:200]}"))
            return store.load(conv["id"]), text
        if not summary:
            return store.load(conv["id"]), text

        def fresh(c: dict[str, Any]) -> None:
            c["spent"] = round(float(c.get("spent") or 0) + cost, 5)
            c["sdk_session"] = None
            store.add_item(c, "recap", text=summary, tokens=tokens, cost=round(cost, 5), session=path.stem)
        self.update_conv(conv["id"], fresh)
        conv = store.load(conv["id"])
        conv["turn_cap"] = self.turn_cap(conv)
        return conv, recap.preface(summary) + text

    def turn_cap(self, conv: dict[str, Any]) -> float:
        """What one turn may spend: the conversation's budget left, within the factory's daily, monthly and
        per-project caps (the SDK stops the turn there)."""
        from ..budget import start_of_day, start_of_month
        from ..config import limits_config
        g = limits_config().get("global") or {}
        left = [float(conv.get("max_usd") or 10) - float(conv.get("spent") or 0)]
        if g.get("daily_usd") is not None:
            left.append(float(g["daily_usd"]) - self.db.spend_since(start_of_day()))
        if g.get("monthly_usd") is not None:
            left.append(float(g["monthly_usd"]) - self.db.spend_since(start_of_month()))
        if conv.get("project_id") and g.get("project_daily_usd") is not None:
            left.append(float(g["project_daily_usd"]) - self.db.spend_since(start_of_day(), conv["project_id"]))
        return round(max(0.0, min(left)), 3)

    def _start(self, cid: str, text: str) -> None:
        self._tasks[cid] = asyncio.get_running_loop().create_task(self._turn(cid, text))

    async def _turn(self, cid: str, text: str) -> None:
        conv = store.load(cid)
        self.update_conv(cid, lambda c: c.update(status="working", error=None))
        tb = ToolBox(self, cid)
        budget = RunBudget(bus_id(cid), conv.get("project_id"), {"max_usd": conv.get("max_usd") or 10,
                                                                "max_wall_minutes": 600}, self.db, self.bus)
        budget.spent = float(conv.get("spent") or 0)
        status, err = "idle", None

        def emit(kind: str, data: dict[str, Any]) -> None:
            def add(c: dict[str, Any]) -> None:
                if kind == "text":
                    store.add_item(c, "assistant", text=data["text"])
                elif kind == "tool":
                    store.add_item(c, "activity", tool=data["name"], target=data.get("target", ""),
                                   sub=bool(data.get("sub")))
                elif kind == "todos":
                    c["todos"] = [{"content": str(t.get("content") or "")[:300], "status": t.get("status")}
                                  for t in data["todos"] if isinstance(t, dict)][:60]
                elif kind == "session":
                    c["sdk_session"] = data["session_id"]
            self.update_conv(cid, add)

        started = time.time()
        head0 = await self._head(conv)
        res: dict[str, Any] = {}
        try:
            await budget.gate(0.05)
            restored = await tb.ensure_workspace()
            if restored and restored != "restored":
                raise RuntimeError(restored)
            if restored:
                text = ("(nota della factory: la copia di lavoro è stata ripristinata dal branch; file non versionati "
                        "come node_modules e database locali vanno ricreati)\n\n" + text)
            if self._slots.locked():
                self.update_conv(cid, lambda c: c.update(status="queued"))
            async with self._slots:
                self.update_conv(cid, lambda c: c.update(status="working"))
                conv = store.load(cid)
                conv["turn_cap"] = self.turn_cap(conv)
                if conv.get("model_profile"):  # this turn's roles under the conversation's own model template
                    from ..config import RUN_PROFILE
                    RUN_PROFILE.set(conv["model_profile"])
                conv, text = await self._recap(conv, text)
                res = await self.engine(conv).run(conv, text, tb, emit)
            cost = float(res.get("cost") or 0)
            budget.record(cost)
            if cost:
                self.db.add_usage(bus_id(cid), conv.get("project_id"), None, "overseer", str(res.get("model")),
                                  int(res.get("tokens_in") or 0), int(res.get("tokens_out") or 0),
                                  int(res.get("cached_in") or 0), cost, False)

            def done(c: dict[str, Any]) -> None:
                c["spent"] = round(float(c.get("spent") or 0) + cost, 5)
                c["turns"] = int(c.get("turns") or 0) + 1
                if res.get("session_id"):
                    c["sdk_session"] = res["session_id"]
                sub = res.get("subtype") or ""
                if cid in self._stopping:
                    store.add_item(c, "error", text="Interrotto su richiesta: scrivi come proseguire.")
                elif sub == "error_max_budget_usd":
                    store.add_item(c, "error", text=f"Budget della conversazione raggiunto (${c['max_usd']:.2f}): "
                                   "alzalo in alto a destra e scrivi «continua».")
                elif sub == "error_max_turns":
                    store.add_item(c, "error", text="Limite di passi raggiunto: scrivi «continua» per proseguire.")
                elif res.get("is_error"):
                    store.add_item(c, "error", text=f"Errore dell'agente: {res.get('result', '')[:1500] or sub}")
            self.update_conv(cid, done)
        except asyncio.CancelledError:
            status = "idle"
            self.update_conv(cid, lambda c: store.add_item(c, "error", text="Interrotto (il costo di questo turno "
                                                           "non è stato registrato)."))
        except BudgetExceeded as e:
            status, err = "error", str(e)
            self.update_conv(cid, lambda c: store.add_item(c, "error", text=f"Budget: {e}"))
        except Exception as e:  # noqa: BLE001 - shown in the conversation, the next message can retry
            status, err = "error", f"{type(e).__name__}: {e}"
            tb_text = traceback.format_exc()[-2000:]
            self.update_conv(cid, lambda c: store.add_item(c, "error", text=f"{type(e).__name__}: {str(e)[:1500]}",
                                                           detail=tb_text))
        finally:
            try:
                await self._record_turn(cid, text, started, head0, res, status)
            except Exception:  # noqa: BLE001 - the record is a convenience, never fail the turn on it
                pass
            self._stopping.discard(cid)

            def end(c: dict[str, Any]) -> None:
                waiting = any(i.get("kind") == "card" and not i.get("answered") for i in c["items"][-40:])
                c["status"] = "waiting_user" if waiting and status == "idle" else status
                c["error"] = err
            self.update_conv(cid, end)
            nxt = store.load(cid).get("queue") or []
            nudge = self._nudge(cid) if status == "idle" and not nxt else None
            if nxt and status != "error":
                self.update_conv(cid, lambda c: c.update(queue=[]))
                self._start(cid, "\n\n".join(nxt))
            elif nudge:
                self._start(cid, nudge)
            else:
                self._tasks.pop(cid, None)

    NUDGE = ("(messaggio automatico della factory) Hai chiuso il turno senza consegnare e senza fare domande. "
             "Nulla continua dopo la fine del turno: niente in background, nessun risveglio. Se il lavoro non è "
             "finito, continualo ora; se è finito, verifica e chiama deliver; se sei bloccato, spiega perché "
             "e chiedi con ask_user.")

    def _nudge(self, cid: str) -> str | None:
        """In delegated mode a turn that ends with neither a delivery nor a question, after a user message, gets one
        automatic «go on» (the agent may have stopped to wait for something that cannot come)."""
        if cid in self._stopping:
            return None
        c = store.load(cid)
        if c.get("autonomy") != "delegated" or c.get("status") != "idle":
            return None
        since = []
        for it in reversed(c["items"]):
            if it["kind"] == "user":
                if it.get("auto"):
                    return None  # already nudged since the user's last message
                break
            since.append(it["kind"])
        if not since or "delivery" in since or "card" in since or "error" in since:
            return None
        self.update_conv(cid, lambda x: store.add_item(x, "user", text=self.NUDGE, auto=True))
        return self.NUDGE


EVENT_TEXT = {"plan": "piano", "task": "goldfish", "checks": "controlli", "verify": "verifica", "delivery": "consegna",
              "demo": "demo", "project": "progetto", "job": "azione", "autonomy": "autonomia"}


def _event(it: dict[str, Any]) -> dict[str, Any] | None:
    """One conversation item as a line of the timeline, or None for the chatter (text, tool calls)."""
    k = it.get("kind")
    if k == "user" and not it.get("auto"):
        return {"kind": "request", "text": str(it.get("text") or "").splitlines()[0][:200] if it.get("text") else ""}
    if k == "card":
        sub = it.get("card")
        text = {"questions": f"{len(it.get('questions') or [])} domande", "plan": "piano da approvare",
                "action": f"azione da approvare: {it.get('label')}"}.get(sub, sub)
        return {"kind": f"card_{sub}", "text": text, "answered": it.get("answered")}
    if k == "task":
        return {"kind": "task", "text": f"{it.get('task')}{(': ' + it['label']) if it.get('label') else ''}",
                "status": it.get("status"), "cost": it.get("cost"), "run": it.get("run")}
    if k == "plan":
        return {"kind": "plan", "text": f"critico, giro {it.get('round')}: {it.get('verdict')}", "status": it.get("status")}
    if k == "checks":
        return {"kind": "checks", "text": ("tutti superati" if it.get("ok") else "falliti") + f" su {str(it.get('head'))[:8]}",
                "status": "ok" if it.get("ok") else "fail"}
    if k == "verify":
        return {"kind": "verify", "text": f"verifica giro {it.get('round')}: {it.get('verdict')}", "status": it.get("verdict"),
                "run": it.get("run")}
    if k == "delivery":
        v = (it.get("verify") or {}).get("verdict")
        return {"kind": "delivery", "text": f"consegna{(' · verifica ' + v) if v else ''}", "status": v or "ok"}
    if k == "turn":
        t = it.get("turn") or {}
        return {"kind": "turn", "text": f"turno {t.get('n', 0) + 1}", "cost": t.get("cost"), "status": t.get("status")}
    if k in ("demo", "project", "job", "error", "autonomy"):
        return {"kind": k, "text": str(it.get("url") or it.get("name") or it.get("title") or it.get("text") or
                                       it.get("mode") or "")[:200]}
    return None

