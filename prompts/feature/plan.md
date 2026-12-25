Plan this change for the repository `{{ project.name }}`.

## Request
{{ inputs.request }}

{% include 'shared/spec.md' %}

{% include 'shared/context.md' %}

{% include 'shared/integrations.md' %}

Produce a plan that a designer and a cheap builder model can execute without guessing:
- tasks small enough for one builder session each, in dependency order, each naming the files it touches (existing paths, or new paths that follow the project layout);
- acceptance criteria that a test or a reviewer can check;
- the tests to add or change per task;
- risks (security, data, compatibility, performance) and what is out of scope;
- open questions only when the request is truly ambiguous; then state the assumption you chose.
- if a specification is given: it is the source of truth for what to build. Each task names the user story it
  serves in `story` (`US1`, `US2`… or `setup`, `foundational`, `polish`) and the requirements it implements in
  `covers` (`FR-001`…); every FR must be covered by a task. `parallel: true` when the task touches files no
  other pending task touches and depends on none of them. Respect the constitution, or name the exception
  and why in `risks`.
`size`: small (< 1 day of work for a person), medium, large.

`web_questions` (0–5, only when the answer changes the plan): facts you should not take from memory, such as the current version or API of a library, a deprecation, a standard's requirement, a known vulnerability. Another agent answers them from the web **without seeing this repository**, so write each question so that it stands alone and contains no code, secrets, file paths, hostnames or internal names: "Which Express versions fix CVE-2024-…?", not "Is our src/server.ts safe?". Leave the list empty when nothing needs checking.
