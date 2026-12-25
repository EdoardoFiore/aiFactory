"""A project from nothing: interview, stack choice, spec and constitution, a local repository with a
first commit, registered in the panel, then the first feature as a separate run."""
import asyncio
import json
import subprocess
from pathlib import Path

from factory import config as C
from factory.db import DB
from factory.events import EventBus
from factory.runner import Runner
from factory.skills import SkillRegistry


async def _run(inputs, on_event=None):
    db = DB(C.DATA_DIR / "factory.db")
    bus = EventBus(db)
    runner = Runner(db, bus, SkillRegistry())
    q = bus.subscribe(None)
    rid = await runner.start(None, "new-project", inputs, {"max_usd": 50, "pause_on_warn": False})
    seen = []
    while True:
        e = await asyncio.wait_for(q.get(), timeout=120)
        if e["run_id"] != rid:
            continue
        seen.append(e)
        if e["kind"] == "approval" and e["data"].get("status") == "pending":
            runner.decide(rid, e["step_id"], "approve", "test")
        if e["kind"] == "questions" and e["data"].get("status") == "pending":
            runner.answer(rid, e["step_id"], {}, stop=True)
        if e["kind"] == "run" and e["data"]["status"] not in ("queued", "running", "waiting"):
            break
    return db, runner, rid, seen


async def test_new_project_creates_a_registered_repository():
    db, runner, rid, seen = await _run({"idea": "Un'app per prenotare la sala riunioni", "name": "Sala Riunioni",
                                         "web": False, "scaffold": False})
    run = db.get_run(rid)
    assert run["status"] == "done", run["error"]
    # the interview and the stack choice waited for a human
    assert {e["step_id"] for e in seen if e["kind"] == "questions" and e["data"]["status"] == "pending"} \
        == {"clarify", "stack_choice"}
    proj = db.get_project(run["project_id"])  # the run is attached to the project it created
    assert proj and proj["name"] == "Sala Riunioni" and proj["settings"].get("sandbox_image")
    repo = Path(proj["path"])
    assert repo.is_relative_to((C.DATA_DIR / "repos").resolve())
    for f in ("README.md", "AGENTS.md", ".gitignore", ".specify/memory/constitution.md", "specs/001-mvp/spec.md",
              "docs/adr/0001-stack.md"):
        assert (repo / f).is_file(), f
    log = subprocess.run(["git", "log", "--oneline", "main"], cwd=repo, capture_output=True, text=True, check=True)
    assert len(log.stdout.strip().splitlines()) == 1
    status = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True)
    assert status.stdout == ""  # everything is in the first commit
    kd = runner.knowledge_dir(proj)
    assert (kd / "interview.md").is_file() and (kd / "stack.json").is_file()


async def test_new_project_github_is_simulated_and_first_feature_starts():
    db, runner, rid, seen = await _run({"idea": "x", "interview": False, "web": False, "github": True})
    run = db.get_run(rid)
    assert run["status"] == "done", run["error"]
    assert not [e for e in seen if e["kind"] == "questions"]  # no interview: recommended options
    out = json.loads((C.DATA_DIR / "runs" / rid / "artifacts" / "github.json").read_text())
    assert out["simulated"]  # never creates a real repository in a simulated run
    started = json.loads((C.DATA_DIR / "runs" / rid / "artifacts" / "scaffold.json").read_text())
    child = db.get_run(started["run_id"])
    assert child["pipeline"] == "feature" and child["project_id"] == run["project_id"]
    assert child["inputs"]["spec"] == "specs/001-mvp" and child["inputs"]["interview"] is False
    runner.cancel(child["id"])
    await asyncio.gather(*[t for t in runner.tasks.values()], return_exceptions=True)
