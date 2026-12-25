# Implementation Plan: {{ inputs.request.splitlines()[0] | trunc(120) }}

**Branch**: `{{ branch }}` | **Date**: {{ today }} | **Spec**: [spec.md](./spec.md)

Written by aiFactory run `{{ run_id }}` (planner, critique by another provider{% if a.plan_critique and a.plan_critique.verdict %}: {{ a.plan_critique.verdict }}{% endif %}).

## Summary

{{ a.plan.summary }}

## Technical Context

**Languages**: {{ (a.repomap.languages or {}) | tojson(None) }}
**Manifests**: {{ (a.repomap.manifests or []) | join(', ') or 'n/a' }}
**Size**: {{ a.plan.size }}

## Constitution Check

{% if a.speckit and a.speckit.constitution %}Checked against {{ '`.specify/memory/constitution.md`' if a.speckit.constitution_source == 'repo' else 'the constitution draft proposed with this change' }} by the plan critique; exceptions are listed under Risks.{% else %}No constitution in the repository.{% endif %}


## Acceptance Criteria

{% for c in a.plan.acceptance_criteria %}- {{ c }}
{% endfor %}

## Files

{% for t in a.plan.tasks %}{% for f in t.files or [] %}- `{{ f }}` ({{ t.id }})
{% endfor %}{% endfor %}

## Risks

{% for r in a.plan.risks or [] %}- {{ r }}
{% else %}- none recorded
{% endfor %}

## Out of Scope

{% for r in a.plan.out_of_scope or [] %}- {{ r }}
{% else %}- none recorded
{% endfor %}

{% if a.trace %}
## Traceability

{{ a.trace.summary }}
{% endif %}
