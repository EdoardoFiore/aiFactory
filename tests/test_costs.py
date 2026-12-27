"""Cost controls: model escalation, context compaction size, prepared images and network of the install."""
from factory.config import role_config
from factory.pipeline import _model_override, load_pipeline
from factory.templating import evaluate, render_file


def _step(steps, sid):
    for s in steps:
        if s.get("id") == sid:
            return s
        found = _step(s.get("steps") or [], sid)
        if found:
            return found
    return None


def test_builder_escalation_stops_at_the_middle_model_and_a_diagnosis_comes_after():
    p = load_pipeline("feature")
    build, diagnose = _step(p["steps"], "build"), _step(p["steps"], "diagnose")
    ladder = role_config("builder")["escalate"]
    assert len(ladder) == 1 and "opus" not in ladder[0]
    models = {}
    for rnd in range(1, 6):
        tc = {"round": rnd, "a": {"aggregate": {"route": "build"}}}
        models[rnd] = _model_override(build, tc, "builder")
        assert bool(evaluate(diagnose["when"], tc)) == (rnd >= 3)
    assert models[1] is None and models[2] == ladder[0] and models[5] == ladder[0]
    assert not evaluate(diagnose["when"], {"round": 3, "a": {"aggregate": {"route": "design"}}})
    assert diagnose["type"] == "llm" and "tools" not in diagnose  # one call, no tool loop
    assert "diagnose" in _step(p["steps"], "build_loop")["reset_each_round"]


def test_diagnosis_prompt_shows_every_round_and_reaches_the_builder():
    ag = [{"route": "build", "reason": f"r{i}", "findings": [{"severity": "high", "title": f"bug{i}", "file": "a.py",
                                                              "action": "fix"}]} for i in (1, 2)]
    tc = {"round": 3, "inputs": {"request": "req"}, "a": {"design": "SPEC", "aggregate": ag[-1]},
          "h": {"aggregate": ag, "diff": [{"text": "+new line"}], "build": ["report"],
                "gates": [{"ok": False, "summary": "test failed", "results": []}]}}
    text = render_file("feature/diagnose.md", tc)
    assert "bug1" in text and "bug2" in text and "+new line" in text and "test failed" in text
    tc["a"]["diagnose"] = "ROOT CAUSE: x"
    assert "ROOT CAUSE: x" in render_file("feature/build.md", tc)
