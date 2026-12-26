Review this fix for a failing CI check before it is committed.

## The failure
{% if a.failure.found %}Workflow «{{ a.failure.run.workflow }}»: {% for j in a.failure.failed_jobs %}{{ j.job }} ({{ j.steps | join(', ') }}); {% endfor %}{% else %}{{ inputs.request }}{% endif %}

## What the agent says
Cause: {{ a.work.cause }}
{{ a.work.summary }}
Tests: {{ a.work.tests_run or 'not reported' }}

## Gates
{{ a.gates.summary }}

## Diff
```diff
{{ a.diff.text | trunc(60000) }}
```

Approve when the diff fixes the cause, nothing unrelated, no test removed or skipped, no check loosened
and no workflow edited just to hide the failure, no secret. Otherwise `changes` with the issues (file and
line). Write a conventional commit message.
