Final approval of this change before it is committed to the branch `{{ branch }}` (a human merges it later).

## Request
{{ inputs.request }}

## Plan
{{ a.plan | tojson | trunc(15000) }}

{% include 'shared/spec.md' %}

## Aggregator
{{ a.aggregate | tojson }}

## Gates
{{ a.gates.summary }}

## Diff
```diff
{{ a.diff.text | trunc(80000) }}
```

`approve` when the diff implements the request and meets the acceptance criteria (and the specification's FR/SC items in scope), the gates pass, and no open finding is medium or above. `escalate` when anything needs a human: unmet criteria, risky changes (auth, data migration, deletion, public API breaks), or doubt about the reviews. Write a conventional commit message, and a PR title and body (what, why, how tested, risks).
