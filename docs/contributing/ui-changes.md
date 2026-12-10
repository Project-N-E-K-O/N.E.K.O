# UI Changes

**Status: current contract.** This page is the repository process for pull requests that change the user interface: what to include, how they are reviewed, and how to propose a change to the design-language spec. The design rules themselves are not repeated here.

## One spec, linked from everywhere else

The UI follows one design language, Qingchuang (day) and Xinghui (night). Its rules live in a single file, the [design-language spec](/design/ui-overhaul/00-design-language) (Chinese-only): philosophy, rules and variable values, motion, templates, self-checks, and a record of design decisions. The style library is `static/css/neko-ui.css` and the control factory is `static/neko-ui.js`.

Other documents link to the spec instead of copying its rules. Copies drift apart: in #4629 the agent rules file and the skill each repeated parts of the spec, and the skill's font-weight rule had already diverged from it. Elsewhere, write only pointers to the spec and things the spec does not contain, such as past mistakes, review practice, and this process.

## Before you start

- Read the spec and the `ui-system-refactor` skill in `.agent/skills/`. Its [list of past mistakes](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/.agent/skills/ui-system-refactor/references/pr-pitfalls.md) (Chinese) collects problems that UI pull requests and prototypes actually ran into. It started with #4619 and #4629 (#4629 repeated several of #4619's because they were only written in review comments) and has since grown to cover the plugin manager, the task floating window prototype and more.
- Use the existing controls and `--nk-*` variables. If a control is missing, add it to the library first instead of building it inside one page.

## What a UI pull request includes

- Before-and-after screenshots or a recording, for both the day and the night theme.
- The self-checks from section 5 of the spec that you ran, with the commit, the command, and the result. `design-lint.cjs` runs in PR CI; most other checks run locally.
- The real-page jobs in `.github/workflows/unit-test-shards.yml` are skipped on pull requests and only run after merge. If your change touches standalone pages or desktop windows, run them once on your branch and link the run. For a branch in this repository: `gh workflow run unit-test-shards.yml --ref your-branch`. For a branch in your fork: enable Actions in the fork, then add `-R your-account/N.E.K.O`. If neither works for you, ask a maintainer in the pull request.
- A "not verified" list: for example the desktop app, other palettes, all eight UI languages, or the window running in the background. Do not report checks you did not run.

## Changing the design-language spec

Do not edit the spec in passing inside a feature pull request. When your change really needs a different rule:

1. In the pull request description, list the sections you change and why, and which existing screens the new rule affects.
2. The check **Design spec change needs owner approval label** (`.github/workflows/design-language-guard.yml`) fails on any pull request to `main` that edits, deletes, or renames `docs/design/ui-overhaul/00-design-language.md`. Its log lists the sections the diff touches. Pull requests stacked on another branch do not run it until their base is changed to `main` and they are pushed again.
3. The check passes once the project owner has read the change and applied the `design-language-approved` label. **Contributors, including AI agents, never create or apply this label.**
4. In the "design decisions" part of the spec, record only what actually happened. Do not add an exception to a rule so that your own code passes; change the code instead.

What the check does not do:

- It is not a lock. It is not a required status check, and it only makes the edit visible. The decision stays with the project owner.
- It watches that one file only. Changing the value of an existing `--nk-*` variable in `static/css/neko-ui.css`, or writing new rules into other documents, changes the design without touching the spec. Reviewers look for both.
- Once the label is on, later pushes stay green. If you change the spec again after approval, say so in the pull request.

## Reviewing UI pull requests

UI problems are rarely visible in the code alone. Reviewers:

- run the pages before and after the change, including slow or failing requests, double clicks, keyboard use, the eight UI languages at real window sizes, and pages that were not migrated but load the shared library;
- compare before and after side by side, day and night;
- revert each fix and confirm that the test meant to catch it fails;
- check whether the related CI jobs actually ran or were skipped;
- re-run their reproductions on the latest head after the author pushes;
- mark each finding as measured (with script and output) or inferred from reading code.

The full procedure, including how contrast is measured, is in [reviewing UI pull requests](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/.agent/skills/ui-system-refactor/references/reviewing-ui-prs.md) (Chinese).
