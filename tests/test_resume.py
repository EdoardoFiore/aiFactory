"""Runs cut short by a stop of the server: checkpoints of their files, interrupted status, and the
automatic resume at the next start, on the same branch."""
import asyncio
import subprocess
import time

from fastapi.testclient import TestClient

from factory import workspace


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_checkpoint_and_restore_on_a_fresh_worktree(sample_repo):
    async def go():
        w = await workspace.create("ckpt-a", sample_repo, "write")
        ws = w["ws"]
        (ws / "new.txt").write_text("from step 1\n")
        (ws / "README.md").write_text("# Changed\n")
        (ws / "tests" / "test_users.py").unlink()
        ck = await workspace.checkpoint(ws, "ckpt-a", "step1")
        assert _git(ws, "status", "--porcelain")  # nothing staged or committed by the checkpoint
        assert _git(ws, "rev-parse", "HEAD") == w["base_commit"]
        # the interrupted step went on, then the stop committed its partial work
        (ws / "partial.txt").write_text("half done\n")
        (ws / "new.txt").write_text("half rewritten\n")
        from factory.janitor import release_workspace
        await release_workspace(ws, w["source"], w["branch"], "interrupted")
        assert _git(sample_repo, "log", "-1", "--format=%s", w["branch"]).startswith("aiFactory: lavoro non concluso")
        w2 = await workspace.attach("ckpt-b", sample_repo, w["branch"])
        note = await workspace.restore(w2["ws"], ck, w["base_commit"])
        ws2 = w2["ws"]
        assert "step1" in note
        assert (ws2 / "new.txt").read_text() == "from step 1\n" and (ws2 / "README.md").read_text() == "# Changed\n"
        assert not (ws2 / "partial.txt").exists() and not (ws2 / "tests" / "test_users.py").exists()
        assert _git(ws2, "rev-parse", "HEAD") == w["base_commit"]  # the wip commit is gone from the branch
        await workspace.drop_checkpoint(sample_repo, "ckpt-a")
        await workspace.remove(ws2, w2["source"])
    asyncio.run(go())


def _wait(c, rid, statuses, limit=600):
    for _ in range(limit):
        d = c.get(f"/api/runs/{rid}").json()["run"]
        if d["status"] in statuses:
            return d
        time.sleep(0.1)
    return d


def test_a_stop_interrupts_runs_and_the_next_start_resumes_them(sample_repo, monkeypatch):
    from factory.api import app
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        p = c.post("/api/projects", json={"name": "resume-me", "path": str(sample_repo)}).json()
        rid = c.post("/api/runs", json={"project_id": p["id"], "pipeline": "feature", "inputs": {
            "request": "aggiungi un endpoint di salute", "approve_plan": True, "max_rounds": 1, "web": False}}).json()["id"]
        run = _wait(c, rid, ("waiting", "failed", "done"))
        assert run["status"] == "waiting", run
        branch = run["branch"]
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:  # the stop marked it, this start leaves it
        old = c.get(f"/api/runs/{rid}").json()["run"]
        assert old["status"] == "interrupted" and old["error"] == "server fermato durante il run", old
        assert subprocess.run(["git", "rev-parse", "--verify", branch], cwd=sample_repo).returncode == 0
    monkeypatch.setenv("FACTORY_RESUME_ON_RESTART", "1")
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        for _ in range(400):  # the resume starts in the first janitor pass; slower under a loaded suite
            old = c.get(f"/api/runs/{rid}").json()["run"]
            if old.get("resumed_by"):
                break
            time.sleep(0.1)
        assert old["resumed_by"], old
        new = _wait(c, old["resumed_by"], ("waiting", "failed", "done"))
        assert new["status"] == "waiting" and new["branch"] == branch, new
        steps = {s["step_id"]: s["status"] for s in c.get(f"/api/runs/{new['id']}").json()["steps"]}
        assert "reused" in steps.values(), steps
        c.post(f"/api/runs/{new['id']}/cancel")
        _wait(c, new["id"], ("cancelled", "failed", "done"))


def _pending(c, rid):
    return [a for a in c.get(f"/api/runs/{rid}").json().get("approvals", []) if a.get("status") == "pending"]


def test_outcomes_and_the_internal_approval_policy(sample_repo):
    from factory.api import app
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        p = c.post("/api/projects", json={"name": "outcomes", "path": str(sample_repo)}).json()
        req = {"project_id": p["id"], "pipeline": "feature", "allow_extra_branch": True,
               "inputs": {"request": "aggiungi un endpoint di salute", "approve_plan": True, "max_rounds": 1, "web": False,
                          "interview": False}}
        # a human says no at the plan: outcome rejected
        rid = c.post("/api/runs", json=req).json()["id"]
        assert _wait(c, rid, ("waiting", "failed", "done"))["status"] == "waiting"
        pend = _pending(c, rid)
        assert [a["step_id"] for a in pend] == ["plan_approval"], pend
        assert c.post(f"/api/runs/{rid}/decide", json={"step_id": "plan_approval", "decision": "reject",
                                                       "note": "no"}).status_code == 200
        run = _wait(c, rid, ("failed", "done"))
        assert run["status"] == "failed" and run["outcome"] == "rejected", run
        # the same run with intermediate decisions delegated: the plan approval does not wait
        rid2 = c.post("/api/runs", json={**req, "limits": {"approval_policy": "internal"}}).json()["id"]
        run2 = _wait(c, rid2, ("waiting", "failed", "done"))
        steps = {s["step_id"]: s["status"] for s in c.get(f"/api/runs/{rid2}").json()["steps"]}
        assert steps.get("plan_approval") == "done", steps
        if run2["status"] == "waiting":  # only a final review may still ask
            c.post(f"/api/runs/{rid2}/cancel")
            _wait(c, rid2, ("cancelled",))
        else:
            assert run2["outcome"] in ("changed", "no_change", "rejected"), run2
        bad = c.post("/api/runs", json={**req, "limits": {"approval_policy": "everything"}})
        assert bad.status_code == 400


def test_one_list_of_decisions_answered_the_same_way(sample_repo):
    from factory.api import app
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        p = c.post("/api/projects", json={"name": "decisions", "path": str(sample_repo)}).json()
        rid = c.post("/api/runs", json={"project_id": p["id"], "pipeline": "feature", "allow_extra_branch": True,
                                        "inputs": {"request": "aggiungi un endpoint", "approve_plan": True,
                                                   "max_rounds": 1, "web": False, "interview": False}}).json()["id"]
        assert _wait(c, rid, ("waiting", "failed", "done"))["status"] == "waiting"
        items = [d for d in c.get("/api/decisions").json()["items"] if d.get("run_id") == rid]
        assert len(items) == 1 and items[0]["kind"] == "approval" and items[0]["where"] == f"#runs/{rid}"
        assert {o["id"] for o in items[0]["options"]} == {"approve", "reject"}
        r = c.post(f"/api/decisions/{items[0]['id']}", json={"option": "reject", "note": "no"})
        assert r.status_code == 200, r.text
        assert _wait(c, rid, ("failed", "done"))["outcome"] == "rejected"
        assert c.post(f"/api/decisions/{items[0]['id']}", json={"option": "reject"}).status_code == 409
        assert not [d for d in c.get("/api/decisions").json()["items"] if d.get("run_id") == rid]
