"""Cost controls and sandbox environments: model routing, context size, prepared images, install network."""
import asyncio

import pytest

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


async def test_install_goes_through_the_proxy_with_the_registry_allowlist(tmp_path, monkeypatch):
    from factory import egress, envcheck, sandbox
    from factory.projects import clean_settings
    (tmp_path / "requirements.txt").write_text("flask\n")
    st = {"sandbox_image": "python:3.12-slim", "install_command": "pip install -r requirements.txt",
          "sandbox_install_egress": "pkgs.example.com", "sandbox_egress": "fonts.example.org"}
    cfg = envcheck.cfg_for(clean_settings(st))
    allow = egress.install_hosts(cfg)
    assert {"pypi.org", "registry.npmjs.org", "crates.io", "proxy.golang.org", "repo.packagist.org",
            "github.com", "pkgs.example.com", "fonts.example.org"} <= set(allow)
    runs, held = [], []

    async def docker(*args, **kw):
        if args[0] == "run":
            runs.append(args)
            return 1, "ERROR: Could not install packages: Tunnel connection failed: 403 Forbidden"
        return (1, "") if args[:2] == ("image", "inspect") else (0, "")

    async def acquire(a):
        held.append(a)
        return "factory-egressnet-x", ["HTTPS_PROXY=http://egress:3128"]

    async def release(a):
        held.remove(a)

    async def denied(a, since=None):
        assert since
        return ["evil.example.net"]

    monkeypatch.setattr(sandbox, "_docker", docker)
    monkeypatch.setattr(egress, "acquire", acquire)
    monkeypatch.setattr(egress, "release", release)
    monkeypatch.setattr(egress, "denied", denied)
    monkeypatch.setattr(sandbox.procs, "docker_kill", lambda *a, **k: asyncio.sleep(0))
    lines = []
    _, err = await sandbox.prepared_image(tmp_path, cfg, lines.append)
    args = runs[0]
    assert args[args.index("--network") + 1] == "factory-egressnet-x"  # not bridge
    env = [args[i + 1] for i, a in enumerate(args) if a == "-e"]
    assert "HTTPS_PROXY=http://egress:3128" in env
    i = env.index("GIT_CONFIG_VALUE_0=git@pypi.org:") if "GIT_CONFIG_VALUE_0=git@pypi.org:" in env else None
    assert i is not None and "GIT_CONFIG_KEY_0=url.https://pypi.org/.insteadOf" in env
    assert any(e.startswith("GIT_CONFIG_VALUE_") and e.endswith("=git@github.com:") for e in env)
    assert "evil.example.net" in err and "sandbox_install_egress" in err
    assert any("evil.example.net" in ln for ln in lines) and held == []  # proxy released
    # a project that needs the whole network says so
    runs.clear()
    st2 = clean_settings({**st, "sandbox_install_network": "bridge"})
    await sandbox.prepared_image(tmp_path, envcheck.cfg_for(st2))
    assert runs[0][runs[0].index("--network") + 1] == "bridge"
    with pytest.raises(ValueError):
        clean_settings({"sandbox_install_network": "host"})
    with pytest.raises(ValueError):
        clean_settings({"sandbox_install_egress": "not a host"})


def test_sensitive_diffs_are_flagged_from_paths_and_added_code():
    from factory.workspace import sensitive_paths
    assert sensitive_paths(["src/auth/login.py", "docs/README.md", "web/src/UserSession.tsx", "app/payments.go"]) == \
        ["src/auth/login.py", "web/src/UserSession.tsx", "app/payments.go"]
    assert sensitive_paths(["docs/design.md", "src/signal.py", "src/tokenizer_test_data.txt"]) == []
    assert sensitive_paths(["a.py"], "+++ b/a.py\n+subprocess.run(cmd, shell=True)\n") == ["(code)"]
    assert sensitive_paths(["a.py"], "-os.system(x)\n+print(x)\n") == []  # removed lines do not count


def test_light_models_for_small_safe_work_and_the_strong_model_otherwise():
    p = load_pipeline("feature")
    plan, revised = _step(p["steps"], "plan"), _step(p["steps"], "plan_revised")
    spec, approve, sec = _step(p["steps"], "spec"), _step(p["steps"], "approve"), _step(p["steps"], "security_generic")
    light, strong = role_config("planner")["light"], role_config("planner")["model"]
    lim = {"light_models": True, "strong_review_lines": 300}
    assert _model_override(plan, {"inputs": {"xl": False}, "limits": lim}, "planner") == light
    assert _model_override(spec, {"inputs": {"xl": False}, "limits": lim}, "planner") == light
    assert _model_override(spec, {"inputs": {"xl": True}, "limits": lim}, "planner") is None  # XL: the role's model
    assert _model_override(plan, {"inputs": {"xl": False}, "limits": {**lim, "light_models": False}}, "planner") is None
    # a plan the light planner sized large is revised on the strong one, even without a critique
    tc = {"inputs": {"xl": False}, "a": {"plan": {"size": "large"}, "plan_critique": {"verdict": "approve"}}, "limits": lim}
    assert evaluate(revised["when"], tc)
    from factory.templating import render
    assert render(revised["role"], tc).strip() == "planner" and role_config("planner")["model"] == strong
    small = {"a": {"diff": {"stats": {"sensitive": [], "added": 40, "removed": 5}}}, "limits": lim}
    big = {"a": {"diff": {"stats": {"sensitive": [], "added": 400, "removed": 5}}}, "limits": lim}
    risky = {"a": {"diff": {"stats": {"sensitive": ["src/auth.py"], "added": 4, "removed": 0}}}, "limits": lim}
    for step, role in ((approve, "approver"), (sec, "reviewer_security")):
        assert _model_override(step, small, role) == role_config(role)["light"]
        assert _model_override(step, big, role) is None and _model_override(step, risky, role) is None
    assert "opus" not in role_config("interviewer")["model"]


def test_toolchain_pins_from_mise_and_devcontainer_and_in_the_image_digest(tmp_path):
    from factory import sandbox
    from factory.detect import _jsonc, detect
    assert _jsonc('{"u": "https://x//y", // note\n /* b */ "a": [1, 2,], "s": "a\\"b//c",}') == \
        {"u": "https://x//y", "a": [1, 2], "s": 'a"b//c'}
    (tmp_path / "package.json").write_text('{"name": "x", "scripts": {"test": "node --test"}}')
    (tmp_path / "mise.toml").write_text('[tools]\nnode = ["20", "18"]\npython = "3.11"\n')
    assert detect(tmp_path)["suggestions"]["sandbox_image"] == "node:20-bookworm"
    (tmp_path / "mise.toml").unlink()
    (tmp_path / ".devcontainer").mkdir()
    dc = tmp_path / ".devcontainer" / "devcontainer.json"
    dc.write_text('{\n  // dev container\n  "image": "mcr.microsoft.com/devcontainers/base:bookworm",\n'
                  '  "features": {"ghcr.io/devcontainers/features/node:1": {"version": "18"}},\n}')
    assert detect(tmp_path)["suggestions"]["sandbox_image"] == "node:18-bookworm"
    before = sandbox._dep_digest(tmp_path, "node:18-bookworm", "npm install")
    dc.write_text('{"features": {"ghcr.io/devcontainers/features/node:1": {"version": "22"}}}')
    assert sandbox._dep_digest(tmp_path, "node:18-bookworm", "npm install") != before  # a new pin: a new image
    for name in ("mise.toml", ".tool-versions", "rust-toolchain.toml"):
        assert sandbox.DEP_FILES.match(name)
