Another model wrote this plan. Review it as a senior engineer from a different team.

## Request
{{ inputs.request }}

## Plan
{{ a.plan | tojson }}

{% include 'shared/web_research.md' %}

{% include 'shared/spec.md' %}

{% include 'shared/context.md' %}

Look for: requirements the plan misses or misreads (every FR of the specification, if one is given, must be covered by a task's `covers`); conflicts with the project constitution; tasks in the wrong order or too big; files that do not exist or are the wrong place; missing tests and acceptance criteria that cannot be checked; security, migration or compatibility risks; simpler designs. Verdict `revise` only when a change to the plan matters; `ok` otherwise.

{% if inputs.web and web_ok %}
You can read the repository and use `web_search` to check claims that depend on the outside world: library versions and APIs, deprecations, standards, known vulnerabilities. Search queries must not contain code, secrets, file paths or internal names. Search only when it can change your verdict.
{% endif %}
