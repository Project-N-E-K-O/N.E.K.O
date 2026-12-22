# SDK Index

What the SDK offers, one line each. Look here before you invent something. The
docs page named in each section has signatures, limits, and examples.

Full index: [SDK reference](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/sdk-reference.md).
Source of truth: the facade's
[`__init__.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/plugin/__init__.py).

Import from `plugin.sdk.plugin`; adapters also from `plugin.sdk.adapter`;
Hosted TSX from `@neko/plugin-ui`. Everything else is host internal
(`execution-boundary.md`).

## Await and Errors

Getting `await` or error handling wrong fails silently. Check here first.

| API | Call | On failure |
|---|---|---|
| `self.config.*`, `self.run_update`, `self.export_push`, `ctx.models.get_client()` and the model call, `ctx.images.upload()`, `create_card`, `create_view`, `bus.*.get`, `conversations_v2.get*`, `execute()` and `commit()` of a database session | `await` | raises |
| `self.plugins.*`, `self.store.*`, `self.db.session()`, `self.db.kv.*`, `self.system_info.*`, `MemoryClient` | `await` | returns `Err(...)` |
| `self.push_message(...)` | plain call, **never** `await` | returns `submitted=False` with a `reason`; raises for a bad argument |
| `self.finish(...)` | `await`, and `return` its result | |
| `conversations_v2.watch(...)` | plain call; then `await watcher.start()` | raises |
| `report_status`, `tr`, `self.i18n.t`, `data_path`, `cache_path`, `include_router`, `get_card`, `get_view`, `ctx.permissions.get` | plain call | |

- Awaiting `push_message` raises `TypeError` **after** the message was sent. A
  retry sends it twice.
- `Ok` and `Err` are both true: `if result:` proves nothing. Use
  `result.is_ok()`, `unwrap(result)`, or `unwrap_or(result, default)`.

## The Plugin Object

| Member | Use |
|---|---|
| `self.plugin_id`, `self.logger`, `self.i18n` | id, log, texts |
| `self.config` | settings: `get`, `get_bool`/`get_int`/`get_str`, `require`, `set`, `update`, `dump`, profiles |
| `self.store` | small values; needs `[plugin.store] enabled = true` |
| `self.db` | SQLite; needs `[plugin.database] enabled = true` |
| `self.plugins` | other plugins |
| `self.bus` | read messages, events, conversations, frames |
| `self.service` | local web service (below) |
| `self.ctx` | call chain, models, images, permissions, reply tail, cards |
| `self.report_status(...)` | the plugin's overall status; each call replaces the last one |
| `self.run_update(progress=0.5, message="...")` | progress of the current run, 0.0 to 1.0. In a timer, in `startup`, or in an entry another plugin called, it raises `RuntimeError` |
| `self.export_push(...)` | attach a file or text to the current run; the AI does not read it. Same limit |
| `self.list_entries()` | every handler, timers and hooks included; filter by `event_type` |
| `self.register_dynamic_entry(...)`, `unregister_dynamic_entry`, `enable_entry`, `disable_entry` | entries known only at run time; the handler must be `async def` |
| `self.set_list_actions(...)`, `register_list_action(...)` | items in the More menu of the plugin's page |

`self.metadata` is always empty; use `await self.config.dump()`.
`PluginSettings` is only a Pydantic base class that N.E.K.O does not fill; read
settings through `self.config`.

## Storage

Page: [Storage](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/storage.md).

| To keep | Use |
|---|---|
| what the user sets | `self.config`, with the defaults in a table of `config.example.toml`. The app draws a form for it: no panel needed |
| a few values the plugin changes itself | `self.store` |
| many records to search or sort | `self.db` |
| files | `self.data_path(...)` |

| Path | Points at | Writable |
|---|---|---|
| `data_path(*parts)` | files to keep | yes |
| `cache_path(*parts)` | files that may be deleted | yes |
| `plugin_dir` | the installed plugin | **no** |
| `shared_path(*parts)` | files for other plugins; kept when the plugin is removed | yes |
| `shared_path_of(plugin_id, *parts)` | another plugin's shared files; list its id in `[plugin.shared] reads` and declare `system.fs:read` | no |

None of them creates folders: call `mkdir(parents=True, exist_ok=True)` first.
Never use text from the user or a model as a file name without checking it.

- Settings are stored as plain text, API keys included. Say so to the user.
- While `[plugin.store]` is off, `store.set` returns `Ok(None)` and saves
  nothing. Values must be JSON: no tuples, sets, or dates.
- `config.update(patch)` merges; `config.set(path, value)` replaces a table as a
  whole. Writes under `plugin` have no effect.
- A setting the user saved in the app wins over a value you write with
  `self.config`. Keep values the plugin changes itself in `self.store`.
- `@lifecycle(id="config_change")` runs when the user sends changed settings to
  the running plugin (Hot Update), not after your own write. It gets
  `old_config=`, `new_config=`, `mode=`.

## Decorators

| Decorator | Use |
|---|---|
| `@plugin_entry` | a task the Agent, the user, a panel, or a plugin can call |
| `@llm_tool` | a tool the character calls herself while she talks |
| `@lifecycle(id=...)` | `startup`, `shutdown`, `config_change`, `freeze`, `unfreeze`, `can_freeze` |
| `@timer_interval(id=, seconds=)` | repeat work (`runtime-model.md`) |
| `@custom_event(event_type=, id=)` | a handler another plugin calls with `self.plugins.call_event("<plugin>:<type>:<id>")` |
| `@quick_action()` below `@plugin_entry` | an action in the plugin's menu on the chat toolbar; only for an entry without required arguments |
| `@ui.context`, `@ui.action` | Hosted UI (`hosted-ui-authoring.md`) |
| `@service.asgi()` | local web service |

`permissions=["<id>"]` on `@plugin_entry`, `@llm_tool`, `@timer_interval`,
`@custom_event`, or a `PluginRouter` narrows that part to some of the declared
permissions. Decorators that are never called: `core-plugin-contract.md`.

## LLM Tools

Page: [Tool calling](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/tool-calling.md).

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class DicePlugin(NekoPluginBase):
    @llm_tool(
        name="dice_roll",
        description="Roll one die. Use it when the user asks for a random number.",
        parameters={
            "type": "object",
            "properties": {"sides": {"type": "integer", "description": "Number of sides"}},
        },
    )
    async def dice_roll(self, sides: int = 6, **_):
        if not isinstance(sides, int) or sides < 2:
            return {"output": {"message": "The die needs 2 or more sides."}, "is_error": True, "error": "bad_sides"}
        return {"sides": sides, "result": random.randint(1, sides)}
```

- `async def`, on the main class, `timeout` at most 300 s (default 30).
- Write `parameters` yourself: nothing is inferred, checked, or converted. Give
  every argument a default, keep `**_`, and check the values.
- Names match `[A-Za-z0-9_.-]{1,64}`. A name another plugin or N.E.K.O already
  uses is refused, and the plugin gets no error. Start it with your plugin's
  name.
- Return plain data. For a failure you expect, return the form above: she reads
  only `output`, not `error`.
- The method is not told which character called it.
- The tool is missing while the project is marked "In development" in the Plugin
  forge.
- `register_llm_tool_async` / `unregister_llm_tool_async` add tools at run time
  and report the real outcome.

## Push Message

Page: [Message delivery](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/push-message.md).

```python
result = self.push_message(
    visibility=["chat"],  # where the user sees the parts: "chat", "hud", or [] (default)
    ai_behavior="respond",  # "respond" (default), "read" (she knows, no reply), "blind"
    parts=[{"type": "text", "text": "The download is finished."}],
    target_lanlan=character,  # _ctx["lanlan_name"] kept from the entry
)
if not result["submitted"]:
    self.logger.warning("push failed: %s", result.get("reason"))
```

- `submitted=True` means handed over, not spoken. A `respond` push waits until
  she is free and is dropped after 90 s. `payload_too_large` fails again when
  repeated; other reasons may pass later.
- `"hud"` is one line in the task HUD for about 4 s, three times a minute at
  most. Keep it short: a folded HUD shows its first 8 lines only. It shows only
  without `"chat"` and with `"read"` or `"blind"`, and never for the old
  `delivery="silent"` / `reply=False`. Use `"chat"` for what the
  user must see.
- For news that gets old: `coalesce_key="<plugin id>:score"` replaces a waiting
  push, `metadata={"expires_in_s": 60}` drops it.
- Without `target_lanlan`, it goes to the only connected character; with none
  or several, it is dropped.
- In the turn a push starts, she can by default use only **this plugin's**
  `@llm_tool` tools, memory recall, and the knowledge base. The user can lift
  this; a plugin cannot ask for it, so do not build on it. To use another plugin,
  call `self.plugins.call_entry(...)` from code.
- If the push only needs a spoken line, or forwards other people's words, pass
  `metadata={"speech_only": True}`: no tool runs.
- The whole push is at most 512 KiB, about 380 KiB for one inline image. For
  more: `part = await self.ctx.images.upload(data, mime="image/png")` and put
  the part into `parts`. A URL of your own does not work for images.
- Text may contain `{MASTER_NAME}` (the user's name) and `{LANLAN_NAME}` (the
  character's name). Write sentences, not JSON: of a JSON object, she gets only
  the value of `message` or `content`.
- `message_type`, `content`, `delivery`, `reply`, and `binary_data` are
  deprecated.

## Cross-Plugin Calls

- `await self.plugins.call_entry("<plugin>:<entry>", {...}, timeout=10.0)`:
  `Ok(value)` or `Err` with `.error.code`. At most 60 s.
- `list()`, `list_ids()`, `exists(id)`, `get(id)`: what is installed, also the
  disabled ones (`enabled`). `require_enabled(id)` refuses those. Whether a plugin
  runs is in `status`: call the entry and handle the error.
- Too many calls at once fail with code `BUSY`. Limit how many you start
  together.
- `self.ctx.call_chain`: who called this entry (`callers`, `origin`). A hint,
  not a guard: in timers and threads of your own, it holds only your plugin.

## Memory and Conversations

Page: [SDK reference](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/sdk-reference.md).
Private data: declare the permission, never log it.

- `MemoryClient(self.ctx).search(target=MemoryTarget.private(character), query="...")`
  and `.get_persona(target=...)`: read only. `character` is
  `_ctx["lanlan_name"]`; the hits are in `result.value.items`, each with `.text`.
- `self.bus.conversations_v2`: `get(character=, role=, max_count=)`,
  `get_message`, `get_reply`, `get_interaction`, and `watch(...)` to react to
  what is said. Subscribe before `await watcher.start()`, stop it in `shutdown`.
- `self.bus.memory.get(bucket_id=character)`: what the user said in the last hour.
- `self.bus.messages`, `events`, `lifecycle`, `frames`: `await ...get(max_count=50)`
  returns a list of records. The first three can be watched, through that list:
  `watcher = records.watch()`, then `@watcher.subscribe(on="add")`, then
  `await asyncio.to_thread(watcher.start)`, because `start()` blocks.
- `await get_os_activity_snapshot("<plugin id>")`: `foreground_category`,
  `system_idle_seconds`, `privacy_state`. It says `private` unless the user
  turned proactive vision on. It never contains window titles.

## AI Models

Page: [Models](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/models.md).

```toml
[plugin.models.summary]
label = "Summaries"
capabilities = ["text"]
```

```python
client = await self.ctx.models.get_client()  # an AsyncOpenAI client
reply = await client.chat.completions.create(
    model="summary",  # the usage name above
    messages=[{"role": "user", "content": text}],
    max_completion_tokens=256,
)
```

The plugin never sees a key. An installed plugin is bound to a model by itself;
during development the user picks one on the plugin's page, under Models. Get the
client inside the handler, set `timeout=` on the entry, and declare
`plugin_sdk.models:invoke`. A failed call raises `openai.APIError` with `.code`;
`openai` comes with N.E.K.O. `temperature` is ignored. Without an output limit in
the call, the limit of the model slot applies, else 1024 tokens. Example:
[model_api_example](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/examples/model_api_example/__init__.py).

## Permissions at Run Time

Page: [Permissions](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/permissions.md).

- `self.ctx.permissions.get("<id>").status`: `granted`, `denied`, `undecided`,
  or `once`. `on_change(callback)` takes a plain function.
- A refusal is `PermissionDeniedError` with `.permission` and `.reason`.
- Tests: `FakePermissions`.

## Pages, Cards, Images

| API | Use | Page |
|---|---|---|
| `[plugin.ui]` with TSX or Markdown | panels and guides | `hosted-ui-authoring.md` |
| `await self.ctx.create_card(html=, summary=, actions=)` | a card in the chat | [Chat cards](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/chat-cards.md) |
| `await self.ctx.create_view(title=, html=, actions=)` | a page in the task HUD | same |
| `self.ctx.reply_tail`, `@llm_tool(reply_tail=True)` | images below her reply | [Reply tail](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/reply-tail.md) |
| `static/index.html` | an own HTML page, shown without any code | [Static pages](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/static-ui.md) |
| `[plugin.service]` with `@service.asgi()` | an own web app at `/plugin/<id>/service/` | same |

A button of a card or a view is cut off after about 5 minutes and calls only entries that
have `@ui.action`.

## Adapters

Page: [Adapters](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/advanced.md).
Only to bridge an external protocol. Inherit `NekoAdapterPlugin`, set
`type = "adapter"`, and keep `[adapter].mode = "gateway"` or leave it out.
`AdapterGatewayCore` normalizes, authorizes, routes, and invokes one request at
a time; nothing receives requests for you. The tool, resource, and route tables
of `NekoAdapterPlugin` are optional, and no MCP server is started for
`@on_mcp_tool`. `@on_adapter_startup` and `@on_adapter_shutdown` run only if your
own `startup` and `shutdown` hooks `await self.adapter_startup()` and
`await self.adapter_shutdown()`.
