"""Nothing is left behind: worktrees, processes, half-done clones."""
import asyncio
import subprocess
import time
from pathlib import Path

from factory import config as C
from factory import janitor, procs
from factory.db import DB

from test_pipelines import run_pipeline


def _worktrees(repo):
    out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
    return [ln.split(" ", 1)[1] for ln in out.splitlines() if ln.startswith("worktree ")]


async def test_run_workspace_is_removed_when_the_run_ends(sample_repo):
    db, rid, run = await run_pipeline("onboarding", sample_repo, {})
    assert run["status"] == "done"
    assert not (C.DATA_DIR / "workspaces" / rid).exists()
    assert _worktrees(sample_repo) == [str(sample_repo.resolve())]


async def test_stopped_code_run_without_work_leaves_no_branch(sample_repo):
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "x"}, approve=False)
    assert run["status"] == "failed"
    assert not (C.DATA_DIR / "workspaces" / rid).exists()
    branches = subprocess.run(["git", "branch", "--list", f"factory/{rid}"], cwd=sample_repo,
                              capture_output=True, text=True).stdout
    assert branches.strip() == "" and run["branch"] is None  # stopped at the plan: nothing to keep


async def test_stopped_code_run_keeps_its_work_on_the_branch(sample_repo, monkeypatch):
    """Work not committed yet when a run stops is committed on its branch, which then stays."""
    from factory import janitor as J
    real = J.release_workspace

    async def with_changes(ws, source, branch, note):
        (Path(ws) / "half_done.py").write_text("x = 1\n")
        return await real(ws, source, branch, note)

    monkeypatch.setattr(J, "release_workspace", with_changes)
    db, rid, run = await run_pipeline("feature", sample_repo, {"request": "x"}, approve=False)
    assert run["status"] == "failed" and run["branch"] == f"factory/{rid}"
    files = subprocess.run(["git", "show", "--name-only", "--format=", f"factory/{rid}"], cwd=sample_repo,
                           capture_output=True, text=True).stdout
    assert "half_done.py" in files


async def test_cancel_kills_the_whole_process_tree(tmp_path):
    marker = f"aif-test-{time.time_ns()}"
    proc = await procs.spawn("/bin/sh", "-c", f"sleep 300 & sleep 301; # {marker}",
                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    task = asyncio.create_task(procs.communicate(proc, 600))
    await asyncio.sleep(0.5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await asyncio.sleep(0.3)
    left = subprocess.run(["pgrep", "-g", str(proc.pid)], capture_output=True, text=True).stdout.strip()
    assert left == ""  # neither the shell nor the background sleep survive


async def test_timeout_kills_the_whole_process_tree():
    proc = await procs.spawn("/bin/sh", "-c", "sleep 300 & sleep 301", stdout=asyncio.subprocess.PIPE)
    _, _, timed_out = await procs.communicate(proc, 0.5)
    assert timed_out
    await asyncio.sleep(0.3)
    assert subprocess.run(["pgrep", "-g", str(proc.pid)], capture_output=True, text=True).stdout.strip() == ""


async def test_sweep_removes_orphan_worktrees(sample_repo, monkeypatch):
    monkeypatch.setattr(janitor, "MIN_AGE_S", 0)  # just created: age check off
    ws = C.DATA_DIR / "workspaces" / "orphan-run"
    ws.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "worktree", "add", "-q", "-b", "factory/orphan-run", str(ws)], cwd=sample_repo, check=True)
    (ws / "new_file.py").write_text("x = 1\n")  # work a killed server never committed
    db = DB(C.DATA_DIR / "factory.db")
    r = await janitor.sweep(db, set(), set(), dry=True)
    assert any(w["name"] == "orphan-run" for w in r["workspaces"]) and ws.exists()  # preview touches nothing
    r = await janitor.sweep(db, set(), set())
    w = next(w for w in r["workspaces"] if w["name"] == "orphan-run")
    assert w["branch"] == "factory/orphan-run" and w["wip_commit"]
    assert not ws.exists()
    assert str(ws) not in _worktrees(sample_repo)
    files = subprocess.run(["git", "show", "--name-only", "--format=", "factory/orphan-run"], cwd=sample_repo,
                           capture_output=True, text=True).stdout
    assert "new_file.py" in files  # saved on the branch before removal


