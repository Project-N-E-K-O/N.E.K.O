# Entries and parameters

An entry is a method of your plugin that others can run: the user, your own panel, other plugins, and the Agent. Almost every plugin has at least one.

The Agent is the part of N.E.K.O that gets things done when the character hands it a task. NekoPower is its window and main switch in the app.

If the character should call something herself while chatting, you may want a chat tool instead. See [Choosing between `@plugin_entry` and `@llm_tool`](./tool-calling#choosing-an-entry-type).

## The simplest entry

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="Hello", description="Say hello")
    async def hello(self):
        return Ok({"message": "Hello!"})
```

- The method must be `async def`. A plain `def` fails on every call with "Entry must be 'async def'".
- `id` is the name callers use: `<plugin_id>:<entry_id>`. Use letters, digits, `_` and `-`. It defaults to the method name.
- Always write a `description`. The AI chooses entries by it.

To try it, start the plugin and open **Plugins** > your plugin > **Diagnosis** > **Entry points**. Click **Trigger** next to the entry. The result is in **Developer center** > **Runs**.

## Adding parameters

Write them in the method signature:

```python
@plugin_entry(id="greet", name="Greet", description="Greet someone by name")
async def greet(self, name: str, times: int = 1, **_):
    return Ok({"messages": [f"Hello, {name}!"] * times})
```

N.E.K.O builds the input schema from the signature: the list of parameters that the user and the AI see. A parameter without a default is required.

| Annotation | Published as |
|---|---|
| `str`, `int`, `float`, `bool` | string, integer, number, boolean |
| `list`, `list[str]` | array |
| `dict` | object |
| `X \| None` | X or null |
| `Annotated[X, "text"]` | X with a description |

Anything else (`Literal`, `Enum`, `date`, ...) is published without a type, so neither the user nor the AI learns which values are allowed. Use a [Pydantic model](#many-parameters-use-a-pydantic-model) for those. Do not name a parameter `args` or `kwargs`: those names are left out of the schema.

A plain signature describes the input but does not check it:

- Values arrive as the caller sent them. `times` can be `"3"` or `-1`.
- A missing required argument, or one your method does not have, raises `TypeError` and the call fails. An AI sometimes invents arguments. Add `**_` to ignore them.

::: tip The Trigger form is simpler than your schema
It has real inputs only for strings, numbers and booleans. Lists, objects and `X | None` get a text box, and the entry receives a string. A field without a default is sent as `""`, `0` or `false` when you leave it empty. Test other values from a panel or from another plugin.
:::

## Adding descriptions to parameters

```python
from typing import Annotated


@plugin_entry(id="greet", name="Greet", description="Greet someone by name")
async def greet(
    self,
    name: Annotated[str, "The person's name"],
    times: Annotated[int, "How many times to repeat"] = 1,
    **_,
):
    return Ok({"messages": [f"Hello, {name}!"] * times})
```

The Trigger form shows the description instead of the parameter name, and the AI reads it before it fills in the arguments. Only a plain string works here. `Field(description="...")` and `tr(...)` inside `Annotated` are ignored.

## Many parameters: use a Pydantic model

Use a model when input must be checked, when you have fixed choices, or when there are more than about three parameters:

```python
import random
from typing import Literal

from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry
from pydantic import BaseModel, Field


class RollParams(BaseModel):
    sides: Literal[6, 10, 20] = Field(default=6, description="Sides of each die")
    count: int = Field(default=1, ge=1, le=20, description="How many dice")


@neko_plugin
class DicePlugin(NekoPluginBase):
    @plugin_entry(
        id="roll",
        name="Roll dice",
        description="Roll one or more dice",
        llm_result_fields=["summary"],
    )
    async def roll(self, params: RollParams):
        rolls = [random.randint(1, params.sides) for _ in range(params.count)]
        return Ok({"summary": f"Rolled {rolls}, total {sum(rolls)}", "rolls": rolls})
```

When the only parameter is a Pydantic model, its schema is published and the input is validated before your code runs. Callers pass the fields directly (`{"sides": 20, "count": 2}`), not inside `params`. Invalid input fails the call with "parameter validation failed". Fields the model does not know are dropped.

Two other ways to declare the input:

- `@plugin_entry(params=RollParams)` with a method `async def roll(self, sides: int, count: int)`. The input is validated and passed as separate arguments.
- `@plugin_entry(input_schema={...})` with a JSON Schema you write yourself. It is published only. Nothing checks the input against it.

## Returning success and failure

```python
from plugin.sdk.plugin import Err, Ok, SdkError, plugin_entry


