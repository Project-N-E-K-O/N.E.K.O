# Tools the character can call

With `@llm_tool`, the character can call a method of your plugin in the middle of a chat, for example to look up the weather before she answers. Read this page if she needs a result from your plugin within the same reply.

## Choosing between `@plugin_entry` and `@llm_tool` {#choosing-an-entry-type}

| | `@plugin_entry` | `@llm_tool` |
|---|---|---|
| Who calls it | The Agent (the part of N.E.K.O that carries out tasks), the plugin manager, your panels, other plugins | The chat model, directly while she talks. The Agent does not see it |
| Where the result goes | To whoever called it. In a task, the Agent reports back to her | Straight into the reply she is writing |
| Use it for | **Most features.** Anything that takes longer, changes files, or is one step of a task | A few short calls she needs while talking: look something up, take a turn in a game |

- Prefer an entry. She can still reach it: she hands the task to the Agent, and the Agent picks the entry. See [How the Agent calls an entry](./entries#how-the-agent-calls-an-entry).
- The description and parameters of every tool are sent with every chat request. Each extra tool costs tokens and makes it harder to pick the right one.
- To offer a feature both ways, write two small methods that share one helper.

## Smallest example

This is the whole `__init__.py` of a plugin. If you have no plugin yet, begin with the [Quick start](./quick-start).

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class DicePlugin(NekoPluginBase):
    @llm_tool(
        name="dice_roll",
        description="Roll one die. Use it when the user asks for a dice roll or a random number.",
        parameters={
            "type": "object",
            "properties": {
                "sides": {"type": "integer", "description": "Number of sides, for example 6 or 20"},
            },
        },
    )
    async def roll(self, sides: int = 6, **_):
        if not isinstance(sides, int) or not 2 <= sides <= 1000:
            return {
                "output": {"message": "Not rolled. The die needs 2 to 1000 sides."},
                "is_error": True,
                "error": "bad_sides",
            }
        return {"sides": sides, "result": random.randint(1, sides)}
```

Start the plugin and ask her in the chat to roll a die with 20 sides. The SDK registers the tool when the plugin starts and removes it when the plugin stops. There is nothing to add to `plugin.toml`. Do not call N.E.K.O's local servers yourself.

Two rules decide whether it works at all:

- The method must be `async def`. A plain `def` is accepted and offered to her, and then every call fails with `Entry must be 'async def'`.
- The method must be on the plugin class. `@llm_tool` on a `PluginRouter` method does nothing and gives no message. Write a short `@llm_tool` method on the plugin class that calls the router.

## Parameters

| Argument of `@llm_tool` | Default | Meaning |
|---|---|---|
| `name` | method name | The name the model sees. See [Names](#names) |
| `description` | `""` | What the tool does and when to use it. The model decides from this text alone |
| `parameters` | no parameters | JSON Schema of the arguments, an object at the top level |
| `timeout` | `30.0` | Seconds per call, above 0 and at most 300. See [Limits](#limits) |
| `role` | `None` | One character only. See [Which character gets the tool](#which-character-gets-the-tool) |
| `reply_tail` | `False` | Lets the tool attach pictures after the reply. See [Images after a reply](./reply-tail) |
| `permissions` | all declared ones | Narrows the tool to some of the permissions in `plugin.toml`. See [Narrow one entry or tool](./permissions#narrow-one-entry-or-tool) |

Write the JSON Schema yourself. Unlike `@plugin_entry`, `@llm_tool` does not read it from the method signature. Without `parameters`, the model is told that the tool takes no arguments.

Keep the schema simple. It goes to the user's model provider unchanged, and one schema that a provider refuses can stop all tools from working. Use only `type`, `description`, `enum` with strings, `format`, `nullable`, `properties`, `items` and `required`. Avoid `$ref`, `oneOf`, `anyOf`, number enums and a list of types.

### What is not checked for you

The schema only informs the model. Nothing compares the arguments with it before your method runs:

| The model sends | Your method gets |
|---|---|
| no value for a `required` key | a call without that argument; without a Python default it raises `TypeError` |
| a key you did not declare | that key as well; without `**_` it raises `TypeError` |
| a wrong type, such as `"20"` for `20` | the wrong type, unchanged |
| broken JSON | one argument `_raw` with the text |
| JSON that is not an object | one argument `value` |

So give every argument a default, accept `**_`, and check the values yourself, as the example does.

The arguments come from the user's conversation. Do not write them to the log.

## What to return

Return plain JSON values: `str`, numbers, `bool`, `list`, `dict`. With a `tuple`, a `set` or an object of your own, the call fails (`Plugin result is not MessagePack-serializable`). The whole value goes into her context, so keep it short.

| Your method | What she gets |
|---|---|
| returns a value, or `Ok(value)` | the value |
| returns `{"output": X, "is_error": True, "error": "code"}` | only `X` |
| returns `{"output": X, "images": [...]}` | `X` and the pictures |
| raises, or returns `Err(...)` | your message inside a technical sentence (`Plugin '...' entry '...' execution failed: ...`). The class name of your exception is lost |
| runs longer than `timeout` | a timeout error |

- Always say what happened. `None` reaches her as `null`, and she has to guess.
- Never return or raise a secret. Results and error texts are sent to the user's model provider.
- For the wording, see [Writing for the character](./character-dialogue).

### Errors

Put the explanation inside `output`:

```python
return {
    "output": {"message": "No city with that name was found."},
    "is_error": True,
    "error": "city_not_found",
}
```

`is_error` and `error` only mark the call as failed for N.E.K.O. When `output` is present, she sees neither of them. With `"output": None` she would only read `null`.

For a failure you expect, return this form instead of raising: you choose the words she reads.

A returned dict that has the key `is_error`, or both `output` and `images`, is always read as this form. Do not use those keys for ordinary data. A dict that has only `output` or only `images` is ordinary data and reaches her whole, so do not wrap a successful result in `output`.

### Pictures

A tool can give her a picture to look at. This method needs `import asyncio` and `import base64`:

```python
@llm_tool(name="chess_look_at_board", description="Look at the chess board as it is now.")
async def look_at_board(self, **_):
    jpeg = await asyncio.to_thread(self._render_board)  # returns bytes
    return {
        "output": {"move": 12, "to_move": "white"},
        "images": [
            {
                "data_b64": base64.b64encode(jpeg).decode("ascii"),
                "mime": "image/jpeg",
                "vision_prompt": "The board now, seen from White's side.",
            }
        ],
    }
```

| Limit | Value |
|---|---|
| Format | JPEG or PNG. `mime` must match the data; you may leave it out |
| `data_b64` | base64 without a `data:` prefix, at most 2 MiB. Above 500 KiB it is made smaller and sent as JPEG |
| Size | width × height at most 8,294,400 pixels, the same as 3840 × 2160 |
| Count | 2 per call, and 2 per reply for all tools together |
| `vision_prompt` | the caption of the picture, cut after 2000 characters |

- Write `output` so that it makes sense without the picture. In a voice session she never sees it, and some models cannot read pictures.
- Pictures that are dropped, made smaller or not shown are listed for her under `_image_warnings` in the result. The call itself does not fail.
- She sees the picture only in the reply in which the tool returned it. If she may need it again, put an id in `output` and let a tool return the picture for that id.
- These pictures are for her eyes. To show a picture to the user, use [Images after a reply](./reply-tail) or [push_message](./push-message).

## Names

- Letters, digits, `_`, `-` and `.`, 1 to 64 characters, not only dots. Anything else raises `ValueError`; from `@llm_tool`, this means that the plugin does not load. Avoid the dot: some model providers may refuse it.
- All plugins and the built-in tools share one set of names. The first one keeps the name; a later registration of the same name is refused, and your plugin gets no error from `@llm_tool`. Start every name with something of your own: `dice_roll`, not `roll`.
- Two `@llm_tool` methods with the same name in one plugin: one of them is ignored without a message.

## Register at run time

Use this when the name or the parameters depend on [settings](./storage#settings). Here, the user's stations are a list of names in the table `[radio]`:

```python
from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin


@neko_plugin
class RadioPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        stations = await self.config.get("radio.stations", [])
        if not stations:
            return
        self.register_llm_tool(
            name="radio_play",
            description="Play one of the user's radio stations.",
            parameters={
                "type": "object",
                "properties": {"station": {"type": "string", "enum": stations}},
                "required": ["station"],
            },
            handler=self._play,
        )

    async def _play(self, station: str = "", **_):
        return {"playing": station}
```

`name`, `description`, `parameters` (may be `None`) and `handler` are required. `timeout`, `role`, `reply_tail` and `permissions` work as in the decorator. The handler must be `async def`, so a `lambda` does not work.

| Call | What it does |
|---|---|
| `register_llm_tool(...)` | Sends the registration and returns `True` at once. It does not tell you whether the tool was accepted |
| `unregister_llm_tool(name)` | Removes it. `False` if your plugin has no tool with that name |
| `list_llm_tools()` | The tools your plugin holds. It does not show whether they were accepted |
| `await register_llm_tool_async(...)` | Waits for the answer and returns it |
| `await unregister_llm_tool_async(name)` | The same for removing |

To change a description or parameters, for example after a change of the settings, unregister the tool and register it again with all arguments. `role`, `timeout` and the others are not remembered. Registering a name that your plugin already holds raises an error.

### Find out whether it worked

```python
result = await self.register_llm_tool_async(
    name="radio_play",
    description="Play one of the user's radio stations.",
    parameters=schema,
    handler=self._play,
)
if not result["ok"]:
    self.logger.warning("radio_play is not available: %s %s", result["error"], result["message"])
```

`ok` decides. When it is `False`, the tool is already removed from your plugin again, and you can register the same name later. These codes in `error` are worth acting on:

| `error` | Meaning | What to do |
|---|---|---|
| `rejected` | The name belongs to another plugin or a built-in tool, or no character is loaded | Read `failed_roles`. Choose another name, or try later |
| `in_development` | The project is marked "In development" in the Plugin forge | Turn the switch off |
| `main_server_unavailable`, `busy` | Nothing was registered | Try again later |
| `main_server_error` | The request was refused, for example because the character in `role` does not exist | Read `message` and fix the arguments |
| `timeout` | No answer came. The tool may or may not be registered | Call `unregister_llm_tool_async(name)`, then register again |
| `not_registered` | Only when removing: there was nothing to remove | Nothing |
| `partial_failure` | Only when removing: some characters still have the tool | Call it again |

Other codes (`plugin_stopped`, `host_unavailable`, `invalid_request`) are for your log.

- After a failed registration, the SDK may clean up by itself. If `result["cleanup"]` is not `None` and its `ok` is `False`, call `unregister_llm_tool_async(name)` later.
- The calls wait up to `request_timeout` seconds (default 40, at most 60), and the cleanup can add 15. Starting a plugin has less time than that, so use the version without `_async` in `startup`. See [Timeouts](./runtime-model#timeouts).
- Calls for the same name run one after the other. Do not mix the two versions for one name.
- Wrong arguments raise: `ValueError` (name, `timeout`, `request_timeout`), `TypeError` (`handler` cannot be called), `PermissionDeniedError` (`permissions` lists something `plugin.toml` does not declare), `SdkError` (your plugin already holds the name). `register_llm_tool` raises the same errors, but does not check `timeout`.

## Which character gets the tool

With `role=None`, every character gets the tool, also characters that are loaded later. With `role="Ling"`, only the character with that name gets it. The name must be an existing character, otherwise the tool is not registered. If the user renames or deletes her, the tool is gone.

Your plugin can hold each tool name only once. To serve two characters but not a third, register two tools with different names.

Your method is not told which character called. If it must know, register one tool per character, each with its own name and `role`. A tool with `reply_tail=True` gets an extra argument `_ctx`, but only while she answers a message that the user typed. Read the name with `(_ctx or {}).get("lanlan_name")`. It is missing in a voice session and when she speaks on her own.

## Why the tool does not show up

`@llm_tool` is registered once, when the plugin starts. If that fails, it is not tried again, and your plugin sees no error. To find the reason, open **Developer center > Server logs** and search for the tool name. `LLM tool registered with main_server` means that it worked. `register_llm_tool_async` gives you the same answer in code.

| Cause | What to do |
|---|---|
| The plugin is not running | Start it. A plugin with tools never waits on standby, so `activation = "on_demand"` has no effect on it |
| The project is marked "In development" (a switch in **Plugin forge**; on by default when a familiar, N.E.K.O's task agent, wrote the project). Log: `the plugin is in development` | Turn it off. A running plugin reloads and registers its tools |
| Another plugin or a built-in tool has the name. Log: `cross-source overwrite refused` | Choose another name |
| `timeout` is above 300. `@llm_tool` and `register_llm_tool` accept it without a message. Log: `status=422` | Use 300 or less |
| The character in `role` does not exist. Log: `status=404` | Fix the name |
| N.E.K.O was still starting, or no character was loaded. Log: `register_remote_tool HTTP error`, or `rejected` with `failed_roles=[]` | Reload the plugin: **More > Reload** |
| `@llm_tool` is on a `PluginRouter` method | Move it to the plugin class |
| `permissions` lists something that `plugin.toml` does not declare. The log of your plugin says `Entry not registered` | Declare it or remove it |
| A voice session was already running. With Gemini Live, its tools are fixed at the start | Start a new voice session |
| The chat model cannot use tools | Choose another model |

`neko-plugin check` reports a plain `def` and a `timeout` above 300 as errors. It does not report a tool on a router.

**The tool is registered, but she does not use it.** Improve `description`: say when to use it, in the words a user would use.

**She uses it, but every call fails.** In the logs, the tool is called `__llm_tool__` plus its name. The log of your plugin (**Plugin diagnosis > Log**) shows only the type of the error, for example `error_type=TypeError`. The message is in **Developer center > Server logs**, after `llm_tool_callback exception`.

## Limits

| Limit | Value |
|---|---|
| `timeout` | above 0, at most 300 seconds; default 30 |
| Text chat | 3 rounds of tool calls in one reply. Several calls made together are one round. After that she has to answer without tools |
| Voice session | 4 calls in 15 seconds for all tools together. Further calls are not run, and she is told to stop calling |

- Let one call return enough. A chain of small calls is cut off.
- She waits while your tool runs. At the timeout your method is cancelled; clean up in `finally`.
- For longer work, start a [background job](./runtime-model#background-work), return something like `{"status": "started"}`, and report the result with [push_message](./push-message). Your method does not know the character, so see [who receives a push](./push-message#who-receives-it).
- In a reply that such a push starts, she can by default use only your own tools and two built-in lookups. See [Which tools a push may use](./push-message#which-tools-a-push-may-use).
- Never block inside the method. See [Event loops and blocking calls](./runtime-model#event-loops-and-blocking-calls).

The HTTP contract between N.E.K.O's servers is in [Runtime Tools API](/api/rest/tools). A plugin cannot use it: those requests are refused.
