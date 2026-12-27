"""Previews: how a product starts, from generic sources; isolation and cleanup (docker calls faked)."""
import asyncio
import subprocess
from pathlib import Path

import pytest

from factory import config as C
from factory import followups as F
from factory import preview as PV
from factory import procs
from factory.db import DB
from factory.events import EventBus
from factory.jobs import Jobs


def test_how_to_start_from_generic_sources(tmp_path):
    assert PV.how_to_start(tmp_path, {}) is None
    (tmp_path / "Makefile").write_text("build:\n\tcc x.c\nserve:\n\tpython -m http.server 9000\n")
    assert PV.how_to_start(tmp_path, {})["command"] == "make serve"
    (tmp_path / "package.json").write_text('{"scripts": {"build": "vite build", "dev": "vite"}}')
    h = PV.how_to_start(tmp_path, {})
    assert h["command"] == "npm run dev -- --host 0.0.0.0" and h["port"] == 5173 and "package.json" in h["source"]
    (tmp_path / "Procfile").write_text("web: gunicorn app:app --bind 0.0.0.0:8080\nworker: celery\n")
    assert PV.how_to_start(tmp_path, {}) == {"command": "gunicorn app:app --bind 0.0.0.0:8080", "port": 8080,
                                             "source": "Procfile (web)"}
    st = {"preview_command": "python serve.py", "preview_port": "7000"}
    assert PV.how_to_start(tmp_path, st)["port"] == 7000


async def test_preview_runs_isolated_and_cleans_up(sample_repo, monkeypatch):
    db = DB(C.DATA_DIR / "preview.db")
    bus = EventBus(db)
    jobs = Jobs(db, bus)
    pv = PV.Previews(db, bus, jobs)
    (sample_repo / "Procfile").write_text("web: python -m http.server $PORT\n")
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "procfile"], cwd=sample_repo,
                   check=True)
    db.add_project("pv1", "pv", str(sample_repo), {"sandbox_image": "python:3.12-slim"})
    db.insert_run("rpv", "pv1", "feature", {}, {})
    calls: list[tuple] = []

    async def docker(*args, timeout=120):
        calls.append(args)
        if args[:2] == ("inspect", "-f"):
            return 0, "true"
        return 0, ""

    async def prepared(ws, cfg, on_line=None, announce_ready=True):
        return "aifactory-prep:x", None

    ready = {"n": 0}

    async def is_ready(url):
        ready["n"] += 1
        return ready["n"] > 1

    from factory import sandbox
    monkeypatch.setattr(PV, "_docker", docker)
    monkeypatch.setattr(PV, "_ready", is_ready)
    monkeypatch.setattr(sandbox, "prepared_image", prepared)
    monkeypatch.setattr(sandbox, "docker_available", lambda: True)
    monkeypatch.setattr(PV, "_cfg", lambda: {"max_minutes": 30, "max_concurrent": 1, "ready_timeout_s": 30,
                                              "proxy_image": "alpine/socat:1.8.0.3"})
    plan = await pv.plan(db.get_project("pv1"), None)
    assert plan["available"] and plan["source"] == "Procfile (web)"
    job = await pv.start(db.get_project("pv1"), None, "rpv")
    for _ in range(200):
        if (F.load("rpv").get("preview") or {}).get("status") == "ready":
            break
        await asyncio.sleep(0.05)
    st = F.load("rpv")["preview"]
    assert st["status"] == "ready" and st["url"].startswith("http://127.0.0.1:")
    with pytest.raises(ValueError):  # one at a time with max_concurrent 1
        await pv.start(db.get_project("pv1"), None, "rpv")
    net = next(c for c in calls if c[:2] == ("network", "create"))
    assert "--internal" in net
    app = next(c for c in calls if c[0] == "run" and "--network-alias" in c)
    assert app[app.index("--network") + 1] == net[-1] and "-p" not in app
    assert not any(a.startswith(("GITHUB", "ANTHROPIC", "OPENAI")) for a in app)
    proxy = next(c for c in calls if c[0] == "run" and "-p" in c)
    assert proxy[proxy.index("-p") + 1].startswith("127.0.0.1:")
    # stopping the job (Monitor → Attività) removes containers, network and worktree
    jobs.cancel(job["id"])
    await asyncio.gather(*list(jobs.tasks.values()), return_exceptions=True)
    assert F.load("rpv")["preview"]["status"] == "stopped"
    assert ("network", "rm", net[-1]) in calls and not procs.NETWORKS
    assert not any(n.startswith("factory-prev") for n in procs.CONTAINERS)
    assert not (C.DATA_DIR / "workspaces" / f"preview-{job['id']}").exists()


