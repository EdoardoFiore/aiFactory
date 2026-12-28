# The overseer: one elephant, many goldfish

The user talks to one agent, the overseer ("Sovrintendente" in the panel), in a chat in the panel or on
Telegram. It is the **elephant**: it keeps the whole conversation in mind, interviews the user, decides the
design and the plan, and coordinates the work. Single-purpose work goes to **goldfish**: fresh agents with
no memory of the conversation, each a pipeline run with one task (study a domain's needs, check a plan,
build one slice, review a diff, check security, critique the design, verify the delivery). The factory
enforces the gates between them in code, not in the prompt.

## Why

A single chat agent (Claude Code in the factory) did whole tasks well, but it reviewed its own work, kept
everything in one context and spent like one: pipelines gave structure but split context badly. The elephant
keeps the context where it matters (understanding and deciding); goldfish give each narrow job a fresh,
cheaper context and, for checks, another provider's eyes. Everything a goldfish does is a run: visible,
budgeted, resumable.

## Shape

- **Elephant** (`factory/overseer/engine.py`): the Claude Agent SDK with Claude Code's system prompt and
  tools plus `prompts/overseer/system.md`, one SDK session per conversation, resumed on every message
  (role `overseer`). Bash runs in the conversation's **dev box** (`devbox.py`, Docker, network on); file tools
  work on the host, limited to the workspace and scratch (other projects and the skills read-only).
- **Goldfish tasks** (`pipelines/*.yaml` with a `task:` block: purpose, when, returns, writes, cost). The
  catalog (`factory/overseer/tasks.py`) is injected in the elephant's prompt, so it knows every tool it has.

  | task | does | model role |
  |---|---|---|
  | `needs` | what a domain or feature requires (rules, integrations, users), with sources and questions | `needs_analyst` |
  | `plan-check` | critic of the plan, another provider (factory only) | `plan_approver` |
  | `build` | one slice in its own worktree, branch and dev box (Claude Code, `engine: box`), tests, commit | `goldfish_builder` |
  | `review` | fresh review of a diff (+ security on request), REVIEW.md; a second provider on large or security-relevant diffs; after fixes only the diff since the last review, with its findings | `goldfish_reviewer`, `cross_reviewer`, `goldfish_security` |
  | `security` | security review of a function or a flow, second opinion of another provider | `goldfish_security`, `cross_reviewer` |
  | `design-review` | looks at the screenshots against docs/DESIGN.md (frontend-design skill) | `design_reviewer` |
  | `package` | writes deploy/target.json, Dockerfile/compose or install and start scripts, a systemd unit, INSTALL.md; demo only behind a flag | `goldfish_builder` |
  | `verify` | are the delivery's claims true at the delivered commit? another provider (factory only) | `outcome_verifier` |
  | `research`, `security-audit`, `onboarding` | the larger pipelines, also callable as tasks | their roles |

  Models (Produzione): the elephant and the security reviewer on Sonnet; goldfish that write, read or look on Haiku; the strong checks
  (plan critic, second reviewer, verifier) on another provider (DeepSeek V4 Pro, then DeepSeek Flash, then Sonnet).

  Checks in proportion: a small plan (at most two slices, a short text: a fix, a package) goes to the critic's
  cheaper `light` model; a small diff that touches no security-relevant code gets one reviewer (the verifier of
  another provider still checks the delivery); a review after fixes reads only the diff since the last review of
  the cycle and checks its findings, and the verifier gets the whole chain. Run limit `light_models: false` turns
  the light models and the single reviewer off.

  Builders of independent slices run in parallel; the factory merges each finished branch into the
  conversation's branch (`--no-ff`); on a conflict it reports the files and the elephant resolves it.
