---
name: nekopower
description: NekoPower（喵能力，`nekopower/`）的不变式、跨进程契约和不显然的既定规则，外加设计稿的导读。改 `nekopower/`、`app/agent_server/`、主对话的派发 / 查询工具、键鼠和浏览器工具、使魔空间之前读。
---

# NekoPower（喵能力）

设计稿是 `docs/design/nekopower-rewrite.md`，很长，按下表挑着读。这份文档只写设计稿里没有、或者埋在落地说明里容易漏掉的规矩。叫法（界面「使魔」= 代码 task agent）见 `.agent/rules/neko-guide.md` 的「NekoPower 术语」。

## 动哪里，先读设计稿哪一节

| 要动的 | 代码 | 设计稿 |
|---|---|---|
| 主对话的派发 / 查询工具、旁听、汇报回流 | `main_logic/core/tool_calling.py`、`callback_render.py`、`app/agent_server/`、`nekopower/host/task_brain.py` | 第 6 节；落地出入 6.9、6.10 |
| 台账、任务偏好、能力清单 | `nekopower/host/ledger.py`、`preferences.py`、`capabilities.py` | 第 5 节、6.9 |
| 角色、编制、使魔库、履历、等级与按需工具 | `nekopower/host/families.py`、`orchestrator.py`、`growth.py`、`task_agents/` | 第 17.19～17.24、18 节 |
| 工作副本、分支/PR 交付与非 git 并行写 | `nekopower/host/worktrees.py`、`_copy_trees.py`、`tree_work.py` | 第 17.8、17.12、17.20 节 |
| agent runtime（循环、缓存、压缩、Plan、Monitor） | `nekopower/runtime/`（含 `precompact.py`、`tools/plan.py`、`tools/monitor.py`） | 第 7、8 节；8.9 |
| 能力网关、权限 | `nekopower/host/gateway.py`、`permissions.py` | 第 10 节 |
| 键鼠、日常浏览器、静默无头浏览器 | `nekopower/builtin/` | 第 11 节；11.9 |
| 使魔空间、插件共享空间、磁盘清理、内置 Cron | `nekopower/host/space/`、`space_keeper.py`、`storage.py`、`cron.py` | 第 12 节；12.5～12.7 |
| 还没定的、没验证过的 | — | 第 15 节 |

设计稿和代码对不上时以代码和测试为准。上限、时限都在 `config/nekopower_settings.py`（新加的可调参数也放这里），提示词在 `config/prompts/prompts_nekopower*.py`，测试在 `tests/unit/nekopower/` 和 `tests/unit/test_agent_*.py`。

## 三样东西别混

- **neko 插件**：任务大脑直达 `/runs`。这是主路径，一步能办完的事根本不开 task agent。
- **task agent**：插件选不中、或要多步才开。它和插件是平级的两条路。
- **task agent 经网关调插件**：小路。`delivery`、`needs_confirmation`、`clarify`、deferred 在这条路上的处理和直达不一样（6.2 节）。讨论插件结果怎么处理时先讲直达。

## 不变式

1. ⚠️ **「喵能力开没开」主服务和 agent 进程必须是同一个判断**：总开关开着即算开。键鼠、日常浏览器、静默无头浏览器、插件四个子开关全关时，任务脑、宿主支持和使魔照常启用（`#4169`、`#4246`）；使魔需要某项被关的能力时，经网关的 `enable_capability`（`capability_call` 的一个名字，不是第三个工具）请用户打开，走和其他权限一样的审批，问句里不带使魔写的字。主服务是 `main_logic/core/notify.py` 的 `_is_agent_enabled()`（开场那句、两个工具、换会话时的「正在办的事」，三者同有同无）；agent 进程是 `app/agent_server/nekopower_mount.py` 的 `nekopower_on()`（派发受不受理、旁听跑不跑）。只改一边的后果：她手里没有工具，旁听却替她把事派了出去。再改这个判断时两处一起改。
   - 请求打开的批准只在发问时的运行期和设置修订号还成立时才算数（`_Cleared.still_valid`，由 `current_run` + `current_rules` 在**发问之前**取）：另一个会话追加了文字、或设置收紧又恢复，旧批准既不能用来打开开关，也不能换来 `grant_run` 的免问借用。dsh 预批准（`clear_call`）同理。
   - 插件的打开是 `set_agent_flags` 起的后台任务：已有任务在跑就等它，不重发（重发会让前一个任务以 `PLUGIN_ENABLE_SUPERSEDED` 结束）；等的是这次调用自己起的那个（`_on_plugin_task`），不是之后从全局再读的；被更新的任务接替且开关仍开时，跟到新任务。
