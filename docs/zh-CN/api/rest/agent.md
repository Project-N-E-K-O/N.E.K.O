# Agent API

**前缀：** `/api/agent`

这是主服务器面向浏览器的 Agent Server 环回代理。它负责角色/会话同步和远程部署安全检查，再把运行时操作转发到 `TOOL_SERVER_PORT`。代理失败通常返回 `502`；远程部署下修改类路由返回 `501`，因为控制服务器所在机器并不安全。

## 状态与命令

### `GET /api/agent/flags`

返回 Agent Server 的 flags 快照，包括总开关和四个能力开关：键鼠（`computer_use_enabled`）、可见浏览器（`browser_use_enabled`）、静默无头浏览器（`headless_browser_enabled`）、用户插件（`user_plugin_enabled`）。代理失败返回 `502` 和 `success: false`。

### `POST /api/agent/flags`

旧的部分更新入口。请求体为 `{"lanlan_name":"...","flags":{...}}`。路由会更新角色会话并转发已识别的子开关。角色不存在返回 `404`；转发失败会把本地 flags 重置为安全关闭状态并返回 `502`。

### `GET /api/agent/state`

返回 Agent Server 的权威状态快照：revision、flags、capabilities、notification 状态和在办的任务（`active_tasks`）。

### `POST /api/agent/command`

首选修改入口。当前命令如下：

| 命令 | 附加字段 | 用途 |
|---|---|---|
| `set_agent_enabled` | `enabled`，可选 `profile` | 切换总开关；关闭时会叫停全部在办的任务 |
| `set_flag` | `key`、`value` | 切换 `computer_use_enabled`、`browser_use_enabled`、`headless_browser_enabled`、`user_plugin_enabled` 之一 |
| `set_task_hud_visible` | `value`（布尔），可选 `if_unset`（为 `true` 时只在还没设过时才存；主界面补交它以前的本地设置用） | 主界面显不显示任务悬浮窗；由 Agent 进程记着（`agent_task_hud.json`），放在状态快照的 `task_hud_visible` 里发出（没设过为 `null`） |
| `refresh_state` | 无 | 返回并广播新的状态快照 |

`request_id` 和 `lanlan_name` 可选。未知命令或 flag key 由 Agent Server 拒绝；上游/代理失败返回 `502`。

## 健康状态与能力

| 方法 | 路径 | 响应边界 |
|---|---|---|
| `GET` | `/api/agent/health` | `{"status":"ok","tool":{...}}`；Agent Server 不可用时返回 `502` 和 `status: "down"` |
| `GET` | `/api/agent/computer_use/availability` | Agent Server 返回的键鼠就绪状态与原因：agent 模型已配置（地址、模型名和 Key 已填写；不会向模型发探测请求来确认可达性或 Key 有效性，错误的 Key 仅在任务首次调用时失败），并且本机能发出键鼠输入 |
| `GET` | `/api/agent/browser_use/availability` | 可见浏览器就绪状态与原因：本机装有可用的浏览器，并且 agent 模型已配置（仅检查配置，不发探测请求）。找不到浏览器时原因码是 `AGENT_BROWSER_NOT_FOUND` |
| `GET` | `/api/agent/headless_browser/availability` | 静默无头浏览器就绪状态与原因：与 `browser_use/availability` 相同的仅配置模型检查、本地浏览器检查与 `AGENT_BROWSER_NOT_FOUND` 原因码 |
| `GET` | `/api/agent/user_plugin/availability` | 插件服务可达性；不可用时返回 `502` |

