# The overseer

The user talks to one agent, the overseer ("Sovrintendente" in the panel), in a chat. It understands the
request, interviews the user when details are missing, plans, builds, verifies and delivers a whole piece of
work: a branch with the change, tests that pass, a demo that runs, a short report. The panel's other views
(runs, pipelines, monitor) stay available, but nothing requires them.

## Why

Pipelines split a task into steps that each see part of the context: a spec step, a plan step, a builder, five
reviewers, an aggregator. Each step did its part, the whole was often wrong: facts fixed in the home page but
not in /docs, a section emptied to satisfy a rule, limits put first on a promotional page, no one looking at
the result. Claude Code does better on the same models because one agent keeps the whole task in mind,
runs the code, looks at it and iterates until it is done.

The overseer is that agent, with what the factory adds: projects and branches, an isolated machine with the
project's toolchain, demos, screenshots, fresh-context reviewers, budgets, a record of everything it did.

## Shape

- **Engine**: the Claude Agent SDK (the engine of Claude Code) with Claude Code's own system prompt and
  tools, plus `prompts/overseer/system.md`. One SDK session per conversation, resumed on every message.
- **Dev box** (`factory/overseer/devbox.py`): one Docker container per conversation, with network, where
  every shell command runs. A PreToolUse hook rewrites the Bash tool's command into `docker exec` on it.
  The workspace and the project's git directory are mounted at their host paths, so paths, git and file
  tools agree. Third-party code (installs, builds, the app) runs only there.
- **File tools** (Read, Write, Edit, Glob, Grep) work on the host, limited by a hook to the conversation's
  workspace and scratch directory (read-only: other registered projects and the skills).
- **Factory tools** (an in-process MCP server): `ask_user` (question cards), `project_create`,
  `project_open`, `project_list`, `demo` / `demo_stop` (start the app in the dev box and expose it on
  127.0.0.1), `screenshot` (a real browser in a container), `set_autonomy`, `budget`, `deliver` (the final
  report card).
- **Workflows as skills** (`skills/overseer/`, loaded as a Claude Code plugin): new product from an idea,
  feature on an existing repository, fresh-context review, demo and visual check, delivery. Vendored
  plugins add ponytail (smallest complete change; skills only, its hooks are not installed), the
  elephant-goldfish model (design with context, review without) and claude-code-setup.
- **Subagents**: `goldfish` (reviews with no memory of the conversation), `worker` (implements a
  self-contained part), `explorer` (fast reading of large code or documents).
- **Autonomy**: `guided` (the default) asks before choices that change the result; `delegated` decides,
  records the decisions in the report and asks only when blocked. Set by the user in the chat ("decidi
  tu") or with the toggle.
- **Costs**: each conversation has a budget (default $10), each turn runs with what is left
  (`max_budget_usd`), every turn's cost is recorded in the usage table and counts towards the daily and
  monthly caps.

## Records

Every turn leaves a record in the conversation and in «Attività»: the request, the duration and cost,
the cost per model, the overseer's tool calls and skills, each subagent (type, task, model, its tool
calls), and the commits added to the branch.

## Boundaries

- Nothing leaves the machine without the user asking in the chat: no push, pull request or deploy.
- A repository's own `.claude/` settings, hooks and MCP servers are never loaded.
- Secrets stay on the host: the dev box gets no API key or token.
