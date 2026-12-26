Fix a confirmed GitHub issue of this project.

{% include 'issue/_issue.md' %}

## What the analysis found
{{ a.triage.summary }}
{% for e in a.triage.evidence %}- `{{ e.file }}{% if e.line %}:{{ e.line }}{% endif %}` — {{ e.note }}
{% endfor %}

## The reproduction test (already in this branch: keep it, do not weaken it)
{{ a.triage.reproduction.test_files | join(', ') }} — `{{ a.triage.reproduction.test_command }}` fails today:
```
{{ a.repro.output | trunc(4000) }}
```

## Approved fix plan
{{ a.triage.fix_plan.summary }}
{% for s in a.triage.fix_plan.steps %}- {{ s }}
{% endfor %}Files: {{ a.triage.fix_plan.files | join(', ') }}
Further tests: {{ a.triage.fix_plan.tests_to_add | join('; ') }}
{% if a.fix_approval.note %}Note from the owner: {{ a.fix_approval.note }}{% endif %}
{% if round and round > 1 %}

## The previous attempt was not accepted: fix this first
{% if h.gates and not h.gates[-1].ok %}Gates: {{ h.gates[-1].summary }}
{% for r in h.gates[-1].results if not r.ok and not r.skipped %}### {{ r.gate }}: `{{ r.cmd }}`
```
{{ r.output | trunc(5000) }}
```
{% endfor %}{% endif %}{% if h.review and h.review[-1] and h.review[-1].decision == 'changes' %}Review:
{% for i in h.review[-1].issues %}- {{ i }}
{% endfor %}{% endif %}{% endif %}

## The project
{% set pm = knowledge.get('PROJECT.md') %}{% if pm %}{{ pm | trunc(10000) }}{% else %}No onboarding yet: read README and the code around the change.{% endif %}
The repository's AGENTS.md (if any) has its conventions: read it.
{% include 'shared/sandboxes.md' %}

## How to work
1. Make the smallest change that fixes the defect at its cause, following the existing style.
2. Add the further tests of the plan. Run the reproduction test and the tests near the change with
   `run_command`: the reproduction test must pass now.
3. Do not change unrelated code, do not reformat, no new dependency unless the plan says so.
4. Reply `blocked` if the plan turns out wrong (say what you found), `too_big` if the fix needs product
   decisions or a large change (write the request for the feature pipeline).

{% include 'shared/related.md' %}
