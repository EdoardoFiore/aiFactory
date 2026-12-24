Revise the integration guide using the reviewer's issues. Keep what is right, fix what is wrong, and cite call numbers. Return the full revised guide in Markdown.

## Guide
{{ a.guide | trunc(60000) }}

## Issues
{% for i in a.crosscheck.issues %}- {{ i.issue }} — {{ i.why }} → {{ i.suggestion }}
{% endfor %}

## Recorded calls (redacted)
{{ a.calls | tojson | trunc(40000) }}
