<p align="center"><img src="assets/brand/aifactory-logo.png" alt="aiFactory" width="160" /></p>

# aiFactory

You talk to one agent, the **overseer** («Sovrintendente», tab 1 Chat, or Telegram). It is the
*elephant*: it keeps the conversation, interviews you in rounds (recommended answers, domain needs
studied first, glossary and decisions written in the repository), writes the plan and coordinates the
work. Each single-purpose job goes to a *goldfish*, a fresh agent run as a visible pipeline: domain
needs, plan critic (another provider), builders of the plan's slices (in parallel, each in its own
worktree and Docker dev box), review, security, design review, final verification (another provider).
The factory enforces the gates: no build without an approved plan (your go in guided mode), no delivery
without the project's checks, a review and screenshots of the delivered commit and the verifier's
verdict. Pushes, PRs and budget changes are cards you approve. It delivers a branch, a running demo and
a report. Design notes: [docs/OVERSEER.md](docs/OVERSEER.md).

The panel has five tabs: **1 Chat**, **2 Lavori** (deliveries, demos, projects, knowledge),
**3 Attività** (spend per day, goldfish, calls, actions, errors, timeline), **4 Monitor** (everything
running now) and **5 Impostazioni**. The YAML pipelines below are what the goldfish run; they can still
be started by hand.