@plugin_entry(id="divide", name="Divide", description="Divide two numbers")
async def divide(self, a: float, b: float, **_):
    if b == 0:
        return Err(SdkError("Cannot divide by zero"))
    return Ok({"result": a / b})
```

| You | The caller gets |
|---|---|
| return `Ok(data)` | Success |
| return a plain value or a Pydantic model instance | Success, same as `Ok(...)` |
| return `Err(SdkError("reason"))` | A failed call. The error text ends with your message |
| raise an exception | A failed call. The error text ends with the text of the exception. The plugin keeps running |

**Failures.** Return `Err` for a failure you expect. The user and the AI both see the message, so write it for them. Keep secrets and the user's words out of it.

- N.E.K.O puts a technical prefix before your message: `Plugin '...' entry '...' execution failed: ...`.
- A `code` on your `SdkError` does not reach the caller. Another plugin sees `PLUGIN_EXECUTION_FAILED`, and Runs shows `INTERNAL`.

**Data.** Make `data` a dict. A bare string or list is fine for other plugins, but the character cannot read it (see the next section).

- Use only strings, numbers, booleans, `None`, lists, dicts and Pydantic models. With a `tuple` or a `set` inside, the call fails with "Plugin result is not MessagePack-serializable". Turn it into a list.
- A result larger than about 4.5 MiB fails the call. Save large data to a [file](./storage#files) and return its name.

To decide whether she speaks about the result at once, later or not at all, end with `return await self.finish(...)`. See [`finish()` delivery modes](./push-message#finish-delivery-modes).

## Controlling what the AI sees {#controlling-what-the-ai-sees}

List the fields the AI should read in `llm_result_fields`. Set it on every entry the Agent may call. Without it, the character usually learns only that the call is "done".

```python
@plugin_entry(
    id="search",
    name="Search",
    description="Search the catalog",
    llm_result_fields=["summary"],
)
async def search(self, query: str, **_):
    items = await self._find(query)
    titles = "; ".join(item["title"] for item in items[:5])
    return Ok({
        "summary": f"{len(items)} results: {titles}",  # the AI reads this
        "items": items,  # stays available to panels and other plugins
    })
