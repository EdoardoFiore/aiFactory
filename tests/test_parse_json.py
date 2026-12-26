"""Model replies to JSON: code fences inside the JSON's strings are content, not the reply."""
import json

import pytest

from factory.llm import parse_json

BRIEFS = {"briefs": [{"role": "builder", "content": "Run the tests:\n```bash\nnpm test\n```\nThen `npm run lint`."},
                     {"role": "planner", "content": "```ts\nexport const x = 1\n```"}],
          "agents_md": "# Agents\n```sh\nmake check\n```"}


@pytest.mark.parametrize("reply", [
    json.dumps(BRIEFS),                                    # bare, with fences in its strings (the onboarding failure)
    "```json\n" + json.dumps(BRIEFS) + "\n```",            # wrapped in one fence
    "```\n" + json.dumps(BRIEFS, indent=2) + "\n```",
    "Here are the briefs:\n\n" + json.dumps(BRIEFS) + "\n\nDone.",
    "Note: use {placeholders} below.\n```json\n" + json.dumps(BRIEFS) + "\n```",
])
def test_reply_with_code_blocks_inside_strings(reply):
    assert parse_json(reply) == BRIEFS


def test_plain_values_and_errors():
    assert parse_json('[1, 2]') == [1, 2]
    assert parse_json('{"a": 1}') == {"a": 1}
    with pytest.raises(ValueError):
        parse_json("no json here at all")
    with pytest.raises(ValueError):                       # a cut reply is an error, not half a result
        parse_json('{"briefs": [{"role": "builder", "content": "```bash')
