Write a first version of the threat model file for the repository `{{ project.name }}`, in the exact format that the security-audit skill defines below. Later security audits and diff reviews read this file to decide where to look first and which defects matter.

## The format (from the security-audit skill, THREAT-MODEL.md)
{{ (skills['security-audit'].dir ~ '/THREAT-MODEL.md') | read_text | trunc(30000) }}

## What we know about the project
{{ a.project_md | trunc(50000) }}

## Security-relevant notes from the module analysis
{% for m in a.modules if m and m.security_relevant %}- {{ m.module }}: {{ m.security_relevant | join('; ') }}
{% endfor %}

State only what the evidence supports. Where the owners must decide (principals, deployment, what they accept), write it as an explicit question in the file rather than guessing. Reply with the file content only.
