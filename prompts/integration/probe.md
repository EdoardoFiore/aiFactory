Explore the connection `{{ inputs.connection }}` ({{ a.conn.name }}, {{ a.conn.kind }}, {{ a.conn.env }}) for this integration goal:

> {{ inputs.goal }}

Connection id: {{ inputs.connection }}
Round {{ round }} of {{ inputs.rounds }}.

## Plan
{{ a.plan.summary }}

Capabilities to prove:
{% for c in a.plan.capabilities %}- `{{ c.id }}`: {{ c.need }} — verify by: {{ c.how_to_verify }}
{% endfor %}
{% if round == 1 %}
First calls:
{% for p in a.plan.probes %}- {{ p.method }} {{ p.path }}{% if p.query %}?{{ p.query }}{% endif %} — {{ p.purpose }}{% if p.expect %} (expect: {{ p.expect }}){% endif %}
{% endfor %}
{% if a.plan.write_probes and inputs.allow_writes %}
Approved write probes (each still needs a human approval when you make it; do the cleanup right after):
{% for p in a.plan.write_probes %}- {{ p.method }} {{ p.path }} — {{ p.purpose }}; cleanup: {{ p.cleanup }}
{% endfor %}
{% endif %}
{% else %}
## What earlier rounds found
{% for r in h.probe if r %}
### Round {{ loop.index }}
{{ r.summary }}
{% for c in r.capabilities %}- `{{ c.id }}`: {{ c.status }} — {{ c.note }}
{% endfor %}
Open questions: {{ r.open_questions | join('; ') or 'none' }}
Suggested next calls: {{ r.next_probes | join('; ') or 'none' }}
{% endfor %}
Continue from there: close the open questions and move partial or untested capabilities to verified, or explain why they are blocked. Do not repeat calls whose answer you already have.
{% endif %}
{% if a.docs_research %}
## From the documentation (agent without access to the system)
{% for r in a.docs_research if r %}- **{{ r.question }}** ({{ r.confidence }}): {{ r.answer }}
{% endfor %}
{% endif %}
{% if a.conn.spec_text %}Use `api_spec` to look up operations and parameters in the loaded API description.{% endif %}

Check, where relevant to the goal: identity and permissions of the credentials, identifiers and their format, required and optional fields, dates/time zones/currencies/decimal separators, pagination and its stable ordering, filtering and field selection, change tracking (delta, modified-since, webhooks), error format for a missing resource and for a bad request, rate-limit headers.

Set `done` to true when every capability is verified, blocked for a reason you can state, or impossible to prove without writes that are not allowed.
