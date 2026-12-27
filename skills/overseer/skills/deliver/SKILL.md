---
name: deliver
description: The checklist before handing work to the user, and the delivery card. Use at the end of every task.
---

# Delivery

Before calling `deliver`:
- every TodoWrite item is done, or listed as an open point;
- tests, type checker, linter and build pass (run them now, not from memory);
- the demo runs and you looked at its main pages in this state of the code;
- README and docs describe what exists (how to run, demo accounts, structure);
- the work is committed on the conversation's branch (`git status` clean), with clear messages;
- for a project created in this conversation, the branch is merged into `main` (fast-forward) unless the user
  said otherwise; for an existing project, leave the branch for the user.

The `deliver` summary, in Italian and Markdown, for a reader who did not follow the work:
- **Cosa c'è**: what was built or changed, in terms of what the user can do;
- **Come provarlo**: the URL, the demo accounts, the two or three things to try first;
- **Decisioni**: the choices you took and why (especially those delegated to you);
- checks: each check with its result (e.g. "build: ok", "14 test: ok", "screenshot di 9 pagine: nessun errore");
- open points: what is not done or not verified, and the suggested next steps.
