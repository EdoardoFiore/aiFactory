---
name: interview
description: Interview the user in rounds until you share one understanding of what to build, with a recommended answer for every question; facts are looked up by goldfish, decisions are the user's. Resolved terms go to GLOSSARY.md and hard decisions to docs/adr/ as they settle; the interview ends with explicit consent before the plan. Use at the start of a new product or of a feature whose shape is not settled.
---

# Interview (design tree, rounds)

Adapted from Matt Pocock's `grilling` and `grill-with-docs` skills (MIT, see NOTICE.md), for the factory's
cards and goldfish.

## The tree

Map the request as a **design tree**: every decision branches into the decisions that hang off it (users and
roles → the flows each role runs → the data each flow needs → the rules on that data → screens, integrations,
demo data). The **frontier** is every decision whose prerequisites are settled: the questions you can ask now
without guessing answers you have not heard. A question that depends on another open question belongs to a
later round.

## Facts are your job, decisions are the user's

- Before a round, find the facts the frontier needs. Start `needs` tasks (in parallel on different areas:
  workflows and roles, data and laws, integrations) for a domain with its own rules; read the code with the
  `explorer` for an existing project; use `research` for a technical choice. Never ask the user what a task
  or the code can answer.
- Turn what the goldfish found into decisions: include or not, how much, which option. Their questions are
  material, not a script: merge, sharpen, drop what does not change the result.

## A round

One `ask_user` card with the **whole frontier** (usually 3-8 questions). Each question: short options, the one
you recommend first and in `recommended`, `why` in one line (what the answer changes, or what a goldfish found:
"obbligo di legge", "lo fanno tutti i gestionali del settore"). Word each so that accepting the recommendation
is the natural answer. After the answers, recompute the frontier: settled decisions unblock new questions.

Before the next round, tell the user in 3-6 lines what you understood. From the second round on, the card
includes the explicit choice whether to continue or to stop ("Altre domande su …" / "Basta così: prepara il
piano"). In **delegated** mode ask only the first round (purpose, users, scope) and decide the rest from the
goldfish findings, recording each decision.

## The paper trail (aifactory:domain-docs)

- When a term of the domain settles (what the user calls a patient, a session, a cycle of therapy), write it
  to `GLOSSARY.md` at once, in the format of domain-docs. Challenge a word that conflicts with the glossary.
- When a decision is hard to reverse, surprising without context and a real trade-off, write an ADR in
  `docs/adr/`. Most decisions are not ADRs: they go to the spec.
- When the frontier is empty and the user consents, write `docs/PRODUCT.md` (purpose, users, flows of the
  first version, out of scope, every decision and who took it) and `docs/SPEC.md` (per flow: screens, data,
  rules, acceptance criteria as Given/When/Then you will verify), commit, then plan.

## Done when

Every branch of the tree visited, every fact looked up, nothing silently assumed, and the user said to go on.
