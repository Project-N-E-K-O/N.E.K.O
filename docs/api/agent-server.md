# Agent Server API

**Default address:** `http://127.0.0.1:48915`

**Configuration:** `TOOL_SERVER_PORT`

The agent server is an internal loopback service. It owns the NekoPower host (task brain, task agents, capability gateway), the task view shown in the HUD, the built-in keyboard-and-mouse and dual-track browser tools, and the embedded plugin service. The main server exposes the supported browser-facing subset under `/api/agent`; callers outside the local process group should use that proxy instead of these routes.

Main and Agent use HTTP for control and queries and ZeroMQ for events in separate processes. In [merged mode](/architecture/three-servers), eligible requests go directly to the same ASGI routes and the event bridges deliver locally.

## HTTP endpoint inventory

| Method | Path | Contract |
|---|---|---|
| `GET` | `/health` | N.E.K.O health fingerprint plus current agent flags |
| `GET` | `/agent/flags` | Current master/sub-feature flags |
| `POST` | `/agent/flags` | Partially update `computer_use_enabled`, `browser_use_enabled`, `headless_browser_enabled`, `user_plugin_enabled`; needs `X-CSRF-Token` |
| `GET` | `/agent/state` | Authoritative revision, flags, capabilities, notification, and active tasks |
| `POST` | `/agent/command` | `set_agent_enabled`, `set_flag`, `set_task_hud_visible`, or `refresh_state` command; needs `X-CSRF-Token` |
| `GET` | `/computer_use/availability` | Keyboard-and-mouse readiness and reasons |
| `GET` | `/browser_use/availability` | Visible browser readiness and reasons |
| `GET` | `/headless_browser/availability` | Silent headless browser readiness and reasons |
| `GET` | `/builtin/activity` | Which commission(s) occupy the keyboard and mouse or visible browser right now (omits `headless_browser`) |
| `POST` | `/builtin/stop` | Stop the commission(s) occupying `keyboard_mouse`, `browser`, or `headless_browser` (or all three when `group` is omitted) |
| `GET` | `/builtin/browser/settings` | Which browser the browser tools use and how, with the browsers found on this machine |
| `POST` | `/builtin/browser/settings` | Change those settings |
| `POST` | `/nekopower/dispatch` | Hand one sentence of the main dialogue to the task brain; returns the receipt of its first round |
| `POST` | `/nekopower/query` | Ask what is under way or whether something can be done; no model is called |
| `GET` | `/nekopower/brief` | One line per task under way, for a new dialogue session's opening prompt |
| `POST` | `/nekopower/system_resume` | Notify schedulers and reset stale external HTTP pools after OS wake/unlock; does not lazily construct the host |
| `GET` | `/tasks` | List tasks under way and those that ended in the last five minutes |
| `GET` | `/tasks/{task_id}` | Read one task; unknown task returns `404` |
| `POST` | `/tasks/{task_id}/cancel` | Stop one task; unknown task returns `404`, an already ended one returns `success: false` with its `status` |
| `POST` | `/api/agent/tasks/{task_id}/complete` | Completion callback for a plugin's deferred result |
| `POST` | `/admin/control` | Administrative control; `action: "end_all"` stops every task under way; any other action needs `X-CSRF-Token` |
| `POST` | `/notify_config_changed` | Internal notification after model/API configuration changes |

The task object returned by `/tasks` is described under "Task object" in [Agent API](/api/rest/agent). Its fields may grow.

`/api/agent/tasks/{task_id}/complete` and `/notify_config_changed` are process-internal. `/admin/control` and the `/nekopower/*` routes must not be exposed to an untrusted network.

The routes above that need `X-CSRF-Token` do not ask for it when Agent Server was started with neither `NEKO_INSTANCE_ID` nor `NEKO_AUTOSTART_CSRF_TOKEN`, as when the servers are started one by one from source; they then refuse requests that come straight from a browser. The launcher, the desktop app, and Docker always give it one.

## NekoPower routes

The first three routes are called by the main server on the same machine on behalf of the main dialogue model and are not proxied to the browser; `POST /nekopower/system_resume` is called by the local main server proxy (`POST /api/agent/system_resume`) when the OS resumes from sleep or unlock.

### `POST /nekopower/dispatch`

