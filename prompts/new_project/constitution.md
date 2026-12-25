Write the Spec Kit constitution (`.specify/memory/constitution.md`) of a new project: the principles
every future change will be checked against, by people and by agents.

## The idea
{{ inputs.idea }}

## Interview with the owner
{% for x in a.clarify.qa %}- Q: {{ x.question }} → A: {{ x.answer | tojson(None) }}{% if x.delegated %} (delegated){% endif %}
{% endfor %}

## Chosen stack
{{ a.stack_choice.qa[0].answer if a.stack_choice.qa else a.stack.recommended }}
{{ a.stack.options | tojson | trunc(6000) }}

{% if speckit('constitution') %}
## Template (Spec Kit `constitution-template.md`): structure only
{{ speckit('constitution') }}
{% endif %}

Rules:
- 4–7 principles, concrete and testable ("every user story has an automated acceptance test",
  "no secret in the repository: configuration from the environment"), never generic virtues.
- Principles that follow from the owner's answers say so (`*Source*: interview`); sensible defaults
  for this kind of project say `*Source*: proposed default` so the owner can change them.
- Always include: tests and how they gate changes; security and secrets; simplicity (YAGNI, the
  smallest design that meets the spec); documentation kept with the code (spec, ADRs).
- Then the sections that apply (constraints, workflow, quality gates), `## Governance` (how the
  constitution changes) and `**Version**: 1.0.0 | **Ratified**: {{ today }} | **Last Amended**: {{ today }}`.
- Write in {{ inputs.language }}. Return only the Markdown.
