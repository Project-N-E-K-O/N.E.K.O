# Agent API

**Prefix:** `/api/agent`

The main server's browser-facing proxy for the loopback Agent Server. It owns character/session synchronization and remote-deployment safety checks, then forwards runtime operations to `TOOL_SERVER_PORT`. Proxy failures normally return `502`; mutation routes return `501` when the backend is deployed remotely because controlling the server machine would be unsafe.

## State and commands

### `GET /api/agent/flags`

Returns the Agent Server flag snapshot, including the master switch and the four capability switches: keyboard-and-mouse (`computer_use_enabled`), visible browser (`browser_use_enabled`), silent headless browser (`headless_browser_enabled`), and user plugins (`user_plugin_enabled`). A proxy failure returns `502` with `success: false`.

### `POST /api/agent/flags`

Legacy partial flag update. The body is `{"lanlan_name":"...","flags":{...}}`. The route updates the character session and forwards recognized sub-flags. A missing character returns `404`; forwarding failure resets the local flags to a safe disabled state and returns `502`.

### `GET /api/agent/state`

Returns the authoritative Agent Server state snapshot: revision, flags, capabilities, notification state, and the tasks under way (`active_tasks`).

### `POST /api/agent/command`

Preferred mutation entry point. The current commands are:

| Command | Additional fields | Purpose |
|---|---|---|
| `set_agent_enabled` | `enabled`, optional `profile` | Toggle the master switch. Turning it off stops every task under way |
| `set_flag` | `key`, `value` | Toggle one of `computer_use_enabled`, `browser_use_enabled`, `headless_browser_enabled`, `user_plugin_enabled` |
| `set_task_hud_visible` | `value` (boolean), optional `if_unset` (`true`: kept only while nothing is set yet; a main page handing in its old local setting) | Whether the main page shows the task HUD; kept by the agent process (`agent_task_hud.json`) and sent as `task_hud_visible` in the state snapshot (`null` when never set) |
| `refresh_state` | none | Return and broadcast a fresh state snapshot |

`request_id` and `lanlan_name` are optional. Unknown commands or flag keys are rejected by the Agent Server; upstream/proxy failure is reported as `502`.

## Health and capabilities

| Method | Path | Response boundary |
|---|---|---|
| `GET` | `/api/agent/health` | `{"status":"ok","tool":{...}}`; Agent Server unavailable returns `502` and `status: "down"` |
| `GET` | `/api/agent/computer_use/availability` | Keyboard-and-mouse readiness and reasons from the Agent Server: the agent model is configured (address, model, and key filled in; no request is sent to verify reachability or key validity, so an invalid key fails only when a task agent first calls it) and input can be sent on this machine |
| `GET` | `/api/agent/browser_use/availability` | Visible browser readiness and reasons: a usable browser is installed and the agent model is configured (config-only check without probing the model). Without a browser the reason is `AGENT_BROWSER_NOT_FOUND` |
| `GET` | `/api/agent/headless_browser/availability` | Silent headless browser readiness and reasons: same config-only model check, installed browser check, and `AGENT_BROWSER_NOT_FOUND` reason as `browser_use/availability` |
| `GET` | `/api/agent/user_plugin/availability` | Plugin service reachability; unavailable returns `502` |

