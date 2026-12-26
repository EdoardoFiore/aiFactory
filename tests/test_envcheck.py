"""The environment check: failure kinds, the project baseline, gates that do not blame a run for what already
failed, and runs that stop before spending when the sandbox is broken."""
import asyncio
import time

import pytest

from factory import envcheck, sandbox
from factory.pipeline import Engine, RunContext


def test_failure_kinds():
    assert envcheck.kind_of(0, "") == "ok"
    assert envcheck.kind_of(1, "getaddrinfo EAI_AGAIN fonts.googleapis.com") == "network"
    assert envcheck.kind_of(1, "dial tcp: lookup proxy.golang.org: connect: network is unreachable") == "network"
    assert envcheck.kind_of(127, "sh: 1: pnpm: not found") == "missing"
    assert envcheck.kind_of(1, "ModuleNotFoundError: No module named 'calc'") == "fail"  # not ENOTFOUND
    assert envcheck.kind_of(1, "AssertionError: expected 3") == "fail"
    assert envcheck.kind_of(-9, "...", timed_out=True) == "timeout"
    assert envcheck.kind_of(126, "sandbox preparation: npm ci exited 1") == "prepare"


def _engine(tmp_path, monkeypatch, settings, base_commit="c1"):
    ctx = RunContext.__new__(RunContext)
    ctx.project = {"id": "envproj", "settings": settings}
    ctx.ws, ctx.run_id, ctx.base_commit = tmp_path, "r", None
    ctx.bus = type("B", (), {"publish": lambda *a, **k: None})()
    monkeypatch.setattr(RunContext, "knowledge", property(lambda self: type("K", (), {"json": lambda *a, **k: {}})()))
    eng = Engine.__new__(Engine)
    eng.ctx = ctx
    return eng


def test_gates_do_not_blame_a_run_for_failures_already_on_the_base_branch(tmp_path, monkeypatch):
    settings = {"sandbox_image": "node:22-bookworm", "test_command": "npm test", "build_command": "npm run build"}
    envcheck.save_baseline("envproj", {"targets": [{"name": "", "prepared": {"ok": True}, "results": [
        {"gate": "test", "cmd": "npm test", "ok": True, "kind": "ok"},
        {"gate": "build", "cmd": "npm run build", "ok": False, "kind": "network"}]}]}, "c0")
    outputs = {"npm test": (0, "ok"), "npm run build": (1, "Failed to fetch font: getaddrinfo EAI_AGAIN")}

    async def fake_run(cmd, cwd, cfg, timeout=300, max_output=20000, on_line=None):
        code, out = outputs[cmd]
        return {"code": code, "output": out, "timed_out": False}
    monkeypatch.setattr(sandbox, "run", fake_run)
    out = asyncio.run(_engine(tmp_path, monkeypatch, settings).b_run_gates({}, "gates"))
    build = next(r for r in out["results"] if r["gate"] == "build")
    assert build["preexisting"] and out["ok"] and "already on base branch (network)" in out["summary"]

    outputs["npm test"] = (1, "AssertionError")  # a new failure is the run's
    out = asyncio.run(_engine(tmp_path, monkeypatch, settings).b_run_gates({}, "gates"))
    assert not out["ok"] and not next(r for r in out["results"] if r["gate"] == "test").get("preexisting")


def test_a_broken_sandbox_stops_the_gates(tmp_path, monkeypatch):
    async def fake_run(cmd, cwd, cfg, timeout=300, max_output=20000, on_line=None):
        return {"code": 126, "output": "sandbox preparation: npm ci failed", "timed_out": False,
                "env_error": "sandbox preparation failed: npm ci failed"}
    monkeypatch.setattr(sandbox, "run", fake_run)
    eng = _engine(tmp_path, monkeypatch, {"sandbox_image": "node:22-bookworm", "test_command": "npm test"})
    with pytest.raises(sandbox.EnvUnavailable):
        asyncio.run(eng.b_run_gates({"no_secret_scan": True}, "gates"))


def test_native_agent_stops_after_the_turn_that_found_the_sandbox_broken(tmp_path, monkeypatch):
    from factory import tools as T

    async def fake_run(cmd, cwd, cfg, timeout=300, max_output=20000, on_line=None):
        return {"code": 126, "output": "x", "timed_out": False, "env_error": "docker not found on this machine"}
    monkeypatch.setattr(sandbox, "run", fake_run)
    tctx = T.ToolContext(ws=tmp_path, exec=True, sandbox_cfg={"image": "x"})
    out, err = asyncio.run(T.execute(tctx, "run_command", '{"command": "npm test"}'))
    assert err and "ENVIRONMENT UNAVAILABLE" in out and tctx.env_error


def test_run_stops_before_any_model_call_when_the_sandbox_cannot_be_prepared(sample_repo, monkeypatch):
    from factory.api import S, app
    from fastapi.testclient import TestClient

    async def broken(cwd, cfg, on_line=None, announce_ready=True):
        return "", "install failed: npm ci exited 1"
    monkeypatch.setattr(sandbox, "prepared_image", broken)
    monkeypatch.setattr(sandbox, "docker_available", lambda: True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        p = c.post("/api/projects", json={"name": "envbroken", "path": str(sample_repo)}).json()
        c.put(f"/api/projects/{p['id']}/settings", json={"settings": {"sandbox_image": "python:3.12-slim",
                                                             "test_command": "pytest -q"}})
        r = c.post("/api/runs", json={"pipeline": "quick", "project_id": p["id"],
                                      "inputs": {"request": "add a docstring", "web": False}})
        assert r.status_code == 200, r.text
        rid = r.json()["id"]
        for _ in range(200):
            run = c.get(f"/api/runs/{rid}").json()["run"]
            if run["status"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        assert run["status"] == "failed" and run["error"].startswith("ambiente non disponibile"), run
        assert run["llm_calls"] == 0


def test_egress_allowlist_setting_and_host_suggestions():
    from factory import egress
    from factory.projects import clean_settings
    assert egress.hosts("fonts.googleapis.com, https://fonts.gstatic.com/x\n*.example.com") == \
        ["fonts.googleapis.com", "fonts.gstatic.com", "*.example.com"]
    assert clean_settings({"sandbox_egress": "a.example.com,b.example.org"})["sandbox_egress"] == \
        "a.example.com\nb.example.org"
    with pytest.raises(ValueError):
        clean_settings({"sandbox_egress": "not a host; rm -rf /"})
    assert envcheck.cfg_for({"sandbox_image": "x", "sandbox_egress": "a.example.com"})["egress"] == "a.example.com"
    assert sandbox._egress({"network": "none", "egress": "a.example.com"}) == ["a.example.com"]
    assert sandbox._egress({"network": "bridge", "egress": "a.example.com"}) == []  # already open: no proxy
    assert envcheck.hosts_in("getaddrinfo EAI_AGAIN fonts.googleapis.com") == ["fonts.googleapis.com"]
    base = {"targets": [{"name": "", "prepared": {"ok": True}, "results": [
        {"gate": "build", "ok": False, "kind": "network", "hosts": ["fonts.googleapis.com"]}]}]}
    assert "fonts.googleapis.com" in envcheck.summary(base)
