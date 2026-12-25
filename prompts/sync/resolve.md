## Task
The branch `{{ inputs.branch }}` is being updated with `{{ a.merge.default }}`: the merge is in progress in
your working directory. Resolve every conflict, so that the result keeps what each side meant to do.

{% if a.merge.conflicts %}Files in conflict (they contain `<<<<<<<`, `=======`, `>>>>>>>` markers):
{% for f in a.merge.conflicts %}- `{{ f }}`
{% endfor %}{% endif %}
{% if round and round > 1 %}
## The previous attempt is not done
{% if h.check and not h.check[-1].ok %}Conflict markers are still in: {{ h.check[-1].left | join(', ') }}.{% endif %}
{% if h.gates and h.gates[-1] and not h.gates[-1].ok %}The gates fail:
{{ h.gates[-1].summary }}
{% for r in h.gates[-1].results if not r.ok and not r.skipped %}
### {{ r.gate }}: `{{ r.cmd }}`
```
{{ r.output | trunc(6000) }}
```
{% endfor %}{% endif %}
{% endif %}

## The project
{% set pm = knowledge.get('PROJECT.md') %}{% if pm %}{{ pm | trunc(8000) }}{% else %}No onboarding yet: read README and the code around each conflict.{% endif %}
{% include 'shared/sandboxes.md' %}

## How to work
1. For each file, read both sides and why they changed: `git log --oneline -5 {{ a.merge.default }} -- <file>`
   and `git log --oneline -5 HEAD -- <file>` (run them with `run_command`), and the code around the conflict.
2. Merge the intents: keep the default branch's changes and re-apply the branch's change on top of them.
   Do not drop one side unless it is clearly replaced by the other; say so in `decisions` when you do.
3. Remove every marker. Do not change code outside the conflicts except what the merge needs to build
   (an import, a renamed call).
4. Run the relevant tests with `run_command` and fix what the merge broke.
5. Do not commit: the pipeline commits the merge. Reply `blocked` if a conflict needs a product decision
   (two incompatible behaviours), with the question to ask.