async def test_sweep_keeps_what_active_work_owns(sample_repo, monkeypatch):
    monkeypatch.setattr(janitor, "MIN_AGE_S", 0)  # just created: age check off
    ws = C.DATA_DIR / "workspaces" / "busy-run"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(ws)], cwd=sample_repo, check=True)
    db = DB(C.DATA_DIR / "factory.db")
    r = await janitor.sweep(db, {"busy-run"}, set())
    assert ws.exists() and not any(w["name"] == "busy-run" for w in r["workspaces"])
    await janitor.sweep(db, set(), set())
    assert not ws.exists()


def test_one_server_per_data_dir():
    import pytest
    procs.acquire_server_lock()
    try:
        # a second holder (another process opening the same file) is refused
        import fcntl
        import os
        fd = os.open(C.DATA_DIR / ".server.lock", os.O_RDWR)
        with pytest.raises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(fd)
    finally:
        procs.release_server_lock()


async def test_sweep_spares_work_that_just_started(sample_repo):
    ws = C.DATA_DIR / "workspaces" / "starting-run"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(ws)], cwd=sample_repo, check=True)
    db = DB(C.DATA_DIR / "factory.db")
    old = janitor.MIN_AGE_S
    janitor.MIN_AGE_S = 0
    try:
        started: set[str] = set()

        def runs() -> set[str]:  # the run registers while the sweep is already going
            started.add("starting-run")
            return started
        await janitor.sweep(db, runs, set())
        assert ws.exists()
    finally:
        janitor.MIN_AGE_S = old
    r = await janitor.sweep(db, set(), set())  # younger than MIN_AGE_S: left alone as well
    assert ws.exists() and not any(w["name"] == "starting-run" for w in r["workspaces"])


def test_images_in_use_are_busy():
    procs.touch_image("aifactory-prep:test")
    assert procs.image_busy("aifactory-prep:test")
    assert not procs.image_busy("aifactory-prep:never-used")


async def test_concurrent_clones_with_the_same_name_do_not_collide(tmp_path, monkeypatch):
    from factory import github as GH
    src = tmp_path / "src"
    src.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                   cwd=src, check=True)
    p1 = {"url": "https://github.com/a/app.git", "dest": str(GH._dest_for("app")), "name": "app", "branch": None}
    p2 = dict(p1)  # planned before either started: same destination

    class Job:
        def step(self, s): pass
        def log(self, s): pass

    orig = procs.spawn

    async def local_clone(*args, **kw):  # clone a local repository instead of the network
        args = ["protocol.file.allow=always" if a == "protocol.file.allow=never" else a for a in args]
        args[args.index("--") + 1] = str(src)
        return await orig(*args, **kw)
    monkeypatch.setattr(procs, "spawn", local_clone)
    r1, r2 = await asyncio.gather(GH.clone(Job(), p1), GH.clone(Job(), p2), return_exceptions=True)
    assert not isinstance(r1, BaseException) and not isinstance(r2, BaseException), (r1, r2)
    assert r1["path"] != r2["path"] and all((Path(r["path"]) / ".git").is_dir() for r in (r1, r2))


def test_what_a_vanished_installation_left_is_an_orphan(tmp_path):
    from factory import janitor, procs
    gone = tmp_path / "gone"
    assert janitor.orphan(f"aifactory=1,aifactory.data=abc123,aifactory.root={gone}")
    gone.mkdir()
    assert not janitor.orphan(f"aifactory=1,aifactory.data=abc123,aifactory.root={gone}")  # still there
    assert not janitor.orphan("aifactory=1,aifactory.data=abc123")  # no root: never guessed
    assert not janitor.orphan({"aifactory.data": procs.DATA_ID, "aifactory.root": str(tmp_path / "x")})  # ours
    assert any(x.startswith("aifactory.root=") for x in procs.LABELS)


