Write the research report on: {{ inputs.topic }} (goal: {{ inputs.goal }}). Write it in {{ inputs.language }}.

## Findings of the researchers
{{ a.answers | tojson | trunc(120000) }}

{% if knowledge.exists('PROJECT.md') %}
## Project context
{{ knowledge.get('PROJECT.md') | trunc(20000) }}
{% endif %}

Structure:
1. Summary: the answer in a few lines.
2. Standards and specifications that apply, with what they require.
3. Options: a comparison table (option, maturity, licence, fit with the project, effort, risks).
4. Recommendation and why; when it would be wrong.
5. How to apply it to this project: concrete steps, affected areas.
6. Risks, security considerations, open questions.
7. Sources: numbered list; cite them in the text as [n].
Use only what the findings support; mark model-knowledge claims as unverified.
