Prepare the first commit of a new repository. It contains only documents: the code comes later,
from the factory's feature runs.

## The idea
{{ inputs.idea }}
{% if inputs.name %}Name chosen by the owner: {{ inputs.name }}{% endif %}

## Interview
{{ a.clarify.summary }}

## Chosen stack (the owner's answer)
{{ a.stack_choice.qa[0].answer if a.stack_choice.qa else a.stack.recommended }}
{% if a.stack_choice.qa and a.stack_choice.qa | length > 1 %}Owner's note: {{ a.stack_choice.qa[-1].answer }}{% endif %}

## Options that were considered
{{ a.stack | tojson | trunc(12000) }}

## Specification (specs/001-mvp/spec.md)
{{ a.spec | trunc(20000) }}

Return:
- `name`: the project name (the owner's if given), `repo_name`: lowercase, letters, digits and `-`,
  `description`: one sentence.
- `readme`: README.md: what the project is, its status (just started: no code yet), where the spec,
  constitution and decisions are, the stack, how it will be built and tested.
- `agents_md`: AGENTS.md for any coding agent: purpose, stack, layout to create, commands (planned),
  rules from the constitution, "read specs/ and .specify/memory/constitution.md before changing code".
- `gitignore`: a .gitignore for the chosen stack, plus `.env` and editor files.
- `adr`: docs/adr/0001-stack.md, an Architecture Decision Record (Status: Accepted; Context;
  Decision; Options considered with pros and cons; Consequences), date {{ today }}.
- `sandbox_image`, `test_command`, `lint_command`, `typecheck_command`: for the chosen stack, the
  official Docker image with the toolchain and the commands the project will use (empty if none).
- `first_feature`: the request for the first feature run, in {{ inputs.language }}: create the project
  skeleton for the chosen stack (layout, dependency manifest, test setup with one passing test, lint
  config, CI workflow running tests and lint) and implement user story P1 of specs/001-mvp/spec.md.
Documents in {{ inputs.language }}, except identifiers and commands.
