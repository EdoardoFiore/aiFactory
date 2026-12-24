Write `PROJECT.md` for the repository `{{ project.name }}` from the evidence above: the document every agent of the factory reads before working on this project.

Verify the module summaries against each other. Treat the owner's documentation as the starting point:
keep what the code confirms, extend it with what the summaries add, and say where the code contradicts it
(the code wins; note the contradiction under Unknowns or Hotspots). Carry the owner's agent instructions
into "Rules for agents" (cite the file).
{% if inputs.focus %}
## Owner focus
{{ inputs.focus }}
{% endif %}

Write Markdown with these sections:
1. Purpose: what the system does and for whom, in a few sentences.
2. Architecture: components, how they talk, main data flows, external services. Include a small ASCII diagram.
3. Codebase map: directory → responsibility, with the key files.
4. Domain glossary: the project's own terms.
5. Conventions: language versions, frameworks, code style, error handling, logging, naming, testing patterns, dependency injection, configuration. Only what the code shows.
6. How to build, run and test: the commands, and what they need.
7. Hotspots and risks: fragile areas, tech debt, security-relevant code (auth, input parsing, secrets, payments, file and network access), missing tests.
8. Rules for agents: concrete do / don't for changes in this repository.
9. Unknowns: what the summaries could not establish.

Be specific: name files and functions. No filler.
