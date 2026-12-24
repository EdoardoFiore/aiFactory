Revise `PROJECT.md` to fix the issues a second reviewer found. Keep everything that is correct; change only what the issues require. Reply with the full revised document.

## Current PROJECT.md
{{ a.project_md }}

## Issues
{{ a.crosscheck.issues | tojson }}

## Evidence: module summaries
{{ a.modules | tojson | trunc(80000) }}
