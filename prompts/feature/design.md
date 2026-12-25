Write the implementation spec for the plan below. A cheaper model will implement it exactly as written, so leave nothing to interpretation.

## Request
{{ inputs.request }}

## Plan
{{ a.plan | tojson }}

{% if a.aggregate and a.aggregate.route in ['design', 'plan'] %}
## The previous design failed review
{{ a.aggregate.reason }}

{{ a.aggregate.instructions }}

Findings: {{ a.aggregate.findings | tojson }}
{% endif %}

{% include 'shared/web_research.md' %}

{% include 'shared/spec.md' %}

{% include 'shared/context.md' %}

{% include 'shared/integrations.md' %}

For each task, in order:
1. Files: path, create or modify; for a modified file, the functions or sections to change.
2. Interfaces: exact signatures, types, data shapes, error cases, return values.
3. Behaviour: step-by-step logic, edge cases, validation, error handling, logging, following the project conventions.
4. Tests: the test cases to write first (file, name, input, expected result).
5. Done when: the checks that prove the task is complete.
Finish with a short "Do not" list (things the builder must not change).
