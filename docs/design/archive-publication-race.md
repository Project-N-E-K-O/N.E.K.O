# 角色发布前如何排空旧归档

周期归档可能在 Main 替换同名角色后把旧记录写到新角色的目录。本轮把候选扫描和写盘分开。读取后身份已经变化就丢弃本轮旧判定。已经开始的写入必须完成，或让本次释放明确失败。正常聊天和启动流程无需等待归档扫描或星图模型响应。

## 当前处理

1. `archive_sweep` 先通过 `routes.published_character_identity` 记录规范化角色的显式发布标识和本机 recent 文件代次。复查名册后，首轮反思读取只检查已有路径，不创建目录。候选 ID 只在原发布身份下可用于写入。快照恢复或长期记忆同步可以保留角色名字和 ID，另用 `.long_term_generation` 区分替换前后的磁盘视图。各存储在拿到提交锁后重新核对代次，避免等待锁期间发生恢复时误归档同 ID 的新行。分进程发布时仅显式标识变化也会让旧判定失效。显式发布会在重建组件前清除该名字的旧事实与人格缓存，并按新身份计算群聊主体和星图缓存探测间隔。即使本轮重建失败也不能复用旧视图。普通配置重载仍保留缓存，所有角色的共享锁继续复用。
2. 每次可能落盘的操作都要在同一个事件循环上同步检查准入并进入 `lifecycle_gate.periodic_write`。租约覆盖反思和人格证据计数、分片选择、日志与活动视图提交、分片追加，以及可能初始化存储的读取、群聊主体归档、弱事实归档。星图模型调用在租约外，只有成功或失败标记写盘才申请租约。即使调用协程被取消，`await_retirement` 也会等整个已接收的操作完成，再向上层传递取消。
3. `release_character_resources` 从释放开始拒绝同名新写入。退休后无论调用方是否要求发布门禁，都要在获取结算锁和重载锁前等该名字的在途写入结束。沿用原 2 秒排空与锁等待预算。排空超时返回 503，释放本次令牌，继续保护已登记的物理操作。调用方撤回的令牌不得被迟到请求重新使用。不同角色独立排空，普通前台写的排空策略保持原样。
4. 收到明确释放成功后，发布方才可以替换对应文件。工坊无法确认释放时允许退订，保留关联角色和记忆，另行清理。发布方依旧需要处理连接失败与超时，令牌只能撤回自己持有的声明。
5. 工坊清理角色前与普通删卡一样持有发布门禁，等待已准入的外部导入结束。只要一个角色未确认释放，就保留该物品关联的全部角色和记忆，撤回本次声明并恢复待处理任务。角色名册提交删除后，即使后续清理失败，也不撤回已删角色的门禁。重新订阅时按新角色的发布代次恢复准入。若通知未送达，补发前在配置锁内核对磁盘名册、UID 和 recent 文件代次。删除、替换或代次改变的角色退出补发队列。
6. 分进程运行时，Main 单独重启会重置 recent 的进程内计数。旧角色与同名新角色可能得到相同代次，原角色也可能换一个代次。工坊释放时，Memory 核对磁盘角色 UID 并把它和本次声明一起保存。Main 首次同步已在册的工坊角色时会核对 UID，补偿上一次进程退出前未送达的发布。Memory 只有在磁盘名册证明新 UID 唯一且与旧 UID 不同、组件重建成功并再次确认 UID 后，才撤回对应旧角色的声明。相同 UID、缺少 UID、重复 UID 和其他持有者都不能靠计数变化解除门禁。

## 回归验证

```powershell
uv run python -m pytest -q tests/integration/test_archive_publication.py tests/integration/test_archive_sweep.py tests/unit/test_memory_reload_shared_state.py
uv run python -m pytest -q tests/unit/test_workshop_memory_release.py tests/unit/test_workshop_main_restart.py tests/unit/test_workshop_unsubscribe_theater_cascade.py
```

探针使用临时目录、合成角色、真实 `archive_sweep` 单轮调度、角色释放与准入、反思引擎、事件日志和分片写入。它用事件控制交错，不靠睡眠碰运气。配置、无关后台工作与 SQLite 处置均替换为测试对象。通过原子替换活动文件并更新发布标识模拟 Main，不启动服务器或真正的第二个进程，也不测试整个目录替换和云同步互斥。

常规回归在初读、引擎重读、写入线程、分片追加处插入可控停顿，还覆盖线程或分片提交期间取消、仅发布标识变化、仅本地代次变化、令牌补偿、超时和旧模型结果。断言包括释放响应的先后次序、活动视图、事件快照和磁盘分片。只读扫描可以跨过释放返回，先前的写入不得跨过成功响应。测试使用本地临时数据和模拟模型。

## 修复前的故障基线

