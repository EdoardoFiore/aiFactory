Propose technology stacks for a new project. The owner will pick one.

## The idea
{{ inputs.idea }}

## Interview with the owner
{{ a.clarify.summary }}
{% for x in a.clarify.qa %}- Q: {{ x.question }} → A: {{ x.answer | tojson(None) }}{% if x.delegated %} (delegated){% endif %}
{% endfor %}

{% if a.discovery and a.discovery.result %}
## Research
{{ a.discovery.result | trunc(30000) }}
{% endif %}

Give 2–4 options that really differ (not variations of one framework), each viable for the MVP and
able to grow: languages, frameworks, storage, hosting, how it is tested. Respect every preference,
constraint and ban the owner stated; prefer mature, well-maintained, widely known technologies over
novelty; consider the team's skills and the operating cost. For each, `pros`, `cons`, `fit` (why it
fits this project), and for the agents that will build it: `sandbox_image` (an official Docker image
with the toolchain, e.g. `python:3.12-slim`, `node:22-bookworm`), `test_command`, `lint_command`
(empty when the stack has none yet). `recommended` is the `name` of the best option; `rationale` says
why in two or three sentences, in {{ inputs.language }}. Names are short (≤ 40 characters).
