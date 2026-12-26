"""After a run: a PR from its branch (GitHub calls faked), commands detected on the branch, specs listed."""
import asyncio
import subprocess
from pathlib import Path

import pytest

from factory import config as C
from factory import followups as F
from factory import github as GH
from factory.db import DB
from factory.events import EventBus
from factory.jobs import Jobs

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def _branch_with(repo: Path, branch: str, files: dict[str, str]) -> str:
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "checkout", "-q", "-b", branch], cwd=repo, check=True)
    for k, v in files.items():
        (repo / k).parent.mkdir(parents=True, exist_ok=True)
        (repo / k).write_text(v)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run([*GIT, "commit", "-qm", "feat: csv export"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
    return base


def _setup(sample_repo: Path, name: str, files: dict[str, str]):
    db = DB(C.DATA_DIR / f"{name}.db")
    bus = EventBus(db)
    jobs = Jobs(db, bus)
    fu = F.Followups(db, bus, jobs)
    db.add_project(f"p-{name}", name, str(sample_repo), {})
    rid = f"r-{name}"
    base = _branch_with(sample_repo, f"factory/{rid}", files)
    db.insert_run(rid, f"p-{name}", "feature", {"request": "x"}, {})
    db.update_run(rid, status="done", branch=f"factory/{rid}", base_commit=base)
    return db, jobs, fu, rid


async def _jobs_done(jobs):
    for _ in range(100):
        if not jobs.tasks:
            return
        await asyncio.gather(*list(jobs.tasks.values()), return_exceptions=True)
        await asyncio.sleep(0)


async def test_detects_commands_on_the_branch_and_applies_them(sample_repo):
    db, jobs, fu, rid = _setup(sample_repo, "fu-det", {
        "package.json": '{"name":"w","scripts":{"test":"vitest run","lint":"eslint ."}}',
        "src/a.ts": "export const a = 1\n"})
    await fu.after_run(rid, "done")
    await _jobs_done(jobs)
    d = F.load(rid)
    assert d["commits"] == 1 and "package.json" in d["build_files"]
    sug = d["detect"]["suggestions"]
    assert sug and not d["detect"]["applied"]
    out = await fu.apply_detect(rid)
    st = db.get_project("p-fu-det")["settings"]
    assert out["applied"] and all(st.get(k) == v for k, v in sug.items() if k != "components")
    with pytest.raises(ValueError):
        await fu.apply_detect(rid)


async def test_no_detection_when_nothing_relevant_changed(sample_repo):
    db, jobs, fu, rid = _setup(sample_repo, "fu-none", {"app/x.py": "X = 1\n"})
    db.update_project_settings("p-fu-none", {"test_command": "pytest -q"})
    await fu.after_run(rid, "done")
    await _jobs_done(jobs)
    assert "detect" not in F.load(rid) and F.load(rid)["build_files"] == []


async def test_pull_request_from_the_run_branch(sample_repo, monkeypatch):
    db, jobs, fu, rid = _setup(sample_repo, "fu-pr", {"app/x.py": "X = 1\n"})
    info = await fu.pr_info(rid)
    assert not info["available"] and "remote GitHub" in info["reason"]
    subprocess.run(["git", "remote", "add", "origin", "git@github.com:acme/sample.git"], cwd=sample_repo, check=True)
    monkeypatch.setenv("GITHUB_TOKEN", "t0k")

    async def no_pr(o, r, b):  # pr_info looks for a PR opened elsewhere: never the real GitHub in tests
        return None
    monkeypatch.setattr(GH, "find_pr", no_pr)
    adir = C.DATA_DIR / "runs" / rid / "artifacts"
    adir.mkdir(parents=True, exist_ok=True)
    (adir / "approve.json").write_text('{"pr_title": "Add CSV export", "pr_body": "What and why."}')
    info = await fu.pr_info(rid)
    assert info["available"] and info["owner"] == "acme" and info["title"] == "Add CSV export"
    assert "What and why." in info["body"] and rid in info["body"]
    calls = []

    async def push(path, url, branch, on_line=None):
        calls.append(("push", url, branch))

    async def repo_info(o, r):
        return {"default_branch": "main"}

    async def find_pr(o, r, b):
        return None

    async def create_pr(o, r, head, base, title, body, draft=False):
        calls.append(("pr", head, base, title, draft))
        return {"number": 7, "url": "https://github.com/acme/sample/pull/7", "state": "open", "draft": draft}

    monkeypatch.setattr(GH, "push_branch", push)
    monkeypatch.setattr(GH, "repo_info", repo_info)
    monkeypatch.setattr(GH, "find_pr", find_pr)
    monkeypatch.setattr(GH, "create_pr", create_pr)
    fu.open_pr(rid, draft=True)
    await _jobs_done(jobs)
    assert calls[0] == ("push", "https://github.com/acme/sample.git", f"factory/{rid}")
    assert calls[1] == ("pr", f"factory/{rid}", "main", "Add CSV export", True)
    assert F.load(rid)["pr"]["number"] == 7
    info = await fu.pr_info(rid)
    assert not info["available"] and info["pr"]["number"] == 7
    # the token never lands in the repository's config
    cfg = (sample_repo / ".git" / "config").read_text()
    assert "t0k" not in cfg


async def test_pr_opened_or_branch_merged_elsewhere_is_seen(sample_repo, monkeypatch):
    """A PR opened outside the run's buttons, or a branch merged by hand, take away «Apri PR»."""
    db, jobs, fu, rid = _setup(sample_repo, "fu-ext", {"app/z.py": "Z = 1\n"})
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/acme/sample.git"], cwd=sample_repo, check=True)
    monkeypatch.setenv("GITHUB_TOKEN", "t0k")
    found = {"pr": None}

    async def find_pr(o, r, b):
        return found["pr"]
    monkeypatch.setattr(GH, "find_pr", find_pr)
    assert (await fu.pr_info(rid))["available"]
    found["pr"] = {"number": 9, "url": "https://github.com/acme/sample/pull/9", "state": "open", "draft": False,
                   "merged": False}
    assert (await fu.pr_info(rid))["available"]  # looked up at most once a minute
    fu._pr_checked.clear()
    info = await fu.pr_info(rid)
    assert not info["available"] and info["pr"]["number"] == 9 and F.load(rid)["pr"]["number"] == 9

    db2, jobs2, fu2, rid2 = _setup(sample_repo, "fu-merged", {"app/w.py": "W = 1\n"})
    subprocess.run([*GIT, "merge", "-q", "--ff-only", f"factory/{rid2}"], cwd=sample_repo, check=True)
    info = await fu2.pr_info(rid2)
    assert not info["available"] and info["merged_into"] == "main" and "già unito" in info["reason"]
    subprocess.run(["git", "branch", "-q", "-D", f"factory/{rid2}"], cwd=sample_repo, check=True)
    assert "non c'è più" in (await fu2.pr_info(rid2))["reason"]


async def test_simulated_runs_open_no_pr(sample_repo):
    db, jobs, fu, rid = _setup(sample_repo, "fu-mock", {"app/y.py": "Y = 1\n"})
    db.update_run(rid, limits='{"mock": true}')
    info = await fu.pr_info(rid)
    assert not info["available"] and "simulato" in info["reason"]


def test_open_pr_from_the_panel_starts_a_job(sample_repo):
    """The endpoint runs on the event loop: a job starts (it used to fail with «no running event loop»
    and leave a job stuck as running, so a retry answered «PR già in preparazione»)."""
    import time
    from fastapi.testclient import TestClient
    from factory.api import S, app
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        pid = c.post("/api/projects", json={"name": "prj", "path": str(sample_repo)}).json()["id"]
        S.db.insert_run("rpr1", pid, "quick", {}, {})
        S.db.update_run("rpr1", status="done", branch="factory/rpr1")
        r = c.post("/api/runs/rpr1/pr", json={"draft": False})
        assert r.status_code == 200, r.text
        job = r.json()
        for _ in range(100):
            j = c.get(f"/api/jobs/{job['id']}").json()
            if j["status"] != "running":
                break
            time.sleep(0.05)
        assert j["status"] == "failed"  # no GitHub remote here: it fails, and says why, instead of hanging
        assert c.post("/api/runs/rpr1/pr", json={"draft": False}).status_code == 200  # no ghost blocks a retry
