---
name: new-product
description: Turn an idea into a working product the user can try in a demo. Interview in rounds (with explicit consent before building), write the product brief and spec, choose a simple stack, build in verified steps, look at every page, review with fresh eyes, deliver with a running demo. Use when the user describes something that does not exist yet ("vorrei un gestionale per…", "fammi un'app che…").
---

# New product from an idea

The result is a product a non-technical user can open and use: real pages, real data flows, realistic demo
data, no placeholders. Not a prototype of screens, not a scaffold.

## 1. Interview (ask_user, in rounds)

Before any code. Each round: 3 to 6 questions, each with short options, the best one first and marked
`recommended`, and a `why`. After the user answers, summarise in 3-6 lines what you understood and, in the
next card, ask whether to continue with more questions or to start building (an explicit choice, e.g. "Altre
domande su …" / "Basta così, procedi"). Typical rounds, skip what the idea already answers:

1. **Purpose and users**: who uses it (roles), what problem it solves first, how many users, on which devices.
2. **First version scope**: the core flows (list them back as options, multiple choice), what is explicitly
   out of scope for now.
3. **Data and rules**: the main entities and their key fields, statuses and their transitions, rules that
   matter (no double bookings, mandatory consent, numbering of invoices), what must be searchable or exported.
4. **Look and language**: language of the interface, tone, brand colours or a style reference, light/dark.
5. **Constraints**: privacy (e.g. health data under GDPR: consent, access by role, audit), integrations
   (calendar, email, payments) — for the demo usually simulated —, hosting expectations.
6. **Demo**: realistic sample data (names, dates around today), demo accounts per role.

In delegated mode ask only round 1 and 2 in one card, then decide the rest and write the decisions down.

## 2. Product brief and spec (files in the repository)

- `docs/PRODUCT.md`: the brief in the user's language: purpose, users and roles, the flows of the first version,
  out of scope, decisions taken (with who decided: the user, or you by delegation).
- `docs/SPEC.md`: per flow, the screens, the data, the rules and the acceptance checks (Given/When/Then lines
  you will actually verify). Keep it short and concrete.
- Show the user a short summary and go on (no approval card needed unless the mode is guided and you made
  choices the user did not see).

## 3. Stack

Choose the simplest stack that does the job and runs as one process with a file database, so the demo needs
nothing else. Default for a web management app:

- **Next.js (App Router) + TypeScript + Tailwind CSS**, server actions or route handlers for writes;
- **SQLite** with `better-sqlite3` (synchronous, no server) and plain SQL or Drizzle; migrations as SQL files
  run at startup; a `seed` script with realistic demo data;
- authentication: a simple session cookie with hashed passwords (`bcryptjs`) and demo accounts per role; no
  external providers in the first version;
- tests: `vitest` for rules and data functions; the screenshot tool for pages.

Use something else when the idea calls for it (a Python data tool, a mobile-first PWA…), and say why.
Scripts in `package.json`: `dev` (binds 0.0.0.0, uses PORT), `build`, `start`, `test`, `lint`, `typecheck`,
`seed`. README with how to run, the demo accounts and the structure.

## 4. Build

- Scaffold by hand or with the official generator in the dev box (`npx create-next-app@latest . --ts
  --tailwind --eslint --app --src-dir --use-npm --yes` in an empty directory; move the README aside first).
- Plan with TodoWrite: data model and seed → layout and navigation → each flow end to end (list, detail,
  create, edit, rules) → roles and permissions → polish (empty states, validation messages, responsive) → docs.
- After each flow: typecheck, tests, build, start the demo and take screenshots of its pages. Fix before moving on.
- Parallel `worker` subagents only for flows that do not share files, after the data model and the layout exist.
- UI quality: a consistent layout (sidebar or top bar), readable tables with search and filters, forms with
  labels, validation and clear errors, dates and currency in the user's locale, a dashboard that shows what
  matters today. Real copy in the user's language, no lorem ipsum.

## 5. Verify, review, deliver

- `aifactory:demo`: run the app, screenshots of every main page on desktop and phone, go through each flow of
  the spec and tick its acceptance checks. Zero console errors.
- `aifactory:review`: the goldfish reviewer on the spec, the code and the pages; fix the real findings.
- `aifactory:deliver`: commit, demo running, the delivery card (what was built, URL and demo accounts, decisions,
  checks with results, open points and suggested next steps).