在 [#5023](https://github.com/Project-N-E-K-O/N.E.K.O/pull/5023) 落地后重跑原独立探针，2 个控制样例正常，20 个交错场景命中已知故障。以下内容记录当时的现象和调用方行为，便于回查。

初始只有满足归档条件的 `old/r1`。四种状态分别为释放并持有发布门禁、仅退休该名字的派生任务、同进程模拟重新发布、分进程模拟重新发布。前两种不替换活动文件，后两种先持有门禁再写入还不应归档的 `fresh/r1` 和独立的 `unrelated/r2`。表中结果取自恢复旧任务并等到实际线程结束之后。

| 暂停位置 | 释放后未重新发布，两种门禁 | 同名重新发布，两种进程模型 |
| --- | --- | --- |
| `sweep_read` 扫描读完旧列表 | 旧行被归档 | 按旧判定重新查 ID，误归档 `fresh`，只剩 `unrelated` |
| `archive_read` 归档引擎读完旧列表 | 旧行被归档 | 旧列表写回，两个新行均消失，分片新增 `old` |
| `worker` 已派出日志写入线程 | 旧行被归档 | 同上，调用方在发出写入之前检查一次仍有窗口 |
| `cancelled_worker` 线程已启动，取消并等到调度协程退出 | 活动列表清空，分片无新增行 | 两个新行均消失，分片无新增行，日志有 `old` 快照 |
| `before_append` 事件及活动视图已提交，尚未追加分片 | 释放后仍向分片写入 `old` | 两个新行仍在，发布后分片混入 `old` |

### 修复前的保护缺口

- [周期扫描](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/evidence_loops.py#L1304) 在第一次异步读取前检查准入。[角色释放](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/runtime.py#L763) 会退休派生任务并按请求持有发布门禁。[任务登记表](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/task_registry.py#L97) 没有把这个扫描登记为逐角色派生任务。只在持有门禁时排空前台请求和 post-turn 工作，两个锁的等待也不涵盖这轮归档。HTTP 和进程内 ASGI 均经过前台中间件，无法拦下独立的后台扫描。
- [归档引擎](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/reflection/evidence_flow.py#L265) 按 ID 重读条目，检查保护与抑制状态，不验证与扫描时是否为同一角色。写入回调使用此前读出的完整列表。引擎的本地异步锁无法约束另一个进程中的文件替换。仅刷新名册或再次检查名字已开放也会放过同名新角色。
- [日志写入](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/event_log.py#L1267) 使用 `asyncio.to_thread`。在取消用例中，调度协程已经抛出取消，线程仍被探针阻挡。释放成功并恢复线程后，日志和活动视图完成提交，后续追加分片的协程已退出。[事件快照](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/reflection/evidence_flow.py#L300) 可以供重放补回旧归档，但不包含被覆盖的新行。不能把重放当成新角色数据的恢复机制。
- 这是周期归档对本地文件的陈旧写入，与启动期旧平面档迁移分开。[长记忆交接故障](long-term-capture-handoff-rfc.md) 则是提取进度已经持久化，取消让后续 `.capture-owed` 待办缺失。补发待办或重试聊天请求都不能恢复这里丢失的新行。无须改变 `long_term_sync` 的事务策略。

## 调用方在释放失败时的处理

[Main 的释放客户端](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/characters_router/notify.py#L186) 把非 200、异常、非成功响应和缺少必要的冲刷确认统一转为 `False`。发布方将忙碌、离线、超时和其他不确定结果都视为未确认释放。表中链接指向修复前的实现。

| 调用方 | 本轮处理 |
| --- | --- |
| [重命名](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/characters_router/crud.py#L1881) 与 [常规删除](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/characters_router/crud.py#L3281) | 持有发布门禁，尝试撤回本次声明，返回 503 并中止文件变更。重命名还要求冲刷最近历史，只释放旧名。历史非法名称的救援删除另行处理，不使用该名称访问记忆路径。 |
| [单角色云下载](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/cloudsave_router.py#L705) | 在角色配置锁下记录本地角色是否存在、UID 与 recent 代次。覆盖前重新加锁核对三项和会话状态。身份变化或会话重新活跃返回 409，需释放而未获确认时撤回声明并返回 503。已结束的会话不会自动恢复。 |
| [关机前 Steam Auto-Cloud](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/main_server/__init__.py#L1731) | 任一释放失败或超时则跳过暂存快照上传，继续关机。 |
| [Workshop 退订](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/workshop_router/unsubscribe.py#L597) | 只要有一个关联角色未确认释放，就通过 `release_warnings` 标记风险，跳过本次所有本地清理，撤回本次令牌。仍向 Steam 提交退订。关联角色和记忆保留，Steam 可以移除其托管的工坊素材。 |
