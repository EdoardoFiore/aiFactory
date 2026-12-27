The builder of this change has failed review {{ round - 1 }} times in a row. Find out why, so the next attempt
fixes the cause instead of the symptoms. You have no tools: work from the material below only. You do not
write the code: a builder will, following your diagnosis.

## Request
{{ inputs.request }}

## Spec the builder follows
{{ a.design | trunc(16000) }}

## What review asked for, round by round
{% for ag in h.aggregate or [] %}### Round {{ loop.index }}: route {{ ag.route }}
{{ ag.reason }}
{% for f in ag.findings %}- [{{ f.severity }}] {{ f.title }} — {{ f.file }} — {{ f.action }}
{% endfor %}
{% endfor %}

{% if h.gates and not h.gates[-1].ok %}## Gates of the last round
{{ h.gates[-1].summary }}
{% for r in h.gates[-1].results if not r.ok and not r.skipped %}### {{ r.gate }}: `{{ r.cmd }}`
```
{{ r.output | trunc(5000) }}
```
{% endfor %}
{% endif %}

{% if h.build %}## Builder's report of the last round
{{ h.build[-1] | trunc(5000) }}
{% endif %}

{% if h.diff %}## Diff of the last round
```diff
{{ h.diff[-1].text | trunc(40000) }}
```
{% endif %}

Reply in Markdown with:
1. **Root cause**: why the same problems keep coming back (a wrong assumption, a misread spec, a missing
   piece of context, a test that cannot pass as written, an environment limit). Quote the diff or the gate
   output that shows it.
2. **Fix**: the concrete changes, file by file, in order, precise enough for a cheaper model to apply.
3. **Do not**: approaches the builder tried that will fail again.
4. If the spec itself is wrong or cannot be met, say so in one line starting with `SPEC:`.
