---
name: new-product
description: "Turn an idea into a working product the user can try in a demo, as the elephant: interview in rounds with goldfish studying the domain, spec and glossary, a plan approved by a critic and the user, slices built by goldfish in parallel, checks, independent review and verification, delivery with a running demo. Use when the user describes something that does not exist yet (\"vorrei un gestionale per…\", \"fammi un'app che…\")."
---

# New product from an idea

The result is a product a non-technical user can open and use: real pages, real data flows, realistic demo
data, no placeholders. You orchestrate; goldfish study, build and judge.

## 1. Understand the domain (goldfish, in parallel)

Right after the first message, before the first card: create the project (`project_create`) and start 2-3
`needs` tasks on different areas of the domain (e.g. "workflows and roles", "data, laws and privacy",
"integrations and public systems"), with what the user said as `context`. While they run you can prepare
the first round; `task_wait` for them before you send it, and use their findings in the questions.

## 2. Interview (aifactory:interview)

Rounds of `ask_user` cards over the design tree: purpose and users, first-version scope (list the flows as a
multiple choice, with what the goldfish found the domain expects), data and rules, look and language,
constraints (privacy, laws, integrations — usually simulated in the demo), demo data and accounts, and **where
the product goes** (its own server or VM, shared web hosting with a database, a Docker host, a managed
platform, a desktop or phone, the client's office network: the recommended answer follows from the constraints
the `needs` goldfish found, e.g. health data → hosting in the EU or the client's own server). Every
question has a recommended answer. From round two on, the explicit choice to continue or to stop. Settle terms
into `GLOSSARY.md` as they resolve; ADRs only for decisions that qualify.

## 3. Spec and plan

- `docs/PRODUCT.md` and `docs/SPEC.md` (acceptance criteria as Given/When/Then), `GLOSSARY.md`, ADRs. Commit.
- **Deploy target**: record the user's answer with `deploy set` (target and why) and an ADR; it shapes the stack
  (shared hosting means what that hosting runs, e.g. PHP and MySQL; a server means a service and an install
  script; a Docker host means an image). Services the app needs (database, mail…) go into the environment
  (`environment` up, then propose) instead of being installed by hand.
- Stack: the simplest that runs as one process with a file database, so the demo needs nothing else, unless
  the deploy target asks otherwise. Default
  for a web management app: Next.js (App Router) + TypeScript + Tailwind, SQLite with better-sqlite3, migrations
  run at startup and a `seed` with realistic data, session cookie with bcryptjs and demo accounts per role,
  vitest for rules and data, Playwright for the main flows. Scripts: dev (binds 0.0.0.0, uses PORT), build,
  start, test, lint, typecheck, seed. Choose otherwise when the idea calls for it and say why.
- **Design** (the product is the factory's business card): load `frontend-design:frontend-design` and write
  `docs/DESIGN.md` from the subject and its users: palette (4-6 named hex values), typefaces and scale, layout
  concept with ASCII wireframes of the main screens, components (tables, forms, navigation), principles; review
  it against the generic defaults the skill lists and revise. The user's own visual directions always win.
- **Slice 0 is the foundation**, built first and alone: scaffold, data model with migrations and seed, auth and
  roles, the design tokens and the layout and navigation of DESIGN.md, the test setup. Then **vertical slices** (one flow end to end each: data, rules,
  screens, tests), sized for one fresh agent, marked parallel when they share no files.
- `docs/PLAN.md`: per slice the scope, the files it owns, its acceptance criteria and how they are verified,
  its dependencies; then checks, review, security for sensitive flows, demo. An estimate of the cost.
- `plan_submit` with the request and all decisions. Revise on the critic's findings; in guided mode wait for
  the user's go.

## 4. Build (goldfish)

- `task_start build` for slice 0, `task_wait`. Read its result, run `checks_run`, fix small issues yourself.
- Then the independent slices together (several `task_start build`, one `task_wait`), then the dependent ones.
  Each brief: the slice from PLAN.md, the acceptance criteria, the files it owns, the conventions slice 0 set
  (paths, components, how to query the database, how tests are written), the commands to verify.
- After each merge round: `checks_run`; on conflicts or failures, fix in the dev box or send a fix slice.

## 5. Verify, review, deliver

- `aifactory:demo`: seed, run, screenshots of every main page on desktop and phone, every flow of the spec.
- `design-review` on those screenshots (paths from the screenshot tool); fix the high and medium findings (a
  fix slice that loads frontend-design), new screenshots.
- `task_start package` (target and its constraints, base = HEAD) once the product works: it writes
  deploy/target.json, the configuration, INSTALL.md, and puts demo accounts and data behind a `DEMO` flag. The
  factory tries the installation of every delivered commit (`deploy trial` shows it in advance).
- `review` (with security on when there are accounts or personal data) and `security` on the sensitive flows;
  fix what is real (a fix slice or by hand), then review again on the new commit if the fixes were large.
- `aifactory:deliver`.
