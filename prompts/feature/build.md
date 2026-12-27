Implement the spec below in the repository at the working directory. Round {{ round }}.

## Spec
{{ a.design }}

{% include 'shared/integrations.md' %}
{% include 'shared/sandboxes.md' %}

{% if round > 1 and a.aggregate %}
## Fix these first (from the review of round {{ round - 1 }})
{{ a.aggregate.instructions }}

{% for f in a.aggregate.findings %}- [{{ f.severity }}] {{ f.title }} — {{ f.file }} — {{ f.action }}
{% endfor %}
{% endif %}
{% if a.diagnose %}
## Diagnosis of the repeated failures (follow it)
{{ a.diagnose }}
{% endif %}
{% if round > 1 and h.gates and not h.gates[-1].ok %}
## The gates failed last round
{{ h.gates[-1].summary }}
{% for r in h.gates[-1].results if not r.ok and not r.skipped %}
### {{ r.gate }}: `{{ r.cmd }}`
```
{{ r.output | trunc(6000) }}
```
{% endfor %}
{% endif %}

Work method:
1. Read the files you will change before editing them. Follow the existing style.
2. Write or update the tests of the spec, then the code.
3. Use `edit_file` for small changes and `write_file` for new files. Some paths are write-protected (CI, secrets, infrastructure): do not try to change them.
4. If `run_command` works, run the relevant tests and fix failures. For files of a component (another stack, see Sandboxes), run its checks with `component`. If the sandbox is not configured, say so and continue.
5. Do not change unrelated code, do not reformat whole files, do not add dependencies the spec does not ask for.

Final reply: a short report of the files changed, the tests run and their result, and anything you could not do.
