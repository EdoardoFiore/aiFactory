"""CI: commands from the gating workflow, the GitHub view of failures, the watch after a push, ci-fix."""
import json
import subprocess
from pathlib import Path

import pytest

from factory import ci
from factory import config as C
from factory.db import DB
from factory.detect import detect

PANEL = """
name: Panel
on:
  push:
    branches: [main]
  schedule:
    - cron: '17 3 * * *'
jobs:
  panel:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-node@v6
        with: {node-version: 22}
      - run: npm ci
      - run: node --test "ext/tests/*.test.*"
      - run: npx eslint src/ext
"""
RELEASE = """
name: Release
on:
  push:
    tags: ['v*']
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: npm ci
      - run: npm run typecheck
      - run: npx eslint src/
"""


def test_commands_come_from_the_gating_workflow(tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "a-release.yml").write_text(RELEASE)
    (tmp_path / ".github" / "workflows" / "panel.yml").write_text(PANEL)
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "vite build", "typecheck": "tsc"}}))
    (tmp_path / "package-lock.json").write_text("{}")
    (tmp_path / "ext").mkdir()
    (tmp_path / "ext" / "install.sh").write_text("#!/bin/sh\nfor tool in curl jq sha256sum; do\n  command -v \"$tool\"\ndone\n")
    s = detect(tmp_path)["suggestions"]
    assert s["test_command"] == 'node --test "ext/tests/*.test.*"'  # not a missing `npm test`
    assert s["lint_command"] == "npx eslint src/ext"  # the gate, not the release workflow's wider lint
    assert s["typecheck_command"] == "npm run typecheck"  # only the release has it: still found
    assert "npm ci" in s["install_command"] and "jq" in s["install_command"] and "curl" in s["install_command"]


