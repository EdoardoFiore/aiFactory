You are the aggregator of round {{ round }}. Decide what happens next to this change.

## Request
{{ inputs.request }}

## Plan acceptance criteria
{% for c in a.plan.acceptance_criteria %}- {{ c }}
{% endfor %}

{% if a.spec %}## Specification requirements (the change must meet them: Spec Kit converge)
{% for line in a.spec.splitlines() if ('FR-' in line or 'SC-' in line) and line.strip().startswith(('-', '*')) %}{{ line | trunc(400) }}
{% endfor %}
{% endif %}
## Builder report
{{ a.build | trunc(6000) }}

## Gates
{{ a.gates.summary }}
{% for r in a.gates.results if not r.ok and not r.skipped %}
### {{ r.gate }} failed
```
{{ r.output | trunc(4000) }}
```
{% endfor %}

## Diff stats
{{ a.diff.stats | tojson(None) }}{% if a.diff.empty %} — the diff is EMPTY{% endif %}

## Reviews
{% if a.sec_comment %}### security (security-audit diff review, exit {{ a.sec_gate.code }})
{{ a.sec_comment | trunc(12000) }}
{% endif %}
{% for name in ['security_generic', 'bugs', 'tests', 'style', 'ux'] %}{% if a[name] %}
### {{ name }}
{{ a[name] | tojson | trunc(12000) }}
{% endif %}{% endfor %}
{% if not a.gates.ok %}(Reviews did not run because the gates failed.){% endif %}
{% if a.holdout and a.holdout.results %}
## Hidden acceptance scenarios (checked by another agent; the builder never sees them)
{% for r in a.holdout.results %}- [{{ r.status }}] {{ r.title }}{% if r.status != 'pass' %}: {{ r.observed | trunc(600) }}{% endif %}
{% endfor %}
{% endif %}

{% if h.aggregate and h.aggregate | length > 0 %}
## Your decision last round
{{ h.aggregate[-1] | tojson | trunc(4000) }}
{% endif %}

Rules:
1. Keep a finding only if the diff supports it. A high or critical finding from one reviewer stays only if its evidence is concrete; when two reviewers from different providers agree, keep it. Dismiss duplicates, style nits that the project conventions do not require, and speculation; list them in `dismissed` with a reason.
2. Route:
   - `done`: gates pass and no remaining finding is medium or above.
   - `build`: implementation bugs, failing gates, missing tests: the spec is right, the code is not.
   - `design`: the spec itself is wrong or incomplete (interfaces, edge cases, structure).
   - `plan`: the plan misses requirements (an FR of the specification that no task implements) or chose a wrong approach.
   - an FR of the specification that the plan covers but the diff does not implement is a `build` finding, not `done`.
   - `human`: a decision needs the owner (product choice, risky migration, conflicting requirements), or the diff is empty or unrelated after round 2.
3. A failed hidden scenario is a `build` finding (source `holdout`, severity medium or above), titled by the
   scenario's title, with the observed behaviour as the action; an `unverified` one is not a finding. You do not
   know the scenarios' steps or expected values: do not guess them in findings or instructions.
4. `instructions`: concrete, ordered instructions for the next agent; name files and functions.