def test_only_base_images_the_factory_pulled_and_nobody_uses_are_removed(tmp_path, monkeypatch):
    import asyncio
    import time
    from factory import baseimages, janitor
    monkeypatch.setattr(baseimages, "REG", tmp_path / "base.json")
    present = {"node:22-bookworm", "mine:1"}

    async def fake_present(image):
        return image in present
    monkeypatch.setattr(baseimages, "_present", fake_present)
    for img in ("mine:1", "golang:1.22", "rust:1", "aifactory-prep:x"):
        asyncio.run(baseimages.note(img))
    reg = baseimages.load()
    assert "aifactory-prep:x" not in reg
    assert reg["mine:1"]["pulled"] is False and reg["golang:1.22"]["pulled"] is True
    old = time.time() - 30 * 86400
    reg["golang:1.22"]["last"] = reg["rust:1"]["last"] = reg["mine:1"]["last"] = old
    baseimages._save(reg)
    calls = []

    async def fake_sh(*args, timeout=60):
        calls.append(args)
        if args[:2] == ("docker", "ps") and "ancestor=rust:1" in args:
            return 0, "abc123\n"  # a container still uses it
        if args[:2] == ("docker", "rmi"):
            return 0, "Deleted"
        return 0, ""
    monkeypatch.setattr(janitor, "_sh", fake_sh)
    monkeypatch.setattr(janitor, "stray_containers", lambda: asyncio.sleep(0, []))
    monkeypatch.setattr(janitor, "prepared_images", lambda: asyncio.sleep(0, []))
    monkeypatch.setattr(janitor, "stray_workspaces", lambda a, b: [])
    monkeypatch.setattr(janitor.shutil, "which", lambda x: "/bin/docker")

    class DB:
        lock = __import__("threading").Lock()
        conn = __import__("sqlite3").connect(":memory:")
        conn.execute("CREATE TABLE events (run_id, kind, ts)")
        conn.execute("CREATE TABLE jobs (finished)")

        def list_projects(self):
            return []
    r = asyncio.run(janitor.sweep(DB(), {}, {}))
    assert [b["image"] for b in r["base_images"]] == ["golang:1.22"]
    assert ("docker", "rmi", "golang:1.22") in calls
    assert "golang:1.22" not in baseimages.load() and "mine:1" in baseimages.load()


def test_purging_a_project_removes_what_the_factory_made_for_it(tmp_path, monkeypatch):
    import asyncio
    from factory import config as C
    from factory import projects as P
    from factory.db import DB
    from factory.overseer import store
    db = DB(C.DATA_DIR / "purge.db")
    repo = C.DATA_DIR / "repos" / "piccola"
    repo.mkdir(parents=True)
    db.add_project("abcdef123456", "piccola", str(repo), {})
    other = tmp_path / "mio"
    other.mkdir()
    db.add_project("fedcba654321", "mio", str(other), {})
    db.insert_run("r1", "abcdef123456", "package", {}, {})
    db.execute("INSERT INTO events(run_id, ts, kind, step_id, data) VALUES('r1', 0, 'log', NULL, '{}')")
    db.execute("INSERT INTO usage(run_id, project_id, role, model, ts, tokens_in, tokens_out, cached_in, cost_usd, mock)"
               " VALUES('r1', 'abcdef123456', 'x', 'm', 0, 1, 1, 0, 0.5, 0)")
    (C.DATA_DIR / "runs" / "r1").mkdir(parents=True)
    (C.DATA_DIR / "knowledge" / "piccola-abcdef").mkdir(parents=True)
    conv = store.new("prova")
    conv["project_id"] = "abcdef123456"
    store.save(conv)
    deleted = []

    class Ov:
        async def delete(self, cid):
            deleted.append(cid)
    out = asyncio.run(P.purge(db, Ov(), set(), set(), "abcdef123456"))
    assert out["repository"] and out["runs"] == 1 and deleted == [conv["id"]]
    assert not repo.exists() and not (C.DATA_DIR / "runs" / "r1").exists()
    assert not (C.DATA_DIR / "knowledge" / "piccola-abcdef").exists()
    assert db.get_project("abcdef123456") is None and not db.query("SELECT * FROM events WHERE run_id='r1'")
    assert db.query("SELECT * FROM usage WHERE run_id='r1'")  # the cost history stays
    # a repository of the user's own is never removed; a project at work is refused
    db.insert_run("r2", "fedcba654321", "build", {}, {})
    import pytest
    with pytest.raises(RuntimeError):
        asyncio.run(P.purge(db, Ov(), {"r2"}, set(), "fedcba654321"))
    asyncio.run(P.purge(db, Ov(), set(), set(), "fedcba654321"))
    assert other.exists()
    store_dir = store.cdir(conv["id"])
    import shutil
    shutil.rmtree(store_dir, ignore_errors=True)