## 任务与管理

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/agent/tasks` | 列出任务：在办的，以及最近五分钟内结束的 |
| `GET` | `/api/agent/tasks/{task_id}` | 读取一个任务 |
| `POST` | `/api/agent/tasks/{task_id}/cancel` | 叫停一个任务；保留上游 `404`，请求已到达但响应超时时使用 `504`。任务已经结束时返回 `success: false` 和它的实际 `status` |
| `GET` | `/api/agent/questions` | 列出当前等待用户回答或批准的问题（`{"questions":[...]}`），合并 Agent Server 的 `/console/questions` 与待确认的 `enable_nekopower` 卡片；代理失败返回 `502` |
| `POST` | `/api/agent/commissions/{commission_id}/answer` | 提交用户对等待中问题/权限确认的回答（透传至 `/console/commissions/{id}/answer`，`enable_nekopower` 卡片在主进程本地处理）；已答/撤回/替换返回 `409`（`detail.code: "not_taken"`），未送达返回 `502`，结果未知返回 `504` |
| `POST` | `/api/agent/system_resume` | 转发系统休眠恢复/解锁信号（可选 `{"buffer_seconds": <0..600>}`）到 `/nekopower/system_resume`，并重置主服务器外部 HTTP 连接池；仅限本机（远程部署返回 `501`）。即使 Agent Server 不可达或拒绝该请求，外层仍返回 HTTP `200` 和 `{"success":true,"agent":{...}}`，转发失败记在 `agent` 字段内（`agent.success` 为 `false`，附 `status_code` 或 `error`），调用方需检查 `agent.success` 而非期待 `502` |
| `POST` | `/api/agent/admin/control` | 转发 `{"action":"end_all"}` 等管理操作；`end_all` 会叫停全部在办的任务。仅限本机 |

### 任务对象

一个任务就是喵能力台账里一件委托在 HUD 上的样子。`GET /api/agent/tasks` 返回 `{"tasks":[...]}`；状态快照的 `active_tasks` 和 WebSocket 的 `agent_task_update` 消息里是同一种对象。

| 字段 | 含义 |
|---|---|
| `id` | 委托号 |
| `status` | `queued`、`running`、`waiting_user`、`completed`、`blocked`、`failed`、`cancelled` 之一 |
| `type` | `user_plugin`（直达调用插件入口）、`task_agent`（task agent 在办，界面上叫「使魔」）或 `task`（刚登记，还没决定谁来办） |
| `start_time`、`end_time` | ISO 时间戳；任务结束后才有 `end_time` |
| `params` | `description`（标题）和 `instruction`（派发的那句话）；`user_plugin` 任务另有 `plugin_id`、`entry_id`、`plugin_name` |
| `lanlan_name` | 任务所属的角色 |
| `error` | 原因，`failed`、`blocked`、`cancelled` 的任务才有 |
| `question`、`sub_questions` | `question` 在 `waiting_user` 时返回当前待回答/待批准内容（否则为 `null`）；`sub_questions` 可选，承载子 task agent 发出的待回答问题 |
| `familiar` | `task_agent` 任务可选字段 `{"session_id","preset","title","level","leveled","reached"}`，给出负责该任务的使魔信息及本任务是否触发升级 |
| `progress`、`stage`、`message`、`step`、`step_total` | 直达调用的插件入口上报的进度，可选 |

`waiting_user` 表示任务在等用户回答或批准，仍算在办。`blocked` 表示这件事没办成就停下了，要先具备别的条件才能继续。以后可能增加字段。

## 键鼠与双轨浏览器工具

键鼠操控（`keyboard_mouse`）、可见浏览器操控（`browser`）和静默无头浏览器操控（`headless_browser`）是三组内置工具，由 task agent（界面上叫「使魔」）一步一步调用，参见 [Agent 系统](/zh-CN/architecture/agent-system)。两条浏览器轨都使用本机已安装的 Chromium 内核浏览器（Chrome、Edge、Brave、Chromium）。应用不随包附带浏览器，启动时也不下载。

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/agent/builtin/activity` | 现在是哪些任务在用键鼠或可见浏览器（不含静默 `headless_browser`） |
| `POST` | `/api/agent/builtin/stop` | 叫停正在用 `keyboard_mouse`、`browser` 或 `headless_browser` 的任务（不带 `group` 时三组全停） |
| `GET` | `/api/agent/builtin/browser/settings` | 浏览器工具用哪个浏览器、怎么用，以及本机找到的浏览器 |
| `POST` | `/api/agent/builtin/browser/settings` | 修改上述设置 |

远程部署下这四个路由都返回 `501`。

### `GET /api/agent/builtin/activity`

返回 `{"activity":[...]}`：正在被使用的 `keyboard_mouse` 或可见 `browser` 每项一条，都没在用时是空列表（`headless_browser` 静默运行且无横幅，刻意不出现在此列表）。

```json
{"group": "browser", "state": "started", "commission_id": "...", "window": null}
```

