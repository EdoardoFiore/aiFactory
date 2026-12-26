"""Background activities of the panel that are not pipeline runs: clones, sandbox preparation, and so on.

Every job is stored in the database (status, log tail, result) and announced on the event bus as
`job` events, so the UI can show what the portal is doing from any page, after a reload and after a
restart (jobs that were running when the server stopped are marked as interrupted).
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from typing import Any, Awaitable, Callable

MAX_LOG = 400


class Job:
    def __init__(self, reg: "Jobs", row: dict[str, Any]):
        self.reg = reg
        self.id = row["id"]
        self.row = row
        self._last_pub = 0.0
        self._last_save = 0.0

    def log(self, line: str) -> None:
        line = line.rstrip()[:500]
        if not line:
            return
        self.row["log"] = (self.row["log"] + [line])[-MAX_LOG:]
        now = time.time()
        if now - self._last_save > 2:
            self._last_save = now
            self.reg._save(self.row)
        if now - self._last_pub > 0.5:
            self._last_pub = now
            self.reg._publish(self.row, line=line)

    def step(self, text: str) -> None:
        """A milestone: logged, saved and announced right away."""
        self.row["step"] = text[:200]
        self.row["log"] = (self.row["log"] + [f"▸ {text}"])[-MAX_LOG:]
        self.reg._save(self.row)
        self.reg._publish(self.row, line=f"▸ {text}")


class Jobs:
    def __init__(self, db: Any, bus: Any):
        self.db = db
        self.bus = bus
        self.tasks: dict[str, asyncio.Task] = {}
        db.execute("UPDATE jobs SET status='interrupted', finished=?, error='server restarted while running' "
                   "WHERE status='running'", (time.time(),))

    # -- storage ----------------------------------------------------------------------
    def _save(self, r: dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE jobs SET status=?, step=?, log=?, result=?, error=?, finished=? WHERE id=?",
            (r["status"], r.get("step"), json.dumps(r["log"], ensure_ascii=False),
             json.dumps(r.get("result"), ensure_ascii=False, default=str), r.get("error"), r.get("finished"), r["id"]))

    def _publish(self, r: dict[str, Any], **extra: Any) -> None:
        self.bus.publish(None, "job", None, id=r["id"], job_kind=r["kind"], title=r["title"], status=r["status"],
                         project_id=r.get("project_id"), step=r.get("step"), **extra)

    @staticmethod
    def _row(row: dict[str, Any]) -> dict[str, Any]:
        row = dict(row)
        row["log"] = json.loads(row.get("log") or "[]")
        row["result"] = json.loads(row["result"]) if row.get("result") else None
        return row

    def get(self, jid: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        return self._row(row) if row else None

    def list(self, limit: int = 50, project_id: str | None = None, active: bool = False) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM jobs", []
        where = []
        if project_id:
            where.append("project_id=?")
            args.append(project_id)
        if active:
            where.append("status='running'")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY (status='running') DESC, started DESC LIMIT ?"
        args.append(limit)
        out = []
        for r in self.db.query(sql, args):
            r = self._row(r)
            r["log"] = r["log"][-3:]  # the list shows the last lines; the detail has the whole tail
            out.append(r)
        return out

    def active_count(self) -> int:
        return int((self.db.one("SELECT COUNT(*) n FROM jobs WHERE status='running'") or {}).get("n") or 0)

    # -- lifecycle ----------------------------------------------------------------------
    def start(self, kind: str, title: str, work: Callable[[Job], Awaitable[Any]],
              project_id: str | None = None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        loop = asyncio.get_running_loop()  # before the row exists: a job that cannot start leaves nothing behind
        jid = secrets.token_hex(5)
        row = {"id": jid, "kind": kind, "title": title[:200], "project_id": project_id, "status": "running",
               "step": None, "log": [], "result": None, "error": None, "started": time.time(), "finished": None,
               "meta": json.dumps(meta or {}, ensure_ascii=False)}
        self.db.execute("INSERT INTO jobs(id,kind,title,project_id,status,step,log,result,error,started,finished,meta) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (jid, kind, row["title"], project_id, "running", None, "[]", None, None, row["started"], None,
                         row["meta"]))
        job = Job(self, row)
        self._publish(row)
        self.tasks[jid] = loop.create_task(self._run(job, work))
        return self.get(jid) or row

    async def _run(self, job: Job, work: Callable[[Job], Awaitable[Any]]) -> None:
        r = job.row
        try:
            res = await work(job)
            r["result"] = res
            if isinstance(res, dict) and res.get("_failed"):
                r["status"] = "failed"
                r["error"] = str(res.pop("_failed"))[:4000]
            else:
                r["status"] = "done"
        except asyncio.CancelledError:
            r["status"] = "cancelled"
            r["error"] = "stopped by the user"
        except Exception as e:
            r["status"] = "failed"
            r["error"] = f"{e}"[:4000]
        finally:
            r["finished"] = time.time()
            self._save(r)
            self._publish(r, line=r.get("error") or "")
            self.tasks.pop(job.id, None)

    def active_ids(self) -> set[str]:
        return {j for j, t in self.tasks.items() if not t.done()}

    async def shutdown(self, timeout: float = 20) -> None:
        """Stop running jobs and give their cleanup (containers, worktrees) time to finish."""
        tasks = [t for t in self.tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)

    def cancel(self, jid: str) -> bool:
        t = self.tasks.get(jid)
        if not t:
            return False
        t.cancel()
        return True

    async def wait(self, jid: str, timeout: float = 3600) -> dict[str, Any]:
        t = self.tasks.get(jid)
        if t:
            await asyncio.wait_for(asyncio.shield(t), timeout=timeout)
        return self.get(jid) or {}
