# SDK reference

Everything a plugin can import and call, with a link to the page that explains it. The second half explains what has no page of its own: errors, run progress, calls between plugins, memory, conversations and the message bus.

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry
```

Import only from `plugin.sdk.plugin`. [Adapters](./advanced) also use `plugin.sdk.adapter`. Everything else in N.E.K.O can change without notice.

## Imports

| Names | For | Explained in |
| --- | --- | --- |
| `NekoPluginBase`, `neko_plugin` | The plugin class | [Quick start](./quick-start) |
| `plugin_entry` | An entry | [Entries](./entries) |
| `lifecycle`, `timer_interval`, `custom_event`, `on_event`, `quick_action`, `plugin` | Lifecycle handlers, timers, events, quick actions, the short form | [Decorators](./decorators) |
| `message`, `hook`, `before_entry`, `after_entry`, `around_entry`, `replace_entry` | Accepted, but the method is never called | [Decorators](./decorators#accepted-but-never-run) |
| `PluginRouter` | Entries in several files | [Router](./router) |
| `llm_tool`, `LlmToolMeta`, `LlmToolRegisterResult`, `LlmToolUnregisterResult` | Tools the character calls during a chat | [Tools the character can call](./tool-calling) |
| `Ok`, `Err`, `Result`, `unwrap`, `unwrap_or` | Results | [Results and errors](#results-and-errors) |
| `SdkError`, `TransportError` | Errors | [Results and errors](#results-and-errors) |
| `PermissionDeniedError`, `SystemPermissionDeniedError`, `PermissionState`, `FakePermissions` | Permissions | [Permissions](./permissions) |
| `PushMessageResult` | Type of what `push_message()` returns | [Message delivery](./push-message) |
| `ChatCard`, `PluginView`, `CardSubmissionError` | Cards in the chat, views in the task window | [Chat cards and views](./chat-cards) |
| `ui` | `@ui.context` and `@ui.action` for panels | [Hosted UI](./hosted-ui) |
| `service`, `PluginServiceFacade` | Your own web service | [Local HTTP service](./static-ui#local-http-service) |
| `MemoryClient`, `MemoryTarget`, `MemorySubject`, `MemoryHit`, `MemorySearchResult`, `MemoryPersona`, `MemoryPersonaSection`, `MemoryPersonaEntry`, `MemoryError` | Memory | [Memory](#memory) |
| `ConversationMessage`, `ReplyOrigin`, `ConversationChange`, `InputSubmission`, `InputSubmittedEvent`, `ReplyDetail`, `ReplyEvent`, `PlaybackDetail`, `InteractionInput`, `InteractionDetail` | Types of conversation records | [Conversations](#conversations) |
| `OsActivitySnapshot`, `get_os_activity_snapshot` | What kind of app the user has in front | [User activity](#user-activity) |
| `tr`, `PluginI18n` | Text in several languages | [Text in several languages](#text-in-several-languages) |
| `PluginConfig`, `PluginStore`, `Plugins`, `SystemInfo`, `PluginMeta`, `EntryKind` | Types, useful only for annotations. Do not create these objects yourself | |
| `PluginSettings`, `SettingsField` | A Pydantic base class for your own use | [Settings](./storage#settings) |
| `get_plugin_logger` | A logger for code outside the plugin class: `get_plugin_logger("my_plugin")` | |

## On `self`

| Member | What it is | Explained in |
| --- | --- | --- |
| `self.plugin_id` | The plugin's id | |
| `self.logger` | Writes to the plugin's log: `self.logger.info("Saved %s files", count)`. Never log conversation text | |
| `self.config` | Settings | [Settings](./storage#settings) |
| `self.store`, `self.db` | Key-value store and SQLite database | [Storage](./storage#key-value-store) |
| `self.state` | Used by N.E.K.O to save attributes. You only list them in `__freezable__` | [State kept across a freeze](./storage#state-kept-across-a-freeze) |
| `self.data_path()`, `self.cache_path()`, `self.shared_path()`, `self.shared_path_of()` | Paths for your files | [Files](./storage#files) |
| `self.plugin_dir`, `self.storage_dir`, `self.runtime_config_path` | Folders. `self.config_dir` is another name for `self.plugin_dir` | [Files](./storage#files) |
| `self.push_message()` | Says or shows something | [Message delivery](./push-message) |
| `self.finish()` | Builds an entry's return value: `return await self.finish(...)`. Without the `return` nothing happens | [`finish()` delivery modes](./push-message#finish-delivery-modes) |
| `self.report_status()`, `self.run_update()`, `self.export_push()` | Status, progress and files | [Status, progress and files](#status-progress-and-files) |
| `self.plugins` | Calls other plugins | [Call another plugin](#call-another-plugin) |
| `self.bus` | Conversations, pushes, calls and frames | [Conversations](#conversations), [Message bus](#message-bus) |
| `self.register_dynamic_entry()`, `unregister_dynamic_entry()`, `enable_entry()`, `disable_entry()`, `is_entry_enabled()`, `list_entries()` | Entries added while running | [Dynamic entries](./entries#dynamic-entries-register-at-runtime) |
| `self.include_router()`, `exclude_router()`, `get_router()`, `list_routers()` | Routers | [Router](./router) |
| `self.register_llm_tool()`, `unregister_llm_tool()`, both with `_async`, and `list_llm_tools()` | Tools added while running | [Register at run time](./tool-calling#register-at-run-time) |
| `self.register_static_ui()`, `self.get_static_ui_config()` | Your own HTML page | [Register a static page](./static-ui#register-a-static-page) |
| `self.service` | Your own web service | [Local HTTP service](./static-ui#local-http-service) |
| `self.set_list_actions()`, `register_list_action()`, `clear_list_actions()`, `get_list_actions()` | Items in the plugin's menu | [Actions in the plugin menu](#actions-in-the-plugin-menu) |
| `self.i18n` | Your translations | [Text in several languages](#text-in-several-languages) |
| `self.system_info` | About N.E.K.O and Python | [System information](#system-information) |
| `self.metadata` | Always `{}`. Use `await self.config.dump()` | |

In your own `__init__`, call `super().__init__(ctx)` first. The members above exist only after it.

## On `self.ctx`

| Member | What it is | Explained in |
| --- | --- | --- |
| `self.ctx.models.get_client()` | Calls an AI model | [Call an AI model](./models) |
| `self.ctx.images.upload()` | Uploads an image for a push | [Image upload](./push-message#image-upload-ctx-images-upload) |
| `self.ctx.create_card()`, `get_card()`, `create_view()`, `get_view()` | Cards in the chat, views in the task window | [Chat cards and views](./chat-cards) |
| `self.ctx.reply_tail` | Images after one of her replies | [Images after a reply](./reply-tail) |
| `self.ctx.permissions` | What the user allowed | [Permissions](./permissions#read-the-state-at-run-time) |
| `self.ctx.call_chain` | Which plugins led to this call | [Who called you](#who-called-you-ctx-call-chain) |
| `self.ctx.query_memory()` | Memory as text | [Memory](#memory) |
| `self.ctx.config_path` | Path of `plugin.toml` | |
| `push_message`, `finish`, `run_update`, `export_push`, `bus`, `logger`, `plugin_id`, `metadata` | The same as on `self`. A [router](./router) uses them here | |

The methods for configuration, plugin queries and system settings on `self.ctx` are the raw form of `self.config`, `self.plugins` and `self.system_info`. Use those instead.

Use `self.ctx`, not the `ctx` argument of `__init__`. That is another object with other members. `self.ctx` has no name of the character and no run id: they come with the call, in [`_ctx`](./entries#what-your-entry-receives).

## Results and errors

Some calls return a result object, others raise. Check the table below before you use a call for the first time.

```python
result = await self.store.get("city")
if isinstance(result, Err):
    self.logger.warning("Reading failed: %s", result.error)
    return result
