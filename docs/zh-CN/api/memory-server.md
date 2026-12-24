# 记忆服务器 API

**默认地址：** `http://127.0.0.1:48912`

**配置项：** `MEMORY_SERVER_PORT`

记忆服务器是供主服务器、聊天运行时、主动聊天流程、游戏和内置插件使用的内部环回服务。它不会作为通用代理暴露在主服务器上，其路由也不是稳定的第三方 HTTP 契约。外部集成应优先使用主服务器公开文档中的 API。

独立入口绑定 `127.0.0.1`；启动器也可以在托管运行时中承载同一个 FastAPI 应用。进程组内部使用普通 HTTP 请求。

## 通用约定

- `{lanlan_name}` 是经过 URL 编码的角色名。非法名称返回 `400`。
- 历史写入端点接收对象，其中 `input_history` 字段本身是经过 JSON 序列化的消息数组：

  ```json
  {
    "input_history": "[{\"role\":\"user\",\"content\":\"你好\"}]"
  }
  ```

- 存储位置选择、迁移或恢复期间，服务进入 limited mode。除 `/health`、`/shutdown` 和两个 `/internal/storage/startup/*` 控制端点外，请求都返回 `409`：

  ```json
  {
    "ok": false,
    "error_code": "storage_startup_blocked",
    "blocking_reason": "...",
    "limited_mode": true,
    "error": "..."
  }
  ```

- 部分内部处理器会用 `200` 响应中的 `status: "error"` 或 `ok: false` 表示运行失败。内部调用方必须同时检查 HTTP 状态码和响应体。

## 运行时与生命周期端点

| 方法 | 路径 | 参数 | 响应 |
|---|---|---|---|
| `GET` | `/health` | 无 | `{"app":"N.E.K.O","service":"memory","status":"ok","instance_id":"..."}` |
| `GET` | `/summary_health` | 无 | 只读、无敏感信息的后台摘要压缩健康快照（`healthy`、`consecutive_failures`、`reason`、`last_error_at`、`first_error_at`、`dead_letter_count`、`affected_characters`、`hard_cap_trimmed_at`、`active_alert`），绝不暴露原始 API Key 或对话内容 |
| `POST` | `/release_character/{lanlan_name}` | 路径参数，加必需查询参数 `derived_task_claim_token`（非空字符串）和 `derived_task_claim_generation`（整数）；可选布尔参数 `hold_derived_task_admission` 默认为 `false` | 排空派生任务并释放 SQLite 句柄后返回 `{"status":"success","character_name":"...","cancelled_derived_tasks":N,"derived_task_claim_token":"..."}`。缺少 claim 参数返回 `400`；已撤销或重放的 claim 返回 `409` 和 `status: "cancelled"`；非法名称保留对应 HTTP 错误状态，其他失败返回 `500` |
| `POST` | `/reload` | 可选 JSON 对象：`resume_derived_task_names: string[]`、对应的非负整数 `resume_derived_task_generations`，以及/或者 `release_derived_task_claims: {角色名: token[]}` | 重建并原子替换记忆组件，仅释放列出的 claim token，并发布列出的身份 generation；返回 `{"status":"success","message":"..."}` 或 `status: "error"` |
| `POST` | `/shutdown` | 无 | 独立进程启用了 shutdown 时返回 `shutdown_signal_received`，否则返回 `shutdown_disabled` |
| `POST` | `/internal/storage/startup/continue` | 可选 `{"reason":"..."}` | 存储就绪后释放 limited mode：`{"ok":true,"initialized":true|false}`；仍受阻时返回 `409` |
| `POST` | `/internal/storage/startup/block` | 可选 `{"reason":"..."}` | 上游启动失败后恢复 limited mode：`{"ok":true,"limited_mode":true,"reason":"..."}` |
| `POST` | `/internal/memory/reset_confirmed_at` | 无 | 强力记忆 `ON` → `OFF` 迁移：`{"ok":true,"count":N}`，或 `{"ok":false,"error":"...","count":0}` |
| `POST` | `/internal/memory/notify_config_changed` | 无 | 轻量配置保存对账：重新对账 `memory` 档配置签名并重置过期的后台压缩 dead-letter 退避（不重建组件），返回 `{"ok":true,"changed":true\|false,"instance_id":"...","clear_epoch":N}` |

四个 `/internal/*` 端点是主进程与记忆进程之间的控制面调用，不应暴露为面向用户的管理路由。