- **Gates** (in `tools.py`, not in the prompt):
  - `plan_submit`: the plan must be committed; `plan-check` judges it. Approved: the user's go in guided mode
    (a card «Avvia la costruzione»), immediately in delegated mode. Rejected: one more round, then the user
    decides. `build` refuses to start without an approved plan.
  - `deliver` (when the branch changed since the last delivery): clean tree, approved plan, the project's
    checks at the delivered commit (`checks.py`: commands from the project settings or detected from CI and
    manifests, run on a copy in the dev box), a review of that commit, screenshots of that commit, then
    `verify`. A failed verification sends the elephant back once; the second time the delivery reaches the
    user with the findings and the elephant's answers. Any gate can be waived with a reason, shown on the card.
- **Pull request of a delivery**: its body is written by the factory from the last delivery's record (summary,
  claims, criteria, checks and install trial, verifier verdict, reviewers' findings, rejected findings with the
  reason, waivers, open points, cost), after the agent's own text (`overseer/prbody.py`).
- **Approvals**: push, pull request, local merge, branch deletion, pull and budget changes go through
  `request_action`: a card; the factory runs the operation (a job) after the user's yes. Keys are never
  visible to the elephant or the goldfish. Every card can also be closed («Chiudi»): no answer, no turn, nothing
  spent; the elephant reads a note about it with the user's next message. Plans and run approvals open in a
  modal for a full read (keys a/m/c, a/r).
- **Environment** (`factory/environment.py`): the backing services the app needs (databases, cache, fake SMTP or
  S3), its test variables and seed, and the level (A Docker, B Docker + services, C external system), read from
  the project's compose or devcontainer or proposed from its manifests. The elephant's `environment` tool starts
  them in the dev box and proposes them (a card: on approval the factory records the environment for the project
  and commits compose.yaml and .env.example on the branch). A confirmed environment starts by itself for the
  dev box, the checks, the goldfish builder box and the previews; services are labelled containers on the
  box's network, reachable by name, removed with the box. The project page shows and confirms it too.
- **Deploy target** (`factory/deploy.py`): decided with the user in the design (`deploy set`, an ADR; it shapes
  the stack), detected from the repository for existing projects and confirmed on the project page. The
  `package` goldfish writes `deploy/target.json` once (and again when the target changes); the factory then
  installs every delivered commit as the manifest says — an image built from its Dockerfile, or a container of
  the named system (Ubuntu for a VM, an equivalent image for shared web hosting) running the install script and
  the start command, no systemd — with the environment's services and no `DEMO`, and waits for the health URL.
  The trial is a delivery gate (waivable with a reason) and can be run from the project page.
- **External demo environment** (`factory/demoenv.py`, Impostazioni → Ambienti demo): a disposable server
  declared by the user, reached over SSH by the factory only. The factory generates the key (only the public half
  is shown, for authorized_keys with `restrict`), the user confirms the server's fingerprint, which is then
  pinned (strict checking, no forwarding). The elephant's `demo_env` tool syncs a commit (git archive to
  <workdir>/app: the only way code gets there), runs the declared commands (or free ones on a server declared
  disposable in agent mode), checks the public URL, takes and restores snapshots with declared commands;
  every call is an item of the conversation with masked output, counted against the environment's limit.
  Publishing (sync + install/migrate/deploy/start) is an approval card. A host equal to a connection's
  (production) is refused.
- **Skills** (`skills/overseer/`): `interview` (design tree, rounds with recommended answers, facts looked up
  by goldfish; adapted from Matt Pocock's grill-with-docs), `domain-docs` (GLOSSARY.md and docs/adr/ in the
  repository), `new-product`, `feature`, `review`, `deliver`. The vendored `frontend-design` plugin
  (Anthropic) guides every UI: the elephant writes docs/DESIGN.md, builders follow it, `design-review`
  checks the screenshots.
- **Autonomy**: `guided` (default) asks before choices that change the result and waits for the plan's go;
  `delegated` decides, records decisions, and the critic's approval is enough.
- **Concurrency** (`config/limits.yaml` → `overseer`): 4 conversations working at once (others wait,
  status «in coda»), 6 goldfish per conversation, 12 in all; the global run and LLM-call limits apply.