Body: `{"text":"...","lanlan_name":"...","user_text":"...","conversation_id":"...","language":"..."}`. `text` is the sentence the model passed to its `dispatch_task` tool and `lanlan_name` is the character; both are required (`400` otherwise). `user_text` is the user's own words of that turn, which plugin entries receive as `_ctx.latest_user_request`.

The response is `{"success":true,"kind":"...","reason":"...","text":"...","commission_id":"...","model_calls":0}`. `text` is the receipt as the model reads it. `kind` is one of `accepted`, `received` (the first round outlasted one second; the conclusion follows as a report), `duplicate`, `no_capability`, `stopped`, `told`, `answered`, `ambiguous`, `nothing_active`, or `unclear_answer`. For `no_capability`, `reason` is `disabled`, `not_installed`, `not_enabled`, `denied`, or `no_match`. The call returns after the first round; the work itself continues in the background.

### `POST /nekopower/query`

Body: `{"text":"...","lanlan_name":"...","language":"..."}`; `lanlan_name` is required. The response is `{"success":true,"text":"...","can_do":true|false|null}`. `can_do` is `null` when the question was about progress, or when it cannot be answered without a model.

### `GET /nekopower/brief`

Query: `lanlan_name`, optional `language`. Returns `{"success":true,"lines":[...]}`, one line per commission of that character that is queued, being worked on, or waiting for the user. The list is empty when the master switch is off.

### `POST /nekopower/system_resume`

Body: optional `{"buffer_seconds": <number>}` (clamped to `0..600`; non-numeric values or booleans return `400`). Notifies active wake and Cron schedulers that the OS resumed from sleep/lock and resets the shared external HTTP client pool so subsequent outbound calls open fresh sockets. Uses `peek_host()`, so it never lazily builds the host if none is active: returns `{"success":true,"host_active":true,...}` when the host is initialized or `{"success":true,"host_active":false}` otherwise.

## Built-in tool routes

These routes concern the keyboard-and-mouse tools, visible browser tools, and silent headless browser tools that task agents call. The main server proxies all of them under `/api/agent`.

### `GET /computer_use/availability`, `GET /browser_use/availability`, and `GET /headless_browser/availability`

All three answer `{"enabled":true,"ready":true|false,"reasons":[...],"provider":"nekopower"}`; the keyboard-and-mouse answer also carries `model`. While the agent model is not configured, the answer is only `{"ready":false,"reasons":[...]}`.

- Keyboard and mouse are ready when the agent model is configured (address, model and key filled in) and input can be sent on this machine. The model is not sent any request to find this out: a key that is wrong, or an account with no quota left, shows when a task agent first uses the model, and that task fails with the reason. When input cannot be sent, `reasons` carries one of the `AGENT_PYAUTOGUI_*` codes, for example `AGENT_PYAUTOGUI_DISPLAY_UNAVAILABLE` on a machine without a display.
- Both browser tracks (`browser_use` and `headless_browser`) are ready when the agent model is configured and a usable browser is installed; as above, the model is not asked anything for it. No browser comes with the application; when no Chrome, Edge, Brave, or Chromium is found, `reasons` is `["AGENT_BROWSER_NOT_FOUND"]`, and when the search itself fails, `["AGENT_BROWSER_CHECK_FAILED"]`. The search is a few file checks and its answer is kept for 30 seconds.

### `GET /builtin/activity`

Returns `{"activity":[...]}` with one item per active occupation of `keyboard_mouse` or visible `browser`, and an empty list when neither is in use (`headless_browser` runs silently with no overlay banner and is intentionally omitted). An item is `{"group":"keyboard_mouse"|"browser","state":"started","commission_id":"...","window":null}`. For the visible browser, `window` is `{"browser":"...","pid":...,"window_id":...,"bounds":{...}}` once the window being driven is known; `pid` is the browser process the window belongs to, as the browser itself reports it; when the browser does not report it, it is the process the application started, or `null` when there is none. For the keyboard and mouse `window` is always `null`, since the whole desktop is meant. The items have the shape of the `builtin_activity` events, so a display that starts late can catch up.

### `POST /builtin/stop`

