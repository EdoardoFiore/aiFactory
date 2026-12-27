Write the hidden acceptance scenarios of this change. The coding agent will not see them: after each build
another agent exercises the result against them, and the coding agent only learns which titles failed and how
the software behaved.

## Request
{{ inputs.request }}

{% include 'shared/spec.md' %}
## Plan
{{ a.plan.summary }}

Acceptance criteria:
{% for c in a.plan.acceptance_criteria %}- {{ c }}
{% endfor %}
Tasks:
{% for t in a.plan.tasks %}- [{{ t.id }}] {{ t.title }} ({{ t.files | join(', ') }})
{% endfor %}
{% if a.repomap %}Languages: {{ a.repomap.languages | tojson(None) }}; commands: {{ a.repomap.commands | tojson(None) }}{% endif %}

Rules:
1. At most {{ limits.holdout_scenarios or 6 }} scenarios. Cover the main user stories first, then the edge and
   error cases the specification or the acceptance criteria imply (empty input, invalid input, limits,
   permissions, a missing resource). No scenario for something nobody asked for.
2. Each scenario is observable from outside: through the interfaces the plan names (a command, an HTTP route,
   a page, a public function or class). Give the concrete input and the expected result (values, messages,
   status codes, files written), not "works correctly".
3. `how_to_check`: how a judge with the repository and a sandbox without network can observe it (a command to
   run, a short script calling the public interface, the test suite plus what to look for). When only reading
   the code can tell, say what to read for.
4. `covers`: the FR/SC ids or acceptance criteria the scenario checks.
5. A scenario must hold for any reasonable implementation of the plan: do not depend on private names or on a
   structure the plan leaves open.
