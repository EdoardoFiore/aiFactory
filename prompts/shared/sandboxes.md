{% if project.settings and project.settings.components %}
## Sandboxes
Main: `{{ project.settings.sandbox_image or 'not set' }}`{% if project.settings.test_command %} (test: `{{ project.settings.test_command }}`){% endif %}.
{% for c in project.settings.components %}- component `{{ c.name }}` in `{{ c.dir or '.' }}`: image `{{ c.image }}`{% for g in ['typecheck','lint','test'] %}{% if c[g ~ '_command'] %}, {{ g }} `{{ c[g ~ '_command'] }}`{% endif %}{% endfor %}. Run its commands with `run_command(component="{{ c.name }}")`.
{% endfor %}
{% endif %}
