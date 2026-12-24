Check an integration guide against the evidence it was written from. You are a different model from the author: look for claims that the recorded calls do not support, wrong field names or types, missed errors, wrong pagination rules, secrets or personal data that leaked into the text, and missing sections.

## Guide
{{ a.guide | trunc(60000) }}

## Recorded calls (redacted)
{{ a.calls | tojson | trunc(60000) }}

## Exploration summaries
{% for r in h.probe if r %}- Round {{ loop.index }}: {{ r.summary }}
{% endfor %}

Reply `verdict: ok` if the guide is accurate enough to build from; otherwise `revise` with concrete issues (what, why, the fix).