## Tasks and administration

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/agent/tasks` | List tasks: those under way and those that ended in the last five minutes |
| `GET` | `/api/agent/tasks/{task_id}` | Read one task |
| `POST` | `/api/agent/tasks/{task_id}/cancel` | Stop one task; preserves upstream `404`, uses `504` when the request reached the server but its response timed out. A task that already ended returns `success: false` with its actual `status` |
| `GET` | `/api/agent/questions` | List pending questions and approval prompts (`{"questions":[...]}`), merging Agent Server `/console/questions` with pending `enable_nekopower` cards; proxy failure returns `502` |
| `POST` | `/api/agent/commissions/{commission_id}/answer` | Submit the user's answer to a pending question/approval (forwarded to `/console/commissions/{id}/answer`, or handled locally for `enable_nekopower` cards); returns `409` (`detail.code: "not_taken"`) if stale/already answered, `502` if never delivered, `504` if outcome unknown |
| `POST` | `/api/agent/system_resume` | Forward OS sleep/unlock resume signal (optional `{"buffer_seconds": <0..600>}`) to `/nekopower/system_resume` and reset main-server external HTTP pool; local-only (`501` when deployed remotely). Always returns HTTP `200` with `{"success":true,"agent":{...}}` even when forwarding to the Agent Server fails or is rejected (`agent.success` is `false` with `status_code` or `error`); callers must check `agent.success` instead of expecting `502` |
| `POST` | `/api/agent/admin/control` | Forward administrative control such as `{"action":"end_all"}`, which stops every task under way; local-only |

### Task object

A task is the HUD's view of one commission in the NekoPower ledger. `GET /api/agent/tasks` returns `{"tasks":[...]}`; the same object appears in `active_tasks` of the state snapshot and in `agent_task_update` WebSocket messages.

| Field | Meaning |
|---|---|
| `id` | Commission ID |
| `status` | `queued`, `running`, `waiting_user`, `completed`, `blocked`, `failed`, or `cancelled` |
| `type` | `user_plugin` (a plugin entry called directly), `task_agent` (a task agent is working on it; the interface calls it a familiar), or `task` (filed, not yet decided who takes it) |
| `start_time`, `end_time` | ISO timestamps; `end_time` is present once the task has ended |
| `params` | `description` (title) and `instruction` (the sentence that was dispatched); `user_plugin` tasks add `plugin_id`, `entry_id`, and `plugin_name` |
| `lanlan_name` | Character the task belongs to |
| `error` | Reason, on `failed`, `blocked`, and `cancelled` tasks |
| `question`, `sub_questions` | `question` is present while `waiting_user` (`null` otherwise) with the pending question/approval options; `sub_questions` optionally carries pending questions from child task agents |
| `familiar` | Optional `{"session_id","preset","title","level","leveled","reached"}` on `task_agent` tasks, naming the familiar working on it and whether this commission leveled it up |
| `progress`, `stage`, `message`, `step`, `step_total` | Optional progress of a directly called plugin entry |

`waiting_user` means the task waits for the user's answer or approval and still counts as under way. `blocked` means the work has ended without a result because something else is needed first. Fields may be added.

## Keyboard-and-mouse and dual-track browser tools

Keyboard-and-mouse control (`keyboard_mouse`), visible browser control (`browser`), and silent headless browser control (`headless_browser`) are three groups of built-in tools that a task agent calls one step at a time; see [Agent System](/architecture/agent-system). Both browser tracks drive a Chromium-based browser that is installed on the machine (Chrome, Edge, Brave, or Chromium). No browser is shipped with the application and none is downloaded at start.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/agent/builtin/activity` | Which task(s) are using the keyboard and mouse or the visible browser right now (omits silent `headless_browser`) |
| `POST` | `/api/agent/builtin/stop` | Stop the task(s) using `keyboard_mouse`, `browser`, or `headless_browser` (or all three when `group` is omitted) |
| `GET` | `/api/agent/builtin/browser/settings` | Which browser the browser tools use and how, with the browsers found on this machine |
| `POST` | `/api/agent/builtin/browser/settings` | Change those settings |

All four return `501` when the backend is deployed remotely.

### `GET /api/agent/builtin/activity`

Returns `{"activity":[...]}` with one item per active occupation of `keyboard_mouse` or visible `browser`, and an empty list when neither is in use (`headless_browser` runs silently with no overlay banner and is omitted):

```json
{"group": "browser", "state": "started", "commission_id": "...", "window": null}
```

