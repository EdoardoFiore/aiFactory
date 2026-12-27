"""Context compaction with a summary of the dropped steps (after OpenHands' summarizing condenser)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from factory import agent as A
from factory import tools as T
from factory.budget import BudgetExceeded
from factory.llm import LLMResult


def _history(n: int, size: int = 5000) -> list[dict]:
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(n):
        msgs.append({"role": "assistant", "content": f"step {i}",
                     "tool_calls": [{"id": f"c{i}", "type": "function",
                                     "function": {"name": "read_file", "arguments": f'{{"n": {i}}}'}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "name": "read_file", "content": f"out{i} " + "x" * size})
    return msgs


class _Bus:
    def __init__(self):
        self.events: list[tuple] = []

    def publish(self, run_id, kind, step, **kw):
        self.events.append((kind, step, kw))


class _LLM:
    def __init__(self, summary="S1", fail=None, agent_steps=0):
        self.summary, self.fail, self.agent_steps = summary, fail, agent_steps
        self.calls: list[tuple[str, list[dict]]] = []

    async def call(self, role, messages, **kw):
        self.calls.append((role, messages))
        if role == "summarizer":
            if self.fail:
                raise self.fail
            return LLMResult(text=self.summary)
        done = sum(1 for m in messages if m.get("role") == "tool") + 100 * ("## Progress so far" in str(messages))
        if len([c for c in self.calls if c[0] != "summarizer"]) <= self.agent_steps:
            n = len(self.calls)
            return LLMResult(text="", tool_calls=[{"id": f"t{n}", "name": "read_file",
                                                   "arguments": json.dumps({"path": "big.txt"})}])
        return LLMResult(text=f"final after {done}")


def _ctx(llm):
    return SimpleNamespace(llm=llm, bus=_Bus(), run_id="r1")


def test_a_summary_replaces_the_older_steps():
    msgs = _history(10)
    out = A._compact(msgs, 20_000, summary="Read core.py: compute() at line 12.")
    body = out[1]["content"]
    assert body.startswith("task\n\n" + A.PROGRESS)
    assert "Read core.py: compute() at line 12." in body
    assert "out9" in body and "out4" in body  # the 6 most recent outputs stay
    assert "out3" not in body and "step 3" not in body and A.ELIDED not in body
    # the next compaction keeps the task once: the old progress goes to the summarizer, not into the task
    again = A._compact(out + _history(10)[2:], 20_000, summary="S2")
    assert again[1]["content"].count(A.PROGRESS) == 1 and "S2" in again[1]["content"]
    assert "compute() at line 12" not in again[1]["content"]


async def test_the_summarizer_reads_what_the_compaction_drops():
    llm = _LLM()
    ctx = _ctx(llm)
    first = A._compact(_history(10), 20_000, summary="EARLIER")
    msgs = first + _history(10)[2:]
    assert await A._summarize(ctx, msgs, "build") == "S1"
    role, sent = llm.calls[0]
    user = sent[1]["content"]
    assert role == "summarizer" and "data" in sent[0]["content"]
    assert "## The agent's task\ntask" in user and "EARLIER" in user  # the previous summary is folded in
    log = user.split("## Work log to condense")[1]
    assert "out0" in log and "out3" in log and "out4" not in log  # only what the compaction will drop
    assert A.PROGRESS not in user.split("## Earlier summary")[0]


async def test_a_failed_summary_falls_back_to_eliding_and_a_budget_stop_is_raised():
    ctx = _ctx(_LLM(fail=RuntimeError("provider down")))
    assert await A._summarize(ctx, _history(10), "build") is None
    assert ctx.bus.events[0][0] == "warning" and "provider down" in ctx.bus.events[0][2]["message"]
    with pytest.raises(BudgetExceeded):
        await A._summarize(_ctx(_LLM(fail=BudgetExceeded("cap"))), _history(10), "build")
    assert await A._summarize(_ctx(_LLM()), _history(3), "build") is None  # nothing older than the kept steps


async def test_the_agent_loop_summarizes_before_it_condenses(tmp_path):
    (tmp_path / "big.txt").write_text("line\n" * 4000)
    tctx = T.ToolContext(ws=tmp_path)
    for summarize, expected in ((True, 1), (False, 0)):
        llm = _LLM(agent_steps=12)
        ctx = _ctx(llm)
        res = await A.run_agent(ctx, role="builder", system="sys", user="task", tctx=tctx, groups=["read"],
                                max_steps=20, step_id="build", soft_limit=40_000, summarize=summarize)
        assert res.startswith("final")
        assert sum(1 for r, _ in llm.calls if r == "summarizer") >= expected
        if not summarize:
            assert not any(r == "summarizer" for r, _ in llm.calls)
        logs = [e[2]["message"] for e in ctx.bus.events if e[0] == "log"]
        assert any(("with a summary" in m) == summarize for m in logs if m.startswith("context condensed"))
