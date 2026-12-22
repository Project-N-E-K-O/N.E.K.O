# Permissions

Say in `plugin.toml` which of the user's data and computer resources your plugin uses, and why. The user sees your reasons and decides on each permission. You need this page if your plugin reads memory or conversations, sends messages, calls an AI model, uses the network, starts programs, reads environment variables, or touches files outside its own folders.

```toml
[permissions.require]
"system.network:connect" = { reason = "Look up the weather", hosts = ["api.example.com"] }

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "Use your home city for the forecast" }
```

::: warning What a refusal does today
N.E.K.O records most uses of a permission that the user did not allow, but does not block them yet. One refusal works already: when the user denies `system.network:listen`, the plugin's [local service](./static-ui#local-http-service) cannot be reached. [Handle every refusal](#handle-a-refusal) anyway: a later version can block without a change in your plugin.
:::

## Declare what you use

Put every permission under one of two tables:

- `[permissions.require]`: the plugin is useless without it.
- `[permissions.ask]`: one feature needs it, the rest works without.

Each permission is one line with these keys:

| Key | Required | Meaning |
|---|---|---|
| `reason` | yes | The sentence the user reads next to the permission. Write it for them, not for developers |
| `hosts` | no | List of host names, only for `system.network:connect`. Shown to the user. It does not limit the connection |
| `background` | no, default `false` | Only under `ask`. `true` when the plugin also uses the permission while the user is not using it: in a timer, at startup, in an event callback, on a background thread |
| `background_reason` | with `background = true` | Why it needs that |

`require` already covers background use, so it takes no `background`. A declaration with an error, such as a missing `reason`, counts as not declared.

Always put `system.env:read` and `system.network:listen` under `require`.

`reason` and `background_reason` can be one text per language. A language you leave out falls back to the same base language, then to `en`, then to one you wrote:

```toml
[permissions.ask."plugin_sdk.main_agent.messages:push"]
reason = { en = "Remind you in the chat", zh-CN = "在对话里提醒你", ja = "会話の中でお知らせします" }
background = true
background_reason = { en = "Reminders are due while you do other things", zh-CN = "提醒到点时你可能在做别的事", ja = "お知らせの時刻に、別のことをしている場合があります" }
```

### What the check compares

`neko-plugin check` reads your Python code and compares it with the declarations:

| It finds | Result |
|---|---|
| Code that clearly uses a permission you did not declare, for example `subprocess.run()` | Error. Declare it with a reason |
| The same, but `plugin.toml` has no `[permissions]` table at all | Warning. It will become an error in a later release |
| Code that may use an undeclared permission | Warning. Declare it if the plugin really does this |
| A declaration without a matching use | Warning, or info if some files could not be read. Fine if you know where the use is |
| Code it cannot see into: `vendor/`, dynamic imports, `getattr` with a computed name, `eval` and `exec`, `ctypes`, files that are not Python | Info. Declare by hand what that code uses |
| Threads, executors and event loops you create yourself | Info. What runs there counts as background use. `asyncio.to_thread` does not have this effect |

Two common uses only ever give the warning "may use", even when the use is certain:

- SDK calls through `self`, such as `self.push_message()` and `self.ctx.models.get_client()`
- file access, because the path may be inside your own folders

A clean result does not prove that nothing is missing. Code in a library you bundle counts as your plugin's code.

The table `[permissions]` is reserved. Do not use it for your own settings. It has nothing to do with the `permissions` list of a [UI panel](./hosted-ui).

## Permission ids

The plugin manager groups permissions by risk, the highest first.

| Id | The user sees | Declare it when you use | Risk |
|---|---|---|---|
| `plugin_sdk.main_agent.memory:read` | Read memory | `MemoryClient`, `ctx.query_memory()`, `bus.memory` | high |
| `plugin_sdk.main_agent.conversations:read` | Read conversations | `bus.conversations`, `bus.conversations_v2`, `ctx.reply_tail.subscribe()` | high |
| `plugin_sdk.main_agent.messages:push` | Send content to N.E.K.O | `push_message()`, chat cards and views, `ctx.reply_tail.register()` | medium |
| `plugin_sdk.models:invoke` | Use AI models (may incur costs) | `ctx.models.get_client()` | low |
| `system.network:connect` | Connect to the internet | Any outgoing connection, also to this computer (`localhost`) | high |
| `system.network:listen` | Open a network port | `[plugin.service]`, or any server that accepts connections | low |
| `system.fs:read` | Read files | Reading files outside your own folders, also another plugin's shared files | medium |
| `system.fs:write` | Write files | Creating, changing or deleting files outside your own folders | high |
| `system.process:spawn` | Start programs | `subprocess`, `os.startfile`, `webbrowser.open()`, `multiprocessing` | high |
| `system.env:read` | Read environment variables | `os.environ`, `os.getenv()`, and starting a program that inherits the environment | high |
| `plugin_sdk.messenger.channel:bridge` | Bridge external messaging channels | Reserved for the built-in messenger. There is no plugin API for it | high |

