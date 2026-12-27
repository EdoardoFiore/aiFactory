import asyncio
import json
import secrets

import pytest

from factory import config as C
from factory.db import DB
from factory.events import EventBus
from factory.pipeline import list_pipelines, load_pipeline
from factory.runner import Runner
from factory.skills import SkillRegistry


def make_runner():
    db = DB(C.DATA_DIR / "factory.db")
    bus = EventBus(db)
    return db, bus, Runner(db, bus, SkillRegistry())


async def run_pipeline(name, repo, inputs, approve=True, max_usd=50, pid=None, limits=None):
    db, bus, runner = make_runner()
    if repo is not None and pid is None:
        pid = secrets.token_hex(6)
        db.add_project(pid, "sample", str(repo), {})
    q = bus.subscribe(None)
    rid = await runner.start(pid, name, inputs, {"max_usd": max_usd, "pause_on_warn": False, **(limits or {})})
    while True:
        e = await asyncio.wait_for(q.get(), timeout=120)
        if e["run_id"] != rid:
            continue
        if e["kind"] == "approval" and e["data"].get("status") == "pending":
            runner.decide(rid, e["step_id"], "approve" if approve else "reject", "test")
        if e["kind"] == "questions" and e["data"].get("status") == "pending":
            runner.answer(rid, e["step_id"], {}, stop=True)
        if e["kind"] == "run" and e["data"]["status"] not in ("queued", "running", "waiting"):
            break
    return db, rid, db.get_run(rid)


def test_pipelines_load():
    names = {p["name"] for p in list_pipelines()}
    assert {"onboarding", "research", "feature", "security-audit", "code-review"} <= names
    for n in names:
        load_pipeline(n)


async def test_onboarding(sample_repo):
    db, rid, run = await run_pipeline("onboarding", sample_repo, {})
    assert run["status"] == "done", run["error"]
    kd = C.DATA_DIR / "knowledge" / f"sample-{run['project_id'][:6]}"  # this run's project, not another test's
    assert (kd / "PROJECT.md").exists()
    assert (kd / "commands.json").exists()
    assert any((kd / "agents").glob("*.md"))
    assert (kd / "constitution.md").exists()  # proposed Spec Kit constitution, for the next feature's branch
    assert run["cost_usd"] > 0  # simulated cost of the mock provider


async def test_feature_proposes_the_onboarding_constitution(sample_repo):
    import subprocess
    db, rid, run = await run_pipeline("onboarding", sample_repo, {})
    pid = run["project_id"]
    _, bus, runner = make_runner()
    q = bus.subscribe(None)
    rid = await runner.start(pid, "feature", {"request": "x", "interview": False, "approve_plan": False},
                             {"max_usd": 50, "pause_on_warn": False})
    while True:
        e = await asyncio.wait_for(q.get(), timeout=120)
        if e["run_id"] == rid and e["kind"] == "approval" and e["data"].get("status") == "pending":
            runner.decide(rid, e["step_id"], "approve")
        if e["run_id"] == rid and e["kind"] == "run" and e["data"]["status"] not in ("queued", "running", "waiting"):
            break
    run = db.get_run(rid)
    assert run["status"] == "done", run["error"]
    files = subprocess.run(["git", "ls-tree", "-r", "--name-only", run["branch"]], cwd=sample_repo,
                           capture_output=True, text=True, check=True).stdout.split()
    assert ".specify/memory/constitution.md" in files


async def test_feature(sample_repo):
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "Use a parametrized query in find_user"})
    assert run["status"] == "done", run["error"]
    steps = {s["step_id"]: s["status"] for s in db.list_steps(rid)}
    assert steps["plan"] == "done"
    assert any(k.startswith("build_loop.r1.build") for k in steps)
    assert (C.DATA_DIR / "runs" / rid / "REPORT.md").exists()
    # spec-driven: interview, spec, traceability, then the Spec Kit files on the run's branch
    assert steps["clarify"] == "done" and steps["spec"] == "done" and steps["trace"] == "done"
    assert any(a["kind"] == "questions" and a["status"] == "answered" for a in db.approvals(rid))
    import subprocess
    files = subprocess.run(["git", "ls-tree", "-r", "--name-only", run["branch"]], cwd=sample_repo,
                           capture_output=True, text=True, check=True).stdout.split()
    d = "specs/001-use-parametrized-query-find"
    assert {f"{d}/spec.md", f"{d}/plan.md", f"{d}/tasks.md"} <= set(files), files
    tasks = subprocess.run(["git", "show", f"{run['branch']}:{d}/tasks.md"], cwd=sample_repo,
                           capture_output=True, text=True, check=True).stdout
    assert "T001" in tasks and "## Phase 1" in tasks