2. **要主对话模型记住的东西，按它十轮就失忆来设计**。它约每 `SESSION_TURN_THRESHOLD` 个用户轮次换一次会话，只留几条消息加摘要。所以派发、查询都不带编号，任务记录只在台账里，换会话时从 `/nekopower/brief` 现取。
3. **一轮只有一个判断者，旁听没有执行权**：她调了派发，这一轮就不旁听；只有她派发了或口头答应了才立案，她说不做就不做（6.4 节）。
4. **「先回一句、后台再判」的设计，先问后台的结论能不能推翻先回的那句**。能推翻就必须走改口提醒（6.5 节），不能让回执和后来的结论悄悄不一致。
5. **启动链路上不建宿主**。`mount_nekopower_host` 只登记回调；`nekopower.host.mount.get_host()` 才建，`peek_host()` 不建。只读的入口（任务列表这类）不要为一次读去建宿主，照 `restore_hud()` 先看台账文件在不在。
6. **分层**（`scripts/check_module_layering.py`）：`nekopower/runtime/` 和 `nekopower/builtin/` 只用 `config`、`utils`；`nekopower/host/` 不 import `memory`、`knowledge`、`main_logic`、`main_routers`、`services`，到主对话只经 outbox，到插件只经 HTTP。`tests/unit/nekopower/test_guard_coverage.py` 守着各守卫脚本的目录名单里有 `nekopower`。
7. **委托的终态和给她的汇报在同一个事务里写**：`Reporter.transition(..., report=reporter.task_result_report(...))`。新加的结束路径不要先改状态、再单独写 outbox。
8. **消耗**：动到模型调用（次数、token、延迟）的改动，PR 描述里给改动前后对比，有增加要维护者点头（6.8 节）。固定开销的上限有测试守着，超了先想办法省，不要直接抬上限：
   - 主对话每轮：`tests/unit/test_task_tools_budget.py` 的 `ON_LIMIT`（设计稿正文里的 221 是旧数）。
   - 主对话第三个任务工具「问使魔」（`ask_task_agent`，`nekopower/host/main_ask.py`）会调模型：它是会话只读副本的一次回答，有单独的每小时额度（`ask_task_agent_max_per_hour`）。查询（`query_tasks`）仍然不调模型，别把两者合并。
   - task agent 每次请求：`tests/unit/nekopower/test_builtin_tool_budget.py`。
   - 决策模型每条路径调几次模型：`tests/unit/nekopower/test_host_decision.py` 里的断言。查询任何情况下都不调模型。
   - 给 task agent 加工具，默认按「用到才加载」做，固定开销先量。
9. **发给模型的提示词**：
   - 发给免费档的提示词必须带水印，否则请求被拒。`prompts_nekopower_brain.py` 的提示词表有测试守着（`test_host_decision.py`），新加一张表要登记进那条测试。
   - 不传 `temperature`（`scripts/check_no_temperature.py` 扫全仓库，`nekopower/` 在内）。
   - task agent 的系统提示和自带工具定义保持英文，不翻译（`#4244` 已重写 6 大段并引入 `SYSTEM_PROMPT_DYNAMIC_BOUNDARY` 拆分静态全局缓存前缀与动态尾部，快照版本 `snapshot._VERSION = 5`）。改动要更新快照：`NEKOPOWER_UPDATE_SNAPSHOTS=1` 跑 `tests/unit/nekopower/test_prompt_snapshot.py`，再看 `snapshots/` 的 diff。
   - 界面上不出现 skill / 技能书。「给 task agent 一个 skill」在实现里就是按组加载的说明加工具定义（网关内置组与顶层 `more_tools` 四组），不做通用的技能加载机制。
