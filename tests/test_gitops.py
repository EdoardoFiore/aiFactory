"""Git operations from the panel: plans change nothing, runs keep the default branch safe."""
import subprocess
from pathlib import Path

import pytest

from factory import config as C
from factory import gitops as GO
from factory.db import DB

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def sh(repo: Path, *args: str, check: bool = True) -> str:
    return subprocess.run([*GIT, *args], cwd=repo, check=check, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, path: str, text: str, msg: str) -> str:
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", msg)
    return sh(repo, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path):
    """origin (bare), a second clone standing for other people, and the project's clone."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)
    sh(other, "checkout", "-q", "-b", "main")
    commit(other, "app.py", "a = 1\n", "init")
    sh(other, "push", "-q", "origin", "main")
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    db = DB(C.DATA_DIR / f"gitops-{tmp_path.name}.db")
    db.add_project("gp", "g", str(repo), {})
    return db, db.get_project("gp"), repo, other


async def test_pull_fast_forwards_and_stops_on_divergence(env):
    db, p, repo, other = env
    commit(other, "b.py", "b\n", "upstream work")
    sh(other, "push", "-q", "origin", "main")
    await GO._fetch(repo, None)
    st = await GO.status(p)
    assert st["behind"] == 1 and any("indietro" in n for n in st["notes"])
    pl = await GO.plan(db, p, "pull", {})
    assert not pl["blocked"] and sh(repo, "rev-parse", "main") != sh(other, "rev-parse", "main")  # plan: no change
    r = await GO.execute(db, p, "pull", {})
    assert r["updated"] and r["commits"] == 1 and (repo / "b.py").exists()  # checked out: working copy too
    commit(repo, "local.py", "l\n", "local only")
    commit(other, "c.py", "c\n", "more upstream")
    sh(other, "push", "-q", "origin", "main")
    with pytest.raises(GO.GitOpError, match="divergenti"):
        await GO.execute(db, p, "pull", {})
    assert (repo / "local.py").exists()  # nothing rewritten


async def test_publish_update_branch_and_lease(env):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "factory/r1")
    commit(repo, "f.py", "f\n", "feature")
    sh(repo, "checkout", "-q", "main")
    await GO.execute(db, p, "publish", {"branch": "factory/r1"})
    assert sh(other, "ls-remote", "origin", "factory/r1")
    commit(other, "up.py", "u\n", "upstream")
    sh(other, "push", "-q", "origin", "main")
    await GO.execute(db, p, "pull", {})
    pl = await GO.plan(db, p, "update_branch", {"branch": "factory/r1"})
    assert pl["args"]["how"] == "merge" and not pl["blocked"] and not pl["warnings"]
    r = await GO.execute(db, p, "update_branch", {"branch": "factory/r1"})
    assert r["pushed"] is True and "up.py" in sh(repo, "ls-tree", "--name-only", "factory/r1")
    with pytest.raises(ValueError):
        await GO.plan(db, p, "update_branch", {"branch": "main"})  # never the default branch
    # rebase rewrites: on origin only with the user's choice, and with a lease
    commit(other, "up2.py", "u2\n", "upstream 2")
    sh(other, "push", "-q", "origin", "main")
    await GO.execute(db, p, "pull", {})
    r = await GO.execute(db, p, "update_branch", {"branch": "factory/r1", "how": "rebase"})
    assert "note" in r and sh(repo, "rev-parse", "factory/r1") != sh(repo, "rev-parse", "origin/factory/r1")


async def test_conflicts_are_predicted_and_nothing_changes(env):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "factory/c1")
    commit(repo, "app.py", "a = 2\n", "branch side")
    sh(repo, "checkout", "-q", "main")
    commit(repo, "app.py", "a = 3\n", "main side")
    before = sh(repo, "rev-parse", "factory/c1")
    pl = await GO.plan(db, p, "update_branch", {"branch": "factory/c1"})
    assert pl["args"]["conflicts"] == ["app.py"] and "sync-branch" in pl["warnings"][0]
    with pytest.raises(GO.GitOpError) as e:
        await GO.execute(db, p, "update_branch", {"branch": "factory/c1"})
    assert e.value.conflicts == ["app.py"] and sh(repo, "rev-parse", "factory/c1") == before
    assert len(sh(repo, "worktree", "list").splitlines()) == 1  # temporary worktree removed
    pl = await GO.plan(db, p, "merge_local", {"branch": "factory/c1"})
    assert pl["blocked"] and "conflitti" in pl["blocked"]


async def test_cherry_pick_revert_and_local_merge(env):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "factory/x")
    good = commit(repo, "good.py", "g\n", "good")
    commit(repo, "bad.py", "b\n", "bad")
    sh(repo, "checkout", "-q", "main")
    r = await GO.execute(db, p, "cherry_pick", {"commits": [good]})
    assert r["branch"].startswith("factory/pick-")
    assert sh(repo, "ls-tree", "--name-only", r["branch"]).split() == ["app.py", "good.py"]
    with pytest.raises(ValueError):
        await GO.plan(db, p, "cherry_pick", {"commits": [good], "onto": "main"})
    with pytest.raises(ValueError):
        await GO.plan(db, p, "cherry_pick", {"commits": ["--exec=x"]})
    m = await GO.execute(db, p, "merge_local", {"branch": r["branch"]})
    assert m["into"] == "main" and (repo / "good.py").exists()  # main checked out: merged in the working copy
    head = sh(repo, "rev-parse", "main")
    rv = await GO.execute(db, p, "revert", {"commit": head})
    assert rv["branch"].startswith("factory/revert-") and sh(repo, "rev-parse", "main") == head
    assert "good.py" not in sh(repo, "ls-tree", "--name-only", rv["branch"])


async def test_runs_start_from_the_default_branch(env):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "mine")
    commit(repo, "mine.py", "m\n", "my experiment")
    from factory.events import EventBus
    from factory.runner import Runner
    from factory.skills import SkillRegistry
    runner = Runner(db, EventBus(db), SkillRegistry())
    rid = await runner.start("gp", "onboarding", {})
    await runner.tasks[rid]
    run = db.get_run(rid)
    assert run["base_commit"] == sh(repo, "rev-parse", "main")
    warn = [e for e in db.events_since(rid, 0) if e["kind"] == "warning"] if hasattr(db, "events_since") else []
    assert not warn or any("mine" in str(e) for e in warn)


async def test_sync_branch_pipeline_merges_and_advances(env):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "factory/s1")
    commit(repo, "s.py", "s\n", "branch work")
    sh(repo, "checkout", "-q", "main")
    commit(repo, "m.py", "m\n", "main moved")
    from factory.events import EventBus
    from factory.runner import Runner
    from factory.skills import SkillRegistry
    runner = Runner(db, EventBus(db), SkillRegistry())
    rid = await runner.start("gp", "sync-branch", {"branch": "factory/s1"}, simulate=True)
    await runner.tasks[rid]
    run = db.get_run(rid)
    assert run["status"] == "done", run["error"]
    assert "m.py" in sh(repo, "ls-tree", "--name-only", "factory/s1")
    assert len(sh(repo, "rev-list", "--parents", "-1", "factory/s1").split()) == 3  # a merge commit
    assert f"factory/{rid}" not in sh(repo, "branch", "--list") and run["branch"] is None


async def test_assistant_git_card_shows_the_plan_and_runs_as_planned(env):
    import json
    db, p, repo, other = env
    commit(other, "b.py", "b\n", "upstream")
    sh(other, "push", "-q", "origin", "main")
    from factory.assistant import Assistant
    from factory.events import EventBus
    from factory.jobs import Jobs
    from factory.runner import Runner
    from factory.skills import SkillRegistry
    runner = Runner(db, EventBus(db), SkillRegistry())
    a = Assistant(db, runner, jobs=Jobs(db, EventBus(db)))
    d = {"items": [], "messages": []}
    out, ends = await a._tool(d, {"id": "g0", "name": "propose_git", "arguments": json.dumps(
        {"title": "x", "explanation": "y", "project_id": "gp", "op": "update_branch", "args_json": '{"branch": "main"}'})})
    assert out.startswith("error") and not d["items"]  # never on the default branch: no card
    out, ends = await a._tool(d, {"id": "g1", "name": "propose_git", "arguments": json.dumps(
        {"title": "Aggiorna", "explanation": "origin è avanti", "project_id": "gp", "op": "pull"})})
    card = d["items"][-1]
    assert ends and card["kind"] == "git_op" and any("fast-forward" in s for s in card["payload"]["steps"])
    res = await a._execute("git_op", card["payload"])
    assert res["updated"] and (repo / "b.py").exists()


async def test_sync_branch_on_the_default_branch_keeps_it_for_a_pr(env, monkeypatch):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "upstream")
    commit(repo, "up.py", "u\n", "upstream release")
    sh(repo, "checkout", "-q", "main")
    commit(repo, "mine.py", "m\n", "fork work")
    before = sh(repo, "rev-parse", "main")
    up = sh(repo, "rev-parse", "upstream")

    async def fake_source(r, url, ref):  # stands for the upstream repository: no network in tests
        return {"ref": "v9.9.9", "sha": up, "local": "refs/heads/upstream"}
    monkeypatch.setattr(GO, "fetch_source", fake_source)
    from factory.events import EventBus
    from factory.runner import Runner
    from factory.skills import SkillRegistry
    runner = Runner(db, EventBus(db), SkillRegistry())
    rid = await runner.start("gp", "sync-branch", {"branch": "main", "source_url": "https://github.com/up/app.git",
                                                   "source_ref": "v9.*"}, simulate=True)
    await runner.tasks[rid]
    run = db.get_run(rid)
    assert run["status"] == "done", run["error"]
    assert sh(repo, "rev-parse", "main") == before  # the default branch never moves by itself
    br = run["branch"]
    assert br == f"factory/{rid}" and "up.py" in sh(repo, "ls-tree", "--name-only", br)
    assert len(sh(repo, "rev-list", "--parents", "-1", br).split()) == 3  # a merge commit, for a PR
    report = (C.DATA_DIR / "runs" / rid / "REPORT.md").read_text()
    assert "merge commit" in report



async def test_merge_local_fast_forwards_a_branch_that_contains_main(env):
    db, p, repo, other = env
    sh(repo, "checkout", "-q", "-b", "factory/m1")
    commit(repo, "x.py", "x\n", "work")
    sh(repo, "checkout", "-q", "main")
    pl = await GO.plan(db, p, "merge_local", {"branch": "factory/m1", "push": True})
    assert pl["args"]["ff"] and "fast-forward" in pl["steps"][0] and "push" in pl["steps"][-1]
    r = await GO.execute(db, p, "merge_local", {"branch": "factory/m1", "push": True})
    assert sh(repo, "rev-parse", "main") == sh(repo, "rev-parse", "factory/m1") and r["pushed"]
    assert sh(other, "ls-remote", "origin", "main").split()[0] == sh(repo, "rev-parse", "main")
    assert (repo / "x.py").exists()  # main checked out: the working copy moved too