Body: optional `{"group":"keyboard_mouse"}`, `{"group":"browser"}`, or `{"group":"headless_browser"}`; without `group`, all three groups are stopped. An unknown group returns `400`. The response is `{"success":true,"stopped":["<commission id>", ...]}`, and the list is empty when nothing was occupied. Stopping does what `POST /tasks/{task_id}/cancel` does for that commission: the status is written first, the call under way is cancelled, and the desktop or the browser is freed.

The body may also carry `commission_id`, the commission the stop is meant for (the `builtin_activity` events carry it). With it, a group is stopped only when that commission is the one occupying it. A group occupied by another commission is left alone, and the response then has `not_stopped`: `[{"group":"browser","commission_id":"<the commission occupying it>"}, ...]`, an empty list when there is none. A stop request can be delayed on its way; by the time it arrives, the commission it was meant for may have ended and another may be using the group, and `commission_id` keeps that one from being stopped by mistake. Without `commission_id`, or with it set to `null`, the behaviour and the response are unchanged. Any other value that is not a non-empty string (an empty string, a number, a list) returns `400`.

### `GET /builtin/browser/settings`

Returns `{"settings":{"mode":"own_profile","executable":null,"headless":false},"modes":["own_profile","attach"],"browsers":[{"kind":"chrome","name":"Google Chrome","executable":"..."}]}`. `settings` is the content of `<data root>/nekopower/browser.json`, or the defaults when there is no file. `browsers` lists the browsers found on this machine, the preferred one first.

| Field | Meaning |
|---|---|
| `mode` | `own_profile` (default): start the user's browser with a profile directory of its own, `<data root>/nekopower/browser_profile`. `attach`: drive the browser the user is already using; needs Chrome 144 or later with remote debugging switched on at `chrome://inspect/#remote-debugging` |
| `executable` | Path of a browser to use instead of the one found; `null` searches |
| `headless` | Start the browser without a window; applies to `own_profile` only |

### `POST /builtin/browser/settings`

Body: any of `mode`, `executable`, and `headless`; a field that is left out keeps its value. An unknown `mode`, or an `executable` that is not an existing file, returns `400`. The response is the same object as for `GET`, with `"success":true` added. When the saved settings differ from the ones before, a browser that the tools started is closed, so the next call starts one with the new settings; when they are the same, it is left as it is.

## ZeroMQ event plane

Addresses are loopback-only and can be overridden by the corresponding `NEKO_ZMQ_*_PORT` environment variables.

| Socket | Default address | Type | Direction |
|---|---|---|---|
| Session events | `tcp://127.0.0.1:48961` | PUB/SUB | Main → Agent |
| Task and status events | `tcp://127.0.0.1:48962` | PUSH/PULL | Agent → Main |
| Reliable turn-check queue | `tcp://127.0.0.1:48963` | PUSH/PULL | Main → Agent |

Events include session lifecycle/intent-restore signals, turn-check requests and their acknowledgements, task updates, task results, proactive messages, agent status snapshots, and `builtin_activity` (a commission began or stopped occupying the keyboard and mouse or the visible browser). Reports about a commission are stored in the host's outbox before they are sent and are retried until the bridge takes them. Event payloads are internal and versioned with the main/agent pair; they are not a public plugin wire protocol.

## What carries out the work

| Part | Current role |
|---|---|
| Plugin entries | Called directly by the task brain when one entry can finish the task, through the plugin service's `/runs` protocol |
| Task agents | Execution sessions for tasks that need several steps (shown to the user as familiars); they run in the built-in agent runtime (`nekopower/runtime/`) |
| Capability gateway | Loopback MCP service through which task agents call plugin entries, MCP tools, and the built-in tools |
| Keyboard-and-mouse, dual-track browsers | Three groups of built-in tools (`nekopower/builtin/`) that a task agent calls one step at a time from its own loop: `computer` for the keyboard and mouse (with Windows UIA `ui_tree`/`uid` and `region` screenshot cropping), seventeen `browser_*` tools for the visible browser, and seventeen `headless_*` tools for the silent headless browser over the debugging protocol. Only task agents can call them |

MCP servers are configured in the `mcp_adapter` plugin under `plugin/plugins/mcp_adapter/`; the gateway serves their tools to task agents.

See [Agent System](/architecture/agent-system) for the architecture and [Agent API](/api/rest/agent) for the main-server proxy.
