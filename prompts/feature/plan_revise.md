Revise the plan for this request.

## Request
{{ inputs.request }}

## Current plan
{{ a.plan | tojson }}

{% if a.plan_critique and a.plan_critique.issues %}
## Critique from a second model
{{ a.plan_critique.issues | tojson }}
{% endif %}
{% if a.aggregate and a.aggregate.route == 'plan' %}
## Why the build loop sent the work back to planning
{{ a.aggregate.reason }}

{{ a.aggregate.instructions }}

Findings: {{ a.aggregate.findings | tojson }}
{% endif %}

{% include 'shared/web_research.md' %}

{% include 'shared/spec.md' %}

{% include 'shared/context.md' %}

Accept the points that are right, reject the others (keep your reasons in mind), and return the full revised plan.
