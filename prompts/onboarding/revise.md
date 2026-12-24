Revise `PROJECT.md` to fix the issues a second reviewer found. Keep everything that is correct; change only what the issues require. Check each issue against the evidence
below: fix the ones it confirms, and leave a claim as it is when the evidence supports it even if the
reviewer doubted it. Reply with the full revised document.

## Current PROJECT.md
{{ a.project_md }}

## Issues
{{ a.crosscheck.issues | tojson }}

## Evidence: module summaries
{{ a.modules | tojson }}