city = result.value

city = unwrap(result)              # the value, or raises the error
city = unwrap_or(result, "Kyoto")  # the value, or the default
```

- `Ok` holds `.value`. `Err` holds `.error`, usually an `SdkError`.
- `if result:` is always true, also for `Err`. Test with `isinstance(result, Err)` or `result.is_ok()`.
- An `SdkError` has `.code` and `.details`. Both can be `None`. `TransportError` and `PermissionDeniedError` are kinds of `SdkError`, so `except SdkError` catches them too. `CardSubmissionError` is not.
- Return your own errors with `return Err(SdkError("Which city?"))`. An entry that raises fails in the same way, with the text of the exception. See [Returning success and failure](./entries#returning-success-and-failure).

### Which calls raise

| Call | `await` | When it fails |
| --- | --- | --- |
| `self.plugins.*` | yes | Returns `Err` |
| `self.store.*`, `self.db.session()`, `self.db.kv.*` | yes | Returns `Err` |
| `execute()`, `commit()`, `rollback()` of a database session | yes | Raises `sqlite3.Error` |
| `self.system_info.*` | yes | Returns `Err` |
| `MemoryClient(self.ctx).search()`, `.get_persona()` | yes | Returns `Err` |
| `MemoryTarget.*`, `MemorySubject.*` | no | Raises `ValueError` |
| `self.config.*` | yes | Raises `SdkError` |
| `self.ctx.models.get_client()` | yes | Raises `SdkError`. The call to the model raises `openai.APIError` |
| `self.bus.conversations_v2.*`, and `start()` of its watcher | yes | Raises `RuntimeError` or `TimeoutError` |
| `get()` of `self.bus.messages`, `events`, `lifecycle`, `frames`, `conversations` and `memory` | yes | Raises `RuntimeError` or `TimeoutError` |
| `start()` of a bus watcher | **no** | Raises `RuntimeError` or `TimeoutError`. See [Watch for changes](#watch-for-changes) |
| `self.ctx.query_memory()` | yes | Raises `RuntimeError` or `TimeoutError` |
| `self.run_update()`, `self.export_push()` | yes | Raises `RuntimeError`, `TimeoutError`, or `ValueError` for data that is too big or does not fit |
| `self.ctx.images.upload()` | yes | Raises `RuntimeError`, `TimeoutError`, `ValueError` for an image that is too big, or `OSError` for data that is not an image |
| `self.ctx.create_card()`, `create_view()`, and `update()` and `close()` of the result | yes | Raises `CardSubmissionError` |
| `self.push_message()` | **no** | Returns `{"submitted": False, "reason": ...}`. Never `await` it: that raises after the message was already sent |
| `self.finish()` | yes | Raises `ValueError` when the data does not fit the [declared fields](./entries#controlling-what-the-ai-sees) |
| `self.register_llm_tool_async()`, `unregister_llm_tool_async()` | yes | Returns a dict with `ok` and `error`. Raises only for wrong arguments and a name in use |
| `self.shared_path()`, `self.shared_path_of()` | no | Raises `SdkError` |
| `self.register_static_ui()` | no | Returns `False` |
| `self.report_status()` | no | Only writes to the log |
| `get_os_activity_snapshot()` | yes | Returns a snapshot without data |

Wrong arguments can also raise `ValueError` or `TypeError`. `SdkError` and `CardSubmissionError` are `RuntimeError`s too. Many of these errors have a `code`. Read it with `getattr(error, "code", None)`.

## Status, progress and files

### `report_status(status)`

Sets the status of the whole plugin. Other plugins see it in `self.plugins.list()`.

```python
self.report_status({"status": "syncing", "files": 12})
```

Each call replaces the whole dict. Always include a `status` text. Without it, others see `unknown`.

### `run_update(...)`

Reports the progress of the current run. A run is one call of an entry that N.E.K.O keeps a record of. The user sees it in **Developer center > Runs**.

```python
for index, page in enumerate(pages, start=1):
    await self.run_update(progress=index / len(pages), step=index, step_total=len(pages))
    await self._import_page(page)
