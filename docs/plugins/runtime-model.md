# How a plugin runs

This page says where your code runs, how long it may take, and when it is stopped. Read it before you write slow code, a timer, background work, or a `startup` or `shutdown` handler. An [entry](./entries) is a method that the user, the Agent or another plugin can call. A [chat tool](./tool-calling) is one that the character calls while she talks.

## The short version

```python
import asyncio
from pathlib import Path

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


def count_lines(path: Path) -> int:
    with path.open("rb") as file:
        return sum(1 for _ in file)


@neko_plugin
class DiaryPlugin(NekoPluginBase):
    @plugin_entry(
        id="count_lines",
        description="Count the lines in the saved diary.",
        timeout=60.0,
        llm_result_fields=["summary"],
    )
    async def count_diary_lines(self, **_):
        path = self.data_path("diary.txt")
        if not path.is_file():
            return Err(SdkError("There is no diary yet."))
        lines = await asyncio.to_thread(count_lines, path)
        return Ok({"summary": f"The diary has {lines} lines."})
```

- Slow normal functions go through `asyncio.to_thread`. Never call them directly in an `async def`.
- Set `timeout=` on every entry that can take more than a few seconds.
- Create HTTP clients and sessions inside the call that uses them.
- Do not change things that belong to the whole process, such as `os.environ` or the working directory.
- Save data when it changes. Everything in memory is lost when the plugin stops.

## Where your plugin runs

Your plugin runs outside the main program, in one of two ways. N.E.K.O chooses. Your code must work in both.

| | Own process | Shared worker |
|---|---|---|
| What it is | A Python process for your plugin alone | One Python process for several plugins, with one event loop for all of them |
| Who gets it | Plugin forge projects, packages you import, and every plugin on the list below | Plugins installed from the Market, and everything in `plugin/plugins` of a source checkout |

So a plugin you develop in the Plugin forge has its own process, and the same plugin from the Market usually shares one. To try the shared worker before you publish, run the plugin from `plugin/plugins` of a [source checkout](./quick-start). **Plugins > Runtime** shows where each plugin runs.

A plugin always gets its own process if one of these is true:

