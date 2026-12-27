"""Hidden acceptance scenarios (holdout): written once, judged each round, never shown to the builder."""
from __future__ import annotations

from types import SimpleNamespace

import factory.pipeline as P
from factory.pipeline import Engine, load_pipeline
from factory.templating import render_file

SECRET_STEPS = "call export_rows with an empty list"
SECRET_EXPECTED = "writes a file with only the header line"


def _step(steps, sid):
    for s in steps:
        if s.get("id") == sid:
            return s
        found = _step(s.get("steps") or [], sid)
        if found:
            return found
    return None


def _tc(**a):
    scen = {"scenarios": [{"id": "S1", "title": "Empty export", "covers": ["FR-002"], "steps": SECRET_STEPS,
                           "expected": SECRET_EXPECTED, "how_to_check": "python -c ..."}]}
    base = {"scenarios": scen, "plan": {"summary": "p", "acceptance_criteria": ["c1"], "tasks": []},
            "design": "the design", "gates": {"summary": "ok", "ok": True, "results": []},
            "diff": {"stats": {"files": [{"path": "export.py"}], "added": 3, "removed": 0}, "text": "+x"},
            "build": "built", "aggregate": None}
    base.update(a)
    return {"a": base, "h": {}, "inputs": {"request": "CSV export"}, "round": 2, "limits": {},
            "project": {}, "knowledge": SimpleNamespace(exists=lambda p: False, get=lambda p: ""), "branch": "b"}


def test_the_feature_pipeline_writes_and_judges_hidden_scenarios():
    steps = load_pipeline("feature")["steps"]
    writer, judge, loop = _step(steps, "scenarios"), _step(steps, "holdout"), _step(steps, "build_loop")
    assert writer["role"] == "scenario_writer" and "not inputs.plan_only" in writer["when"]
    assert judge["role"] == "scenario_judge" and judge["scratch"] is True and "write" not in judge["tools"]
    assert "holdout" in loop["reset_each_round"]
    assert judge in _step(steps, "reviews")["steps"]  # judged with the reviewers, after the gates pass


def test_the_builder_and_the_aggregator_never_see_the_scenarios():
    fail = {"results": [{"id": "S1", "title": "Empty export", "status": "fail",
                         "observed": "the command exits 0 and writes nothing", "evidence": "cmd 2: ls -> empty"},
                        {"id": "S2", "title": "Big export", "status": "pass", "observed": "ok", "evidence": "cmd 3"}]}
    agg_findings = {"route": "build", "reason": "r", "instructions": "fix the empty case", "dismissed": [],
                    "findings": [{"title": "Empty export", "severity": "high", "file": "", "source": "holdout",
                                  "action": "the command exits 0 and writes nothing"}]}
    judge = render_file("feature/holdout.md", _tc())
    assert SECRET_STEPS in judge and SECRET_EXPECTED in judge
    agg = render_file("feature/aggregate.md", _tc(holdout=fail))
    assert "[fail] Empty export: the command exits 0 and writes nothing" in agg and "[pass] Big export" in agg
    assert "cmd 2" not in agg  # evidence would show the judge's checks
    build = render_file("feature/build.md", _tc(holdout=fail, aggregate=agg_findings))
    for text in (agg, build):
        assert SECRET_STEPS not in text and SECRET_EXPECTED not in text
    assert "Empty export" in build  # the failed title reaches the builder through the aggregator
    approve = render_file("feature/approve.md", _tc(holdout=fail, aggregate=agg_findings))
    assert "[fail] Empty export" in approve


def test_the_scenario_writer_gets_spec_and_plan():
    text = render_file("feature/scenarios.md", _tc(spec="- FR-002: export an empty list"))
    assert "FR-002" in text and "At most 6 scenarios" in text


async def test_a_scratch_agent_runs_commands_on_a_copy(tmp_path, monkeypatch):
    seen = {}

    async def fake_agent(ctx, **kw):
        seen.update(kw)
        return {"results": [], "summary": ""}

    monkeypatch.setattr(P, "run_agent", fake_agent)
    monkeypatch.setattr(P, "build_system", lambda *a, **k: ("sys", []))
    monkeypatch.setattr(P, "user_prompt", lambda *a, **k: "task")
    events = []

    def ctx_for(mode):
        main = {"mode": mode, "image": "python:3.12"}
        return SimpleNamespace(
            ws=tmp_path, kdir=None, related=[], limits={"mock": True}, web_quota=None, skills=None,
            http_quota=None, run_dir=tmp_path, run_id="r", project={},
            bus=SimpleNamespace(publish=lambda *a, **k: events.append((a, k))),
            sandbox_cfg=lambda: dict(main), sandboxes=lambda: {"": dict(main), "php": {"mode": mode, "image": "php"}})

    step = {"role": "scenario_judge", "tools": ["read", "exec"], "scratch": True, "warm": True, "prompt": "x"}
    eng = Engine.__new__(Engine)
    eng.ctx = ctx_for("docker")
    await eng.h_agent(step, {}, "holdout", {}, "scenario_judge")
    tctx = seen["tctx"]
    assert tctx.exec and tctx.sandbox_cfg["copy_in"] and tctx.sandboxes["php"]["copy_in"]
    assert tctx.session is None and not tctx.write  # no warm container: it would write to the workspace

    eng.ctx = ctx_for("local")  # a local sandbox has no copy: the scratch step only reads
    await eng.h_agent(step, {}, "holdout", {}, "scenario_judge")
    assert not seen["tctx"].exec and "exec" not in seen["groups"]
    assert any("no commands" in str(k.get("message")) for _a, k in events)
