# 宿主和别的子系统的交界

## 1. 任务大脑只看在运行和待机的插件

NekoPower 的任务大脑挑插件时，候选集是这样筛出来的：

1. `nekopower/host/plugin_runs.py` 的 `PluginCatalog.plugins()`：只留 `status` 是 `running` 或 `standby` 的。`status` 由插件服务的 `query_service._resolve_plugin_status` 给出：真的在跑才是 `running`；按需启动的插件没有在跑、但调用会把它叫起来，是 `standby`；其余是 `stopped` / `load_failed` / `dependencies_pending` / `source_missing`。
2. `nekopower/host/selection.py` 的 `routable_plugins`：去掉 `passive` 的插件和没有可见入口的插件。
3. 入口可见性（`is_entry_hidden`）：入口元数据里 `agent_auto` / `agent_exposed` / `llm_exposed` 任一为 `False`，或 `agent_hidden` 为 `True`，就不可见。`entries` 字段缺失时算有一个默认入口 `run`；是空列表则这个插件没有可见入口。
4. id 以 `__llm_tool__` 开头的入口先被摘掉。那些是注册给主对话模型的工具，归另一条派发路径，留着会让两边抢着派发。

这些规则是从旧分析器原样搬过来的，因为对插件作者承诺过「入口怎么被选中」不变。`tests/unit/nekopower/test_contract_plugin_selection.py` 守着这份契约，改筛选规则前先看它。

对宿主这边的含义：

- **一个插件只要在运行或待机、不是 `passive`、带可见入口，它的入口描述（含参数提示）就会进每一次选择**，和它当下有没有活干无关。`nekopower/host/decision.py` 的做法是：全部候选的描述加起来不超过 `AGENT_PLUGIN_DESC_BM25_THRESHOLD` 个 token 时，整份直接进选择提示词；超过了才先做本地文本匹配加一次粗筛的模型调用来收窄。也就是说常驻入口越多，要么提示词越长，要么每次选择多一次模型调用。
- 所以内置插件的 `[plugin_runtime].auto_start` 默认值不只是「开机启不启动」，它还决定这个插件的入口描述会不会长期占着选择提示词。入口多的适配器类插件尤其明显：`mcp_adapter` 即使一个 MCP 服务器都没配，自带的静态管理入口也有好几个。它现在默认不自启；代价是真要用 MCP 得先手动启动它。
- 给内置插件开自启动、或给一个常驻插件加一批对模型可见的入口之前，先想清楚这笔常驻开销。只给界面或别的插件用的入口，标成对模型不可见。

## 2. 新的 SDK 语义一律 opt-in

规则：给 SDK 或它背后的宿主端点加新语义时，**不带新参数的既有调用方，行为要逐字节不变**。新行为挂在一个显式的参数或标记后面。

理由：一个还没有任何使用者的新子系统，不该顺手改掉今天就在跑的端点的默认语义。opt-in 也让评审的争议面从「好几处行为变更」缩成「一个开关」。

这条规则落地过的例子在 `main_routers/game_router/runtime.py`（小游戏 SDK）：

- 说话端点的 `wait_for_audio_completion` 是请求参数，默认 `False`。写死成等待的话，内置小游戏的客户端超时比它短，每一句台词都会超时。
- `_public_route_state` 的字段白名单只对带 `_sdk_route_instance_id` 的路由生效。对所有路由生效的话，会砍掉内置小游戏用来设开局状态的字段。
- 会话校验只对带 `sdk_route_instance_id` 的请求强制。历史语义是「不带就不校验」。

怎么用：

- 评审「大块新增 + 顺手改核心路径」的改动时，先划一条线：**今天有没有用户在跑这条路径**。线内的按 opt-in 收口，不收口不合并；线外（纯 SDK 内部）记成「第一个真实接入之前必须补」的清单，不拦。
- ⚠️ 判断「是不是真回归」要去翻现有调用方的代码（比如内置小游戏的前端脚本），不要只靠读后端推理。上面两条都是翻了调用点才确认的，而且实际影响比推断的更严重。

