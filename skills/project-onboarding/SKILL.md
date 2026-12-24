---
name: project-onboarding
description: Analyse an existing codebase and write knowledge that instructs other agents (project overview, conventions, commands, role briefs). Use when onboarding a repository or summarising a module.
---

# Project onboarding

Goal: an agent that reads your output can make a correct change in this codebase without re-reading it.

## What to extract
- **Purpose and boundaries**: what the system does, who calls it, which external services it uses.
- **Entry points**: main files, routes or handlers, CLI commands, jobs, event consumers.
- **Data**: models and schemas, storage, migrations, caches, queues; who owns which data.
- **Conventions actually used**: error handling, logging, configuration, dependency injection, naming, folder layout, test style. Cite one file that shows each.
- **Commands**: install, build, test, lint, typecheck, run. Only those the manifests define.
- **Security-relevant code**: authentication, authorization, input parsing, file and network access, secrets, crypto, payments, multi-tenancy.
- **Hotspots**: large or central files, code without tests, TODO/FIXME clusters, duplicated logic, deprecated APIs.

## How to read a module cheaply
1. `list_dir` the module, then read its entry file and its public interface first.
2. `search` for the names that interface exports to see who uses them.
3. Read configuration and schema files whole; skim implementation files.
4. Stop when you can answer the summary fields; do not read every file.

## Writing role briefs
- Imperative, specific, short: "Put new endpoints in `api/routes/`; register them in `api/app.py`".
- Only what is true of this project. No generic advice the model already knows.
- Include traps: "Tests need `DATABASE_URL`; use the sqlite fixture in `tests/conftest.py`".
- Tell reviewers what severity means here: what data is sensitive, what is public.

## Evidence rules
- Facts cite a path. Inferences say "inferred".
- When two sources disagree, report both.
