# Task HUD System

The Task HUD is the browser/Electron view of Agent task state. It is a client-side projection of the commissions in the NekoPower host's ledger, not an independent task scheduler. See [Agent System](/architecture/agent-system) for how a commission is filed and carried out.

> **Status: current contract** — describes the code on `main` as of 2026-12-09, with the HUD's redesign (see "What it looks like"). The dated sections at the end list what changed.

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
frontend/app-shell/src/websocket/handlers/agent-tasks.ts
    │ merge by task.id into window._agentTaskMap
    ▼
static/common-ui-hud.js → window.AgentHUD (which tasks are shown, mapped to rows; answers, stops, visibility)
    │ setTasks
    ▼
static/agent-hud/agent-hud-view.js → window.NekoHudView (drawing and motion; styles in static/css/agent-task-hud.css)
```

There is no live `agent_task_snapshot` WebSocket message. On socket open, the frontend fetches `/api/agent/state`; `snapshot.active_tasks` restores the rows of tasks under way (`queued`, `running`, `waiting_user`) after refresh or reconnect. Subsequent changes arrive as `agent_task_update` messages.

The state snapshot is filtered by `lanlan_name` before rebuilding `window._agentTaskMap`, so one character's page does not display another character's tasks.

## Task lifecycle

| State | Meaning | HUD behavior |
|---|---|---|
| `queued` | Filed; not yet being worked on | Row in the faintest text, a sleeping cat |
| `running` | A plugin entry or a task agent is working on it | Row with the elapsed time and what it is doing; a plugin that reports steps gets a thin progress bar |
| `waiting_user` | Waits for the user's answer or approval; still under way | Row with a lit question mark, the question in a card under it (a bubble over the cat when collapsed) |
| `completed` | Successful terminal result | Row with a lit paw mark and the result, then removed |
| `blocked` | Ended without a result; something else is needed first | Row with a yellow pause mark and the reason; stays until dismissed |
| `failed` | Terminal failure | Row with a red exclamation mark and the reason; stays until dismissed |
| `cancelled` | Stopped by user/system | Row in the faintest text, then removed |

These are the HUD's names for the ledger statuses: the ledger's `working` is sent as `running` and `done` as `completed`.

`handlers/agent-tasks.ts` merges each update into the existing task by `id` and preserves `params` when an update omits it.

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
| `question` | What the task asks while it is `waiting_user`, with the answers on offer; sent as `null` otherwise so a merged task does not keep an answered question |
| `sub_questions` | Questions from task agents that this task's familiar started itself (see below); always sent, as an empty list when none |

The HUD shortens `params.description` or `params.instruction` for the row's title while keeping the raw value as tooltip text.

## Rendering behavior

`window.AgentHUD.updateAgentTaskHUD()` uses request-animation-frame throttling. It decides which tasks are shown (under way, sticky terminal, or ended less than 25 seconds ago), maps each one to a row (`AgentHUD._toHudTask`: who works on it, the second line, the third line, the question, the questions of nested task agents) and hands the list to the view, which joins the old and the new state smoothly. Running time is refreshed once per second while an active task exists (`updateTaskRunningTimes` in `app-agent.js` calls `AgentHUD.tickTaskTimes`).

Non-sticky terminal rows remain visible for 25 seconds. Both the WebSocket map and the HUD keep terminal timestamps/timers so rapid tasks do not disappear before the user can see the result. The Agent process keeps ended tasks in its own HUD view longer—five minutes—so a page that reloads can still read them through the API.

When no task is shown, the HUD is not shown at all (there is no empty panel). The day-6 tutorial and plugin content are the exceptions: shown past the visibility switch (`showAgentTaskHUD({ ignoreVisibilityPreference: true })`), the panel appears with no rows.

### What it looks like

The look and motion were settled on a design page (2026-12-09) and follow the design language (`docs/design/ui-overhaul/00-design-language.md`, "晴窗" by day and "星辉" by night):

- **Expanded**: one panel of sky glass, 320 px wide by default (280 to 480, resized by dragging its left or right edge; double-click resets), at most 60 vh high, scrolling inside. A title row ("NekoPower" and a one-line summary such as "2 working, 1 waiting for you", a collapse button), one row a task, and a footer ("Open NekoPower", and "Stop all" while anything is under way). A row: the familiar's cat (a plugin's row has a puzzle piece), the title and the elapsed time, "who · what it is doing", and a third line (the latest milestone, the result, or a thin progress bar for a plugin that reports steps). Hovering a row turns its time into "Stop this" ("Got it, clear" for ended rows). A row opens the task's detail in the NekoPower window.
- **Collapsed**: a 6 px glass sill with a star at its left end (the toggle) and the cats sitting on it, the most urgent next to the star, with marks over their heads (question, paw, star for a level reached, exclamation, pause). Hovering the sill shows the nearest cat's bubble; clicking a cat pins it. A cat that is asking keeps its question in the bubble, answerable there.
- **Order**: waiting for you, then failed or stuck, then familiars at work, plugins at work, done, queued. When the panel opens upward (no room below), the list is reversed so the most urgent row is still next to the sill.
- **Motion**: one shell morphs from the sill to the panel and back (one stroke, one width throughout). By day the cats jump to their rows and a wide, faint sheen crosses the glass; by night a gold line runs from the star around the edge and the cats travel as points of light. There is one bubble, which slides from cat to cat; when the panel opens, the bubble showing a question becomes that row's question card (and back on close). After an answer, the pressed button lights up, the question folds away and the rows below move up; for about 0.7 seconds no further answer is taken, so a button that slides under a still pointer is not pressed by accident. Turning the HUD off (the visibility switch, goodbye) folds it into the star instead of fading it, since dark glass fading over a light desktop turns gray; turning it back on unfolds it from the star. The power-saving crop hides it at once. With reduced motion everything goes straight to its place.
- **Cats**: pictures composed in advance from the familiar art with the product's own rig (`static/assets/familiars/hud/`, made by `frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs`; `tests/unit/familiar_hud_sprites.test.js` fails when the art they were made from changes). One picture per role and pose: working, waiting (also stuck), sleeping (queued), success, unlanded (failed), idle (cancelled). A familiar made from a user's template is drawn as the general cat.

Floating mode supports:

- dragging by the star, the sill, a cat or the title row (pointer events; the body class `neko-agent-hud-dragging` and the `neko-agent-hud-drag-state` event are set while it moves);
- a persisted position in `localStorage` under `agent-task-hud-position` (`{v: 2, x, y, w}`: the star's position and the panel's width; a position saved by the earlier HUD is read once and converted);
- a persisted collapsed state under `agent-task-hud-collapsed-v2`;
- automatic suppression during goodbye/resource-suspended mode, the power-saving crop, the native Chat mirror and the theater.

`#agent-task-hud` is a fixed frame whose box always holds every visible part (the star, sill, cats, marks and bubble when collapsed; the panel when expanded). The desktop shell reads only this box for the X11, Wayland, touch and power-saving paths, so nothing is drawn outside it; the frame itself takes no pointer (`pointer-events: none`) and only the parts do, so the gaps between them pass clicks through on Windows and macOS. It is layered with the chat bar (z-index 100000, after it in the DOM): above the chat bar, below the panels that open beside her and the dialogs.

