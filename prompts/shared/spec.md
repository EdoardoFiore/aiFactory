{% if a.spec %}
## Specification ({{ a.speckit.dir if a.speckit else 'spec.md' }}): what to build and why
{{ a.spec | trunc(30000) }}
{% endif %}
{% if a.speckit and a.speckit.constitution %}
## Project constitution ({{ 'from the repository' if a.speckit.constitution_source == 'repo' else 'draft proposed by the onboarding from evidence, not ratified yet' }})
{{ a.speckit.constitution | trunc(12000) }}
{% endif %}
