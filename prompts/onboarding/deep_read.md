Read this file of the repository `{{ project.name }}` in full and record what an agent changing it, or
code that depends on it, must know. The module analyst only skimmed it.

File: `{{ chunk.path }}`{% if chunk.parts > 1 %}, part {{ chunk.part }} of {{ chunk.parts }} (lines {{ chunk.start }}-{{ chunk.end }} of {{ chunk.total }}){% else %} ({{ chunk.total }} lines){% endif %}

```
{{ chunk.text }}
```

Report only what these lines show, citing line numbers:
- `role`: what the file does in the system.
- `flow`: the order of its phases or main operations (an installer's steps, a request's path, a job's stages).
- `functions`: the functions, commands or entry points that matter, with line and what each does.
- `effects`: what it changes outside itself: files and directories, packages, users, services, databases,
  network, firewall, environment.
- `config`: settings, variables, flags and their defaults.
- `security`: privileges, secrets, input handling, trust boundaries.
- `risks`: fragile or surprising behaviour, missing checks, things that fail silently.