Plugin content (`frontend/app-shell/src/features/app-plugin-views.ts`) hangs in the panel: a tab strip under the title row and the selected plugin's page in place of the task list (`AgentHUD.pluginMounts()`).

Strings are read through the shared frontend i18n keys (`agent.taskHud.*`). Colors, radii, shadows and timings come from the style library's `--nk-*` variables.

## Questions from nested task agents

The HUD lists only top-level commissions; a commission whose `parent_id` is set (a task agent started by another task agent) gets no row of its own. When such a nested commission, at any depth, is `waiting_user`, `HudTasks` in `app/agent_server/nekopower_mount.py` records its parent, walks up to the top-level task, and adds an entry to that task's `sub_questions` (`id` of the nested commission, `name`, `title`, `question`, `commission_ref`), in the order they started asking. When the nested commission stops waiting, its entry is removed. The top-level task's `task_update` is sent again only when its `sub_questions` actually changed. If the top-level task has already left the HUD view, nothing is recorded.

The HUD draws these under the top-level task's row, indented with a thin line on their left, and only while the top-level task is under way. Each line names who is asking. The first asker's line is expanded with the same answer form used for a task's own question (`NekoPowerAsk.render`); the others are collapsed to one line and expand on click; collapsing keeps typed text. Answers go to the nested commission's own id via `POST /api/agent/commissions/{id}/answer`. Introduced in #4139.

## Visibility setting

Whether the main page shows the floating HUD is kept by the Agent process in `agent_task_hud.json` under the config directory (`app/agent_task_hud.py`; `null` until the user sets it). It is exposed as `task_hud_visible` in the Agent state snapshot and `/console/switches`, and changed with the `set_task_hud_visible` command; the plugin service's `/console/switch` accepts `task_hud_visible` and forwards that command. The switch is on the NekoPower page (runtime → built-in capabilities) and is not governed by the NekoPower master switch. The main page mirrors the value into `localStorage` key `neko-agent-taskhud-visible` through `AgentHUD.syncTaskHudPreference`; if the backend has no value and the local value was off, the page hands that in once with `if_unset`. Introduced in #3946, which also made the hammer button open the NekoPower page directly (the small panel remains only for the tutorial).

