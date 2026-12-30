---
name: deliver
description: The checklist and the verified handover of a task — committed, checks green on the last commit, every requirement proved or defaulted, review passed, claims verified — then merging into the base branch only after the user says yes. Use at the end of every task.
---

# Delivery

`af` is the aifactory CLI given at session start.

1. `af deliver` — it checks: nothing uncommitted, every project check passed **on this commit**, the ledger
   complete (DECLARED items need the user), a review recorded on this commit and passed. Fix what it lists and
   run it again; never work around it.
2. Docs describe what exists: README (how to run, demo accounts), CHANGELOG if the project keeps one,
   GLOSSARY.md and ADRs if the domain changed.
3. For a non-trivial delivery, start the **verifier** agent with your claims (one precise, checkable statement
   per item: "un utente vede solo i propri ordini"), the acceptance criteria and LEDGER.md; correct or drop every
   claim it does not verify.
4. Tell the user, in their language, for a reader who did not follow the work:
   - **Cosa c'è**: what they can do now;
   - **Come provarlo**: commands or URL, accounts, the two or three things to try first;
   - **Decisioni**: the choices made and who made them (DEFAULTED items with their default);
   - **Verifica**: the ledger summary, checks, review findings and what was done about them;
   - **Aperto**: what is not done or not verified, DECLARED items, suggested next steps.
5. Ask whether to merge the task branch into its base. Only after the user's yes:
   `af deliver --merge` (add `--accept-declared` when the user accepted the DECLARED items, `--no-review` only
   if they waived the review). Pushing, opening a pull request or deploying are separate actions: ask for each.
