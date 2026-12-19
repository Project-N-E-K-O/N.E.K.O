# 共享进程、看门狗、按需启动

插件作者要守的规则在 `docs/plugins/runtime-model.md`。这里只讲改宿主时要知道的事。

## 1. 谁跑在哪里

入口是 `lifecycle_service.create_plugin_host`：先解析生效配置，再问 `TenantPlanner.resolve_placement`，得到 `SharedPluginHost`（共享进程里的一员）或 `PluginProcessHost`（独立进程）。判定顺序固定：

1. 总开关关掉 → 独立。环境变量 `NEKO_PLUGIN_SHARED_HOST_ENABLED` 优先于存下来的开关，默认开。
2. 技术上不合格 → 独立，用户也不能强行放进共享。不合格的情形：工作台项目、`isolation = "dedicated"`（`[plugin]` 或 `[plugin_runtime]` 任一处）、带 `vendor/` 或 `uv.lock`、编译过的模块、`ctypes` / `cffi`、`[plugin.service]`、改进程全局状态、动态执行、用 asyncio 启动子进程（Windows 共享进程的 selector 循环不支持）、扫描不完整（超过 200 个文件、单文件超过 1 MiB、语法错误）。
3. 用户手动指定的去向。
4. 看门狗对这个版本的降级记录。
5. 来源：内置进 `builtin_shared`（最多 16 个），市场进 `market_shared`（最多 12 个），手动安装和导入的默认独立。市场插件还要过信誉这一关（`tenant_planner.py` 的 `_evaluate_market_reputation`）：等级是 `restricted`、分数低于门槛，或 `shared_host_eligible` 为 `false` 的，也走独立。

- ⚠️ 源码仓库 `plugin/plugins/` 下的任何插件都算「内置」来源，包括第三方作者用 `neko-plugin init` 建在那里的。
- 配置解析失败、清单读不出来时，一律按独立处理，不要改成放行。
- `isolation = "shared"` 目前和 `auto` 没有区别，规划器只认 `dedicated`。

## 2. 两条路径共用一个内核

`TenantCommandKernel` 处理 `TRIGGER`、`UI_CONTEXT`、`CONFIG_UPDATE`、`CAN_FREEZE`、`FREEZE`、`CANCEL_RUN`。两边的差别只在外面：

| | 独立进程（`child_runner.py`） | 共享进程（`shared_worker.py`） |
|---|---|---|
| 生命周期钩子 | 每个钩子各自 `asyncio.run` | 同一个事件循环上的任务 |
| 定时器 | 每个一条守护线程 | 循环上的任务 |
| `startup` 里建的后台任务 | 钩子返回时被取消 | 一直跑到卸载，卸载时取消 |
| 重载 | 换新进程 | 卸载、清模块缓存、在同一进程里重新加载 |

新增生命周期步骤时两边都要改，并用 `test_shared_extension_host_processes.py` 这类真进程测试各跑一遍。`startup`、`freeze`、`unfreeze` 在调用前由 `ensure_async_lifecycle_handler` 检查，不是 `async def` 就不执行；`shutdown`、`config_change`、`can_freeze` 允许同步函数。

## 3. 看门狗和恢复

- 看门狗按插件记账同步阻塞。标准档：60 秒内 3 次 200 毫秒以上，或一次 1 秒以上，就把该插件降级到独立进程，并按版本记下来；换版本后重新计。阈值在 `tenant_policy_types.WATCHDOG_THRESHOLDS`。
- 共享进程崩溃或被回收时，宿主逐个重载受影响的插件，嫌疑插件降级。独立进程崩溃后**不**自动重启。
- 同步代码只能按「正在执行哪个插件的步骤」归因。往共享进程里加宿主自己的同步工作时，不要让它落在某个插件的执行范围里。

## 4. 按需启动和冻结

`lazy_activation_service.py`，完全 opt-in（`[plugin_runtime].activation = "on_demand"`，或用户在运行时页面改）。

- 资格由 `is_lazy_standby_eligible` 判定。会主动找上门的能力一律排除：`@llm_tool`、`@custom_event`、`reply_tail.register`、Hosted UI 面板、`[plugin.service]`、适配器、工作台项目。入口没有带 `properties` 的静态参数结构也排除。
- 已经在睡的插件升级后不再符合资格时，仍算待命（`is_standby_for_meta` 比 `is_lazy_standby_eligible` 宽），照样能被调用唤醒，直到定时巡检把它启动；只试一次，失败不重试。源码或调度设置一时读不出来时不启动，等下一次巡检。
- 唤醒点只有五处：`trigger_service`（`/runs`）、`dispatch_service`（跨插件调用）、依赖它的插件启动（`lifecycle_service`）、`wake_at` 到期、巡检发现它不再符合待命资格（`_start_outgrown_plugin`，默认 10 秒一次）。**Hosted UI 的 context 和 action 不会唤醒**，所以带面板的插件必须排除；想放开，先给 `ui_query_service` 加唤醒。
- `can_freeze` 在冻结前会被问两次，所以作者那边的约定是「不许有副作用」。出错、超时、返回值类型不对都算否决。
- 冻结会停掉这个插件，照常跑 `shutdown`。独立进程随之退出；共享进程里只卸载它自己，没有别的插件了才停进程，所以进程级的状态不一定清掉。恢复是一次完整的新启动；只有真的恢复了保存的状态才跑 `unfreeze`。
- `wake_at` 只在 N.E.K.O 运行期间有效，不唤醒操作系统，也不叫醒用户手动停掉的插件。