## Cancellation

A row's "Stop this" calls:

```text
POST /api/agent/tasks/{task_id}/cancel
```

The Main Server proxies this request to the Agent Server. The host writes `cancelled` to the ledger first, which sends the terminal `task_update`; then it cancels the plugin run on the plugin service or closes the task agent's session. A task that has already ended is answered with `success: false` and its actual `status`.

The footer's "Stop all" confirms with the user and calls:

```text
POST /api/agent/admin/control
{ "action": "end_all" }
```

`end_all` stops every commission under way. A `504` means the proxy forwarded the request but timed out waiting for teardown, so the HUD may apply its terminal fallback. A connection/proxy failure cannot prove that cancellation reached the Agent Server and must not be treated as success.

## Plugin display names

The Agent Server cannot read another process's plugin runtime state directly. `app/agent_server/plugin_host.py` queries the embedded user-plugin service (`/plugins`, default port 48916) and caches the ID-to-name map for 30 seconds. `app/agent_server/nekopower_mount.py` adds the friendly name to `params.plugin_name` when it sends a `user_plugin` task update; the HUD falls back to `plugin_id` or a localized type label.

The embedded plugin service itself is hosted from the Agent Server process in an isolated Uvicorn thread.

## Deferred plugin tasks

A successful plugin call can return `data.deferred: true`: the call is over, but the task is not. The task then stays `running` until something completes it.

**This is host-internal and not supported for third-party plugins.** The SDK has no call to complete a task, and a plugin must not call N.E.K.O's local services itself. No built-in plugin relies on it today: the memo reminder keeps its `bind_task` entry only for compatibility. A plugin that finishes later returns a normal result ("started") and sends the outcome with [`push_message`](/plugins/push-message).

```text
plugin run returns deferred (and reminder_id)
        │
        ├─ commission stays working (HUD: running)
        ├─ deferred deadline = now + 1 hour
        └─ with a reminder_id: the plugin's bind_task entry receives agent_task_id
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
- Frontend terminal rows (other than sticky ones) are removed after 25 seconds, independently of backend retention.

## Implementation map

| Concern | Current file |
|---|---|
| Live WebSocket updates | `frontend/app-shell/src/websocket/handlers/agent-tasks.ts` |
| Reconnect snapshots and reconciliation | `frontend/app-shell/src/websocket/connection-lifecycle.ts`, `frontend/app-shell/src/websocket/agent-task-sync.ts` |
| Which tasks are shown, mapping to rows, answers, stops, visibility, position | `static/common-ui-hud.js` |
| HUD drawing and motion (shell, sill, bubble, rows, drag, resize) | `static/agent-hud/agent-hud-view.js`, `static/css/agent-task-hud.css` |
| The question form (HUD rows and chat window) | `frontend/app-shell/src/features/app-nekopower-ask.ts` |
| Plugin pages in the HUD | `frontend/app-shell/src/features/app-plugin-views.ts` |
| Familiar pictures | `static/assets/familiars/hud/` |
| HUD visibility setting | `app/agent_task_hud.py` |
| Browser-facing Agent proxy | `main_routers/agent_router.py` |
| Authoritative state snapshot | `app/agent_server/capabilities.py` |
| Task cancellation and deferred completion | `app/agent_server/api_runtime.py` |
| HUD task view, `sub_questions`, and `task_update` emission | `app/agent_server/nekopower_mount.py` |
| Plugin-name lookup | `app/agent_server/plugin_host.py` |
| Commission ledger and status changes | `nekopower/host/ledger/` (`commissions.py`) |

## 2026-12-03 status

Landed in the last 21 days:

- #3946 — the HUD visibility switch moved from the hammer button's small panel to the NekoPower page and is now stored by the Agent process (`task_hud_visible`).
- #4139 — questions from nested task agents are shown below the top-level task card (`sub_questions`) and can be answered there.

Unchanged: nested commissions still get no card of their own; only their questions appear on the HUD.

## 2026-12-09 status

- The HUD was redrawn after a design settled with the project owner: a panel of sky glass when expanded, a row of cats on a glass sill when collapsed, one shell that morphs between them, one bubble. Its drawing and motion moved out of `common-ui-hud.js` into `static/agent-hud/agent-hud-view.js`; `window.AgentHUD`'s functions, `#agent-task-hud`, `#agent-task-list`, the events and the storage keys are unchanged.
- On the desktop app the HUD is drawn inside the pet window (`#agent-task-hud` in the pet page); the standalone `/agenthud` window is still served but nothing opens it.
