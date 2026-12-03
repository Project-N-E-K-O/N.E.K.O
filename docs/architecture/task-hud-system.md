# Task HUD System

The Task HUD is the browser/Electron view of Agent task state. It is a client-side projection of the commissions in the NekoPower host's ledger, not an independent task scheduler. See [Agent System](/architecture/agent-system) for how a commission is filed and carried out.

> **Status: current contract** — describes the code on `main` as of 2026-12-03. The dated section at the end lists what changed in the preceding three weeks.

## Current data path

```text
NekoPower host (a commission is filed or changes status)
    │ task_update
    ▼
AgentServerEventBridge ── ZMQ :48962 ──> MainServerAgentBridge
                                              │
                                              ▼
                                      character WebSocket
                                              │
                                              ▼
static/app/app-websocket.js
    │ merge by task.id into window._agentTaskMap
    ▼
static/common-ui-hud.js → window.AgentHUD
```

There is no live `agent_task_snapshot` WebSocket message. On socket open, the frontend fetches `/api/agent/state`; `snapshot.active_tasks` restores the cards of tasks under way (`queued`, `running`, `waiting_user`) after refresh or reconnect. Subsequent changes arrive as `agent_task_update` messages.

The state snapshot is filtered by `lanlan_name` before rebuilding `window._agentTaskMap`, so one character's page does not display another character's tasks.

## Task lifecycle

| State | Meaning | HUD behavior |
|---|---|---|
| `queued` | Filed; not yet being worked on | Active card with queued state |
| `running` | A plugin entry or a task agent is working on it | Active card, timer and optional progress |
| `waiting_user` | Waits for the user's answer or approval; still under way | Active card with waiting state |
| `completed` | Successful terminal result | Dimmed terminal card, then removed |
| `blocked` | Ended without a result; something else is needed first | Terminal card, then removed |
| `failed` | Terminal failure | Error card, then removed |
| `cancelled` | Stopped by user/system | Cancelled card, then removed |

These are the HUD's names for the ledger statuses: the ledger's `working` is sent as `running` and `done` as `completed`.

`app-websocket.js` merges each update into the existing task by `id` and preserves `params` when an update omits it.

Common fields are:

| Field | Purpose |
|---|---|
| `id` | Commission ID |
| `type` | `user_plugin` (a plugin entry called directly), `task_agent` (a task agent is working on it; the HUD labels it as a familiar), or `task` (filed, not yet decided who takes it) |
| `status` | Lifecycle state |
| `start_time`, `end_time` | ISO timestamps; `end_time` once the task has ended |
| `lanlan_name` | Character owner |
| `params` | Display metadata: `description` (title), `instruction` (the dispatched sentence), and for `user_plugin` tasks `plugin_id`, `plugin_name`, and `entry_id` |
| `step`, `step_total`, `progress`, `stage`, `message` | Optional progress of a directly called plugin entry |
| `error` | Reason on `failed`, `blocked`, and `cancelled` tasks |
| `question` | What the task asks while it is `waiting_user`, with the answers on offer; sent as `null` otherwise so a merged card does not keep an answered question |
| `sub_questions` | Questions from task agents that this task's familiar started itself (see below); always sent, as an empty list when none |

The HUD shortens `params.description` or `params.instruction` for the card while keeping the raw value as tooltip text.

## Rendering behavior

`window.AgentHUD.updateAgentTaskHUD()` uses request-animation-frame throttling and differential card updates. Running time is refreshed once per second while an active task exists.

Terminal cards remain visible for at least ten seconds. Both the WebSocket map and HUD renderer maintain terminal timestamps/timers so rapid tasks do not disappear before the user can see the result. The Agent process keeps ended tasks in its own HUD view longer—five minutes—so a page that reloads can still read them through the API.

The floating HUD is 320 px wide with a 60 vh maximum height. A standalone Agent HUD page uses the full viewport. Floating mode supports:

- mouse and touch dragging with viewport/display clamping;
- multi-display bounds through the Electron screen bridge when available;
- a persisted position in `localStorage` under `agent-task-hud-position`;
- a persisted collapsed state under `agent-task-hud-collapsed-v2`;
- automatic suppression during goodbye/resource-suspended mode.

Strings are read through the shared frontend i18n keys. Theme colors use the N.E.K.O. popup CSS variables rather than a separate fixed palette.

## Questions from nested task agents

The HUD lists only top-level commissions; a commission whose `parent_id` is set (a task agent started by another task agent) gets no card of its own. When such a nested commission, at any depth, is `waiting_user`, `HudTasks` in `app/agent_server/nekopower_mount.py` records its parent, walks up to the top-level task, and adds an entry to that task's `sub_questions` (`id` of the nested commission, `name`, `title`, `question`, `commission_ref`), in the order they started asking. When the nested commission stops waiting, its entry is removed. The top-level task's `task_update` is sent again only when its `sub_questions` actually changed. If the top-level task has already left the HUD view, nothing is recorded.

