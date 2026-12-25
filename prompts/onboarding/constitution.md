Propose a Spec Kit constitution (`.specify/memory/constitution.md`) for the project `{{ project.name }}`:
the principles every future change is checked against. It is a **draft from evidence**, for the owner
to ratify; aiFactory puts it in the branch of the next feature for review.

Rules:
- Only principles the repository shows: CI checks and their commands, lint/format/type configuration,
  test layout and coverage habits, documented rules in the project's own docs and agent instruction
  files, recurring patterns of the code. Each principle ends with `*Evidence*: <files>`.
- Concrete and testable ("every endpoint has a test in tests/api/", "no new dependency without a
  lockfile update"), never generic virtues. Mark `(NON-NEGOTIABLE)` only for rules CI enforces or the
  docs state as mandatory.
- 3–7 principles, then the sections that apply (constraints, workflow, quality gates), then
  `## Governance` and `**Version**: 0.1.0 | **Ratified**: TODO(owner) | **Last Amended**: {{ today }}`.
- Where the evidence is thin, write fewer principles; do not fill the template for its own sake.
{% if speckit('constitution') %}

## Template (Spec Kit `constitution-template.md`): structure only
{{ speckit('constitution') }}
{% endif %}

## PROJECT.md
{{ a.project_md | trunc(40000) }}

## Commands
{{ a.commands | tojson }}

{% if a.docs and a.docs.agent_files %}## Agent instruction files in the repository
{{ a.docs.agent_text | trunc(20000) }}
{% endif %}
Return only the Markdown of the constitution.
