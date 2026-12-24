You are checking a project description written by another model against the evidence it was given.

## PROJECT.md (to check)
{{ a.project_md }}

## Evidence: module summaries
{{ a.modules | tojson }}

## Evidence: documentation written by the owner
{{ a.docs.text if a.docs else "(none)" }}

Owner docs can be out of date: a claim the docs support but the module summaries contradict is a finding.

## Evidence: repository facts
Languages: {{ a.repomap.languages | tojson(None) }}; manifests: {{ a.repomap.manifests | join(', ') }}; commands: {{ a.repomap.commands | tojson(None) }}

Each module summary covers only what its analyst read (see its `not_covered`, when present): a claim about
code no summary covers is not wrong for that reason. Report it as unsupported only when a summary
covers that code and says otherwise or says nothing; never ask to hedge a claim the evidence confirms.

Find claims in PROJECT.md that the evidence contradicts or does not support, important facts in the evidence that PROJECT.md leaves out, and rules for agents that would mislead them. Verdict `revise` only when a correction matters for agents working on the code; otherwise `ok`.
