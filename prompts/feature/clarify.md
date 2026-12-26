A change is requested in the repository `{{ project.name }}`. Before anyone plans it, find what is
unclear about **what** to build and **why**: users, behaviour, scope, data, edge cases, constraints,
success criteria. How to implement it is the planner's job: ask about technology only when the request
or the project leaves a choice to the owner.

## Request
{{ inputs.request }}

{% if a.speckit and a.speckit.spec %}
## Existing spec to continue ({{ a.speckit.dir }})
Ask about its `[NEEDS CLARIFICATION]` marks first, then anything else it leaves open.

{{ a.speckit.spec | trunc(30000) }}
{% endif %}
{% if a.speckit and a.speckit.constitution %}
## Project constitution
{{ a.speckit.constitution | trunc(8000) }}
{% endif %}
{% if a.speckit and a.speckit.existing %}
## Specs already in the repository
{% for s in a.speckit.existing %}- {{ s.dir }}: {{ s.title }}
{% endfor %}{% endif %}

{% include 'shared/integrations.md' %}

## What the project already answers (do not ask about it)
{% if knowledge.exists('PROJECT.md') %}{{ knowledge.get('PROJECT.md') | trunc(25000) }}
{% else %}Languages: {{ a.repomap.languages | tojson(None) }}; manifests: {{ a.repomap.manifests | join(', ') }}
{% endif %}

{% include 'shared/related.md' %}