```

| Argument (all optional) | Limit |
| --- | --- |
| `progress` | A fraction from `0.0` to `1.0`. `50` is refused |
| `step`, `step_total` | Whole numbers. `step` must not be above `step_total` |
| `stage` | 128 characters |
| `message` | 512 characters |
| `eta_seconds` | Not negative |
| `metrics` | A dict |
| `run_id` | The current run |
| `timeout` | `5.0` seconds |

Returns a dict with `ok`, `applied`, `run_id`, `status` and `updated_at`.

Not every call is a run. `run_update()` and `export_push()` depend on how the entry was started:

| Your code was started by | They |
| --- | --- |
| The Agent, the plugin manager, the [chat toolbar](./decorators#quick-action), or [your own HTML page](./static-ui#call-your-plugin-from-the-page) | Work |
| A [panel](./hosted-ui) or a button on a [card](./chat-cards) | Raise `RuntimeError` ("run not found") |
| A timer, a lifecycle handler, a chat tool, or another plugin | Raise `RuntimeError` ("run_id is required") |

If an entry can be started in several ways, catch the error and go on without the progress.

### `export_push(...)`

Attaches a text, JSON data or a file to the current run. The user finds it in the output of the run. The Agent does not read it: what she should know belongs in the entry's return value.

```python
await self.export_push(
    export_type="text", text=report, label="Report", delivery="silent"
)
await self.export_push(
    export_type="binary", binary_data=png, mime="image/png", label="Chart", delivery="silent"
)
```

Always pass `delivery="silent"`. Without it, the call raises `ValueError` in every entry that declares `llm_result_fields`, unless you export JSON with all these fields.

| `export_type` | Required argument |
| --- | --- |
| `"text"` | `text` |
| `"json"` | `json_data` |
| `"url"` | `url` |
| `"binary"` | `binary_data`, at most 256 KiB. Add `mime` |
| `"binary_url"` | `binary_url`. Add `mime` |

Optional: `label`, `description`, `metadata`, `run_id`, `timeout=5.0`. Returns `{"export_item_id": ...}`. It works in the same calls as [`run_update()`](#run-update).

## Call another plugin

```python
result = await self.plugins.call_entry("weather:forecast", {"city": "Kyoto"}, timeout=20)
if isinstance(result, Err):
    self.logger.warning("Weather call failed: %s", result.error.code)
    return Err(SdkError("The weather plugin did not answer"))
