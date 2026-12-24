{% set _conns = inputs.connections or [] %}
{% if _conns %}
## External systems in scope
{% for c in _conns %}
### {{ connection(c).name or c }} (connection `{{ c }}`)
{% if knowledge.exists('integrations/' ~ c ~ '.md') %}
{{ knowledge.get('integrations/' ~ c ~ '.md') | trunc(25000) }}

Recorded, redacted responses for offline tests: `{{ kdir }}/integrations/{{ c }}/fixtures/` (one JSON file per call: method, path, status, response.body). Copy what the tests need into the repository; never call the real system from tests.
{% else %}
No integration guide yet for this system: rely on the plan's assumptions and mark them as unverified.
{% endif %}
{% endfor %}
Code that talks to these systems reads credentials from configuration or environment variables, never from source files.
{% endif %}
