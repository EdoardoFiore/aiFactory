Analyse one module of the repository `{{ project.name }}` so that later agents can work on it without re-reading everything.

Module: `{{ module.path }}` ({{ module.files | length }} files, {{ module.bytes }} bytes)
Files:
{% for f in module.files %}- {{ f }}
{% endfor %}
{% if inputs.focus %}Focus requested by the owner: {{ inputs.focus }}{% endif %}
{% set mdocs = a.docs.by_module.get(module.path) if a.docs else None %}{% if mdocs %}
Documentation inside this module (read it first, then check it against the code instead of re-deriving it):
{% for d in mdocs %}- {{ d }}
{% endfor %}{% endif %}{% if a.docs and a.docs.agent_files %}
The owner's instructions for coding agents (repository-wide rules; report where this module follows or breaks them):
{{ a.docs.agent_text }}
{% endif %}
Read the files that matter most (entry points, public interfaces, configuration, installers and other
scripts that set the system up, the largest or most central files) in full: page through long files with
`start_line`; the first lines of a long file are not the file. Every file you name in `key_files` is read
again in full later if you saw less than 80% of it. Skim the rest with `search` and `list_dir`. Stay inside this module unless a fact outside decides how it works.

Report facts you have seen in the code, with file paths. Mark anything inferred as inferred. List in
`not_covered` the files or areas you did not read, so later steps know what the summary does not cover.
