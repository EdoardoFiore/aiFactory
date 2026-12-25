"""Thinking blocks of Anthropic models (5.6: required back in a tool loop, bound to the history before them)."""
from types import SimpleNamespace

from factory import agent as A
from factory.assistant import Assistant
from factory.llm import LLMResult, _flatten, _thinking_of


def test_blocks_travel_with_the_assistant_message_and_only_to_anthropic():
    blocks = [{"type": "thinking", "thinking": "", "signature": "sig1"}]
    r = LLMResult("ok", [{"id": "t1", "name": "read", "arguments": "{}"}], "anthropic/claude-sonnet-5-6",
                  thinking_blocks=blocks)
    assert r.message["thinking_blocks"] == blocks
    assert "thinking_blocks" not in LLMResult("ok").message
    assert "thinking_blocks" not in _flatten([r.message])[0]  # other providers never get them
    msg = SimpleNamespace(thinking_blocks=[{"type": "redacted_thinking", "data": "x", "extra": None}])
    assert _thinking_of(msg) == [{"type": "redacted_thinking", "data": "x"}]  # redacted ones are kept too


def test_compaction_restarts_instead_of_editing_the_history():
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(10):
        msgs.append({"role": "assistant", "content": f"step {i}", "thinking_blocks": [{"type": "thinking", "signature": f"s{i}"}],
                     "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "read", "arguments": f'{{"n": {i}}}'}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "name": "read", "content": f"out{i} " + "x" * 5000})
    before = [dict(m) for m in msgs]
    out = A._compact(msgs, 20_000)
    assert msgs == before  # nothing edited in place
    assert [m["role"] for m in out] == ["system", "user"] and out[0] == msgs[0]
    body = out[1]["content"]
    assert body.startswith("task") and "out9" in body and "out0" not in body and A.ELIDED in body
    assert 'read({"n": 0})' in body and "thinking" not in str(out)
    assert A._compact(msgs[:4], 10**9) == msgs[:4]


def test_assistant_sends_back_only_the_current_turns_blocks():
    b = [{"type": "thinking", "signature": "s"}]
    msgs = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "a", "thinking_blocks": b},
            {"role": "user", "content": "second"},
            {"role": "assistant", "content": "", "thinking_blocks": b, "tool_calls": [{"id": "1"}]},
            {"role": "tool", "tool_call_id": "1", "content": "r"}]
    h = Assistant._history(None, msgs, 0, 2)  # type: ignore[arg-type]
    assert "thinking_blocks" not in h[1] and h[3]["thinking_blocks"] == b
    assert Assistant._window(msgs) == 0
