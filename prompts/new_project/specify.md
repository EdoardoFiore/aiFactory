Write the specification of the first version (MVP) of a new project, in the Spec Kit format
(`specs/001-mvp/spec.md`). It says **what** and **why**: no technology, no file names, no code.

## The idea
{{ inputs.idea }}

## Interview with the owner
{{ a.clarify.summary }}
{% for x in a.clarify.qa %}- Q: {{ x.question }} → A: {{ x.answer | tojson(None) }}{% if x.delegated %} (delegated: an assumption){% endif %}
{% endfor %}
{% if a.clarify.open %}Still open: {% for c in a.clarify.open %}{{ c.area }}{% if not loop.last %}; {% endif %}{% endfor %}
{% endif %}

{% if a.discovery and a.discovery.result %}
## Research (for context: similar products, standards)
{{ a.discovery.result | trunc(20000) }}
{% endif %}

{% if speckit('spec') %}
## Template (Spec Kit `spec-template.md`): follow its structure, drop its HTML comments and examples
{{ speckit('spec') }}
{% endif %}

Rules:
- Header: `# Feature Specification: <product> MVP`, `**Feature Branch**: \`001-mvp\``, `**Created**: {{ today }}`, `**Status**: Draft`, `**Input**: User description: "<the idea, one line>"`.
- Prioritised user stories (P1 = the smallest version worth using), each independently testable, with Given/When/Then scenarios. Out-of-scope items the owner named go under Assumptions as "out of scope for the MVP".
- `FR-001`… functional requirements, `SC-001`… measurable success criteria, key entities, edge cases.
- Every interview answer under `## Clarifications` / `### Session {{ today }}` as `- Q: … → A: …` and applied to the sections it affects; delegated answers also under `## Assumptions`.
- At most 3 `[NEEDS CLARIFICATION: …]` for what is still unknown and would change the result.
- Write in {{ inputs.language }}. Return only the Markdown.