- `isolation = "dedicated"` is set.
- It has a `vendor/` folder or a `uv.lock`.
- It contains native files (`.pyd`, `.so`, `.dll`, `.dylib`), or imports `ctypes`, `cffi` or `cython`.
- It has a [local HTTP service](./static-ui#local-http-service).
- It changes process-wide state: `os.environ`, `sys.path`, `sys.modules`, `sys.stdout`, the working directory, or signal handlers. Reading them is fine.
- It uses `exec`, `eval`, `compile` (not `re.compile`) or `__import__`, or calls `importlib.import_module` with a name that is not written out as a string.
- It uses `asyncio.create_subprocess_exec` or `asyncio.create_subprocess_shell`, the same methods of an event loop, or `from asyncio import *`.
- Its source cannot be checked: a syntax error, more than 200 Python files, or a file over 1 MiB.

Apart from a syntax error, nothing here is wrong. It only costs more memory. `neko-plugin check` [tells you](./cli-reference#advisory-and-runtime-hints) when your files or your code cause it. The user can also give any plugin its own process under **Plugins > Runtime**.

To ask for your own process, add one line to `[plugin]` in `plugin.toml`:

```toml
[plugin]
# id, name, version, entry ...
isolation = "dedicated"
```

Use it if your plugin computes for minutes at a time, starts other programs, or uses a library that changes process-wide state. The default is `auto`. `shared` is accepted but does the same as `auto`.

## Event loops and blocking calls

An event loop runs `async` code. It runs one piece at a time and switches to another piece only at an `await`. Which loop runs your code depends on where the plugin runs:

| Code | In its own process | In a shared worker |
|---|---|---|
| Import and `__init__` | No loop is running | Runs on the shared loop and blocks it. `asyncio.run()` raises an error here |
| `startup`, `unfreeze`, `shutdown` | A new loop for each, closed when the handler returns | The shared loop |
| Entries, chat tools, custom events, panel data, `config_change`, `can_freeze`, `freeze` | One loop that lives until the plugin stops | The shared loop |
| `@timer_interval` | A thread for each timer, with a new loop for each run | A task on the shared loop |

The rules below hold in both cases.

### Do not block the loop

A blocking call inside an `async def` stops everything on that loop: your other entries, your panel, and even the request to stop the plugin. No timeout can end it.

In a shared worker, the other plugins stop too. One block of about a second, or three of about 0.2 seconds within a minute, is enough for N.E.K.O to act: it restarts your plugin in its own process. The plugin stays there until its version changes.

Typical blocking calls: `time.sleep`, `requests`, `urllib`, `subprocess.run`, `sqlite3`, large files, long calculations.

| Instead of | Write |
|---|---|
| `time.sleep(1)` | `await asyncio.sleep(1)` |
| `requests.get(url)` | an async client such as `httpx.AsyncClient` |
| `subprocess.run(command)` | `await asyncio.to_thread(subprocess.run, command, timeout=30)` |
| any other slow function | `await asyncio.to_thread(function, argument)` |

- A function in `asyncio.to_thread` cannot be cancelled. After a timeout it goes on until it returns, so give it a limit of its own. If it still runs when the plugin is stopped, your `shutdown` handler may not run.
- To start a program, prefer `asyncio.to_thread(subprocess.run, ...)`. `asyncio.create_subprocess_exec` and `asyncio.create_subprocess_shell` raise `NotImplementedError` in a shared worker on Windows, so a plugin that uses them gets its own process. N.E.K.O looks only at your code: if a library uses them, set `isolation = "dedicated"`.

Two messages in the log point to a blocked loop:

- `Plugin event-loop stall`: the loop was blocked for more than 5 seconds while the named entry was running. Another entry can be the cause.
- `Sync call '...' invoked inside handler`: you called the blocking form of an SDK method. Await the async form.

### Do not keep async objects for later

An HTTP session, `asyncio.Queue`, `asyncio.Event` or `asyncio.Lock` belongs to the loop it was first used on. In its own process, the loop of `startup` is closed when `startup` returns. Using the object later fails with `Event loop is closed` or a message about a different loop. Open it in the call that needs it:

```python
async with httpx.AsyncClient(timeout=20.0) as client:
    response = await client.get(url)
```

`httpx` is a third-party package. [Declare it](./project-python-packages) like any other.

### Protect data you share

Entries run at the same time. At every `await`, another call can run. A timer or a thread of yours can run at any moment.

- Use `threading.Lock` for data that a timer or a thread also touches. Hold it only for a moment, and never across an `await`.
- `asyncio.Lock` protects entries only from each other.

### Background work

| You need | Use |
|---|---|
| Something every few minutes | [`@timer_interval`](./decorators#timer-interval) |
| One long job that a call starts | `asyncio.create_task` in the entry, and return at once |
| A connection that stays open | A thread of your own, started in `startup` and ended in `shutdown` |

Do not call `asyncio.create_task` in `startup` for lasting work. In its own process, the task is cancelled when `startup` returns.

A long job. `self._jobs` is a `set()` made in `__init__`. It keeps the task alive:

```python
@plugin_entry(
    id="render",
    description="Render the weekly report. She says when it is ready.",
    llm_result_fields=["summary"],
)
async def render(self, _ctx: dict | None = None, **_):
    character = (_ctx or {}).get("lanlan_name")
    task = asyncio.create_task(self._render(character))
    self._jobs.add(task)
    task.add_done_callback(self._jobs.discard)
    return Ok({"summary": "Started. It takes a few minutes."})
```

`_render` reports the result with [`push_message`](./push-message) and `target_lanlan=character`. Catch and log errors in it: nobody waits for the task. It is cancelled when the plugin stops. If your plugin [goes to sleep when idle](#start-on-demand), add a `can_freeze` handler that says no while `self._jobs` is not empty.

A connection that stays open:

```python
import asyncio
import threading

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class FeedPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._headline = ""

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        self._thread = threading.Thread(target=self._run, name="feed", daemon=True)
        self._thread.start()

    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 1.0)

    def _run(self):
        try:
            asyncio.run(self._listen())
        except Exception:
            self.logger.exception("The feed connection ended")

    async def _listen(self):
        # Open the connection here, on the loop that uses it.
        while not self._stop.is_set():
            with self._lock:
                self._headline = "No news yet."
            await asyncio.sleep(0.5)

    @plugin_entry(
        id="latest",
        description="Tell the latest headline.",
        llm_result_fields=["headline"],
    )
    async def latest(self, **_):
        with self._lock:
            return Ok({"headline": self._headline})
```

- The thread must end within a second after `shutdown` sets the event. If it is still alive in a shared worker, N.E.K.O restarts that worker and moves your plugin to its own process.
- Inside the thread you can await SDK calls on your own loop. `push_message` is a normal call and works from any thread.
- A timer or a thread has no `_ctx`. To address the right character, save `_ctx.get("lanlan_name")` in an entry first.

## Timeouts

| What | Limit | How to change it |
|---|---|---|
| Start: import, `__init__`, `startup` and `unfreeze` together | 10 s | `[plugin_runtime]` `timeout`, up to 300 |
| Entry without `timeout=`, called by the user or the Agent | 300 s | `@plugin_entry(timeout=...)` |
| Entry called by another plugin | The caller's `timeout=`: 10 s by default, 60 s at most. The entry's own `timeout=` applies if it is shorter | `call_entry(..., timeout=...)` |
| Chat tool | 30 s | [`@llm_tool(timeout=...)`](./tool-calling#limits), up to 300 |
| Data for a panel, `@ui.context` | About 4 s | - |
| One run of a timer | None | Set a limit in your code |
| `can_freeze` | 5 s | - |
| `freeze` with saving the state | About 1.5 s | - |
| Stop: ending running calls, then `shutdown` | About 1.5 s | - |

`@plugin_entry(timeout=0)` removes the limit for calls from the user and the Agent. Then nothing ends a call that hangs, except the user. A call from another plugin keeps the caller's limit. A Hosted UI panel and a [chat card](./chat-cards#work-that-takes-minutes) also have [a limit of their own](./hosted-ui#time-limits).

At the limit, your method is cancelled at its current `await`, and the caller gets an error. The same happens when the user cancels a task.

- Clean up in `finally`.
- Let `asyncio.CancelledError` pass. If you catch it and return a value, the call counts as a success.
- A call your entry makes to N.E.K.O or to another plugin cannot last longer than the entry itself.

Only the caller waits. Other calls to your plugin run at the same time, as long as your code [does not block](#do-not-block-the-loop).

For work that takes minutes, start a [background job](#background-work) and return at once.

## Starting, stopping and crashes

### Start

1. Your module is imported.
2. `__init__` runs.
3. Saved [`__freezable__` attributes](./storage#state-kept-across-a-freeze) are put back.
4. `startup` runs, then `unfreeze` if step 3 found something.
5. Timers run for the first time, and entries can be called.

Keep the module top level and `__init__` light. N.E.K.O may also import your module in another process, only to read its entries. So do not open connections, start threads or write files at the top level of a module.

| What goes wrong | What happens |
|---|---|
| The import or `__init__` raises | The plugin does not start |
| `startup` raises | `startup_failure` decides, see below |
| The time limit is over | The plugin is stopped: `startup timed out after 10.0s` |

`startup_failure` in `[plugin_runtime]` has three values:

- `warn` (default): the plugin runs without what `startup` prepared, and the start is marked as degraded.
- `ignore`: the same without the mark.
- `fail`: the plugin is stopped, and `shutdown` does not run.

Returning `Err(...)` from `startup` changes nothing. Raise an exception to report a failure.

### Stop

1. Running calls and background tasks are cancelled. Timers start no new run.
2. `shutdown` runs.
3. The process ends, or the plugin is removed from the shared worker.

All of this has about 1.5 seconds. Then the plugin is ended by force. After a crash, `shutdown` usually does not run at all. So do not save important data there.

**Reload** is a stop followed by a start with the new code. For a Plugin forge project, N.E.K.O first checks `plugin.toml` and the Python syntax. If that fails, the old version keeps running. Any other error, for example a failed import, leaves the plugin stopped.

### What is kept

| | After a reload, a stop or a crash | After [sleeping](#start-on-demand) |
|---|---|---|
| Attributes of `self`, module variables, caches | Lost | Lost |
| Attributes named in [`__freezable__`](./storage#state-kept-across-a-freeze) | As last saved. Needs `backend = "file"` and a `persist_mode` | Kept. Needs `backend = "file"` |
| `self.store`, `self.db`, files in `self.data_path()` | Kept | Kept |

The saved `__freezable__` state is deleted once it has been put back. A stop before the next save loses it, so it does not replace the [store](./storage#key-value-store).

### Crash

An exception in an entry or a timer is not a crash. The call fails, or the error is logged, and the plugin goes on.

A crash is the end of the process, for example through `sys.exit()` or an error in native code. Never call `sys.exit()` or `os._exit()`.

- In its own process, a crashed plugin stays stopped until the user starts it. A plugin that [starts on demand](#start-on-demand) starts again at its next call.
- In a shared worker, a crash takes down every plugin in it. N.E.K.O starts them all again. A plugin that was alone in the worker, or is suspected for the second time, moves to its own process.

## Start on demand

A plugin that only answers calls does not have to run all the time. It can wait without using memory, start at the first call, and go to sleep again later. Set this in [`config.example.toml`](./plugin-toml#plugin-runtime):

```toml
[plugin_runtime]
auto_start = true
activation = "on_demand"
idle_freeze_seconds = 300
```

| Key | Default | Meaning |
|---|---|---|
| `activation` | `"always"` | `"on_demand"`: do not start with N.E.K.O. The plugin shows **Standby** and starts at the first call |
| `idle_freeze_seconds` | not set | Put the plugin to sleep after this many seconds without a call, from 10 to 86400. Not set: once started, it keeps running |

`config.example.toml` is copied only once, so keys you add later reach neither your users nor your own copy. See [Where a value comes from](./storage#where-a-value-comes-from).

The user can overrule `activation` under **Plugins > Runtime**.

All of this must be true. Otherwise both keys are ignored without a message, and the plugin starts and runs like any other:

- `auto_start = true`, and the user has allowed the plugin to start with N.E.K.O.
- It is a `plugin`, not an adapter, and not a Plugin forge project.
- It has no [TSX panel or guide](./hosted-ui) and no [local HTTP service](./static-ui#local-http-service).
- It has no chat tools (`@llm_tool`, `register_llm_tool`) and no custom events, and it does not use [`ctx.reply_tail`](./reply-tail).
- It has at least one entry that is not created at run time, and every entry publishes a schema with `properties`. N.E.K.O builds such a schema for you. If you write `input_schema` yourself, include `properties`.
- It has at most 200 Python files, and all of them can be parsed.

On standby, nothing of the plugin runs: no timer, no bus subscription, no background task. This is also true after N.E.K.O starts, until the first call.

- **It wakes up** when an entry is called, when another plugin starts that [needs one of its entries](./plugin-toml#plugin-dependency), when the user starts it, or at a time it asked for.
- **It does not wake up** from a click on a button of a [chat card](./chat-cards). If the user stopped it, a call does not start it either.
- **After an update** that adds something which cannot wait, such as a chat tool or a panel, N.E.K.O starts the plugin by itself within about 10 seconds.
- **It is idle** while no call is running and no new call comes in. Timers, pushes and background jobs do not count as calls, so they do not keep it awake. If you have those, add a [`can_freeze`](./decorators#sleep-and-wake-up) handler. It can say no, or ask to be woken at a certain time.

Waking up is a full start, so the first call takes longer. The handlers run in this order: `can_freeze` (twice), `freeze`, saving the state, `shutdown`. Later: `startup`, then `unfreeze`.

## Hot reload while developing

From a source checkout, N.E.K.O can reload your plugin each time you save:

::: code-group

```powershell [Windows]
$env:NEKO_PLUGIN_HOT_RELOAD = "true"; uv run python launcher.py
```

```bash [macOS / Linux]
NEKO_PLUGIN_HOT_RELOAD=true uv run python launcher.py
```

:::

- It watches `*.py` and `plugin.toml`, but not in `vendor/`. Other files do not cause a reload.
- It reloads 1.5 seconds after the last change. `NEKO_PLUGIN_HOT_RELOAD_DEBOUNCE` changes this time.
- Only a running plugin is reloaded. A plugin you stopped stays stopped.
- If the manifest or the syntax is broken, the old version keeps running and the log has a warning.
- If the new version fails to start, the plugin is stopped. Your next save tries again.
- A Plugin forge project with **In development** switched on is not watched. Reload it yourself. If a familiar (N.E.K.O's task agent) works on the project, it can do that.

A reload is a full restart. See [what is kept](#what-is-kept).
