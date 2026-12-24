Write one brief per factory role for the project `{{ project.name }}`. A brief is injected into that agent's system prompt in every future run, so it must contain only what helps that role do its job on THIS codebase: files to look at, conventions to follow, traps, commands, what good output looks like here. 150-400 words each, Markdown, imperative voice. Do not repeat generic advice.

Roles and their jobs:
- planner / planner_xl: turn a feature request into tasks with files and acceptance criteria.
- designer: write the file-level spec a cheap model can implement exactly.
- builder: edit code and run tests in a sandbox.
- reviewer_security: security review of a diff.
- reviewer_bugs: logic and correctness review of a diff.
- reviewer_tests: test adequacy review.
- reviewer_style: conventions and maintainability review.
- reviewer_ux: UI/UX review when the diff touches the frontend (write "No frontend in this project." when there is none).
- aggregator: merge reviews and route fixes.
- approver: final go/no-go.
- researcher: research standards and libraries with this stack in mind.

Also write `agents_md`: an AGENTS.md for the repository root (for any coding agent: Claude Code, Codex, OpenCode), 300-700 words: overview, commands, conventions, rules.

{% if a.docs and a.docs.agent_files %}The repository already has instructions for coding agents (below). Build `agents_md` on them:
keep every rule that the code still supports, in the owner's wording where possible; add what is missing; never contradict them silently.

{{ a.docs.agent_text | trunc(30000) }}
{% endif %}
## PROJECT.md
{{ a.project_md | trunc(60000) }}

## Commands
{{ a.commands | tojson }}
