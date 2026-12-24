Write the review report, in {{ inputs.language }}, for the change `{{ inputs.base }}...{{ inputs.head }}` of `{{ project.name }}`.

Diff stats: {{ a.diff.stats | tojson(None) }}{% if a.diff.empty %} (the diff is empty){% endif %}

## Gates
{{ a.gates.summary }}
{% for r in a.gates.results if not r.ok and not r.skipped %}
### {{ r.gate }} failed
```
{{ r.output | trunc(3000) }}
```
{% endfor %}

## Reviews
{% if a.sec_comment %}### security (security-audit diff review)
{{ a.sec_comment | trunc(12000) }}
{% endif %}
{% for name in ['security_generic', 'bugs', 'tests', 'style', 'ux'] %}{% if a[name] %}
### {{ name }}
{{ a[name] | tojson | trunc(12000) }}
{% endif %}{% endfor %}

Merge the reviews: drop duplicates and unsupported claims (say how many and why, in one line), keep a finding of high severity only with concrete evidence. Structure: verdict (approve / changes requested / blocked) with the reason; blocking findings; other findings by severity, each with file:line and fix; the tests to add; what was not reviewed.
