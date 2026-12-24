Plan a research on this topic. Goal type: {{ inputs.goal }}.

## Topic
{{ inputs.topic }}

{% if project.name %}
The research serves the project `{{ project.name }}`.
{% if knowledge.exists('PROJECT.md') %}{{ knowledge.get('PROJECT.md') | trunc(15000) }}{% elif a.repomap %}Languages: {{ a.repomap.languages | tojson(None) }}; manifests: {{ a.repomap.manifests | join(', ') }}{% endif %}
{% endif %}

Write {{ inputs.questions }} questions (at most 8) that together answer the topic. Each question must be answerable from sources, not opinion. Cover, where relevant: the applicable standards and specifications (RFC, W3C, OWASP, ISO, vendor specs), the mature libraries and their maintenance state, reference implementations, known pitfalls and security issues, and how the options fit this project's stack. Give search hints (exact standard names, library names, keywords).
