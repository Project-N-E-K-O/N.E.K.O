# PluginRouter: split a large plugin into files

A `PluginRouter` holds some of your plugin's entries in a file of its own. Use routers when the main file gets long, for example from five entries on. With one to three entries, keep everything in the main class.

A router is only a way to organize code. Its entries belong to the same plugin, with the same process, settings and permissions. The user sees one plugin with all the entries.

## Write a router

```text
plugin/plugins/toolbox/
├── __init__.py          ← main plugin, includes the routers
├── plugin.toml
└── routers/
    ├── __init__.py      ← empty file
    ├── convert.py
    └── countdown.py
```

```python
# routers/countdown.py
from datetime import date
from typing import Annotated

from plugin.sdk.plugin import Err, Ok, PluginRouter, SdkError, plugin_entry


class CountdownRouter(PluginRouter):
    def __init__(self):
        super().__init__(name="countdown")

    @plugin_entry(
        id="days_until",
        name="Days until",
        description="Count the days until a date",
        llm_result_fields=["summary"],
    )
    async def days_until(self, target_date: Annotated[str, "A date like 2027-01-31"], **_):
        try:
            days = (date.fromisoformat(target_date) - date.today()).days
        except ValueError:
            return Err(SdkError("Use a date like 2027-01-31"))
        return Ok({"summary": f"{days} days until {target_date}", "days": days})
```

```python
# routers/convert.py
from plugin.sdk.plugin import Ok, PluginRouter, plugin_entry


class ConvertRouter(PluginRouter):
    def __init__(self):
        super().__init__(name="convert")

    @plugin_entry(
        id="km_to_miles",
        name="Kilometres to miles",
        description="Convert a distance from kilometres to miles",
        llm_result_fields=["summary"],
    )
    async def km_to_miles(self, km: float, **_):
        return Ok({"summary": f"{km} km is {km * 0.621371:.2f} miles"})
```

```python
# __init__.py
from plugin.sdk.plugin import NekoPluginBase, neko_plugin

from .routers.convert import ConvertRouter
from .routers.countdown import CountdownRouter


@neko_plugin
class ToolboxPlugin(NekoPluginBase):
    __routers__ = [CountdownRouter, ConvertRouter]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router_cls in self.__routers__:
            self.include_router(router_cls())
```

**Both steps are needed.** `include_router()` in `__init__` makes the entries run. `__routers__` makes N.E.K.O list them.

| You forgot | What happens |
|---|---|
| `include_router()` | The entries are listed, but every call fails with "not found" |
| `__routers__` | The entries run, but the user and the Agent do not see them. Panel actions may not find them. They cannot be a [reply-tail](./reply-tail) target. A `timeout` above 30 s has no effect |

`[plugin].entry` in `plugin.toml` must name the main class, never a router. `include_router()` calls `on_mount()` synchronously after binding the router, and `exclude_router()` calls `on_unmount()` synchronously before unbinding it; both hooks must be synchronous (`async def` hooks are not awaited and emit a warning). `on_unmount()` runs only when `exclude_router()` is called explicitly—it is not called automatically when the plugin stops or reloads, so release plugin-lifetime resources in `@lifecycle(id="shutdown")` instead of assuming `on_mount()` / `on_unmount()` always run as a pair. Even if `on_unmount()` raises an exception, that registration is still removed; the router is unbound as long as no other mounted reference to it remains on this plugin and it is still bound to this plugin, and the exception propagates to the caller of `exclude_router()`.

## What works in a router

| Decorator | In a router |
|---|---|
| `@plugin_entry`, `@quick_action`, `@ui.action` | Works |
| `@timer_interval`, `@custom_event`, `@on_event` | Works when the router is included in `__init__` |
| `@lifecycle` | Runs only if the main class has no handler with the same id. If two routers have one, only the last included runs. Keep lifecycle handlers on the main class |
| `@llm_tool`, `@ui.context` | Ignored without a warning. Put them on the main class. See [Tools the character can call](./tool-calling) and [`@ui.context`](./hosted-ui#ui-context) |

The main class can call a router's method: `await self.get_router("countdown").days_until("2027-01-31")`. The name is the one given to `super().__init__(name=...)`, or the class name without it. `get_router()` returns `None` if there is no such router. `self.list_routers()` returns all names.

A router can narrow the permissions of all its entries with a class attribute `permissions = [...]`. See [Narrow one entry or tool](./permissions#narrow-one-entry-or-tool).

## What a router can use

| In a router | What it is |
|---|---|
| `self.config`, `self.store`, `self.db` | The plugin's [settings and data](./storage) |
| `self.logger` | The plugin's log |
| `self.plugins` | [Calls to other plugins](./sdk-reference#call-another-plugin) |
| `self.ctx` | `finish()`, `push_message()`, `run_update()`, `models`, `permissions` and the rest of the context |
| `self.plugin_id` | The plugin's id |
| `self.report_status(...)` | Sets the plugin's status |
| `self.main_plugin` | The main plugin instance, with everything else: your own methods, `i18n`, `data_path()`, `register_dynamic_entry()` |

A router has no `self.finish()` or `self.push_message()` of its own. They raise `AttributeError`. Write `return await self.ctx.finish(...)` and `self.ctx.push_message(...)`.

All of this works only after `include_router()`. In the router's own `__init__`, `self.config`, `self.ctx` and the others are still `None`, and `self.main_plugin` raises an error.

Put code that several routers need on the main class, and call it through `self.main_plugin`. Functions without state can live in a module of their own. From a router, import it with `from .._api import fetch`.

## Entry ids must be unique

- The same id twice in one router, also for an entry and a timer: no router of the plugin works, and `register_dynamic_entry()` fails. The log says "Failed to collect entries".
- The same id on the main class and in a router: the main class wins, without a warning.
- The same id in two routers: the router included last wins, without a warning.

`neko-plugin check` warns when two `@plugin_entry` methods have the same id.

## Prefixed routers {#prefixed-routers}

`self.include_router(CountdownRouter(), prefix="time_")` puts the prefix in front of every id in the router. `days_until` becomes `time_days_until`.

::: warning Do not use `prefix` for a class listed in `__routers__`
N.E.K.O reads the ids from the class and does not see the prefix. It lists `days_until`, which cannot be called, and does not know `time_days_until`. Write the prefix into the entry id instead: `id="time_days_until"`.
:::

You need a prefix only to use one router class twice. Then create the instances first, and list and include these same instances:

```python
work = CountdownRouter()
work.set_prefix("work_")
home = CountdownRouter()
home.set_prefix("home_")


@neko_plugin
class ToolboxPlugin(NekoPluginBase):
    __routers__ = [work, home]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router in self.__routers__:
            self.include_router(router)
```

## Add or remove entries while running

- **Add**: call `self.main_plugin.register_dynamic_entry(...)`. See [Dynamic entries](./entries#dynamic-entries-register-at-runtime). `await self.add_entry(...)` also makes an entry callable, but nobody sees it in a list.
- **Switch off**: return an `Err` from the entry when the feature is off in the settings, or use a dynamic entry with `disable_entry()`.
- Do not use `self.exclude_router(router)` on the main class as a switch. Calls to the router's entries fail at once, but the entries stay listed, and timers that already run keep running.

## A real example

The built-in [LifeKit](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/lifekit) plugin has 12 routers, one for each feature, and shares its helpers through `_api.py`, `_geo.py` and `_chat.py`.
