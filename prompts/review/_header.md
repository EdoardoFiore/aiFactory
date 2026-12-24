## Change under review
Request: {{ inputs.request or inputs.focus or 'review of an existing change' }}
{% if a.plan %}Acceptance criteria:
{% for c in a.plan.acceptance_criteria %}- {{ c }}
{% endfor %}{% endif %}
Diff stats: {{ a.diff.stats | tojson(None) }}

```diff
{{ a.diff.text | trunc(90000) }}
```

{% include 'shared/context.md' %}