10. **键鼠和双轨浏览器在 task agent 自己的循环里**：三组细粒度工具（`keyboard_mouse` 的 `computer`、`browser` 的 17 个 `browser_*`、`headless_browser` 的 17 个 `headless_*`）加各自的说明，经能力网关给出。没有里层循环，没有哪个工具自己调模型。实现留在 agent 进程（`nekopower/builtin/`），不进运行时子进程。浏览器直接走调试协议，不依赖 browser-use、Playwright。
11. **有窗口的浏览器留给用户，无头轨总是自动回收**：应用自启的有窗口日常浏览器（`browser`）只在「保存了有变化的浏览器设置」和「退出应用」时关它；任务办完、全部终止、自动停用、关开关、关总开关都留着，窗口和调试连接都不动，用户自己关掉后再用先问（此询问规则仅适用于应用自启的有窗口浏览器，不适用于 `attach` 接管的用户日常浏览器，后者应用永不关闭只断开连接；见 11.6 节的两张表）。独立静默无头浏览器轨（`headless_browser`，独立 `browser_headless_profile`，绝不 `attach` 日常 Chrome）在空闲 180 秒、关开关、`end_all`、改可执行路径或应用退出时一律关闭回收。
12. **使魔空间（`task_agent_space`）只有宿主写**，task agent 用 `note_lesson` 提交；细节见 `references/host.md`。
13. **插件契约不动**：`/runs`、`push_message`、`@llm_tool`、投递语义、`_ctx` 注入的字段、可见性开关（第 14 节「必须守住」）。
14. **和桌面壳的契约点**（主仓库这边要保持，改了要同步壳）：`agent_builtin_activity` 事件、`GET /api/agent/builtin/activity`、`POST /api/agent/builtin/stop`（11.8 节；`headless_browser` 静默运行不发横幅事件）；`POST /api/agent/system_resume` / `POST /nekopower/system_resume`（系统唤醒缓冲与外部 HTTP 连接池重置，绝不懒构造宿主）；`task_update` 事件和 `/tasks` 的形状（含 `familiar` 字段）、任务状态值（6.10 节、17.24 节）；新手教程依赖的 DOM id 和 `AgentHUD.*`。没有壳时（源码运行、Docker）没有横幅，操作照常。

## 已经定了，不要再当选项提

- OpenClaw 不接。
- 内置运行时只维护移植来的核心循环，不 fork 上游、不换成别的 SDK。
- 系统级原生沙箱不做、不再跟进（owner 2026-11-28 定）。仓库里的 seccomp 配置只服务 Docker 部署镜像里的浏览器。
- 长期留存脱敏（复盘 / 经验条目打码）不做、不再跟进（owner 2026-11-28 定）。
- 键鼠操作时不阻止用户介入（不做系统层键鼠输入过滤，owner 2026-11-28 定）。
- 子使魔转正不做；成员坐上老大位不做；使魔停掉另一只正在办的一轮不做；合并掉的成员不进使魔库（履历归接手方）；编制调整不能设成「总是允许」，规则派生老大也要先问（owner 2026-11-29 定）。
- `wait_agent` 维持移除不做；后台任务三个不合并、看图不并进读文件（owner 2026-11-30 定）。
- 等级第一版只展示、不挂权限；升级播报从 3 级起，查询（`query_tasks`）不带等级（owner 2026-11-30 定）。
- 硬件休眠唤醒（如 Win32 `SetWaitableTimer`）不做（决策 7A）：内置 Cron 和定时唤醒只在进程内存里调度，配合唤醒 60 秒宽限与漏跑最多补 1 次。
- task agent 的额度将来按用量算。现行按次扣是过渡（第 15 节），不要再设计按次数的方案。
- 退出应用时关浏览器。

## references

- `references/runtime.md`：改 `nekopower/runtime/` 前读。移植代码怎么动、模型给的正则、目录搜索、上下文裁剪和落盘里定过的取舍。
- `references/host.md`：改 `nekopower/host/`、`app/agent_server/` 前读。调插件、叫停、查询和旁听里定过的评审意见，使魔空间里「看着像 bug、其实有意」的清单。
- `references/builtin-tools.md`：改键鼠、浏览器工具或它们的加载方式前读。用到才加载的规则和已知缺口、浏览器收尾、测试上的坑、Docker。
