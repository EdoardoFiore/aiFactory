Write `PROJECT.md` for the repository `{{ project.name }}`: the document every agent of the factory reads before working on this project.

## Repository facts (deterministic)
- Files: {{ a.repomap.file_count }}, code lines: {{ a.repomap.code_lines }}
- Languages: {{ a.repomap.languages | tojson(None) }}
- Manifests: {{ a.repomap.manifests | join(', ') }}
- Detected commands: {{ a.repomap.commands | tojson(None) }}
- Top-level directories: {{ a.repomap.top_dirs | tojson(None) }}

## Module summaries (by a cheaper model; verify against each other)
{{ a.modules | tojson | trunc(120000) }}

## Documentation the repository already has
Written by the owner. Treat it as the starting point: keep what the code confirms, extend it with
what the summaries add, and say where the code contradicts it (the code wins; note the contradiction
under Unknowns or Hotspots). Carry the owner's agent instructions into "Rules for agents" (cite the file).
{{ a.docs.text | trunc(90000) if a.docs else "(not collected)" }}

## Symbol map (excerpt)
{{ a.repomap.symbols | trunc(20000) }}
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
