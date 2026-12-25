"""Branches of a project: states, overlaps, stacked work, the open-branch limit, deletion and empty cleanup."""
import json
import subprocess
from pathlib import Path

import pytest

from factory import branches as B
from factory import config as C
from factory.db import DB

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def sh(repo: Path, *args: str) -> str:
    return subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, path: str, text: str, msg: str) -> None:
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", msg)


@pytest.fixture
def proj(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main")
    commit(repo, "app.py", "a = 1\n", "init")
    commit(repo, "lib.py", "b = 1\n", "lib")
    db = DB(C.DATA_DIR / f"branches-{tmp_path.name}.db")
    db.add_project("bp", "b", str(repo), {})
    return db, db.get_project("bp"), repo


def branch(repo, name, files, base="main"):
    sh(repo, "checkout", "-q", "-b", name, base)
    for path, text in files.items():
        commit(repo, path, text, f"{name} {path}")
    sh(repo, "checkout", "-q", "main")


def run_row(db, rid, branch_name, status="done", **inputs):
    db.insert_run(rid, "bp", "feature", inputs, {})
    db.update_run(rid, branch=branch_name, status=status)


async def test_states_overlaps_and_stacks(proj):
    db, p, repo = proj
    branch(repo, "factory/r-ff", {"ff.py": "x\n"})
    sh(repo, "merge", "-q", "--ff-only", "factory/r-ff")  # merged (fast-forward)
    branch(repo, "factory/r-sq", {"sq.py": "y\n"})
    sh(repo, "merge", "-q", "--squash", "factory/r-sq")
    sh(repo, *["commit", "-qm", "squash r-sq"])  # squash merge: same content, other commits
    branch(repo, "factory/r-a", {"app.py": "a = 2\n"})
    branch(repo, "factory/r-b", {"app.py": "a = 3\n", "new.py": "n\n"})
    branch(repo, "factory/r-c", {"c.py": "c\n"}, base="factory/r-a")  # continues r-a
    branch(repo, "factory/r-fail", {"wip.py": "w\n"})
    branch(repo, "feature/mine", {"mine.py": "m\n"})
    for rid in ("r-ff", "r-sq", "r-a", "r-b"):
        run_row(db, rid, f"factory/{rid}")
    run_row(db, "r-c", "factory/r-c", previous="r-a")
    run_row(db, "r-fail", "factory/r-fail", status="failed")
    ov = await B.overview(db, p)
    st = {b["name"]: b for b in ov["branches"]}
    assert ov["default"] == "main" and st["main"]["state"] == "default"
    assert st["factory/r-ff"]["state"] == "merged" and st["factory/r-ff"]["action"] == "delete"
    assert st["factory/r-sq"]["state"] == "merged" and st["factory/r-sq"]["in_default"] == "squash"
    assert st["factory/r-a"]["state"] == "review" and st["factory/r-a"]["action"] == "pr"
    assert st["factory/r-c"]["parent"] == "factory/r-a" and st["factory/r-c"]["parent_ahead"] == 1
    assert st["factory/r-fail"]["state"] == "unfinished"
    assert st["feature/mine"]["state"] == "other" and not st["feature/mine"].get("action")
    # r-a and r-b both change app.py; r-c continues r-a, so it does not count as a clash with it
    assert [o["branch"] for o in st["factory/r-a"]["overlaps"]] == ["factory/r-b"]
    assert st["factory/r-b"]["overlaps"][0]["files"] == ["app.py"]
    assert not any(o["branch"] == "factory/r-a" for o in st["factory/r-c"].get("overlaps", []))
    assert any("stessi file" in w for w in ov["warnings"])
    assert ov["counts"]["cleanup"] == 2


async def test_limit_blocks_a_new_write_run_unless_allowed(proj, monkeypatch):
    db, p, repo = proj
    for i in range(3):
        branch(repo, f"factory/x{i}", {f"x{i}.py": "x\n"})
    monkeypatch.setattr(B, "rules", lambda: {"max_open": 3, "stale_days": 21, "stale_behind": 50, "block_over_max": True})
    g = await B.guard(db, p, {"workspace": "write"})
    assert not g["ok"] and "3 branch" in g["message"]
    assert (await B.guard(db, p, {"workspace": "read"}))["ok"]
    from factory.events import EventBus
    from factory.runner import BranchLimit, Runner
    from factory.skills import SkillRegistry
    runner = Runner(db, EventBus(db), SkillRegistry())
    with pytest.raises(BranchLimit):
        await runner.start("bp", "quick", {"request": "x"})
    rid = await runner.start("bp", "quick", {"request": "x"}, allow_extra_branch=True)
    task = runner.tasks.get(rid)
    runner.cancel(rid)
    if task:  # the cancelled run releases its worktree, and its branch has no commit: removed
        import asyncio
        await asyncio.gather(task, return_exceptions=True)
    assert f"factory/{rid}" not in sh(repo, "branch", "--list")


async def test_delete_only_factory_branches_not_in_use(proj):
    db, p, repo = proj
    branch(repo, "factory/old", {"o.py": "o\n"})
    branch(repo, "factory/busy", {"b.py": "b\n"})
    run_row(db, "busy", "factory/busy", status="running")
    with pytest.raises(ValueError):
        await B.delete(db, p, "main")
    with pytest.raises(ValueError):
        await B.delete(db, p, "factory/busy")
    with pytest.raises(ValueError):
        await B.delete(db, p, "factory/../main")
    r = await B.delete(db, p, "factory/old")
    assert r["restore"].startswith("git branch factory/old ")
    assert "factory/old" not in sh(repo, "branch", "--list")


async def test_empty_branch_is_dropped_after_its_run(proj):
    db, p, repo = proj
    base = sh(repo, "rev-parse", "HEAD")
    sh(repo, "branch", "factory/empty", base)
    branch(repo, "factory/full", {"f.py": "f\n"})
    assert await B.drop_if_empty(repo, "factory/empty", base)
    assert not await B.drop_if_empty(repo, "factory/full", base)
    assert not await B.drop_if_empty(repo, "main", base)  # never anything but factory/*
    names = sh(repo, "branch", "--list")
    assert "factory/empty" not in names and "factory/full" in names
    assert json.loads(json.dumps(await B.overview(db, p)))["git"]  # serialisable for the API
