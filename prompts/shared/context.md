{% include 'shared/sandboxes.md' %}
{% include 'shared/related.md' %}
{% if knowledge.exists('PROJECT.md') %}
## Project knowledge (PROJECT.md)
{{ knowledge.get('PROJECT.md') | trunc(40000) }}
{% else %}
## Repository map (no onboarding yet: run the onboarding pipeline for better context)
Languages: {{ a.repomap.languages | tojson(None) }}
Manifests: {{ a.repomap.manifests | join(', ') }}
Commands: {{ a.repomap.commands | tojson(None) }}

{{ a.repomap.symbols | trunc(15000) }}
{% endif %}