`static/common-ui-hud.js` (`_syncSubAsks`) draws these below the top-level card, outside it, joined by a connector line, and only while the top-level task is under way. Each row names who is asking. The first asker's row is expanded with the same answer form used on task cards (`NekoPowerAsk.render`); the others are collapsed to one line and expand on click; collapsing keeps typed text. Answers go to the nested commission's own id via `POST /api/agent/commissions/{id}/answer`. Introduced in #4139.

## Visibility setting

Whether the main page shows the floating HUD is kept by the Agent process in `agent_task_hud.json` under the config directory (`app/agent_task_hud.py`; `null` until the user sets it). It is exposed as `task_hud_visible` in the Agent state snapshot and `/console/switches`, and changed with the `set_task_hud_visible` command; the plugin service's `/console/switch` accepts `task_hud_visible` and forwards that command. The switch is on the NekoPower page (runtime → built-in capabilities) and is not governed by the NekoPower master switch. The main page mirrors the value into `localStorage` key `neko-agent-taskhud-visible` through `AgentHUD.syncTaskHudPreference`; if the backend has no value and the local value was off, the page hands that in once with `if_unset`. Introduced in #3946, which also made the hammer button open the NekoPower page directly (the small panel remains only for the tutorial).

## Cancellation

An individual card calls:

```text
POST /api/agent/tasks/{task_id}/cancel
```

The Main Server proxies this request to the Agent Server. The host writes `cancelled` to the ledger first, which sends the terminal `task_update`; then it cancels the plugin run on the plugin service or closes the task agent's session. A task that has already ended is answered with `success: false` and its actual `status`.

The title-bar cancel-all button confirms with the user and calls:

```text
POST /api/agent/admin/control
{ "action": "end_all" }
```

`end_all` stops every commission under way. A `504` means the proxy forwarded the request but timed out waiting for teardown, so the HUD may apply its terminal fallback. A connection/proxy failure cannot prove that cancellation reached the Agent Server and must not be treated as success.

## Plugin display names

The Agent Server cannot read another process's plugin runtime state directly. `app/agent_server/plugin_host.py` queries the embedded user-plugin service at `127.0.0.1:48916/plugins` and caches the ID-to-name map for 30 seconds. `app/agent_server/nekopower_mount.py` adds the friendly name to `params.plugin_name` when it sends a `user_plugin` task update; the HUD falls back to `plugin_id` or a localized type label.

The embedded plugin service itself is hosted from the Agent Server process in an isolated Uvicorn thread. This replaces the old assumption that plugin state is owned by the Main Server.

## Deferred plugin tasks

A successful user-plugin call can return `data.deferred: true` when scheduling is not the same as completion—for example, a reminder that should complete only when it fires.

```text
plugin run returns deferred + reminder_id
        │
        ├─ commission stays working (HUD: running)
        ├─ deferred deadline = now + 1 hour
        └─ plugin bind_task receives agent_task_id
                         │
                         ▼ later callback
POST :48915/api/agent/tasks/{task_id}/complete
                         │
                         └─ completed task_update → Main → HUD
```

The completion endpoint is accepted only for a `working` commission that was routed to a plugin entry and has a deferred deadline. It is idempotent after the commission has already ended. The host marks a commission whose callback has not arrived after one hour as failed. `agent_task_id` is the commission ID.

The browser-facing cancellation endpoint is proxied under `/api/agent`. The deferred-completion endpoint is an internal Agent Server callback on port 48915 and is not a general browser API.

## Retention and recovery

- `/api/agent/state` returns only tasks under way (`queued`, `running`, `waiting_user`) in `active_tasks` for reconnect recovery.
- Ended tasks leave the Agent process's HUD view after five minutes. The commission itself stays in the ledger.
- The HUD view lives in memory. After the Agent process restarts it is filled again from the commissions still under way in the ledger when the host is first used.
- Frontend terminal cards are removed after ten seconds, independently of backend retention.

## Implementation map

| Concern | Current file |
|---|---|
| Live WebSocket merge and reconnect restore | `static/app/app-websocket.js` |
| HUD rendering, drag, collapse, timers, nested-question rows | `static/common-ui-hud.js` |
| HUD visibility setting | `app/agent_task_hud.py` |
| Browser-facing Agent proxy | `main_routers/agent_router.py` |
| Authoritative state snapshot | `app/agent_server/capabilities.py` |
| Task cancellation and deferred completion | `app/agent_server/api_runtime.py` |
| HUD task view, `sub_questions`, and `task_update` emission | `app/agent_server/nekopower_mount.py` |
| Plugin-name lookup | `app/agent_server/plugin_host.py` |
| Commission ledger and status changes | `nekopower/host/ledger.py` |

## 2026-12-03 status

Landed in the last 21 days:

- #3946 — the HUD visibility switch moved from the hammer button's small panel to the NekoPower page and is now stored by the Agent process (`task_hud_visible`).
- #4139 — questions from nested task agents are shown below the top-level task card (`sub_questions`) and can be answered there.

Unchanged: nested commissions still get no card of their own; only their questions appear on the HUD.
