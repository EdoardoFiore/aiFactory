{% if related %}
## Related sources (read-only)
This run may read the sources below besides its own repository: open them with the read tools at the
paths given; commands in the sandbox see them too, read-only at the same paths, but without git history
(the commit each was taken at is given below: do not try to verify it with git). They are read-only: never edit them, and never copy secrets or credentials from them.
Every statement you make about one of them (a feature, command, option, setting, procedure, version)
must match its code or pages as found at these paths: documentation, including the knowledge, can be
out of date, and where it disagrees with the code the code wins. Cite the file you checked.
{% for r in related %}

### {{ r.name }} ({% if r.kind == 'project' %}factory project{% elif r.kind == 'repo' %}online repository {{ r.source }}{% else %}web site {{ r.source }}{% endif %})
{% if r.kind == 'site' %}
- Pages saved as text: `{{ r.path }}/pages/` ({{ r.pages }} pages; `{{ r.path }}/index.json` lists URL and title of each). Only what the site shows publicly: no code.
{% else %}
- Code: `{{ r.path }}`{% if r.commit %} ({{ r.branch }} at {{ r.commit }}){% endif %}

{% endif %}
{% if r.kdir %}
- Knowledge from its onboarding: `{{ r.kdir }}` ({{ r.knowledge_files | join(', ') | trunc(1500) }}){% if r.knowledge_commit %}, written at commit {{ r.knowledge_commit }}{% endif %}

{% endif %}
{% if r.behind %}
- {{ r.behind }} commits since that onboarding changed these files: read the code for them, not the knowledge: {{ r.changed | join(', ') | trunc(3000) }}
{% endif %}
{% for n in r.notes %}
- Note: {{ n }}
{% endfor %}
{% if r.project_md %}

PROJECT.md of {{ r.name }} (the whole file is in its knowledge directory above):
{{ r.project_md | trunc((40000 / (related | length)) | int) }}
{% elif r.kind != 'site' %}

No knowledge: start from its README, manifests and docs, then the code.
{% endif %}
{% endfor %}
{% endif %}
