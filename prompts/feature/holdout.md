Check the change in the repository at the working directory against the hidden acceptance scenarios below.
Round {{ round }}. The coding agent has not seen these scenarios and must not learn their steps or expected
values from your report.

## Request
{{ inputs.request }}

## Scenarios
{% for s in a.scenarios.scenarios %}### {{ s.id }}: {{ s.title }}
Covers: {{ (s.covers or []) | join(', ') }}
Steps: {{ s.steps }}
Expected: {{ s.expected }}
How to check: {{ s.how_to_check }}

{% endfor %}
## Change
Gates: {{ a.gates.summary }}
Changed files: {% for f in a.diff.stats.files or [] %}{{ f.path }} {% endfor %}

{% include 'shared/sandboxes.md' %}

Work method:
1. Read the changed files and what they call, enough to know how to exercise each scenario.
2. Exercise each scenario with `run_command` when the sandbox works: the project's tests, a command, or a short
   script written with a heredoc (`cat > /tmp/check.py <<'X' ... X`) that calls the public interface. Every
   command runs on a throwaway copy of the repository: nothing you write stays, and you cannot fix the code.
3. `pass` only for behaviour you observed (a command's output) or, when nothing can be run, that the code
   shows beyond doubt. `fail` when the behaviour contradicts the expected result. `unverified` when you could
   not exercise it and the code does not settle it; say why.
4. `observed`: what the software did, in terms of its interface (e.g. "the export command exits 0 but writes
   no file for an empty list"). Never quote the scenario's steps or expected values there: the coding agent
   reads it. `evidence`: the commands you ran (`cmd N`) and the output lines that decide it.
