---
name: review
description: Fresh-context review of finished or nearly finished work with the goldfish subagent, then triage and fix. Use before every delivery, and when the user asks for a review.
---

# Review with fresh eyes

1. Write a brief for the `goldfish` subagent (Agent tool): the request in one paragraph (what the user wants and
   for whom), where the spec is, the main code paths, the demo pages to look at, the commands that check the
   work. Do not pass your reasoning or your doubts: the reviewer must form its own view.
2. For a large change, run two reviewers in parallel with different focus: one on behaviour and the spec (does
   it do what was asked, everywhere), one on what a user sees (pages, copy, mobile, errors).
3. Triage each finding: fix it, or reject it with a reason. Fix all high and medium findings that are right.
4. After the fixes, verify again (tests, build, screenshots of the pages you changed). A second review only if
   the fixes were large.
5. Record in the delivery what was found and what you did about it.