Your own folders need no permission: the plugin's code folder, `self.data_path()`, `self.cache_path()`, `self.shared_path()`. Settings, `self.store`, `self.db` and the log need none either. The temporary folder of the system (`tempfile`) is not yours: use `self.cache_path()` instead.

## What the user sees

N.E.K.O scans the code of every installed plugin in the same way as `neko-plugin check`, and shows the user what it found next to what you declared.

**On installing:** no permission is asked.

**Before a start:** when the user turns the plugin on with **Use this plugin**, or presses **Start** in Plugin diagnosis, a dialog lists the permissions that are not decided yet. Each one has your reason and the buttons **Allow** and **Don't allow**. The dialog lists:

- everything under `require`
- every `system.*` permission, also under `ask`
- everything the scan found that you did not declare, marked **Not declared, found by the scan**

The user can always press **Start**, with or without an answer. Auto-start, a reload and **Start** in the **More** menu of the plugin's card show no dialog.

**Later:** the other `ask` permissions are not asked while the plugin runs. A permission that was used before the user decided is counted under **Needs you** in **Plugins > Permissions overview**. Model calls, reading environment variables and open ports are not recorded, so they never show up there.

**At any time:** the **Permissions** section on the plugin's own page shows every permission with your reason, the hosts, the last recorded use and what the scan found. The user can change each answer there. Your plugin gets the new answer at once, without a restart.

**After an update:** the update window lists added, removed and changed declarations. The next start with a dialog asks about the ones that are not decided.

Also good to know:

- **Allow** for an `ask` permission means **Only while I use it**. The user can change it to **Any time** in the **Permissions** section, but only if you declared `background = true`.
- **Send content to N.E.K.O** cannot be refused. It is allowed or undecided.
- A plugin without a usable `[permissions]` table is asked only about the high-risk permissions the scan found. The user then reads "The plugin does not say why it needs this".
- Answers belong to the place the plugin was installed from. They survive Market updates. They are cleared when the plugin is uninstalled or comes from somewhere else. Every different package file the user imports counts as a new place.

## Read the state at run time

`self.ctx.permissions.get(permission_id)` tells you what the user decided. It is a local lookup: no waiting, no request. It works from `__init__` on.

```python
state = self.ctx.permissions.get("plugin_sdk.main_agent.memory:read")
if state.status == "denied":
    return Ok({"message": "Which city?"})
```

| Field | Values |
|---|---|
| `status` | `granted`, `denied` or `undecided`. `once` exists for later use; treat it like `granted` |
| `background` | `True` when the answer also covers background use: the user picked **Any time**, or allowed a `require` permission |
| `enforced` | Whether this permission is one that can be blocked. For display only. Do not switch features on it |

An id that does not exist raises `ValueError`.

