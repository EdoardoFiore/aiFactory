Plan the exploration of a third-party system before an integration is written.

## Goal of the integration
{{ inputs.goal }}

## Connection
- id: `{{ a.conn.id }}` · {{ a.conn.name }} · kind {{ a.conn.kind }} · environment **{{ a.conn.env }}**
- base URL: {{ a.conn.base_url }}
- auth: {{ a.conn.auth.type }}
- writes: {% if a.conn.allow_writes and a.conn.env == 'sandbox' and inputs.allow_writes %}allowed on this sandbox, one human approval per call{% else %}not allowed in this run (read-only){% endif %}
{% if a.conn.docs_url %}- documentation: {{ a.conn.docs_url }}{% endif %}
{% if a.conn.notes %}- notes from the user: {{ a.conn.notes }}{% endif %}

{% if a.conn.spec_text %}## API description (loaded by the user)
{{ a.conn.spec_text | trunc(30000) }}
{% else %}No API description is loaded: the prober will discover endpoints from documentation and responses (OData services publish `$metadata`; many REST APIs publish `/openapi.json` or `/swagger.json`).
{% endif %}
{% if project %}
## The project that will use the integration
{% include 'shared/context.md' %}
{% endif %}

## What to produce
1. `capabilities`: what the integration needs from the system (read customers, create an order, receive changes…), each with how a call would prove it works.
2. `probes`: the first read calls to make (method, path relative to the base URL, query, purpose, expected result). Start from cheap calls that prove authentication and identity (e.g. the current user, the service root, one small page).
3. `write_probes`: only if a capability can be proven only by writing; each with its cleanup. Leave empty when writes are not allowed.
4. `web_questions`: up to 5 self-contained questions for an agent that searches the official documentation and known issues and **cannot see this project or the connection**. Do not put internal hostnames, tenant ids, customer names or code in them.
5. `risks`: data protection, throttling, side effects, permissions that look too broad.
