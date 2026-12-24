# Evidence about the repository `{{ project.name }}`

## Repository facts (deterministic)
- Files: {{ a.repomap.file_count }}, code lines: {{ a.repomap.code_lines }}
- Languages: {{ a.repomap.languages | tojson(None) }}
- Manifests: {{ a.repomap.manifests | join(', ') }}
- Detected commands: {{ a.repomap.commands | tojson(None) }}
- Top-level directories: {{ a.repomap.top_dirs | tojson(None) }}

## Module summaries
Written by a cheaper model, one per module; each covers only what its analyst read (see `not_covered`).
{{ a.modules | tojson }}

## Key files read in full
The module analysts skimmed these; each was then read completely (line numbers cite the file).
{{ (a.deep_reads or []) | tojson }}

## Documentation the repository already has
Written by the owner; it can be out of date.
{{ a.docs.text if a.docs else "(not collected)" }}

## Symbol map (excerpt)
{{ a.repomap.symbols | trunc(80000) }}
