Give the commands an automated agent should run in a sandbox (no network unless installing) for this repository.

Detected by static rules: {{ a.repomap.commands | tojson(None) }}
Manifests: {{ a.repomap.manifests | join(', ') }}

{% if a.docs and a.docs.agent_files %}Commands listed in the owner's agent instructions take precedence over guesses:
{{ a.docs.agent_text | trunc(8000) }}
{% endif %}
PROJECT.md:
{{ a.project_md | trunc(30000) }}

Rules: prefer the detected commands; leave a field as an empty string when unknown; never invent scripts that the manifests do not define. `sandbox_image` is a public Docker image that can run them (e.g. node:22-bookworm, python:3.12-slim, golang:1.23). `notes`: setup the commands need (services, env vars, fixtures).