## 3. 插件和记忆的边界

现行规则：**插件不直接操作用户的私聊记忆。**

- SDK 给插件的记忆接口是只读的：`MemoryClient` 只有 `search` 和 `get_persona`（`plugin/sdk/shared/memory/client.py`），经插件服务的适配层（`plugin/server/application/memory/`）转到记忆服务。
- 目标用 `MemoryTarget` 表达，分 `private` 和 `scoped` 两种。`scoped` 带 1 到 8 个 `MemorySubject`，主体类型是 `group_chat` / `participant` / `group_participant`（`plugin/sdk/shared/contracts/memory.py`）。
- 接聊天平台的插件（群聊、第三方私信）要读写记忆，走按主体划分的群组记忆（记忆服务的 `/internal/memory/{角色}/scoped_*` 一组接口）。不许去调主对话用的那几个接口（开新会话取上下文、逐轮写入、结算）。那样会把平台上别人说的话写进用户和角色的私聊记录，后面的记忆整理都会把它当成用户本人的对话。

⚠️ 这条目前是**约定，不是技术上的权限收口**。记忆服务对本机回环来的调用只认「是不是本机」，不认调用方是谁（`utils/instance_access.py` 的 `_local_native`）；插件子进程也能直接 import 宿主的模块。所以：

- 把一个插件移出仓库，**不等于**它就调不到这些接口了。别把「移出去」当成权限收口写进说明里。
- 真要禁止，得在记忆服务这一侧加限制。在那之前，评审插件相关改动时把这条当硬性约定来查。

另外：记忆服务里按角色名寻址的写接口受「角色释放围栏」保护，被围栏时返回 409。插件打这些接口要能处理 409。见 `references/adjacent-fences.md`。

## 4. `[MESSAGE FORWARD]` 日志和占位符替换

插件服务日志里的这一行：

```
[MESSAGE FORWARD] Plugin: X | Source: … | Priority: N | Message ID: … | Content length: L
```

是插件消息被转发时打的（`plugin/core/communication.py` 的 `_forward_message`），**早于宿主对消息做的任何处理**。读它的时候注意：

- `Content length` 只算文字部分。只带图片的推送（比如纯截图）长度是 0，不是内容丢了。
- 同一条内容在去重窗口内重复转发，只打一行 `suppressed N duplicates`。
- 它反映不了占位符有没有被替换。

占位符的契约（写在 `plugin/sdk/plugin/base.py` 里 `push_message` / `finish` 的说明中）：插件文本里可以写 `{MASTER_NAME}` / `{LANLAN_NAME}`，由宿主在**注入边界**按会话替换，因为插件不知道这段文本最后会进哪个会话。

- 替换的唯一实现是 `main_logic/core/callback_render.py` 的 `apply_role_placeholders`。新增「把插件文本注入给模型或显示给用户」的位置，都要过这个函数，不要另写一份替换。
- 名字为空时占位符**原样保留**，不替换成空串。这是有意的：留着字面量比留一个空洞不容易误导。
- 主日志出于隐私不打指令原文。所以不能凭插件侧的日志断言「宿主没替换」；要验证，用同样结构的回调直接调 `_build_callback_instruction(..., master_name=...)` 看结果。

## 5. 已有文档写清楚的取舍，评审里别再翻

**插件页面写路由的 token**（`docs/design/security/local-mutation-auth.md`）。会反复出现两类互相矛盾的意见，都按现行规则回复：

