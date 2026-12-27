---
name: feature
description: Make a change on an existing project (feature, fix, content update, refactor) the way its maintainers would, everywhere it reaches, with goldfish building and judging it, and show it working. Use for any request on a project that already exists.
---

# A change on an existing project

1. **Learn the project**: README, CLAUDE.md or AGENTS.md, docs/, GLOSSARY.md, docs/adr/, the CI workflow (the
   real commands), the manifest, the structure. For a large codebase let the `explorer` find things; a project
   with no knowledge in the factory (`factory_status`) and a large change: an `onboarding` task first.
2. **Map the reach**: every place the request touches (code, pages, docs, metadata, configuration, tests,
   examples, translations). For facts (versions, names, features, platforms) grep the whole repository for
   every old term and list the hits; the change is done when none is left that should change.
3. **Ask** what you cannot decide (aifactory:interview, short); a domain question → a `needs` task first.
4. **Baseline**: `checks_list` and `checks_run` on the unchanged tree; screenshots of the pages you will touch.
5. **Plan**: a short `docs/PLAN.md` (or a section in the PR description file the project uses): the slices,
   their criteria and verification. Commit, `plan_submit`.
6. **Build** (UI work: briefs ask the builder to load `frontend-design:frontend-design`, and to follow
   docs/DESIGN.md or the existing design): `build` tasks for the slices (a one-file fix can be a single slice); keep the existing design,
   fonts, layout and content unless the request is about them.
7. **Verify**: `checks_run`, the demo with screenshots of the changed pages next to the baseline, the docs
   updated with the code. Then `aifactory:review` and `aifactory:deliver`.
