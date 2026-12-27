# aiFactory

Multi-provider, cost-capped agent pipelines that analyse and build software, with a web panel to
run and monitor them. Expensive models plan and review, cheap models write; every run is capped
by budget, time and call limits. README.md is the user documentation; PLAN.md the roadmap.

## Layout

- `factory/` — Python backend (FastAPI, LiteLLM).
  - `pipeline.py` engine: YAML steps (llm, agent, shell, parallel, group, map, loop, human, write,
    builtin, pipeline), step cache for resuming runs, `pipeline_uses` (what a pipeline touches).
  - `runner.py` runs, budgets (`budget.py`), resume; `api.py` HTTP + SSE; `events.py` bus.
  - `sandbox.py` Docker sandbox and prepared images; `procs.py` tracked subprocesses/containers;
    `janitor.py` cleanup of leftovers; `workspace.py` git worktrees per run.
  - `jobs.py` background activities (clone, prepare) persisted and streamed.
  - `detect.py` sandbox settings from CI + manifests; `projdocs.py` existing docs for onboarding.
  - `overseer/` the chat agent, the *elephant* (docs/OVERSEER.md): Claude Agent SDK turns resumed per
    conversation, a Docker dev box per conversation; *goldfish* tasks are pipelines with a `task:` block
    (`tasks.py`), plan and delivery gates in `tools.py`, project checks in `checks.py`, reports and the
    Telegram bridge (`reports.py`, `telegram.py`); `goldfish.py` (factory/) is the `engine: box` agent step.
    Workflows in `skills/overseer/`.
  - `assistant.py` setup assistant (tool cards, approval before any action); `github.py`;
    `connections.py` third-party API connections; `mock.py` offline provider.
- `pipelines/*.yaml` — pipeline definitions; `prompts/` — Jinja prompts; `skills/` — skills
  (`skills/vendor/` installed by `scripts/install_skills.py`, not versioned).
- `config/` — `models.yaml` (role → model, fallbacks), `limits.yaml` (budgets, sandbox).
- `web/` — Vite + React 19 + TypeScript panel (dark TUI style), built into `web/dist`.
- `data/` — runtime only (DB, keys, cloned repos, runs, worktrees). Never commit it.

## Commands

```sh
python3.11 -m venv .venv && .venv/bin/pip install -e '.[dev]'
(cd web && npm ci && npm run build)          # tsc -b + vite build
.venv/bin/python -m factory serve --port 8765 # panel on http://127.0.0.1:8765
.venv/bin/python -m pytest -q                 # tests run in mock mode with a temp data dir
.venv/bin/python scripts/brand_assets.py [new.png]  # logo + favicons from assets/brand source
```

`FACTORY_MOCK=1` (or "Simulazione" per run) uses the offline mock provider: no cost.

## Rules

- **Generic, never project-shaped.** Behaviour comes from generic sources (the project's CI,
  manifests, its own docs, the pipeline definition). Do not add rules, defaults or placeholders
  modelled on one example project.
- **Third-party code runs only in the Docker sandbox** (`sandbox.run`, `--network none` after the
  prepared install), or in an external demo environment the user declared for the project and marked
  disposable (planned F1.19: SSH key generated and held by the factory, never seen by agents; every
  command a run event). Agents never write to production connections. Secrets (API keys, tokens) never
  reach the browser, the model, logs or URLs.
- **Nothing is left behind.** Start subprocesses with `procs.spawn` and wait with
  `procs.communicate` (kills the process tree on timeout/cancel); register containers in
  `procs.CONTAINERS` and label them with `procs.LABELS`; remove worktrees with
  `janitor.release_workspace`. Long work outside a run is a job (`Jobs.start`), so the panel can
  show and stop it.
- **Everything visible.** Background work publishes progress (job or run events); the UI must show
  what the portal is doing after navigation or reload.
- **Costs.** New LLM work goes through `LLM` / `RunBudget`; respect per-run and global caps.
- Code, comments, commits and docs in English; UI copy in Italian.
- After backend changes run `pytest -q`; after frontend changes `npm run build` in `web/`.
  Restart the panel to load backend changes.
