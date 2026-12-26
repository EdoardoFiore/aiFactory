## Request
{{ inputs.request }}
{% if inputs.previous %}
This continues run `{{ inputs.previous }}`: its changes are already in this branch. Apply the new
request on top of them.
{% endif %}
{% if round and round > 1 and h.gates and not h.gates[-1].ok %}
## The gates failed after your change: fix this first
{{ h.gates[-1].summary }}
{% for r in h.gates[-1].results if not r.ok and not r.skipped %}
### {{ r.gate }}: `{{ r.cmd }}`
```
{{ r.output | trunc(6000) }}
```
{% endfor %}
{% endif %}

## The project (knowledge from its onboarding)
{% set pm = knowledge.get('PROJECT.md') %}{% if pm %}{{ pm | trunc(12000) }}{% else %}No onboarding yet: read README, the manifests and the code around the change first.{% endif %}
{% set cons = knowledge.get('constitution.md') %}{% if cons %}

### Constitution (principles the change must respect)
{{ cons | trunc(4000) }}{% endif %}
{% set cmds = knowledge.get('commands.json') %}{% if cmds %}

### Commands
{{ cmds | trunc(2000) }}{% endif %}

The repository's AGENTS.md (if any) has its conventions: read it.
{% include 'shared/sandboxes.md' %}

## How to work
1. Read the files you will change, and their callers, before editing. Follow the existing style.
2. Make the smallest change that does what is asked. Add or update a test when behaviour changes.
3. Run the relevant tests or checks with `run_command` and fix what fails. If the sandbox is not
   configured, say so and continue.
4. Do not reformat files, do not touch unrelated code, do not add dependencies unless the request asks.
5. Stop and reply `too_big` instead of continuing when the request needs product decisions not given,
   a new module or data model, a migration, or changes to more than {{ limits.escalate_files or 12 }} files: write the
   request the `feature` pipeline should receive (goal, behaviour, acceptance criteria, what you found).
6. Reply `blocked` when something outside your reach stops you (missing access, sandbox not working,
   the request contradicts the code), with what you tried.

{% include 'shared/related.md' %}
