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


def test_compaction_limit_stays_under_a_long_prompt_price_tier(monkeypatch):
    from factory import config as C
    cfg = C.models_config()
    assert C.compact_chars("anthropic/claude-haiku-5-5", 250000) == 200000  # 80% of 100K tokens at 2.5 chars
    assert C.compact_chars("anthropic/claude-sonnet-5-6", 250000) == 250000  # no tier: the default
    assert C.compact_chars("gemini/gemini-3.1-pro-preview", 250000) == 250000  # tier at 200K: default is lower
    patched = {**cfg, "model_limits": {**cfg["model_limits"], "anthropic/claude-haiku-5-5": {"compact_chars": 123}}}
    monkeypatch.setattr(C, "models_config", lambda: patched)
    assert C.compact_chars("anthropic/claude-haiku-5-5", 250000) == 123  # explicit per model wins
    assert "compact_chars" not in C.model_limits("anthropic/claude-haiku-5-5")


def test_compaction_counts_tool_call_arguments_and_tool_definitions():
    from factory import agent as A
    big = "x" * 30000
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(4):  # the files the agent writes travel in the arguments, not in the content
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "write_file", "arguments": big}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "name": "write_file", "content": "ok"})
    assert sum(len(str(m.get("content") or "")) for m in msgs) < 100  # what the old count saw
    assert len(A._compact(msgs, 100_000)) == 2  # 120K of arguments: condensed
    small = msgs[:4]
    assert A._compact(small, 40_000) == small
    assert len(A._compact(small, 40_000, overhead=20_000)) == 2  # tool definitions are sent every time too
    assert A._size({"role": "assistant", "content": "", "thinking_blocks": [{"thinking": "t" * 50}]}) == 50


async def test_warm_session_replaces_its_container_when_the_dependencies_change(tmp_path, monkeypatch):
    from factory import sandbox
    (tmp_path / "requirements.txt").write_text("flask\n")
    cfg = {"mode": "docker", "image": "python:3.12-slim", "install": "pip install -r requirements.txt"}
    started, built, execs = [], [], []
    broken = {"on": False}

    async def prepared(cwd, c, on_line=None, announce_ready=True):
        tag = sandbox.prep_tag(cwd, c)
        if broken["on"]:
            return c["image"], "install command failed (exit 1):\nNo matching distribution for nosuchpkg"
        built.append(tag)
        return tag, None

    async def start(self, on_line):
        image, _ = await prepared(self.cwd, self.cfg)
        self.name, self.image = f"c{len(started)}", image
        started.append(image)

    async def close(self):
        self.name = self.image = None

    class Proc:
        returncode = 0

    async def spawn(*args, **kw):
        execs.append(args[args.index("exec") + 3])  # the container the command ran in
        return Proc()

    async def stream(proc, timeout, on_line, name):
        return b"ok", False

    monkeypatch.setattr(sandbox, "docker_available", lambda: True)
    monkeypatch.setattr(sandbox, "prepared_image", prepared)
    monkeypatch.setattr(sandbox.Session, "_start", start)
    monkeypatch.setattr(sandbox.Session, "close", close)
    monkeypatch.setattr(sandbox.procs, "spawn", spawn)
    monkeypatch.setattr(sandbox, "_stream", stream)
    s = sandbox.Session(tmp_path, cfg)
    assert (await s.run("pytest"))["code"] == 0
    assert (await s.run("pytest"))["code"] == 0
    assert len(started) == 1 and execs == ["c0", "c0"]  # same files: the same container
    (tmp_path / "requirements.txt").write_text("flask\nrequests\n")  # the agent adds a dependency
    assert (await s.run("pytest"))["code"] == 0
    assert len(started) == 2 and started[0] != started[1] and execs[-1] == "c1"
    (tmp_path / "requirements.txt").write_text("flask\nrequests\nnosuchpkg\n")
    broken["on"] = True
    for _ in range(2):  # a dependency that does not install: a command error, asked once, container kept
        r = await s.run("pytest")
        assert r["code"] == 1 and "nosuchpkg" in r["output"] and "env_error" not in r
    assert len(started) == 2 and s.name == "c1" and execs[-1] == "c1"
