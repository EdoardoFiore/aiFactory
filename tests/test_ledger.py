"""The requirements ledger: claims stay only where the run observed the proof."""
import asyncio
import json

from factory import ledger


def _idx():
    gates = {"results": [{"gate": "test[app]", "ok": True, "output": "test_login_ok PASSED\n1 passed"},
                         {"gate": "lint[app]", "ok": False, "output": "E501"},
                         {"gate": "build[app]", "skipped": True}]}
    cmds = [{"n": 1, "cmd": "pytest -k export", "code": 0, "timed_out": False, "output": "test_export_csv ok"},
            {"n": 2, "cmd": "npm test", "code": 1, "timed_out": False, "output": "boom"}]
    return ledger.evidence_index(gates, cmds, {"repro_after": {"ok": True, "output": ""}}, ["src/a.py", "README.md"])


def test_claims_are_checked_against_what_ran():
    items = ["login works", "export to csv", "docs mention it", "pick a colour", "needs the prod key",
             "lint is clean", "claimed from reading code", "untouched"]
    claims = [
        {"clause": "R1", "state": "BUILT", "kind": "behaves", "evidence": ["test:test_login_ok"], "note": ""},
        {"clause": "R2", "state": "BUILT", "kind": "behaves", "evidence": ["cmd:1", "cmd:2"], "note": ""},
        {"clause": "R3", "state": "BUILT", "kind": "exists", "evidence": ["file:README.md"], "note": ""},
        {"clause": "R4", "state": "DEFAULTED", "kind": "behaves", "evidence": [], "note": "blue, in theme.css"},
        {"clause": "R5", "state": "DECLARED", "kind": "behaves", "evidence": [], "note": "the production API key"},
        {"clause": "R6", "state": "BUILT", "kind": "behaves", "evidence": ["gate:lint[app]"], "note": ""},
        {"clause": "R7", "state": "BUILT", "kind": "behaves", "evidence": ["file:src/a.py"], "note": ""},
    ]
    led = ledger.check(items, claims, _idx())
    st = [r["state"] for r in led["clauses"]]
    assert st == ["BUILT", "BUILT", "BUILT", "DEFAULTED", "DECLARED", "OPEN", "WRITTEN", "OPEN"]
    assert led["clauses"][1]["evidence"] == ["cmd:1"]           # the failed command is dropped
    assert "è fallito" in led["clauses"][5]["problems"][0]
    assert not led["complete"] and led["done"] == 4 and led["declared"] == ["needs the prod key: the production API key"]
    assert "claimed from reading code" in led["open"] and "untouched" in led["open"]


def test_unknown_or_missing_evidence_goes_back_to_open():
    led = ledger.check(["a", "b", "c"], [
        {"clause": "R1", "state": "BUILT", "kind": "behaves", "evidence": ["gate:never-ran"], "note": ""},
        {"clause": "R2", "state": "BUILT", "kind": "behaves", "evidence": ["test:test_nowhere"], "note": ""},
        {"clause": "R3", "state": "DEFAULTED", "kind": "behaves", "evidence": [], "note": ""}], _idx())
    assert [r["state"] for r in led["clauses"]] == ["OPEN", "OPEN", "OPEN"]
    led = ledger.check(["a"], [{"clause": "R1", "state": "BUILT", "kind": "behaves",
                                "evidence": ["check:repro_after"], "note": ""}], _idx())
    assert led["complete"] and "1/1" in led["summary"]


def test_agent_commands_are_numbered_and_kept(tmp_path, monkeypatch):
    from factory import tools as T, sandbox

    async def fake_run(command, ws, cfg, timeout=0, max_output=0):
        return {"code": 0 if "ok" in command else 2, "output": f"ran {command}", "timed_out": False}
    monkeypatch.setattr(sandbox, "run", fake_run)
    ctx = T.ToolContext(ws=tmp_path, exec=True)
    assert asyncio.run(T.t_run_command(ctx, "make ok")).startswith("[cmd 1] [exit code 0]")
    assert asyncio.run(T.t_run_command(ctx, "make bad")).startswith("[cmd 2] [exit code 2]")
    ledger.save_commands(tmp_path, "build_loop.r2.build", ctx.commands)
    got = ledger.load_commands([tmp_path / "nowhere", tmp_path], "build")
    assert [c["code"] for c in got] == [0, 2] and got[0]["cmd"] == "make ok"


def test_feature_run_keeps_a_ledger(sample_repo):
    from fastapi.testclient import TestClient
    from factory.api import app
    from factory.config import DATA_DIR
    from tests.test_resume import _wait
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        p = c.post("/api/projects", json={"name": "ledger", "path": str(sample_repo)}).json()
        rid = c.post("/api/runs", json={"project_id": p["id"], "pipeline": "feature", "allow_extra_branch": True,
                                        "inputs": {"request": "aggiungi un endpoint", "approve_plan": False,
                                                   "max_rounds": 1, "web": False, "interview": False}}).json()["id"]
        run = _wait(c, rid, ("done", "failed", "waiting"))
        led = json.loads((DATA_DIR / "runs" / rid / "ledger.json").read_text())
        assert led["total"] >= 1 and all(r["state"] in ledger.STATES for r in led["clauses"])
        assert (DATA_DIR / "runs" / rid / "LEDGER.md").is_file()
        if run["status"] == "done":
            report = (DATA_DIR / "runs" / rid / "REPORT.md").read_text()
            assert "## Requisiti" in report
        if run["status"] == "waiting":  # a waiting run left behind would be resumed by later tests
            c.post(f"/api/runs/{rid}/cancel")
            _wait(c, rid, ("cancelled", "failed", "done"))


def test_simulated_claims_are_defaults_not_proof():
    from factory import mock
    schema = json.loads(open("prompts/shared/approve.schema.json").read())
    out = asyncio.run(mock.respond("approver", [{"role": "user", "content": "x\nR1. one\nR2. two\n"}], None, schema))
    claims = json.loads(out["text"] if "text" in out else out["content"])["requirements"]
    led = ledger.check(["one", "two"], claims, _idx())
    assert [r["state"] for r in led["clauses"]] == ["DEFAULTED", "DEFAULTED"] and led["complete"]