forecast = result.value
```

All methods are `async` and return a [`Result`](#results-and-errors).

| Method | `Ok` value |
| --- | --- |
| `call_entry("plugin:entry", params=None, timeout=10.0)` | What the entry returned |
| `call_entry_json("plugin:entry", args=None, timeout=10.0)` | The same, but `Err` if it is something else than a dict or `None` |
| `call_event("plugin:event_type:event_id", params=None, timeout=10.0)`, `call_event_json(...)` | The same for a [custom event](./decorators#custom-event) |
| `call(plugin_id=, event_type=, event_id=, params=None, timeout=10.0)` | The same, with the three parts given one by one |
| `list(enabled=None, timeout=5.0)` | A list of dicts: `plugin_id`, `name`, `description`, `version`, `sdk_version`, `status`, `enabled`. With `enabled=True` or `False`, only those plugins |
| `list_ids(enabled=None, timeout=5.0)` | The same as a list of ids |
| `get(plugin_id, timeout=5.0)` | The dict of one plugin, or `None` |
| `exists(plugin_id, timeout=5.0)` | `True` when the plugin is installed. It may still be disabled |
| `require(plugin_id, timeout=5.0)` | The dict, or `Err` when the plugin is not installed |
| `require_enabled(plugin_id, timeout=5.0)` | The same, and also `Err` when the plugin is disabled |

Pass `timeout` by name.

- **The value.** If the other entry returns `Ok(data)`, you get `data`. If it returns `self.finish(data=...)`, you get the whole envelope, and the data is in `result.value["data"]`.
- **The time.** A call takes at most 60 seconds, whatever you pass. Inside an entry it also ends when your own entry runs out of time. For longer work, let the other entry return at once and report later.
- **Standby.** A plugin that [starts on demand](./runtime-model#start-on-demand) is started by the call.
- **Enabled does not mean running.** `status` tells whether the plugin runs at the moment. It can change before your call arrives, so handle the error of the call in any case.

| `result.error.code` | Meaning |
| --- | --- |
| `PLUGIN_NOT_FOUND` | The plugin is not installed, or it is switched off |
| `PLUGIN_NOT_READY`, `PLUGIN_UNAVAILABLE` | It has crashed, it is just going to sleep, or it stopped during the call. Try again later |
| `PLUGIN_EXECUTION_FAILED` | The entry returned `Err`, raised, or does not exist. The text is in the message. A `code` that the other plugin set is not passed on |
| `PLUGIN_OUTPUT_SCHEMA_VIOLATION` | The result broke the [output contract](./entries#output-contract) |
| `DEADLINE_EXCEEDED` | Out of time |
| `BUSY` | Too many calls at once |
| `CALL_DEPTH_EXCEEDED` | More than 16 calls from plugin to plugin inside each other. Usually plugins that call each other in a circle |
| `PLUGIN_PERMISSION_DENIED` | The user refused a [permission](./permissions#handle-a-refusal) |
| `None` | Your call is wrong: the reference does not have the form `plugin:entry`, `timeout` is not above 0, or a `_json` call got something else than a dict |
| Any other code | The call did not get through |

### Who called you: `ctx.call_chain`

```python
chain = self.ctx.call_chain
chain.callers        # ids of the plugins that led here, the first one first. () if there is none
chain.origin.kind    # "run", "chat_tool", "chat_hook", "ui_action", "plugin_self" or "system"
chain.origin.ref     # an id such as the run id, or None
chain.depth          # number of steps before you
for hop in chain.hops:  # every step. The last one is your plugin
    self.logger.info("%s %s", hop.plugin_id, hop.event_id)
