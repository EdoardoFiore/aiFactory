"""SQLite persistence: projects, runs, steps, events, usage, approvals."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
  settings TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, project_id TEXT, pipeline TEXT NOT NULL, status TEXT NOT NULL,
  inputs TEXT NOT NULL DEFAULT '{}', limits TEXT NOT NULL DEFAULT '{}',
  cost_usd REAL NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0, llm_calls INTEGER NOT NULL DEFAULT 0,
  workspace TEXT, branch TEXT, base_commit TEXT, error TEXT, summary TEXT,
  created_at REAL NOT NULL, started_at REAL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS steps (
  run_id TEXT NOT NULL, step_id TEXT NOT NULL, seq INTEGER NOT NULL, name TEXT, type TEXT,
  status TEXT NOT NULL, role TEXT, model TEXT, round INTEGER,
  cost_usd REAL NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0, llm_calls INTEGER NOT NULL DEFAULT 0,
  output_name TEXT, error TEXT, started_at REAL, finished_at REAL,
  PRIMARY KEY (run_id, step_id)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL NOT NULL,
  kind TEXT NOT NULL, step_id TEXT, data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, project_id TEXT, step_id TEXT,
  role TEXT, model TEXT, ts REAL NOT NULL, tokens_in INTEGER, tokens_out INTEGER,
  cached_in INTEGER, cost_usd REAL NOT NULL, mock INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
CREATE TABLE IF NOT EXISTS http_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, step_id TEXT, connection TEXT NOT NULL,
  method TEXT NOT NULL, url TEXT NOT NULL, status INTEGER, ms INTEGER, is_read INTEGER NOT NULL,
  error TEXT, file TEXT, resp_chars INTEGER, ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS http_calls_run ON http_calls(run_id, id);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, project_id TEXT, status TEXT NOT NULL,
  step TEXT, log TEXT NOT NULL DEFAULT '[]', result TEXT, error TEXT, started REAL NOT NULL, finished REAL,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS jobs_started ON jobs(started);
CREATE TABLE IF NOT EXISTS assistant_sessions (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  data TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS approvals (
  run_id TEXT NOT NULL, step_id TEXT NOT NULL, status TEXT NOT NULL, message TEXT,
  note TEXT, created_at REAL NOT NULL, decided_at REAL, kind TEXT NOT NULL DEFAULT 'approval',
  payload TEXT, answer TEXT, PRIMARY KEY (run_id, step_id)
);
"""

# columns added after the first release: (table, column, definition)
INTERRUPTED = "server fermato durante il run"  # the error of runs a stop or a crash cut short

MIGRATIONS = [
    ("approvals", "kind", "TEXT NOT NULL DEFAULT 'approval'"),
    ("approvals", "payload", "TEXT"),
    ("approvals", "answer", "TEXT"),
    ("runs", "resumed_by", "TEXT"),
    ("runs", "outcome", "TEXT"),  # done | changed | no_change | rejected | blocked_env | budget | failed | ...
]