`/release_character` 和 `/reload` 的 claim 字段同样属于 loopback 生命周期控制。调用方必须为每次操作生成一个 opaque token、捕获当前 recent identity generation，并在重试和补偿时复用同一个 token。release 成功后 claim 会保持有效，直到 `/reload` 精确释放该 token 或显式发布结果身份；发布只移除旧 generation 的 claim，并保留发布 generation 上的并发 claim。仓库内调用方应使用角色路由 helper，不应自行推测 generation。

## 对话持久化端点

以下四个端点都使用前述 `input_history` 请求结构。

### `POST /cache/{lanlan_name}`

轻量的轮次结束路径：把非空历史追加到 `recent.json`，前台不做压缩；把原始时间序列行写入 `time_indexed.db`；并登记持久化的轮后信号任务。请求路径中不会运行 Stage-1 事实抽取 LLM。

```json
{ "status": "cached", "count": 2 }
```

空消息列表返回 `count: 0`。失败返回 `{"status":"error","message":"..."}`。

### `POST /process/{lanlan_name}`

`/settle/{lanlan_name}` 的向后兼容转发别名，未显式传入 `detailed` 时默认 `false`。返回 `{"status": "processed"}`（或返回 `{"status": "pending", "pending_steps": [...]}`，详见下文 `/settle/{lanlan_name}` 对 `pending_steps` 的说明）。失败返回 `{"status":"error","message":"..."}`。

### `POST /renew/{lanlan_name}`

`/settle/{lanlan_name}` 的向后兼容转发别名，未显式传入 `detailed` 时默认 `true`。返回 `{"status": "processed"}`（或返回 `{"status": "pending", "pending_steps": [...]}`，详见下文 `/settle/{lanlan_name}` 对 `pending_steps` 的说明）。失败返回 `{"status":"error","message":"..."}`。

### `POST /settle/{lanlan_name}`

统一的对话结算端点。`input_history` 为空时，仅结算已通过 `/cache` 写入的对话而不重复写时间索引或轮后信号（显式传入 `language` 仍会持久化语言偏好）；非空时会同时追加到 `recent.json`、写入时间索引并登记轮后信号。摘要压缩始终交由后台 worker 异步执行，`detailed` 省略时默认 `true`（热重置传 `true`，普通会话结束传 `false`）。

```json
{ "status": "settled" }
```

若任一落盘或后续步骤未能当场完成，则返回 `{"status": "pending", "pending_steps": [...]}`（可能包含 `"recent"`、`"summary"`、`"time_index"`、`"post_turn"`）：其中 `"summary"`、`"time_index"`、`"post_turn"` 会登记或排队等待修复/重试；当包含 `"recent"` 时，对话文本**尚未**写入 `recent.json`，而是暂留在进程内存中等待下一次 `recent` 写入时一并落盘，且不会为其登记独立的后台修复任务。失败返回 `{"status":"error","message":"..."}`。

**摘要告警触达与拆进程元数据：** 在合并单进程桌面模式下，进程内通知 sink 会实时将摘要告警推送到前端，同时省略 HTTP 响应中的告警元数据以避免重复弹窗。在拆进程模式下（未注册进程内通知 sink），后台压缩告警会随后续成功的 `/process`、`/renew` 和 `/settle` 响应捎带返回（不挂载在 `/cache`），包含 `summary_alert_instance_id`、`summary_alert_clear_epoch`、`summary_alerts`（按序排列的告警列表，每条含 `instance_id`、`seq`、`code`、`details`）以及 `summary_alert`（最新一条）；因此某次结算期间异步派生的后台压缩失败会在下一次结算响应中触达主进程。健康且 `clear_epoch == 0` 的响应有意省略告警元数据字段（拆进程模式下若独立重启 `memory_server`，在应用内保存 API 或订阅配置即可触发对账并撤回遗留的离线可恢复弹窗）。

## 上下文与召回端点

### `GET /new_dialog/{lanlan_name}`

返回用于新模型会话的 `text/plain` 上下文。对合法角色，它会渲染 persona、活动的 pending/confirmed 反思、动态内心活动、近期历史、聊天间隔提示和节假日上下文。冷启动调用方默认 `wait_summary=false`，直接从磁盘读取而不会等待后台摘要 worker；热切换准备传入 `wait_summary=true`（配合 `until=<boundary_id>`）等待后台摘要完成。未知角色返回空字符串。

该端点不会执行语义事实召回。语义或时间召回由模型的 `recall_memory` 工具另行通过 `/query_memory` 请求。

### `GET /get_recent_history/{lanlan_name}`

