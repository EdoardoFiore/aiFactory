"""Work is never kept half done: cut replies, oversized prompts and truncated input are handled loudly."""
import pytest

from factory import config as C
from factory import mock
from factory.budget import RunBudget
from factory.db import DB
from factory.detect_ai import _Ctx
from factory.llm import LLM, OutputTruncated


class _Bus:
    def __init__(self):
        self.events = []

    def publish(self, run_id, kind, step_id, **data):
        self.events.append((kind, step_id, data))


def _llm():
    bus = _Bus()
    limits = {"max_usd": 5, "max_llm_calls": 20, "max_wall_minutes": 5, "warn_ratio": 1.0, "pause_on_warn": False}
    ctx = _Ctx(run_id="t-complete", project_id=None, limits=limits, db=DB(C.DATA_DIR / "factory.db"), bus=bus)
    ctx.budget = RunBudget(ctx.run_id, None, limits, ctx.db, bus)
    return LLM(ctx), bus


async def test_cut_reply_is_retried_with_a_larger_cap(monkeypatch):
    caps = []

    async def respond(role, messages, tools, schema, **kw):
        caps.append(len(caps))
        cut = len(caps) == 1
        return {"text": "half" if cut else "whole", "tool_calls": [], "tokens_in": 10, "tokens_out": 5,
                "finish": "length" if cut else "stop"}
    monkeypatch.setattr(mock, "respond", respond)
    llm, bus = _llm()
    res = await llm.call("summarizer", [{"role": "user", "content": "x"}], max_tokens=1000)
    assert res.text == "whole" and len(caps) == 2
    assert any("retrying with 2000" in e[2].get("message", "") for e in bus.events if e[0] == "warning")


async def test_reply_cut_at_the_model_maximum_fails(monkeypatch):
    async def respond(role, messages, tools, schema, **kw):
        return {"text": "half", "tool_calls": [], "tokens_in": 10, "tokens_out": 5, "finish": "length"}
    monkeypatch.setattr(mock, "respond", respond)
    llm, _ = _llm()
    top = C.model_limits("anthropic/claude-haiku-5-5")["output"]
    with pytest.raises(OutputTruncated):
        await llm.call("summarizer", [{"role": "user", "content": "x"}], max_tokens=top // 2)


def test_prompt_cuts_are_reported():
    from factory.pipeline import user_prompt

    class Ctx:
        run_id = "t"
        bus = _Bus()
    step = {"prompt_text": "{{ big | trunc(10) }} {{ small | trunc(100) }}", "context_tokens": 3}  # no room
    text = user_prompt(step, {"big": "x" * 50, "small": "ok"}, Ctx, "s1")
    assert "40 chars truncated" in text
    (kind, sid, data), = Ctx.bus.events
    assert kind == "warning" and sid == "s1" and "40 characters not sent" in data["message"]


def test_unfence_only_unwraps_a_whole_document():
    from factory.templating import f_unfence
    assert f_unfence("```markdown\n# T\n\ntext\n```\n") == "# T\n\ntext"
    doc = "# T\n\n```sh\nmake\n```\n"
    assert f_unfence(doc) == doc
    two = "```\na\n```\nmiddle\n```\nb\n```"
    assert f_unfence(two) == two


def test_large_folders_are_split_for_reading():
    from factory.repomap import _modules
    files = [(f"svc/crates/a/src/f{i}.rs", 30_000) for i in range(20)] + \
            [(f"web/views/v{i}.js", 100_000) for i in range(6)] + [("lib/x.py", 10)]
    mods = _modules(files, max_bytes=250_000)
    assert all(m["bytes"] <= 250_000 for m in mods)
    paths = [m["path"] for m in mods]
    assert "svc/crates/a/src [1/3]" in paths and "web/views [3/3]" in paths and "lib" in paths
    assert sorted(f for m in mods for f in m["files"]) == sorted(f for f, _ in files)  # nothing dropped


def _sys(step, limits):
    from types import SimpleNamespace

    from factory.pipeline import build_system
    ctx = SimpleNamespace(limits=limits, knowledge=SimpleNamespace(brief=lambda r: ""),
                          skills=SimpleNamespace(get=lambda s: None, prompt_block=lambda s: ""))
    return build_system(ctx, {"no_brief": True, **step}, {}, None)[0]


def test_output_style_is_terse_unless_the_step_or_run_says_otherwise():
    assert "Output style: terse" in _sys({}, {})                                   # default
    assert "Output style: concise" in _sys({"style": "concise"}, {"output_style": "terse"})  # documents
    assert "Output style" not in _sys({}, {"output_style": "full"})
    assert "Output style: concise" in _sys({}, {"output_style": "concise"})


def test_documents_for_people_are_marked_concise():
    from factory.pipeline import load_pipeline

    def styles(name):
        out = {}
        def walk(steps):
            for s in steps:
                out[s["id"]] = s.get("style")
                walk(s.get("steps", []))
                if isinstance(s.get("step"), dict):
                    walk([s["step"]])
        walk(load_pipeline(name)["steps"])
        return out
    assert styles("onboarding")["threat_model"] == "concise"
    assert styles("code-review")["report"] == "concise"
    assert styles("research")["draft"] == "concise"
    assert styles("onboarding")["project_md"] is None   # read by agents: run default (terse)


async def test_run_rejects_unknown_output_style():
    from tests.test_pipelines import make_runner
    _, _, runner = make_runner()
    with pytest.raises(ValueError, match="output_style"):
        await runner.start(None, "research", {"topic": "x"}, {"output_style": "poetic"})


async def test_search_accepts_look_around_and_hides_host_paths(tmp_path):
    from factory import tools as T
    (tmp_path / "v.js").write_text("a = `${escapeHtml(x)}`\nb = `${name}`\n")
    ctx = T.ToolContext(ws=tmp_path)
    out = await T.t_search(ctx, r"\$\{(?!escapeHtml)")
    assert "v.js:2:" in out and "v.js:1:" not in out
    with pytest.raises(T.ToolError) as e:
        await T.t_search(ctx, "x", path="missing")
    assert str(tmp_path) not in str(e.value)


def _scripted(monkeypatch, replies):
    """mock provider answering with the given texts in order; records the model of each call"""
    calls = []

    async def respond(role, messages, tools, schema, **kw):
        calls.append(role)
        return {"text": replies[len(calls) - 1], "tool_calls": [], "tokens_in": 10, "tokens_out": 5}
    monkeypatch.setattr(mock, "respond", respond)
    return calls


SCHEMA = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}


