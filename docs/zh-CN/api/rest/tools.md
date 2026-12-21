# 运行时工具 API

插件服务器通过这个 API 把插件的工具提供给聊天模型。主服务器在 `/api/tools` 提供它（默认端口 `48911`）。这一页写给开发 N.E.K.O 本身的人。

> [!IMPORTANT]
> 插件和配套程序不能在这里注册工具：凡是会改动内容的接口，除了插件服务器，其他调用方一律收到 HTTP `403`。在插件里，请用 `@llm_tool` 或 `self.register_llm_tool(...)`，见[角色能调用的工具](/zh-CN/plugins/tool-calling)。

## 谁可以调用

| 检查 | 适用于 | 不满足时 |
|---|---|---|
| 调用方通过回环地址连接。在代理模式（`NEKO_BEHIND_PROXY`）下，带有 `X-Forwarded-For` 这类转发请求头的请求不算回环 | 所有接口 | HTTP `403`；没有实例凭据时是 `401` |
| 启用 `NEKO_BEHIND_PROXY` 或 `NEKO_ACTIVITY_TRACKER_REMOTE` 时，所有调用方都还要带上有效的实例凭据，同一台机器上的也一样，比如 `Authorization: Bearer <instance_key>` 或已配对的浏览器会话 cookie。启用 `NEKO_REQUIRE_HTTPS` 时，通过明文 HTTP 发来的凭据也会被拒绝，见 [Docker 部署](/zh-CN/deployment/docker)。N.E.K.O 自己的几个服务器之间用签名互相认证，不用这种凭据 | 所有接口 | HTTP `401` |
| 请求头 `X-Neko-Tool-Registration-Token` 里有插件服务器的凭据 | `/register`、`/unregister`、`/clear`、`/release-host` | HTTP `403`，`error_code` 为 `tool_registration_forbidden` |

这个凭据每次启动都会换新。启动器和 Docker 镜像会把同一个凭据交给两个服务器。如果你用两条命令分别启动主服务器和 Agent 服务器，就按 [CONTRIBUTING](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/CONTRIBUTING.md) 里的说明给它们同一个凭据，并且一起重启。如果只重启主服务器，还在运行的插件服务器会收到 `403`，重载插件也没有用。

## 注册能保留多久

- 注册信息保存在主服务器的内存里，主服务器重启后就没了。
- 已经接受的注册，对之后加载的、符合条件的角色同样有效。角色的会话管理器重建后，注册也还在。
- 如果请求到达时没有加载任何符合条件的角色，注册会被拒绝，也不会记下来。
- 角色改名或删除时，只属于这个角色的注册会一起丢掉。
- 正在进行的会话更新完之后，才会返回响应。有一个例外：运行中的 Gemini Live 会话不能更换工具，所以它会一直用旧的列表，直到下一个会话。

## 路由清单

| 方法 | 路径 | 用途 |
|---|---|---|
| `POST` | `/api/tools/register` | 注册工具，或替换同一个 `source` 的工具 |
| `POST` | `/api/tools/unregister` | 按名字移除工具 |
| `POST` | `/api/tools/clear` | 移除一个 `source` 的所有工具 |
| `POST` | `/api/tools/release-host` | 移除仍归某个插件宿主实例所有的工具 |
| `GET` | `/api/tools` | 列出当前的注册 |
| `POST` | `/api/tools/reply-tail/subscribe`、`/unsubscribe`、`/register`、`/status`、`/cancel` | SDK 的 `ctx.reply_tail` 背后用的接口，见[回复之后配图](/zh-CN/plugins/reply-tail)。只限回环地址，不需要注册凭据 |

## 注册

```http
POST /api/tools/register
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{
  "name": "get_weather",
  "description": "查询某个地方的天气。",
  "parameters": {
    "type": "object",
    "properties": {
      "location": {"type": "string"}
    },
    "required": ["location"]
  },
  "callback_url": "http://127.0.0.1:48916/api/llm-tools/callback/weather/get_weather",
  "role": null,
  "source": "plugin:weather",
  "timeout_seconds": 30
}
```

