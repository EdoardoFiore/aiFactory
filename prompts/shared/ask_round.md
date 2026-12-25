# Interview, round {{ round }} of at most {{ max_rounds }}

## What is being clarified

{{ context | trunc(60000) }}

## Answers so far
{% if qa %}
{% for x in qa %}- [{{ x.area or "general" }}] Q: {{ x.question }}
  A: {{ x.answer | tojson(None) }}{% if x.delegated %} (the human delegated this: it is your recommended option, an assumption){% endif %}
{% endfor %}
{% else %}
None yet: this is the first round.
{% endif %}

## Your task

1. Check every coverage area below against the material and the answers: `clear` (enough to build the
   right thing), `partial` or `open`. Areas that do not apply to this topic are `clear` with a note.
{% for a in areas %}   - {{ a }}
{% endfor %}
2. `summary`: what is now understood, in a few sentences, in the human's language.
3. If no `partial` or `open` area would change what gets built, set `done: true` and return no questions.
4. Otherwise return at most {{ per_round }} new questions, highest impact first. Never repeat a question
   that was answered or delegated. For each: a short `id`, the `area`, the `question`, `why` it matters
   (one line), the `type` (`choice` one option, `multi` several, `text`, `number`), the `options` for
   choice/multi (2–6, concrete, mutually exclusive for `choice`), the `recommended` answer (one of the
   options for choice/multi) and its `impact`.
{% if round == max_rounds %}
This is the last round: ask only what is essential; the rest becomes recorded assumptions.
{% endif %}
