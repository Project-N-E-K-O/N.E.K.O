# 配置 API

**前缀：** `/api/config`

该 router 提供第一方前端所需的配置接口：provider 设置、连通性测试、模型显示偏好、语言提示、对话设置、GPT-SoVITS 发现以及运行时代理切换。

::: warning 内部配置面
这些路由面向随项目发布的 UI，并不是带版本承诺的公共配置 SDK。JSON 字段会随 provider 和前端功能扩展。除非自行加入鉴权，否则服务应仅监听回环地址。
:::

## Provider 配置与探测

### `POST /api/config/test_connectivity`

执行设置页使用的 provider 探测。Pydantic 请求体支持两种模式：

```json
{
  "provider_key": "openai",
  "provider_scope": "core",
  "api_key": "..."
}
```

或自定义端点：

```json
{
  "url": "https://example.test/v1",
  "api_key": "...",
  "model": "model-name",
  "provider_type": "openai_compatible",
  "sub_type": "",
  "voice_id": "",
  "is_free": false
}
```

响应含 `success`，按情况附带 `error`、`error_code`、`resolved_url`。Pydantic 类型错误返回 `422`；网络、认证或模型错误通常以 HTTP `200` 加 `success: false` 返回，供设置页显示分类错误。

### `POST /api/config/list_models`

为设置页的模型 ID 选择器列出上游端点提供的模型。请求体与连通性测试的两种模式对应：

```json
{
  "provider_key": "openrouter",
  "api_key": "..."
}
```

或自定义端点：

```json
{
  "url": "https://example.test/v1",
  "api_key": "...",
  "model_type": "conversation",
  "provider_type": "openai_compatible"
}
```

设置页只持有掩码后的密钥，因此由该接口自行解析已保存的密钥，并有两条限制：

- 内置 provider：端点只取自 `config/api_providers.json`（仅 MiMo 可切换到 Token Plan 节点，且必须是 HTTPS）；`api_key` 为掩码或为空时，使用 API 管理簿中该 provider 的 Key。
- 自定义端点：只接受 HTTP(S) URL；`api_key` 为掩码时，只有 `url` 与该槽位已保存的端点一致，才会复用已保存的 `<model_type>ModelApiKey`，否则返回 `key_required`。

成功时返回 `{"success": true, "models": [{"id": "...", "name": "..."}], "resolved_url": "..."}`，按 id 排序；上游提供名称时才有 `name`。只有 Gemini 端点会去掉 `models/` 前缀，其他端点的 id 原样返回。失败时返回 HTTP `200` 加 `success: false`，`error_code` 可能为 `unsupported`（免费版、固定模型 provider、WebSocket 端点或上游没有 `/models`）、`auth_failed`、`key_required`、`rate_limited`、`timeout`、`empty` 等。

### 核心 provider

| 方法和路径 | 用途 |
|---|---|
| `GET /api/config/core_api` | 读取 core/assist/audio provider 的有效配置；存储的密钥会先脱敏。 |
| `POST /api/config/core_api` | 合并校验后的 provider 设置，并通知/重启受影响会话；UI 回传的掩码密钥不会覆盖真实密钥。如果这次保存换掉了某个角色音色所属的服务商或账号，该角色的音色会被清空，其他角色不受影响。带上 `previewVoiceChanges: true` 时不保存，只在 `voices_affected` 里返回会受影响的角色。 |
| `GET /api/config/api_providers` | 返回运行时 provider 配置中的目录和前端元数据。 |
| `GET /api/config/tts_mute` | 读取她的声音是否静音（即保存的 `disableTts`），返回 `{ "success": true, "muted": bool }`。 |
| `POST /api/config/tts_mute` | 把 `{ "muted": bool }` 存成 `disableTts`；不像 `POST /api/config/core_api` 那样刷新页面、结束会话。返回存下来的值。 |

POST 请求体使用第一方设置页返回的字段名，例如 `coreApi`、`coreApiKey`、`assistApi` 及各 provider 专属字段；它是可扩展 JSON 对象，不是固定 Pydantic schema。

`POST /api/config/tts_mute` 的请求体只能是 `{ "muted": true | false }`（其他一律 `400`），和其它本地写接口一样要带 `X-CSRF-Token` 头。进行中的会话自己跟上保存的值：值保持一段冷却时间（5 秒）不变、且没有在说话时，按它重建语音合成线程（静音时换成不出声的）。冷却期内切回原值则什么都不重建。正在说的回复不会被切断，语音通话也不会重连。声音由实时模型自己出的会话不受这个开关影响。

