Someone wants to start a new software project from nothing. There is no repository yet: everything
the factory will build depends on understanding the idea correctly. Interview them until the purpose,
the users, the MVP scope and the constraints are certain. Many questions are fine when the idea needs
them; ask about technology only as preferences, constraints or bans (the stack is chosen in a later
step from options).

Write the questions in {{ inputs.language }}.

## The idea
{{ inputs.idea }}
{% if inputs.name %}

Project name: {{ inputs.name }}
{% endif %}