- 「页面路由应该强制 token」→ 不收。市场上已发布的插件页面不带 token，强制会让它们失效。对完全匹配或已配置的来源，它们本来就能读到 token，强制不增加边界。例外是 NAS 的 hostname 兜底：同一台 NAS 上别的端口的页面能过来源校验，却因为 CORS 读不到 token，强制 token 拦得住它们。默认不强制是为了兼容做的取舍，公网部署者可以自己开 `NEKO_PLUGIN_PAGE_MUTATION_REQUIRE_TOKEN=1`。
- 「只靠 hostname 兜底通过、又没有 `Sec-Fetch-Site` 头的请求应该拒绝」→ 不收。浏览器对纯 HTTP 的局域网来源不发这个头，这时「外层代理改了端口的市场插件页面」和「同一台 NAS 上别的端口的应用」在请求上分不开，按市场插件优先放行。反过来「带了 `same-site` / `cross-site` 也应该放行」同样不收。
- 新增插件页面会直接调用的写路由，用 `PluginPageMutationGuardedRoute`。

**回复尾图**（`docs/plugins/reply-tail.md`）。已经定下、文档里写明的行为：一次调用的上下文从工具调用那一刻起保留 120 秒；整条回复的附件提交阶段有 5 秒期限；原文一直不可见的图片到期丢弃。评审里出现下面这些，按既定结论回复：

- 「把提交附件挪到回合收尾之后，或放进后台任务」→ 不收。连接卡住时后面的发送同样会卡，挪了省不下等待，还会和下一轮并发，归属要重新论证；5 秒期限已经封顶。
- 「120 秒应该从回复结束起算」「连接写异常应该记成 uncertain 而不是 failed」→ 不收，现行为已在文档里说明。

**知识包市场订阅**（`plugin/server/routes/knowledge_market.py` 的模块说明）。几条容易被当成 bug 的设计：

- 插件服务这边的任务到 `stage: "staged"` 就结束。包有没有真的可用，由市场页去对 `GET /market/knowledge/subscriptions` 的结果，不由这个任务负责。
- 退订请求带上已知的全部版本，只作废列出的版本；包不在、或装的是列表外的版本，都算成功。重复发送是安全的。
- 插件服务从不直接和记忆服务说话，知识相关的读写都经主服务的代理。
- 配对用的令牌沿用插件市场已有的那一个，不为知识包另设权限更窄的令牌。「应该用更窄的令牌」这类意见按「和现有插件市场配对一致，没有引入新权限」回复。

**`PluginRuntimeRegistry` 锁序、读锁回调与运行取消宿主绑定**（`plugin/core/runtime_registry.py`、`plugin/server/application/plugin_projects.py`、`plugin/runs/manager.py`、`plugin/runs/trigger_service.py`）。几条已定不变量与取舍：

