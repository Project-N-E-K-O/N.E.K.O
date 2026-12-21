---
name: neko-plugin
description: Work on N.E.K.O plugins end to end. Use when the user asks to create, modify, review, run, debug, inspect, document, validate, package, or reason about N.E.K.O plugins, plugin.toml, plugin SDK usage, plugin UI surfaces, plugin CLI tooling, plugin runtime behavior, or plugin system contracts.
---

# N.E.K.O Plugin

Single entry point for N.E.K.O plugin work: understand the contract, edit,
validate, and review your own work before you report back. "The plugin
directory" below is the folder holding `plugin.toml`; it is the only place you
write.

This skill is a condensed copy. The full pages are in
[docs/plugins](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/docs/plugins);
each reference names the ones it condenses. If they disagree, the docs page is
newer. If a page and the code disagree, the code wins.

## Hard Constraints

One-line reasons are in the plugin's `AGENTS.md`; full reasons and how to
escalate in `references/execution-boundary.md`.

1. Do not edit N.E.K.O itself
2. Do not import host internals
3. Do not call N.E.K.O's local services directly
4. Do not use `print`
5. Do not log conversation text, secrets, or tokens
6. Do not hard-code paths
7. Do not block the event loop
8. Do not use `requirements.txt`
9. Do not commit `vendor/`, binaries, or files over 2 MiB
10. Do not use `eval`/`exec`/`pickle`/`shell=True`/`verify=False`

## Which Feature for Which Wish

| The user wants | Use | Read |
|---|---|---|
| she does a task on request | `@plugin_entry` | `core-plugin-contract.md` |
| she uses it in the middle of a conversation | `@llm_tool` | `plugin-system-surface-map.md` |
| she speaks up by herself | `self.push_message(...)` | same |
| it reacts to what is said | `self.bus.conversations_v2.watch(...)` | same |
| it asks an AI model | `self.ctx.models.get_client()` | same |
| it repeats work | `@timer_interval` | `runtime-model.md` |
| the user can change settings | a table in `config.example.toml`; the app draws the form | `plugin-system-surface-map.md`, Storage |
| a panel with buttons, forms, tables | Hosted TSX | `hosted-ui-authoring.md` |
| its own web page or web app | `static/`, `[plugin.service]` | `plugin-system-surface-map.md` |
| a bridge from an external protocol | `type = "adapter"` | same |

The old `extension` package type was removed
([migration guide](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/migration-v0.9.md)).

## CLI

From a N.E.K.O source checkout: `uv run neko-plugin <command> <plugin>`, where
`<plugin>` is an id in the checkout's plugin folder or a path. A checkout
(Route A) is the recommended way to develop. With only the desktop app (Route B)
you cannot run any `neko-plugin` command: say so instead of guessing. The app
has buttons for the same checks; ask the user to press them
(`references/plugin-cli-and-debugging.md`, "Without a Checkout"). Set up a
checkout only after the user agreed ("Setting Up Route A" there).

| Command | Use |
|---|---|
| `init`, `setup-repo`, `create-repo` | create a plugin; add support files; create its GitHub repository |
| `check`, `check -r` | fast check; strict check before a release (tests, package, hash) |
| `lint` | the pinned ruff check of Market CI (`# noqa` is ignored) |
| `sync --clean` | rebuild `vendor/` from `pyproject.toml` |
| `precheck` | lint, sync, and `check -r`: the gates of Market CI |
| `build`, `analyze`, `publish` | package; compare plugins for a bundle; release |

Order: `check`, `lint`, `sync --clean`, `precheck`. When the plugin has its own
Git repository outside the checkout's plugin folder, `check -r` and `precheck`
fail on uncommitted changes. Do not commit for the user unasked; report the
actual result.

## Workflows

### Create a Plugin (only when no plugin exists yet)

If the current folder has a `plugin.toml`, skip to Modify.

1. Read `references/plugin-creation-workflow.md`.
2. Ask only what is unresolved: name, purpose, type, first version, out of
   scope. Show the Identity Lock and a short design brief.
3. After confirmation, scaffold with `neko-plugin init` or the app's Plugin
   forge. Never write the first files by hand.
4. Add `DESIGN.md`. Read `references/core-plugin-contract.md` before you change
   the manifest, permissions, entries, or UI.
5. Validate.

### Modify

1. Read `DESIGN.md` if present, then `plugin.toml`, the entry class, nearby
   files, and tests.
2. Check the request against the plugin's purpose and out-of-scope list.
3. Make the smallest change inside the plugin directory, then validate.

### Debug

Follow the debugging order in `references/plugin-cli-and-debugging.md`. Read the
plugin's log first.

### Review

Lead with findings ordered by risk. Check that:

- writes stay in the plugin directory and only public SDK imports are used;
- identity fields agree; `[permissions]` matches what the code does, each with a
  reason a user understands;
- entries, tools, and lifecycle hooks are `async def`, and nothing blocks;
- the code works in its own process and in a shared worker
  (`references/runtime-model.md`);
- generated output (`vendor/`, packages) is regenerated, not edited;
- no check, rule, or baseline was loosened; `ruff.toml` and
  `.github/workflows/` are unedited (refresh them with
  `setup-repo --upgrade-github-actions`);
- no dead code, commented-out code, or debug output remains;
- nothing downloads and runs code at run time;
- temporary notes are gone, and the checks cover the change.

### Escalate

If the goal needs a change in N.E.K.O, stop and follow the escalation section of
`references/execution-boundary.md`.

## Reference Map

- `references/runtime-model.md`: where a plugin runs, event loops, timeouts,
  timers, start, stop, crash, start on demand. Read it before any lifecycle or
  background work.
- `references/execution-boundary.md`: the hard constraints with reasons, allowed
  imports, escalation.
- `references/core-plugin-contract.md`: identity, `plugin.toml`, permissions,
  entries, routers, i18n, UI modes.
- `references/plugin-system-surface-map.md`: the SDK, one line per feature:
  storage, tools, `push_message`, memory, models, cards.
- `references/dependencies-and-market.md`: Python packages, `vendor/` and
  `uv.lock`, Market rules.
- `references/plugin-creation-workflow.md`: questions, design brief, scaffold.
- `references/plugin-cli-and-debugging.md`,
  `references/plugin-checks-and-tests.md`: commands, app buttons, debugging
  order, what the checks cover, tests.
- `references/hosted-ui-authoring.md`, `references/hosted-ui-api.md`: panels in
  TSX and Markdown.

Do not answer from memory when a reference covers the question.