- **Costs**: each conversation has a budget (default $10) shared by its turns and its goldfish; a goldfish
  run is capped by its task's `max_usd` and by what is left; at 80% the conversation warns (and Telegram).
  The elephant's calls use the 1-hour prompt cache (`overseer.cache_ttl`): it waits for goldfish inside long
  tool calls, and with the 5-minute cache every wait rewrote its whole context (about half of its spend in the
  deploy tests of 2026-12-28). A single wait returns within 50 minutes, so the next call still reads the cache.
  The turn record shows the cache read and written.
- **Recap after the cache expired** (`recap.py`): a conversation resumed after `cache_ttl` (or on another model,
  which cannot read the cache) re-sends its whole context at the cache-write price. When the session's last prompt
  holds `overseer.recap_min_tokens` or more (default 60000), a cheap model (role `overseer_recap`, Haiku with
  DeepSeek Flash as fallback) condenses its transcript, and the turn starts a fresh session with the recap before
  the message. The chat shows the recap (collapsed) and its cost, which counts towards the conversation's budget.
  If the recap fails, the session is resumed as it is. On 2026-12-28 a one-line request after a day of silence cost
  $1.03 for 242k tokens of context written again.
- **Turn cost**: a resumed session's SDK result counts cost and model usage since the session started; the turn
  records the difference (`engine.turn_cost`) and keeps the totals (`sdk_cost`, `sdk_models`) for the next turn.

## Telegram

The same conversations as the panel, as a clean menu (`factory/overseer/telegram.py`): one context at a time,
never a mixed history.
- **Menus** (home, conversations, summary by period, live monitor) are one message edited in place. Home opens
  with the highlights: cards waiting for the user, errors and budget alarms, deliveries of the last day, work
  in progress, each a button.
- **A conversation** opened from the menu is replayed as if it had started there: a header, its recent history,
  its open cards. Text and voice go to it; the newest message carries 🏠 and ⬅ (also `/home`, `/back`).
  Leaving a context deletes its messages, the user's included.
- **Questions** come one at a time: options, ⬅ ➡ (answers kept), «decidi tu», «decidi tu il resto», ✖ to close
  without a turn, a typed text as the answer, and a final screen to send them. Plan and action cards have their
  buttons and ✖.
- **Notices**: a conversation not open in the chat rings a short notice with «Apri» when it needs the user,
  delivers, fails or reaches 80% of its budget, unless the user is at the panel. The notice goes on the next
  navigation; the item stays in the highlights. Goldfish runs never notify on their own.
- **Monitor** (`/stato`, live for a few minutes) in sections: overview, conversations at work (plan,
  goldfish, last action, cards), goldfish and runs (current step, model, calls, recent outcomes), LLM models
  (calls in flight, last hour, today by model with tokens and cache), background jobs, Docker (containers by
  kind with CPU and memory, images, disk), budget (global, per project, per conversation), errors, system (load,
  disk, data, last cleanup). **Summary** (`/oggi`) for today, 7 or 30 days: overview, costs (by model, by day),
  deliveries, conversations, goldfish, problems. Texts in `reports.py`, shared with the panel's quick commands.
- A typed command always shows its menu anew at the bottom of the chat and removes the command message;
  buttons edit the menu in place. `/stop` stops the open conversation.

## Records

Every turn leaves a record (request, duration, cost per model, API calls, tool calls, skills, subagents,
commits). «Attività» joins turns, goldfish runs and conversation events: spend per day (elephant and goldfish),
calls, actions, deliveries, problems, a timeline, the goldfish table (task, models, cost, duration, merge),
filterable by conversation, project and period. «Monitor» shows live conversations with their running
goldfish next to the open LLM calls and jobs.

## Boundaries

- Nothing leaves the machine without the user's approval: push, pull request and deploy are action cards.
- A repository's own `.claude/` settings, hooks and MCP servers are never loaded.
- Secrets stay on the host: dev boxes get no API key or token.
