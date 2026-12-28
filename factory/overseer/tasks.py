"""Goldfish tasks: the pipelines with a `task:` block, started by the overseer as runs of their own.

Each task does one thing with a fresh context (study a domain, approve a plan, build a slice, review, verify a
flow, verify a delivery) and is an ordinary run: visible in Monitor and «Attività», capped by its own budget,
on the conversation's model template. A run started here carries `conversation` in its limits. A finished build
task's branch is merged into the conversation's branch by the factory; a conflict is left to the overseer.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from .. import workspace as W
from ..config import DATA_DIR, PIPELINES_DIR, limits_config
from . import store

FACTORY_ONLY = {"plan-check", "verify"}  # started by plan_submit and deliver, never by hand
DONE = {"done", "failed", "cancelled", "budget_exceeded", "interrupted"}


def _cfg() -> dict[str, int]:
    c = (limits_config().get("overseer") or {})
    return {"per_conversation": int(c.get("max_tasks_per_conversation") or 6),
            "total": int(c.get("max_tasks_total") or 12)}


def catalog() -> list[dict[str, Any]]:
    from ..pipeline import load_yaml
    out = []
    for p in sorted(PIPELINES_DIR.glob("*.yaml")):
        try:
            d = load_yaml(p)
        except Exception:  # noqa: BLE001 - a broken file is listed in the pipelines view
            continue
        t = d.get("task")
        if not isinstance(t, dict):
            continue
        lim = {**((limits_config().get("run_defaults") or {})), **((limits_config().get("pipelines") or {}).get(p.stem) or {}),
               **(d.get("limits") or {})}
        out.append({"name": p.stem, "title": d.get("title", p.stem), "purpose": t.get("purpose", ""),
                    "when": t.get("when", ""), "returns": t.get("returns", ""), "writes": bool(t.get("writes")),
                    "cost": t.get("cost", ""), "max_usd": lim.get("max_usd"),
                    "needs_project": d.get("needs_project", True), "factory_only": p.stem in FACTORY_ONLY,
                    "inputs": [{"name": i["name"], "type": i.get("type", "text"), "required": bool(i.get("required")),
                                "label": i.get("label", ""), **({"default": i["default"]} if "default" in i else {})}
                               for i in d.get("inputs") or []]})
    return out


def catalog_text() -> str:
    """The catalog as the overseer's prompt shows it."""
    lines = []
    for t in catalog():
        ins = ", ".join(f"{i['name']}{'*' if i['required'] else ''}" for i in t["inputs"])
        lines.append(f"- **{t['name']}**{' (factory only)' if t['factory_only'] else ''}: {t['purpose']} "
                     f"When: {t['when']} Returns: {t['returns']}. Inputs: {ins}. Cost: {t['cost']}.")
    return "\n".join(lines)


def result_of(rid: str, name: str | None) -> Any:
    adir = DATA_DIR / "runs" / rid / "artifacts"
    for cand in ([name] if name else []) + ["report", "result"]:
        for ext in (".json", ".md", ".txt"):
            f = adir / f"{cand}{ext}"
            if f.is_file():
                text = f.read_text(encoding="utf-8", errors="replace")
                if ext == ".json":
                    try:
                        return json.loads(text)
                    except ValueError:
                        return text
                return text
    return None


async def head_of(ws: str | Path) -> str:
    return (await W.git("rev-parse", "HEAD", cwd=Path(ws), timeout=30)).strip()


def review_chain(conv: dict[str, Any], rid: str, most: int = 4) -> list[dict[str, Any]]:
    """A review and the earlier ones it follows (incremental reviews), newest first."""
    by = {t["id"]: t for t in conv.get("tasks") or []}
    out: list[dict[str, Any]] = []
    while rid in by and len(out) < most and by[rid] not in out:
        out.append(by[rid])
        rid = by[rid].get("follows") or ""
    return out


async def dirty(ws: str | Path) -> list[str]:
    out = await W.git("status", "--porcelain", cwd=Path(ws), timeout=60)
    return [x for x in out.splitlines() if x.strip()]