Skip the feature only when the status is `denied`. When it is `undecided`, go ahead and [handle a refusal](#handle-a-refusal): for most permissions, the use is what puts the question on the user's list.

To react when the user changes an answer:

```python
@lifecycle(id="startup")
async def on_startup(self, **_):
    self._permission_watch = self.ctx.permissions.on_change(self._on_permission)

def _on_permission(self, permission, state):
    self.logger.info("%s is now %s", permission, state.status)
```

The callback must be a plain function. An `async def` callback raises `TypeError`. Keep it short. `cancel()` on the returned object ends the subscription.

When another plugin calls yours and you read memory or conversations for it, both plugins need the permission. See [Who called you](./sdk-reference#who-called-you-ctx-call-chain).

## Handle a refusal

A refusal arrives as `PermissionDeniedError`. How it reaches you depends on the API:

| You used | You get |
|---|---|
| `MemoryClient`, `self.plugins.call()`, `call_entry()`, `call_event()` | `Err(...)` with a `PermissionDeniedError` inside |
| `self.bus.conversations_v2` | `PermissionDeniedError` is raised |
| `self.ctx.query_memory()`, `self.bus.memory.get()` | An exception whose `code` is `"PLUGIN_PERMISSION_DENIED"` |
| Network, files, programs | `SystemPermissionDeniedError` is raised by the Python call itself. It is a `PermissionError` too. A library may turn it into an error of its own, such as `httpx.ConnectError` |

`PermissionDeniedError` has `.permission` (the id), `.code` (always `"PLUGIN_PERMISSION_DENIED"`) and `.reason`: `denied`, `undecided`, `not_declared`, `background` or `receiver_lacks`.

Do without the feature and say what the user can do. Do not retry in a loop. Keep the part that depends on a permission in a small function of its own, so that you can test it:

```python
# plugin/plugins/city_weather/recall.py
from plugin.sdk.plugin import Err, PermissionDeniedError

MEMORY_READ = "plugin_sdk.main_agent.memory:read"


async def recall_home(permissions, client, target) -> str | None:
    """What memory says about where the user lives, or None."""
    if permissions.get(MEMORY_READ).status == "denied":
        return None
    result = await client.search(target=target, query="home city")
    if isinstance(result, Err):
        if isinstance(result.error, PermissionDeniedError):
            return None
        raise result.error
    return result.value.items[0].text if result.value.items else None
```

The entry that uses it:

```python
# plugin/plugins/city_weather/__init__.py
from plugin.sdk.plugin import (
    MemoryClient,
    MemoryTarget,
    NekoPluginBase,
    Ok,
    neko_plugin,
    plugin_entry,
)

from .recall import recall_home


@neko_plugin
class CityWeatherPlugin(NekoPluginBase):
    @plugin_entry(
        id="find_city",
        name="Find the city",
        description="Find out where the user lives, for a weather forecast.",
        llm_result_fields=["message"],
    )
    async def find_city(self, _ctx: dict | None = None, **_):
        character = (_ctx or {}).get("lanlan_name")
        note = None
        if character:
            target = MemoryTarget.private(character)
            note = await recall_home(self.ctx.permissions, MemoryClient(self.ctx), target)
        if note is None:
            return Ok({"message": "The city is not known. Ask the user which one."})
        return Ok({"message": note})
```

## Test with FakePermissions

`FakePermissions` stands in for `self.ctx.permissions` in a unit test. Use it to test what happens when the user says no.

```python
# plugin/plugins/city_weather/tests/test_recall.py
import asyncio

from plugin.plugins.city_weather.recall import MEMORY_READ, recall_home
from plugin.sdk.plugin import Err, FakePermissions


class RefusingClient:
    def __init__(self, permissions):
        self.permissions = permissions

    async def search(self, **_):
        return Err(self.permissions.denial(MEMORY_READ))


def test_nothing_is_recalled_when_memory_is_refused():
    for status in ("denied", "undecided"):
        permissions = FakePermissions({MEMORY_READ: status})
        client = RefusingClient(permissions)
        assert asyncio.run(recall_home(permissions, client, target=None)) is None
```

| Call | What it does |
|---|---|
| `FakePermissions({id: status}, default="granted")` | Ids you do not list get `default`. An unknown id raises `ValueError`. To set `background` too, write `{"status": "granted", "background": True}` instead of the status |
| `.get(id)`, `.on_change(callback)` | Same as the real ones |
| `.set(id, status)` | Changes an answer and calls the `on_change` callbacks |
| `.denial(id)` | The error a refusal would give in the current state, or `None` when the use would be allowed. Always `None` for `messages:push`, `system.network:listen` and `system.env:read` |

`SystemPermissionDeniedError(permission="system.network:connect", reason="denied")` builds the error for network, file and program calls. How to run tests: [CLI reference](./cli-reference#run-the-tests).

## Narrow one entry or tool

This is optional. By default an entry, tool or handler is taken to need everything you declared. `permissions=[...]` says that it needs only a part:

```python
@llm_tool(
    name="weather",
    description="Get the weather forecast for a city",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}},
    permissions=["system.network:connect"],
)
async def weather(self, city: str = "", **_):
    ...
```

Narrowing is a description. It does not restrict what the code can do, and the plugin manager does not show it to the user. Most plugins do not need it.

It is accepted by `@plugin_entry`, `@llm_tool`, `@on_event`, `@custom_event`, `@timer_interval`, `register_llm_tool()`, `register_dynamic_entry()` and a router's `add_entry()`. A [`PluginRouter`](./router) can narrow all its entries with a class attribute `permissions = [...]`. Other decorators do not take it: the plugin fails to load.

- **List only ids you declared.** Otherwise the entry, tool or handler is not registered, and the plugin log says which one and why. `neko-plugin check` reports the same. `register_dynamic_entry()` and `register_llm_tool()` raise `PermissionDeniedError`; `add_entry()` on an included router returns it in `Err`.
- **Remove old entry hooks** (`@hook`, `@before_entry`, `@after_entry`, `@around_entry`, `@replace_entry`). N.E.K.O never runs them, but they still count here. A hook without `permissions=` cancels the narrowing of every entry it targets. A hook that lists an undeclared id makes those entries impossible to call.
