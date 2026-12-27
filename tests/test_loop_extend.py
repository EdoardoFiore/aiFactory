"""Loops past max_rounds: extra rounds only while the work improves and the budget can pay for them."""
import asyncio

import pytest

from factory import pipeline as PL
from tests.test_pipelines import make_runner

LOOP = """
title: Loop test
needs_project: false
workspace: none
inputs:
  - {name: findings, type: text, required: true}
steps:
  - id: work
    type: loop
    max_rounds: 2
    hard_max_rounds: 6
    extend_if: "a.aggregate.route == 'build' and a.stall.fewer"
    until: "a.aggregate.route == 'done' or a.stall.stalled"
    steps:
      - id: aggregate
        type: builtin
        fn: fake_review
        args: {left: "=inputs.findings.split(',')[round - 1] | int", round: "=round"}
      - id: stall
        type: builtin
        fn: stall
        args: {artifact: aggregate, key: findings}
"""


async def _fake_review(self, args, sid):  # a review that leaves `left` new findings this round
    n, r = int(args["left"]), int(args["round"])
    return {"route": "done" if n == 0 else "build",
            "findings": [{"title": f"r{r}-{i}", "severity": "high"} for i in range(n)]}


@pytest.fixture
def loop_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(PL.Engine, "b_fake_review", _fake_review, raising=False)
    d = tmp_path / "pipelines"
    d.mkdir()
    (d / "looptest.yaml").write_text(LOOP)
    monkeypatch.setattr(PL, "PIPELINES_DIR", d)
    return "looptest"


async def _run(runner, db, name, findings):
    rid = await runner.start(None, name, {"findings": findings}, {"max_usd": 5})
    for _ in range(300):
        run = db.get_run(rid)
        if run["status"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.1)
    import json
    out = next(s for s in db.list_steps(rid) if s["step_id"] == "work")
    return run, json.loads(out["output"]) if isinstance(out.get("output"), str) else out.get("output")


async def test_a_converging_loop_goes_past_max_rounds_until_done(loop_pipeline):
    db, bus, runner = make_runner()
    run, out = await _run(runner, db, loop_pipeline, "5,3,2,1,0,0")
    assert run["status"] == "done", run
    steps = {s["step_id"] for s in db.list_steps(run["id"])}
    assert "work.r5.aggregate" in steps and "work.r6.aggregate" not in steps  # stopped when done


async def test_no_extra_round_without_progress(loop_pipeline):
    db, bus, runner = make_runner()
    run, out = await _run(runner, db, loop_pipeline, "3,4,2,1,0,0")  # round 2 left more to fix
    steps = {s["step_id"] for s in db.list_steps(run["id"])}
    assert "work.r2.aggregate" in steps and "work.r3.aggregate" not in steps
