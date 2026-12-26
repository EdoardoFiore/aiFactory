## Requirements ledger
{% set _ev = a.evidence or {} %}
Give every clause below a state in `requirements`, citing proof from this run. The proof is checked
against what actually ran: a reference that did not run, failed, or does not exist sends the clause back to OPEN.
{% for r in (a.requirements.clauses if a.requirements else []) %}
R{{ r.n }}. {{ r.clause }}
{%- endfor %}

Evidence you can cite (write the reference exactly):
{% if a.gates and a.gates.results %}- Gates: {% for g in a.gates.results if not g.skipped %}`gate:{{ g.gate }}` ({{ 'pass' if g.ok else 'FAIL' }}){{ ', ' if not loop.last }}{% endfor %}

{% endif %}{% if _ev.commands %}- Commands the agent ran in the sandbox:
{% for c in _ev.commands[-25:] %}  - `cmd:{{ c.n }}` `{{ c.cmd | trunc(160) }}` → {{ 'timed out' if c.timed_out else 'exit ' ~ c.code }}
{% endfor %}{% endif %}{% if ledger_checks %}- Checks: {% for k, v in ledger_checks.items() if v %}`check:{{ k }}` ({{ 'pass' if v.ok else 'FAIL' }}){{ ', ' if not loop.last }}{% endfor %}

{% endif %}- `test:<name>`: a test name that appears in the output of a passing gate, command or check.
- `file:<path>`: a file this run changed (proves something exists, not that it works).

States:
- `BUILT`: done, with evidence. `kind: behaves` (something happens) needs a gate, command, check or test;
  `kind: exists` (something is there) may rest on a changed file. Reading code is never proof that it runs.
- `DEFAULTED`: you met it with a default the user can easily change; `note` says which default.
- `DECLARED`: only the user can supply what is missing (an outside account, an irreversible decision,
  data that does not exist yet); `note` says what. A detail you could have defaulted is not DECLARED.
- `OPEN`: not done, or not proved.
Use `clause: "R<n>"`. Do not call anything verified, tested or complete without an observed result.
