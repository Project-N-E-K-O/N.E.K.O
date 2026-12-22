# Decorators

A decorator tells N.E.K.O when to run a method of your plugin. This page covers code that runs at startup, at shutdown, when settings change and on a timer. All decorators come from `plugin.sdk.plugin`. The example reads its [setting](./storage#settings) `brew_minutes` from the table `[tea]` in `config.example.toml`.

```python
from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin, timer_interval


@neko_plugin
class TeaPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.brew_minutes = 3
        self.cups = 0

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        self.brew_minutes = await self.config.get_int("tea.brew_minutes", 3)

    @lifecycle(id="config_change")
    async def on_config_change(self, old_config, new_config, mode, **_):
        self.brew_minutes = new_config.get("tea", {}).get("brew_minutes", 3)

    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        self.logger.info("Stopped after %d cups", self.cups)

    @timer_interval(id="report", seconds=300)
    async def report(self, **_):
        self.report_status({"status": "ready", "cups": self.cups})
```

| Decorator | Use it for | Described in |
|---|---|---|
| `@neko_plugin` | Marks the plugin class. Required, as above | this page |
| `@plugin_entry` | A feature that the user, the Agent or another plugin can call | [Entries](./entries) |
| `@llm_tool` | A tool the character calls during a chat | [Tools the character can call](./tool-calling) |
| `@ui.context`, `@ui.action` | Data and buttons for a panel | [Hosted UI](./hosted-ui) |
| `@lifecycle` | Start, stop, changed settings, sleep | [below](#lifecycle) |
| `@timer_interval` | Something every few seconds or minutes | [below](#timer-interval) |
| `@custom_event` | A call that only other plugins can make | [below](#custom-event) |
| `@quick_action` | A button in the chat toolbar | [below](#quick-action) |

Two rules hold for `@plugin_entry`, `@lifecycle`, `@timer_interval` and `@custom_event`:

- The method name must not start with `_`. Such a method is ignored without a message.
- Use each `id` only once per decorator. If two methods share one, only one of them runs, also without a message.

Some decorators are accepted but do nothing. See [Accepted but never run](#accepted-but-never-run).

## @lifecycle

| `id` | When it runs | Must be | If it raises |
|---|---|---|---|
| `startup` | At every start, after `__init__` and before any entry or timer | `async def` | The plugin runs but its start is marked as degraded, unless you [set something else](./runtime-model#start) |
| `shutdown` | At every stop: stop, reload, going to sleep, N.E.K.O closing. Do not count on it after a crash | `async def` or `def` | It is logged |
| `config_change` | When new settings are sent to the running plugin | `async def` or `def` | The user sees an error |
| `can_freeze` | Before the plugin is put to sleep | `async def` or `def`. A plain `def` runs in a thread | The plugin stays awake |
| `freeze` | Just before it goes to sleep | `async def` | The plugin stays awake |
| `unfreeze` | After `startup`, if saved state was put back | `async def` | It is logged |

- A plain `def` where `async def` is required does not run at all. The log says `Lifecycle handler 'startup' must be 'async def'`.
- Only the return value of `can_freeze` is used. Returning `Err(...)` from `startup` does not report a failure. Raise an exception.
- `startup` has about 10 seconds and `shutdown` about 1.5. See [Timeouts](./runtime-model#timeouts).
- `startup`, your entries and `shutdown` can run on different event loops. Do not open an HTTP session in one and use it in another. See [Event loops](./runtime-model#event-loops-and-blocking-calls).

### When settings change

`config_change` runs when the user saves the settings of a running plugin and then clicks **Hot Update**. Saving alone does not call it. Without this handler, `self.config` gets the new values too, but the user is still asked to reload the plugin.

| Argument | Value |
|---|---|
| `old_config`, `new_config` | All settings before and after, as dicts |
| `mode` | `"sync"` after **Hot Update**. A program that calls the HTTP API can also send `"temporary"` (until the plugin stops) or `"permanent"` (also saved) |

- `self.config` already returns the new values.
- If the handler raises in mode `"temporary"`, the old values come back.
- New calls wait until it has finished, so keep it short.
- It does not run when your plugin changes its own [settings](./storage#settings). Update your attributes yourself after `self.config.update(...)`.

### Sleep and wake-up

`can_freeze` and `freeze` are only called if the plugin [starts on demand](./runtime-model#start-on-demand) and sets `idle_freeze_seconds`. `unfreeze` runs after every start that put saved state back.

Without `can_freeze`, the plugin may always be put to sleep. Add it if your plugin does something between calls:

```python
@lifecycle(id="can_freeze")
async def can_freeze(self, **_):
    if self._jobs:
        return {"allow": False, "reason": "a report is being rendered"}
    if self._next_reminder is not None:
        return {"allow": True, "wake_at": self._next_reminder.isoformat()}
    return True
```

| Return | Meaning |
|---|---|
| `True` or nothing | It may sleep |
| `False` | Not now |
| `{"allow": True or False, "reason": "...", "wake_at": "..."}` | The same, with a reason (up to 240 characters). With `allow: True`, `wake_at` starts the plugin again at that time, up to about 10 seconds late |
| Anything else, an exception, or no answer in 5 seconds | Not now |

- It is asked twice before each sleep, and again about every 10 seconds after a "not now". Answer quickly and change nothing.
- `wake_at` is an ISO 8601 time. Without a time zone it is read as UTC, so use a `datetime` with a time zone. A value that cannot be read is ignored.
- `wake_at` is forgotten when N.E.K.O closes. It has no effect if the user stopped the plugin.

`freeze` is the last chance to update the attributes named in [`__freezable__`](./storage#state-kept-across-a-freeze). It has about 1.5 seconds, including the saving. `shutdown` runs after it, and changes made there are not saved.

At the next start, these attributes are back before `startup` runs. Do not reset them in `startup`.

## @timer_interval

Runs a method again and again while the plugin runs.

```python
@timer_interval(id="check_news", seconds=900)
async def check_news(self, **_):
    if not self._started:
        self._started = True  # skip the run right after the start
        return
    await self._fetch_news()
```

`self._started` is set to `False` in `__init__`.

| Argument | Default | Meaning |
|---|---|---|
| `id` | required | Name in the log |
| `seconds` | required | Pause between two runs, a whole number above 0. Write the number itself: `neko-plugin check` rejects a variable |
| `auto_start` | `True` | `False` means that it never runs. There is no way to start it later |
| `permissions` | `None` | See [Narrow one entry or tool](./permissions#narrow-one-entry-or-tool) |
| `name`, `description`, `metadata` | | Stored only |

- The method must be `async def`. It gets no arguments, and the return value is ignored.
- The first run comes right after `startup`.
- The pause starts when a run ends. Two runs of one timer never overlap.
- If a run raises, the error is logged and the next run still comes.
- A run has no time limit. Give your network calls one.
- A timer may run at the same time as an entry. [Protect shared data](./runtime-model#protect-data-you-share).
- A timer does not run while the plugin sleeps.

## @custom_event

A method that another plugin can call, but that is not listed in the plugin manager and not offered to the Agent. If you do not need that, use [`@plugin_entry`](./entries). It is easier to test.

```python
@custom_event(event_type="sync", id="refresh")
async def refresh(self, source: str = "", **_):
    return Ok({"refreshed": True})
```

The other plugin calls it like this:

```python
result = await self.plugins.call_event("my_plugin:sync:refresh", {"source": "diary"})
```

- The method must be `async def`. Arguments arrive by name and are not checked. An unknown argument raises `TypeError`, so keep `**_`.
- The caller gets `Ok` or `Err`, as with [`call_entry`](./sdk-reference#call-another-plugin). It waits 10 seconds unless it passes `timeout=`.
- Choose any `event_type` except `plugin_entry`, `lifecycle`, `message` and `timer`.
- `auto_start=True` together with `trigger_method="auto"` runs the method once after `startup`, without arguments. `trigger_method` has no other effect.
- `@on_event(event_type=..., id=...)` is the general form of this decorator. There, `auto_start=True` alone is enough for that run.
- A plugin with a custom event cannot [start on demand](./runtime-model#start-on-demand).

## @quick_action

Offers an entry as a button in the chat toolbar. The user pins the plugin there, clicks it and sees its quick actions.

```python
@plugin_entry(id="roll", name="Roll a die", description="Roll one die.", llm_result_fields=["summary"])
@quick_action(icon="play", priority=10)
async def roll(self, **_):
    return Ok({"summary": f"You rolled {random.randint(1, 6)}."})
```

- Put it below `@plugin_entry`.
- Only entries without a required parameter appear.
- The label is the entry's `name`. A higher `priority` comes first.
- `icon` is one of `bolt`, `star`, `puzzle`, `sliders`, `gear`, `search`, `external`, `link`, `music`, `palette`, `play`, `watch`, `export`, `translate`, `choices`, `screenshot`, `image-add`, `props`. Anything else, also an emoji, shows `bolt`.
- After the click, the user sees the text under `summary`, `message`, `text`, `title` or `result` in your result, up to 400 characters. After 20 seconds without a result it says "Running in the background", and the result is not shown there.
- `@plugin_entry(quick_action=True)` does the same without icon and priority.
- It does not change when the Agent uses the entry.

To choose what a click on the pinned plugin does, see [`[plugin.toolbar]`](./plugin-toml#plugin-toolbar).

## Accepted but never run

N.E.K.O accepts these without an error, but they do nothing. Do not use them.

| Code | Use instead |
|---|---|
| `@message(...)` | Watch [conversations](./sdk-reference#conversations). Another plugin cannot call the method either |
| `@before_entry`, `@after_entry`, `@around_entry`, `@replace_entry`, `@hook` | Put the code in the entry, or in a method that the entry calls |
| `@lifecycle(id="reload")` | `shutdown` and `startup`. A reload runs both |
| `auto_start=True` in `@plugin_entry` | `@lifecycle(id="startup")`. The entry itself works, but it never runs by itself |
| `@timer_interval(auto_start=False)` | Leave out `auto_start` |

Remove old entry hooks. They never run, but they still count when you [narrow permissions](./permissions#narrow-one-entry-or-tool).

## Short form: `plugin.*`

`from plugin.sdk.plugin import plugin` gives the same decorators under shorter names: `@plugin.entry`, `@plugin.lifecycle`, `@plugin.timer`, `@plugin.custom_event` and `@plugin.event`. The arguments are the same.