```

| Value of a listed field | The AI reads |
|---|---|
| String, number, boolean | The value |
| List | Only its length, for example `(5 items)` |
| Dict, `None`, or a field that is missing | Nothing |

- Only top-level keys of a dict result count.
- One field is shown as its value alone. Several are shown as `name: value, name: value`.
- If none of the listed fields has anything to show, the AI reads your last `run_update(message=...)`, or only "done".
- The text is cut at 200 tokens. An error text is cut at 200 tokens too.

So put one finished sentence into a string field and list that field. Do not list arrays or nested objects.

`llm_result_model=Model` (or its alias `fields=Model`) names the fields with a Pydantic model instead. A Pydantic return annotation does the same when none of the three options is set. In both cases the AI reads the model's **required** fields only. Fields with a default are hidden from it, unless every field has one. Set `llm_result_fields` when you want something else.

`finish(data=...)` fails the call if a listed field is missing from `data`, or if `data` does not fit the model. Only `delivery="silent"` skips this check. With `Ok(...)`, a missing field is only left out.

## Options of `@plugin_entry`

| Option | Default | What it does |
|---|---|---|
| `id` | method name | The entry's id |
| `name` | the id | Name shown to the user. A string, or `tr("key", default="...")` for a [translated](./sdk-reference#text-in-several-languages) one. Import `tr` from `plugin.sdk.plugin` |
| `description` | `""` | What the entry does, for the user and the AI. A string or `tr(...)` |
| `params` | `None` | Pydantic model that validates the input |
| `input_schema` | built for you | JSON Schema of the input, published only. Not together with `params` |
| `model_validate` | `True` | `False` passes the raw arguments although there is a model |
| `llm_result_fields` | `None` | Fields the AI reads |
| `llm_result_model`, `fields` | `None` | The same, as a model. Use only one of the three |
| `output_schema` | from the return annotation | JSON Schema of the result. See [Output contract](#output-contract) |
| `strict_output` | `False` | `True` fails the call when the result breaks the contract |
| `timeout` | `None` | Seconds the call may take. `None` means 300 s. `0` means no limit. See [Timeouts](./runtime-model#timeouts) |
| `permissions` | `None` | Ids this entry needs, out of those the plugin declares. See [Narrow one entry or tool](./permissions#narrow-one-entry-or-tool) |
| `persist` | `None` | `True` or `False` overrides whether `__freezable__` state is saved after the call. No effect while `persist_mode` is `off`. See [State kept across a freeze](./storage#state-kept-across-a-freeze) |
| `quick_action` | `False` | Offer the entry as a button in the chat toolbar. See [`@quick_action`](./decorators#quick-action) |
| `metadata` | `None` | Extra data. Keys with a meaning: [visibility](#which-entries-the-agent-can-see), `result_kind` and `expires_in_s` ([`finish()`](./push-message#finish-delivery-modes)) |
| `kind`, `auto_start` | `"action"`, `False` | Stored, but nothing acts on them. An entry never runs by itself; use [`@lifecycle(id="startup")`](./decorators#lifecycle) |

## Which methods can be called

- Methods with `@plugin_entry`, on the plugin class or in a [router](./router).
- [Dynamic entries](#dynamic-entries-register-at-runtime).
- Methods of the plugin class that [`[[plugin.entries]]`](./plugin-toml#plugin-entries) in `plugin.toml` lists by name. Other plugins cannot call these. Use `@plugin_entry` instead.

Any other public method may still run when somebody calls it by its name. The plugin log then says "Deprecated plugin_entry call". Such calls will be refused in a later version, so declare the method.

A method whose name starts with `_` can never be called, not even with `@plugin_entry`.

## Dynamic entries: register at runtime

Register entries from code when you only know them at run time, for example from the settings:

```toml
# config.example.toml
[commands.greet]
name = "Greet"
description = "Greet someone by name"
template = "Hello, {text}!"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin


@neko_plugin
class CommandsPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def on_startup(self, **_):
        config = await self.config.dump()
        for command_id, command in config.get("commands", {}).items():
            self.register_dynamic_entry(
                entry_id=command_id,
                handler=self._make_handler(command.get("template", "{text}")),
                name=command.get("name", command_id),
                description=command.get("description", ""),
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string", "description": "Text to insert"}},
                    "required": ["text"],
                },
                llm_result_fields=["output"],
            )

    def _make_handler(self, template: str):
        async def handler(text: str = "", **_):
            return Ok({"output": template.replace("{text}", text)})

        return handler
```

Callers use a dynamic entry like any other. The differences:

- The handler must be `async def`.
- Write `input_schema` yourself. It is not built from the handler, and the input is never validated.
- There is no `params`, `strict_output`, `quick_action`, `persist` or `metadata`, so you cannot hide a dynamic entry from the Agent.
- An id that already exists raises an `SdkError`. Uncaught, that makes your `startup` handler fail.
- The entry exists only while the plugin runs. Register it again on every start.

`register_dynamic_entry()` takes `entry_id` and `handler`, and these options with the same meaning as in [`@plugin_entry`](#options-of-plugin-entry): `name`, `description`, `input_schema`, `timeout`, `llm_result_fields`, `output_schema`, `permissions`. The first two must be given. A permission that `plugin.toml` does not declare raises `PermissionDeniedError`, and the entry is not registered.

None of these calls is `async`. Do not `await` them:

| Call | What it does |
|---|---|
| `self.register_dynamic_entry(...)` | Adds an entry. Returns `True` |
| `self.unregister_dynamic_entry(id)` | Removes it |
| `self.disable_entry(id)`, `self.enable_entry(id)` | Switch it off and on. While it is off, nobody sees it and calls fail with "not found" |
| `self.is_entry_enabled(id)` | `True` or `False`, or `None` if there is no such entry |
| `self.list_entries(include_disabled=False)` | A list of dicts, one for every handler of the plugin, lifecycle handlers and timers included. Dynamic entries have `item["dynamic"]` set to `True` |

`unregister_dynamic_entry`, `disable_entry` and `enable_entry` work only on dynamic entries. For any other id they change nothing and return `False`.

## Output contract

An output contract tells callers what shape the result has, so that other plugins can rely on it. Skip this section if only the user and the character use your entry.

```python
from plugin.sdk.plugin import plugin_entry
from pydantic import BaseModel


