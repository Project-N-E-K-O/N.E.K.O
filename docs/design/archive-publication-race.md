# 同名角色重新发布时，旧归档任务仍可写入新视图

**状态为已复现，修复待决策。** [#4998](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4998) 整理后的周期归档只在每个角色开始扫描时检查一次准入。旧任务可以在 Memory 成功返回角色释放结果后继续写入，包括用旧列表覆盖同名新角色的整份 `reflections.json`。在 `63ede54754` 上复现这一行为无需发出任何 HTTP 或进程内请求。本记录不修改运行逻辑。

## 按需复现

在仓库根目录显式运行 隔离探针 `tests/integration/repro_archive_publication.py`。

```powershell
uv run python -m pytest -q -rx --tb=short tests/integration/repro_archive_publication.py
```

探针使用临时目录、合成角色、真实 `archive_sweep` 单轮调度、角色释放与准入、反思引擎、事件日志和分片写入。它用事件控制交错，不靠睡眠碰运气。配置、无关后台工作与 SQLite 处置均替换为测试对象。通过原子替换活动文件并更新发布标识模拟 Main，不启动服务器或真正的第二个进程，也不测试整个目录替换和云同步互斥。

基线为 **2 passed，20 xfailed**。正常归档一次，预先持有发布门禁时不读不写。另 20 例只在活动行、分片行及事件快照与已知故障吻合时调用 `pytest.xfail`。其他异常和不符的结果仍会失败。文件名不匹配默认 pytest 或 [CI 选单](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/scripts/ci/select_related_tests.py#L203) 的测试文件规则。修复后应将探针对应场景转为普通回归，并核对最终协议下释放应成功、中止还是重试。

初始只有满足归档条件的 `old/r1`。四种状态分别为释放并持有发布门禁、仅退休该名字的派生任务、同进程模拟重新发布、分进程模拟重新发布。前两种不替换活动文件，后两种先持有门禁再写入还不应归档的 `fresh/r1` 和独立的 `unrelated/r2`。表中结果取自恢复旧任务并等到实际线程结束之后。

| 暂停位置 | 释放后未重新发布，两种门禁 | 同名重新发布，两种进程模型 |
| --- | --- | --- |
| `sweep_read` 扫描读完旧列表 | 旧行被归档 | 按旧判定重新查 ID，误归档 `fresh`，只剩 `unrelated` |
| `archive_read` 归档引擎读完旧列表 | 旧行被归档 | 旧列表写回，两个新行均消失，分片新增 `old` |
| `worker` 已派出日志写入线程 | 旧行被归档 | 同上，调用方在发出写入之前检查一次仍有窗口 |
| `cancelled_worker` 线程已启动，取消并等到调度协程退出 | 活动列表清空，分片无新增行 | 两个新行均消失，分片无新增行，日志有 `old` 快照 |
| `before_append` 事件及活动视图已提交，尚未追加分片 | 释放后仍向分片写入 `old` | 两个新行仍在，发布后分片混入 `old` |

## 为什么现有保护不足

- [周期扫描](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/evidence_loops.py#L1304) 在第一次异步读取前检查准入。[角色释放](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/runtime.py#L763) 会退休派生任务并按请求持有发布门禁。[任务登记表](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/task_registry.py#L97) 没有把这个扫描登记为逐角色派生任务。只在持有门禁时排空前台请求和 post-turn 工作，两个锁的等待也不涵盖这轮归档。HTTP 和进程内 ASGI 均经过前台中间件，无法拦下独立的后台扫描。
- [归档引擎](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/reflection/evidence_flow.py#L265) 按 ID 重读条目，检查保护与抑制状态，不验证与扫描时是否为同一角色。写入回调使用此前读出的完整列表。引擎的本地异步锁无法约束另一个进程中的文件替换。仅刷新名册或再次检查名字已开放也会放过同名新角色。
- [日志写入](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/event_log.py#L1267) 使用 `asyncio.to_thread`。在取消用例中，调度协程已经抛出取消，线程仍被探针阻挡。释放成功并恢复线程后，日志和活动视图完成提交，后续追加分片的协程已退出。[事件快照](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/reflection/evidence_flow.py#L300) 可以供重放补回旧归档，但不包含被覆盖的新行。不能把重放当成新角色数据的恢复机制。
- 这是周期归档对本地文件的陈旧写入，与启动期旧平面档迁移分开。[长记忆交接故障](long-term-capture-handoff-rfc.md) 则是提取进度已经持久化，取消让后续 `.capture-owed` 待办缺失。补发待办或重试聊天请求都不能恢复这里丢失的新行。无须改变 `long_term_sync` 的事务策略。

## 释放忙时显式失败能保护哪些入口

[Main 的释放客户端](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/characters_router/notify.py#L186) 把非 200、异常、非成功响应和缺少必要的冲刷确认统一转为 `False`。即使 Memory 返回专门的忙碌状态码，现有调用方也无法区分忙碌、离线和超时。

| 调用方 | 当前释放失败后的行为 |
| --- | --- |
| [重命名](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/characters_router/crud.py#L1881) 与 [常规删除](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/characters_router/crud.py#L3281) | 持有发布门禁，尝试撤回本次声明，返回 503 并中止文件变更。重命名还要求冲刷最近历史，只释放旧名。历史非法名称的救援删除另行处理，不使用该名称访问记忆路径。 |
| [单角色云下载](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/cloudsave_router.py#L705) | 本地覆盖或强制结束会话后的释放失败会撤回本次声明并返回 503，不导入。已经结束的活动会话不会因此恢复。无本地角色且未触发强制终止时可能直接进入云导入保护区。 |
| [关机前 Steam Auto-Cloud](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/main_server/__init__.py#L1731) | 任一释放失败或超时则跳过暂存快照上传，继续关机。 |
| [Workshop 退订](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/main_routers/workshop_router/unsubscribe.py#L597) | 失败及超时计入 `release_warnings`，仍会进入角色、记忆路径清理与退订流程。其他步骤可能单独中止。仅在 Memory 返回失败无法保护这里。 |

## 建议先确定的发布契约

1. 捕获规范化角色名、[显式发布标识与本地 recent 代次](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/routes.py#L564)，在每次异步读取返回后、进入写入前复核准入和同一身份。[重新加载](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/runtime.py#L485) 时按显式重新发布的名字更新标识。分进程模式下 Main 的 recent 代次变化不会直接更新 Memory 进程内的计数器。复用这对标识的语义，避免只依赖其中一项。
2. 对同一名字，检查并登记在途写入与发布方阻止新写入必须互斥。发布方不得在旧写入仍能修改文件时宣告释放成功。临界区最晚从首次可能落盘前开始，覆盖[确保角色目录存在](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/reflection/persistence.py#L142)、[预建空分片](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/memory/archive_shards.py#L179)、事件与活动列表提交、最终分片追加，直到实际写入线程退出。能改为纯读取的前置扫描应留在临界区外。不可将整个扫描、模型或网络请求置于前台锁内。
3. 取消须跟随物理操作的完整生命周期。可评估用 [await_retirement](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/utils/asyncio_retirement.py#L10) 保护一次有界提交，在任务完成后再释放登记并向外传播取消。仅保护单个日志调用会漏掉分片追加。直接套用 [optional_character_write](https://github.com/Project-N-E-K-O/N.E.K.O/blob/0d54c344ad1ba9b3709a56d24f81f66ecaa53541/app/memory_server/lifecycle_gate.py#L846) 只会增加某些前台排空等待，仍漏掉不持有门禁的释放。
4. 若决定忙时快速失败，需同步明确客户端对忙碌和不确定超时的处理，先让 Workshop 在无法确认安全时中止破坏性清理，按原令牌补偿。另核对重命名目标名、新建与整库导入等未必调用释放的发布路径。不要静默改动离线退订或关机策略。人格、主题、弱事实等同轮写入应对称核对，本次仅在反思归档上实证。

这些选择改变发布方和后台写入方之间的配合。当前仅提交复现与建议，保留现有前台时延、失败处理与线上存储行为。
