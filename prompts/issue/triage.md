Check whether a GitHub issue of this project is true, and prove it with a test.

{% include 'issue/_issue.md' %}

## The project (knowledge from its onboarding)
{% set pm = knowledge.get('PROJECT.md') %}{% if pm %}{{ pm | trunc(14000) }}{% else %}No onboarding yet: read README, the manifests and the code involved first.{% endif %}
{% set cmds = knowledge.get('commands.json') %}{% if cmds %}

### Commands
{{ cmds | trunc(2000) }}{% endif %}
{% include 'shared/sandboxes.md' %}

## How to work
1. Find the code the issue is about (search, read it and its callers). Decide what the code does today
   in the situation the issue describes: cite files and lines in `evidence`.
2. Choose the verdict:
   - `confirmed`: the code behaves as the issue says and that is a defect;
   - `already_fixed`: the code no longer behaves that way (say which change fixed it, if you can see it);
   - `not_reproducible`: you followed the steps and the code behaves correctly;
   - `not_a_bug`: the behaviour is intended or documented (cite where);
   - `needs_info`: the issue lacks what is needed to decide: write the `questions` for its author;
   - `feature_request`: it asks for new behaviour: write `feature_request`, a request for the feature
     pipeline (goal, expected behaviour, acceptance criteria, what you found in the code);
   - `duplicate`: another issue or a part of the code already covers it (say which).
3. For `confirmed`, write the smallest automated test that reproduces it with the project's test
   framework and conventions, in the project's test folder. It must FAIL on the current code for the
   reason the issue describes, and pass once the defect is fixed. Run it with `run_command` and check
   that it fails for that reason (not for a typo or a missing import). Give in `reproduction.test_command`
   the command that runs only that test from the repository root (it is run again by the factory in the
   same sandbox, before and after the fix). Do not fix the defect: only the test.
4. Write `fix_plan` for a confirmed issue: the smallest correct change, the files, the steps, the
   further tests (edge cases near the defect), and the risks.
5. When the sandbox is not configured and you cannot run the test, still write it, say so in `summary`,
   and leave `test_command` set: the factory will report that it could not run.

{% include 'shared/related.md' %}
