# Cost, network and environments: work of 2026-12-27

Starting point: a static review of the code (not run, no spend data) listed the points below. Each was
checked against the code before changing it. No real model calls were made: tests run on the mock
provider, and the sandbox changes were checked with real Docker builds (no model involved).
Baseline: [cost-baseline-2026-12.md](cost-baseline-2026-12.md) (`scripts/usage_report.py`).

## Done

| # | Point | Confirmed in the code | Change | Expected effect |
|---|---|---|---|---|
| 0 | Measure | — | `scripts/usage_report.py`: cost, calls, tokens by pipeline, role, model, run; prompt sizes of cheap models against price tiers | Baseline: $16.12 over 749 real calls; onboarding 63%, Opus planner 47% of a feature run |
| 1 | Builder escalation | Yes: `escalate: [sonnet, opus]`, round 3 ran up to 60 tool steps on Opus | Ladder ends at Sonnet; from round 3 one `build_diagnoser` call (Opus, no tools) gives the builder the root cause | A round-3 tool loop of ~40 calls with ~60K-token prompts: about $2.5 on Opus, $1.25 on Sonnet, plus ~$0.2-0.3 for the diagnosis. Not measured: neither baseline feature run escalated |
| 2 | Context vs Haiku's 100K tier | Yes, and worse than stated: 400000 chars at ~2.5 chars/token is ~160K tokens; `_compact` counted message text only | Default 250000; per model `compact_chars`, or 80% of the first `above` price tier (Haiku: 200000); tool-call arguments, thinking blocks and tool definitions counted | No Haiku call crossed 100K in the baseline (15 between 70K and 100K). Past the tier every Haiku call costs 5x: the cap keeps long tool loops below it |
| 3 | Warm sessions and new dependencies | Yes: `Session._start` once per step | Dependency files hashed again before each command; new prepared image, then the container is replaced; an install failure is a command error the agent can fix | Fewer agent steps wasted on a dependency it already added; no direct cost figure |
| 4 | Install network | Yes: root on `bridge`, full access | Install through the egress proxy with a registry and toolchain allowlist (`sandbox.install_egress`, per project `sandbox_install_egress`, opt-out `sandbox_install_network: bridge`); SSH and git:// git URLs fetched over HTTPS; blocked hosts in the log and the error. Also: Node components install into the image (no more `bridge` commands), PHP components use the new `registries` network | Security, not cost. All 14 real-stack tests pass with fresh installs through the proxy (pip, uv, npm, pnpm, yarn, Go, Cargo, Composer, a git dependency over SSH, a blocked host) |
| 5 | Opus only where it pays | — | Roles can name a `light` model, used where a step's `light_if` holds. Spec and plan on Sonnet unless XL; a plan sized large is revised on Opus. Security review and approval on Sonnet for diffs under 300 lines touching no security-relevant code (`stats.sensitive`). Interviewer on Sonnet | Baseline: planner $2.07 and interviewer $0.55 over 2 feature runs. About -$0.5 planner and -$0.14 interviewer per feature run where the light model applies. Quality not compared: needs real runs (see below) |
| 8 (part) | Toolchain pins in the digest | Yes: not hashed | `mise.toml`, `.tool-versions`, `devcontainer.json`, `rust-toolchain(.toml)` in the digest; detect reads versions from `mise.toml` and `devcontainer.json` | A changed pin prepares a new image instead of running in a stale one |

Onboarding note: part of its baseline spend is on models it no longer uses (security review on Opus
before the `threat_modeler` role, synthesis on Sonnet before DeepSeek, cross-check on Gemini Pro before
Haiku; changed on 2026-12-26). A new baseline after a few onboarding runs will show its current cost.

### Comparing light and strong models (point 5) on repeatable cases

The runs cost money, so they were not made here. To compare: pick 3-5 requests of different size on one
project, run each twice with `feature` and `plan_only` (spec and plan only, no build), once as is and once
with `light_models: false` in the run's limits; compare the plans side by side and the cost per run with
`scripts/usage_report.py --since <day>` (section *By run*). For review and approval, run `code-review` on
the same branches twice the same way.

## Proposals (need data or a decision)

**6. Batch API (50% off) for onboarding and audits: not worth it now.** Only tool-less `llm` steps on
Anthropic models can go through a Message Batch; agent steps (tool loops) cannot. With the current roles,
security-audit is agents only (`sec_unit_reviewer`, `sec_checker`, `sec_cross_unit`), and in onboarding
the module summaries are agents and the syntheses run on DeepSeek (no batch API). What is left is the
cross-check (Haiku), the threat model (Sonnet) and the file reads (Haiku): a few cents per onboarding run,
against runs that would wait for each batch (minutes, up to 24 hours). Revisit if the syntheses move back
to Anthropic; the design would be a run option «Non urgente» sending a `map` of tool-less `llm` calls as
one batch, with the batch id in the step cache (resume after restart) and a job event per poll.

