Write the integration guide for `{{ a.conn.name }}` (connection `{{ inputs.connection }}`). Future agents will build the integration from this document and from the recorded calls, without calling the system themselves, so it must be exact and complete.

## Goal
{{ inputs.goal }}

## Plan
{{ a.plan | tojson }}

## Exploration rounds
{% for r in h.probe if r %}
### Round {{ loop.index }}
{{ r | tojson }}
{% endfor %}

{% if a.docs_research %}## Documentation research
{% for r in a.docs_research if r %}- **{{ r.question }}** ({{ r.confidence }}): {{ r.answer }} {% for s in r.sources[:3] %}{% if s.url %}<{{ s.url }}> {% endif %}{% endfor %}
{% endfor %}{% endif %}

## Recorded calls (redacted; `sample` is the start of the body)
{{ a.calls | tojson | trunc(60000) }}

## Format
Markdown, these sections in this order:
1. **Summary** — what the system is, API version, what works for the goal and what does not.
2. **Connection and authentication** — base URL, auth type, scopes/permissions that turned out necessary, token lifetime, identity of the credentials. No secret values.
3. **Capabilities** — table: capability · status (verified / partial / blocked / untested) · endpoint(s) · evidence (call numbers).
4. **Endpoints** — per endpoint: method and path, parameters actually used, response shape (fields with types and examples from the calls, with personal data already redacted), identifiers.
5. **Data rules** — formats, time zones, currencies, enumerations, nullability, field-name quirks.
6. **Pagination, filtering, change tracking.**
7. **Errors and limits** — observed error bodies and status codes, rate-limit headers, retry rules.
8. **Writes** — what was tried, side effects, cleanup; or "not tested".
9. **Gotchas** — differences between documentation and reality.
10. **Open points** — what is unverified and how to verify it.
11. **Client design advice** — retries, idempotency, mapping to the project's model, testing with the fixtures in `{{ kdir }}/integrations/{{ inputs.connection }}/fixtures/` (one JSON file per recorded call).

Every claim about the system's behaviour cites the call number(s), e.g. (call #4). Mark anything taken only from documentation as "(docs)".
