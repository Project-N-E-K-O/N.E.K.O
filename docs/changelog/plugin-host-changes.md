# Plugin host changes since 2026-11-15

**Historical snapshot, kept up to date.** This page lists, by merge date, the changes in the N.E.K.O host that affect plugins, so you can tell whether your plugin needs a change. How to write a plugin today is described in the [Plugin Development Guide](/plugins/); this page only says what changed when and whether you have to follow. Chinese version (the primary copy): [插件作者须知：本体变更记录](/zh-CN/changelog/plugin-host-changes).

## How to use this page {#how-to-use}

1. Read [the three questions asked most often](#top-three) first: pushes, freezing, and the direct path in merged mode.
2. Then check the [must-change table](#must-change). If your plugin uses a pattern listed there, it has to change.
3. Then scan [should change](#should-change). The plugin still runs without the change, but its behavior is different or it gets new warnings.
4. For the background of one change, look up the PR number in the [full list](#full-list). Every item links to its PR.
5. Changes that only affect the `neko-plugin` command line and publishing are collected in [Toolchain](#toolchain) at the end.

Each item ends with what the plugin has to do:

- **Must change**: a plugin that uses this pattern now errors, cannot be called, or gets wrong results.
- **Should change**: it still runs, but the behavior changed or `neko-plugin check` warns.
- **Optional**: a new capability. Use it if it helps.
- **No change**: for your information only.

## The three questions asked most often {#top-three}

**Pushes (`push_message`)**

- In the turn a push starts, she can by default use only the tools **your own plugin** registered, plus two read-only built-in lookups ([#5046](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5046)). If your plugin relies on her calling another plugin in that turn, call it yourself with `self.plugins.call_entry(...)` and push the result. The user can allow a plugin in the settings; a plugin cannot ask for that itself. A few cases, such as live voice, are not limited; see [Which tools a push may use](/plugins/push-message#which-tools-a-push-may-use).
- New `metadata={"speech_only": True}` ([#5035](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5035)): when **every** push in a turn declares it, she only speaks and runs no tool. It has no effect if the same turn also has a push without it, if the push arrives with the user's next message, or in realtime voice. Add it to pushes that relay chat comments, group messages or match commentary, but do not rely on it alone. See [Speech only](/plugins/push-message#speech-only-speech-only).
- She retells the text of a push in her own words; it is not read out word for word, and very long text is cut ([#4637](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4637), [#4687](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4687)). Content the user must see exactly as written goes out with `visibility=["chat", "hud"], ai_behavior="blind"`, plus a short push with the facts for her. The length limits are in [Size limits](/plugins/push-message#size-limits).

**Freezing (freeze / `can_freeze`)**

- The `startup`, `freeze` and `unfreeze` hooks must be `async def`. A plain `def` is refused before it is called ([#4886](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4886)). `shutdown`, `config_change` and `can_freeze` are not affected.
- New `@lifecycle(id="can_freeze")` hook and start on demand ([#4766](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4766)). Both are optional; without them nothing changes.
- Asking `can_freeze` several times in a row could wrongly refuse a freeze now and then. This is fixed ([#5048](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5048)). **No change** in plugins.

**Direct path by default in merged mode ([#5043](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5043))**

Only the connections between services inside the N.E.K.O main program changed. The plugin server and plugin processes talk to each other as before. **No change** in plugins.

## Must change: checklist {#must-change}

| If your plugin… | Change it like this | PR |
|---|---|---|
| has a `startup` / `freeze` / `unfreeze` hook written as plain `def` | Make it `async def` | [#4886](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4886) |
| has a `@plugin_entry` or `@llm_tool` written as plain `def`, or `@llm_tool(timeout=...)` above 300 | Make it `async def`; `timeout` at most 300. `neko-plugin check` and the Verify workflow on GitHub now report these as errors | [#5058](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5058) |
| relies on her calling another plugin's tool in the turn a push starts | Call it in your code with `self.plugins.call_entry(...)`, then push the result. The cases that are not limited are listed in [Which tools a push may use](/plugins/push-message#which-tools-a-push-may-use) | [#5046](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5046) |
| lets other plugins call a method **by its name** that is neither a `@plugin_entry` nor registered with `register_dynamic_entry()` (including methods only listed in `[[plugin.entries]]`), or has a called method written as plain `def` | Write every such method as `async def`: a plain `def` method cannot be called at all, declared or not, by anyone (`Entry must be 'async def'`). Other plugins reach only registered entries: add `@plugin_entry(id=...)` to the method or register it with `register_dynamic_entry()`. Methods starting with `_` and properties cannot be reached at all; wrap them in a public `async` method with `@plugin_entry`. Callers that used `entry_<id>` aliases switch to the registered id. For calls by name from the host (UI, panels, the Agent), `[[plugin.entries]]` still works, and undeclared public `async def` methods still work in this version (with a deprecation warning saying a later version will refuse them) | [#4025](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4025) |
| subscribes with `ctx.reply_tail.subscribe(entry_id)` to an entry that is not a registered public entry | Make the target a `@plugin_entry`, an entry in `__routers__`, a method declared in `[[plugin.entries]]`, or an entry from `register_dynamic_entry()` | [#4009](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4009) |
| uses `plugins.call` / `call_event` to trigger another plugin's `lifecycle`, `timer` or `message` handler | Such calls now get no result (error type `PluginEntryNotFoundError`). Expose what others should call as a `@plugin_entry` (callers use `call_entry`) or a `@custom_event` (callers use `call_event`) | [#4574](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4574) |
| has `[plugin] dependencies` in `plugin.toml` that is not a plain list of plugin ids (for example tables), or contains an empty string or the plugin itself | Such items never took effect; the dependency is skipped (since #4089 loading also logs a warning). Put only plugin id strings in `dependencies`; for version ranges use `[[plugin.dependency]]` (with `untested`, unless `conflicts = true`) | [#4089](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4089) |
| calls or depends on a removed built-in plugin: `game_agent_minecraft`, `claude_companion`, `netease_music`, `music_pusher`, `jukebox_controller`, `app_launcher` | Remove those calls and dependencies, or make them optional | [#4131](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4131) |
| opens a path outside the plugin folder and the data folder with `FileDownload` in a hosted panel | Open only files in the plugin folder or under `self.data_path()`; copy other files into the data folder first, or use `href` / `dataUrl`. Buttons and forms with `confirm` now really show a confirmation, so test them again | [#4125](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4125) |
| registers chat tools other than through the SDK | Use `@llm_tool`, or `self.register_llm_tool(...)` / `register_llm_tool_async(...)`. See the [`@llm_tool` change note](/changelog/plugin-llm-tool-sdk) | [#4353](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4353) |
| has a `[permissions]` table in `plugin.toml` that misses permissions the code uses | Complete it in `[permissions.require]` / `[permissions.ask]`, each item with a `reason`. A missing item makes `neko-plugin check` report an error and stops publishing. For plugins with no table at all, see "Should change" below | [#3940](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3940) |
| writes `persist_mode = "always"` / `"disabled"` or `backend = "sqlite"` in `[plugin_state]`, or `enabled` in `[plugin.database]` / `[plugin.store]` as a string | `persist_mode` accepts only `"auto"`, `"manual"` and `"off"`; `backend` only `"file"`, `"memory"` and `"off"` (a wrong one keeps the plugin from starting); write `enabled` as a boolean (a string such as `"false"` is read as on). `neko-plugin check` reports these as errors and publishing stops | [#3850](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3850), [#3887](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3887) |

A plain hook made async:

```python
# Before
@lifecycle(id="startup")
def on_startup(self, **_):
    self.client = make_client()

# Now
@lifecycle(id="startup")
async def on_startup(self, **_):
    self.client = make_client()
```

`dependencies` rewritten:

```toml
# Before (tables inside dependencies: this never took effect, the dependency is skipped)
# [plugin]
# dependencies = [{ id = "weather", untested = ">=1.0.0,<3.0.0" }]

# Now
[plugin]
dependencies = ["weather"]

# With a version range
[[plugin.dependency]]
id = "weather"
untested = ">=1.0.0,<3.0.0"
```

## Should change {#should-change}

| If your plugin… | What to do | PR |
|---|---|---|
| makes blocking calls in `async` code (`time.sleep`, `requests`, `subprocess.run`, large file reads and writes, long computations) | A plugin may share one process and one event loop with other plugins. Move blocking calls into `await asyncio.to_thread(...)`, or use an async client such as `httpx.AsyncClient`. `isolation = "dedicated"` in `[plugin]` only keeps your plugin from holding up other plugins; a blocking call still stalls your own entries and panel, so it does not replace the fix above. See [Where your plugin runs](/plugins/runtime-model#where-your-plugin-runs) | [#4714](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4714) |
| has entries without `timeout` and relies on them stopping after about 30 seconds | Entries without `timeout` called from the UI, a panel or a card now get 300 seconds instead of 30. Write `@plugin_entry(timeout=...)` if you need another limit. Above about 300 seconds, `props.api.call` in a panel also needs `timeoutMs`, and an action on a chat card is cut off after about 310 seconds whatever the entry declares. On a timeout or a dropped request, the entry coroutine is cancelled at its current `await`, and what it did before is not undone; work already handed to `asyncio.to_thread` or another thread keeps running. The operation may therefore be partly or fully done, so a timeout alone does not mean a retry is safe | [#5065](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5065) |
| treats `self.plugins.require_enabled()` as "the plugin exists", or filters with `self.plugins.list(enabled=...)` | `require_enabled()` now returns an error for a disabled plugin; `list(enabled=...)` now filters by the real enabled state | [#5067](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5067) |
| keeps the absolute path of its code folder, or edits `plugin.toml` in the code folder at run time | After an install or upgrade, each version's code lives in a different folder. Build resource paths from `self.plugin_dir` or `Path(__file__).parent` when you need them; keep lasting data under `self.data_path()`; read and write settings with `ctx.get_own_config()` / `update_own_config()` and their siblings. A `config_change` handler must accept the new `mode="sync"` | [#4510](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4510) |
| uses `ctx.query_memory` and checks the old placeholder text for "no memory" | It now returns what was really recalled, or an empty string. Also handle the new `MEMORY_QUERY_NOT_READY` and `BUSY` errors | [#3799](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3799) |
| uses memory, conversations, models, network, files, child processes or other abilities that need permission (including plugins with no `[permissions]` table yet) | Declare them truthfully in `[permissions]`. Without the table, `neko-plugin check` warns and the user sees the undeclared items when starting the plugin. When you add the table, give every `ask` item used in timers, at start-up or in background threads `background = true` and `background_reason`, or the user can no longer choose "allow any time" (plugins without a table are not limited this way). Handle refusals (`PermissionDeniedError`, `PermissionError`) as shown in [Handle a refusal](/plugins/permissions#handle-a-refusal). Simulate refusals in tests with `FakePermissions` | [#3938](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3938), [#3961](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3961), [#4126](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4126), [#4219](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4219) |
| calls other plugins from a top-level entry, or starts tasks with `create_task` that send requests before the entry returns | Those nested calls get at most the time the entry has left, otherwise `DEADLINE_EXCEEDED`. For long work, raise the entry's `timeout` (`0` means no limit) and also pass enough time to `self.plugins.call_entry(..., timeout=...)`, which waits only 10 seconds by default | [#3952](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3952) |
| relies on `__freezable__` to keep state across a freeze | The listed attributes must be serializable. If the state cannot be saved, the freeze no longer counts as done | [#4092](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4092) |
| uses `window.confirm`, `<form action>` or `form.submit()` in a hosted panel | Use `useConfirm()` for confirmations; use only `<form onSubmit>` and call `props.api` in it | [#3982](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3982), [#5074](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5074) |
| has top-level names `require`, `exports` or `module` in a hosted TSX panel | Rename them | [#4705](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4705) |
| branches on the `error` returned by `register_llm_tool_async` / `unregister_llm_tool_async` | `register_llm_tool_async` can return the new `plugin_stopped`; some cases of a request that was never sent, which used to give `timeout`, now give `busy` (retry is fine) | [#4124](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4124), [#4161](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4161) |
| reaches the host other than through the SDK | Use the SDK: `ctx.models`, `push_message`, `ctx.reply_tail` and so on | [#3978](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3978) |
| has entry parameters without descriptions | Give every field in the entry's `input_schema` a clear `description`; the Agent fills in arguments from it | [#3673](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3673) |

## Full list (newest first) {#full-list}

Dates are the merge times on GitHub (UTC).

### 2026-12-20

- [#5067](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5067) `self.plugins.require_enabled()` returns an error for a disabled plugin; `self.plugins.list(enabled=...)` / `list_ids(enabled=...)` used to treat every plugin as enabled and now filter by the real state. A plugin on standby that became unusable is started by the host. **Should change** (see the table).
- [#5065](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5065) Entries without `timeout` called by the user from the UI, a panel or a card get 300 seconds, like calls from the Agent (before: 30). The default `timeoutMs` of `props.api.call` in hosted panels follows at 315 seconds; longer entries need `timeoutMs` in panels, and chat card actions are always cut off after about 310 seconds. On a timeout the entry coroutine is cancelled at its `await` while work in threads keeps running, so the operation may be partly done; do not retry on a timeout alone. **Should change** (see the table).
- [#5058](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5058) `neko-plugin check` reports new errors: `@plugin_entry`, `@llm_tool` and the `startup` / `freeze` / `unfreeze` hooks written as plain `def`, and `@llm_tool(timeout=...)` above 300. A plugin with a TSX panel keeps running even with `activation = "on_demand"`. `check` knows `[plugin.toolbar]`. **Must change** (with these patterns).
- [#5074](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5074) A `<form>` in a hosted panel: the submit button and Enter both run `onSubmit`; the browser's own submit no longer happens and `form.submit()` does nothing. **Should change** (with `action` or `form.submit()`).
- [#5057](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5057) Tool calls that did not run in a push turn no longer count as done. **No change**.
- [#5064](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5064) Default texts of the hosted panel components (`DataTable`, `ActionForm` and others) follow the UI language; texts you pass stay as they are. **No change**.
- [#5063](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5063) The plugin documentation was rewritten against the current code (English, Chinese, Japanese). Most items on this page are described there as they work today.

### 2026-12-19

- [#5046](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5046) In a push turn she can by default use only this plugin's tools plus two read-only built-in lookups; the user can allow more in the settings, a plugin cannot ask for it. **Must change** (if you rely on her calling another plugin in that turn). See [Which tools a push may use](/plugins/push-message#which-tools-a-push-may-use).
- [#5035](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5035) `push_message(..., metadata={"speech_only": True})`: when every push in a turn declares it, she only speaks and runs no tool; only the boolean `True` counts. No effect in a turn with an undeclared push, for a push that arrives with the user's next message, or in realtime voice. **Should change** (for pushes that relay what others said).
- [#5048](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5048) Fixed occasional wrong refusals when `can_freeze` is asked several times in a row. **No change**.
- [#5043](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5043) In merged mode the services inside the main program talk directly; the plugin server and plugin processes work as before. **No change**.

### 2026-12-17

- [#3673](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3673) When the Agent picks an entry, it fills in arguments from the `description` of each field in `input_schema` (descriptions are shortened and the number of fields is limited). **Should change**: describe your fields.

### 2026-12-16

- [#4884](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4884) `GET /api/tools` has new read-only `permissions` and `risk_tier` fields, computed from `[permissions]` and `@llm_tool(permissions=...)`. `_ctx` is filled in by the host; plugins should not put fields into it. **No change**.

### 2026-12-15

- [#4886](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4886) `startup`, `freeze` and `unfreeze` must be `async def`; a plain one gives `Lifecycle handler '<id>' must be 'async def'`. The project created by `neko-plugin init` uses `async`. **Must change** (with plain hooks).
- [#4883](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4883) `neko-plugin check` knows the `isolation` key (`auto` / `shared` / `dedicated`). **Optional**.

### 2026-12-14

- [#4853](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4853), [#4857](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4857) The user can pin a plugin to the chat toolbar. The new `plugin.toml` table `[plugin.toolbar]` (`default_action`, `entry_id`, `motif`) recommends what a click does; if one key is wrong, the whole table is ignored. A one-click run works only for entries without required parameters. **Optional**. See [`[plugin.toolbar]`](/plugins/plugin-toml).

### 2026-12-11

- [#4766](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4766) `[plugin_runtime]` gets `activation = "always" | "on_demand"` (default `always`) and `idle_freeze_seconds`; the new hook `@lifecycle(id="can_freeze")` can veto a freeze by returning `False` or `{"allow": False, "reason": ..., "wake_at": ...}`. Without these nothing changes. **Optional**; a plugin with `on_demand` and timers or background work should handle `can_freeze`. See [Start on demand](/plugins/runtime-model#start-on-demand).
- [#4777](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4777) A plugin with `on_demand` should be packaged with the current `neko-plugin build` (with an up-to-date `plugin.meta.json`) so the host can confirm every entry's parameters and put the plugin on standby. **Optional**.
- [#4714](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4714) Shared processes: a plugin may share one process and event loop with other plugins. New `isolation = "auto" | "shared" | "dedicated"`. **Should change** (see the table).
- [#4705](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4705) Most compile rules for hosted TSX panels are looser; new rule: no top-level names `require`, `exports` or `module`. **Should change** (if you use those names).

### 2026-12-10

- [#4510](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4510) After an install or upgrade each version's code lives in its own folder; `[plugin]` and `[permissions]` are read only from the packaged `plugin.toml`; settings the user can change live in the data folder; `config_change` gets `mode="sync"`; the folder of `register_static_ui` must be inside the plugin's code or data folder. **Should change** (see the table).
- [#4724](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4724) The `id` in a package's `manifest.toml` may contain only letters, digits, `.`, `_` and `-`; if the target folder already exists, the install reports a conflict instead of overwriting it. **No change** (unless your id breaks the rule).

### 2026-12-09

- [#4687](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4687) Text pushed to her is limited in length per item and per batch, and longer text is cut; chat bubbles and cards still get the full content. **Should change**: keep text for her short.

### 2026-12-08

- [#4637](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4637) The host no longer reads `direct_reply`. The summary in `finish(...)` and the text of `push_message(ai_behavior="respond")` are always retold by her. **Should change**: write facts, not instructions to her; use `ai_behavior="blind"` for content shown as written. See [Talking through the character](/plugins/character-dialogue).

### 2026-12-07

- [#4608](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4608) The last assistant message sent through `ctx.models.get_client()` may carry `"prefix": true` so the model continues from it; an upstream model without support may return an error, so handle it. **Optional**.

### 2026-12-06

- [#4574](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4574) Triggering another plugin's `lifecycle`, `timer` or `message` handlers gets no result (error type `PluginEntryNotFoundError`). **Must change** (with this pattern; see the table).

### 2026-12-05

- [#4503](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4503) An entry and a timer or lifecycle handler with the same id no longer replace each other; scanning for entries no longer runs properties. **No change**.
- [#4123](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4123) `api.parseDocument()` in hosted panels: calls made close together share one confirmation; a call while it is open returns `document_parse_busy`; the time spent confirming counts toward `timeoutMs`. **Should change**: start a batch in one handler and do not retry `document_parse_busy` automatically.

### 2026-12-04

- [#4422](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4422) A plugin can run its own local HTTP / SSE / WebSocket service that its panel reaches on the same address: `[plugin.service]`, `@service.asgi()`, `self.service`, panel `mode = "service"`; declare `system.network:listen` in `[permissions.require]`. A member of your own named `service` keeps working; rename it only if you want to use the new `self.service`. **Optional**.

### 2026-12-02

- [#4353](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4353) Chat tools are registered only through `@llm_tool` or `self.register_llm_tool(...)` / `register_llm_tool_async(...)`; other ways are no longer supported. **Must change** (if you use another way). See the [`@llm_tool` change note](/changelog/plugin-llm-tool-sdk).

### 2026-12-01

- [#4289](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4289) A Plugin Workshop project marked "in development" registers no chat tools: `register_llm_tool_async` returns `error="in_development"`; the synchronous `register_llm_tool` still returns `True`, but the tool is not registered. Such projects are not hot-reloaded automatically either. Plugins in the normal plugin folder are not affected. **No change**.

### 2026-11-30

- [#4285](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4285) For a plugin without declared permissions, the user confirms the high-risk items found by the check before a manual start. **Should change**: declare `[permissions]`.
- [#4300](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4300) A permission `reason` or `background_reason` written as a table by language (such as `reason = { en = "...", zh-CN = "..." }`) is now shown in the user's language. **Optional**.
- [#4291](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4291) A new optional contract for image generation plugins: an entry takes `mode`, `prompt` and `output_path` and returns `{output_path, mime, alt, ...}`. **Optional**.

### 2026-11-29

- [#4215](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4215) A plugin package can ship `pyproject.toml` and `uv.lock` without `vendor/`: the dependencies are installed after the user confirms on the first start, and until then the plugin shows `dependencies_pending`. The lock may contain only wheels from a package index, with hashes. Packages with their own `vendor/` are not affected. **Optional**.

### 2026-11-28

- [#4219](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4219) On first start, first use and upgrade, the user sees permissions grouped by risk, including items the check found but the plugin did not declare. **Should change**: declare `[permissions]`.

### 2026-11-27

- [#4089](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4089) A set of contract fixes:
  - Tables, empty strings or the plugin's own id in `[plugin] dependencies` never took effect (the dependency is skipped); loading the settings now also logs a warning. Use `[[plugin.dependency]]` for version ranges. **Must change** (if yours does not fit; see the table).
  - A run that times out has the status `timeout`; an entry's own `timeout` applies, and cancellation reaches the plugin.
  - `self.config.profile_create` / `profile_update` / `profile_delete` / `profile_activate` work, for the plugin's own profiles only.
  - `NaN` and `±Inf` in panel data and panel action results become `null`.
  - `BusList.filter` gets `<field>_re` regular-expression filters and `since_ts` / `until_ts` time filters.
  - `_ctx` is filled in by the host; plugins should not put fields into it.
- [#4164](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4164) Network, process and file use in the plugin's own threads, thread pools and `asyncio.to_thread` also counts as the plugin using the matching permission. **Should change**: add `background = true` to `ask` items used in the background.
- [#4161](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4161) `register_llm_tool_async` can return the `error` `plugin_stopped`. **Should change** (if you branch on `error`).

### 2026-11-26

- [#4131](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4131) Six built-in plugins were removed: `game_agent_minecraft`, `claude_companion`, `netease_music`, `music_pusher`, `jukebox_controller`, `app_launcher`. **Must change** (if you call or depend on them).
- [#4125](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4125) In hosted panels, `FileDownload` opens only paths in the plugin folder or the data folder; `confirm` on `ActionButton` and `ActionForm` now shows a confirmation (before, it never appeared in a panel). **Must change** (if you open other paths).
- [#4126](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4126) For a plugin with a `[permissions]` table, the user can choose "allow any time" only for `ask` items with `background = true` (or items in `require`); plugins without the table are not limited this way. **Should change**: when you add the table, give `ask` items used in the background `background = true`.
- [#4099](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4099) Network use, child processes and file access outside the plugin folder in the plugin process count as the plugin using the matching permission. **Should change**: declare them in `[permissions]`.
- [#4092](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4092) If the state cannot be saved during a freeze, the freeze no longer counts as done; `PluginStatePersistence` writes atomically. **Should change** (see the table).
- [#4118](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4118) Calls through `ctx.models.get_client()` that did not work in some setups (such as Docker) are fixed. **No change**.
- [#3978](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3978) Reach the host only through the SDK (`ctx.models`, `push_message`, `ctx.reply_tail` and so on). **Should change** (if you use another way).
- [#4124](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4124), [#4150](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4150), [#4157](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4157) Results of chat tool registration and removal are more precise: a request that was never sent gives `busy` (before: `timeout`); tool names made only of dots (`.`, `..`) also raise `ValueError` with the synchronous method. **Should change** (if you branch on `error`).

### 2026-11-25

- [#4074](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4074) The user's permission decisions follow the install source: after a reinstall from another source (for example local to Market), earlier "allow" decisions have to be given again. `ctx.permissions` reflects this. **No change**: a plugin must handle "not allowed yet" anyway.

### 2026-11-24

- [#4025](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4025) Calls by name resolve only to registered entries. Other plugins (`call_entry`) reach only `@plugin_entry`, entries in `__routers__` and entries from `register_dynamic_entry()`; methods only listed in `[[plugin.entries]]` and undeclared public methods are out of their reach. Calls by name from the host (UI, panels, the Agent) also accept `[[plugin.entries]]`, and undeclared public `async def` methods still work there in this version (with a deprecation warning saying a later version will refuse them). A plain `def` method cannot be called, declared or not; make it `async def`. `entry_<id>` aliases, names starting with `_` and properties cannot be reached at all; members with SDK decorators such as `@llm_tool` and `@ui.context` are reached only by their registered id. **Must change** (see the table).

### 2026-11-23

- [#4009](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4009) Reply-completed callbacks go only to registered public entries; other targets get no callback. **Must change** (see the table).
- [#4000](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4000) New permission `system.network:listen`: a plugin that opens a port or uses `[plugin.service]` declares it in `[permissions.require]`. `FakePermissions.request()` was removed. **Should change**.
- [#3999](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3999) `@plugin_entry`, `@llm_tool`, `@on_event`, `@custom_event`, `@timer_interval` and others take an optional `permissions=[...]` that narrows one component; listing an id the plugin did not declare means the component is not registered; on `@lifecycle` it stops the plugin from loading. **Optional**. See [Narrow one entry or tool](/plugins/permissions#narrow-one-entry-or-tool).
- [#3997](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3997) `self.config` no longer contains the `[permissions]` table. **No change** (unless you read it).
- [#3993](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3993) `neko-plugin check` points out own event loops (`asyncio.new_event_loop`, `asyncio.Runner`) and `set_default_executor`: code run there loses the calling context. **Should change**: use the runtime's loop or `asyncio.to_thread`.
- [#3982](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3982) A set of fixes plugins can see:
  - Replaying a `BusList` synchronously inside an `async` entry raises `NonReplayableTraceError`; use `await lst.reload_with_async(ctx)`.
  - When a plugin cooperates with a cancellation, the run ends as `canceled` (before: recorded as an error).
  - `get_os_activity_snapshot` returns real data in plugin processes.
  - `window.confirm` does nothing in hosted panels; use `useConfirm()`.

  **Should change** (if you use these).
- [#4011](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4011) The built-in plugins now declare `[permissions]`; use them as examples.

### 2026-11-22

- [#3940](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3940) `plugin.toml` gets `[permissions.require]` / `[permissions.ask]`; each item needs a `reason` and may have `hosts`, `background` and `background_reason`. `neko-plugin check` scans the code and compares: if the table exists but misses something, it reports an error and publishing stops; without any table it warns. The user sees which items were not declared when confirming a start. **Must change** (if the table exists but misses items); **should change** for plugins with no table yet. See [Permissions](/plugins/permissions).
- [#3961](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3961) New `self.ctx.permissions.get(id)` (returns the state) and `self.ctx.permissions.on_change(callback)` (synchronous callbacks only). **Optional**.
- [#3938](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3938) `plugin.sdk.plugin` exports `PermissionDeniedError`, `SystemPermissionDeniedError`, `PermissionState` and `FakePermissions`. On a refusal, `MemoryClient`, `plugins.call`, `call_entry` and `call_event` return `Err(PermissionDeniedError)`. **Should change**: handle refusals. See [Handle a refusal](/plugins/permissions#handle-a-refusal).
- [#3975](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3975) New `await self.register_llm_tool_async(...)` / `unregister_llm_tool_async(name)`, which return the main program's real answer (`ok`, `error` and more). The synchronous methods are unchanged. **Optional**.
- [#3952](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3952) `loop.run_in_executor(None, ...)` carries the caller's context; nested calls in a top-level entry get at most the entry's remaining time. `call_entry` itself waits 10 seconds by default; pass `timeout` for longer calls. **Should change** (long-running plugins; see the table).
- [#3964](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3964) `idempotency_key` in `POST /runs` works: the same plugin, entry and key give back the earlier run. **Should change**: create a new key for each new action and reuse one only to resend the same request.
- [#3947](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3947) Errors from `call_entry` carry the callee's `error_type` and `issues`; `/runs` passes `PLUGIN_OUTPUT_SCHEMA_VIOLATION` through. **No change**.
- [#3974](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3974), [#3960](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3960) After a Market upgrade, a local package install or a replaced built-in plugin, the user may have to decide on permissions again. **No change**.
- [#3928](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3928) Entries on `classmethod`, `staticmethod` and routers also get an `output_schema` from their return annotation, which can add warnings; a dynamic entry whose registration did not go through can be registered again with the same id. **No change**.
- [#3741](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3741) `[plugin.models]` and `ctx.models.get_client()` are unchanged; a newly installed plugin uses the default model slot and can call a model right away. The free tier has a daily quota and returns 429 `agent_quota_exceeded` when it is used up. **Should change**: handle 429.

### 2026-11-21

- [#3887](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3887), [#3850](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3850) An explicit `[plugin_state] persist_mode = "off"` really turns persistence off; `check` reports `persist_mode = "always"` or `"disabled"`, `backend = "sqlite"` and non-boolean `enabled` as errors, so publishing stops; a wrong `backend` keeps the plugin from starting, and a string such as `enabled = "false"` is read as on. **Must change** (see the table).

### 2026-11-19

- [#3799](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3799) `ctx.query_memory` used to return placeholder text; it now returns `{"result": <recalled text, or an empty string>}`, with new errors `MEMORY_QUERY_NOT_READY` and `BUSY`. **Should change** (see the table).
- [#3780](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3780) New read-only `self.ctx.call_chain` tells you who called you. **Optional**. See the [SDK reference](/plugins/sdk-reference).
- [#3771](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3771) `@plugin_entry` gets `output_schema`: an entry whose return annotation is a Pydantic model has its result checked, and a mismatch only logs a warning; with `strict_output=True` it returns the error `PLUGIN_OUTPUT_SCHEMA_VIOLATION`. **No change** (you may see new warnings).
- [#3831](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3831) The package metadata `plugin.meta.json` moves to version 5, and old packages are scanned again on their first start; `timeout` in `[[plugin.entries]]` also applies to router entries, but only to make it shorter than the decorator's. **Should change**: repackage with the current `neko-plugin build`.

### 2026-11-15

- [#3735](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3735) Shared plugin folders: `self.shared_path(...)` writes to your own shared folder, `self.shared_path_of(plugin_id, ...)` reads another plugin's (declare it first in `[plugin.shared] reads = [...]`). **Optional**.
- [#3726](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3726) An unpackaged plugin folder may use hyphens (`my-plugin` for the package `my_plugin`); `[plugin].id` still uses underscores. **No change**.

## Toolchain (`neko-plugin` and publishing) {#toolchain}

These affect only the command line and Market publishing, not how plugins run.

- 2026-12-20 [#5076](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5076): plugin tests run by `check --release` do not write into the user's real data; a test that writes plugin data first calls `monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))`.
- 2026-12-20 [#5072](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5072): a plugin in its own folder no longer has parent folders scanned when its tests run.
- 2026-12-20 [#5066](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5066): plugin tests can use the plugin's own third-party packages; `publish` knows custom package names.
- 2026-12-20 [#5073](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5073): publishing a plugin with `uv.lock` installs its test dependencies from the lock first.
- 2026-12-13 [#4814](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4814): excluded dependency symlinks in nested plugin repositories are no longer reported.
- 2026-12-11 [#4778](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4778): `check` prints more runtime hints (the exit code is unchanged).
- 2026-12-04 [#4462](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4462), [#4466](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4466): with `uv.lock`, `sync` installs exactly what the lock says and `build` leaves `vendor/` out unless you pass `--include-vendor`; outdated locks and sources other than PyPI are rejected; on Linux only manylinux wheels are used.
- 2026-12-03 [#4409](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4409): imports of `plugin.*` and of the plugin's own modules are sorted as third-party, so an old order may give `I001`; fix it with `neko-plugin lint`.
- 2026-11-29 [#3722](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3722): the packaged Plugin Workshop can run the plugin command line; tests get `vendor/` on `sys.path`.
- 2026-11-28 [#4174](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4174): printed `git push` commands use `refs/heads/<branch>`.
- 2026-11-27 [#4148](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4148), 2026-11-25 [#4095](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4095): the permission scan in `check` finds slightly different items and groups its output differently.
- 2026-11-22 [#3965](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3965), [#3942](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3942), [#3900](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3900), [#3898](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3898): printed commands are quoted; the link scan skips gitignored paths; `check` accepts `document:parse`.
- 2026-11-21 [#3864](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3864): `publish` exits with 1 on a superseded release and prints the Market recovery link.
- 2026-11-20 [#3829](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3829): `check` prints non-blocking `[ADVISORY]` hints.
- 2026-11-15 [#3737](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3737): projects created by `neko-plugin init` include `AGENTS.md` and other guides for coding assistants.

## Adding to this page {#how-to-add}

When a change that affects plugins is merged, add an item like this:

1. Put it under its date in the [full list](#full-list), creating the section if needed. Use the GitHub merge time (UTC), newest first.
2. Say which PR (with a link), what changed (name the API, `plugin.toml` key or hook), and what plugins have to do (must change / should change / optional / no change).
3. For "must change" and "should change", also add a row to the matching table at the top. Changes to the command line and publishing go to [Toolchain](#toolchain).
4. Describe current usage on the owning page under `docs/plugins` and only link to it here.
5. Change both copies together: this page and the [Chinese version](/zh-CN/changelog/plugin-host-changes).
6. Only list behavior that has been merged and is public.