class SearchReply(BaseModel):
    summary: str
    count: int


@plugin_entry(id="search", name="Search", description="Search the catalog")
async def search(self, query: str, **_) -> SearchReply:
    return SearchReply(summary="3 results", count=3)
```

| Declared by | Published | Checked on every call |
|---|---|---|
| Return annotation `-> Model` or `-> Model \| None` | Yes | Yes |
| `output_schema={...}` | Yes | No. `strict_output` has no effect on it |

Other annotations, such as `list[Model]`, declare nothing. If you give both, `output_schema` wins.

The check builds the model from the value in `Ok(...)`, from a bare return value, or from the `data` of `finish()`. A returned instance of the model is trusted, and an `Err` is not checked.

- By default a mismatch writes a warning to the plugin log, and the caller gets the result unchanged. The warning names fields and error types, never values. The same mismatch is logged at most once a minute.
- With `strict_output=True` the call fails with the code `PLUGIN_OUTPUT_SCHEMA_VIOLATION`. Another plugin reads it in `result.error.code` and the fields in `result.error.details["issues"]`. The run carries the same code and details. What your code already did is not undone.

Return the model instance, not a dict made from it. Aliases, `exclude=True` and custom serializers can change a dumped dict so that it no longer fits the model.

The same annotation also decides what the AI reads. See [Controlling what the AI sees](#controlling-what-the-ai-sees). `register_dynamic_entry()` takes `output_schema` too, published only. `output_schema` and `strict_output` under `[[plugin.entries]]` are ignored.

## How the Agent calls an entry

The Agent looks for an entry only when the character hands it a task. It does not read every message.

### How an entry is picked

1. If the list of all plugins, entries and parameters is longer than 3,000 tokens, the plugins are narrowed down first. Kept are plugins whose `keywords` match, the ten best text matches, and plugins a small model picks by `short_description`.
2. A model then chooses one `plugin_id` and `entry_id` and fills in the arguments. If it names something that does not exist, nothing is called directly.
3. When no entry fits, or the task needs several steps, the task goes to a familiar (N.E.K.O's task agent). It works on its own and can call entries as tools.

| | Direct call (step 2) | Familiar (step 3) |
|---|---|---|
| Sees of the plugin | Id and `description` | Its name |
| Sees of the entry | Id and `description` | Name and `description`, together cut at 200 tokens |
| Sees of the parameters | The first 8: name, type, first 12 `enum` values, description cut at 80 tokens. Also which ones are required | The whole `input_schema` |

What this means for you:

- Say in the `description` what the entry does and when to use it, in words users really say.
- Describe every parameter briefly. Put the important ones first.
- Write `description`, `short_description` and `keywords` in `plugin.toml`. See [How they are used](./plugin-toml#how-description-short-description-and-keywords-are-used).

### Which entries the Agent can see

The Agent skips:

- plugins that are stopped (a plugin on [standby](./runtime-model#start-on-demand) counts as available)
- every plugin, while NekoPower or its use of plugins is switched off
- plugins with `passive = true` in `plugin.toml`
- entries whose `metadata` has `agent_hidden` set to `True`, or `agent_auto`, `agent_exposed` or `llm_exposed` set to `False`
- for direct calls, Plugin forge projects with **In development** switched on. Familiars can still call them. If a familiar project owns the plugin, only the familiars of that project can

```python
@plugin_entry(
    id="internal_sync",
    name="Sync",
    description="Refresh the cache",
    metadata={"agent_hidden": True},
)
async def internal_sync(self, **_):
    return Ok({"synced": True})
```

A hidden entry still works from the plugin manager, panels and other plugins.

In NekoPower, the user can also set the permission **Plugin entries**:

- By default, calls are allowed.
- Set to ask, a call of the Agent waits until the user has answered.
- Set to **Never allow**, the Agent does not use plugin entries at all.

### What your entry receives

Besides the arguments, a call can carry a dict named `_ctx`. Declare the parameter to get it. Otherwise it is dropped.

```python
@plugin_entry(id="whoami", name="Who am I", description="Name the current character")
async def whoami(self, _ctx: dict | None = None):
    return Ok({"character": (_ctx or {}).get("lanlan_name")})
