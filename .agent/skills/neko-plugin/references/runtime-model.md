# Runtime Model

How N.E.K.O runs a plugin. Read this before writing `startup` or `shutdown`,
timers, background work, or anything that keeps a connection open.

Full page: [How plugins run](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/runtime-model.md).
When this page and the code disagree, the code wins.

## Two Placements

A plugin runs in its own process or in a worker shared with other plugins.

| | Own process | Shared worker |
|---|---|---|
| Who, by default | Plugin forge projects; packages imported from a file; every plugin a rule below excludes | built-in plugins, Market plugins, and plugins in a source checkout's built-in plugin folder |
| Event loops | separate ones: `startup`, the entries, each timer tick, `shutdown` | one loop for all of it, shared with the other plugins |
| Timer | its own thread | a task on the shared loop |
| Task created in `startup` | cancelled when `startup` returns | keeps running until the plugin stops |
| A blocking call | stalls the entries and the panel of this plugin | stalls every plugin in the worker |

The author often tests one placement and the users run the other. Write code
that works in both:

- Never block. In the shared worker, one block of about 1 s, or three of
  200 ms within a minute, moves the plugin to its own process.
- Create async clients, `asyncio.Lock`, `Queue`, and `Event` inside the call
  that uses them (`async with httpx.AsyncClient() as client:`). One created in
  `startup` or in a timer tick may belong to a loop that is already closed.
- Do not assume that a timer runs in another thread, or that it does not.
  Protect state shared with entries with a `threading.Lock` held only for a
  moment, never across an `await`.

A plugin always gets its own process when one of these is true:

- `isolation = "dedicated"` is set in `[plugin]` or `[plugin_runtime]`. Set it for
  long CPU work and for process-wide state.
- It has a `vendor/` folder, a `uv.lock`, or a `[plugin.service]`.
- It contains compiled modules, or imports `ctypes` or `cffi`.
- It changes `os.environ`, `sys.path`, `sys.modules`, `sys.stdout`, the working
  directory, or signal handlers.
- It uses `exec`, `eval`, `compile`, or `__import__`, or calls
  `importlib.import_module` with a name that is not a literal string.
- It uses `asyncio.create_subprocess_exec` or `asyncio.create_subprocess_shell`,
  the same methods of an event loop, or `from asyncio import *`.
- Its source cannot be scanned: a syntax error, over 200 Python files, or a file
  over 1 MiB.

`check` prints `DEV_BLOCKED_FROM_SHARED_*` hints for these. They are information,
not something to fix.

## startup

- `startup`, `freeze`, and `unfreeze` must be `async def`. A sync one is not
  run: the start reports `Lifecycle handler 'startup' must be 'async def'`.
- The whole start has `[plugin_runtime].timeout` seconds (default 10): imports,
  `__init__`, state restore, `startup`, and `unfreeze`. Past that, the plugin is
  stopped. Keep the module top level and `__init__` light, and keep `startup`
  short: read config, validate, return.
- Only a raised exception counts as a startup failure; a returned `Err(...)`
  is ignored. With `[plugin_runtime].startup_failure = "warn"` (default) or
  `"ignore"` the plugin keeps running; with `"fail"` it stops.
- Timers start after `startup` has returned.

## Entries

- Handlers must be `async def`. A sync one fails at call time with
  `Entry must be 'async def'`.
- A blocking call inside an `async def` (`requests.get`, `time.sleep`,
  `subprocess.run`, heavy CPU work, large file I/O) freezes every other entry,
  the panel, and the stop request. The timeout cannot interrupt it. The log
  often, not always, shows `Plugin event-loop stall`. Use an async library or
  `await asyncio.to_thread(blocking_fn, ...)`.
- For a subprocess, use `await asyncio.to_thread(subprocess.run, [...], timeout=30)`.
  `asyncio.create_subprocess_exec` raises `NotImplementedError` in a shared
  worker on Windows. If a library uses it, set `isolation = "dedicated"`.
- On timeout the handler is cancelled. Let `CancelledError` propagate. Work in
  `asyncio.to_thread` keeps running, so give it its own deadline.
- `Err(...)` and uncaught exceptions both reach the caller as a failed call.

| Limit | Value |
|---|---|
| Entry without `timeout=`, called by the user or the Agent | 300 s |
| `self.plugins.call_entry(...)` without `timeout=` | 10 s; any value is capped at 60 s |
| `@plugin_entry(timeout=...)` together with a caller's timeout | the smaller one |
| `@plugin_entry(timeout=0)` | no limit, except that of a calling plugin |
| `@llm_tool` | 30 s, at most 300 s |
| Whole start | 10 s |
| Stop | about 1.5 s |