async def test_invalid_reply_is_fixed_once_by_a_stronger_model(monkeypatch):
    calls = _scripted(monkeypatch, ["not json", '{"y": 1}', '{"x": 3}'])
    llm, bus = _llm()
    obj, res = await llm.call_json("summarizer", [{"role": "user", "content": "give x"}], SCHEMA)
    assert obj == {"x": 3} and len(calls) == 3
    starts = [e[2]["model"] for e in bus.events if e[0] == "llm_start"]
    assert starts == ["anthropic/claude-haiku-5-5"] * 2 + ["anthropic/claude-sonnet-5-6"]
    assert any("asking anthropic/claude-sonnet-5-6 once" in e[2].get("message", "") for e in bus.events)


async def test_repair_is_not_retried_further(monkeypatch):
    calls = _scripted(monkeypatch, ["bad", "bad", "still bad", "never asked"])
    llm, _ = _llm()
    with pytest.raises(ValueError, match="not retried further"):
        await llm.call_json("summarizer", [{"role": "user", "content": "give x"}], SCHEMA)
    assert len(calls) == 3                              # cheap twice, stronger once, then stop


async def test_strongest_model_is_not_escalated(monkeypatch):
    calls = _scripted(monkeypatch, ["bad", "bad", "x"])
    llm, _ = _llm()
    with pytest.raises(ValueError, match="no stronger model"):
        await llm.call_json("planner", [{"role": "user", "content": "give x"}], SCHEMA)  # Opus
    assert len(calls) == 2


def test_shared_context_is_one_cached_block_for_anthropic_only():
    from factory.llm import _flatten, compute_cost
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": [{"type": "text", "text": "EVIDENCE", "cache_control": {"type": "ephemeral"}},
                                         {"type": "text", "text": "task"}]}]
    flat = _flatten(msgs)
    assert flat[1]["content"] == "EVIDENCE\n\ntask" and msgs[1]["content"][0]["cache_control"]
    # cache writes cost 25% more on Anthropic; reads the cached price
    base, _ = compute_cost("anthropic/claude-sonnet-5-6", 1_000_000, 0, 0)
    written, _ = compute_cost("anthropic/claude-sonnet-5-6", 1_000_000, 0, 0, created=1_000_000)
    read, _ = compute_cost("anthropic/claude-sonnet-5-6", 1_000_000, 0, 1_000_000)
    assert round(base, 2) == 2.0 and round(written, 2) == 2.5 and round(read, 2) == 0.1


async def test_onboarding_steps_share_the_same_evidence_prefix(sample_repo, monkeypatch):
    from tests.test_pipelines import run_pipeline
    seen = {}
    orig = mock.respond

    async def respond(role, messages, tools, schema, **kw):
        user = next((m["content"] for m in messages if m["role"] == "user"), "")
        if role in ("synthesizer", "cross_checker") and not tools and user.startswith("# Evidence about"):
            seen.setdefault(role, []).append((messages[0]["content"], user.split("\n\n", 1)[0]))
        if role == "cross_checker":  # force the revision step
            return {"text": '{"verdict": "revise", "issues": [{"issue": "i", "why": "w", "suggestion": "s"}]}',
                    "tool_calls": [], "tokens_in": 10, "tokens_out": 5}
        return await orig(role, messages, tools, schema)
    monkeypatch.setattr(mock, "respond", respond)
    _, _, run = await run_pipeline("onboarding", sample_repo, {})
    assert run["status"] == "done", run["error"]
    syn = seen["synthesizer"]
    assert len(syn) == 2 and syn[0][0] == syn[1][0]   # project_md and revision: same system prompt
    assert len(seen["cross_checker"]) == 1