async def test_feature_without_interview_continues_an_existing_spec(sample_repo):
    import subprocess
    spec = sample_repo / "specs" / "004-export"
    spec.mkdir(parents=True)
    (spec / "spec.md").write_text("# Feature Specification: Export\n- **FR-001**: System MUST export CSV\n")
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm",
                    "spec"], cwd=sample_repo, check=True)
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "x", "interview": False,
                                                               "spec": "specs/004-export"})
    assert run["status"] == "done", run["error"]
    assert not [a for a in db.approvals(rid) if a["kind"] == "questions"]  # answered automatically
    trace = json.loads((C.DATA_DIR / "runs" / rid / "artifacts" / "trace.json").read_text())
    # the mock spec replaces the hand-written one, so only the directory is checked here
    ctx = json.loads((C.DATA_DIR / "runs" / rid / "artifacts" / "speckit.json").read_text())
    assert ctx["dir"] == "specs/004-export" and not ctx["new"] and "FR-001" in ctx["spec"]
    assert "requirements" in trace


async def test_feature_reject_plan(sample_repo):
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "x"}, approve=False)
    assert run["status"] == "failed"
    assert "rejected" in run["error"]


async def test_research_without_project():
    db, rid, run = await run_pipeline("research", None, {"topic": "OAuth 2.1 for SPAs", "questions": 3})
    assert run["status"] == "done", run["error"]


async def test_code_review(sample_repo):
    db, rid, run = await run_pipeline("code-review", sample_repo, {"base": "main", "head": "HEAD"})
    assert run["status"] == "done", run["error"]


async def test_budget_stop(sample_repo):
    db, rid, run = await run_pipeline("onboarding", sample_repo, {}, max_usd=0.0001)
    assert run["status"] == "budget_exceeded"


@pytest.mark.skipif(not SkillRegistry().get("security-audit"), reason="security-audit skill not installed")
async def test_security_audit(sample_repo):
    db, rid, run = await run_pipeline("security-audit", sample_repo, {"max_units": 2})
    assert run["status"] == "done", run["error"]
    steps = {s["step_id"]: s["status"] for s in db.list_steps(rid)}
    assert steps["plan_units"] == "done"
    assert steps["merge"] in ("done", "skipped")


async def _wait(bus_q, runner, rid):
    while True:
        e = await asyncio.wait_for(bus_q.get(), timeout=120)
        if e["run_id"] == rid and e["kind"] == "run" and e["data"]["status"] not in ("queued", "running", "waiting"):
            return


async def test_resume_reuses_completed_steps(sample_repo):
    # interrupted by its budget: the deterministic steps finished, the first LLM call did not
    db, rid, run = await run_pipeline("onboarding", sample_repo, {}, max_usd=0.0001)
    assert run["status"] == "budget_exceeded"
    _, bus, runner = make_runner()
    q = bus.subscribe(None)
    new = await runner.resume(rid, {"max_usd": 50})
    await _wait(q, runner, new)
    second = db.get_run(new)
    assert second["status"] == "done", second["error"]
    steps = {s["step_id"]: s["status"] for s in db.list_steps(new)}
    assert steps["repomap"] == "reused" and steps["docs"] == "reused"
    assert steps["project_md"] == "done"

    # resuming a finished run reuses every model call: nothing is spent again
    q = bus.subscribe(None)
    third = await runner.resume(new)
    await _wait(q, runner, third)
    r3 = db.get_run(third)
    assert r3["status"] == "done", r3["error"]
    assert r3["cost_usd"] == 0
    s3 = {s["step_id"]: s["status"] for s in db.list_steps(third)}
    assert s3["project_md"] == "reused" and s3["finish.briefs"] == "reused"
    assert any(k.startswith("modules[") and v == "reused" for k, v in s3.items())


