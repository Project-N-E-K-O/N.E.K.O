# 调用 AI 模型

插件可以让 AI 模型生成文字：总结、翻译、分类、描述图片。你不用写地址，也不用写 API 密钥，只要说明拿模型做什么，具体用哪个模型由用户决定。

## 声明用途 {#declare-a-usage}

一个用途就是一件要用模型做的事，名字由你取。在 `plugin.toml` 里声明它，并同时声明权限：

```toml
[plugin.models.summary]
label = "总结文章"
description = "把长文章压缩成三句话。"

[permissions.require]
"plugin_sdk.models:invoke" = { reason = "总结你给我的文章" }
```

| 键 | 默认值 | 含义 |
| --- | --- | --- |
| 用途名（`summary`） | | 小写字母、数字和 `_`，以字母开头，最多 64 个字符。定了就别改：用户的选择是按这个名字保存的 |
| `label` | 必填 | 用户选模型时看到的名字。最多 256 个字符，首尾不能有空格 |
| `description` | `""` | 再给用户一行说明，最多 2048 个字符 |
| `required` | `true` | 没有这个用途插件也能用时写 `false`。它只影响显示给用户的内容 |
| `capabilities` | `["text"]` | 模型必须具备的能力：`text`、`image_input`、`tool_calling`、`streaming`。用到的都要列出来 |

写了其他键会报错。

每件事声明一个用途。这样用户可以把简单的活交给小模型，把难的活交给强模型。

## 调用模型 {#call-the-model}

```python
from openai import APIError
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class SummaryPlugin(NekoPluginBase):
    @plugin_entry(
        id="summarize",
        description="用三句话总结一段文字。",
        timeout=90,
        llm_result_fields=["summary"],
    )
    async def summarize(self, text: str, **_):
        try:
            client = await self.ctx.models.get_client()
            response = await client.chat.completions.create(
                model="summary",
                messages=[
                    {"role": "system", "content": "用三句话总结这段文字。"},
                    {"role": "user", "content": text},
                ],
                max_completion_tokens=400,
            )
        except (APIError, SdkError) as error:
            self.logger.warning("总结失败：%s", error.code)
            if error.code == "model_usage_not_bound":
                return Err(SdkError("请先到插件详情页的「模型」里选一个模型"))
            return Err(SdkError("模型没有回应，请稍后再试"))
        return Ok({"summary": response.choices[0].message.content or ""})
```