- **按 `1 -> 2` 锁序预取宿主读锁防半提交 + 锁内严禁重 I/O**：`update_plugins_batch`、`update_plugin_meta`（涉及 `remove_if_none` / 历史加载失败 / `pending_load_recovery` 分支）以及 `_remove_project_entry_sync`（当项目存在已加载插件时）在修改元数据或落盘 `store.remove_record()` 之前按 `1 (_plugins_rwlock write) -> 2 (_plugin_hosts_rwlock read)` 预取宿主读锁，并在回调 / `store.remove_record()` 返回后按需获取 `5 (_lifecycle_lock)`（回调本身不持 `_lifecycle_lock`），确保锁超时干净中止、不会留下「磁盘已删但运行时元数据残留且无法重试」的半提交。现状上 `store.remove_record()` 位于宿主读锁窗口内，会获取项目存储自身的叶级 `RLock`（绝不反向取注册表锁）并读写整个项目清单 JSON（含 `fsync` 及 Windows 占用退避重试，首次退避 5ms）；因此应将 `<1ms` 视为优化目标而非既有约束，同时守住硬红线：读锁窗口内严禁引入重 I/O、网络调用或嵌套获取注册表锁。
- **`bind_execution_handle(None)` 延迟恢复用 `timeout=0` 非阻塞探查**：`SharedPool.detach_tenant` 等异步清理路径会调用 `bind_execution_handle(None)`；触发 `FAILED + pending_load_recovery` 恢复检查时使用 `acquire_plugin_hosts_read_lock(timeout=0)`（`RWLock` 对 `timeout <= 0` 走纯非阻塞快速路径，不受时钟回拨影响且不刷 `ERROR` 日志），绝不阻塞事件循环；若遇写锁争用，保留 `pending_load_recovery=True`，交由后续无错误/非手工 `detach_host`（`target_state is None`、`not manual`、`error is None`，覆盖无 `expected_host` 分支以及 `SharedPluginHost._pop_host_table_entry_sync` 所走的 `expected_host` 失配分支——只要在 `2 (write) -> 5` 锁下确认 `existing is None and rec.execution_handle is None`）或后续健康元数据刷新（`register_plugin_meta` / `update_plugin_meta`）自愈。
- **`detach_host` 在宿主表与句柄均清空时完成延迟恢复**：无论是无 `expected_host` 分支（`popped is None` 且无条件清空 `rec.execution_handle = None`），还是带 `expected_host` 的失配分支（`existing is None` 且 `rec.execution_handle` 为 `expected_host` 或已为 `None`），只要满足 `target_state is None`、`not manual`、`error is None` 且记录处于 `FAILED + pending_load_recovery=True`，都在 `2 (_plugin_hosts_rwlock write) -> 5 (_lifecycle_lock)` 锁保护下原子完成恢复转 `REGISTERED`（手工冻结则转 `FROZEN` 并保留 `last_error`）；这既保持状态机自洽，也是 `bind_execution_handle(None)` 遇写锁争用放弃探查后、生产路径经 `SharedPluginHost._pop_host_table_entry_sync` 调用 `detach_host(..., expected_host=self)` 仍能自愈的关键分支，不收「仅在 `popped is not None` 时才恢复」或「仅在 `rec.execution_handle is expected_host` 时才恢复」的收紧建议。
- **`RunRecord` 执行期宿主句柄直投取消 + 快照新鲜度回退边界（闭环 `#4951`）**：`RunRecord` 是 Pydantic `BaseModel`，活宿主实例不进入可序列化字段，而是存放在 `plugin/runs/manager.py` 的线程安全、fork 隔离侧表 `_RUN_EXECUTION_HOSTS`（优先 `weakref.ref(host)`，仅对不支持弱引用的测试桩兜底强引用；`trigger_service.py` 通过 `on_host_resolved` 在派发前绑定、遇 `HostFreezingError` 拒绝后恢复为等待派发态 `_BOUND_HOST_PENDING_DISPATCH` 并在唤醒 `woken_host` 后重绑，且若运行在首次待机唤醒或 `HostFreezingError` 重唤醒窗口内已被取消则在进入 `_execute_trigger` 前直接中止派发并落终态 `canceled`；终态提交、完成队列驱逐、关停 `shutdown_runs`、`set_run_store` 与 `os.register_at_fork` 均必清理）。`cancel_run` / `_propagate_cancel_to_plugin` 优先直投已绑定的原执行宿主（不查全局 `plugin_hosts` 快照、不争 RWLock、绝不误杀重启后的新一代宿主；原宿主已被 GC 回收时写入墓碑直接放弃，受 `on_host_resolved` 管理但尚在待派发/唤醒窗口内的运行亦直接跳过全局快照回退，避免向旧冻结宿主或刚唤醒的新宿主发送无意义 `CANCEL_RUN`）。仅当运行未被 `on_host_resolved` 接管（旧调用方或单测直接调用 `_propagate_cancel_to_plugin`）时回退到 `PluginRuntimeRegistry` 快照缓存新鲜度 + `_deferred_cancel`，严格区分显式写锁作废（`timestamp == 0.0`，绝不对旧宿主误发取消）与普通 TTL 过期（耗尽重试后兜底取消）。
