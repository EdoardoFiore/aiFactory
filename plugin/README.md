# aifactory — Claude Code plugin

aiFactory's workflows as a Claude Code plugin: Claude Code does the work with the models of your plan, the
plugin brings the method — planning for cheaper builders, the project's own checks, requirements that count
only with proof that actually ran, independent review, and a delivery that is checked before merging.

## Install

```sh
# from GitHub (any machine)
claude plugin marketplace add EdoardoFiore/aiFactory
claude plugin install aifactory@aifactory

# from a local clone
claude plugin marketplace add /path/to/aiFactory
claude plugin install aifactory@aifactory
```

Update later with `claude plugin marketplace update aifactory` and `claude plugin update aifactory@aifactory`.
Needs `git` and `python3` (3.9+, standard library only; PyYAML is used when present to read CI files).

## What you get

| Workflow (skill) | Use |
|---|---|
| `aifactory:feature` | a change on an existing project: plan, builder slices, checks, ledger, review, delivery |
| `aifactory:issue` | a bug: reproduce with a failing test, fix the cause, the same test passes |
| `aifactory:quick` | a small change without planning ceremony |
| `aifactory:new-product` | from an idea to a product with a running demo |
| `aifactory:interview` | rounds of questions with a recommended answer each |
| `aifactory:review`, `aifactory:deliver` | independent review; verified handover and merge after your yes |
| `aifactory:demo`, `aifactory:onboard`, `aifactory:ledger` | visual check; repository knowledge; requirements with proof |
| `aifactory:spec-writing`, `:spec-kit`, `:code-review`, `:research-standards`, `:domain-docs` | reference skills |

Claude picks a workflow by itself when the request fits, or you call it: `/aifactory:feature aggiungi l'export CSV`.

Agents: `planner` (Opus), `builder` (Sonnet), `reviewer` (Opus), `verifier` (Sonnet), `researcher` (Sonnet).
Expensive models plan and judge, the cheaper one writes.

## The af CLI

`python3 <plugin>/scripts/af.py` (the session is told the path at start; also `$AF` in Bash):

- `af task start "title"` — a task on branch `af/<slug>`; `af task show|status <s>|close`.
- `af run -- <command>` — runs and records a command: evidence `cmd:<n>`.
- `af checks list|run` — the project's checks from `.claude/aifactory.json`, else its CI and manifests.
- `af ledger init|claim|check|show` — requirements with proof (see the ledger skill).
- `af review --verdict pass|changes` — the review of the current commit.
- `af deliver [--merge]` — ready only when committed, checks green on this commit, ledger complete, review passed.

State lives in `<git-dir>/aifactory/` (per worktree, never committed). Evidence is tied to a fingerprint of the
working tree: anything recorded before the code changed is stale.

Project checks can be fixed in `.claude/aifactory.json`:

```json
{"checks": [{"name": "test", "cmd": "npm test", "dir": "."}], "install": "npm ci"}
```

## Guards (hooks)

- Secret files (`.env`, keys, credential files) are never read, edited or printed: their values would reach the
  model and the transcript. Templates (`.env.example`) are fine.
- No force-push of the default branch.
- While a task is open: no commit, merge or push on its base branch; the work gets there through
  `af deliver --merge` after your yes.
- While a task is being built: a turn that changed the code ends only after the ledger has been checked again.
- At session start, an open task in the worktree is summarised so a new session continues it.

The hooks read command text: they are guardrails, not a security boundary. For third-party code (installs,
tests, scripts) turn on Claude Code's sandbox (`/sandbox`, or `"sandbox": {"enabled": true}` in settings) or
use a dev container.
