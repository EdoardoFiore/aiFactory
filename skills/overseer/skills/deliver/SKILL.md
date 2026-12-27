---
name: deliver
description: The checklist before handing work to the user, and the delivery card the factory verifies. Use at the end of every task.
---

# Delivery

The factory checks the delivery itself: committed tree, approved plan, the project's checks on the last commit
(it runs them), a `review` task and screenshots of that commit, then a verifier of another provider checks
your claims against the code. Prepare so that it passes the first time:
- every TodoWrite item is done, or listed as an open point;
- `checks_run` green on the last commit; the demo runs and you took screenshots after the last commit;
- README and docs describe what exists (how to run, demo accounts, structure); GLOSSARY.md current;
- for a project created in this conversation, keep the work on its branch; merging into `main` or pushing goes
  through `request_action` when the user wants it.

`deliver`:
- **summary** in Italian and Markdown, for a reader who did not follow the work: **Cosa c'è** (what the user can
  do), **Come provarlo** (URL, demo accounts, the two or three things to try first), **Decisioni** (the choices
  and who took them), how it was verified (tasks, reviews, what you fixed);
- **claims**: one precise, checkable statement per item ("le sedute si possono modificare e ogni modifica resta
  nello storico", "un fisioterapista vede solo i suoi pazienti") — the verifier looks for the code and the test
  of each; never claim what you did not verify;
- **criteria**: the acceptance criteria of the spec;
- **open_points**: what is not done or not verified, and the suggested next steps;
- **waivers** only for a gate that truly cannot apply (e.g. no UI: screenshots), with the reason.

If the verifier refuses: fix what is real, answer what you reject (`answers`), commit, review and screenshots
of the new commit, deliver again. After two failed rounds the card goes to the user with the findings shown:
say so plainly in your last message.