```

- It is never `None`. Outside a call, for example in a timer, it holds only your plugin.
- `chain.allows("plugin_sdk.main_agent.memory:read")` says whether every plugin on the chain has this [permission](./permissions). It is a hint, not a decision. It is also `False` when nothing is known, and then `chain.rights_known` is `False`.
- `asyncio.to_thread` keeps the chain. A thread or an executor of your own loses it, and your requests then count as made by your plugin alone. To keep it, call `context = contextvars.copy_context()` in the entry and start the thread with `threading.Thread(target=context.run, args=(work,))`.
- The chain ends with the call. A background task that goes on after the entry has returned sees only your plugin.

## Memory

Memory is the user's private data. Declare `plugin_sdk.main_agent.memory:read` in [`[permissions]`](./permissions), and never log what you read.

| You want | Use |
| --- | --- |
| What she remembers about a topic, as a list | `MemoryClient(self.ctx).search()` |
| The same as ready text for a prompt | `self.ctx.query_memory()` |
| What the user said in the last hour | `self.bus.memory.get()` |

```toml
# plugin.toml
[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "Look up what you told her before" }
```

```python
from plugin.sdk.plugin import (
    Err,
    MemoryClient,
    MemoryTarget,
    NekoPluginBase,
    Ok,
    SdkError,
    neko_plugin,
    plugin_entry,
)


@neko_plugin
class RecallPlugin(NekoPluginBase):
    @plugin_entry(
        id="recall",
        description="Look up what the character remembers about a topic.",
        llm_result_fields=["memories"],
    )
    async def recall(self, topic: str, _ctx: dict | None = None, **_):
        character = (_ctx or {}).get("lanlan_name")
        if not character:
            return Err(SdkError("Only works when the character asks"))
        found = await MemoryClient(self.ctx).search(
            target=MemoryTarget.private(character),
            query=topic,
        )
        if isinstance(found, Err):
            return found
        memories = "\n".join(hit.text for hit in found.value.items)
        return Ok({"memories": memories or "Nothing found."})
```

### `MemoryClient`

`await search(*, target, query=None, time=None, language=None, budget_ms=None, timeout=5.0)`

- Give `query`, `time` or both. `time` is a year, month, day or hour, or a range: `"2026"`, `"2026-05"`, `"2026-05-01"`, `"2026-05-01T14"`, `"2026-05-01/2026-05-07"`. If it cannot be read, only `query` counts. Without a `query` you then get an empty list.
- `budget_ms` limits the time of the search. When it is used up, only a keyword search answers.
- `language` is a code such as `"en"`. Without it, the language of the character is used.
- `Ok` holds a `MemorySearchResult` with `items`, `candidates_total` and `elapsed_ms`. Each item is a `MemoryHit` with `id`, `text`, `kind`, `entity`, `subject`, `retrieval_score`, `created_at`, `event_start_at` and `event_end_at`.

`await get_persona(*, target, timeout=5.0)`

- `Ok` holds a `MemoryPersona`: `sections`, each with `entity` and `entries`. An entry has `id`, `text`, `source`, `protected` and `suppressed`.
- Only for a private target.

| Target | Memory of |
| --- | --- |
| `MemoryTarget.private(character)` | The character and the user |
| `MemoryTarget.scoped(character, [subject, ...])` | One to eight subjects from group chats: `MemorySubject.group_chat(platform, conversation_id)`, `MemorySubject.participant(platform, actor_id)`, `MemorySubject.group_participant(platform, conversation_id, actor_id)` |

| `error.code` | Meaning |
| --- | --- |
| `INVALID_ARGUMENT` | A wrong argument, or neither `query` nor `time` |
| `CAPABILITY_UNAVAILABLE` | Not possible, for example the persona of a group |
| `MEMORY_NOT_READY`, `MEMORY_UNAVAILABLE` | Memory is still starting, or not running |
| `MEMORY_TIMEOUT` | Out of time |
| `BUSY` | Too many memory requests at once |
| `PLUGIN_PERMISSION_DENIED` | The user refused. See [Handle a refusal](./permissions#handle-a-refusal) |
| `MEMORY_REQUEST_TOO_LARGE`, `MEMORY_RESPONSE_TOO_LARGE` | Over 1 MiB |
| Other codes with `MEMORY_` | Reading failed |

### `query_memory`

```python
answer = await self.ctx.query_memory(character, "favorite food", timeout=5.0)
text = answer["result"]
```

The first argument is the name of the character, although the SDK calls it `bucket_id`. `text` is a numbered list in the language of the character's prompt, or `""` when nothing fits. Errors have a `code` such as `MEMORY_QUERY_NOT_READY` or `MEMORY_QUERY_UNAVAILABLE`.

### Recent words of the user

```python
records = await self.bus.memory.get(bucket_id=character, limit=20)
words = [record.payload["content"] for record in records]
```

- `bucket_id` is the name of a character, or `"default"` for all of them.
- Each holds the last 200 inputs of the past hour, typed and spoken. You get the newest `limit` of them, the newest one last. Nothing is kept when N.E.K.O closes.
- A record has only `payload`, a dict with `content`, `lanlan` (the character), `is_voice`, `_ts` (Unix time), `event_id`, `type` and `source`.

This is not her long-term memory. To react to new messages, use [Conversations](#conversations).

## Conversations

`self.bus.conversations_v2` reads what is said, and tells you when something new is said. Declare `plugin_sdk.main_agent.conversations:read`. A watcher runs while the user is not using your plugin, so it needs `background = true`:

```toml
[permissions.ask."plugin_sdk.main_agent.conversations:read"]
reason = "Count how many messages you send"
background = true
background_reason = "Messages arrive while you chat, not while you use the plugin"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class MessageCounterPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.count = 0
        self._watcher = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        watcher = self.bus.conversations_v2.watch(role="user")

        @watcher.subscribe(on="record")
        async def on_message(message):
            self.count += 1

        await watcher.start()
        self._watcher = watcher

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._watcher is not None:
            await self._watcher.stop()

    @plugin_entry(
        id="message_count",
        description="Tell how many messages the user has sent since the plugin started.",
        llm_result_fields=["count"],
    )
    async def message_count(self, **_):
        return Ok({"count": self.count})
