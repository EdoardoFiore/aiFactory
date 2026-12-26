Review this small change before it is committed on its branch.

## Request
{{ inputs.request }}

## What the agent says it did
{{ a.work.summary }}
Tests: {{ a.work.tests_run or 'not reported' }}

## Gates
{{ a.gates.summary }}

{% include 'shared/ledger.md' %}

## Diff
```diff
{{ a.diff.text | trunc(60000) }}
```

Approve when the diff does what the request asks, nothing unrelated, no obvious bug, no secret or
credential, no new dependency the request did not ask for, and tests cover changed behaviour where
reasonable. Otherwise `changes` with the issues (file and line). Write a conventional commit message.
