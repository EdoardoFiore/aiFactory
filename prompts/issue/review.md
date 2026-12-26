Review a fix for a GitHub issue before it is committed on its branch.

{% include 'issue/_issue.md' %}

## Analysis and plan
{{ a.triage.summary }}
Plan: {{ a.triage.fix_plan.summary }}
Reproduction test: {{ a.triage.reproduction.test_files | join(', ') }} (it failed before the fix)

## What the agent says it did
{{ a.fix.summary }}
Tests: {{ a.fix.tests_run or 'not reported' }}

## Gates
{{ a.gates.summary }}

## Diff
```diff
{{ a.diff.text | trunc(60000) }}
```

Approve when the diff fixes the defect at its cause (not only the symptom the test checks), the
reproduction test is kept and not weakened, new tests cover the edge cases near the defect, nothing
unrelated changed, no secret or credential, and no new dependency the plan did not ask for.
Otherwise `changes` with the issues (file and line). Write a conventional commit message that
references the issue (`fix: … (#{{ a.issue.number }})`).