```

### Read messages

Only messages since N.E.K.O was started are there.

| Method | Returns |
| --- | --- |
| `await get(*, character=None, role=None, kind=None, input_source=None, origin_kind=None, max_count=50, order="asc", since_ts=None, timeout=5.0)` | A list of `ConversationMessage`, at most 1000. `order="desc"` puts the newest first |
| `await get_message(message_id, *, timeout=5.0)` | One message, or `None` |
| `await get_reply(reply_id, *, timeout=5.0)` | A `ReplyDetail`, or `None`. Kept for about 10 minutes |
| `await get_interaction(input_id, *, timeout=5.0)` | An `InteractionDetail` with `input` and `replies`: one input of the user and the replies to it. Or `None`. Kept for about 10 minutes |

A `ConversationMessage` has these fields:

| Field | Value |
| --- | --- |
| `id` | Id of the message |
| `character` | Name of the character |
| `role` | `"user"`, `"assistant"`, `"instruction"` (a hidden text that made her speak) or `"unknown"` |
| `kind` | For example `"user_message"`, `"assistant_message"`, `"proactive_reply"`, `"proactive_instruction"` |
| `text` | The text, or `None` |
| `input_source` | `"text"` or `"voice"` for the user, otherwise `"unknown"` |
| `input_id`, `reply_id` | Connect an input and its reply. Can be `None` |
| `origin` | Where a reply came from: `kind`, `is_proactive`, `plugin_id`, `task_id`. Or `None` |
| `observed_at`, `occurred_at` | Unix time in seconds. `occurred_at` can be `None` |

### Follow new messages

`watch(*, character=None, role=None, kind=None, input_source=None, origin_kind=None, view_limit=None)` returns a watcher. Add the callbacks first, then `await watcher.start()`. End with `await watcher.stop()`.

| `subscribe(on=...)` | When | The callback gets |
| --- | --- | --- |
| `"record"` | A new message | `ConversationMessage` |
| `"message.updated"` | A message was corrected | `ConversationMessage` |
| `"change"` | Once at the start, then whenever the latest messages change (`view_limit`, 50 by default) | `ConversationChange` with `current`, `added`, `updated`, `removed`, and `reason`: `"initial"` or `"update"` |
| `"input.submitted"` | The user sent something. She has not answered yet | `InputSubmittedEvent`. Its `submission` has `id`, `character`, `text`, `input_source`, `observed_at` |
| `"reply.started"`, `"reply.updated"`, `"reply.closed"` | Her reply begins, changes, ends | `ReplyEvent`. Its `reply` is a `ReplyDetail` with `id`, `input_id`, `text`, `text_state`, `close_reason`, `playbacks` and more |
| `"playback.started"`, `"playback.stopped"` | Her voice begins, ends | `PlaybackDetail` with `reply_id`, `state`, `stop_reason` and more |

- A callback can be `def` or `async def`. An exception in it goes to the log and does not end the watcher.
- One callback handles its events one after another. If it is too slow, the oldest waiting events are dropped. `watcher.dropped` counts them.
- `subscribe()` after `start()` raises `RuntimeError`. A filter that does not fit the event raises `ValueError`, for example `role="user"` with `"reply.started"`.
- A plugin that is stopped or frozen hears nothing.

## Message bus

`self.bus` also shows what other parts of N.E.K.O do. You can read and watch it. To send something, use [`push_message`](./push-message) or [call a plugin](#call-another-plugin).

| `self.bus.` | Holds | Fields of a record besides `type`, `timestamp` and `plugin_id` |
| --- | --- | --- |
| `messages` | What plugins sent with `push_message` | `content` (the text parts, or `None`), `source`, `priority`, `metadata`, `message_id` |
| `events` | Calls of entries by the Agent, the plugin manager, the chat toolbar or an HTML page. Calls by a panel or another plugin are missing. `type` is `"plugin_triggered"` | `entry_id`, `args`, `event_id` |
| `lifecycle` | Plugins that start and stop. `type` is for example `"plugin_started"`, `"plugin_stopped"`, `"plugin_idle_frozen"` or `"plugin_deleted"` | `lifecycle_id`, `detail` (a dict with more about some events, else `None`) |
| `frames` | The last pictures that were sent to the AI model | See [Frames](#frames) |
| `conversations` | An older form of [conversations](#conversations) | Use `conversations_v2` |

```python
records = await self.bus.lifecycle.get(max_count=50)
started = records.filter(type="plugin_started").sort(by="timestamp", reverse=True).limit(10)
names = [record.plugin_id for record in started]
```

`await get(plugin_id=None, max_count=50, since_ts=None, timeout=5.0)` returns a list with the newest records, at most 1000. Their order depends on the arguments, so use `sort()` when it matters. Nothing is kept when N.E.K.O closes. You can use these on the list:

- `filter(type=..., plugin_id=..., source=..., kind=..., priority_min=..., since_ts=..., until_ts=...)`. Times are Unix times in seconds. Add `_re` to one of the first four for a regular expression, for example `type_re="^plugin_st"`. `content_re` searches the content.
- `filter(function)` or `where(function)` for any other condition
- `sort(by="timestamp", reverse=True)`, `limit(10)`, `count()`, `dump()`, `for record in records`, `records[0]`

`messages`, `events`, `lifecycle` and `frames` need no permission, and any plugin can read them. They can hold private content. If your plugin reads them, say so in its description.

### Watch for changes

Only `messages`, `events` and `lifecycle` can be watched.

```python
import asyncio

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class StartLogPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.started = []
        self._watcher = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        records = await self.bus.lifecycle.get(max_count=50)
        watcher = records.filter(type="plugin_started").watch()

        @watcher.subscribe(on="add")
        def on_started(delta):
            self.started.extend(record.plugin_id for record in delta.added)

        await asyncio.to_thread(watcher.start)
        self._watcher = watcher

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._watcher is not None:
            await asyncio.to_thread(self._watcher.stop)

    @plugin_entry(
        id="started_plugins",
        description="List the plugins that started after this one.",
        llm_result_fields=["plugins"],
    )
    async def started_plugins(self, **_):
        return Ok({"plugins": ", ".join(self.started) or "none"})