| Field | Meaning |
|---|---|
| `group` | `keyboard_mouse` (the whole desktop) or `browser` (visible browser) |
| `state` | `started` in this response; `started` or `ended` in the WebSocket message below |
| `commission_id` | The task that occupies the group; the same value as the task's `id` |
| `window` | For the visible browser, `{"browser","pid","window_id","bounds"}` once the window being driven is known, otherwise `null`. `pid` is the browser process the window belongs to, as the browser itself reports it; when the browser does not report it, it is the process the application started, or `null` when there is none. Always `null` for the keyboard and mouse |

A proxy failure returns `502` with an empty `activity` list and an `error`.

The main server sends the same object to every connected page as a WebSocket message, `{"type":"agent_builtin_activity","activity":{...}}`, when a task begins or stops using `keyboard_mouse` or visible `browser`. `started` can arrive more than once for one use: the browser is started by the task's first call, so the message is repeated when the window is first known and when it has moved. `ended` is sent when the task agent's run is over, when the task ends or fails, when it starts waiting for the user, and when it is stopped. The page keeps the latest object in `window._agentBuiltinActivity[group]` and dispatches a `neko-agent-builtin-activity` DOM event whose `detail` is the object; it draws nothing itself.

### `POST /api/agent/builtin/stop`

Body: optional `{"group":"keyboard_mouse"}`, `{"group":"browser"}`, or `{"group":"headless_browser"}`; without `group`, all three groups are stopped. The response is `{"success":true,"stopped":["<task id>", ...]}`, with an empty list when nothing was in use. It does what `POST /api/agent/tasks/{task_id}/cancel` does for the task that occupies the group. An unknown group returns `400`; `504` means the request reached the Agent Server but its response timed out.

The body may also carry `commission_id`, the task the stop is meant for; it is the value in the `agent_builtin_activity` messages. With it, a group is stopped only when that task is the one using it. A group that another task is using is left alone, and the response then has `not_stopped`: `[{"group":"browser","commission_id":"<the task using it>"}, ...]`, an empty list when there is none. A stop request can be delayed on its way; by the time it arrives, the task it was meant for may have ended and another may be using the group, and `commission_id` keeps that one from being stopped by mistake. Without `commission_id`, or with it set to `null`, the behaviour and the response are unchanged. Any other value that is not a non-empty string (an empty string, a number, a list) returns `400`.

### `GET /api/agent/builtin/browser/settings`

```json
{
  "settings": {"mode": "own_profile", "executable": null, "headless": false},
  "modes": ["own_profile", "attach"],
  "browsers": [{"kind": "chrome", "name": "Google Chrome", "executable": "..."}]
}
```

`browsers` lists what was found on this machine, the preferred one first; `kind` is `chrome`, `edge`, `brave`, `chromium`, or `custom`.

| Setting | Meaning |
|---|---|
| `mode` | `own_profile` (default): the user's browser is started with a profile directory of its own under the data root (`nekopower/browser_profile`), so sites are logged into there once. `attach`: the browser the user is already using is driven; this needs Chrome 144 or later, the user switches remote debugging on at `chrome://inspect/#remote-debugging`, and the browser asks for approval at each connection |
| `executable` | Path of a browser to use instead of the one found; `null` searches |
| `headless` | Start the browser without a window; applies to `own_profile` only |

### `POST /api/agent/builtin/browser/settings`

Body: any of `mode`, `executable`, and `headless`; a field that is left out keeps its value. The response is the object above with `"success":true` added. An unknown `mode`, or an `executable` that is not an existing file, returns `400`. A change applies to the next browser that is started: one that the tools started is closed. When what is saved is the same as before, it is left as it is.

## UI-helper route

| Method | Path | Boundary |
|---|---|---|
| `GET` | `/api/agent/user_plugin/dashboard` | Redirect to the local plugin dashboard; accepts validated `v` and loopback `yui_opener_origin` query values |

The dashboard route is a browser helper, not a task API. There is no browser-facing route for submitting a task: the main dialogue model hands tasks over with its `dispatch_task` tool, which the main server forwards to the Agent Server's internal `/nekopower/dispatch` route. See [Agent Server API](/api/agent-server).