async def test_rerun_starts_from_scratch_and_keeps_previous_knowledge(sample_repo):
    from factory.config import DATA_DIR
    db, rid, run = await run_pipeline("onboarding", sample_repo, {})
    assert run["status"] == "done", run["error"]
    _, bus, runner = make_runner()
    kdir = runner.knowledge_dir(db.get_project(run["project_id"]))
    (kdir / "PROJECT.md").write_text("an earlier version\n")
    q = bus.subscribe(None)
    new = await runner.rerun(rid)
    await _wait(q, runner, new)
    again = db.get_run(new)
    assert again["status"] == "done", again["error"]
    assert again["pipeline"] == "onboarding" and again["inputs"] == run["inputs"]
    assert "resume_from" not in again["limits"]
    steps = {s["step_id"]: s["status"] for s in db.list_steps(new)}
    assert "reused" not in steps.values()                      # every step done again
    kept = DATA_DIR / "knowledge-history" / kdir.name / new / "PROJECT.md"
    assert kept.read_text() == "an earlier version\n"          # the overwritten file is kept


async def test_resume_refuses_code_writing_runs(sample_repo):
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "x"}, approve=False)
    _, _, runner = make_runner()
    with pytest.raises(ValueError, match="si riprendono solo se interrotti"):
        await runner.resume(rid)


def test_project_docs_finds_agent_files(sample_repo):
    from factory import projdocs
    import subprocess
    (sample_repo / "CLAUDE.md").write_text("# Rules\nRun `pytest -q`. Never use f-strings in SQL.\n")
    (sample_repo / "app" / "AGENTS.md").write_text("# app\nKeep services thin.\n")
    (sample_repo / "docs").mkdir()
    (sample_repo / "docs" / "architecture.md").write_text("# Architecture\nOne process.\n")
    (sample_repo / "docs" / "howto.md").write_text("# How to deploy\n...\n")
    (sample_repo / "SETUP.md").write_text("# Setup\nSet DATA_DIR before starting.\n")
    (sample_repo / "CHANGELOG.md").write_text("# Changes\n")
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    d = projdocs.collect(sample_repo, [{"path": "app", "id": "m1"}])
    assert [x["path"] for x in d["agent_files"]] == ["CLAUDE.md", "app/AGENTS.md"]
    # setup/configuration docs are read in full like architecture; a changelog is only indexed
    assert {x["path"] for x in d["key_docs"]} == {"README.md", "docs/architecture.md", "SETUP.md"}
    assert {"docs/howto.md", "CHANGELOG.md"} <= {x["path"] for x in d["index"]}
    assert d["by_module"]["app"] == ["app/AGENTS.md"]
    assert "Never use f-strings" in d["text"]


def test_pipeline_uses_is_read_from_the_definition():
    from factory.pipeline import pipeline_uses
    u = {p["name"]: p["uses"] for p in list_pipelines()}
    assert u["onboarding"]["sandbox"] is False and u["onboarding"]["web"] is False and u["onboarding"]["llm"] is True
    # the build loop is skipped in plan-only runs, so the sandbox depends on an input
    assert u["feature"]["sandbox"] == "optional" and u["feature"]["writes_code"] is True
    assert u["feature"]["http"] == "optional"  # only through the nested integration-explore, under a condition
    assert u["research"]["web"] is True
    d = {"steps": [{"id": "a", "type": "agent", "tools": "=['read', 'exec'] if inputs.x else ['read']"},
                   {"id": "b", "type": "group", "when": "inputs.y", "steps": [{"id": "c", "type": "human"}]}]}
    got = pipeline_uses(d)
    assert got["sandbox"] == "optional" and got["approvals"] == "optional" and got["web"] is False