返回本地化、格式化后的历史字符串。未知角色返回本地化的“无历史”字符串。游戏开局上下文使用该端点，它不同于 `/new_dialog` 的完整 prompt 上下文。

### `POST /query_memory/{lanlan_name}`

对活动 facts、活动 reflections 和归档 facts 执行结构化召回。

```json
{
  "query": "用户喜欢什么食物？",
  "time": "2026-05-01/2026-05-07"
}
```

两个字段都是可选字符串，路由规则如下：

| 输入 | 行为 |
|---|---|
| 仅 `query` | BM25 与可选 cosine 召回，再用 reciprocal-rank fusion 融合 |
| `query` 和合法 `time` | 先硬过滤时间窗口，再执行混合语义召回 |
| 仅合法 `time` | 按事实和反思距离目标事件时间窗口的远近排序 |
| 两者都没有 | 返回空 `results` 数组 |
| `time` 非法但有 `query` | 忽略非法时间窗口，回退为纯 query 召回 |

`time` 支持小时（`2026-05-01T14`）、日、月、年，或由 `/`、`..` 分隔的两个 token 组成的闭合端点区间。完整 ISO 时间戳会归入所在小时。

正常响应：

```json
{
  "results": [
    {
      "id": "fact_...",
      "text": "原始记忆文本",
      "tier": "fact",
      "entity": "master",
      "score": 0.032787,
      "created_at": "2026-05-02T10:00:00",
      "event_start_at": "2026-05-01T00:00:00",
      "event_end_at": null
    }
  ],
  "query": "用户喜欢什么食物？",
  "candidates_total": 12,
  "elapsed_ms": 7.4
}
```

`tier` 为 `fact`、`reflection` 或 `fact_archive`。仅时间召回还会带回输入的 `time`，并使用 `score: null`。运行时尚未初始化 fact/reflection 存储时返回 `503`。其他召回失败会降级为成功的空结果，并带 `error_code: "hybrid_recall_failed"`；原始异常细节不会返回。

用户可见的工具调用环路中的混合召回不会再执行 LLM 精排。可选本地 embedding 服务被禁用或尚在预热时，BM25 仍可使用。

### `GET /search_for_memory/{lanlan_name}/{query}` <Badge type="warning" text="已弃用" />

仅为旧调用方保留的兼容端点。它已不执行语义召回，只返回本地化占位文本。新代码必须使用 `POST /query_memory/{lanlan_name}`。

### `GET /get_settings/{lanlan_name}`

以格式化字符串返回渲染后的 persona 和活动反思。persona 数据不可用时回退到旧 settings 渲染器。未知角色返回空 settings 字符串。

### `GET /get_persona/{lanlan_name}`

返回角色完整的内部 persona JSON 对象。当前 memory browser 流程不会调用该路由；它保留给内部或诊断消费者。persona schema 是有版本的内部数据，不是稳定的编辑契约。

### `GET /last_conversation_gap/{lanlan_name}`

```json
{ "gap_seconds": 1820.5 }
```

没有上次对话时返回 `-1`。意外失败返回 `500` 和 `{"gap_seconds":-1,"error":"server_error"}`。

## 反思与主动聊天端点

### `POST /reflect/{lanlan_name}`

请求反思合成，并调度适用的自动晋升路径。当前主动聊天不再在延迟敏感路径中调用该端点；正常生命周期由定期后台合成和晋升循环提供。

```json
{
  "reflection": null,
  "auto_transitions": 0
}
```

有结果时 `reflection` 包含合成结果。由于晋升是 fire-and-forget，`auto_transitions` 始终为 `0`。

### `GET /followup_topics/{lanlan_name}`

返回主动聊天话题候选，但不把它们标记为已展示：

```json
{ "topics": [], "commitment": null }
```

`commitment` 是常驻区里角色两天内最早到期的未兑现承诺，形如 `{"id": "pin_...", "text": "...", "due": "YYYY-MM-DD"}`，没有时为 `null`。没有日期的承诺、12 小时内交出过的承诺、她最近提过的承诺都不会返回。

调用方必须把实际使用的 reflection ID，以及模型已经拿到的承诺 ID，提交给 `/record_surfaced`。

### `POST /record_surfaced/{lanlan_name}`

```json
{ "reflection_ids": ["reflection_..."], "commitment_ids": ["pin_..."] }
```

记录主动聊天已展示的反思并刷新冷却时间。列表为空或缺失时是 no-op。响应为 `{"ok":true}`；`commitment_ids` 非空时另带 `commitments_recorded`，只有常驻区确实写入了这次提供才为 `true`，调用方据此判断要不要再提交一次该承诺。其余持久化失败只记录日志，不让调用方失败。