Set `timeout=` so that a call that hangs fails early. For work that takes
minutes, start the job in the entry and return at once:

```python
@plugin_entry(id="render", description="Render the weekly report.", llm_result_fields=["summary"])
async def render(self, _ctx: dict | None = None, **_):
    character = (_ctx or {}).get("lanlan_name")  # the push below needs it
    task = asyncio.create_task(self._render(character))
    self._jobs.add(task)  # a set() made in __init__; without it the task can vanish
    task.add_done_callback(self._jobs.discard)
    return Ok({"summary": "Started. It takes a few minutes."})
```

`_render` catches and logs its own errors, because nobody waits for it, and
reports the result with `push_message(..., target_lanlan=character)`. It is
cancelled when the plugin stops.

Cross-plugin calls nest at most 16 deep (`CALL_DEPTH_EXCEEDED`). Cycles are not
detected: two plugins that wait for each other wait until the timeout. Calls
made from a timer, a bare thread, or a task that outlives the entry start a new
count.

## Timers

```python
from plugin.sdk.plugin import timer_interval


@timer_interval(id="poll", seconds=60)
async def poll(self):
    ...
```

- `seconds` must be a literal integer above 0. The handler must be `async def`
  and is called without arguments.
- The first tick runs right after `startup`. Ticks never overlap: the period is
  the run time plus `seconds`. A failed tick is logged and the next one runs.
- No timeout applies to a tick. Limit your own network calls.
- `auto_start=False` means the timer never runs; nothing starts it later.
- Timers do not run while an `on_demand` plugin is on standby.
- For a long-lived connection (websocket, stream), start your own thread in
  `startup` that runs its own `asyncio.run(...)`, and end it in `shutdown`, for
  example with a `threading.Event`.

## Other Threads

- Only entry calls carry `_ctx` and the current character. For work that
  continues later, keep `_ctx["lanlan_name"]` and pass it as `target_lanlan=`.
- SDK async calls work from any thread that runs its own loop. `push_message`
  is a plain call and works from any thread.

## shutdown

Running entries and background tasks are cancelled first. All of it has about
1.5 s; then the plugin is ended by force. A crash skips `shutdown`. Save data
when it changes, not here. Use `shutdown` to stop your own threads and close
plain files. A thread that is still alive afterwards makes N.E.K.O restart the
shared worker and move the plugin to its own process.

## Reload, Crash

- Reload loses everything in memory, in both placements. Persist under
  `self.data_path(...)`.
- A crash is the end of the process, not an exception in an entry: that only
  fails the call.
- After a crash, a plugin with its own process stays stopped until the user
  starts it. When a shared worker crashes, N.E.K.O loads its plugins again and
  moves the one it suspects to its own process.
- `auto_start = false` means "started by hand", not "disabled". The entry
  module can still be imported to read metadata: no network calls and no side
  effects at module top level. Never call `sys.exit()`.

## Start on Demand

For a plugin that only answers calls. In `config.example.toml`:

```toml
[plugin_runtime]
auto_start = true
activation = "on_demand"     # default: "always"
idle_freeze_seconds = 300    # 10 to 86400; leave out to never freeze
```

The plugin then waits on standby without running. A call to one of its entries,
by the Agent, the plugin manager, or another plugin, starts it. After
`idle_freeze_seconds` without a call, it is stopped again: `freeze`, then
`shutdown`. The next call is a full new start: `__init__`, `startup`, then
`unfreeze` if saved state was restored.

**Everything in memory is lost** at that stop. Keep values in `self.store`. Small
working state can survive by itself: list the attributes in the class attribute
`__freezable__ = ["count"]` and write `backend = "file"` under `[plugin_state]`
in `plugin.toml`, because the default saves nothing
([State kept across a freeze](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/storage.md#state-kept-across-a-freeze)).

Both keys are ignored without a message for:

- an adapter or a Plugin forge project
- a plugin with a Hosted UI panel or `[plugin.service]`
- a plugin that uses `@llm_tool`, `register_llm_tool`, `@custom_event`, or
  `ctx.reply_tail.register`
- a plugin with an `input_schema` that has no `properties`

It is wrong for a plugin whose timers or background work must keep running: only
calls count as activity.

`@lifecycle(id="can_freeze")` may refuse a freeze: return `True` or `None` to
allow, `False` to refuse, or a dict with `allow`, `reason`, and `wake_at` (an
ISO 8601 time to start again; without an offset it means UTC). It has 5 s; an
exception, a timeout, or another return type refuses. It is asked twice, so it
must not change anything.