RUN_FIELDS = {
    "status", "cost_usd", "tokens_in", "tokens_out", "llm_calls", "workspace", "branch",
    "base_commit", "error", "summary", "started_at", "finished_at", "limits", "project_id", "resumed_by",
    "outcome",
}
STEP_FIELDS = {
    "name", "type", "status", "role", "model", "round", "output_name", "error",
    "started_at", "finished_at",
}


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            for table, col, ddl in MIGRATIONS:
                cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        self._seq = 0

    # -- helpers -------------------------------------------------------------
    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    # -- projects ------------------------------------------------------------
    def add_project(self, pid: str, name: str, path: str, settings: dict) -> None:
        self.execute(
            "INSERT INTO projects(id,name,path,settings,created_at) VALUES(?,?,?,?,?)",
            (pid, name, path, json.dumps(settings), time.time()),
        )

    def get_project(self, pid: str) -> dict | None:
        p = self.one("SELECT * FROM projects WHERE id=?", (pid,))
        if p:
            p["settings"] = json.loads(p["settings"] or "{}")
        return p

    def project_by_path(self, path: str) -> dict | None:
        p = self.one("SELECT * FROM projects WHERE path=?", (path,))
        if p:
            p["settings"] = json.loads(p["settings"] or "{}")
        return p

    def list_projects(self) -> list[dict]:
        rows = self.query("SELECT * FROM projects ORDER BY created_at DESC")
        for p in rows:
            p["settings"] = json.loads(p["settings"] or "{}")
        return rows

    def update_project_settings(self, pid: str, settings: dict) -> None:
        self.execute("UPDATE projects SET settings=? WHERE id=?", (json.dumps(settings), pid))

    def delete_project(self, pid: str) -> None:
        self.execute("DELETE FROM projects WHERE id=?", (pid,))

    # -- runs ----------------------------------------------------------------
    def insert_run(self, rid: str, project_id: str | None, pipeline: str, inputs: dict, limits: dict) -> None:
        self.execute(
            "INSERT INTO runs(id,project_id,pipeline,status,inputs,limits,created_at) VALUES(?,?,?,?,?,?,?)",
            (rid, project_id, pipeline, "queued", json.dumps(inputs), json.dumps(limits), time.time()),
        )

    def update_run(self, rid: str, **fields: Any) -> None:
        bad = set(fields) - RUN_FIELDS
        if bad:
            raise ValueError(f"bad run fields {bad}")
        if "limits" in fields and not isinstance(fields["limits"], str):
            fields["limits"] = json.dumps(fields["limits"])
        cols = ",".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), rid))

    def add_run_usage(self, rid: str, cost: float, tin: int, tout: int) -> None:
        self.execute(
            "UPDATE runs SET cost_usd=cost_usd+?, tokens_in=tokens_in+?, tokens_out=tokens_out+?, "
            "llm_calls=llm_calls+1 WHERE id=?",
            (cost, tin, tout, rid),
        )

    def get_run(self, rid: str) -> dict | None:
        r = self.one("SELECT * FROM runs WHERE id=?", (rid,))
        if r:
            r["inputs"] = json.loads(r["inputs"] or "{}")
            r["limits"] = json.loads(r["limits"] or "{}")
        return r

    def list_runs(self, limit: int = 100, project_id: str | None = None) -> list[dict]:
        if project_id:
            rows = self.query(
                "SELECT * FROM runs WHERE project_id=? ORDER BY created_at DESC LIMIT ?", (project_id, limit)
            )
        else:
            rows = self.query("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["inputs"] = json.loads(r["inputs"] or "{}")
            r["limits"] = json.loads(r["limits"] or "{}")
        return rows

    def mark_interrupted(self) -> None:
        self.execute(
            "UPDATE runs SET status='interrupted', finished_at=?, error=COALESCE(error, ?) "
            "WHERE status IN ('queued','running','waiting')",
            (time.time(), INTERRUPTED),
        )
        self.execute("UPDATE steps SET status='interrupted' WHERE status IN ('running','waiting')")
        self.execute("UPDATE approvals SET status='expired' WHERE status='pending'")

    # -- steps ---------------------------------------------------------------
    def upsert_step(self, rid: str, sid: str, **fields: Any) -> None:
        bad = set(fields) - STEP_FIELDS
        if bad:
            raise ValueError(f"bad step fields {bad}")
        with self.lock:
            exists = self.conn.execute(
                "SELECT 1 FROM steps WHERE run_id=? AND step_id=?", (rid, sid)
            ).fetchone()
            if exists:
                if fields:
                    cols = ",".join(f"{k}=?" for k in fields)
                    self.conn.execute(
                        f"UPDATE steps SET {cols} WHERE run_id=? AND step_id=?", (*fields.values(), rid, sid)
                    )
            else:
                self._seq += 1
                seq = self.conn.execute(
                    "SELECT COALESCE(MAX(seq),0)+1 FROM steps WHERE run_id=?", (rid,)
                ).fetchone()[0]
                fields.setdefault("status", "pending")
                cols = ["run_id", "step_id", "seq", *fields.keys()]
                self.conn.execute(
                    f"INSERT INTO steps({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                    (rid, sid, seq, *fields.values()),
                )

    def add_step_usage(self, rid: str, sid: str, model: str, cost: float, tin: int, tout: int) -> None:
        self.execute(
            "UPDATE steps SET cost_usd=cost_usd+?, tokens_in=tokens_in+?, tokens_out=tokens_out+?, "
            "llm_calls=llm_calls+1, model=? WHERE run_id=? AND step_id=?",
            (cost, tin, tout, model, rid, sid),
        )

    def list_steps(self, rid: str) -> list[dict]:
        return self.query("SELECT * FROM steps WHERE run_id=? ORDER BY seq", (rid,))

    # -- events --------------------------------------------------------------
    def add_event(self, rid: str | None, ts: float, kind: str, sid: str | None, data: dict) -> int:
        cur = self.execute(
            "INSERT INTO events(run_id,ts,kind,step_id,data) VALUES(?,?,?,?,?)",
            (rid, ts, kind, sid, json.dumps(data, default=str)),
        )
        return int(cur.lastrowid)

    def events_after(self, rid: str | None, after: int, limit: int = 1000) -> list[dict]:
        if rid:
            rows = self.query(
                "SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id DESC LIMIT ?", (rid, after, limit)
            )
        else:
            rows = self.query("SELECT * FROM events WHERE id>? ORDER BY id DESC LIMIT ?", (after, limit))
        rows.reverse()
        for e in rows:
            e["data"] = json.loads(e["data"] or "{}")
        return rows

    # -- usage ---------------------------------------------------------------
    def add_usage(self, rid: str, project_id: str | None, sid: str | None, role: str, model: str,
                  tin: int, tout: int, cached: int, cost: float, mock: bool) -> None:
        self.execute(
            "INSERT INTO usage(run_id,project_id,step_id,role,model,ts,tokens_in,tokens_out,cached_in,cost_usd,mock)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (rid, project_id, sid, role, model, time.time(), tin, tout, cached, cost, int(mock)),
        )

    def spend_since(self, ts: float, project_id: str | None = None) -> float:
        if project_id:
            r = self.one(
                "SELECT COALESCE(SUM(cost_usd),0) s FROM usage WHERE ts>=? AND mock=0 AND project_id=?",
                (ts, project_id),
            )
        else:
            r = self.one("SELECT COALESCE(SUM(cost_usd),0) s FROM usage WHERE ts>=? AND mock=0", (ts,))
        return float(r["s"]) if r else 0.0

    def usage_by_model(self, ts: float) -> list[dict]:
        return self.query(
            "SELECT model, role, COUNT(*) calls, SUM(tokens_in) tin, SUM(tokens_out) tout, SUM(cost_usd) cost,"
            " MAX(mock) mock FROM usage WHERE ts>=? GROUP BY model, role ORDER BY cost DESC",
            (ts,),
        )

    # -- third-party HTTP calls ------------------------------------------------
    def add_http_call(self, rid: str | None, sid: str | None, conn: str, method: str, url: str,
                      status: int | None, ms: int, read: bool, error: str | None, file: str, resp_chars: int) -> None:
        self.execute(
            "INSERT INTO http_calls(run_id,step_id,connection,method,url,status,ms,is_read,error,file,resp_chars,ts)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, sid, conn, method, url, status, ms, 1 if read else 0, error, file, resp_chars, time.time()))

    def http_calls(self, rid: str | None = None, conn: str | None = None, limit: int = 500) -> list[dict]:
        where, args = [], []
        if rid:
            where.append("run_id=?")
            args.append(rid)
        if conn:
            where.append("connection=?")
            args.append(conn)
        sql = "SELECT * FROM http_calls" + (" WHERE " + " AND ".join(where) if where else "")
        return self.query(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))

    # -- approvals -----------------------------------------------------------
    def add_approval(self, rid: str, sid: str, message: str, kind: str = "approval",
                     payload: dict | None = None) -> None:
        """A pending human decision: an approval, or a round of questions (kind 'questions', payload
        holds them). The same row records the answer, so the UI and Telegram show one shared state."""
        self.execute(
            "INSERT OR REPLACE INTO approvals(run_id,step_id,status,message,created_at,kind,payload) "
            "VALUES(?,?,?,?,?,?,?)",
            (rid, sid, "pending", message, time.time(), kind,
             json.dumps(payload, ensure_ascii=False) if payload is not None else None),
        )

    def decide_approval(self, rid: str, sid: str, status: str, note: str | None,
                        answer: dict | None = None) -> None:
        self.execute(
            "UPDATE approvals SET status=?, note=?, decided_at=?, answer=COALESCE(?, answer) "
            "WHERE run_id=? AND step_id=?",
            (status, note, time.time(), json.dumps(answer, ensure_ascii=False) if answer is not None else None,
             rid, sid),
        )

    def approvals(self, rid: str) -> list[dict]:
        rows = self.query("SELECT * FROM approvals WHERE run_id=? ORDER BY created_at", (rid,))
        for a in rows:
            for k in ("payload", "answer"):
                a[k] = json.loads(a[k]) if a.get(k) else None
        return rows

    def pending_approvals(self) -> list[dict]:
        rows = self.query("SELECT * FROM approvals WHERE status='pending' ORDER BY created_at")
        for a in rows:
            for k in ("payload", "answer"):
                a[k] = json.loads(a[k]) if a.get(k) else None
        return rows
