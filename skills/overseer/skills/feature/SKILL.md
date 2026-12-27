---
name: feature
description: Make a change on an existing project (feature, fix, content update, refactor) the way its maintainers would, everywhere it reaches, and show it working. Use for any request on a project that already exists.
---

# A change on an existing project

1. **Learn the project**: README, CLAUDE.md or AGENTS.md, docs/, the CI workflow (it tells you the real
   commands), the package manifest, the structure. Note the conventions (naming, components, styles, tests).
2. **Map the reach**: search for every place the request touches: code, pages, docs, metadata, configuration,
   tests, examples, translations. For facts (versions, names, features, platforms) grep the whole repository
   for every old term and list the hits; the change is done when none is left that should change.
3. **Ask** (ask_user) only what you cannot decide from the code and the request; in delegated mode decide and
   record.
4. **Baseline**: install, run the tests, the build and the app on the unchanged tree; take screenshots of the
   pages you will touch (for UI work you compare with them at the end).
5. **Change** in small steps, following the conventions. Keep the existing design, fonts, layout and content
   unless the request is about them; never empty a section to make a rule pass.
6. **Verify**: tests, type checker, linter, build; the demo with screenshots of the changed pages next to the
   baseline; the docs updated with the code.
7. `aifactory:review`, then `aifactory:deliver`.
