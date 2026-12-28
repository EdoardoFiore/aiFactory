---
name: review
description: Independent review of finished or nearly finished work by goldfish of different providers, then triage and fix. Use before every delivery, and when the user asks for a review.
---

# Review with fresh eyes

1. All work committed and merged, `checks_run` green.
2. `task_start review` with `focus`: the request in one paragraph and the acceptance criteria (the reviewers
   read the spec and the code themselves). `security: true` when the change touches accounts, permissions,
   personal or health data, money or uploads; a `security` task on each such flow (scope: the flow and its
   paths). Run them together, then `task_wait`.
3. Triage each finding: fix it (yourself for small things, a `build` fix slice for larger ones) or reject it
   with a reason you would defend to the verifier.
4. After the fixes: commit, `checks_run`, screenshots of what changed, and a new `review` on the new commit
   (delivery needs a review of the delivered commit). Leave `base` out: the factory reviews only what changed
   since the last review, with its findings to check, and the verifier sees both. `full: true` only when the
   fixes rewrote much of the work. A small diff that touches no security-relevant code gets one reviewer; the
   reviewer of another provider joins on large or sensitive ones.
5. Record in the delivery what was found and what you did about it.
