# 本地研究会话（#3430）

研究会话复用主线已有的角色分区与角色宿主。默认关闭，原有话题行为不变。此次验收截止于候选素材的准备与复用。

## 如何接入

1. 在服务启动前同时设置 `NEKO_ROLE_RUNTIME=1` 和 `NEKO_RESEARCH=1`。保留原有话题池的深搜与丰富开关。
2. `app/main_server/character_runtime.py` 注册按角色名查找会话的回调。开关生效后，角色无需重新绑定执行器即可复用独立研究库里仍有效的同题报告。启动时不会创建使魔服务。
3. 要生成新报告，本地宿主须对每个角色调用一次 `app.main_server.topic_research.install_local_research(manager, provider=..., model=..., system=..., documents=...)`。传入本地适配器、模型名、既有指令和最多 128 条只读 `nekopower.host.local_research.Document` 快照。角色重建后需重新装配。此版本没有自动提供正文和模型的本地宿主。若没有可用执行器且未命中有效报告，保留原单查路径。
4. 研究工具只有查询该快照的 `search(query)` 与按已查编号读取正文的 `read(id)`。最后一轮返回 JSON，含 `summary`、`source_ids` 字符串数组，可选 `online_angle` 字符串和 `media_intent` 数组。链接只从查到的编号及匹配模态的本地资料生成。不会打开资料地址。
5. 关闭任一开关并重启即可回退。未接入外部宿主、外站检索或报告投递，保留这些验收缺口。

## 如何区分结果

`_deepen_material` 返回本次处理结果，调试日志只记录以下状态名。未开启、既有的同一份素材重复准备时返回空值。

| 状态 | 条件及行为 |
| --- | --- |
| `cached` | 同一角色名及 ID，同一兴趣、语言、关键词和切入角度。报告未过期、内容摘要校验一致、有结论和来源。在角色分区内读回，不发起新研究。 |
| `missing_executor` | 未命中有效报告且没有本地执行器，沿用原单查。 |
| `researched` | 已绑定的执行器返回带本轮来源的新报告。 |
| `fallback` | 执行失败或证据不足，剩余时间内回到单查。 |
| `timeout`、`interrupted` | 总窗口结束或当前结果失效，保持原素材。 |

## 调用和存储

`TopicHookPool._deepen_material` 在角色内核创建短期研究分区。模型调用只经使魔原有 `run_agent_loop`，研究结束发布并读回本轮结果。打断、清除或取消时丢弃过时结果。执行异常且仍有时间时回退一次，达到总时限直接保留原提示。没有新增语音前台调用。

| 场景 | 研究模型请求 | 原有查询推导 | 时间上限 |
| --- | --- | --- | --- |
| 已关闭或未命中且缺执行器 | 0 | 保留原行为 | 保留原行为 |
| 命中研究缓存 | 0 | 0 | 同一研究窗口 |
| 四轮成功 | 4 | 0 | 单轮 6 秒，总计 24 秒 |
| 资料不足且还可回退 | 1–4 | 最多 1 | 与回退共用 24 秒 |
| 总时限已用尽 | 最多 4 | 0 | 24 秒 |

只计逻辑请求次数，未测真实供应方的计费、延迟或内容表现。研究结果保存在话题信号文件同目录的 `topic_signals.research.sqlite3`。无信号路径则不落盘。按名称、角色 ID 和研究题目区分，保留 30 天、至多 512 条、单条报告 32 KiB、报告合计 4 MiB。容量限制不含 SQLite 索引与文件开销。清空角色或全部话题信号时同步失效并清理该缓存。

## 本地复验

以下目标在隔离临时目录运行，共 14 项通过。使用真实的角色内核、`TopicHookPool._deepen_material`、使魔循环和 SQLite。角色、资料、模型回复和单查取数均为合成数据。已装配执行器的用例由测试显式注入本地回调。

在仓库根目录准备好离线 Python 环境后，运行以下命令。

```powershell
uv run --offline --no-sync --no-env-file python -B -m pytest -p no:cacheprovider -q `
  tests/unit/test_topic_research_prepared.py::test_same_topic_concurrently_reuses_only_the_prepared_role `
  tests/unit/test_topic_research_prepared.py::test_read_two_bodies_follow_up_then_reopen_without_provider `
  tests/unit/test_topic_local_research.py::test_role_branch_with_real_familiar_loop_and_cache `
  tests/unit/test_topic_local_research.py::test_disabled_and_missing_executor_restore_legacy_once `
  tests/unit/test_topic_local_research.py::test_four_request_exhaustion_leaves_one_legacy_attempt `
  tests/unit/test_research_local_session.py::test_report_requires_observed_evidence_and_single_use `
  tests/unit/test_research_local_session.py::test_report_projects_a_short_topic_hint_only_when_angle_missing `
  tests/unit/test_topic_pipeline.py::test_deepen_material_uses_derived_query_and_overrides_floor `
  tests/unit/test_topic_pipeline.py::test_deepen_material_keeps_floor_when_deep_search_finds_nothing `
  tests/unit/test_topic_pipeline.py::test_deepen_material_idempotent_and_respects_disable
```

- 新报告使用本地资料完成检索、阅读两篇正文、补查和合成。重开时移除执行器，仍能读到同一份报告及引用。
- 两个角色在同一话题池并发查找同一题目，分别持有自己的研究分区。交换已备报告的角色后，命中方依然复用原报告，另一方只调用一次原查询推导和素材丰富。重复准备同一素材未增加调用，结束后两个研究分区均已回收。
- 此处只验证候选素材的准备与复用。未测试同时运行插件或查询任务的场景，也未评估真实模型效果和最终播报。