- `get_client()` 返回官方的 `AsyncOpenAI` 客户端。它随 N.E.K.O 自带，不要自己安装 `openai`。
- `model` 填 `plugin.toml` 里的用途名。填真实的模型名不起作用。
- 在用到它的函数里调用 `get_client()`。不要把客户端存进 `self`：它只属于一个[事件循环](./runtime-model#do-not-keep-async-objects-for-later)，从另一个循环调用会失败，报「Connection error」。也不要关闭它。
- 给入口设置 `timeout=`。不设的话，一次调用可能要等 300 秒。模型默认有 60 秒，用户可以放宽，所以设成 90 比较合适。见[超时](./runtime-model#timeouts)。
- 只有 `client.chat.completions.create()` 能用。向量、文件、音频、图片生成和 Responses API 都不行。
- `create()` 接受 `model`、`messages`、`stream`、`stream_options`、`tools`、`tool_choice`、`parallel_tool_calls`、`max_completion_tokens` 或 `max_tokens`、`top_p`、`stop` 和 `response_format`。传了其他参数，比如 `seed`，调用就会失败，错误码是 `unsupported_parameter`。
- `system` 消息放在最前面，排在所有 `user` 和 `assistant` 消息之前。

### 流式输出 {#streaming}

给这个用途声明 `capabilities = ["text", "streaming"]`。要用 `async with`，这样你提前停下时，请求也会结束：

```python
stream = await client.chat.completions.create(
    model="summary",
    messages=[{"role": "user", "content": text}],
    stream=True,
)
parts = []
async with stream:
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            parts.append(chunk.choices[0].delta.content)
text = "".join(parts)
```

### 图片 {#images}

给这个用途声明 `capabilities = ["text", "image_input"]`，这里的用途是 `[plugin.models.describe]`：

```python
response = await client.chat.completions.create(
    model="describe",
    messages=[{
        "role": "user",
        "content": [
            {"type": "text", "text": "这张图片里有什么？"},
            {"type": "image_url", "image_url": {"url": image_url}},
        ],
    }],
)
```

`image_url` 可以是 `http(s)` 地址，也可以是 base64 的 data URL（`data:image/png;base64,...`，支持 JPEG、PNG、WebP 和 GIF）。图片原样发给模型，N.E.K.O 不会帮你缩小。传地址时，由模型服务自己下载图片，所以这个地址必须能公开访问。

[`docs/examples/model_api_example`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/examples/model_api_example/README.md) 是一个完整的插件，文字、图片和流式输出都有。

## 用户怎么绑定模型 {#what-the-user-binds}

用户把每个用途接到一个模型槽位上。槽位是一份存好的模型配置：地址、模型名、密钥、能力、超时。这些你的插件都看不到。

- **安装或更新之后**，新的用途会自动绑定到名为「Familiar model」的槽位，也就是 N.E.K.O 办任务时用的模型。大多数用户什么都不用做。如果用户删掉了这个槽位或某个绑定，N.E.K.O 不会再加回来。
- **开发期间**什么都没绑定，因为插件没有经过安装。打开插件详情页，到**模型**里选一个槽位。
- 用户随时可以在那里改，下一次调用就用新模型。槽位本身在**开发者中心 > 模型槽位**里管理，用户在那里还能看到最近的调用和 token 用量。

必需的用途没有绑定，插件也照样启动，只是调用时会失败，错误码是 `model_usage_not_bound`。这时请告诉用户到插件详情页的**模型**里选一个模型。

每次调用都可能花用户的钱。用免费模型时，每次调用都计入每日额度，这个额度由用户的所有插件和任务共用。没有充分的理由，不要在定时器里调用模型。

## 限制与错误 {#limits-and-errors}

| 限制 | 数值 |
| --- | --- |
| 你没指定时的回答长度 | 1024 token，槽位另设了数字的除外。想改就传 `max_completion_tokens` |
| 单次调用的时间 | 以槽位的超时为准：默认 60 秒，最多 300 秒 |
| 同时进行的调用 | 4 个运行，16 个排队，所有插件合计 |
| 大小 | 请求和响应各 16 MiB |
| `temperature` | 可以传，但会被忽略 |
| `n` | 只能是 1 |
| `max_completion_tokens` 和 `max_tokens` | 只能传其中一个 |
| 自动重试 | 客户端不重试。N.E.K.O 有时会重发请求，见下文 |

有三种情况，N.E.K.O 会自己把请求再发一次：复用的连接其实已经断开；流式请求里用来统计 token 的选项被模型服务拒绝；槽位调用失败，而用户给它设了**回退槽位**。每发一次，都多算对应模型的一次请求。

N.E.K.O 在当前环境里不提供模型时，比如在单元测试里，`get_client()` 会抛出 `SdkError`，错误码是 `MODEL_GATEWAY_UNAVAILABLE`。

调用失败时抛出 `openai` 包的异常，捕获 `APIError` 就能全部接住。看 `error.code`：

| `error.code` | HTTP | 怎么办 |
| --- | --- | --- |
| `model_usage_not_declared` | 403 | `model=` 和 `plugin.toml` 里的名字对不上。改好名字，重载插件 |
| `model_usage_not_bound` | 403 | 请用户在**模型**里选一个模型 |
| `model_capability_mismatch` | 409 | 选中的模型缺少你声明的某项能力。请用户换一个 |
| `unsupported_capability` | 400 | 你用了图片、工具或流式输出，而选中的模型不支持。把这项能力声明出来 |
| `host_api_not_configured`、`host_api_unsupported` | 409 | 用户需要先在 N.E.K.O 的 API 设置里配好模型 |
| `invalid_request`、`unsupported_parameter`、`unsupported_modality` | 400 | 请求写错了。`error.param` 指出是哪个字段 |
| `request_too_large` | 413 | 请求超过 16 MiB。少发些文字，或者用小一点的图片 |
| `model_gateway_busy` | 429 | 同时进行的调用太多，稍后再试 |
| `agent_quota_exceeded` | 429 | 免费模型当天的额度用完了。不要重试 |
| `upstream_rate_limited` | 429 | 模型服务要求先等一等 |
| `gateway_timeout`、`upstream_timeout` | 504 | 太慢了。少发些文字，或者要求回答短一点 |
| `upstream_authentication_failed` | 502 | 槽位里的密钥不对 |
| 其他带 `upstream` 的错误码 | 400、502 | 模型服务出错，或者拒绝了请求 |

除此以外的错误码，都表示 N.E.K.O 没能处理这次调用，比如它正在关闭。连接中断没有错误码，这时 `error.code` 是 `None`。

流式输出时，收到前几段之后，中途也可能出错。把循环也放进 `try` 里。

不要把发出或收到的文字写进日志，里面可能有隐私。

完整的约定见[插件模型槽位](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/plugin-model-slots.md)。
