"""Related sources of a run: other factory projects, online repositories and sites, read-only."""
import asyncio
import secrets
import subprocess
from pathlib import Path

import pytest

from factory import config as C
from factory import related as R
from factory.sdk_agent import guard
from tests.test_pipelines import make_runner, run_pipeline

PROJECTS = [{"id": "abc123def456", "name": "madmin"}, {"id": "fff000aaa111", "name": "madmin-website"}]


@pytest.mark.parametrize("spec,kind,source", [
    ("madmin", "project", "abc123def456"),
    ("MADMIN", "project", "abc123def456"),
    ("abc123def456", "project", "abc123def456"),
    ("owner/repo", "repo", "https://github.com/owner/repo.git"),
    ("https://github.com/owner/repo", "repo", "https://github.com/owner/repo.git"),
    ("https://gitlab.com/group/sub/repo.git", "repo", "https://gitlab.com/group/sub/repo.git"),
    ("https://git.example.org/team/app.git", "repo", "https://git.example.org/team/app.git"),
    ("repo:https://git.example.org/team/app", "repo", "https://git.example.org/team/app.git"),
    ("https://docs.example.org/guide#intro", "site", "https://docs.example.org/guide"),
    ("https://docs.example.org", "site", "https://docs.example.org/"),
    ("site:https://github.com/owner", "site", "https://github.com/owner"),
])
def test_parse(spec, kind, source):
    k, _, s = R.parse(spec, PROJECTS)
    assert (k, s) == (kind, source)


def test_resolve_drops_itself_and_duplicates_and_refuses_unknown():
    got = R.resolve(["madmin", "madmin-website", "owner/repo", "https://github.com/owner/repo", "madmin"],
                    PROJECTS, own_id="fff000aaa111")
    assert got == ["madmin", "repo:https://github.com/owner/repo.git"]
    with pytest.raises(ValueError):
        R.resolve(["not a project"], PROJECTS, None)
    with pytest.raises(ValueError):
        R.resolve(["ftp://example.org/x"], PROJECTS, None)


def test_specs_default_to_the_project_setting():
    pipe = {"inputs": [{"name": "related", "type": "projects"}]}
    proj = {"settings": {"related_projects": "madmin, https://docs.example.org"}}
    assert R.specs_for({}, pipe, proj) == ["madmin", "https://docs.example.org"]
    assert R.specs_for({"related": ["owner/repo"]}, pipe, proj) == ["owner/repo"]


def test_sdk_agents_read_related_sources_but_never_write_them(tmp_path):
    ws, ref = tmp_path / "ws", tmp_path / "ref"
    ws.mkdir(), ref.mkdir()
    assert guard(ws, [], "Read", {"file_path": str(ref / "a.py")}, [ref]) is None
    assert guard(ws, [], "Grep", {"path": str(ref)}, [ref]) is None
    assert "read-only" in guard(ws, [], "Write", {"file_path": str(ref / "a.py")}, [ref])
    assert guard(ws, [], "Read", {"file_path": str(tmp_path / "other.py")}, [ref])
    assert guard(ws, [], "Read", {"file_path": str(ref / ".git" / "config")}, [ref])


def _commit(repo: Path, msg: str) -> str:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "-m", msg], cwd=repo, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


async def test_related_project_is_a_read_only_snapshot_with_stale_knowledge(sample_repo, tmp_path):
    db, bus, runner = make_runner()
    other = tmp_path / "other"
    subprocess.run(["cp", "-R", str(sample_repo), str(other)], check=True)
    oid = secrets.token_hex(6)
    db.add_project(oid, f"app-{oid[:4]}", str(other), {})
    onboarded = subprocess.run(["git", "rev-parse", "HEAD"], cwd=other, capture_output=True, text=True).stdout.strip()
    # a finished onboarding at the current commit, with its knowledge
    orid = "r-onb-" + oid
    db.insert_run(orid, oid, "onboarding", {}, {})
    db.update_run(orid, status="done", base_commit=onboarded)
    kdir = runner.knowledge_dir(db.get_project(oid))
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "PROJECT.md").write_text("# Other\nUse `make docs`.\n")
    (other / "app" / "new.py").write_text("NEW = 1\n")
    _commit(other, "after the onboarding")
    (other / "uncommitted.txt").write_text("not committed")

    logs, warns = [], []
    refs = await R.prepare("r-test-" + oid, [f"app-{oid[:4]}"], db, runner, logs.append, warns.append)
    r = refs[0]
    try:
        assert r.kind == "project" and r.behind == 1 and r.changed == ["app/new.py"]
        assert (r.path / "app" / "new.py").is_file() and not (r.path / "uncommitted.txt").exists()
        assert r.path.name == f"r-test-{oid}.ref-1"
        v = r.view()
        assert "make docs" in v["project_md"] and v["knowledge_commit"] == onboarded[:10]
        assert any("1 commit più recenti" in m for m in logs) and any("precede 1 commit" in w for w in warns)
    finally:
        await R.release(refs)
    assert not r.path.exists()
    assert "r-test" not in subprocess.run(["git", "worktree", "list"], cwd=other, capture_output=True, text=True).stdout


async def test_a_run_reads_related_sources_and_leaves_nothing(sample_repo, tmp_path):
    db, _, _ = make_runner()
    other = tmp_path / "docs-app"
    subprocess.run(["cp", "-R", str(sample_repo), str(other)], check=True)
    oid = secrets.token_hex(6)
    db.add_project(oid, f"docs-{oid[:4]}", str(other), {})
    db, rid, run = await run_pipeline("quick", sample_repo, {
        "request": "Document the CLI of the related app",
        "related": [f"docs-{oid[:4]}", "https://site.example.org/", "owner/repo"]})
    assert run["status"] == "done", run["error"]
    msgs = [e["data"].get("message", "") for e in db.events_after(rid, 0)]
    assert any(m.startswith(f"progetto collegato docs-{oid[:4]}") for m in msgs)
    assert any(m.startswith("sito collegato https://site.example.org/") for m in msgs)
    assert any(m.startswith("repository collegato https://github.com/owner/repo.git") for m in msgs)
    assert not list((C.DATA_DIR / "workspaces").glob(f"{rid}.ref-*"))
    with pytest.raises(ValueError):
        await run_pipeline("quick", sample_repo, {"request": "x", "related": ["no-such-project"]},
                           pid=run["project_id"])


def test_the_prompt_shows_related_sources():
    from factory.templating import render_file
    r = R.Related("site", "site.example.org", "https://site.example.org/", path=Path("/x/r.ref-1"), pages=3)
    text = render_file("shared/related.md", {"related": [r.view()]})
    assert "/x/r.ref-1/pages/" in text and "code wins" in text
    assert render_file("shared/related.md", {"related": []}).strip() == ""


def test_related_sources_are_mounted_read_only_in_the_sandbox(tmp_path):
    from factory import sandbox as SB
    from factory.pipeline import RunContext
    from factory.related import Related
    ref, kdir = tmp_path / "ref", tmp_path / "know"
    ref.mkdir()
    kdir.mkdir()
    (kdir / "PROJECT.md").write_text("# x")
    r = Related(name="other", kind="project", source="other")
    r.path = ref
    ctx = RunContext.__new__(RunContext)
    ctx.related = [r]
    paths = ctx.ro_mounts()
    assert str(ref) in paths
    args = SB._ro_mounts({"ro_mounts": paths + [str(tmp_path / "missing")]})
    assert args[:2] == ["-v", f"{ref}:{ref}:ro"] and str(tmp_path / "missing") not in " ".join(args)
