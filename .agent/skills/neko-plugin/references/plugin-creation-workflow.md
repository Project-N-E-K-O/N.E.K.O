# Plugin Creation Workflow

Only for a plugin that does not exist yet. If the folder already has a
`plugin.toml`, skip this page: `init` must not run again.

Full page: [Quick start](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/quick-start.md).

## Questions

Ask these unless the conversation already answered them, in words the user
understands. Infer the architecture from the answers; do not ask the user to
design entries.

1. What should the plugin be called?
2. What is it for?
3. Which type fits? Plugin (default), or adapter: a bridge from an external
   protocol into N.E.K.O plugin calls.
4. What should the first version do? Tasks she carries out on request, a tool
   she uses in the conversation, speaking up by herself, background work or
   timers, reacting to what is said, a panel, settings, external services or
   devices, AI model calls.
5. What is out of scope for the first version?

Ask more only when the answers are vague or touch one of these: credentials,
stored data, reading conversations or memory, background work, third-party
packages (`dependencies-and-market.md`), or anything that needs a host change
(`execution-boundary.md`).

Derive `plugin_id` from the name (`core-plugin-contract.md`, Identity Lock).

## Design Brief

Show a short brief before you implement. After confirmation and scaffolding,
save it as `<plugin_dir>/DESIGN.md`:

```md
# <Plugin Name> Design Brief

## Identity Lock
- plugin_id:
- name:
- entry:
- main class:

## Purpose

## First Version

## Out of Scope

## Technical Needs
- entries and tools:
- permissions, each with its reason:
- UI surfaces:
- settings and stored data:
- background work:
- external services and packages:

## Open Risks
```

## Scaffold

Never write the files by hand. The scaffold has everything the checks expect.

- Source checkout: `uv run neko-plugin init <plugin_id> --name "<Plugin Name>"`
  (`--type adapter` for an adapter). The folder is the plugin's own Git
  repository and its only source: no second copy, no symbolic link.
- Desktop app: Developer center > Plugin forge > New plugin.

Then:

1. Read the generated files, `AGENTS.md` included, and compare the Identity
   Lock.
2. Write `DESIGN.md`.
3. Add i18n (`zh-CN` and `en`) and the `[permissions]` table
   (`core-plugin-contract.md`).
4. Implement inside `<plugin_dir>`. For a panel, start from a built-in one:
   [lifekit](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/lifekit/ui/panel.tsx),
   [mcp_adapter](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/mcp_adapter/ui/panel.tsx).
5. Validate in the order of `plugin-cli-and-debugging.md`.

## Default Location [checkout only]

Without `--output`, `init` creates the plugin at `plugin/plugins/<plugin_id>/`
inside the checkout.