### `POST /cancel_correction/{lanlan_name}`

在可信的手动编辑后，取消正在执行的近期记忆修正任务。

```json
{ "status": "cancelled" }
```

没有正在执行的任务时返回 `{"status":"no_task"}`。

## 证据分析端点

### `GET /api/memory/funnel/{lanlan_name}`

**查询参数**

| 名称 | 类型 | 必填 | 默认值 |
|---|---|---:|---|
| `since` | ISO 8601 时间 | 否 | 当前时间前七天 |
| `until` | ISO 8601 时间 | 否 | 当前时间 |

从角色事件日志返回只读的状态转换计数：

```json
{
  "lanlan_name": "小天",
  "since": "2026-05-01T00:00:00",
  "until": "2026-05-08T00:00:00",
  "counts": {
    "facts_added": 3,
    "reflections_synthesized": 1,
    "reflections_confirmed": 1,
    "reflections_promoted": 0,
    "reflections_merged": 0,
    "reflections_denied": 0,
    "reflections_archived": 0,
    "persona_entries_added": 0,
    "persona_entries_rewritten": 0,
    "persona_entries_archived": 0
  }
}
```

时间非法或 `since > until` 时返回 `400`。

计数只覆盖日志里仍然保留的事件。已应用的历史会在后台修剪（默认保留最近 7 天、
最多 256 KiB），因此覆盖更早时间的窗口会少计。

## 存储后端

记忆数据按 `memory/<角色>/` 隔离。主要存储如下：

| 存储 | 用途 |
|---|---|
| `recent.json` 和 `recent_meta.json` | 工作近期历史及其压缩元数据 |
| `time_indexed.db` / `time_indexed_original` | 原始时间序列对话行与时间戳 |
| `facts.json` 和 `facts_archive.json` | 活动抽取事实和较旧的归档事实 |
| `reflections.json` 和 `reflection_archive/` | 活动反思生命周期和分片反思归档 |
| `persona.json`、`persona_corrections.json` 和 `persona_archive/` | 渲染的长期 persona、修正状态和分片归档 |
| `events.ndjson`、`outbox.ndjson` 和 `cursors.json` | 持久化状态转换日志、可重试任务队列和后台循环游标 |
| 其他 sidecar | 展示冷却、合成退避、待处理事实去重及其他可恢复 worker 状态 |

`time_indexed_compressed` 只是兼容表，不再写入新摘要；持久化抽象由 facts、reflections 和 persona entries 表示。`retrieve_summary_by_timeframe` 已弃用且不返回数据。

系统没有独立的 embedding 数据库。可选的本地 CPU ONNX embeddings 会连同文本和模型指纹缓存到活动条目上。向量模型按需加载；模型、运行时、兼容 CPU 路径或最低内存不可用时会自行禁用，召回随后继续使用 BM25。

## 当前模型 tier

模型从配置的 tier 中选择；记忆代码不会写死 provider 模型名。

| 工作 | 当前 tier 或运行时 |
|---|---|
| 用于可选 cosine 召回和去重候选的本地文本 embeddings | `data/embedding_models/<profile>/` 中打包的 CPU ONNX profile；不使用 API 模型 tier |
| 近期历史压缩与复核、事实抽取、证据信号检测、反思合成与精炼及反馈检查、事实去重决策、persona 修正/精炼，以及 reflection promotion merge | `summary`（复核、修正、精炼、合并这几类调用开着思考） |
| 负向关键词目标分类，以及 recall 重排的聊天模型兜底（怕慢） | `emotion` |
| 面向用户的 `POST /query_memory` 融合 | 不使用 LLM tier；BM25 + 可选 cosine + reciprocal-rank fusion |

这些是当前实现默认值，不是 API 保证。运维者为每个 tier 配置底层模型、base URL 和凭据。

## 主要调用方

- `main_logic/cross_server.py` 驱动 `/cache` 和 `/settle`（`/process` 与 `/renew` 仅保留为向后兼容的结算别名）。
- 聊天生命周期和内置渠道读取 `/new_dialog`；模型工具处理器调用 `/query_memory`。
- 主动聊天读取 `/followup_topics`，并通过 `/record_surfaced` 记录实际使用的反思。
- 角色管理使用 `/reload` 和 `/release_character`；公开记忆浏览器手动编辑近期历史后使用 `/cancel_correction`。
- 主服务器负责存储启动控制、shutdown 和强力记忆迁移调用。