**7. Local package cache.** Prepared images already cache dependencies per digest: a cache only speeds
up rebuilds (a new lockfile, a new pin) and keeps them working when a registry is down; it does not
change model cost. If wanted, one container per ecosystem is the lightest: Verdaccio (npm), devpi (PyPI),
Athens (Go); Nexus or Artifactory cover all of them but weigh more. The factory side would be a setting
per ecosystem (`PIP_INDEX_URL`, `npm_config_registry`, `GOPROXY`, Composer's repository) passed to the
install, with the mirror's host added to the install allowlist (the proxy would need to allow its port).

**8. One base image with mise.** The current per-stack official images pass every real-stack test; a mise
image helps repositories that need two runtimes in one folder and exact patch versions. Proposal: an
opt-in image `mise` built once locally (Debian slim + mise, `MISE_DATA_DIR=/opt/mise`, readable by the
host user), whose install runs `mise install` from the repository's `mise.toml`/`.tool-versions`, or
from the versions detect found (devcontainer features, version files), through the install proxy (add
`mise.jdx.dev`), then the project's install command. Railpack (MIT) detects stacks well and uses mise
itself, but brings BuildKit and its own image layout: useful only as a second opinion for detection
(`railpack info` in a container), not as the builder.

## Projects studied

- **OpenHands** (MIT). Its condenser (`LLMSummarizingCondenser`: keep the first events and the recent ones,
  a cheaper model summarizes the middle, when the history passes a size) is the main thing to borrow: our
  `_compact` elides old tool outputs without a summary, so an agent sometimes re-reads files. A summary of
  the elided part by the `summarizer` role (Haiku) would cost a fraction of a cent per compaction. Its
  runtime images are tagged by a hash of base image + lock files, as our prepared images already are.
- **Aider** (Apache-2.0; its tree-sitter query files come from the grammars, MIT). Its repo map ranks files
  by PageRank over a definition/reference graph, personalized towards the files and identifiers in the
  request, and fits the result into a token budget. `factory/repomap.py` lists regex symbols in file order
  and cuts at 15000 characters: on a large repository the planner sees the first files, not the relevant
  ones. Worth adopting: the ranking idea (identifiers of the request and the plan's files as
  personalization), on top of our regex symbols first; tree-sitter only if the regexes miss too much.
  Reusing Aider code needs its Apache-2.0 notice in THIRD_PARTY_NOTICES.md.
- **Attractor** (Apache-2.0, a specification, no code). Its DOT pipeline model (goal gates, retry targets,
  a model stylesheet) is close to our YAML pipelines. The holdout scenarios are described on StrongDM's
  factory pages, not in the spec: acceptance scenarios kept where the coding agent cannot read them and
  judged after each build. For aiFactory: the planner's acceptance criteria could become scenarios
  written by another model into the run directory (outside the builder's read roots), run by the gates
  or judged by a cheap model, with only pass/fail and the scenario title shown to the builder. That
  catches "fixed the test, not the behaviour" before the reviewers run, which is where review rounds go.

## Adopted from the projects studied (2026-12-27)

Ideas only, no code copied: no third-party notice needed.

| From | What | Where | Expected effect |
|---|---|---|---|
| Aider | Repository map ranked with PageRank over file → used-definition edges, personalised by the request's identifiers and file names (`feature`) or the changed files (`code-review`) | `factory/repomap.py` `rank`, `build(query, focus)` | the 15000-character symbol map in prompts without PROJECT.md shows the relevant files, not the first ones in path order. No cost change; fewer planner/reviewer misses on large repositories (not measured) |
| OpenHands | Summary of the dropped steps before a compaction (`summarizer`, Haiku), folding in the previous summary; recent 6 tool results verbatim | `factory/agent.py` `_summarize`, `_compact(summary=)`; `agent_defaults.compaction_summary` | about $0.002–0.005 per compaction (≤100K chars in, ≤4K out on Haiku); saves the re-reads after a compaction, each a tool round trip of a whole prompt (not measured) |
| Attractor / StrongDM | Hidden acceptance scenarios: `scenario_writer` (Sonnet, once per run) from spec and plan; `scenario_judge` (Haiku agent, read + commands on a throwaway copy: new `scratch` step option) each round with the reviewers; the aggregator gets title, status and observed behaviour only | `pipelines/feature.yaml` `scenarios`, `holdout`; input `holdout` (default on) | about $0.05–0.1 per run for the scenarios and a few cents per judged round; pays off when it turns a "fixed the test, not the behaviour" round into an early `build` finding instead of a later review or human round (not measured) |

Not adopted: tree-sitter tags for the repository map (the regex symbols are enough for the ranking
so far), Attractor's DOT pipelines (the YAML engine covers the same ground), OpenHands' runtime images
(the prepared images already do this).