```

| Key | Value | Set when the call comes from |
|---|---|---|
| `channel` | `"run"` (the Agent, the Trigger button or the chat toolbar), `"ui"` (your panel), `"chat_card"` (a button on a card) or `"plugin_to_plugin"` (another plugin) | Anywhere |
| `run_id` | Id of this call | Anywhere, except another plugin |
| `lanlan_name` | The character the call belongs to | The Agent or a card |
| `conversation_id` | Id of the conversation, when there is one | The Agent |
| `entry_timeout` | The entry's `timeout` in seconds. `None`: the entry sets none, and the run ends after 300 s | The Agent |
| `latest_user_request` | The user's own words. Never log them | The Agent |

A button on a card adds [a few more keys](./chat-cards#what-the-button-entry-receives).

- Read every key with `.get()`. Most of them are missing in some calls.
- Another plugin can put keys of its own into `_ctx`. Treat it as a hint, not as proof of who is calling.
- When you push a message, pass `lanlan_name` on as `target_lanlan`. See [Who receives it](./push-message#who-receives-it).

### What happens to the result

| | Direct call | Called by a familiar |
|---|---|---|
| Who reads it | The character, who tells the user | The familiar. The user hears about it when the whole task ends |
| With `llm_result_fields` | Only the listed fields | Only the listed fields |
| Without | `data["reply"]` if it is a non-empty string, otherwise the last [`run_update(message=...)`](./sdk-reference#run-update), otherwise "done" | The same text, then `data` as JSON. Cut at 4,000 tokens |
| `delivery`, `result_kind` and `expires_in_s` of `finish()` | Applied | Ignored |

Some keys in `data` have a fixed meaning, also in a successful result. Do not use them for anything else.

| Key in `data` | Direct call | Called by a familiar |
|---|---|---|
| `status: "error"` | The task failed | The call failed |
| `needs_confirmation: true`, or `status: "confirm_required"` | The task stops. She reads the result as usual and can ask the user | The user is asked with that text, and the familiar gets the answer |
| `action: "clarify"`, or `status: "clarify"` / `"blocked"` | The task stops. She reads the result as usual and can ask the user | The familiar is told that nothing was carried out |
| `observation_only: true` | Switches the three rows above off | Switches the three rows above off |
| `deferred: true` | The task stays open and fails after one hour | The familiar is told that the result comes later |

Do not return `deferred: true`. The SDK has no call that completes such a task. Return a normal result such as "started", and send the outcome later with [`push_message`](./push-message).

### When a familiar calls it

A familiar works in a session of its own. The user can watch it, and talk to it, in the **Agency** window (NekoPower home page > **Open the agency**).

- **Not every kind of familiar can use plugins.** The built-in one and DSH can. Familiars that run on another maker's agent, such as Codex or Claude Code, get no access to plugins and are not told which ones there are.
- **Your entry is not a tool of its own.** The familiar has one tool for all plugins and names your entry in it: `plugin__<plugin id>__<entry id>`. Where that does not make a plain tool name (an id with other characters in it, or with `__`, or a very long one) it is changed, and ends in a short hash: the name to go by is the one a search returns. The familiar finds it through a search or a list, so the `name` and `description` of the entry decide whether it is found.
- **The user sees the call as one step**, under that same name. So choose ids a person can read. Opening the step shows the arguments and the result, up to 4,000 characters of each. A longer one can be read in full, unless it is very large (over 4 MB) or the session already holds a lot.
- **Arguments and results are kept** with the session. Do not put passwords, tokens or keys in either.
- **A result that asks for confirmation** (`needs_confirmation: true`) becomes a question card in the session. The familiar cannot answer it.
- **Panels, chat cards and forms do not appear there.** What you need from the user has to be a parameter of the entry, or be set in your panel before.

### Stopping

When the user stops a task, its running entry calls are cancelled. This works as at a [time limit](./runtime-model#timeouts): clean up in `finally`, and let `asyncio.CancelledError` pass.