| 字段 | 含义 |
|---|---|
| `group` | `keyboard_mouse`（整个桌面）或 `browser`（可见浏览器） |
| `state` | 本接口里固定是 `started`；下面的 WebSocket 消息里是 `started` 或 `ended` |
| `commission_id` | 占着这一组的任务，和任务对象的 `id` 是同一个值 |
| `window` | 可见浏览器这一组：被操作的窗口确定后是 `{"browser","pid","window_id","bounds"}`，否则为 `null`。`pid` 是这个窗口所属的浏览器进程，由浏览器自己报出；浏览器不报时是应用启动的那个进程，没有就是 `null`。键鼠这一组始终为 `null` |

代理失败返回 `502`，`activity` 为空列表，并带 `error`。

任务开始使用、停止使用 `keyboard_mouse` 或可见 `browser` 时，主服务器会把同一种对象作为 WebSocket 消息 `{"type":"agent_builtin_activity","activity":{...}}` 发给每个已连接的页面。同一次使用可能收到不止一条 `started`：浏览器是任务第一次调用时才启动的，所以窗口第一次确定、以及窗口位置变化时会再发一条。`ended` 在这些时候发出：task agent 这一轮跑完、任务结束或失败、任务进入等用户回话、任务被叫停。页面把最新的对象存在 `window._agentBuiltinActivity[group]`，并派发 `neko-agent-builtin-activity` DOM 事件（`detail` 就是这个对象），自己不画任何东西。

### `POST /api/agent/builtin/stop`

请求体：可选的 `{"group":"keyboard_mouse"}`、`{"group":"browser"}` 或 `{"group":"headless_browser"}`；不带 `group` 就三组都停。响应是 `{"success":true,"stopped":["<任务 id>", ...]}`，没有任务在用时列表为空。它做的事和对占着这一组的任务调用 `POST /api/agent/tasks/{task_id}/cancel` 一样。未知的 group 返回 `400`；`504` 表示请求已到达 Agent Server，但响应超时。

请求体里可以再带 `commission_id`，指明这次叫停冲着哪个任务，就是 `agent_builtin_activity` 消息里的那个值。带了以后，只有这个任务正在用被问到的那一组才停；那一组被别的任务用着时不停，响应里多一个 `not_stopped`：`[{"group":"browser","commission_id":"<正在用它的任务 id>"}, ...]`，没有这种情况时是空列表。叫停请求可能在路上耽搁，送到时原来的任务已经结束、这一组换了别的任务在用，带上 `commission_id` 就不会误停后者。不带 `commission_id`，或者写成 `null`，行为和响应都不变。别的不是非空字符串的值（空字符串、数字、列表等）返回 `400`。

### `GET /api/agent/builtin/browser/settings`

```json
{
  "settings": {"mode": "own_profile", "executable": null, "headless": false},
  "modes": ["own_profile", "attach"],
  "browsers": [{"kind": "chrome", "name": "Google Chrome", "executable": "..."}]
}
```

`browsers` 是本机找到的浏览器，优先使用的排在最前；`kind` 是 `chrome`、`edge`、`brave`、`chromium` 或 `custom`。

| 设置项 | 含义 |
|---|---|
| `mode` | `own_profile`（默认）：启动用户的浏览器，配一份放在数据根下的独立资料目录（`nekopower/browser_profile`），要用的网站在里面登录一次即可。`attach`：直接操控用户正在用的浏览器；要求 Chrome 144 以上，用户自己在 `chrome://inspect/#remote-debugging` 打开远程调试，每次连接都要在浏览器里点允许 |
| `executable` | 指定要用的浏览器路径，代替自动找到的那个；`null` 表示自动查找 |
| `headless` | 启动浏览器时不开窗口；只对 `own_profile` 有效 |

### `POST /api/agent/builtin/browser/settings`

请求体：`mode`、`executable`、`headless` 中的任意几项，没带的字段保持原值。响应是上面的对象再加 `"success":true`。`mode` 未知，或 `executable` 指向的文件不存在，返回 `400`。改动从下一次启动浏览器起生效：浏览器工具自己启动的浏览器会被关掉。存下的设置和原来一样时不动它。

## UI 辅助路由

| 方法 | 路径 | 边界 |
|---|---|---|
| `GET` | `/api/agent/user_plugin/dashboard` | 重定向到本地插件 dashboard；接受经校验的 `v` 和环回 `yui_opener_origin` 查询值 |

Dashboard 路由只是浏览器辅助入口，不是任务 API。浏览器没有提交任务的路由：任务由主对话模型用 `dispatch_task` 工具交办，主服务器再转给 Agent Server 的内部路由 `/nekopower/dispatch`。参见 [Agent Server API](/zh-CN/api/agent-server)。
