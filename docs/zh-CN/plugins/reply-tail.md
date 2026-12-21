# 回复之后配图

用 `ctx.reply_tail`，插件可以在角色的某条文字回复后面紧跟一张图，比如表情包。图只给用户看，她看不到，也不会因此再开口。

先看一个最小的完整例子。大约每五条回复里有一条，后面会跟上插件 `stickers` 文件夹里的一张随机 GIF：

```python
import asyncio
import random

from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class StickerPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        try:
            result = await self.ctx.reply_tail.subscribe("after_reply")
        except Exception as error:
            self.logger.warning("表情包不可用：%s", type(error).__name__)
        else:
            if not result["ok"]:
                self.logger.warning("表情包不可用：%s", result["reason"])

    @plugin_entry(
        id="after_reply",
        description="每条文字回复之后由 N.E.K.O 调用。",
        metadata={"agent_hidden": True},
    )
    async def after_reply(self, text: str, user_text: str, has_attachments: bool, _ctx: dict | None = None):
        original = (_ctx or {}).get("host_reply")
        if original is None or has_attachments:
            return
        image = await self.select_image(user_text, text)
        if image is None:
            return
        await self.ctx.reply_tail.register(
            original,
            registration_id="sticker",
            parts=[{"type": "image", "data": image, "mime": "image/gif"}],
        )

    async def select_image(self, user_text: str, text: str) -> bytes | None:
        # 换成你自己的挑图办法。这两段文字绝不能写进日志。
        if random.random() > 0.2:
            return None
        stickers = sorted((self.plugin_dir / "stickers").glob("*.gif"))
        if not stickers:
            return None
        return await asyncio.to_thread(random.choice(stickers).read_bytes)
```

只有用户**在聊天里打字**发来的消息，她的回复才能配图。实时语音、语音输入、她主动说的话、对推送的回应，还有 Agent 发来的消息，都配不了。想在其他时候显示图片，用 [`push_message()`](./push-message)。

