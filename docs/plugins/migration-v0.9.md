# Migrating older plugins

For a plugin that was written for an older N.E.K.O. Find the old form in the tables and replace it. For a new plugin, start with the [Quick start](./quick-start) instead.

`neko-plugin check` finds many of the old forms:

```bash
uv run neko-plugin check my_plugin
```

Then start the plugin, use every entry once, and look in its log for `Deprecated` and `must be 'async def'`. How to open the log: [When something does not work](./cli-reference#when-something-does-not-work).

## No longer works

Change these first. With them the plugin does not load, or the part in question does not run.

| Old | New |
| --- | --- |
| `type = "script"` | [A normal plugin](#package-types) |
| `type = "extension"`, `[plugin.host]`, `plugin.sdk.extension` | [A router or a normal plugin](#package-types) |
| `from plugin._types.result import ...` | `from plugin.sdk.plugin import Err, Ok, Result, SdkError` |
| Entries as plain `def` | `async def`. Otherwise every call fails with "Entry must be 'async def'" |
| `startup`, `freeze` and `unfreeze` handlers as plain `def` | `async def`. Otherwise the handler does not run |
| `@message(...)` | It never runs. Watch [conversations](./sdk-reference#conversations) instead |
| `@hook`, `@before_entry`, `@after_entry`, `@around_entry`, `@replace_entry` | They never run. Put the code into the entry |
| `self.memory` and the old `MemoryClient` | [Memory](#memory) |
| `where_in`, `where_eq`, `where_contains` and other `where_*` methods, `get_message_plane_all` | [Bus queries](#bus-queries-and-watchers) |
| Your own HTTP request to `/api/tools/register` | It is refused with 403. Use [`@llm_tool`](./tool-calling) |
| `self.register_music_domains(...)` | `push_message()` with the action [`media_allowlist_add`](./push-message#play-audio) |
| `persist_mode = "always"` or `"disabled"` | `"auto"` or `"off"`. See [State kept across a freeze](./storage#state-kept-across-a-freeze) |

## Still works, but change it

A later release can drop these.

| Old | New |
| --- | --- |
| `push_message()` with `message_type`, `content`, `delivery` and similar | [`push_message` v2](#push-message-v2) |
| `reply=True`, `reply=False` in `finish()` | `delivery="proactive"`, `delivery="silent"` |
| A method without a decorator that somebody calls by its name | Declare it with [`@plugin_entry`](./entries) |
| `[plugin_runtime]` and your own settings in `plugin.toml` | Move them to [`config.example.toml`](./storage#settings) |
| `[plugin_checkpoint] freeze_mode` | `[plugin_state] persist_mode` |
| `memory.read`, `conversations.read`, `messages.push` in `call_chain.allows()` | The full [permission ids](./permissions#permission-ids) |

Two more things to do once:

- Add a [`[permissions]`](./permissions) table. If your plugin already has a table of that name for its own settings, rename yours.
- Add [`[plugin.sdk]`](./plugin-toml#plugin-sdk) to `plugin.toml`.

## Package types

**Script.** Turn it into a normal plugin: `type = "plugin"` in `plugin.toml`, or no `type` at all, and a class:

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class MyPlugin(NekoPluginBase):
    @plugin_entry(id="run", description="Do what the script did.", llm_result_fields=["summary"])
    async def run(self, **_):
        return Ok({"summary": "The script has run."})
```

**Extension.** Delete `type = "extension"` and `[plugin.host]`. Then choose one:

- You also maintain the plugin it extended: move the code there as a [router](./router).
- You do not: make it a normal plugin of its own, and [call the other plugin](./sdk-reference#call-another-plugin) when you need it.

Import the names you used from `plugin.sdk.plugin`.

## `push_message` v2

```python
# Old
self.push_message(
    message_type="proactive_notification",
    content="The download is finished.",
    delivery="passive",
)

# New
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "The download is finished."}],
)
```

The old fields are `message_type`, `description`, `content`, `binary_data`, `binary_url`, `mime`, `delivery`, `reply`, `unsafe` and `fast_mode`. Each of them causes a `DeprecationWarning`. What replaces each one is in [`push_message`: from v1 to v2](/changelog/plugin-push-message-v2). How it works now is in [Message delivery](./push-message).

## Bus queries and watchers

| Old | New |
| --- | --- |
| `records.where_eq("type", "plugin_started")` | `records.filter(type="plugin_started")` |
| `records.where_in("source", ["a", "b"])` | `records.where(lambda record: record.source in ("a", "b"))` |
| `records.where_contains("content", "rain")` | `records.where(lambda record: "rain" in (record.content or ""))` |
| `records.where_regex("content", "...")` | `records.filter(content_re="...")`. Also `type_re`, `source_re`, `plugin_id_re` |
| `records.where_gt(...)`, `where_ge`, `where_lt`, `where_le` | `records.filter(priority_min=5, since_ts=start, until_ts=end)`, or `where(function)` |
| Two lists combined with `+`, `&`, `-`, `merge()`, `intersection()` or `difference()` | Do it in your own code, with the ids of the records |
| `get_message_plane_all(...)` | `await self.bus.messages.get(max_count=...)`, at most 1000 records |
| `watcher.start()` in an `async def` | `await asyncio.to_thread(watcher.start)` |

After `where(...)` a list cannot be watched. The full rules are in [Message bus](./sdk-reference#message-bus).

## Memory

| You used the old client for | New |
| --- | --- |
| What the user said recently | `await self.bus.memory.get(bucket_id=character)` |
| What she remembers, as text | `await self.ctx.query_memory(character, "topic")` |
| What she remembers, as a list | `await MemoryClient(self.ctx).search(target=MemoryTarget.private(character), query="topic")` |

`character` is the name of the character. An entry gets it as [`_ctx["lanlan_name"]`](./entries#what-your-entry-receives). The new `MemoryClient` comes from `plugin.sdk.plugin`. It shares only the name with the old one. All three need a declared permission. See [Memory](./sdk-reference#memory).