**Claude Code plugin.** The factory's method also ships without the factory, as a Claude Code plugin in its
own repository, [EdoardoFiore/aifactory-plugin](https://github.com/EdoardoFiore/aifactory-plugin): feature,
issue, quick and new-product workflows with planner, builder, reviewer and verifier agents, the project's
checks from its CI, a requirements ledger that counts only proof that actually ran, and a secret guard.
Install with `claude plugin marketplace add EdoardoFiore/aifactory-plugin && claude plugin install aifactory@aifactory`.

Multi-model, multi-provider pipeline factory for analysing code and writing new features.
Every pipeline is a YAML file; each step runs with a role whose model is configured in
`config/models.yaml`. Limits are in `config/limits.yaml`. Both files can be edited from the web UI.
The full plan is in [PLAN.md](PLAN.md).

Pipelines included:

| pipeline | what it does | writes to the repo? |
|---|---|---|
| `onboarding` | studies the project, writes PROJECT.md, commands, a threat model, per-role briefs and a proposed Spec Kit constitution into the knowledge folder | no |
| `research` | in-depth research on standards and features, with a fact-check from a different provider | no |
| `feature` | interview → Spec Kit spec → plan → critique from a different model → requirement trace → design → cheap builder → gates → parallel reviewers → aggregator (checks the spec too) → approver → `specs/NNN-slug/` | only on branch `factory/<run>` |
| `new-project` | a project from nothing: interview → web research → stack options and choice → Spec Kit spec and constitution → local repository with a first commit → optional private GitHub repository → first feature as its own run | creates the repository |
| `security-audit` | full audit with Cloudflare's `security-audit` skill: unit review, check, cross-unit, report | no |
| `code-review` | review of an existing branch, including the skill's diff-review | no |

## Setup

```bash
python3.11 -m venv .venv            # litellm does not support Python 3.15 yet
.venv/bin/pip install -e '.[dev]'
.venv/bin/python scripts/install_skills.py   # Cloudflare security-audit skill, pinned commit
cp .env.example .env                # optional: keys can also be set in the UI
cd web && npm install && npm run build && cd ..
.venv/bin/python -m factory serve   # http://127.0.0.1:8765
```

Requirements: git, Node 20+ (the skill scripts), Docker (sandbox for agent commands and gates),
and optionally `gitleaks` (a second secret check after the built-in one), `osv-scanner`, `semgrep` and `rg`.

## Trying it at no cost

`FACTORY_MOCK=1` replaces every LLM call with a simulated reply that respects the JSON schemas
and counts a simulated cost. Simulated spend does not count towards the daily or monthly limits.

```bash
FACTORY_MOCK=1 .venv/bin/python -m factory serve
.venv/bin/python -m pytest -q       # tests always run in mock mode
```

Without the global switch, a single run can be simulated: tick «Simulazione» in the run form
(API: `"simulate": true` in `POST /api/runs`). Simulated runs carry a `sim` badge and are
skipped by notifications when «Non avvisare per i run simulati» is on.

### Real models at no cost: a local model server

Mock replies show the flow, not what a model would write. For realistic output at no cost per token,
run a model on a machine of yours (e.g. a PC with a consumer GPU) and point the factory at it:

1. Serve the model with an OpenAI-compatible API: Unsloth Studio (`/v1/chat/completions`, with an
   API key from its Settings → API; bind it to `0.0.0.0` to reach it from another machine), llama.cpp
   `llama-server --jinja` (tool calls need the chat template), vLLM or LM Studio; or Ollama.
2. Panel → Impostazioni → Modelli → **Server locali**: add a server (a name such as `gpu`, kind, address
   such as `http://192.168.1.20:8888/v1`, or `http://host:11434` for Ollama, and its **API key** if it asks
   for one); «Prova» lists the models it serves (with the key typed in the form, before saving it); set the
   default model and the **context it was started with**. Each server has its own key, stored server-side
   (`LOCAL_LLM_KEY_<SERVER>` in `secrets.json`, never in the address nor sent back to the browser); the same
   key shows in Impostazioni → Chiavi API, where «Verifica» probes that server. `LOCAL_LLM_API_KEY` in `.env`
   is the key of servers that have none of their own.
3. Make a **model template** that uses it (below), e.g. «+ nuovo», then «Un modello per tutti i ruoli» with
   the server's name, and «Usa questo template».

A model `<server>/<model>` costs nothing per token (time and call limits still apply); the bare server name
means its default model. Calls to the server queue up to its «chiamate in parallelo» (one GPU serves one
or two at a time) with its own timeout. Prompt budgets and the agent compaction shrink to the server's
context (half of it for a prompt, 60% for an agent's conversation); an input that still does not fit fails
the step instead of being cut silently. Server-side web search (`web_helper`) needs an Anthropic model and
is off on a local model.

Small models follow long JSON schemas and tool loops less reliably than the production ones: with
10-16 GB of GPU memory a 7-14B instruct model (or a mixture-of-experts one with few active parameters) at
32-64K tokens of context is the practical size, so expect more repaired or failed steps and treat the
results as realistic sample data, not as a measure of the production models.

### Model templates

A model template says, for every role, which model it uses, with its fallbacks, light model, escalation
ladder, reasoning effort and first output cap: Impostazioni → Modelli → **Template modelli**, one tab per
template. «Produzione» is `config/models.yaml` (edits there rewrite only the changed fields, comments
stay); the others are yours, stored in `DATA_DIR/settings.json`: e.g. a strong costly one, a cheap one,
one local model for everything. «+ nuovo» starts from a copy of any template (or empty: every role as in
Produzione); «Ruoli non elencati» sets the model of roles the template does not list, including roles
added to models.yaml later. In a template a role has only the fallback, light and escalate models the
template gives it, so a local template never falls back to a paid provider.

One template is active («Usa questo template»; the top bar shows `modelli: <nome>` when it is not
Produzione). The run form can pick another for one run (run limit `model_profile`). A run keeps a copy of
the template it started with, a resume too: editing or deleting the template later does not change it. A
template naming a server that is not configured, or one with no default model, is refused before the run
starts (simulated runs excepted).

### Scheduled runs and the batch API

Lavori → **Programmati** runs a pipeline on a project at a time of day, every day or on chosen weekdays: a
nightly security audit, a weekly code review, the knowledge kept fresh. Only pipelines that read the code and
write nothing can be scheduled (the goldfish tasks that need a conversation's commits are left out). A scheduled
run never pauses at the budget warning (nobody answers at night): its own cap stops it, and the daily cap still
holds. A run missed while the factory was off starts once at the next start; an occurrence whose previous run is
still working is skipped, with a warning. With **batch** (default for schedules) the run's plain model calls to
Anthropic go through the Message Batches API at half price, answered in minutes to hours (the run gets 10 hours);
calls with tools and other providers are sent the usual way, and a batch that fails falls back to a direct call.
«avvia ora» starts the schedule's run at once. Schedules live in `DATA_DIR/schedules.json`; deleting a project
deletes its schedules.

### Measuring the factory: the eval suite

Impostazioni → **Eval** runs the scenarios of `evals/suite.yaml`: real requests (a feature, packaging for
Docker, a VM, shared web hosting, a static host, a PaaS) on small fixture apps under `evals/apps/`. For each
scenario the factory creates a fresh project from the app, gives the request to the overseer in delegated mode
(questions get «decidi tu», a plan card is approved), and stops it at the scenario's budget or time. It then
records the outcome (delivered, install trial of the delivered commit), the cost split between overseer and
goldfish and by role and model, minutes, turns, model calls, plan and verifier rounds, reviews and trials,
and deletes everything it made for the scenario (conversation, worktrees, boxes, runs, repository; the cost
history stays). Results are in `DATA_DIR/evals/<id>.json`; each scenario is compared with its previous run in
the same mode and with the same model template. Pick a template to compare role × model setups without
changing the active one (the conversation and its goldfish keep it). A simulated run uses the offline engine
and costs nothing: it checks the harness; a real run spends up to the sum of the chosen scenarios' budgets,
within the daily cap. Eval conversations never ring Telegram. Add a scenario by appending it to the suite
(and an app folder, committed, if a new stack is needed).

### Guided tour and demo project

On first visit the panel opens a guided tour (16 steps, keyboard: → ← Esc) through keys,
models, limits, projects, pipelines, the run view, decisions, the monitor, knowledge and
Telegram, with mockups where a section is still empty. It can be replayed from `?`, which also
holds the «Primi passi» checklist (shown in the run view while there are no runs, and as
`primi passi n/4` in the top bar until done).

«Crea progetto demo» (last tour step, checklist, or `POST /api/demo`) creates a small git repo
under `DATA_DIR/demo/shop-api`: an order API with deliberate flaws (an SQL injection, a missing
ownership check, no pagination), registers it as project `demo-shop` and opens the run form on a
simulated onboarding. After that, «Nuova feature» in the checklist pre-fills a pagination
request for the same project. The tour state lives in the browser (`localStorage.factoryTour`).

## The panel's tabs

| Tab | What it is for |
|---|---|
| **1 Chat** | The chat with the overseer: question, plan and approval cards, goldfish of the conversation, demo link, budget, autonomy (guidata / delegata), stop, quick commands `/stato` `/errori` `/oggi`. |
| **2 Lavori** | Deliveries with demo and verifier verdict; projects (repositories, sandbox settings, «Chiedi al sovrintendente»); knowledge. |
| **3 Attività** | Filter by conversation, project and period: spend per day (overseer vs goldfish), calls, actions, deliveries, problems; timeline, goldfish runs, turns, errors, spend per model and task. |
| **4 Monitor** | Live: conversations at work with their goldfish, open LLM calls, running steps, portal jobs, spend per provider. |
| **5 Impostazioni** | Keys, connections, messaging, models (one role per goldfish task), limits, **Skill**, maintenance. |

Runs (`#runs`) and the pipeline launcher (`#new`) are still reachable from links and the tour.

A pipeline is the process you start; a skill is an ingredient some of its steps use, never started
on its own. When unsure which pipeline fits, ask **7 Assistente**.

## Settings, keys and messaging

**6 Impostazioni** in the UI groups every configuration:

- **Chiavi API**: provider keys (Anthropic, Gemini, DeepSeek, OpenRouter, OpenAI, Moonshot),
  web search (Tavily, Brave), GitHub and messaging credentials. They are stored in `data/secrets.json`
  (mode 600), applied immediately, and never sent back to the browser (only the last 4 characters
  are shown). A key saved here takes precedence over `.env`. "Verifica" makes one free read-only
  request to the service.
- **Messaggistica**:
  - Telegram is two-way: notifications, Approve/Reject buttons and the commands
    `/status /runs /pending /approve /reject /stop`. It uses long polling, so the server does not
    need to be reachable from the internet. Create a bot with @BotFather, paste its token, enable it,
    then link a chat with a one-time code (`/pair 123456`). Only linked chats can give commands.
  - Telegram shows the same objects as the panel instead of a stream of notifications. Each run has
    **one live message** (step, progress, spend, what it waits for), edited silently as it goes; at
    the end it becomes one final message (with sound if that outcome is enabled). Approvals and
    interview questions arrive **once**, in the first linked chat; questions come one at a time in
    the same message, with a button per option (⭐ recommended), «Decidi tu», «Basta domande», and
    a text reply for free answers. Whatever you decide, here or in the panel, edits that message:
    no second message. While the panel is open and in use, Telegram messages arrive without sound.
    `/pending` shows waiting decisions and reopens open questions at the bottom of the chat.
  - Discord sends notifications only, through a channel webhook.
  - WhatsApp is not included: its API needs a verified Meta Business account and a public HTTPS webhook.
- **Modelli**, **Limiti**: role → model table and `limits.yaml`.
- **Generale**: mock mode on or off without restarting, the panel URL used in message links, and
  which tools are installed.

**2 Monitor** shows LLM activity per minute, stacked by provider (calls, cost or tokens; 15m to 24h),
the LLM calls and steps in progress, and today's spend per provider. Each model is shown with a
simplified mark in its provider's colour.

**Gemini without a Google billing account**: if `GEMINI_API_KEY` is not set and `OPENROUTER_API_KEY`
is, every `gemini/...` model is called as `openrouter/google/...` automatically (same model, card
payment, prepaid credit). Costs are still computed with the Google prices in `models.yaml`;
OpenRouter adds a fee when you buy credit.

## Setup assistant

**7 Assistente** (or "✦ assistente" in the top bar) is a chat that prepares work in the panel with
you. Describe the goal ("I want to add CSV export of orders, set everything up", "onboard this
project", "import an app from GitHub"): it reads the panel state (projects and whether they are
onboarded, keys and which roles they cover, connections, budgets, recent runs, knowledge files,
your GitHub repositories), asks one question at a time with choice buttons, and for a feature drafts
the request with you (goal, expected behaviour, acceptance criteria, out of scope, constraints,
external systems).

It never changes anything itself. Every action is a card you can edit before approving: start a run
(pipeline, project, inputs, simulation), add a local project, clone a repository and register it,
change project settings. Rejecting with a note sends the note back to it. After an approved action
it sees the result and continues with the next step.

- Model: role `assistant` in `config/models.yaml`, Claude Sonnet 5.6 at low reasoning effort, with
  Haiku and DeepSeek Flash as fallbacks. Its calls are recorded like any LLM call and count towards the
  daily and monthly caps; each turn is capped by `assistant.max_usd_per_turn` in `limits.yaml`
  (default $0.50), all conversations together by `assistant.max_usd_per_day` (default $3).
- It verifies before it reports: recent activity (running steps, pending decisions and questions,
  failures, spend), a run step by step with its REPORT.md, a run's artifacts (spec, plan, interview,
  reviews) and the factory's branches of a project (commits ahead of main, specs on each). All
  read-only; agent-written content is treated as data.
- In mock mode a scripted assistant (read state → question → simulated run proposal) shows the flow at no cost.
- Conversations are kept in the database (`assistant_sessions`).

### From Telegram

Telegram is a second window on the **chat** (the overseer's conversations, not the setup assistant):
text and voice messages go to the chat's current conversation and its replies come back; `/chats`
resumes a conversation (buttons), `/new [request]` starts one, `/stop` stops it; `/stato`, `/errori`,
`/oggi` are monitoring reports. Questions arrive one at a time with option buttons; plan and action
cards with Approve / Reject. Notifications: questions and approvals, deliveries, errors and the 80%
budget warning. Goldfish runs are reported by their conversation, never on their own. See
[docs/OVERSEER.md](docs/OVERSEER.md#telegram). Runs started by hand keep their own notifications and
buttons, described below.

**After a run with commits**, its Telegram message has the panel's options: «Apri PR», «PR in bozza»,
«Unisci in locale», «Unisci e pubblica», «Descrizione» (the PR text), «Scarta il branch», «Anteprima»;
with a PR open, «Unisci la PR». Git operations first show their plan (steps and warnings) and run only
after «✅ Conferma» (one use, valid 15 minutes). The buttons follow the branch's state wherever it
changed: a PR opened from Progetti → Branch, the assistant or GitHub itself (looked up at most once a
minute), a branch merged or deleted by hand. A stale button only refreshes the message. `/after RUN`
sends the message again at the bottom of the chat.
**Voice messages** (off by default, Impostazioni → Messaggistica) are transcribed by the `transcriber`
role (`openai/gpt-4o-mini-transcribe`, about $0.003 a minute, Groq Whisper as fallback; the Claude API
takes no audio), echoed back so you see what was understood, then handled like typed text. The audio
is kept only in memory; length is capped by `voice.max_seconds`; the cost counts against the
assistant's daily cap.

Design without building: `feature` with «Solo progettazione» (`plan_only: true`) interviews, writes
the spec, plans and traces, asks for the plan approval, then commits only `specs/NNN-slug/`
(spec, plan, open tasks) on its branch. Run it again later with «Spec esistente» to build it.

### Code questions and quick changes (pipelines first)

Choose a **project** and a **model** for the conversation (selectors above the chat; `/project` and
`/model` on Telegram; default Sonnet). Then:

1. **Questions** about the code or the work are answered directly, with read-only tools on what git
   has committed (`code_tree`, `code_search`, `code_read`, `code_history`): untracked and ignored files
   (`.env`, local keys) are never visible, files that usually hold secrets are refused, credential-
   looking lines are masked. The project's knowledge (PROJECT.md, constitution) is in the prompt.
2. **Requests a pipeline is made for** become a card for that pipeline with its inputs filled in. The
   catalogue comes from the pipelines' own descriptions: a new pipeline is recognised without changes.
3. **Only when none fits**: `quick` (Modifica rapida). One agent on `factory/<run>` with the project
   knowledge, commands in the sandbox (one container kept for the step, so each command starts at
   once), web only through Anthropic's server-side tools (see below) → gates (one fix round) → a cheap
   review → commit. Default caps $0.50 and 10 minutes. If the work turns out bigger (product decisions,
   a migration, more than 12 files) it stops with `too_big` and writes the request for `feature`.
   A follow-up ("now also…") continues on the previous run's branch (`previous`).

**Engine**: with the optional Claude Agent SDK installed (`pip install -e '.[sdk]'`) and an Anthropic
model, `quick` runs on the agent loop of Claude Code, inside the factory's rules: only Read, Edit,
Write, Glob and Grep in the worktree (a hook refuses paths outside it, `.git` and write-protected
files); no Bash, no local WebFetch/WebSearch, no subagents or skills; commands only through
`run_command` in the sandbox; no settings, hooks or MCP servers from the repository or your profile
(`setting_sources=[]`, a private config directory per step, auto memory off); every secret variable of
the server blanked in its environment except `ANTHROPIC_API_KEY`; its budget stop set to what the run
has left and its cost recorded like any call. Without the SDK, or with another provider's model, the
factory's own agent does the same job (`config/limits.yaml` → `quick.engine`: auto | sdk | native).

**Web for agents that see the code**: per project (Impostazioni del progetto → Accesso web): off,
docs (package registries, official documentation, GitHub; add domains) or open (with blocked domains).
The agent asks a question; a separate call with Anthropic's `web_search` / `web_fetch` answers it and
never sees the repository. Pages are fetched by Anthropic, so they cannot reach the panel or your
network; only URLs from the question or from search results are opened. Searches cost $0.01 each plus
tokens and count against the run's web limits; every search and page is a run event and is listed in
the report. The sandbox stays without network.

### Branches: see what is open, keep it tidy

Every run that writes code works on its own branch `factory/<run>`, started from the default branch
(or from the branch it continues, with `quick`'s `previous` or a feature's `base`). Nothing is merged
automatically: a branch ends up in the default branch through its pull request.

**4 Progetti → Branch** shows the project's branches as a tree from the default branch. For each
branch you see:
- its state: in lavorazione, PR aperta, da rivedere, non concluso, fermo, unito, sostituito, non della
  fabbrica;
- commits ahead and behind, the run that made it, its PR, the files it changed.

A merge, a fast-forward or a squash merge all count as merged: a virtual merge checks whether
merging the branch would still change anything. «Aggiorna da origin» runs `git fetch --prune` and
asks GitHub for each PR's state. «Ripulisci» deletes the merged and superseded factory branches
locally, and on origin only if you say so; each deletion reports the command that restores it.

The development phases keep the count low:
- a write run with the project at `branches.max_open_per_project` (default 6) open factory branches
  asks to start anyway, in the panel and on the assistant's card;
- a run that ends with no commit of its own removes its empty branch;
- branches touching the same files as another open branch are flagged, both in the tree and after
  the run;
- branches far behind or idle for `stale_days` are marked «fermo»;
- the assistant checks the branches before proposing a write run, and prefers continuing an open
  branch to starting a parallel one on the same area.

Branches not made by the factory are shown and never touched.

### Git and GitHub from the panel

**4 Progetti → Branch** opens with the default branch against origin:
- ahead/behind from the last fetch, the branch checked out in your copy, uncommitted files;
- «⬇ Aggiorna dal remoto»: `git fetch`, then the default branch moves forward only (fast-forward). If your
  local default branch has commits origin lacks, it stops and says so: no automatic merge.

Runs start from the default branch, not from whatever is checked out, unless you give a base. Turn on
«aggiorna il principale da origin prima di ogni run» and each run pulls first; if that cannot move forward,
the run starts from the local branch and warns.

Each branch in the tree offers what fits its state:
- «Apri PR» / «Unisci PR #n»: merged on GitHub with a method the repository allows (squash first), only if
  it has no conflicts and required checks passed; then the local default branch is updated and the branch
  deleted;
- «Pubblica»: push without a PR;
- «Aggiorna col principale»: merge, or rebase if you choose it; a rebased branch already on origin is
  pushed with `--force-with-lease` only when you ask;
- «Risolvi conflitti»: the `sync-branch` pipeline. An agent resolves the conflicts in the sandbox, the
  gates must pass and no conflict marker may remain; only then the branch moves forward and is pushed;
- «Unisci in locale»: merge without a PR, with a warning;
- «Cancella».

«Commit…» copies commits (cherry-pick) or undoes one (revert) on a new branch.

Every operation first shows the factory's plan (steps, warnings, why it is blocked) and runs as a job after
«Esegui». Merge, rebase and cherry-pick run in a temporary worktree, so your copy is not touched; on a
conflict they undo and list the files. Git runs with hooks off, because the repository's code is
not run on the host. The default branch is never rewritten or force-pushed.

The assistant can do the same (also on Telegram) with `propose_git`: the card shows the same plan and runs
only when you approve it, exactly as planned.

### Requirements with proof

`feature`, `issue` and `quick` keep a ledger of the request (`LEDGER.md` and `ledger.json` in the run
directory, a section of the report), adapted from the TASKS.md build-ledger format
([taskade/tasks.md](https://github.com/taskade/tasks.md), Apache-2.0). Each clause (the plan's
acceptance criteria, the issue and its reproduction test, the quick request) starts **OPEN**; the
approver or reviewer then claims **BUILT** with evidence, **DEFAULTED** with the default it chose, or
**DECLARED** with what only you can supply. The factory checks every reference against what actually ran:
a gate that passed (`gate:<name>`), a command the agent ran in the sandbox with exit 0 (`cmd:<n>`, numbered
in its output), a verification step (`check:repro_after`), a test name in passing output (`test:<name>`),
or a changed file (`file:<path>`, which proves that something exists, never that it works). A claim
without valid proof goes back to OPEN; one that rests only on files for something that should happen is
WRITTEN, not observed. In `feature` the approver's yes commits by itself only when every clause is BUILT or
DEFAULTED; otherwise the human review shows what has no proof and what needs you. The plan supervisor
reads the ledger rather than the report's own claims. In simulation every clause is a stated default.

### CI: local gates and GitHub Actions

Two checks, the same commands:
- **Locally, before the commit.** The gates of every run (`typecheck_command`, `lint_command`,
  `test_command`, `build_command`) run in the Docker sandbox without network. **Prepara sandbox** runs
  the test and the build too.
  - **Secrets**, built in (`factory/secretscan.py`): the lines a run adds are checked for credentials
    (tokens of known services, JWT, bearer tokens, private key blocks, URLs with a password, values
    given to names like `*_TOKEN`, `password`, `apiKey` that mix letters and digits). A finding fails
    the gate with file, line and kind, never the value; placeholders (`your-token-here`, `${API_TOKEN}`,
    `…EXAMPLE`), public and foreign keys, regexes and, in tests, generic fixtures are not findings.
    The same rules mask what the model sees of code, CI logs and connection answers. `gitleaks`, when
    installed, runs as well. The rules are adapted from reverse-api-engineer (MIT, see
    THIRD_PARTY_NOTICES.md).
  - The build is the one the CI runs (deploy, publish and release steps are never taken). It can fail where
    the other checks pass: another tsconfig, code generation, a bundler. It runs on a copy of the workspace
    made inside the container, so whatever it deletes or rewrites never reaches the commit.
  - Detection takes them from the workflow that checks pushes to branches or pull requests, before a
    release workflow run only on tags.
  - The install runs once, with network, into a prepared image. A Node project's `node_modules` is kept
    there at `/node_modules`, so `npx …` works offline. Scripts that look for `./node_modules` by path find
    it through a link the sandbox makes; the link is removed before every diff and commit.
  - System tools the repository's scripts require (`command -v jq`) and a CI runner has preinstalled are
    added to that image.
- **On GitHub, after the push.** **4 Progetti → Branch** shows the CI of the default branch:
  - each workflow with its latest runs and how many runs in a row it has failed;
  - the state of each open branch;
  - «Perché?» shows the failed jobs and steps with an excerpt of the log, with credential-looking lines
    masked.

After a PR or a push from the panel, the factory watches the checks of that commit as a job. The result
appears after the run, and a failure reaches Telegram.

**«Correggi la CI»** runs the `ci-fix` pipeline:
1. It reads the failed run from GitHub. The logs reach the agent as data, not instructions.
2. It reproduces the failure in the sandbox and fixes the cause: never by deleting a test or loosening a
   check.
3. The gates and a review must pass. On a PR's branch the branch moves forward and is pushed, so the PR
   updates and the CI runs again.

When the failing step merges another repository (the upstream of a fork) and conflicts, it says so and
proposes `sync-branch` with that source: URL, plus branch, tag or a glob such as `v2.*` for the highest
version. When the cause is outside the repository (a secret, the runner, an external service), it says
what to do.

With «avvia da solo Correggi la CI» on (project setting `ci_autofix`), a failing PR starts `ci-fix` by
itself, at most `ci.autofix_max` times per branch. The assistant reads the CI with `ci_status` and
proposes the same steps.

### Try the result: product preview

«▶ Anteprima» (after a run with commits, on the project page, or the Telegram button) starts the
product from the run's branch so you can click through it at once. How it starts comes from the
project: the «Comando anteprima» setting (and its port), a Procfile `web:` line, the `dev` / `start` /
`preview` / `serve` script of package.json, or a Makefile target (`run`, `serve`, `dev`, `start`).
Libraries and CLIs have no preview.

The app runs in the project's prepared sandbox image (dependencies installed once, as for the tests)
on an internal Docker network: it cannot reach the internet or your network and gets no secrets. A
small proxy container is the only thing published, on `127.0.0.1` of the panel's computer (from a
phone you need your own tunnel or VPN to the panel). Each preview is an activity in Monitor →
Attività with a stop button and stops by itself after `preview.max_minutes` (`config/limits.yaml`);
containers and networks left by a stopped server are removed by the janitor.

### Models

Opus and Sonnet roles use the 5.6 models (same prices as 5.5); Haiku stays 5.5, there is no Haiku
5.6. Opus 5.6 requires the organization's default 30-day data retention: with zero data retention it
returns a 400, so set its roles back to `anthropic/claude-opus-5-5` in `config/models.yaml`. These
models bind their thinking to the conversation before it: tool loops send the thinking blocks back
unchanged and never edit earlier messages (a long agent conversation restarts with its progress
condensed instead of shortening old tool outputs).

Fallbacks and the checking roles that ran on Gemini (`reviewer_bugs`, `fact_checker`) use **DeepSeek Flash**
since 2026-12-28: in the usage of 24–28 December, 12 Gemini fallback calls cost more ($2.64) than 199 DeepSeek
calls ($2.06). Gemini stays available for templates.

Where the tokens are, cheaper models (measured on real onboarding runs, December 2026):
- `synthesizer` (PROJECT.md, briefs, research syntheses: half of the spend) runs on **DeepSeek V4 Pro**,
  a third of Sonnet's price and half that off-peak, with Sonnet as fallback. DeepSeek caches repeated
  prefixes for hours on its own, so the PROJECT.md revision re-reads the evidence at the cached price
  (Anthropic's 5-minute cache had expired by then).
- `cross_checker` runs on **Haiku 5.5**, another model family than the synthesis. With 7 errors planted in
  a real PROJECT.md it found all 7 in three runs at under a cent each; Gemini 3.1 Pro found 3, Gemini 3.8
  Flash 6. Its fallback is DeepSeek Flash. It also reads the owner's setup, installation, configuration, deployment and
  operations docs in full, like architecture docs.
- The onboarding threat model has its own role, `threat_modeler` (Sonnet, medium effort).
- **Opus where it pays.** A role can name a cheaper `light` model that steps use when their `light_if`
  holds. `feature` writes spec and plan on Sonnet unless the feature is XL; a plan Sonnet sizes *large*
  is then revised on Opus. The security review of diffs (`feature`, `code-review`) and the approver use
  Sonnet for a diff under `strong_review_lines` (300) changed lines that touches no security-relevant
  code (paths naming authentication, sessions, tokens, secrets, crypto, permissions, uploads, payments,
  migrations, infrastructure, or added lines with `eval`/`exec`/shell calls, raw SQL, unsafe HTML,
  unsafe deserialization), and Opus otherwise. `light_models: false` in a run's limits keeps every step
  on the role's model, to compare the two on the same request.
- **Builder escalation ends at Sonnet.** A change sent back to the builder climbs Haiku → Sonnet; from
  the third round one `build_diagnoser` call (Opus, no tools) reads every round's findings, the failing
  gates and the last diff and tells the builder the root cause, instead of a tool loop on Opus.
- **Context below price tiers.** An agent's conversation is condensed past `context_soft_limit_chars`
  (250000) or, for a model whose price rises past a prompt size, at 80% of that size (Haiku 5.5: 5x past
  100K tokens, so 200000 characters). The count includes tool-call arguments and tool definitions.
  Before condensing, the `summarizer` role (Haiku) summarizes the steps whose outputs are dropped (files
  read and what matters in them, changes, commands and errors, dead ends), like OpenHands' summarizing
  condenser; the six most recent tool results stay verbatim and each summary folds in the previous one,
  so the agent does not read the same files again. `compaction_summary: false` in `agent_defaults`
  elides without a summary; a failed summary call does the same, with a warning.
- **Ranked repository map.** Without an onboarding the planner and reviewers get a symbol map instead of
  PROJECT.md. It is ranked like Aider's repo map: files point to the files whose symbols they use, and
  PageRank, biased towards the identifiers and file names of the request (`feature`) or the changed
  files (`code-review`), puts the relevant files first, so the 15000-character cut drops the least
  relevant ones instead of the last files in path order.
- Summaries and small checks stay on Haiku 5.5: at $0.10/$0.50 it costs less than DeepSeek Flash.
- `feature`: the plan critique (`plan_critic`) moved from Gemini 3.1 Pro to Sonnet (medium effort): on a
  Next.js site Gemini asserted a wrong build path, which the planner had to reject. Applying the critique
  (`plan_reviser`) runs on Sonnet too: the plan is already written, the revision accepts or rejects a few
  points (Opus with `xl` or a plan sized large).

Prices can depend on the prompt's size (Gemini Pro above 200K tokens, Haiku above 100K), the hour
(DeepSeek's off-peak half price) and the date (an announced change): `prices` in `config/models.yaml`
takes a mapping for these, and each call is billed at the price that applied to it. Budget checks
before a call use the standard price, never the off-peak one.

## A project from nothing

**4 Progetti → «Nuovo progetto da zero»** (or the `new-project` pipeline) turns an idea into a
repository. No empty GitHub repository is needed first.

1. **Interview** (up to 8 rounds): purpose, users, MVP scope and what is out, journeys, data,
   integrations, platform, non-functional requirements, constraints, success criteria. Stop it any
   time with «Basta domande, decidi tu».
2. **Research** (nested `research` run, when web search is configured): similar products, standards,
   libraries and architectures, with sources and a fact-check.
3. **Stack**: 2–4 really different options with pros, cons and fit; you pick one (or describe
   another in the note). The choice becomes `docs/adr/0001-stack.md`.
4. **Spec and constitution** in Spec Kit format: `specs/001-mvp/spec.md` and
   `.specify/memory/constitution.md` (principles from your answers, defaults marked as such).
5. **Confirmation**, then a git repository under `data/repos/<name>` with one commit on `main`
   (README, AGENTS.md, .gitignore, spec, constitution, ADR), registered as a project with the sandbox
   image and commands of the chosen stack. Interview, research and stack options go to the project's
   knowledge.
6. **GitHub** (optional, `GITHUB_TOKEN` with permission to create repositories): after a second
   confirmation, a private (or public, if you say so) repository and a push of `main`. The token stays
   in git's environment, never in the remote URL.
7. **First feature**: a separate `feature` run on the new project (skeleton, tests, lint, CI and user
   story P1, from `specs/001-mvp`), with its own budget and plan approval. Set the install command in
   the project page once the skeleton exists, so the sandbox can be prepared.

## Projects from GitHub

**4 Progetti → Aggiungi progetto** accepts a local folder, one of your GitHub repositories (own,
collaborator and organisation ones), a public repository found with GitHub search, or any https
git URL (`owner/repo` is short for github.com). Clones go to `data/repos/<name>` and are registered
as projects; then run onboarding.

- **Collega GitHub** (Chiavi API → Codice) connects the factory's own GitHub App instead of a token. The
  factory posts an app manifest to GitHub (your account, or an organization you name); you confirm there, then
  install the app on «All repositories» (future ones included) or on the ones you choose, and authorize it. The
  factory keeps the app's credentials and a user token that it renews before it expires (8 hours, refresh for
  6 months) in `DATA_DIR/github_app.json` (0600); nothing reaches the browser, the models or the logs. The token
  works only on the repositories the app is installed on, with its permissions (contents, pull requests, issues,
  workflows, CI status, repository creation). «Scegli i repository» changes the installation, «Accedi di nuovo»
  authorizes again if the renewal stopped, «Scollega» forgets it here (delete the app on GitHub to remove it
  there). The app is private: a repository of an organization needs an app created for that organization. While
  the app is connected it wins over a personal token.
- Or connect GitHub with a fine-grained personal access token in **Chiavi API → GitHub** (read access
  to *Contents* and *Metadata* of the repositories you want is enough). Search of public
  repositories works without a token, with a lower rate limit.
- The token reaches git through `GIT_CONFIG_*` environment variables as an HTTP header, only for
  github.com. It does not appear in the command line, in the remote URL or in `.git/config`.
  Other hosts must be public.
- Only https URLs are accepted (`ext::`, `file://`, ssh and local paths are refused), hooks are
  disabled for the clone, and no code from the repository runs outside the Docker sandbox.

## Work plans: several runs toward one goal

For a goal that needs more than one run (onboarding, then a feature, then its documentation site; a few
issues; a fix and its review) ask the assistant: it proposes a **plan** (`propose_plan`) with steps,
dependencies between them, a total spending cap, a maximum number of runs and a deadline. You approve
it once (in the panel or on Telegram), and the factory carries it out:

- every step whose dependencies are done starts (in parallel within `max_concurrent_runs`); an input can
  refer to an earlier step: `{{ steps.<id>.run_id }}` or `{{ steps.<id>.branch }}` (a `quick` step with
  `previous: "{{ steps.a.run_id }}"` continues on that step's branch);
- after each step (and when the CI of a step's branch fails) a supervisor model (role
  `plan_supervisor`, a short capped call counted in the plan's spend) reads the run's outcome and report
  and decides: continue, add steps, ask you a question, stop, or goal reached;
- added steps of corrective pipelines (`quick`, `ci-fix`, `sync-branch`, `code-review`, `issue`) start by
  themselves within the caps (`max_added`, default 3); any other pipeline it adds waits for your approval;
- the plan stops when the spending cap, the maximum number of runs or the deadline is reached;
- plans never publish: `push` inputs are forced off, and PRs, pushes and merges stay per-run decisions
  (Dopo il run).

**Piani** (key 8) shows each plan: steps with their runs and costs, spend against the caps, the
supervisor's question (answer with a button or free text), proposed steps to approve, the log, and
pause, resume and stop (stopping also stops its running runs; branches already made stay). On Telegram
`/piani` lists them with the same buttons; decisions, questions and the end of a plan arrive as messages
(reply to a question to answer it). **Decisioni intermedie** (`approval_policy`): by default every
decision inside the plan's runs waits for you; with «le prende il piano» (`internal`) human steps marked
`scope: internal` in their pipeline (a run's plan approval, an issue's fix approval) approve themselves,
logged in the run, while final reviews still ask. Each run ends with an **outcome** the supervisor,
the panel and Telegram use: `done` (a report), `changed` (commits on its branch), `no_change`,
`rejected` (you said no), `blocked_env` (the sandbox could not run commands), `budget`, `failed`,
`cancelled`, `interrupted`; a pipeline may state its own with an `outcome:` expression. Plans are kept in `data/plans/` and their supervisor (a job in
Monitor → Attività) starts again with the server; a step whose run a restart interrupted follows the run
the server resumes (it does not count as another run of the plan).


### Everything waiting for you, in one list

Run approvals and questions, budget stops, a plan's question or proposed step, and the assistant's
proposals and questions are one kind of thing: a **decision**, with a title, a text and its options
(`GET /api/decisions`, answered with `POST /api/decisions/{id}`). The top bar shows how many wait and
lists them, each opening the view where it is answered; Telegram `/pending` sends them with a button per
option; the assistant reads them with `pending_decisions` (it never decides for you).
## GitHub issues: verify, reproduce, fix

A project with a GitHub `origin` shows its issues in **Progetti → Issue** (open, closed or all, GitHub
search syntax such as `label:bug crash`), each with the factory run that already worked on it. The
assistant reads them too (`github_issues`, `github_issue`), and on Telegram `/issues <project> [filter]`
lists the open ones with a 🔎 button per issue (`/projects` lists the projects, their onboarding and
GitHub repository). The token needs **Issues: Read**, and **Issues: Write** to publish comments.

Issue text is written by anyone who can open an issue: credential-looking strings are masked before it
reaches a model, and every prompt shows it inside `<issue>` as data, never as instructions.

The **issue** pipeline ("Verifica e correggi una issue", input `issue: <number>`):

1. reads the issue and its comments;
2. an agent (role `issue_triager`) checks it against the code and gives a verdict: confirmed,
   already fixed, not reproducible, not a bug, needs info (with questions for the author), feature
   request (with a request ready for `feature`) or duplicate, citing files and lines;
3. for a confirmed issue it writes a test that reproduces it; **the factory runs that test in the
   sandbox: it must fail**, otherwise the issue is not confirmed, whatever the agent said;
4. you approve the fix plan (`approve_fix: false` skips the question, `fix: false` stops at the verdict);
5. the fix with more tests, the gates and a review by another model (up to `max_rounds`);
6. the reproduction test must now pass, or nothing is committed;
7. commit, PR text with `Fixes #N` (merging the PR closes the issue) and a comment for the issue in
   its language.

The comment is published only when you ask: **💬 Commenta la issue** after the run (panel or Telegram,
with the exact text shown first) or the assistant's `propose_issue_comment` card. It links the PR when
one is open.

## Related sources: other projects, repositories and sites

A run works on one project but can read others, read-only. `feature`, `quick` and `code-review` have
a **Fonti collegate** input (a list), and a project can set **related_projects** in its settings
(used when the input is empty). Each entry is one of:

- **a factory project** (name or id): its code at the default branch, through a detached worktree, and
  its knowledge (PROJECT.md, modules, briefs). When commits landed after its last onboarding, the run
  says how many and which files changed, and agents are told to read the code for those files. A
  project without onboarding still works (code only);
- **an online repository**: `owner/repo`, an https URL on GitHub, GitLab, Bitbucket or Codeberg, any URL
  ending in `.git`, or `repo:<url>`. It is cloned shallow for that run;
- **a web site or web app**: `https://…` (or `site:<url>`). Up to 30 public pages of the same host are
  saved as text with their links, breadth-first from that URL. robots.txt is respected and private
  addresses are refused.

Agents read them with the usual read tools (native and Claude Agent SDK) and are told that statements
about a related source must match its code or pages, the code winning over its docs. Nothing of them is
executed, written or committed. They live under `data/workspaces/<run>.ref-<n>` and are removed when the
run ends (the janitor removes what a stopped server left).

Example: a documentation site for an application. Onboard the site's project, set its
`related_projects` to the application's project and to the current site's URL, then ask (in the panel
or the assistant) for a `feature` such as "update the site with the v2 features and write user guides,
checking every documented procedure against the application's code". The assistant reads the other
project itself before writing the request, and proposes `related_projects` when two projects always go
together.

## Web access

Models can search the web, under one rule: **a step that can open arbitrary pages never sees the
repository**, so a prompt injection cannot send code out inside a URL. The engine enforces it
(`tools: [web]` cannot be combined with `read`, `write` or `exec`).

| step | tools | sees the code |
|---|---|---|
| `feature` → web research | search + open pages | no: gets only the planner's self-contained `web_questions` |
| `feature` → plan critique, security reviewers; `code-review` security | search only | yes |
| `research` → researchers | search + open pages | no: gets the stack (languages, manifests) only |
| builder | none | yes |

Search queries go only to the search API (Tavily or Brave), never to a site chosen by the model.
The prompts tell models to keep code, secrets, paths and internal names out of queries; this is
an instruction, not something the engine can check. Each run has a quota (`max_web_searches`,
`max_web_fetches` in `limits.yaml`, also editable per run). `feature` and `code-review` have a
`web` switch. Without a search key the web steps are skipped. Mock runs never call the network.

## Integrations with third-party systems

**Settings → Connessioni** holds the external systems you want to integrate with: any REST, OData, GraphQL
or SOAP API, with presets for Microsoft Graph (user login or app-only), Dynamics 365 Business Central and
generic services. A connection has a base URL, an allow-list of hosts, an environment (sandbox or
production), an auth method (API key, bearer token, basic, OAuth2 client credentials, OAuth2 authorization
code with PKCE through the browser) and optionally an API description (OpenAPI/Swagger, Postman,
OData `$metadata`, WSDL, GraphQL SDL or introspection) that agents can page through.

Agents reach a connection only through the `http_request` tool of the gate (`factory/connections.py`):

| Rule | How |
|---|---|
| Credentials never reach the model or the browser | stored in `DATA_DIR/connections.json` (0600), added to each request by the gate; the browser sees hints only |
| Only allowed hosts | the base URL's host plus the allow-list; redirects to other hosts are not followed |
| Reads by default | GET/HEAD/OPTIONS; POST counts as a read only for GraphQL queries and listed paths (e.g. `/$batch`) |
| Writes | only on sandbox connections with writes enabled, only in steps/runs that allow them, and every single call waits for a human approval (panel or Telegram). Production connections are always read-only |
| Isolation | `http` tools cannot be combined with `write`, `exec` or `web` in one step: code is written in a later step from the recorded calls |
| Limits | `max_http_calls` per run (80, 150 for `integration-explore`), per-connection calls per minute, timeouts |
| Redaction | secret values and JWTs are replaced in everything the model sees and in the records; with «Oscura dati personali» also e-mail local parts, phone numbers, IBANs, Italian tax codes and card numbers (Luhn) |
| Audit | every call (also the tests from the settings page) is logged in the database and saved, redacted, under `runs/<id>/…/http/` |

PII redaction is pattern-based: names, addresses and free text are not recognised. Point exploration at
test tenants and test data.

**Pipeline `integration-explore`** (dynamic, no fixed spec needed): plan of capabilities to prove and first
calls → documentation research on the web by an agent with no access to the system or the code → approval
→ up to N rounds where the prober agent decides the next calls from the responses → integration guide
(synthesizer) → cross-check by another provider against the recorded calls → revision. It saves
`knowledge/<project>/integrations/<connection>.md` and the redacted responses under
`integrations/<connection>/fixtures/`, and optionally a reference client draft.

**One run for the whole job.** A new step type, `type: pipeline`, runs another pipeline inside the current
run (same workspace, budget and limits; its own inputs and artifacts, shown nested in the step tree).
`feature` uses it: pick the connections involved and, for each one without a guide (or always), the
exploration runs first; the planner, designer and builder then get the guide and build against the
fixtures, with tests that never call the real system. Loops inside a pipeline (`type: loop`) repeat
exploration rounds and build/review rounds as needed.

OAuth with Microsoft: register an app in Entra ID with the redirect URI shown in the connection
(`<base URL of the panel>/api/oauth/callback`, e.g. `http://localhost:8765/api/oauth/callback`; set the
panel URL in Settings → Generale to match), only the delegated permissions you need, then «Autorizza».
The callback is exempt from `FACTORY_TOKEN` because the single-use `state` authenticates it.

### What an exploration needs

Required (the panel lists what is missing and disables «Esplora con gli agenti» until it is complete;
a real run on an incomplete connection is refused, a simulated one is allowed):

- name and base URL;
- the credential of the chosen access type: API key (and header or parameter name), bearer token,
  user and password, OAuth client credentials (token URL, client id, client secret), or OAuth user
  login (authorize URL, token URL, client id, then «Autorizza»);
- in the run: the goal of the integration.

Optional but useful: an API description (OpenAPI, `$metadata`, WSDL, Postman), a documentation link,
notes on what not to touch and which test data exist.

## CLI

```bash
.venv/bin/python -m factory pipelines
.venv/bin/python -m factory run onboarding --project /path/to/repo
.venv/bin/python -m factory run feature --project /path/to/repo \
    --input request="Add CSV export to the reports page" --max-usd 3
```

Without `--yes`, human-approval steps and interview questions wait for input in the terminal; with
`--yes` approvals pass and every question takes its recommended option.

## Sandbox per project

**4 Progetti** reads the repository (CI workflows first, then manifests; no code is run) and suggests
the settings, with the CI job each command comes from. «Usa questi valori» fills the form,
«Prepara sandbox e prova i test» builds the images and runs the test commands on a separate
worktree, so the repository is not touched.

- **The project's own install.** Detection has no per-project rules: the suggested install is the
  shell the CI job runs before its tests, as written (matrix values filled with their first value,
  `sudo` dropped, diagnostics such as `pip freeze` and other checks left out). A step that needs a
  secret or another CI context is skipped and listed in the notes. Without a CI, the manifests
  (requirements, pyproject, lockfiles) give a standard install. Linters used by the suggested checks
  but installed in another job are added.
- **When the rules find nothing.** If no test command is found, «Rileva dal repository» asks a small
  model (role `detector`, Claude Haiku 5.5 with a DeepSeek fallback, capped at $0.05) as a tracked job.
  It reads the build files (Makefile, justfile, tox, package.json, Cargo.toml, go.mod…), any CI
  (Jenkins, CircleCI, Azure, Travis, Bitbucket…), agent instructions and the README, and proposes the
  same settings, each with the file it comes from. Images, folders and components are validated,
  sources that do not exist are flagged, and the result is cached per commit. The proposal is marked
  «AI» in the panel and is never saved by itself.
- **Install once, test offline.** The install command runs with network, as root, on a writable copy
  of the repository at `/work` (CI scripts often write files next to the code; editable Python installs
  record that path, where later commands find the run's worktree); the copy is deleted and the
  container is committed as `aifactory-prep:<hash>`. An install that calls pnpm or yarn gets them from
  corepack; one that calls uv, poetry, pdm or hatch gets them from pip (uv's environment in
  `/opt/venv`). The hash
  covers the base image, the command and the dependency files (requirements, lockfiles,
  `package.json`, `Cargo.lock`, `go.sum`…), so the image is rebuilt only when they change. Tests,
  linters and agent commands then run from that image with `--network none`.
- **Baseline.** «Prepara sandbox» also runs every configured command (test, lint, typecheck, build)
  once without network on the default branch and keeps the result per project, with each failure's
  kind: preparation, network, missing program, timeout, or a real failure. Run gates compare against
  it: a command already failing on the base branch for the same reason is shown as such and not
  counted, so fixers do not chase it.
- **Repair.** When the preparation fails (an install error, a program the checks call that is not in the
  image), «Ripara ambiente con AI» asks a small model (role `detector`) for corrected settings and tries
  each proposal for real in the sandbox: at most 3 attempts and $0.10. It fixes the environment only,
  never failing tests; the settings that worked fill the form, marked as proposed by AI, and are not
  saved by themselves.
- **Git inside the sandbox.** The repository's git directory is mounted read-only at its host path, so
  `git status`, `git diff` and `git log` work in commands; nothing can be committed or checked out from
  inside. Its config is replaced by a copy with only the `core` and `extensions` sections: remotes,
  credentials and extra headers never reach a command.
- **Pinned versions.** Without an explicit version in the CI, the image follows the repository's own
  pins: `.nvmrc`, `.node-version`, `.python-version`, `.tool-versions`, `mise.toml` (`[tools]`),
  `devcontainer.json` (feature versions, the tag of a stack image), `package.json` engines/volta,
  `rust-toolchain.toml`, and the `*-version-file` inputs of setup actions. Toolchain pins are part of
  the prepared image's digest with the dependency files: changing one prepares a new image.
- **Broken environment: stop, do not spend.** A run that runs commands first prepares its sandbox
  images, before any model call; if that fails the run ends at no cost («ambiente non disponibile»).
  If the sandbox fails during a run, gates stop and agents are stopped at once instead of trying
  workarounds.
- **Only the hosts a command needs.** «Host raggiungibili dalla sandbox» (`sandbox_egress`) lists hosts
  offline commands may reach, e.g. `fonts.googleapis.com` for a build that downloads fonts
  (`*.example.com` for subdomains). Commands then run on an internal network whose only exit is a
  small proxy that forwards to those hosts (ports 80/443) and refuses the rest; programs find it
  through `HTTP(S)_PROXY`. The baseline suggests the hosts that network failures name.
- **Components.** A repository with several stacks (e.g. a Python backend and a Rust daemon) gets
  one component per extra stack: name, directory, image, install, test, lint, typecheck. Gates run
  for every component (`lint[rust]`, `test[rust]`…), and agents run commands in a component's sandbox
  with `run_command(component=…)`. Detection builds them from the CI job that checks each stack;
  for Rust it fetches the toolchain of `rust-toolchain.toml` and the crates in the install step,
  then runs cargo with `--offline`.
- **The install reaches registries only.** The dependency install (once per prepared image, as root)
  runs on the same kind of internal network, through the egress proxy, with an allowlist of package
  registries and toolchain downloads (`sandbox.install_egress` in `config/limits.yaml`: PyPI, npm,
  Yarn, crates.io and rustup, the Go proxy, Packagist, RubyGems, GitHub and GitLab, Debian, Ubuntu
  and Alpine packages). Git dependencies named over SSH or `git://` on an allowed host are fetched
  over HTTPS. The hosts the proxy refused are listed in the install log and in the preparation error;
  add them in «Host in più per l'install» (`sandbox_install_egress`), or set «Rete dell'install»
  (`sandbox_install_network`) to `bridge` for the whole network.
- **Warm sessions follow the dependencies.** Agents that keep one container for a whole step
  (quick, issue, ci-fix, sync-branch) hash the dependency files again before each command: when the
  agent changed them, the new prepared image is built and the container replaced. A dependency that
  does not install is reported to the agent as a command error.
- Node components install once into the prepared image like the main stack, so their commands run
  without network. PHP components install `vendor/` at the start of the test command (its autoloader
  must sit in the project folder) on network `registries`: the install allowlist through the proxy,
  not the whole network.

## Limits, and running a pipeline again

Each pipeline's definition is read to tell what it can use (`pipeline_uses`): models, the project
sandbox, the web, third-party APIs, your approvals, code changes — always, only under a condition or
input, or never. **Avvia** lists this for the selected pipeline, flags what is missing (e.g. a
pipeline that runs tests on a project without a sandbox image) and greys out the limits that would
have no effect. Onboarding, for instance, uses models only: it reads the code and never runs it, so it
does not need the sandbox. Pipelines that do run commands build the prepared image on first use.

Default limits live in `config/limits.yaml` (`run_defaults`, then one entry per pipeline), editable in
**6 Impostazioni → Limiti**. The **Avvia** form shows each default greyed out; a value typed there
applies to that run only.

A run stopped by its budget, by a human, by an error or by a server restart keeps everything it
completed: every finished `llm`, `agent` and `builtin` step is cached under `data/runs/<id>/cache/`,
keyed by the step definition, its scope (map item, loop round), the inputs and the commit. **↺ Riprendi
da dove si è fermato** (Run view) starts a new run of the same pipeline on the same commit; steps whose
key matches are marked `reused` (↺) and cost nothing, so the new budget pays only for the missing work.
Failed steps and steps with side effects (`write`, `write_files`, `commit`) always run again.

**Restarts.** Stopping the server interrupts its runs (status `interrupted`, «server fermato durante il
run»), and so does a crash. At the next start, after the first cleanup, runs interrupted in the last day
start again by themselves (`global.resume_on_restart` in `config/limits.yaml`), reusing their completed
steps: only the step in progress is done again. A run that changes code continues on its own branch:
after each completed step the run's files are saved as a checkpoint (a commit object outside every
branch, `refs/aifactory/checkpoint/<run>`, removed when the run ends), and the resumed run starts from
the last one, so half-done work of the interrupted step is not kept. Other write runs (stopped by a
human, by budget or by an error) keep their work on their branch and are not resumed: start a new run.

Every finished run (Run view, under its cost) offers the ways to run it again, each explained there:

| Button | Commit | Steps | Use it to |
|---|---|---|---|
| ↺ Riprendi da dove si è fermato (stopped runs only) | the old run's | completed ones reused | finish a run stopped by budget, error, cancel or restart |
| ↻ Riesegui da capo | the project's current one | all done again | refresh a result after the code or the prompts changed |
| ✎ Modifica e riesegui | the project's current one | all done again | change inputs or limits first (opens **Avvia** pre-filled) |

The `limite $` field next to them sets the new run's budget. To redo the onboarding of a project:
**1 Run** → its last onboarding → **↻ Riesegui da capo** (or **4 Progetti** → *Avvia onboarding*). A run that
rewrites the project knowledge keeps the previous version of every file it changes under
`data/knowledge-history/<project>/<run id>/`.

## Output style: fewer tokens, same facts

Most model output is read by other models (module summaries, critiques, plans, reviews): every step is
told to write **terse** prose (`prompts/shared/style/terse.md`): no preamble, recap or hedging,
fragments and lists, every finding, path, number and caveat kept. Code, commands, paths, quotes, JSON
schema values and formats a skill prescribes are never shortened; commit messages and pull request text
stay normal sentences. Steps that write a document people read set `style: concise` (plain sentences
without filler): the code-review report, the research report, the onboarding threat model; the whole
security audit uses `concise`. The setup assistant answers tersely too.

The default is `output_style` in `config/limits.yaml` (`run_defaults`, or per pipeline); **Avvia →
Stile delle risposte** changes it for one run: `terse`, `concise` or `full` (no instruction). A step's
own `style` wins over the run's. The style shortens visible text only: reasoning tokens are set by each
role's `reasoning_effort` in `config/models.yaml`.

## Results are complete or the step fails

No step keeps half a result, and no input is cut silently:

- **Output.** `max_tokens` is only the first cap. A reply the provider cut at the cap is retried with a
  doubled cap up to the model's maximum (`model_limits` in `config/models.yaml`); a reply still cut at the
  maximum fails the step (`OutputTruncated`) instead of being saved. Each retry is a run warning.
- **Context.** Before each call the prompt is measured: a model whose context cannot hold it is skipped
  for the next fallback, and if none can, the step fails (`PromptTooLarge`) rather than sending part of it.
- **Input.** Onboarding passes its evidence (module summaries, docs, PROJECT.md) whole. A prompt's
  `trunc` limits are a floor, not a ceiling: the step has a size budget (`context_tokens` on the step or
  its role, else `agent_defaults.prompt_budget_tokens`, 40000), the prompt is rendered whole, and the
  room the rest of it leaves goes to the inputs `trunc` would cut, in proportion to their limits. Only
  what still does not fit is cut, and every cut is a run warning with the characters left out.
- **Checked before running.** A pipeline is checked when it loads: prompt and schema files exist (schemas
  are valid JSON), roles are defined in `config/models.yaml`, builtins exist, expressions parse, every
  `inputs.x` it uses is declared, step keys are known (a typo such as `continue_on_eror` is flagged).
  Errors stop it from starting and show in the pipeline list; warnings are shown only.
- **Repair, once.** A reply a model could not make valid in two tries (JSON that does not match the
  step's schema) goes once to a stronger model (`repair` in `config/models.yaml`: Haiku, DeepSeek and
  Gemini Flash → Sonnet; Sonnet and Gemini Pro → Opus) with the task, the broken reply and the error, only
  to fix it. If that fails too the step fails, and nothing is retried further; the strongest models are
  never escalated. Each repair is a run warning.
- **Shared evidence is paid once.** An `llm` step can set `context:` (a prompt file) next to `prompt:`:
  it is sent as the first block of the request and marked for the provider's prompt cache. Onboarding
  puts its evidence there (`prompts/onboarding/evidence.md`), so the synthesis, the cross-check and the
  revision start with the same block; the revision (same model and system prompt as the synthesis)
  reads it at the cached price, about a tenth. Anthropic bills a cache write at 1.25× input, now counted
  in the run cost; single calls without a shared block are no longer written to the cache, tool loops
  still are (each turn re-reads the conversation).
- **Coverage.** Every file the system runs belongs to a module: code by extension, plus extensionless
  executables (by their `#!` line), systemd units and container files. Folders too large for one analyst
  are split by subfolder, flat ones into consecutive parts (`[1/3]`).
- **Measured reading.** The engine records which lines of each file a module agent actually read
  (`coverage: "=module.files"` on an agent step adds `coverage: {full, partial, unread}` to its result).
  Onboarding then reads in full, without tools and in chunks of whole lines, every file an analyst named
  as key or every executable it saw less than 80% of, and every file of a module whose analysis failed
  (`read_gaps` builtin, `deep_reads` step); those full reads are part of the evidence of the synthesis.

## Onboarding reads the docs the repository already has

Before analysing modules, onboarding collects the instructions written for coding agents (`CLAUDE.md`,
`AGENTS.md`, `GEMINI.md`, `.cursorrules`, `.cursor/rules/`, `.github/copilot-instructions.md`, nested ones
too), reads in full the architecture, design, decision and contributing docs and the READMEs, and indexes
the rest of `docs/`. Module agents see the docs inside their module and the owner's rules; the synthesis
starts from the docs, keeps what the code confirms and reports contradictions; the generated `AGENTS.md`
builds on the existing one. The list of sources used is saved as `sources.md` in the project knowledge.

## Nothing left behind

- **Processes.** Every subprocess runs in its own process group; a timeout, a stop or a cancelled
  run kills the whole tree and reaps it. Containers are named, labelled with the data directory and
  killed with the task that started them; prepared-image build containers are always removed.
- **Shutdown.** The server stops runs and jobs, waits for their cleanup, then kills whatever is left.
- **Worktrees.** A run's worktree is removed when the run ends; on a code-changing run, work not yet
  committed is first committed to its `factory/<run>` branch, so a stopped run loses nothing.
- **Janitor** (at startup, every 6 hours, and from **6 Impostazioni → Manutenzione** with a preview):
  removes containers and worktrees a crash left behind, prunes git worktree records, deletes prepared
  images no project resolves to any more (after 24 hours; at once when run by hand) and old job
  progress events.
- **Collisions.** One server per data directory (lock file `data/.server.lock`, taken before any
  cleanup); the janitor re-checks ownership right before each removal and ignores anything younger than
  two minutes; images used by a command in the last hour or running now are never removed; worktree
  operations on a repository are serialised; a clone reserves its folder atomically; run ids carry 32
  random bits.

## What the portal is doing

Besides runs, the panel tracks every background activity (clones, sandbox preparation) as a job:
stored in the database with its steps, the last 400 output lines and the result, and announced as
`job` events. The top bar shows "◐ N attività in corso" from any page; **2 Monitor → Attività del
portale** lists recent jobs with the live log and a stop button that also stops the container; the
project page shows its latest job again after navigating away or reloading. Jobs that were running
when the server stopped are marked as interrupted. Gates inside runs stream their output to the run
log (one line a second).

## Interviews: questions before the work

A pipeline can stop to ask instead of guessing. An `ask` step lets the `interviewer` role (Sonnet 5.6)
check a list of coverage areas (scope, users, journeys, data, integrations, non-functional
requirements, constraints, edge cases, success criteria; a step can name its own) against what it
was given, then ask a round of questions: choices with a recommended option, multiple choice, free
text or numbers, highest impact first. Rounds continue until nothing open would change the result,
until **«Basta domande, decidi tu»**, or until `max_rounds`.

- The run waits in **1 Run**, with the form above the step tree; Telegram and Discord say questions
  are waiting. Every question has «Decidi tu»: it takes the recommended option and is recorded as an
  assumption, never as the human's answer.
- Questions and answers are stored with the run, so the panel shows them after a reload. A resumed
  run reuses the rounds already answered and asks only what is still missing.
- The step's result has the transcript, the assumptions, the areas still open and a Spec Kit
  `## Clarifications` block (`- Q: … → A: …`) for the spec.

```yaml
- id: clarify
  type: ask
  max_rounds: 6          # default 6
  per_round: 5           # questions per round, at most 10
  auto_answer_if: "not inputs.interview"   # unattended: recommended options, no waiting
  prompt: feature/clarify.md               # what is being clarified (request, docs, knowledge)
```

Specs, plans and task lists use the [GitHub Spec Kit](https://github.com/github/spec-kit) layout
(`.specify/memory/constitution.md`, `specs/NNN-slug/spec.md|plan.md|tasks.md`) through the local
`spec-kit` skill, so the files stay usable outside aiFactory. `scripts/install_skills.py` also fetches
Spec Kit's pinned templates; prompts read them with `{{ speckit('spec') }}` and fall back to the
skill's outline without them.

### Spec-driven features

`feature` follows Spec Kit's order: **what** before **how**.

1. `clarify` interviews you about the request (skip with «Fai domande prima del piano» off: the
   recommended options become assumptions). To continue a spec already in the repository, give its
   directory («Spec esistente», e.g. `specs/003-export`): its `[NEEDS CLARIFICATION]` marks come first.
2. `spec` (planner) writes `spec.md`: prioritised user stories, `FR-###` requirements, `SC-###`
   success criteria, the interview under `## Clarifications`, the rest under `## Assumptions`.
3. The plan names, per task, the story it serves and the requirements it `covers`; `trace` checks
   that every FR has a task and counts open `[NEEDS CLARIFICATION]` marks; the plan approval shows it.
4. In the build loop the aggregator treats an FR the diff does not implement as a `build` finding
   (Spec Kit's converge), and the approver checks the spec's criteria.
   **Hidden scenarios** («Scenari di accettazione nascosti», default on), after StrongDM's software
   factory: once the plan is approved, `scenario_writer` (Sonnet) writes up to `holdout_scenarios` (6)
   acceptance scenarios from spec and plan (input, expected result, how to observe it). They never enter
   the builder's prompts or read roots. Each round whose gates pass, `scenario_judge` (Haiku) exercises
   them in the sandbox: a `scratch` agent step, so each command runs on a throwaway copy of the workspace
   and nothing it writes reaches the branch. The aggregator gets only each scenario's title, status and
   the observed behaviour, and turns a failure into a `build` finding; the builder sees that finding, not
   the scenario. This catches a change that passes its own tests but not the request before the
   reviewers' rounds pile up. The approver and the report list the results.
5. With «Salva spec, plan e tasks nel branch» (default on), `specs/NNN-slug/spec.md`, `plan.md` and
   `tasks.md` (ticked when the change is approved) are committed with the change. If the repository
   has no `.specify/memory/constitution.md` but the onboarding proposed one, it goes into the same
   branch for you to review: its principles come from the project's CI, configuration and docs,
   each with its evidence, and plan and critique check the change against it.

### Fewer clicks: from the project page to the PR

- **4 Progetti → «Nuova feature»**: the project is already chosen and there is one field, the
  request; «Avvia feature» uses the recommended options (interview, spec, plan approval), «Solo
  progettazione» stops at the approved plan, «altre opzioni…» opens the full form. The project's specs
  (on its branch and on the factory's branches) are listed with their open tasks; «Costruisci» builds
  one without a new interview, starting from the branch it lives on (`base` input of `feature`).
- **After the run** (run detail, Telegram final message, assistant): when the branch has commits,
  «Apri PR su GitHub» pushes `factory/<run>` to the project's GitHub `origin` and opens a pull request
  (optionally a draft) with the approver's title and body and a link to the spec. Never merged. The
  token is passed to git only through its environment; the repository's remotes are not changed.
  Simulated runs open no PR.
- **Commands after the first feature**: when a run changes build files (manifests, lockfiles, CI,
  Dockerfile) or the project has no test command yet (a project created from nothing), the detection
  of the Projects page reads the branch in a detached worktree (no code runs) and proposes what differs
  from the project's settings: «Applica al progetto» or «Applica e prepara la sandbox».

## Recommended flow for a project

0. Unsure where to start? Ask **7 Assistente**: it checks prerequisites and proposes each step.
1. Add the project in the UI (**4 Progetti**: local folder or GitHub) and set its Docker sandbox image, for example
   `node:22-bookworm` or `python:3.12-slim`. Without an image, tests and lint are not run.
2. Run `onboarding` once. Later pipelines read the knowledge it produces
   (`data/knowledge/<project>/`), and each role receives its own brief.
3. Use `research` before large features, then `feature`. The result stays on a branch
   `factory/<run>` for you to review and merge yourself.
4. Run `security-audit` periodically. Its baseline is kept for comparisons between runs.

## Security

- Runs work in a separate git worktree. The original repo is not modified and nothing is merged into main.
- Agent commands run in Docker with `--network none` and no secrets in the environment. Files such as
  `.git`, CI configuration, `.env` and keys are write-protected (`safety.write_protect`).
- Repository content, web pages and model output are treated as data, not instructions.
  LLM output shown in the UI is sanitised with DOMPurify.
- The server listens on 127.0.0.1. To expose it on other interfaces, set `FACTORY_TOKEN`
  (sent as a Bearer header or `?token=`); without it the server refuses to start.
  Without a token, requests whose `Host` is not local are refused, which blocks DNS rebinding
  (add names to `FACTORY_ALLOWED_HOSTS` if needed).
- Notifications can include plan and finding text, which then leaves the machine for Telegram or
  Discord. There is a switch to send titles and status only.

## Important caveats

- Claude ids and prices come from Anthropic's official table; Gemini and DeepSeek prices and the
  DeepSeek ids were checked on the providers' pages and API on 2026-12-26. Providers rename and reprice
  often: check `config/models.yaml` from time to time. A model without a price is not counted in the limits.
- Web search needs `TAVILY_API_KEY` or `BRAVE_API_KEY` (Settings → Chiavi API).
- The security-audit skill is MIT-licensed (Cloudflare). It is downloaded into `skills/vendor/`
  and not versioned here.