| 字段 | 要求 | 默认值 |
|---|---|---|
| `name` | 字符串，1–64 个字符 | 必填 |
| `description` | 给模型看的工具描述 | `""` |
| `parameters` | 参数的 JSON Schema 对象，原样传给模型提供商 | 空的对象 schema |
| `callback_url` | HTTP 或 HTTPS URL，主机是 `localhost`、`127.0.0.0/8`、`::1` 或 IPv4 映射的回环地址 | 必填 |
| `role` | 已加载角色的名字；`null` 表示所有角色，包括之后加载的 | `null` |
| `source` | 工具的所有者。插件服务器总是发送 `plugin:<plugin_id>` | `"external"` |
| `timeout_seconds` | 大于 0，不超过 300 | `30` |
| `reply_tail` | 每次调用都发送 `host_reply`，见[回调](#回调) | `false` |
| `registration_id` | 1–64 个字符。标识这一次注册，让 `/unregister` 可以只针对它。每次注册都要换一个新的，重试也一样；也可以不填 | 自动生成 |
| `permissions` | 最多 64 个权限 id，每个都符合 `[A-Za-z0-9_.:-]{1,128}`。由插件宿主从 `plugin.toml` 解析得出 | `null` |
| `risk_tier` | 这些权限中最高的风险等级：`"high"`、`"medium"`、`"low"` 或 `"safe"` | `null` |
| `host_instance_id`、`host_pid`、`host_process_started_at` | 见[插件宿主清理](#插件宿主清理) | `null` |

`role` 不存在时返回 HTTP `404`。schema 错误返回 HTTP `422`，`callback_url` 不是回环地址也算在内。

```json
{
  "ok": true,
  "registered": "get_weather",
  "registration_id": "5f0c6d0e6f0b4c0f9d2c1f0a7b3e4d21",
  "affected_roles": ["Lanlan"],
  "failed_roles": []
}
```

至少有一个角色接受了工具，`ok` 就是 `true`。会话没能更新的角色列在 `failed_roles` 里，格式是 `{"role", "error"}`。

### 拒绝注册的情况

只有 `source` 相同的注册才能替换已有的工具。只要在任何一个目标角色上，这个名字已经归另一个插件或内置工具所有，整个请求都会被拒绝。返回的仍然是 HTTP `200`：

```json
{
  "ok": false,
  "registered": "get_weather",
  "registration_id": "5f0c6d0e6f0b4c0f9d2c1f0a7b3e4d21",
  "affected_roles": [],
  "failed_roles": [{"role": "Lanlan", "error": "cross-source overwrite refused"}]
}
```

如果是和已经存下的注册冲突，错误是 `cross-source ledger overwrite refused`。那条注册面向所有角色时，`role` 是 `"*"`。

如果没有加载任何角色，或者所有角色都失败了，`ok` 是 `false`，`error` 是 `"no role accepted the registration"`。没有加载角色时，`failed_roles` 是空的。如果是每个会话都没能更新，工具仍然处于已注册状态，所以调用方应该发送 `/unregister`：`role` 和注册时相同，`expected_source` 填自己的 `source`，`expected_registration_id` 填这次响应里的 `registration_id`。这样，之后重新注册成功的同名工具不会被误删。

## 回调

模型调用工具时，主服务器向 `callback_url` 发送 `POST`：

```json
{
  "name": "get_weather",
  "arguments": {"location": "上海"},
  "call_id": "call_123",
  "raw_arguments": "{\"location\":\"上海\"}"
}
```

注册时带了 `reply_tail` 的工具，如果这次回复支持，请求体里还会有 `host_reply`。如果模型发来的 JSON 无效，`arguments` 是 `{"_raw": "<text>"}`；JSON 有效但不是对象时，是 `{"value": ...}`。

回调成功时，在 `output` 里返回任意 JSON 值：

```json
{"output": {"temperature_c": 28}, "is_error": false}
```

工具本身出错，但 HTTP 请求没有失败：

```json
{"output": {"message": "找不到这个地方"}, "is_error": true, "error": "location_not_found"}
```

| 响应 | 模型得到什么 |
|---|---|
| 带 `output` 的对象 | 只有 `output` 的值。模型看不到 `is_error` 和 `error` |
| 带 `is_error` 但没有 `output` 的对象 | 整个对象，去掉 `images` |
| 其他 JSON 值 | 整个值 |
| 不是 JSON | 原文 |
| HTTP `4xx` 或 `5xx`、超时，或者连接失败 | 一个工具错误，带简短的说明 |

带 `output` 或 `is_error` 的对象还可以带 `images`。格式和限制见[图片](/zh-CN/plugins/tool-calling#pictures)。

插件服务器自己的回调路由是 `/api/llm-tools/callback/{plugin_id}/{tool_name}`。它运行插件的处理函数，再用返回值组成这里的响应。

对 `plugin:` 开头的 source，连续三次连接失败后，所有角色身上 source、回调地址的 origin 和宿主实例都相同的工具都会移除。读取超时、HTTP 错误和 `is_error` 响应不算。

参数来自用户的对话。请当作隐私对待，不要写进日志。

## 注销

```http
POST /api/tools/unregister
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"name": "get_weather", "role": null, "expected_source": "plugin:weather"}
```

| 字段 | 含义 |
|---|---|
| `name` | 必填 |
| `role` | 一个已有的角色；`null` 表示全部 |
| `expected_source` | 工具归这个 source 所有时才移除 |
| `expected_registration_id` | 正好是这次注册时才移除 |
| `expected_host_instance_id` | 归这个宿主实例所有时才移除 |

响应里有 `ok`、`removed`（布尔值）、`name`、`affected_roles`、`failed_roles` 和 `refused_roles`。只有在一部分角色失败、而且什么都没移除时，`ok` 才是 `false`。

`refused_roles` 列出 `expected_*` 字段对不上的角色，格式是 `{"role", "owned_by"}`。如果只是注册对不上，这一项还会带 `"reason": "different registration"`，以及现在占用这个名字的 `registration_id`。这需要请求里有 `expected_source`。

## 清空

```http
POST /api/tools/clear
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"source": "plugin:weather", "role": null}
```

`source` 不能为空（HTTP `422`）。和 `/unregister` 一样，`role` 不存在时返回 HTTP `404`。响应里有 `ok`、`removed`（数量）、`source`、`affected_roles` 和 `failed_roles`。清空 `plugin:<id>` 这样的 source，也会结束这个插件对「回复完成」的订阅。

## 插件宿主清理

注册 `plugin:` 开头的 source 时，插件宿主会多带三个可选字段：

| 字段 | 含义 |
|---|---|
| `host_instance_id` | 宿主每次启动都换新的 ID，1–64 个字符 |
| `host_pid` | 本机上宿主进程的 ID，正整数 |
| `host_process_started_at` | 进程的创建时间，Unix 秒，有限的正数 |

三个都有时，主服务器会移除已经消失的宿主留下的工具。它大约每五秒向回调地址的 origin 请求一次 `GET /health`，比对返回的 `host_instance_id`。还活着的宿主大约有 60 秒来完成第一次应答。连续三次检查都连不上宿主，或者有一次应答来自另一个实例，旧实例的工具就会移除。没有这些字段时，要等回调失败之后，才会移除已经死掉的宿主的工具。

正常关闭时，插件宿主会自己请求清理：

```http
POST /api/tools/release-host
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"host_instance_id": "<实例 ID>"}
```

响应是 `{"ok": true, "removed": <数量>}`，数量是所有角色加在一起的。重复发送这个请求也没关系。新实例重新注册过的工具归新实例所有，就算名字和端口都一样。

## 列表

`GET /api/tools` 列出所有已加载的角色。`GET /api/tools?role=Lanlan` 只选一个，不存在时返回 HTTP `404`。内置工具也会列出来，它们的 `is_remote` 是 `false`。内置工具，以及没有有效 `[permissions]` 表的插件，`permissions` 和 `risk_tier` 都是 `null`。

```json
{
  "ok": true,
  "tools_by_role": {
    "Lanlan": [
      {
        "name": "get_weather",
        "description": "查询某个地方的天气。",
        "source": "plugin:weather",
        "callback_url": "http://127.0.0.1:48916/api/llm-tools/callback/weather/get_weather",
        "is_remote": true,
        "permissions": ["system.network:connect"],
        "risk_tier": "high"
      }
    ]
  }
}
```

## 在源码里的位置

内置工具不走这个 API。主服务器里的代码把带有本地 `handler` 的 `ToolDefinition` 放进角色的 `ToolRegistry`。`LLMSessionManager.register_tool_and_sync(...)` 会做这件事，同时更新正在运行的会话。

| 文件 | 内容 |
|---|---|
| [`main_routers/tool_router.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_routers/tool_router.py) | 这些接口、存下的注册和回调请求 |
| [`main_logic/tool_calling.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_logic/tool_calling.py) | `ToolRegistry`、结果的格式和图片限制 |
| [`plugin/server/messaging/llm_tool_registry.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/server/messaging/llm_tool_registry.py) | 插件服务器向这个 API 发送的请求 |
| [`plugin/server/routes/llm_tools.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/server/routes/llm_tools.py) | 插件服务器的回调路由 |
| [`plugin/sdk/plugin/llm_tool.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/plugin/llm_tool.py) | `@llm_tool` |
