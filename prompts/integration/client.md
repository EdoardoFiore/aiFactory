Write a small reference client for `{{ a.conn.name }}` from the integration guide below, in {{ inputs.client_language }}. It is a draft that the feature pipeline (or a person) will adapt inside the project: it is not executed here.

Requirements:
- configuration from environment variables (base URL, credentials); never hard-code secrets;
- one function per capability that the guide marks verified or partial;
- pagination, retries with backoff on 429/5xx honouring Retry-After, timeouts, typed errors;
- a short test file that loads the recorded responses from `fixtures/*.json` (fields: method, path, status, response.body) and checks the parsing, with no network.

Return only the files, each as a fenced block preceded by a line `### path/to/file`.

## Guide
{{ a.guide | trunc(50000) }}
