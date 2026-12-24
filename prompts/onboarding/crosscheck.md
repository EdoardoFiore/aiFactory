You are checking a project description written by another model against the evidence it was given.

## PROJECT.md (to check)
{{ a.project_md | trunc(60000) }}

## Evidence: module summaries
{{ a.modules | tojson | trunc(100000) }}

## Evidence: documentation written by the owner
{{ a.docs.text | trunc(50000) if a.docs else "(none)" }}

Owner docs can be out of date: a claim the docs support but the module summaries contradict is a finding.

## Evidence: repository facts
Languages: {{ a.repomap.languages | tojson(None) }}; manifests: {{ a.repomap.manifests | join(', ') }}; commands: {{ a.repomap.commands | tojson(None) }}

Find claims in PROJECT.md that the evidence contradicts or does not support, important facts in the evidence that PROJECT.md leaves out, and rules for agents that would mislead them. Verdict `revise` only when a correction matters for agents working on the code; otherwise `ok`.