async def test_feature_plan_only_commits_the_design(sample_repo):
    import subprocess
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "Add CSV export", "plan_only": True})
    assert run["status"] == "done", run["error"]
    steps = {s["step_id"]: s["status"] for s in db.list_steps(rid)}
    assert steps["build_loop"] == "skipped" and steps["commit"] == "done"
    assert not any(k.startswith("build_loop.") for k in steps)
    files = subprocess.run(["git", "diff", "--name-only", f"{run['base_commit']}..{run['branch']}"], cwd=sample_repo,
                           capture_output=True, text=True, check=True).stdout.split()
    assert files and all(f.startswith(("specs/", ".specify/")) for f in files), files


async def test_feature_builds_a_designed_spec_from_its_branch(sample_repo):
    from factory import api as A
    db, rid1, run1 = await run_pipeline("feature", sample_repo, {"request": "Add CSV export", "plan_only": True})
    assert run1["status"] == "done"
    # the spec is on the design branch only: the project page lists it with its branch
    A.S.db = db
    pid = run1["project_id"]
    specs = await A.project_specs(pid)
    spec = next(s for s in specs if s["branch"] == run1["branch"])
    assert spec["dir"].startswith("specs/") and spec["tasks_open"] > 0
    db2, rid2, run2 = await run_pipeline("feature", sample_repo, {
        "request": f"Implementa {spec['dir']}", "spec": spec["dir"], "base": run1["branch"], "interview": False}, pid=pid)
    assert run2["status"] == "done", run2["error"]
    import subprocess
    tip = subprocess.run(["git", "rev-parse", run1["branch"]], cwd=sample_repo, capture_output=True, text=True).stdout.strip()
    assert run2["base_commit"] == tip  # built on top of the design branch


async def test_feature_refuses_an_unsafe_base(sample_repo):
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "x", "base": "--upload-pack=evil"})
    assert run["status"] == "failed" and "non valido" in run["error"]


async def test_quick_change_commits_on_its_branch(sample_repo):
    db, rid, run = await run_pipeline("quick", sample_repo, {"request": "Rename the users table in the query"})
    assert run["status"] == "done", run["error"]
    steps = {s["step_id"]: s["status"] for s in db.list_steps(rid)}
    assert steps["review"] in ("done", "skipped")
    # with a commit the branch stays; the mock may change nothing, and then the empty branch is removed
    assert run["branch"] == (f"factory/{rid}" if steps["review"] == "done" else None)
    report = (C.DATA_DIR / "runs" / rid / "REPORT.md").read_text()
    assert "Modifica rapida" in report


def test_quick_uses_web_and_sandbox():
    u = {p["name"]: p["uses"] for p in list_pipelines()}["quick"]
    assert u["writes_code"] is True and u["web"] == "optional" and u["sandbox"] is True


def test_every_pipeline_passes_the_static_checks():
    from factory.pipelint import check_all
    bad = {n: ps for n, ps in check_all().items() if ps}
    assert not bad, bad


def test_static_checks_catch_what_would_fail_mid_run():
    from factory.pipelint import problems
    d = {"inputs": [{"name": "request"}], "steps": [
        {"id": "a", "type": "llm", "role": "nope", "prompt": "missing/file.md", "when": "inputs.reqest and"},
        {"id": "b", "type": "builtin", "fn": "no_such_fn", "continue_on_eror": True},
        {"id": "c", "type": "agent", "role": "builder", "prompt_text": "{{ inputs.request }}", "schema": "nope.json"},
        {"id": "d", "type": "map", "items": "=[1]", "vars": {"marker": "=== LITERAL ==="},
         "step": {"id": "e", "type": "human", "scope": "sometimes", "message": "ok"}},
        {"id": "f", "type": "llm", "role": "builder", "prompt_text": "x", "vars": {"m": "=== not literal ==="}},
    ]}
    msgs = {(p["level"], p["message"].split(" (")[0].split(":")[0]) for p in problems(d, "t")}
    text = " | ".join(p["message"] for p in problems(d, "t"))
    for bit in ("role «nope»", "prompts/missing/file.md does not exist", "when", "builtin fn «no_such_fn»",
                "unknown key «continue_on_eror»", "schema file prompts/nope.json", "scope must be",
                "vars.m", "inputs.reqest"):
        assert bit in text, (bit, text)
    assert "marker" not in text  # a map's vars are literal
    assert msgs