### GPT-SoVITS

| 方法和路径 | 用途 |
|---|---|
| `POST /api/config/gptsovits/list_voices` | 校验 HTTP base URL 并代理声音列表请求。 |
| `POST /api/config/gptsovits/test_connectivity` | 运行 WebSocket 初始化、ready 和合成流程，但不播放音频。 |

两者都使用设置页的连接参数并返回 `success` 信封。上游校验或连接错误会按阶段使用 `400`、`502` 或 `504`。

## 偏好与对话设置

| 方法和路径 | 用途 |
|---|---|
| `GET /api/config/preferences` | 读取各模型显示偏好。 |
| `POST /api/config/preferences` | 保存必填 `model_path`、`position`、`scale`，以及可选 `parameters`、`display`、`rotation`、`viewport`、`camera_position`。 |
| `POST /api/config/preferences/set-preferred` | 将必填 `model_path` 移到偏好顺序最前。 |
| `GET /api/config/conversation-settings` | 读取全局对话设置和首启默认值所用 telemetry 分支。 |
| `POST /api/config/conversation-settings` | 保存全局对话设置；更新 `noiseReductionEnabled` 会应用到兼容的活动会话。 |

偏好校验失败通常表示为 `{ "success": false, "error": "..." }`；存储维护模式可改为 HTTP 服务不可用响应。

`GET /api/config/conversation-settings` 会同时在 JSON body 和 `ETag`
响应头中返回版本。调用方应在 `POST` 时通过 `If-Match` 回传该 ETag；版本过期时服务端
返回 `412 Precondition Failed`，并附带当前设置、版本、决策元数据和 ETag，供调用方合并后
重试。为兼容旧客户端，省略 `If-Match` 仍可写入，但当前客户端应使用条件写入。
当 `reset` 为 `true` 时，云端恢复结果中没有设置本身就是权威状态。当前客户端会先还原
对话设置默认值再执行条件回写，而不会用过期的本地存储重新填充服务端。
当前客户端会为完整快照写入附带 `X-Conversation-Settings-Full-Snapshot: 1`；水合前的部分
写入会保留 reset 标记，使响应仍能触发默认值恢复。
写入 `independentAsrEnabled` 时，内置 UI 还会通过
`X-Conversation-Settings-ASR-Decision` 发送 JSON
`{writeId, writerId, value}` 决策元组，让服务端即使遇到旧窗口请求最后完成，也能拒绝旧决策。

## 页面与语言数据

| 方法和路径 | 用途 |
|---|---|
| `GET /api/config/page_config` | 解析指定/当前角色及 Live2D、VRM、MMD、PNGTuber 模型路径；查询参数 `lanlan_name` 可选，响应为 `no-store`。 |
| `GET /api/config/mutation_token` | 只返回 `autostart_csrf_token`，即 `X-CSRF-Token` 头要带的值。`page_config` 也会返回它，但可能要先等 Steam 查询；响应为 `no-store`。 |
| `GET /api/config/character_reserved_fields` | 返回前后端共用的角色档案保留字段配置。 |
| `GET /api/config/steam_language` | 返回 Steam locale 和可用时的 GeoIP 语言提示。 |
| `GET /api/config/user_language` | 返回前端/字幕使用的用户语言。 |

## 代理模式

### `POST /api/config/set_proxy_mode`

热切换当前进程的代理环境变量：

```json
{ "direct": true }
```

`direct: true` 会快照并移除代理变量，同时设置 `NO_PROXY=*`；`false` 恢复快照。响应中的 `proxies_after` 已移除凭据。该操作只影响当前进程。

## 经实现核对的路由清单

```text
POST /api/config/test_connectivity
POST /api/config/list_models
GET  /api/config/core_api
POST /api/config/core_api
GET  /api/config/api_providers
GET  /api/config/tts_mute
POST /api/config/tts_mute
POST /api/config/gptsovits/list_voices
POST /api/config/gptsovits/test_connectivity
GET  /api/config/steam_language
GET  /api/config/user_language
GET  /api/config/character_reserved_fields
GET  /api/config/page_config
GET  /api/config/mutation_token
GET  /api/config/preferences
POST /api/config/preferences
POST /api/config/preferences/set-preferred
GET  /api/config/conversation-settings
POST /api/config/conversation-settings
POST /api/config/set_proxy_mode
```