配图需要权限 `plugin_sdk.main_agent.messages:push`。`subscribe()` 还需要 `plugin_sdk.main_agent.conversations:read`，因为入口会拿到对话内容。两样都在 `plugin.toml` 里声明，见[权限](./permissions#declare-what-you-use)：

```toml
[permissions.require]
"plugin_sdk.main_agent.conversations:read" = { reason = "挑一张合适的表情包" }
"plugin_sdk.main_agent.messages:push" = { reason = "在她的回复后面显示表情包" }
```

## 两种做法 {#two-ways}

| | 谁来决定 | 什么时候用 |
|---|---|---|
| [工具调用之后](#fixed-follow-up-after-a-tool-call) | 她调用了你的 `@llm_tool` | 图和她刚用你的工具做的事有关 |
| [任意回复之后](#decide-after-any-reply) | 你的插件，每条回复之后都判断一次 | 按你自己的规则决定，她不需要知道有图 |

两种做法都会给你一个叫 `host_reply` 的上下文，你把它传给 `ctx.reply_tail.register()`。它只属于这一次调用和这一条回复。原样传过去，不要留着以后用，也不要写进日志。

## 工具调用之后固定配图 {#fixed-follow-up-after-a-tool-call}

给工具加上 `reply_tail=True`。处理函数必须接收 `_ctx` 或 `**kwargs`：

```python
@llm_tool(
    name="draw_card",
    description="从牌堆里抽一张牌，并告诉用户抽到了什么。",
    reply_tail=True,
)
async def draw_card(self, _ctx: dict | None = None, **_):
    card = self.deck.draw()
    original = (_ctx or {}).get("host_reply")
    if original is not None:
        try:
            await self.ctx.reply_tail.register(
                original,
                registration_id="card",
                parts=[{"type": "image", "data": card.image, "mime": "image/png"}],
            )
        except Exception as error:
            self.logger.warning("没有配上牌的图片：%s", type(error).__name__)
    return {"card": card.name}
```

整条回复说完，图才出现在最后一句后面。不要在工具里等她说完：工具返回之后，她才会接着说。

回复不能配图时没有 `host_reply`，比如实时语音里。没有它，工具也要给出有用的结果。要让她自己看图，是另一回事，见[图片](./tool-calling#pictures)。

## 任意回复之后由你决定 {#decide-after-any-reply}

调用 `await self.ctx.reply_tail.subscribe("after_reply")` 之后，每条回复一说完，N.E.K.O 就会调用你的入口 `after_reply`。入口会收到：

| 参数 | 值 |
|---|---|
| `text` | 她的回复，和聊天里显示的一样 |
| `user_text` | 用户的消息 |
| `has_attachments` | 你的插件已经给这条回复配过图时为 `True`，比如在工具里配的 |
| `_ctx["host_reply"]` | 传给 `register()` 的上下文 |
| `_ctx["lanlan_name"]` | 角色的名字 |

- 要在入口返回之前调用 `register()`，之后再调用会被拒绝。
- 返回值会被忽略。聊天不会等你的入口。
- 回复失败、被打断或者是空的，就不会调用入口。
- `metadata={"agent_hidden": True}` 让 Agent 不会把这个入口当成任务来调用。

`subscribe()` 的选项：

| 参数 | 默认值 | 含义 |
|---|---|---|
| `role` | 无 | 某个角色的名字。不写，就包括所有角色的回复 |
| `handler_timeout` | `15.0` | 入口最多能用多少秒。超过 15 会报错 |

对同一个入口再调用一次 `subscribe()`，会替换前一次订阅，还在运行的那次调用也会被取消。`await self.ctx.reply_tail.unsubscribe("after_reply")` 结束订阅。插件停止时，订阅也会结束。

入口 ID 不能以 `_` 开头，而且 N.E.K.O 必须认得这个入口。下面这些可以：

- 插件类里的 `@plugin_entry` 方法；
- `plugin.toml` 里的一行 `[[plugin.entries]]`，写的是插件类的某个方法；
- 用 `register_dynamic_entry()` 加的入口；
- `__routers__` 里 router 的入口：没有 `prefix` 的 router 类，或者 router 实例（它的前缀也算入口 ID 的一部分）。

只传给 `include_router()` 的 router，它的入口不行，见 [PluginRouter](./router)。`subscribe()` 不检查这一点，照样回答 `ok`，但你的入口永远不会被调用。

订阅只保存在 N.E.K.O 的内存里。插件运行期间 N.E.K.O 的主服务重启过，或者插件启动时连不上主服务，订阅就没了。这时重载插件，或者再调用一次 `subscribe()`。

## 限制和错误 {#limits-and-errors}

| 限制 | 数值 |
|---|---|
| 一次 `register()` 的图片数 | 1 或 2 张，只能是 `image` 类型的 part |
| 一次 `register()` 的大小 | 编码后 2 MiB，也就是约 1.5 MiB 的图片文件 |
| 图片来源 | `data`，同时 `mime` 要以 `image/` 开头；或者 [`ctx.images.upload()`](./push-message#image-upload-ctx-images-upload) 返回的 part。网址不行 |
| `data` 的格式 | PNG、JPEG、GIF、WebP 或 BMP |
| `data` 的像素 | 帧数 × 宽 × 高最多 16777216，而且最多 300 帧。静态图算一帧 |
| 动图 | 用 `data` 发会保留动画。上传的图只留第一帧 |
| `host_reply` 的有效期 | 从调用开始算 120 秒。回复拖得更久，图就没了 |
| 聊天收起来了 | 图会等到她的回复露出来，最多等 120 秒，然后丢掉 |
| 订阅数 | 每个插件 2 个，所有插件合计 8 个 |
| 同时进行的入口调用 | 所有插件合计 8 个，再多的会跳过 |
| `text` 和 `user_text` 的长度 | 65,536 个字符。超过就不调用你的入口 |

几个插件给同一条回复配图时，图的先后不固定。

`register()`、`status()` 和 `cancel()` 都返回一个 dict，`status` 说明结果如何。`status` 是 `registered` 或 `submitted` 时，`accepted` 为 `True`。

| `status` | 含义 |
|---|---|
| `registered` | 已接受，回复说完就发出去 |
| `submitted` | 已经发给聊天页面，但不能证明显示出来了 |
| `cancelled` | 不会发了，原因看 `reason` |
| `failed` | 被拒绝或者丢了，原因看 `reason` |
| `uncertain` | 正在发，或者发到一半断了。不要再发一次 |

`await self.ctx.reply_tail.status(original, registration_id="card")` 再查一次状态。`await self.ctx.reply_tail.cancel(original, registration_id="card")` 撤回还没发出去的图。用同样的 ID 和同一个上下文再次 `register()`，不会发新的图，只返回当前状态，其中 `duplicate` 为 `True`。

| `reason` | 怎么办 |
|---|---|
| `invalid_context` | 原样传 `host_reply`，而且要在 120 秒之内 |
| `invalid_attachment` | 传 1 或 2 个 `image` 类型的 part，每个带 `data` 或 `url`，但不能都带；ID 为 1 到 128 个字符 |
| `attachment_too_large` | 把图变小 |
| `invalid_image` | 文件不是这几种格式的可读图片、像素或帧数太多、`mime` 不是图片类型，或者给的是网址 |
| `reply_closed` | 这条回复已经收尾了。要在工具或入口返回之前调用 `register()` |
| `registration_not_found` | 没有这个 ID 的图 |
| `capacity` | 所有插件加起来太忙了，这张图就别发了。`subscribe()` 遇到它，晚点再试 |
| `plugin_capacity` | 只有 `subscribe()` 会返回：你的插件已经有 2 个订阅，先结束一个 |

其他原因都属于正常丢失，比如 `reply_interrupted`、`expired`、`connection_changed`、`hook_failed`：用户叫停了回复、页面刷新了，或者你的入口出错了。不用管它，N.E.K.O 也不会自动重发。

N.E.K.O 没有回应时，这些调用也都可能抛出异常：等满 `timeout` 秒（默认 5，最多 30）后抛出 `httpx` 错误。在工具和 `startup` 里，像上面的例子那样捕获它，别让少一张图连累其他功能。不要改用 `push_message()` 把同一张图再发一遍：前一次调用也许已经成功了。
