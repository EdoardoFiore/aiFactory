Write the feature specification in the Spec Kit format (`spec.md`), for the repository
`{{ project.name }}`. It says **what** and **why**, for the owner and for the planner: no technology,
no file names, no code.

## Request
{{ inputs.request }}

{% if a.speckit and a.speckit.spec %}
## Existing spec ({{ a.speckit.dir }}): update it, keep what still holds
{{ a.speckit.spec | trunc(30000) }}
{% endif %}

## Interview with the owner
{% if a.clarify and a.clarify.qa %}{{ a.clarify.summary }}

{% for x in a.clarify.qa %}- Q: {{ x.question }} → A: {{ x.answer | tojson(None) }}{% if x.delegated %} (delegated: an assumption){% endif %}
{% endfor %}
{% if a.clarify.open %}Still open after the interview: {% for c in a.clarify.open %}{{ c.area }}{% if c.note %} ({{ c.note }}){% endif %}{% if not loop.last %}; {% endif %}{% endfor %}
{% endif %}{% else %}No interview: work from the request alone and record the defaults you choose as assumptions.
{% endif %}

{% if a.speckit and a.speckit.constitution %}
## Project constitution
{{ a.speckit.constitution | trunc(8000) }}
{% endif %}

{% if knowledge.exists('PROJECT.md') %}
## Project knowledge (for context and terminology)
{{ knowledge.get('PROJECT.md') | trunc(20000) }}
{% endif %}

{% if speckit('spec') %}
## Template (Spec Kit `spec-template.md`): follow its structure, drop its HTML comments and examples
{{ speckit('spec') }}
{% endif %}

Rules:
- Header: `# Feature Specification: <name>`, then `**Feature Branch**: \`{{ a.speckit.dir.split('/')[-1] if a.speckit else 'NNN-feature' }}\``, `**Created**: {{ today }}`, `**Status**: Draft`, `**Input**: User description: "<the request>"`.
- Prioritised user stories (P1 = MVP), each independently testable, with Given/When/Then scenarios.
- Functional requirements `FR-001`…, measurable success criteria `SC-001`…, key entities if data is involved, edge cases.
- Every interview answer goes under `## Clarifications` / `### Session {{ today }}` as `- Q: … → A: …` **and** into the sections it affects. Delegated answers go under `## Assumptions` too.
- What is still unknown and would change the result: inline `[NEEDS CLARIFICATION: …]`, at most 3. Everything else: a reasonable default under Assumptions.
- Write in the language of the request. Return only the Markdown of `spec.md`.

{% include 'shared/related.md' %}