```

- **`start()` and `stop()` are blocking calls.** Always run them with `asyncio.to_thread`. Called directly in an `async def`, `start()` raises `RuntimeError`.
- Build the list with `get()`, `filter()` with the arguments above, `sort(by=...)` and `limit()` only. After `filter(function)`, `where(...)` or `sort(key=...)`, `watch()` raises `TypeError`.
- `on` is `"add"`, `"del"` or `"change"`. `"change"` means either of the two.
- The callback must be a plain function. An `async def` is never awaited. The callback runs on the event loop, so keep it short. An exception in it is lost without a log line.
- `delta.added` holds the new records, `delta.current` the whole list.

### Frames

`self.bus.frames` holds the last few pictures that the AI model received, 4 by default. You cannot ask for a new one.

```python
frames = await self.bus.frames.get(max_count=4)
latest = frames.sort(by="timestamp", reverse=True).limit(1)
```

| Field | Value |
| --- | --- |
| `frame_id` | Id. Use it to skip frames you have seen |
| `image_base64`, `mime` | The picture, usually JPEG |
| `source` | `screen`, `camera`, `user`, `plugin`, `callback`, `proactive` or `unknown` |
| `captured_at` | Unix time in seconds |
| `lanlan_name`, `turn_id`, `generation` | The character, and where in the conversation it was sent |
| `metadata` | `{"tool_name": ...}` for a picture that a tool returned |

- Any frame may be missing. Do not count on seeing every one, or on finding the same one again.
- In text chat, everything the user shares has the source `user`: screen, camera and sent pictures. Voice chat tells `screen` and `camera` apart.
- `plugin` means that a plugin gave the picture to the model. It does not show what the user is looking at.

## Text in several languages

Set up [`[plugin.i18n]`](./plugin-toml#plugin-i18n) and put one JSON file per language into the folder. Then there are two ways to use a text:

| | `tr("greeting", default="Hello")` | `self.i18n.t("greeting", name="Alice")` |
| --- | --- | --- |
| Where | In decorators and `ui` labels: names, descriptions, buttons | In your code |
| Language | The user's language | The one you pass as `locale=`. Without it, the plugin's `default_locale` |
| Returns | A reference that N.E.K.O resolves later | The finished text |

`self.i18n.t()` does not know the user's language. It tries `locale`, then `default_locale`, each also as base language (`fr` for `fr-CA`), then `en`. For any kind of Chinese it also tries `zh-CN`. If nothing matches, you get `default=`, or the key itself. `{name}` in the text is replaced by the argument `name`.

## Actions in the plugin menu

Adds items to the menu on the plugin's card and to **More** on its page. Call it in `startup`:

```python
self.register_list_action({
    "id": "manual",
    "kind": "url",
    "label": {"en": "Open the manual", "zh-CN": "打开说明书"},
    "target": "https://example.com/manual",
})
```

| Key | Value |
| --- | --- |
| `id` | Required. The same id replaces the earlier action |
| `kind` | `"url"`: a web address. `"ui"`: your [static page](./static-ui), `/plugin/{plugin_id}/ui/`. `"route"`: a page of the plugin manager. Always set it. An action with an unknown or missing `kind` is dropped without a message |
| `target` | The address. `{plugin_id}` is filled in. For `"route"` it starts with `/` |
| `label` | A text, a `tr(...)`, or a dict with one text per language |
| `open_in` | `"new_tab"` (default) or `"same_tab"`. `"same_tab"` works only for a page of N.E.K.O itself, such as your static page |
| `confirm_message` | Asks the user first. A text, or one per language |
| `danger`, `disabled`, `requires_running` | `True` or `False` |

`set_list_actions([...])` replaces all actions. `clear_list_actions()` removes them.

## System information

For diagnosis. All three are `async` and return a [`Result`](#results-and-errors).

| Method of `self.system_info` | `Ok` value |
| --- | --- |
| `get_python_env()` | A dict with `python` (version, path) and `os` (system, release, architecture) |
| `get_server_settings(timeout=5.0)` | Settings of the plugin system, such as queue sizes and time limits |
| `get_system_config(timeout=5.0)` | The same, inside `{"config": ...}` |

## User activity

```python
from plugin.sdk.plugin import get_os_activity_snapshot

snapshot = await get_os_activity_snapshot(self.plugin_id)
busy = snapshot.privacy_state == "visible" and snapshot.foreground_category == "gaming"
```

| Field | Value |
| --- | --- |
| `privacy_state` | `"visible"`, `"private"` (Privacy Mode is on, or a private app is in front) or `"unavailable"` (not possible on this system) |
| `foreground_category` | `gaming`, `work`, `entertainment`, `communication`, `own_app`, `private`, `unknown`, or `None` |
| `system_idle_seconds` | Seconds without keyboard or mouse, or `None` |
| `os_signals_available` | `False` when the other values are empty |

You never get window titles or program names. **Expect `"private"`.** It stays so until the user turns off **Privacy Mode**. Write your plugin so that it works without this information.