class Tasks:
    """The task operations of one conversation (`tb` is its ToolBox)."""

    def __init__(self, tb: Any):
        self.tb = tb
        self.svc = tb.svc

    # -- start -----------------------------------------------------------------------------------------------
    def running(self, cid: str | None = None) -> list[str]:
        out = []
        for c in store.list_all():
            if cid and c["id"] != cid:
                continue
            try:
                full = store.load(c["id"])
            except (KeyError, ValueError, OSError):
                continue
            out += [t["id"] for t in full.get("tasks") or [] if t.get("status") not in DONE]
        return out

    async def start(self, task: str, inputs: dict[str, Any], label: str = "", factory: bool = False) -> dict[str, Any]:
        meta = next((t for t in catalog() if t["name"] == task), None)
        if not meta:
            return {"error": f"unknown task {task}: see the catalog in your instructions"}
        if meta["factory_only"] and not factory:
            return {"error": f"{task} is started by the factory ({'plan_submit' if task == 'plan-check' else 'deliver'})"}
        conv = self.tb.conv()
        runner = getattr(self.svc, "runner", None)
        if runner is None:
            return {"error": "the factory's runner is not available"}
        cfg = _cfg()
        if len(self.running(conv["id"])) >= cfg["per_conversation"]:
            return {"error": f"already {cfg['per_conversation']} tasks running in this conversation: wait for some "
                             "(task_wait) before starting more"}
        if len(self.running()) >= cfg["total"]:
            return {"error": f"the factory runs {cfg['total']} tasks already: wait for some (task_wait)"}
        inputs = {k: v for k, v in (inputs or {}).items() if v not in (None, "")}
        ws = conv.get("workspace")
        project_id = conv.get("project_id")
        if meta["needs_project"] and not project_id:
            return {"error": f"{task} needs a project: create or open one first"}
        names = {i["name"] for i in meta["inputs"]}
        prev: dict[str, Any] | None = None
        if ws and project_id:
            if meta["writes"]:
                plan = conv.get("plan") or {}
                if plan.get("status") != "approved":
                    return {"error": "no approved plan: submit it with plan_submit first (build tasks start only "
                                     "after the plan is approved)"}
                d = await dirty(ws)
                if d:
                    return {"error": "the workspace has uncommitted changes; a builder starts from the last commit, so "
                                     "commit (or discard) them first:\n" + "\n".join(d[:20])}
                inputs["base"] = await head_of(ws)
            elif "head" in names and inputs.get("head") in (None, "", "HEAD"):
                inputs["head"] = await head_of(ws)
            if task == "review" and not inputs.get("full") and inputs.get("base") in (
                    None, "", conv.get("base"), conv.get("cycle_base")):
                prev = await self._last_review(conv, ws, inputs.get("head"))
            if prev:  # after fixes: only what changed since the last review, with its findings to check
                inputs["base"] = prev["head"]
                done = (await self.wait([prev["id"]], 0.5))[0]
                inputs["previous"] = f"Review {prev['id']} of {prev['head'][:10]}:\n" + str(done.get("result") or "")[:12000]
            if "base" in names and not inputs.get("base") and conv.get("base"):
                inputs["base"] = conv.get("cycle_base") or conv["base"]
        if "shots_root" in names:
            inputs["shots_root"] = str(store.cdir(conv["id"]) / "shots")
        left = self.tb.left()
        if left <= 0.02:
            return {"error": "the conversation's budget is used up: ask the user to raise it"}
        cap = min(float(meta.get("max_usd") or 5), left)
        limits = {"max_usd": round(cap, 3), "pause_on_warn": False, "conversation": conv["id"]}
        if conv.get("model_profile"):  # a conversation pinned to a model template (an eval run) keeps it
            limits["model_profile"] = conv["model_profile"]
        try:
            rid = await runner.start(project_id if meta["needs_project"] or project_id else None, task, inputs,
                                     limits, simulate=bool(conv.get("mock")), allow_extra_branch=True)
        except Exception as e:  # noqa: BLE001 - reported to the agent
            return {"error": f"{type(e).__name__}: {e}"}
        entry = {"id": rid, "task": task, "label": (label or inputs.get("slice") or "")[:200], "status": "running",
                 "started": time.time(), "max_usd": round(cap, 3), "head": inputs.get("head"),
                 "base": inputs.get("base"), "factory": factory,
                 **({"follows": prev["id"]} if prev else {})}

        def add(c: dict[str, Any]) -> None:
            c.setdefault("tasks", []).append(entry)
            store.add_item(c, "task", run=rid, task=task, label=entry["label"], status="running", title=meta["title"])
        self.tb._update(add)
        return {"id": rid, "task": task, "status": "running", "max_usd": round(cap, 3)}

    async def _last_review(self, conv: dict[str, Any], ws: str, head: str | None) -> dict[str, Any] | None:
        """The latest finished review of this delivery cycle on an earlier commit of the current branch: a new review
        then reads only the diff since it. None when there is none (the first review reads the whole cycle)."""
        from .checks import _is_ancestor
        base = conv.get("cycle_base") or conv.get("base")
        for t in sorted(conv.get("tasks") or [], key=lambda t: -float(t.get("started") or 0)):
            h = t.get("head")
            if t.get("task") != "review" or t.get("status") != "done" or not h or h == head or h == base:
                continue
            if await _is_ancestor(ws, h, head or "HEAD") and (not base or await _is_ancestor(ws, base, h)):
                return t
        return None

    # -- wait ------------------------------------------------------------------------------------------------
    async def wait(self, ids: list[str], timeout_min: float = 20) -> list[dict[str, Any]]:
        conv = self.tb.conv()
        mine = {t["id"]: t for t in conv.get("tasks") or []}
        ids = [i for i in ids if i in mine] or [t["id"] for t in conv.get("tasks") or [] if t.get("status") not in DONE]
        deadline = time.time() + max(0.5, min(float(timeout_min or 20), 90)) * 60
        out: dict[str, dict[str, Any]] = {}
        while True:
            for rid in ids:
                if rid in out:
                    continue
                r = self.svc.db.get_run(rid)
                if r and r["status"] in DONE:
                    out[rid] = await self._finish(rid, r)
            if len(out) == len(ids) or time.time() > deadline:
                break
            await asyncio.sleep(2)
        res = []
        for rid in ids:
            if rid in out:
                res.append(out[rid])
            else:
                r = self.svc.db.get_run(rid) or {}
                res.append({"id": rid, "task": mine[rid]["task"], "status": r.get("status", "running"),
                            "note": "still running: call task_wait again"})
        return res

    async def _finish(self, rid: str, r: dict[str, Any]) -> dict[str, Any]:
        """Record a finished task in the conversation (cost, status) once, merge a build's branch, give the result."""
        conv = self.tb.conv()
        entry = next((t for t in conv.get("tasks") or [] if t["id"] == rid), {})
        from ..pipeline import load_pipeline
        try:
            pipe = load_pipeline(entry.get("task") or r["pipeline"])
        except Exception:  # noqa: BLE001
            pipe = {}
        cost = float(r.get("cost_usd") or 0)
        result = result_of(rid, pipe.get("result"))
        info: dict[str, Any] = {"id": rid, "task": entry.get("task") or r["pipeline"], "status": r["status"],
                                "outcome": r.get("outcome"), "cost_usd": round(cost, 4),
                                "error": (r.get("error") or "")[:1500] or None, "result": result}
        if entry.get("status") in DONE:  # already recorded: a second wait on it
            info["merge"] = entry.get("merge")
            return info
        merge = None
        if entry.get("task") and pipe.get("workspace") == "write" and r["status"] == "done" and r.get("branch"):
            merge = await self.merge(r["branch"], entry.get("label") or rid)
            info["merge"] = merge

        def upd(c: dict[str, Any]) -> None:
            for t in c.get("tasks") or []:
                if t["id"] == rid and t.get("status") not in DONE:
                    t.update(status=r["status"], outcome=r.get("outcome"), cost=round(cost, 5), ended=time.time(),
                             merge=merge, error=info["error"])
                    c["spent"] = round(float(c.get("spent") or 0) + cost, 5)
                    c["tasks_spent"] = round(float(c.get("tasks_spent") or 0) + cost, 5)
            for it in reversed(c["items"]):
                if it.get("kind") == "task" and it.get("run") == rid:
                    it.update(status=r["status"], outcome=r.get("outcome"), cost=round(cost, 4),
                              merged=(merge or {}).get("merged"), conflict=bool((merge or {}).get("conflicts")))
                    break
        self.tb._update(upd)
        return info

    async def merge(self, branch: str, label: str) -> dict[str, Any]:
        """Merge a builder's branch into the conversation's branch (no fast-forward, so each slice stays visible). A
        conflict is aborted and reported: the overseer merges by hand in the dev box."""
        conv = self.tb.conv()
        ws = Path(conv["workspace"])
        d = await dirty(ws)
        if d:
            return {"merged": False, "branch": branch, "reason": "the conversation's workspace has uncommitted changes: "
                    f"commit them, then merge by hand: git merge --no-ff {branch}"}
        try:
            await W.git(*W.GIT_ID, "merge", "--no-ff", "-m", f"Merge slice: {label[:80]}", branch, cwd=ws, timeout=120)
        except Exception as e:  # noqa: BLE001
            files = [x for x in (await W.git("diff", "--name-only", "--diff-filter=U", cwd=ws, check=False)).splitlines()
                     if x.strip()]
            await W.git("merge", "--abort", cwd=ws, check=False)
            return {"merged": False, "branch": branch, "conflicts": files[:40],
                    "reason": f"merge conflict, aborted: merge by hand in the dev box (git merge --no-ff {branch}), "
                              f"resolve, run the checks, commit. {str(e)[-300:]}"}
        proj = self.svc.db.get_project(conv["project_id"])
        await W.git("branch", "-D", branch, cwd=Path(proj["path"]), check=False)
        return {"merged": True, "branch": branch, "head": await head_of(ws)}

    async def cancel(self, rid: str) -> str:
        runner = getattr(self.svc, "runner", None)
        mine = {t["id"] for t in self.tb.conv().get("tasks") or []}
        if rid not in mine or runner is None:
            return f"error: {rid} is not a task of this conversation"
        return "stopping" if runner.cancel(rid) else "not running"

    def status(self) -> list[dict[str, Any]]:
        out = []
        for t in self.tb.conv().get("tasks") or []:
            r = self.svc.db.get_run(t["id"]) or {}
            out.append({"id": t["id"], "task": t["task"], "label": t.get("label"), "status": r.get("status", t["status"]),
                        "cost_usd": round(float(r.get("cost_usd") or t.get("cost") or 0), 4),
                        "merge": t.get("merge")})
        return out[-40:]
