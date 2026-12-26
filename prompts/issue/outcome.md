Write the outcome of the work on a GitHub issue: the pull request text when it was fixed, and a comment
for the issue in every case. Write the comment in the issue's language, polite and factual: what was
checked, the verdict, the evidence (files, the test), and what happens next. Never promise dates. Use
`decision: approve` only when the fix is complete (see below), otherwise `escalate`.

{% include 'issue/_issue.md' %}

## Verdict
{{ a.triage.verdict }} ({{ a.triage.confidence or 'n/a' }}): {{ a.triage.summary }}
{% for e in a.triage.evidence %}- `{{ e.file }}{% if e.line %}:{{ e.line }}{% endif %}` — {{ e.note }}
{% endfor %}
Reproduction test: {% if a.repro %}{{ a.triage.reproduction.test_files | join(', ') }}, exit {{ a.repro.code }} before the fix{% if a.check.reproduced %} (reproduced){% elif a.check.passed_before %} (it passes: not reproduced){% else %} (could not run){% endif %}{% else %}none{% endif %}
{% if a.triage.questions %}Questions for the author: {{ a.triage.questions | join('; ') }}{% endif %}
{% if a.triage.feature_request %}Feature request drafted: {{ a.triage.feature_request | trunc(1500) }}{% endif %}

## Fix
{% if a.fix %}Agent: {{ a.fix.status }} — {{ a.fix.summary }}
Gates: {{ a.gates.summary if a.gates else 'not run' }}; review: {{ a.review.decision or 'n/a' }}
Reproduction test after the fix: {% if a.repro_after %}exit {{ a.repro_after.code }}{% else %}not run{% endif %}
Complete: {{ 'yes' if (a.repro_after and a.repro_after.ok and a.review.decision == 'approve' and a.gates.ok) else 'no' }}
{% else %}No fix attempted{% if a.fix_approval and a.fix_approval.decision != 'approve' %} (the owner did not approve it){% endif %}.{% endif %}

{% if a.fix %}{% set ledger_checks = {'repro_after': a.repro_after} %}{% include 'shared/ledger.md' %}
{% else %}No fix: give `requirements` as an empty list.{% endif %}

For a complete fix: `pr_title` short; `pr_body` with what was wrong, the fix, the tests, and the line
`Fixes #{{ a.issue.number }}`; `commit_message` conventional, referencing #{{ a.issue.number }}.
The comment for a fix says a pull request is ready for review (its link is added when it is opened).
