# 插件作者须知：本体变更记录（2026-11-15 起）

**历史快照，持续追加。** 这一页按合并日期列出 N.E.K.O 本体中会影响插件的改动，帮你判断自己的插件要不要改。插件现在该怎么写，以[插件开发文档](/zh-CN/plugins/)为准；这里只说明「哪天变了什么、你要不要跟着改」。英文版：[Plugin host changes](/changelog/plugin-host-changes)。

## 怎么用这一页 {#how-to-use}

1. 先看[三件最常被问到的事](#top-three)：推送、冻结、合并模式直连。
2. 再看[必须改的自查表](#must-change)。你的插件只要有表里写的那种写法，就得改。
3. 然后扫一眼[建议改](#should-change)。不改也能运行，但行为已经变了，或者会多出告警。
4. 想了解某个改动的来龙去脉，到[完整列表](#full-list)里按 PR 号找。每一条都链接到对应的 PR。
5. 只影响 `neko-plugin` 命令行和发布流程的改动，统一放在页尾的[工具链](#toolchain)一节。

每条末尾标的是插件要做的事：

- **必须改**：有这种写法的插件，不改会报错、调用不到，或者结果不对。
- **建议改**：不改也能运行，但行为变了，或者 `neko-plugin check` 会给出告警。
- **可选**：新增的能力，用得上再用。
- **不用改**：只是让你知道。

## 三件最常被问到的事 {#top-three}

**推送（`push_message`）**

- 推送触发的那一轮，她默认只能用**你自己插件**注册的工具，外加两个只读的内置查询（[#5046](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5046)）。如果你的插件指望她在推送那一轮去调用别的插件，就得改成在代码里直接调用 `self.plugins.call_entry(...)`，再把结果推给她。用户可以在设置里放行某个插件，但插件不能自己申请放行。实时语音等几种情况不受这项限制，详见[推送能用哪些工具](/zh-CN/plugins/push-message#which-tools-a-push-may-use)。
- 新增 `metadata={"speech_only": True}`（[#5035](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5035)）：一轮里的推送**全都**声明了，她就只说话、不执行工具。同一轮混进没声明的推送、推送随用户下一条消息一起送到、实时语音里，这项声明都不起作用。转述弹幕、群消息、对局播报这类推送建议加上，但别把它当成唯一保障。详见[只开口说话](/zh-CN/plugins/push-message#speech-only-speech-only)。
- 推送里的文字由角色用自己的话转述，不保证逐字照念；过长的文字会被截断（[#4637](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4637)、[#4687](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4687)）。要让用户原样看到的内容，用 `visibility=["chat", "hud"], ai_behavior="blind"` 直接显示，另推一条简短的事实给她。长度上限见[大小限制](/zh-CN/plugins/push-message#size-limits)。

**冻结（freeze / `can_freeze`）**

- `startup`、`freeze`、`unfreeze` 三个钩子必须写成 `async def`，同步写法会在调用前被拒绝（[#4886](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4886)）。`shutdown`、`config_change`、`can_freeze` 不受影响。
- 新增 `@lifecycle(id="can_freeze")` 钩子和按需启动（[#4766](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4766)），都是可选的；不写就是原来的行为。
- 连续询问 `can_freeze` 时偶尔会误拒冻结，这个问题已经修好（[#5048](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5048)），插件**不用改**。

**合并模式默认直连（[#5043](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5043)）**

只改了 N.E.K.O 主程序内部几个服务之间的连接方式。插件服务器和插件进程的通信方式没有变，插件**不用改**。

## 必须改：自查表 {#must-change}

| 如果你的插件…… | 怎么改 | PR |
|---|---|---|
| 有写成同步 `def` 的 `startup` / `freeze` / `unfreeze` 钩子 | 改成 `async def` | [#4886](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4886) |
| 有写成同步 `def` 的 `@plugin_entry` 或 `@llm_tool`，或者 `@llm_tool(timeout=...)` 超过 300 | 改成 `async def`；`timeout` 最多 300。`neko-plugin check` 和 GitHub 上的 Verify 现在会把这些报成错误 | [#5058](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5058) |
| 指望她在推送那一轮去调用别的插件的工具 | 在代码里用 `self.plugins.call_entry(...)` 调用，做完再推送结果。不受限制的几种情况见[推送能用哪些工具](/zh-CN/plugins/push-message#which-tools-a-push-may-use) | [#5046](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5046) |
| 让别的插件**按方法名**调用你的方法，而这个方法不是 `@plugin_entry`，也不是 `register_dynamic_entry()` 注册的入口（包括只写在 `[[plugin.entries]]` 里的方法）；或者被调用的方法是普通 `def` | 方法一律写成 `async def`：普通 `def` 方法不管有没有声明、谁来调用都调不通（报 `Entry must be 'async def'`）。别的插件只能调用登记过的入口：给方法加 `@plugin_entry(id=...)`，或者用 `register_dynamic_entry()` 注册。以 `_` 开头的方法和 property 怎么写都调不到，另写一个公开的 `async` 方法、加 `@plugin_entry` 来包装。调用方用过 `entry_<id>` 别名的，改用登记的 id。界面、面板、Agent 等宿主按名字调用时，`[[plugin.entries]]` 仍然有效，没声明的 `async def` 公开方法这一版也还能调用（会打弃用警告，提示以后的版本会拒绝） | [#4025](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4025) |
| 用 `ctx.reply_tail.subscribe(entry_id)` 订阅回复结束回调，而目标不是已登记的公开入口 | 让目标成为 `@plugin_entry`、`__routers__` 里的入口、`[[plugin.entries]]` 声明的方法，或者 `register_dynamic_entry()` 注册的入口 | [#4009](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4009) |
| 跨插件用 `plugins.call` / `call_event` 去触发别的插件的 `lifecycle`、`timer`、`message` 类处理器 | 这种调用现在拿不到结果（错误类型 `PluginEntryNotFoundError`）。要给别人调用的功能写成 `@plugin_entry`（调用方用 `call_entry`），或者写成 `@custom_event`（调用方用 `call_event`） | [#4574](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4574) |
| `plugin.toml` 的 `[plugin] dependencies` 里写的不是纯插件 id 字符串（比如写成表），或者写了空串、写了自己 | 这种写法一直不生效，依赖会被跳过（#4089 起加载时还会多一条告警）。`dependencies` 只写插件 id 字符串；要带版本要求，就改用 `[[plugin.dependency]]`（不带 `conflicts = true` 时必须写 `untested`） | [#4089](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4089) |
| 调用或依赖了已清退的内置插件：`game_agent_minecraft`、`claude_companion`、`netease_music`、`music_pusher`、`jukebox_controller`、`app_launcher` | 删掉这些调用和依赖，或者改成可选的 | [#4131](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4131) |
| 托管面板里的 `FileDownload` 打开插件目录和数据目录以外的路径 | 只打开插件目录或 `self.data_path()` 下的文件；别处的文件先复制到数据目录，或者改用 `href` / `dataUrl`。写了 `confirm` 的按钮和表单现在会真的弹确认框，要重新测一遍 | [#4125](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4125) |
| 不是通过 SDK 注册聊天工具 | 改用 `@llm_tool`，或者 `self.register_llm_tool(...)` / `register_llm_tool_async(...)`。详见 [`@llm_tool` 变更说明](/changelog/plugin-llm-tool-sdk) | [#4353](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4353) |
| `plugin.toml` 里有 `[permissions]` 表，但漏了代码里用到的权限 | 在 `[permissions.require]` / `[permissions.ask]` 里补全，每条写 `reason`。漏了声明时 `neko-plugin check` 会报错，发布就过不去。完全没有这张表的插件见下面「建议改」 | [#3940](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3940) |
| `[plugin_state]` 里写了 `persist_mode = "always"` / `"disabled"` 或 `backend = "sqlite"`，或者 `[plugin.database]` / `[plugin.store]` 的 `enabled` 写成了字符串 | `persist_mode` 只用 `"auto"`、`"manual"`、`"off"`；`backend` 只用 `"file"`、`"memory"`、`"off"`（写错插件起不来）；`enabled` 写布尔值（`"false"` 这样的字符串会被当成打开）。`neko-plugin check` 会把这些报成错误，发布过不去 | [#3850](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3850)、[#3887](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3887) |

改同步钩子的例子：

```python
# 以前
@lifecycle(id="startup")
def on_startup(self, **_):
    self.client = make_client()

# 现在
@lifecycle(id="startup")
async def on_startup(self, **_):
    self.client = make_client()
```

改 `dependencies` 的例子：

```toml
# 以前（表格式写在 dependencies 里：这种写法一直不生效，依赖会被跳过）
# [plugin]
# dependencies = [{ id = "weather", untested = ">=1.0.0,<3.0.0" }]

# 现在
[plugin]
dependencies = ["weather"]

# 要带版本要求时
[[plugin.dependency]]
id = "weather"
untested = ">=1.0.0,<3.0.0"
```

## 建议改 {#should-change}

| 如果你的插件…… | 建议 | PR |
|---|---|---|
| 在 `async` 代码里做阻塞调用（`time.sleep`、`requests`、`subprocess.run`、读写大文件、长时间计算） | 插件可能和别的插件共用一个进程、一个事件循环。阻塞调用改成 `await asyncio.to_thread(...)`，或者换用异步客户端（比如 `httpx.AsyncClient`）。在 `[plugin]` 里写 `isolation = "dedicated"` 只能让你的插件不拖累别的插件，你自己的入口、面板照样会被阻塞调用卡住，不能代替前面的改法。详见[插件在哪里运行](/zh-CN/plugins/runtime-model#where-your-plugin-runs) | [#4714](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4714) |
| 有入口没写 `timeout`，又指望它在 30 秒左右被截断 | 没写 `timeout` 的入口，从界面、面板、卡片调用时，上限从 30 秒改成了 300 秒。需要别的上限就显式写 `@plugin_entry(timeout=...)`。上限超过约 300 秒时，面板里的 `props.api.call` 还要传 `timeoutMs`；聊天卡片上的操作不管入口写多长，约 310 秒都会被截断。超时或请求断开时，入口协程会在当前的 `await` 处被取消，取消前做过的事不会撤回；已经交给 `asyncio.to_thread` 等线程的工作还会继续跑完。所以操作可能已经部分或全部完成，不能只凭超时就认为可以放心重试 | [#5065](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5065) |
| 把 `self.plugins.require_enabled()` 当成「插件存在」来判断，或者用 `self.plugins.list(enabled=...)` 筛插件 | `require_enabled()` 对已停用的插件现在会返回错误；`list(enabled=...)` 现在按真实的启用状态过滤 | [#5067](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5067) |
| 缓存了插件代码目录的绝对路径，或者在运行时改代码目录里的 `plugin.toml` | 安装和升级后代码目录每个版本都不一样。资源路径用 `self.plugin_dir` 或 `Path(__file__).parent` 现拼；要长期保存的东西放 `self.data_path()`；读写配置用 `ctx.get_own_config()` / `update_own_config()` 这一组方法。`config_change` 处理函数要能处理新增的 `mode="sync"` | [#4510](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4510) |
| 用了 `ctx.query_memory`，并且按以前返回的占位文字判断「没有记忆」 | 现在返回真实的召回内容，没有命中时是空串。还要处理新的 `MEMORY_QUERY_NOT_READY` 和 `BUSY` 错误 | [#3799](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3799) |
| 用到记忆、对话、模型、网络、文件、子进程等需要权限的能力（包括还没有 `[permissions]` 表的插件） | 在 `[permissions]` 里如实声明。没有这张表时 `neko-plugin check` 会给出告警，用户启动时也会看到未声明的项。补表时，在定时器、启动阶段、后台线程里用到的 `ask` 项一定要加上 `background = true` 和 `background_reason`，否则用户就选不了「任何时候都允许」（没有这张表的插件不受这条限制）。处理被拒绝的情况（`PermissionDeniedError`、`PermissionError`），写法见[处理拒绝](/zh-CN/plugins/permissions#handle-a-refusal)。测试里用 `FakePermissions` 模拟拒绝 | [#3938](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3938)、[#3961](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3961)、[#4126](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4126)、[#4219](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4219) |
| 在顶层入口里调用别的插件，或者入口里 `create_task` 出去的任务在入口返回前就发请求 | 这些嵌套调用最多只能用到入口剩下的时间，超时返回 `DEADLINE_EXCEEDED`。真需要长时间运行的，把入口的 `timeout` 设大（`0` 表示不限），同时给 `self.plugins.call_entry(..., timeout=...)` 传够时间：它自己默认只等 10 秒 | [#3952](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3952) |
| 依赖 `__freezable__` 在冻结时保存状态 | 列出的属性必须能被序列化。状态保存不成功时，这次冻结不再算成功 | [#4092](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4092) |
| 托管面板里用了 `window.confirm`、`<form action>` 或 `form.submit()` | 确认框用 `useConfirm()`；表单只用 `<form onSubmit>`，在里面调 `props.api` | [#3982](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3982)、[#5074](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5074) |
| 托管 TSX 面板的顶层有名为 `require`、`exports`、`module` 的变量 | 改个名字 | [#4705](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4705) |
| 按 `register_llm_tool_async` / `unregister_llm_tool_async` 返回的 `error` 分支处理 | `register_llm_tool_async` 可能返回新的 `plugin_stopped`；原来报 `timeout` 的几种「请求没发出去」的情况，现在报 `busy`（可以重试） | [#4124](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4124)、[#4161](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4161) |
| 不是通过 SDK 访问宿主 | 改用 SDK：`ctx.models`、`push_message`、`ctx.reply_tail` 等 | [#3978](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3978) |
| 给角色看的入口参数没写说明 | 在入口 `input_schema` 的每个字段里写清楚 `description`，Agent 会按它生成参数 | [#3673](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3673) |

## 完整列表（按合并日期倒序） {#full-list}

日期是 GitHub 上的合并时间（UTC）。

### 2026-12-20

- [#5067](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5067) `self.plugins.require_enabled()` 对已停用的插件返回错误；`self.plugins.list(enabled=...)` / `list_ids(enabled=...)` 以前把所有插件都当作已启用，现在按真实状态过滤。处于待命状态、但已经失效的插件，会由宿主启动。**建议改**（见上表）。
- [#5065](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5065) 没写 `timeout` 的入口，用户从界面、面板、卡片调用时，上限和 Agent 调用一样都是 300 秒（以前是 30 秒）。托管面板里 `props.api.call` 的默认 `timeoutMs` 随之调整为 315 秒；更长的入口在面板里要传 `timeoutMs`，聊天卡片上的操作约 310 秒一定会截断。超时时入口协程会在 `await` 处被取消，交给线程的工作还会跑完，操作可能已部分完成，不能只凭超时就重试。**建议改**（见上表）。
- [#5058](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5058) `neko-plugin check` 新增几类错误：`@plugin_entry`、`@llm_tool`、`startup` / `freeze` / `unfreeze` 钩子写成同步 `def`，以及 `@llm_tool(timeout=...)` 超过 300。带 TSX 面板的插件即使写了 `activation = "on_demand"`，也会常驻运行。`check` 开始认识 `[plugin.toolbar]`。**必须改**（有这些写法时）。
- [#5074](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5074) 托管面板里的 `<form>`：点提交和按回车都会触发 `onSubmit`；浏览器自身的提交不再发生，`form.submit()` 不起作用。**建议改**（用了 `action` 或 `form.submit()` 时）。
- [#5057](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5057) 推送那一轮里没有执行的工具调用，不算已经办过。**不用改**。
- [#5064](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5064) 托管面板组件库（`DataTable`、`ActionForm` 等）的默认文字跟随界面语言；你自己传入的文字照旧。**不用改**。
- [#5063](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5063) 插件文档对照现有代码全面更新（中、英、日）。本页大部分条目的现行用法都在那批页面里。

### 2026-12-19

- [#5046](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5046) 推送那一轮默认只能用本插件的工具，外加两个只读的内置查询；用户可以在设置里放行，插件不能自己申请。**必须改**（指望她在推送那一轮调用别的插件时）。详见[推送能用哪些工具](/zh-CN/plugins/push-message#which-tools-a-push-may-use)。
- [#5035](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5035) `push_message(..., metadata={"speech_only": True})`：一轮里的推送全都声明了，这一轮就只说话、不执行工具；只认布尔值 `True`。混进没声明的推送、随用户下一条消息送达、实时语音时不起作用。**建议改**（转述别人说的话的推送）。
- [#5048](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5048) 修掉连续询问 `can_freeze` 时偶发的误拒。**不用改**。
- [#5043](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5043) 合并模式下，主程序内部几个服务之间改为直连；插件服务器和插件进程照旧。**不用改**。

### 2026-12-17

- [#3673](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3673) Agent 选用入口时，会参考 `input_schema` 里各字段的 `description` 生成参数（说明会被截短，字段数也有上限）。**建议改**：给字段写清楚说明。

### 2026-12-16

- [#4884](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4884) `GET /api/tools` 多了只读的 `permissions` 和 `risk_tier`，由 `[permissions]` 和 `@llm_tool(permissions=...)` 算出。`_ctx` 由宿主填写，插件不要自己往里塞字段。**不用改**。

### 2026-12-15

- [#4886](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4886) `startup`、`freeze`、`unfreeze` 钩子必须是 `async def`，同步的会报 `Lifecycle handler '<id>' must be 'async def'`。`neko-plugin init` 生成的脚手架已改成 `async`。**必须改**（有同步钩子时）。
- [#4883](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4883) `neko-plugin check` 认识 `isolation` 键（`auto` / `shared` / `dedicated`）。**可选**。

### 2026-12-14

- [#4853](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4853)、[#4857](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4857) 用户可以把插件钉到聊天工具栏。新增 `plugin.toml` 表 `[plugin.toolbar]`（`default_action`、`entry_id`、`motif`），推荐点按钮时做什么；有一项写错，整张表都会被忽略。一键运行只适用于没有必填参数的入口。**可选**。详见 [`[plugin.toolbar]`](/zh-CN/plugins/plugin-toml)。

### 2026-12-11

- [#4766](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4766) `[plugin_runtime]` 新增 `activation = "always" | "on_demand"`（默认 `always`）和 `idle_freeze_seconds`；新增钩子 `@lifecycle(id="can_freeze")`：返回 `False`，或者 `{"allow": False, "reason": ..., "wake_at": ...}`，可以否决这次冻结。不写这些就是原来的行为。**可选**；打开 `on_demand` 的插件如果有定时器或后台任务，要在 `can_freeze` 里处理。详见[按需启动](/zh-CN/plugins/runtime-model#start-on-demand)。
- [#4777](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4777) 打开 `on_demand` 的插件，要用当前的 `neko-plugin build` 打包（带上最新的 `plugin.meta.json`），宿主才能确认每个入口的参数，让插件进入待命。**可选**。
- [#4714](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4714) 新增共享进程：插件可能和别的插件共用一个进程和事件循环。新增 `isolation = "auto" | "shared" | "dedicated"`。**建议改**（见上表）。
- [#4705](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4705) 托管 TSX 面板的编译规则大多放宽了；新限制：顶层不能有名为 `require`、`exports`、`module` 的变量。**建议改**（用到这些名字时）。

### 2026-12-10

- [#4510](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4510) 安装和升级后，每个版本的代码放在不同的目录；`[plugin]` 和 `[permissions]` 只认安装包里的 `plugin.toml`；用户可改的配置放到数据目录；`config_change` 新增 `mode="sync"`；`register_static_ui` 的目录必须在插件代码目录或数据目录下面。**建议改**（见上表）。
- [#4724](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4724) 安装包 `manifest.toml` 里的 `id` 只能由字母、数字和 `.` `_` `-` 组成；安装目标目录已经存在时会报冲突，不会覆盖。**不用改**（id 不合规的要改）。

### 2026-12-09

- [#4687](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4687) 推送给角色的文字单条和整批都有长度上限，超出部分会截断；聊天气泡和卡片照旧收到完整内容。**建议改**：给她的文字写短。

### 2026-12-08

- [#4637](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4637) 宿主不再读取 `direct_reply`。`finish(...)` 的摘要和 `push_message(ai_behavior="respond")` 的文字一律由角色转述。**建议改**：写事实，别写给她的指令；要原样展示的用 `ai_behavior="blind"`。详见[和角色对话](/zh-CN/plugins/character-dialogue)。

### 2026-12-07

- [#4608](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4608) `ctx.models.get_client()` 的最后一条 assistant 消息可以带 `"prefix": true`，让模型接着这段前缀续写；上游模型不支持时可能直接报错，要处理。**可选**。

### 2026-12-06

- [#4574](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4574) 跨插件触发 `lifecycle`、`timer`、`message` 类处理器拿不到结果（错误类型 `PluginEntryNotFoundError`）。**必须改**（有这种写法时，见上表）。

### 2026-12-05

- [#4503](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4503) id 相同的入口和定时器、生命周期处理器不再互相覆盖；扫描入口时不再执行 property。**不用改**。
- [#4123](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4123) 托管面板的 `api.parseDocument()`：短时间内连续发起的多次调用共用一个确认框；确认框开着时再调用会返回 `document_parse_busy`；等待确认的时间计入 `timeoutMs`。**建议改**：批量解析在同一个处理函数里一次发起，不要自动重试 `document_parse_busy`。

### 2026-12-04

- [#4422](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4422) 插件可以运行自己的本地 HTTP / SSE / WebSocket 服务，面板通过同源地址访问：`[plugin.service]`、`@service.asgi()`、`self.service`，面板 `mode = "service"`；要在 `[permissions.require]` 里声明 `system.network:listen`。插件自己已有名为 `service` 的成员照常可用；想用新的 `self.service` 时再给它改名。**可选**。

### 2026-12-02

- [#4353](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4353) 聊天工具统一通过 `@llm_tool` 或 `self.register_llm_tool(...)` / `register_llm_tool_async(...)` 注册，其他注册方式不再支持。**必须改**（用了其他方式时）。详见 [`@llm_tool` 变更说明](/changelog/plugin-llm-tool-sdk)。

### 2026-12-01

- [#4289](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4289) 插件工坊里标为「开发中」的项目，不会注册聊天工具：`register_llm_tool_async` 返回 `error="in_development"`；同步的 `register_llm_tool` 仍返回 `True`，但工具不会被注册。这类项目也不参与自动热重载。普通插件目录里的插件不受影响。**不用改**。

### 2026-11-30

- [#4285](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4285) 没有声明权限的插件，用户手动启动前会多一次确认，列出检查发现的高风险项。**建议改**：如实声明 `[permissions]`。
- [#4300](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4300) 权限的 `reason` 和 `background_reason` 写成按语言的表（例如 `reason = { en = "...", zh-CN = "..." }`）时，界面现在按用户的语言显示。**可选**。
- [#4291](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4291) 新增图片生成插件的可选约定：入口接收 `mode`、`prompt`、`output_path`，返回 `{output_path, mime, alt, ...}`。**可选**。

### 2026-11-29

- [#4215](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4215) 插件包可以只带 `pyproject.toml` 和 `uv.lock`、不带 `vendor/`：用户第一次启动时确认后安装依赖，在那之前插件状态显示为 `dependencies_pending`。锁文件里只能有来自包索引、带哈希的 wheel。自带 `vendor/` 的老包不受影响。**可选**。

### 2026-11-28

- [#4219](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4219) 第一次启动、第一次使用、升级时，用户会看到按风险分组的权限确认，其中会列出「检查发现、但插件没有声明」的项。**建议改**：如实声明 `[permissions]`。

### 2026-11-27

- [#4089](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4089) 一批接口约定的修正：
  - `[plugin] dependencies` 里写表、空串或自己的 id，一直都不生效（依赖会被跳过），现在加载配置时还会多一条告警；带版本要求的改用 `[[plugin.dependency]]`。**必须改**（写法不合时，见上表）。
  - 运行超时的 run 状态是 `timeout`；入口自己写的 `timeout` 会生效，取消信号会传到插件。
  - `self.config.profile_create` / `profile_update` / `profile_delete` / `profile_activate` 可以用了，只能操作自己插件的配置档。
  - 面板数据和面板操作返回的 `NaN`、`±Inf` 会变成 `null`。
  - `BusList.filter` 新增 `<字段>_re` 正则过滤和 `since_ts` / `until_ts` 时间过滤。
  - `_ctx` 由宿主填写，插件不要自己往里塞字段。
- [#4164](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4164) 插件在自己开的线程、线程池、`asyncio.to_thread` 里联网、起进程、读写文件，同样算作这个插件在使用对应的权限。**建议改**：后台会用到的 `ask` 项加 `background = true`。
- [#4161](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4161) `register_llm_tool_async` 的 `error` 可能是 `plugin_stopped`。**建议改**（按 `error` 分支处理时）。

### 2026-11-26

- [#4131](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4131) 清退 6 个内置插件：`game_agent_minecraft`、`claude_companion`、`netease_music`、`music_pusher`、`jukebox_controller`、`app_launcher`。**必须改**（调用或依赖了它们时）。
- [#4125](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4125) 托管面板里，`FileDownload` 只能打开插件目录或数据目录里的路径；`ActionButton`、`ActionForm` 的 `confirm` 会弹出确认框（以前在面板里不显示）。**必须改**（打开别处路径时）。
- [#4126](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4126) 有 `[permissions]` 表的插件，只有声明了 `background = true` 的 `ask` 项（或写在 `require` 里的项），用户才能选「任何时候都允许」；还没有这张表的插件不受这条限制。**建议改**：补表时，后台会用到的 `ask` 项记得写 `background = true`。
- [#4099](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4099) 插件进程里的联网、起进程、读写插件目录以外的文件，都算作插件在使用对应的权限。**建议改**：在 `[permissions]` 里如实声明。
- [#4092](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4092) 冻结时，如果状态没能保存，这次冻结不再算成功；`PluginStatePersistence` 改为原子写入。**建议改**（见上表）。
- [#4118](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4118) 部分部署方式（如 Docker）下 `ctx.models.get_client()` 调用失败的问题已修好。**不用改**。
- [#3978](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3978) 访问宿主请一律通过 SDK（`ctx.models`、`push_message`、`ctx.reply_tail` 等）。**建议改**（用了其他方式时）。
- [#4124](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4124)、[#4150](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4150)、[#4157](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4157) 聊天工具注册和注销的结果更准确：请求没发出去时报 `busy`（以前报 `timeout`）；只由点组成的工具名（`.`、`..`）用同步方法注册也会抛 `ValueError`。**建议改**（按 `error` 分支处理时）。

### 2026-11-25

- [#4074](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4074) 用户的权限决定跟着安装来源走：插件换一个来源重新安装（比如本地换成市场）后，之前的「允许」要重新给。`ctx.permissions` 读到的状态也会跟着变。**不用改**：插件本来就要能处理「还没允许」。

### 2026-11-24

- [#4025](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4025) 按名字调用入口只认已登记的入口。别的插件（`call_entry`）只能调到 `@plugin_entry`、`__routers__` 里的入口和 `register_dynamic_entry()` 注册的入口，只写在 `[[plugin.entries]]` 里的方法和没声明的公开方法都调不到。宿主（界面、面板、Agent）按名字调用时还认 `[[plugin.entries]]`，没声明的 `async def` 公开方法这一版仍能调用（打弃用警告，提示以后的版本会拒绝）。普通 `def` 方法不管有没有声明都调不通，要改成 `async def`。`entry_<id>` 别名、以 `_` 开头的名字、property 一律调不到；带 `@llm_tool`、`@ui.context` 等 SDK 装饰的成员只能按注册的 id 调用。**必须改**（见上表）。

### 2026-11-23

- [#4009](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4009) 回复结束回调只发给已登记的公开入口；目标不合规时收不到回调。**必须改**（见上表）。
- [#4000](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4000) 新增权限 `system.network:listen`：自己开端口，或者用 `[plugin.service]` 的插件，要在 `[permissions.require]` 里声明它。`FakePermissions.request()` 已删除。**建议改**。
- [#3999](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3999) `@plugin_entry`、`@llm_tool`、`@on_event`、`@custom_event`、`@timer_interval` 等新增可选参数 `permissions=[...]`，用来给单个组件收窄权限；列出了插件没声明的 id，这个组件就不会注册；写在 `@lifecycle` 上会让插件加载不了。**可选**。详见[收窄某个入口或工具](/zh-CN/plugins/permissions#narrow-one-entry-or-tool)。
- [#3997](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3997) `self.config` 里读不到 `[permissions]` 表。**不用改**（以前读过它的要改）。
- [#3993](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3993) `neko-plugin check` 会标出自建事件循环（`asyncio.new_event_loop`、`asyncio.Runner`）和 `set_default_executor`：在这些地方运行的代码会丢掉调用上下文。**建议改**：用运行时自己的循环，或者 `asyncio.to_thread`。
- [#3982](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3982) 一批插件可见的修正：
  - 在 `async` 入口里同步重放 `BusList` 会抛 `NonReplayableTraceError`，改用 `await lst.reload_with_async(ctx)`。
  - 插件配合取消时，run 的最终状态是 `canceled`（以前记为出错）。
  - `get_os_activity_snapshot` 在插件进程里能拿到真实数据了。
  - 托管面板里的 `window.confirm` 不起作用，改用 `useConfirm()`。

  **建议改**（用到这些时）。
- [#4011](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4011) 内置插件都补上了 `[permissions]` 声明，可以拿来参考写法。

### 2026-11-22

- [#3940](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3940) `plugin.toml` 新增 `[permissions.require]` / `[permissions.ask]`，每一项都要写 `reason`，可选 `hosts`、`background`、`background_reason`。`neko-plugin check` 会扫描代码，和声明对照：有这张表却漏声明，报错，发布过不去；整张表都没有，给出告警。用户在启动确认里会看到哪些项没有声明。**必须改**（有表但漏了声明时）；还没有这张表的插件**建议改**。详见[权限](/zh-CN/plugins/permissions)。
- [#3961](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3961) 新增 `self.ctx.permissions.get(id)`（返回状态）和 `self.ctx.permissions.on_change(callback)`（只接受同步回调）。**可选**。
- [#3938](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3938) `plugin.sdk.plugin` 新导出 `PermissionDeniedError`、`SystemPermissionDeniedError`、`PermissionState`、`FakePermissions`。权限被拒时，`MemoryClient`、`plugins.call`、`call_entry`、`call_event` 返回 `Err(PermissionDeniedError)`。**建议改**：处理被拒的情况。详见[处理拒绝](/zh-CN/plugins/permissions#handle-a-refusal)。
- [#3975](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3975) 新增 `await self.register_llm_tool_async(...)` / `unregister_llm_tool_async(name)`，返回主程序那边的真实结果（`ok`、`error` 等）。同步版本不变。**可选**。
- [#3952](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3952) `loop.run_in_executor(None, ...)` 会带上调用方的上下文；顶层入口里的嵌套调用最多只能用到入口剩余的时间。`call_entry` 自己默认等 10 秒，需要更久要显式传 `timeout`。**建议改**（长任务插件，见上表）。
- [#3964](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3964) `POST /runs` 的 `idempotency_key` 生效：同一个插件、同一个入口用同一个键，拿回的是上一次的 run。**建议改**：每个新操作生成新键，只在重发同一个请求时复用。
- [#3947](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3947) `call_entry` 返回的错误里带上被调用方的 `error_type` 和 `issues`；`/runs` 会透传 `PLUGIN_OUTPUT_SCHEMA_VIOLATION`。**不用改**。
- [#3974](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3974)、[#3960](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3960) 市场升级、本地安装包、覆盖内置插件之后，用户可能要重新做权限决定。**不用改**。
- [#3928](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3928) `classmethod`、`staticmethod` 和 router 里的入口，也会从返回类型注解推断 `output_schema`，可能多出告警；动态入口注册没成功时，可以用同一个 id 重试。**不用改**。
- [#3741](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3741) `[plugin.models]` 和 `ctx.models.get_client()` 的用法不变；新安装的插件会自动用上默认的模型槽位，开箱就能调用。免费档有每日额度，用完返回 429 `agent_quota_exceeded`。**建议改**：处理 429。

### 2026-11-21

- [#3887](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3887)、[#3850](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3850) 显式写的 `[plugin_state] persist_mode = "off"` 真的会关掉持久化；`persist_mode` 写 `"always"` 或 `"disabled"`、`backend = "sqlite"`，以及非布尔值的 `enabled`，`check` 都会报错，发布过不去；`backend` 写错插件起不来，`enabled = "false"` 这样的字符串会被当成打开。**必须改**（见上表）。

### 2026-11-19

- [#3799](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3799) `ctx.query_memory` 以前总是返回占位文字，现在返回 `{"result": <召回内容，没有命中时为空串>}`；新增错误 `MEMORY_QUERY_NOT_READY`、`BUSY`。**建议改**（见上表）。
- [#3780](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3780) 新增只读的 `self.ctx.call_chain`，可以知道是谁调用了你。**可选**。详见 [SDK 参考](/zh-CN/plugins/sdk-reference)。
- [#3771](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3771) `@plugin_entry` 新增 `output_schema`：返回类型注解是 Pydantic 模型的入口，会自动检查返回值，不符合时只记告警；`strict_output=True` 时返回错误 `PLUGIN_OUTPUT_SCHEMA_VIOLATION`。**不用改**（可能多出告警）。
- [#3831](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3831) 打包元数据 `plugin.meta.json` 升到第 5 版，旧包第一次启动时会重新扫描；`[[plugin.entries]]` 里的 `timeout` 对 router 入口也生效，但只能比装饰器写的短。**建议改**：用当前的 `neko-plugin build` 重新打包。

### 2026-11-15

- [#3735](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3735) 插件共享目录：`self.shared_path(...)` 写自己的共享目录，`self.shared_path_of(plugin_id, ...)` 读别的插件的（要先在 `[plugin.shared] reads = [...]` 里声明）。**可选**。
- [#3726](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3726) 未打包的插件目录可以用短横线命名（`my-plugin` 对应包名 `my_plugin`）；`[plugin].id` 仍然用下划线。**不用改**。

## 工具链（`neko-plugin` 和发布） {#toolchain}

只影响命令行和插件市场发布流程，不影响插件运行。

- 2026-12-20 [#5076](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5076)：`check --release` 跑插件测试时不会写进用户的真实数据；测试要写插件数据，先用 `monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))`。
- 2026-12-20 [#5072](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5072)：插件放在自己的目录里时，跑测试不再扫描上级文件夹。
- 2026-12-20 [#5066](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5066)：插件测试能用自带的第三方包；`publish` 认得自定义包名。
- 2026-12-20 [#5073](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5073)：带 `uv.lock` 的插件发布时，先按锁文件补齐测试依赖。
- 2026-12-13 [#4814](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4814)：嵌套插件仓库里已排除的依赖符号链接不再误报。
- 2026-12-11 [#4778](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4778)：`check` 多输出几类运行建议（不影响退出码）。
- 2026-12-04 [#4462](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4462)、[#4466](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4466)：有 `uv.lock` 时 `sync` 严格按锁安装，`build` 默认不再带 `vendor/`（加 `--include-vendor` 才带）；过期的锁和非 PyPI 来源会被拒绝；Linux 上只用 manylinux 的 wheel。
- 2026-12-03 [#4409](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4409)：`plugin.*` 和插件自己的模块按第三方模块排序 import，旧的排法可能报 `I001`，用 `neko-plugin lint` 修。
- 2026-11-29 [#3722](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3722)：打包版的插件工坊能运行插件命令行；测试时会把 `vendor/` 加进 `sys.path`。
- 2026-11-28 [#4174](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4174)：打印的 `git push` 命令改用 `refs/heads/<branch>`。
- 2026-11-27 [#4148](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4148)、2026-11-25 [#4095](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4095)：`check` 的权限扫描结果和输出分组有变化。
- 2026-11-22 [#3965](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3965)、[#3942](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3942)、[#3900](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3900)、[#3898](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3898)：打印的命令加了引号；链接扫描跳过 gitignore 的路径；`check` 认 `document:parse`。
- 2026-11-21 [#3864](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3864)：`publish` 遇到 superseded 时退出码为 1，并打印市场的恢复链接。
- 2026-11-20 [#3829](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3829)：`check` 多出不阻塞的 `[ADVISORY]` 提示。
- 2026-11-15 [#3737](https://github.com/Project-N-E-K-O/N.E.K.O/pull/3737)：`neko-plugin init` 生成的项目自带 `AGENTS.md` 等编程助手说明。

## 往这一页追加 {#how-to-add}

合并了会影响插件的改动后，按下面的格式补一条：

1. 放进[完整列表](#full-list)对应日期的小节，没有就新建一个，日期用 GitHub 上的合并时间（UTC），新的在上。
2. 每条写清楚：PR 链接、改了什么（点出 API、`plugin.toml` 键或钩子的名字）、插件要做什么（必须改 / 建议改 / 可选 / 不用改）。
3. 「必须改」或「建议改」的条目，同时在页首的表里加一行。只影响命令行和发布的，放进[工具链](#toolchain)。
4. 现行用法写在 `docs/plugins` 的归属页面里，这里只链过去，不重复展开。
5. 中英文两页同步修改：本页和 [英文版](/changelog/plugin-host-changes)。
6. 只写已经合并、公开的行为变化。