def test_read_coverage_is_measured_from_tool_calls(tmp_path):
    from factory import tools as T
    from factory.pipeline import read_coverage
    (tmp_path / "big.sh").write_text("#!/bin/bash\n" + "echo x\n" * 999)
    (tmp_path / "small.py").write_text("a = 1\n")
    reads = {}
    ctx = T.ToolContext(ws=tmp_path, on_read=lambda p, a, b, n: reads.setdefault(p, [n, set()])[1].update(range(a, b + 1)))
    T.t_read_file(ctx, "big.sh", max_lines=60)
    T.t_read_file(ctx, "small.py")
    cov = read_coverage(["big.sh", "small.py", "other.py"], reads)
    assert cov == {"full": ["small.py"], "partial": {"big.sh": 0.06}, "unread": ["other.py"]}


async def test_skimmed_key_files_are_read_in_full(sample_repo):
    from tests.test_pipelines import run_pipeline
    from factory.config import DATA_DIR
    (sample_repo / "install").write_text("#!/bin/sh\n" + "".join(f"echo 'install step {i:05d} of the setup'\n" for i in range(3000)))
    import subprocess
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "installer"], cwd=sample_repo, check=True)
    db, rid, run = await run_pipeline("onboarding", sample_repo, {})
    assert run["status"] == "done", run["error"]
    import json
    gaps = json.loads((DATA_DIR / "runs" / rid / "artifacts" / "gaps.json").read_text())
    mine = [g for g in gaps if g["path"] == "install"]
    assert len(mine) >= 2 and mine[0]["start"] == 1 and mine[-1]["end"] == 3001    # the whole file, in chunks
    assert [g["start"] for g in mine[1:]] == [g["end"] + 1 for g in mine[:-1]]       # no line skipped
    assert all(len(g["text"]) <= 60000 + 200 for g in mine)
    steps = {s["step_id"]: s["status"] for s in db.list_steps(rid)}
    assert any(k.startswith("deep_reads[") and v == "done" for k, v in steps.items())


def test_prompt_budget_lifts_cuts_when_there_is_room():
    from factory.templating import budgeted, fit, render, track_cuts
    tpl = "A: {{ a | trunc(10) }}\nB: {{ b | trunc(10) }}\nC: {{ c | trunc(100) }}"
    vals = {"a": "x" * 50, "b": "y" * 15, "c": "short"}
    with track_cuts() as cuts:
        with budgeted() as held:
            text = render(tpl, vals)
        out, extra = fit(text, held, 10_000)
    assert "x" * 50 in out and "y" * 15 in out and not cuts and extra == 45
    with track_cuts() as cuts:  # a tight budget: the limits still hold, the room left goes by limit share
        with budgeted() as held:
            text = render(tpl, vals)
        out, extra = fit(text, held, len("A: \nB: \nC: short") + 30)
    assert out.count("x") >= 10 and out.count("y") >= 10 and len(cuts) >= 1
    with track_cuts() as cuts:  # no room at all: exactly the old limits
        with budgeted() as held:
            text = render(tpl, vals)
        out, extra = fit(text, held, 0)
    assert extra == 0 and [c[0] for c in cuts] == [10, 10]
    assert render(tpl, vals).count("x") == 10  # outside a budgeted render nothing changes


def test_a_hard_budget_shrinks_inputs_below_their_limits():
    from factory.templating import _SHRINK_MIN, budgeted, fit, render, track_cuts
    tpl = "A: {{ a | trunc(30000) }}\nB: {{ b | trunc(8000) }}\nC: {{ c | trunc(100) }}"
    vals = {"a": "x" * 40000, "b": "y" * 6000, "c": "short"}
    with budgeted() as held:
        text = render(tpl, vals)
    soft, _ = fit(text, held, 20000)
    assert soft.count("x") == 30000 and soft.count("y") == 6000  # limits are floors without `hard`
    with track_cuts() as cuts:
        with budgeted() as held:
            text = render(tpl, vals)
        out, extra = fit(text, held, 20000, hard=True)
    assert len(out) <= 20000 + 200 and extra < 0 and cuts
    assert out.count("x") > out.count("y") >= _SHRINK_MIN  # in proportion, never below the floor
    with budgeted() as held:
        text = render(tpl, vals)
    assert fit(text, held, 10**6, hard=True)[0].count("x") == 40000  # room enough: nothing taken