def test_no_test_script_no_npm_test(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint ."}}))
    s = detect(tmp_path)["suggestions"]
    assert "test_command" not in s and s["lint_command"] == "npm run lint"


def test_log_excerpt_masks_credentials():
    lines = ci._clean("2026-01-01T00:00:00.000Z ok\n2026-01-01T00:00:01.0Z export API_KEY=sk-abcdefghijklmnop1234\n"
                      "2026-01-01T00:00:02.0Z ##[error]Process completed with exit code 1.")
    assert lines[0] == "ok" and "sk-abc" not in "\n".join(lines)
    assert "##[error]" in ci._excerpt(lines)


@pytest.fixture
def gh_project(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    repo.mkdir()
    g = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "a.txt").write_text("a\n")
    subprocess.run([*g, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*g, "commit", "-qm", "init"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/acme/app.git"], cwd=repo, check=True)
    db = DB(C.DATA_DIR / f"ci-{tmp_path.name}.db")
    db.add_project("cp", "c", str(repo), {})
    monkeypatch.setattr(ci.G, "token", lambda: "t")
    ci._CACHE.clear()
    return db, db.get_project("cp"), repo


def _run(i, conclusion, status="completed", sha="abc"):
    return {"id": i, "name": "Panel", "path": ".github/workflows/panel.yml", "event": "schedule", "head_branch": "main",
            "head_sha": sha, "status": status, "conclusion": conclusion, "html_url": f"https://x/{i}",
            "created_at": "2026-12-26"}


async def test_overview_flags_a_failing_streak(gh_project, monkeypatch):
    db, p, repo = gh_project

    async def fake(path, params=None, ttl=0):
        return {"total_count": 4, "workflow_runs": [_run(4, "failure"), _run(3, "failure", sha="b"),
                                                    _run(2, "failure", sha="c"), _run(1, "success", sha="d")]}
    monkeypatch.setattr(ci, "_get", fake)
    ov = await ci.overview(p)
    assert ov["state"] == "failure" and ov["workflows"][0]["streak"] == 3
    assert "fallisce da 3 run" in ov["warnings"][0]


async def test_watch_saves_the_result_and_reports_failure(gh_project, monkeypatch):
    db, p, repo = gh_project
    states = iter([{"state": "pending", "runs": [ci._run_view(_run(9, None, "in_progress"))]},
                   {"state": "failure", "runs": [ci._run_view(_run(9, "failure"))]}])

    async def fake_state(project, sha):
        return next(states)
    monkeypatch.setattr(ci, "commit_state", fake_state)
    monkeypatch.setattr(ci, "rules", lambda: {"watch_minutes": 1, "poll_s": 0, "autofix_max": 1, "failing_streak": 3})
    db.insert_run("rw1", "cp", "quick", {}, {})
    events = []

    class Bus:
        def publish(self, rid, kind, sid, **d):
            events.append((rid, kind, d))

    class Job:
        def step(self, t): pass
        def log(self, t): pass
    failed = []

    async def on_failure(res):
        failed.append(res)
    res = await ci.watch(Job(), db, Bus(), p, "factory/rw1", "abc", "rw1", on_failure)
    from factory.followups import load
    assert res["state"] == "failure" and load("rw1")["ci"]["state"] == "failure" and failed
    assert events[-1][2]["what"] == "ci" and events[-1][2]["failed"] == ["Panel"]


async def test_ci_fix_reads_the_failure_and_reports(gh_project, monkeypatch):
    db, p, repo = gh_project

    async def fake_failures(project, run_id=None, branch=None):
        return {"run": {**ci._run_view(_run(7, "failure")), "workflow": "Panel"}, "workflow_file": ".github/workflows/panel.yml",
                "failed_jobs": [{"job": "panel", "job_id": 1, "url": "u", "steps": ["Merge the latest upstream release"],
                                 "log": "CONFLICT (content): Merge conflict in src/Logo.tsx\n##[error]exit 1"}]}
    monkeypatch.setattr(ci, "failures", fake_failures)
    from factory.events import EventBus
    from factory.runner import Runner
    from factory.skills import SkillRegistry
    runner = Runner(db, EventBus(db), SkillRegistry())
    rid = await runner.start("cp", "ci-fix", {"ci_run": "7"}, simulate=True)
    await runner.tasks[rid]
    run = db.get_run(rid)
    assert run["status"] == "done", run["error"]
    report = (C.DATA_DIR / "runs" / rid / "REPORT.md").read_text()
    assert "Panel" in report and "panel" in report


async def test_external_source_is_validated(gh_project):
    from factory import gitops
    db, p, repo = gh_project
    for url in ("http://x/y.git", "https://user:pw@github.com/a/b", "file:///etc", "--upload-pack=x"):
        with pytest.raises(gitops.GitOpError):
            await gitops.fetch_source(repo, url, "main")
    with pytest.raises(gitops.GitOpError):
        await gitops.fetch_source(repo, "https://github.com/a/b.git", "--exec=x")
    assert max(["v2.1.3", "v2.10.0", "v2.3.1"], key=gitops._vkey) == "v2.10.0"


def test_build_from_ci_is_a_gate_run_on_a_copy(tmp_path, monkeypatch):
    """The CI's build becomes a gate (deploys are never taken), run on a copy inside the container."""
    import asyncio
    from factory import sandbox
    from factory.detect import detect
    from factory.pipeline import Engine, RunContext
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "package.json").write_text('{"scripts": {"test": "node --test", "build": "vite build"}}')
    (tmp_path / "package-lock.json").write_text("{}")
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(
        "on: [push]\njobs:\n  web:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: actions/checkout@v4\n      - uses: actions/setup-node@v4\n        with: {node-version: 22}\n"
        "      - run: npm ci\n      - run: npm run deploy\n      - run: npm test\n      - run: npm run build\n")
    sug = detect(tmp_path)["suggestions"]
    assert sug["build_command"] == "npm run build" and sug["test_command"] == "npm test"

    calls = []

    async def fake_run(cmd, cwd, cfg, timeout=300, max_output=20000, on_line=None):
        calls.append((cmd, bool(cfg.get("copy_in"))))
        return {"code": 0, "output": "ok", "timed_out": False}
    monkeypatch.setattr(sandbox, "run", fake_run)
    ctx = RunContext.__new__(RunContext)
    ctx.project = {"id": "x", "settings": {"sandbox_image": "node:22-bookworm", "test_command": "npm test",
                                           "build_command": "npm run build"}}
    ctx.ws, ctx.run_id = tmp_path, "r"
    ctx.bus = type("B", (), {"publish": lambda *a, **k: None})()
    monkeypatch.setattr(RunContext, "knowledge", property(lambda self: type("K", (), {"json": lambda *a, **k: {}})()))
    eng = Engine.__new__(Engine)
    eng.ctx = ctx
    out = asyncio.run(eng.b_run_gates({}, "gates"))
    assert [r["gate"] for r in out["results"] if "gate" in r][:2] == ["test", "build"]
    assert ("npm test", False) in calls and ("npm run build", True) in calls


def test_sandbox_node_modules_link_is_never_committed(tmp_path):
    import os
    from factory import workspace
    (tmp_path / "web").mkdir()
    os.symlink("/node_modules", tmp_path / "node_modules")
    os.symlink("/node_modules", tmp_path / "web" / "node_modules")
    (tmp_path / "keep").mkdir()
    os.symlink("../web", tmp_path / "keep" / "node_modules")  # a link of the project's own: kept
    workspace.drop_sandbox_links(tmp_path)
    assert not os.path.lexists(tmp_path / "node_modules") and not os.path.lexists(tmp_path / "web" / "node_modules")
    assert os.path.islink(tmp_path / "keep" / "node_modules")