async def test_preview_needs_something_to_start(sample_repo, monkeypatch):
    from factory import sandbox
    monkeypatch.setattr(sandbox, "docker_available", lambda: True)
    db = DB(C.DATA_DIR / "preview2.db")
    pv = PV.Previews(db, EventBus(db), Jobs(db, EventBus(db)))
    db.add_project("pv2", "pv2", str(sample_repo), {"sandbox_image": "python:3.12-slim"})
    plan = await pv.plan(db.get_project("pv2"), None)
    assert not plan["available"] and "Comando anteprima" in plan["reason"]


async def test_a_preview_reaches_only_the_hosts_the_project_allows(sample_repo, monkeypatch):
    db = DB(C.DATA_DIR / "preview-egress.db")
    bus = EventBus(db)
    jobs = Jobs(db, bus)
    pv = PV.Previews(db, bus, jobs)
    (sample_repo / "Procfile").write_text("web: python -m http.server $PORT\n")
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "procfile"], cwd=sample_repo,
                   check=True)
    db.add_project("pv2", "pv2", str(sample_repo), {"sandbox_image": "python:3.12-slim",
                                                     "sandbox_egress": "fonts.googleapis.com\nfonts.gstatic.com"})
    db.insert_run("rpv2", "pv2", "feature", {}, {})
    calls: list[tuple] = []
    held: list[list[str]] = []

    async def docker(*args, timeout=120):
        calls.append(args)
        return (0, "true") if args[:2] == ("inspect", "-f") else (0, "")

    async def prepared(ws, cfg, on_line=None, announce_ready=True):
        return "aifactory-prep:x", None

    async def acquire(allow):
        held.append(allow)
        return "factory-egressnet-k", ["HTTPS_PROXY=http://egress:3128"]

    async def release(allow):
        held.remove(allow)

    async def is_ready(url):
        return True

    from factory import egress, sandbox
    monkeypatch.setattr(PV, "_docker", docker)
    monkeypatch.setattr(PV, "_ready", is_ready)
    monkeypatch.setattr(sandbox, "prepared_image", prepared)
    monkeypatch.setattr(sandbox, "docker_available", lambda: True)
    monkeypatch.setattr(egress, "acquire", acquire)
    monkeypatch.setattr(egress, "release", release)
    monkeypatch.setattr(PV, "_cfg", lambda: {"max_minutes": 30, "max_concurrent": 1, "ready_timeout_s": 30,
                                              "proxy_image": "alpine/socat:1.8.0.3"})
    job = await pv.start(db.get_project("pv2"), None, "rpv2")
    for _ in range(200):
        if (F.load("rpv2").get("preview") or {}).get("status") == "ready":
            break
        await asyncio.sleep(0.05)
    assert held == [["fonts.googleapis.com", "fonts.gstatic.com"]]
    app = next(c for c in calls if c[0] == "run" and "--network-alias" in c)
    assert "HTTPS_PROXY=http://egress:3128" in app
    name = app[app.index("--name") + 1]
    assert ("network", "connect", "factory-egressnet-k", name) in calls
    jobs.cancel(job["id"])
    await asyncio.gather(*list(jobs.tasks.values()), return_exceptions=True)
    assert held == []  # the proxy is released with the preview
