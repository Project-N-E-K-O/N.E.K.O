# 消息推送

插件随时可以用 `push_message()` 往对话里送东西：能让角色聊起来的新鲜事、她该知道的背景、一个聊天气泡，或者一首歌。入口的结果怎么送到她那里，也写在这一页。

先看一个最小的完整例子。插件一启动，她就会劝用户起来活动一下，之后每小时劝一次：

```python
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, timer_interval


@neko_plugin
class StretchPlugin(NekoPluginBase):
    @timer_interval(id="stretch", seconds=3600, description="提醒起来活动一下。")
    async def stretch(self, **_):
        self.push_message(
            parts=[{"type": "text", "text": "{MASTER_NAME} 坐了很久，该站起来伸个懒腰、活动一分钟了。"}],
            metadata={"speech_only": True},
        )
```

她不会照着念这段文字。她把它当成你的插件发来的一条消息，再用自己的话回应。[`speech_only`](#speech-only-speech-only) 表示这次她只要开口说话，不用动工具。这类文字怎么写，见[写给角色看的文字](./character-dialogue)。

在 `plugin.toml` 里声明权限，并给用户写明理由。见[权限](./permissions#declare-what-you-use)。

```toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "让她提醒你起来活动一下" }
```

## 该用哪个调用 {#which-call-do-i-need}

| 你想做的事 | 用什么 |
|---|---|
| 告诉她一件事、显示文字或图片、放一首歌 | `self.push_message(...)`，就是这一页 |
| 用户让她运行一个入口，要把结果告诉她 | 入口的返回值，见 [`finish()` 的投递模式](#finish-delivery-modes) |
| 回答她调用的工具 | 工具的返回值，见[返回什么](./tool-calling#what-to-return) |
| 在聊天里或任务窗口里显示按钮，或者自己排版的内容 | `create_card()` / `create_view()`，见[卡片](./chat-cards) |
| 在她某句回复后面紧跟一张图 | `ctx.reply_tail`，见[回复之后配图](./reply-tail) |

一件事只走一条路。入口里既用 `ai_behavior="respond"` 推送，又返回普通结果，同一件事她就会听到两遍。

## 参数 {#parameters}

`self.push_message(...)` 是普通函数，不要 `await`。所有参数都要写参数名。

| 参数 | 默认值 | 含义 |
|---|---|---|
| `parts` | 无 | 内容，一个由 dict 组成的列表，见 [`parts` 类型](#parts-types) |
| `visibility` | `[]` | 用户在哪里看到这些内容：`"chat"`、`"hud"`、两处都有，或者都没有 |
| `ai_behavior` | `"respond"` | 她拿这些内容怎么办：`"respond"`、`"read"` 或 `"blind"` |
| `target_lanlan` | 无 | 收消息的角色名，见[谁会收到](#who-receives-it) |
| `priority` | `0` | 几条 `respond` 推送一起等待时的先后，数字大的在前 |
| `coalesce_key` | 无 | 新推送会替换还在等待的、键相同的推送，见[下文](#keep-waiting-pushes-fresh) |
| `metadata` | 无 | 有两个键有特定含义：[`speech_only`](#speech-only-speech-only) 和 [`expires_in_s`](#keep-waiting-pushes-fresh)。你自己加的键会跟消息一起存下来 |
| `source` | `""` | 跟消息一起存下来的标签，内容随你写。用户看不到它：聊天气泡上标的是插件 ID |

- `visibility` 或 `ai_behavior` 里写了不认识的值，会抛出 `ValueError`。
- 类型不对，会抛出 `TypeError`。比如该写 `["chat"]` 却写成 `visibility="chat"`，某个 part 不是 dict，或者 `data` 不是 bytes。
- 不认识的 part `type` 或 `action` 不报错，也没有任何效果。

旧参数（`message_type`、`content`、`binary_data`、`delivery`、`reply` 等）还能用，但 `neko-plugin check` 会给出警告，以后的版本会删掉它们。见[新旧写法对照表](/changelog/plugin-push-message-v2)。

### 两个维度 {#the-two-axes}

`visibility` 和 `ai_behavior` 互不影响。前者管用户，后者管角色。

| `visibility` | 用户看到什么 |
|---|---|
| `[]`（默认） | 看不到插件的内容，只看得到她的回复（如果她回应了） |
| `["chat"]` | 聊天气泡里的文字和图片，气泡上标着插件 ID |
| `["hud"]` | 任务悬浮窗（显示正在办的任务的那个小窗）里的一句话，标着插件的名字。大约 4 秒后收走，长的多留一会儿。没有任务在办时，悬浮窗会自己出来说这一句 |

用户必须看到的内容，一律用 `"chat"`：悬浮窗里的话几秒就收走了。这两种方式都要求她的页面（显示她的那个窗口）当时开着，否则文字就丢了。

悬浮窗里的这句话，有六点要知道：

- 它只用来放用户在别处看不到的文字。同时写了 `"chat"`，或者用了 `ai_behavior="respond"`，就不会出现这句话，文字只会进**喵能力**按钮后面那个小面板的状态行。
- 旧写法 `delivery="silent"` 和 `reply=False` 也不会冒出这句话，文字和以前一样只进那个状态行。要让它冒出来，写 `visibility=["hud"], ai_behavior="blind"`。
- 写短一点。悬浮窗收着时最多露前 8 行，用户展开悬浮窗才看得到全文。
- 只认最新的一条。上一句还在显示时又来了新的，新的等它说完再出来，并且顶掉其他还在等的。
- 一个插件一分钟最多让它自己冒出来三次，再多的话，最新的一条先等着。
- 用户可以关掉任务悬浮窗，关掉以后什么都不显示。

| `ai_behavior` | 她怎么做 |
|---|---|
| `"respond"`（默认） | 读完内容，一有空就开口回应 |
| `"read"` | 读完内容，先不说话，以后可能会提起 |
| `"blind"` | 完全不知道有这回事 |

## 常见组合 {#common-combinations}

```python
# 1. 她会就这件事说点什么
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} 以 3 比 1 赢了这场比赛。"}],
    metadata={"speech_only": True},
)

# 2. 她知道了，但不主动开口
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "{MASTER_NAME} 开了一场新比赛。"}],
)

# 3. 给用户看的聊天气泡，她不知情
self.push_message(
    visibility=["chat"],
    ai_behavior="blind",
    parts=[{"type": "text", "text": "比赛回放：https://example.com/replays/42"}],
)

# 4. 文字加图片，用户和她都看得到
self.push_message(
    visibility=["chat"],
    parts=[
        {"type": "text", "text": "{MASTER_NAME} 这场比赛的最终比分。"},
        {"type": "image", "data": image_bytes, "mime": "image/png"},
    ],
)
```

想让用户看到全部细节、她只说重点，就推两条：一条照第 3 种写法放细节，一条照第 1 种写法放简短版。

## `parts` 类型 {#parts-types}

| `type` | 字段 | 效果 |
|---|---|---|
| `text` | `text`（字符串） | 文字 |
| `image` | `data`（bytes）加 `mime`，或者 [`ctx.images.upload()`](#image-upload-ctx-images-upload) 返回的 part | 一张图 |
| `ui_action` | `action` 和它自己的字段 | 播放音频，见[下文](#play-audio) |
| `audio`、`video` | | 能传进来，但永远不会送达：她收不到，聊天里也没有 |

- **写句子，不要写 JSON**。如果一条推送的全部文字是一个 JSON 对象，她只拿得到其中 `message` 或 `content` 键的值。两个键都没有，或者文字是 JSON 数组，她就只收到一句「收到通知」。HUD 显示的也是这个删减版，聊天气泡显示原文。
- **图片网址不管用**。image part 的 `url` 指向网站时会被忽略。请在插件里把图下载下来，再把字节发出去。同时带 `data` 和 `url` 的 part 会被丢掉。
- **图片格式**。聊天气泡能显示 PNG、JPEG、GIF、WebP 和 BMP，而且 `mime` 必须以 `image/` 开头。一张图最多 300 帧，帧数 × 宽 × 高最多 16777216，静态图算一帧。超过了，气泡里就不显示这张图。
- **顺序**。聊天气泡保持你给的顺序。**她看到的不按这个顺序**：先是所有图片，再是合成一段的全部文字。要说明哪张图是什么，就写在同一段文字里：「第一张是……，第二张是……」。
- **动图**。GIF、WebP 或 APNG 的字节放在 `data` 里发，聊天气泡里会动。她只看得到第一帧。
- **排版**。聊天气泡会渲染 Markdown。空格和换行必须原样保留时，用[卡片](./chat-cards)加 `<pre><code>`。
- **链接、文件路径和代码**在她读到之前可能会被缩短，见[链接、路径和代码](./character-dialogue#links-paths-and-code)。把它们放进聊天气泡。

### 自动填入名字 {#role-aware-text}

用 `{MASTER_NAME}` 代表用户，用 `{LANLAN_NAME}` 代表角色，N.E.K.O 会填上名字。在 f-string 里要写双层花括号：`{{MASTER_NAME}}`。详见[文字里的名字](./character-dialogue#names-in-your-text)。

### 播放音频 {#play-audio}

聊天页面只播放内置名单里的音乐网站。用其他来源，要先把域名加进去。每条要播放音频的推送都得加一遍，因为页面一刷新就会忘掉加过的域名。

```python
from urllib.parse import quote

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry

MUSIC_HOST = "music.example.com"


@neko_plugin
class RadioPlugin(NekoPluginBase):
    @plugin_entry(id="play_track", description="按编号播放电台存档里的一首曲目。")
    async def play_track(self, track_id: str, **_):
        url = f"https://{MUSIC_HOST}/tracks/{quote(track_id, safe='')}.mp3"
        result = self.push_message(
            ai_behavior="blind",
            parts=[
                {"type": "ui_action", "action": "media_allowlist_add", "domains": [MUSIC_HOST]},
                {"type": "ui_action", "action": "media_play_url", "url": url, "name": track_id},
            ],
        )
        if not result["submitted"]:
            return Err(SdkError("联系不上播放器"))
        return Ok({"reply": f"已经请播放器播放 {track_id}。"})
```

| `action` | 字段 |
|---|---|
| `media_play_url` | `url`（必填）、`name`、`artist` |
| `media_allowlist_add` | `domains`：域名列表，用于 `https://` 地址，子域名也算在内。`http_urls`：完整的 `http://` 地址列表，每个都必须一字不差 |

只加你自己选定的域名，就像上面那样。绝不要从参数里取域名或整个地址：那可能是模型写的，也可能是陌生人写的。

`visibility` 和 `ai_behavior` 对 `ui_action` 不起作用。音频到底有没有播出来，你得不到通知。插件自己的网页不能加域名，要从 Python 里发这个动作。

## 谁会收到 {#who-receives-it}

一条推送只发给一个角色，在 `target_lanlan` 里写她的名字。入口可以从 `_ctx` 里拿到名字：

```python
@plugin_entry(id="start_watch", description="盯着直播间，有动静就来说一声。")
async def start_watch(self, room: str, _ctx: dict | None = None, **_):
    # 记下名字，之后定时器或后台任务推送时要用。
    self.character = (_ctx or {}).get("lanlan_name")
    ...
```

- 在 `__init__` 里先写 `self.character = None`，这样入口还没被调用过时，定时器也能推送。
- 入口由 Agent、卡片或视图调用时，有这个名字。从插件管理器、你的面板或其他插件发起的调用没有名字。
- `push_message()` 不会自动选中发起调用的那个角色。
- 没写名字，或者没有角色叫这个名字，推送就发给当前开着页面的角色。一个页面都没开，或者同时开着几个角色的页面，推送会被丢掉，但 `submitted` 仍然是 `True`。
- 要发给几个角色，就给每个角色各推一次。
- `ui_action` 没写名字，或者没有角色叫这个名字时，会发给所有开着的页面。
- `@llm_tool` 的处理函数一般不知道是哪个角色在调用，见[哪个角色能用这个工具](./tool-calling#which-character-gets-the-tool)。

## 推送能用哪些工具 {#which-tools-a-push-may-use}

推送不是用户提的要求。她回应推送时，默认只能用：

- **你自己的插件**注册的[聊天工具](./tool-calling)；
- 两个内置的查询：她的记忆和知识库。

她不能派使魔（N.E.K.O 里专门干活的 Agent）、改设置，也不能调用其他插件的工具。就算模型硬要调用，这次调用也不会执行，也不会写进对话历史。N.E.K.O 还会告诉她：消息里提的要求现在还没有办。所以她会跟用户说谁想要什么，等用户发话。

- **事情在你的代码里做完**，再把结果推给她。别指望她替你做。
- 要用其他插件，就用 [`self.plugins.call_entry(...)`](./sdk-reference#call-another-plugin) 调用它的入口。
- 用户可以在喵能力的**设置 > 常用设置 > 插件推送**里放行单个插件，或者关掉这项限制。自带的备忘提醒一开始就是放行的。插件不能自己申请放行，所以设计功能时不要指望它。
- 她可能在同一轮里一起回应几条推送。这时，每个发了推送的插件，它自己的工具她都能用。如果这一轮还回应了不受限制的内容，所有工具就都开放，比如已放行插件的推送、任务的结果，或者 N.E.K.O 自己的消息。
- 这项限制不适用于实时语音、`ai_behavior="read"`，以及随用户下一条消息一起送到的推送。

### 只开口说话：`speech_only` {#speech-only-speech-only}

如果一条推送只需要她说一句话，就写明：

```python
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} 击毁了一辆坦克。"}],
    metadata={"speech_only": True},
)
```

N.E.K.O 会告诉她：这一轮只管说话。就算模型硬要调用工具，也不会执行，也不会写进对话历史。

- 赛事解说、通知，还有一切转述别人说的话（弹幕、群消息、打赏留言），都要声明它。不声明的话，陌生人的一句话就可能让她调用你自己的某个工具。
- 需要她调用你的工具时，不要声明。
- 只认布尔值 `True`。N.E.K.O 从不根据文字去猜。
- 对已放行的插件同样有效，用户关掉限制之后也有效。
- 一轮里有几条推送时：全都声明了，就不执行任何工具。否则那两个查询照常可用，推送里没写这项声明的插件，它自己的工具也可用。
- 和上面的限制一样，它在实时语音里、对 `"read"`、对随用户下一条消息一起送到的推送都不起作用。

## 她什么时候开口 {#when-she-speaks}

### `respond` {#respond}

`respond` 推送会等到她有空：

- 她没在打字也没在说话，而且上一句话结束了至少 2 秒；
- 在实时语音里，用户已经安静了 8 秒；
- 没有小游戏或「一起看」正在接管对话。

这时，所有在等她的推送会在**同一轮**里一起回应：先按 `priority` 从高到低，再按到达先后。优先级再高，也不会打断她正在说的话。

| 情况 | 结果 |
|---|---|
| 因为她一直忙，推送等了超过 90 秒 | 丢掉 |
| 同一个角色有超过 50 条推送在等，或者图片超过 32 MiB | 从优先级最低的开始丢，同级里先丢最新的 |
| 用户让她去休息了（她变成了猫），或者你指定的角色没有开着页面 | 最多 50 条一直等着，**没有时间限制**。再多就丢掉最旧的。她回来以后会回应 |

### `read` {#read}

- 文字聊天时，她会在用户发下一条消息时一并拿到。
- GPT-Live 在语音连接活跃时直接读取静默提示，不主动开口。待机时先排队，唤醒后继续。单条连同包装超出 500 token 且没有可用摘要时，等自然换线或文字聊天。其他语音线路可能要等后台换线。需要她主动说话时请用 `respond`。
- 最多有 50 条在等，再多就丢掉最旧的。没有时间限制。

### 别让等待中的推送过时 {#keep-waiting-pushes-fresh}

推送被丢掉、被替换或者已经说出口，你都得不到通知。比分、进度、传感器读数，以及其他会过时的内容，下面两样都要写上：

```python
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": f"现在的比分是 {home} 比 {away}。"}],
    coalesce_key=f"{self.plugin_id}:score",
    metadata={"expires_in_s": 60},
    target_lanlan=self.character,
)
```

- `coalesce_key`：新推送会替换还在等待的、键相同的推送。每一类消息用一个键。所有插件共用这些键，所以要用你的插件 ID 开头。不写键，就什么也不会替换。
- `metadata["expires_in_s"]`：过了这么多秒还在等，就丢掉。必须是大于 0 的数字，写别的会被忽略。

两者对 `respond` 和 `read` 都有效。已经交给模型的图片无法撤回。

## 大小限制 {#size-limits}

### 文字 {#text}

| 文字 | 上限 |
|---|---|
| 一条推送里她能读到的 | 1,000 token |
| 一轮里她能读到的，所有等待的推送加在一起 | 3,000 token |
| HUD 里的文字 | 200 token |

超长的文字会从末尾截断。一轮里放不下的 `read` 推送不会被截断，而是留到下一轮。聊天气泡显示全文。

### 图片 {#images}

| 图片用于 | 张数 | 总大小 |
|---|---|---|
| `respond` | 8 | 8 MiB |
| `read` | 3 | 8 MiB |
| `["chat"]` | 8 | 放在 `data` 里的图 8 MiB，上传的图不限 |

- `respond`：她拿到一条推送的前 8 张图。整轮也受这个上限约束，图片放不下的推送会等到她的下一轮。
- `read`：先取一条推送的前 8 张，文字聊天时再只留其中**最后** 3 张。这 3 个位置由所有插件共用。没有对话在进行时，图片会被丢掉。
- 不管你发多大的图，她看到的最多是 1280 × 720 像素。聊天气泡保持你发的尺寸。
- GPT-Live 通过会话模型给 `read` 图片写注释，可能产生费用。同一插件只保留最新待处理的图片事件。同一语音会话内相同图片最多分析一次，失败时保留原图文给文字聊天，同源后续消息保持顺序，其他插件可继续。其他不支持原图的语音线路仍可能丢弃 `read` 图片。支持主动看图的线路可将 `respond` 图片转成文字描述。

### 整条推送 {#the-whole-push}

一条推送连同所有 part 和 metadata，最多 `MESSAGE_PLANE_PAYLOAD_MAX_BYTES` = 524288 字节（512 **KiB**）。放在 `data` 里的图片要占文件大小的 4/3，所以单张图最多大约 **383 KiB**。这两个数字都是默认值，运行 N.E.K.O 的人可以用环境变量 `NEKO_MESSAGE_PLANE_PAYLOAD_MAX_BYTES` 修改上限。

超过上限的推送整条都发不出去，里面的文字也会跟着丢掉。返回结果会写 `payload_too_large`，插件日志会指出是哪个 part 太大。更大的图片用 `ctx.images.upload()`。

## 上传图片：`ctx.images.upload()` {#image-upload-ctx-images-upload}

图片太大、放不进 `data` 时，把它交给这个方法，它会返回一个可以传给 `push_message()` 的 image part：

```python
try:
    image_part = await self.ctx.images.upload(image_bytes)
except Exception as error:
    # 太大、不是图片，或者没有按时得到回应。
    self.logger.warning("图片没有上传成功：%s", type(error).__name__)
else:
    self.push_message(
        visibility=["chat"],
        parts=[{"type": "text", "text": "{MASTER_NAME} 要的照片。"}, image_part],
    )
```

光是上传，什么也不会显示，她也不知道。拿到 part 就尽快推送，不要存起来。图片只放在内存里：重启之后，或者后来又传了很多新图，它就没了。

| 限制 | 数值 | 超过时 |
|---|---|---|
| 文件大小 | `MAX_SOURCE_IMAGE_BYTES` = 33554432（32 MiB） | `ValueError` |
| 宽 × 高 | `MAX_SOURCE_IMAGE_PIXELS` = 16777216 | `ValueError` |
| 转成 JPEG 之后的大小 | `MAX_UPLOADED_IMAGE_BYTES` = 8388608（8 MiB） | `ValueError` |
| 滚动 60 秒内的上传请求 | 每个插件 120 次，每个插件服务器 480 次 | `RuntimeError` |
| 上传并发和排队 | 每个插件并发 1 个，每个服务器并发 4 个，最多 8 个排队，等待上限 1 秒 | `RuntimeError` |
| 最长边 | `MAX_IMAGE_EDGE` = 2048 | 缩小，不报错 |
| `timeout` | 3 秒，最多 30 | `TimeoutError` |

文件不是图片，会抛出 `OSError`；上传失败，会抛出 `RuntimeError`。

结果总是单帧 JPEG。动图只留第一帧，透明的地方变成白色。可以传 `mime` 参数，但会被忽略。

不能在生命周期钩子（`startup`、`shutdown`、`freeze` 等）里调用它，否则会抛出 `RuntimeError`。

## 提交结果 {#submission-result}

`push_message()` 返回一个 dict。`submitted` 表示推送有没有离开你的插件，不表示她收到了、回应了，也不表示音频在播放。

```python
result = self.push_message(parts=[{"type": "text", "text": "下载好了。"}])
if not result["submitted"]:
    # 只记原因，绝不记消息正文。
    self.logger.warning("推送没有发出去：%s", result.get("reason"))
```

| `reason` | 含义 | 怎么办 |
|---|---|---|
| `backpressure` | 一下子消息太多 | 稍等一会儿再推 |
| `transport_error` | 发送失败 | 稍等一会儿再推 |
| `transport_unavailable` | 没有连上 N.E.K.O | 稍等一会儿再推 |
| `payload_too_large` | 推送超过了[大小上限](#the-whole-push) | 把它变小。原样再推，每次都会失败 |

推送失败了，N.E.K.O 不会替你重发。

如果 `submitted` 是 `True`，却什么都没发生，依次检查：

1. 她的页面开着，而且没有别的角色的页面开着。或者写了 `target_lanlan`。见[谁会收到](#who-receives-it)。
2. `ai_behavior` 是 `"respond"`。`"read"` 推送要等用户的下一条消息。
3. 她没有连续忙超过 90 秒。见[她什么时候开口](#when-she-speaks)。
4. 文字是句子，不是 JSON。见 [`parts` 类型](#parts-types)。

## `finish()` 的投递模式 {#finish-delivery-modes}

入口跑完以后，不用 `push_message()`，结果也会送到她那里。这一节说的是 Agent 直接调用入口的情况。结果会交给派任务的那个角色，所以不用写她的名字。

换成别人调用这个入口，`delivery`、`result_kind` 和 `expires_in_s` 都不起作用，结果直接交给调用方：使魔、插件管理器、你的面板或其他插件。见 [Agent 怎么调用入口](./entries#how-the-agent-calls-an-entry)。

```python
@plugin_entry(
    id="sync_notes",
    description="同步用户的笔记。",
    llm_result_fields=["summary"],
)
async def sync_notes(self, **_):
    count = await self.sync_all()
    return await self.finish(data={"summary": f"{count} 条笔记已经同步好。"}, delivery="passive")
```

`finish()` 什么也不发送，只负责拼出返回值，所以一定要写成 `return await self.finish(...)`。返回 `Ok({...})` 等于 `delivery="proactive"`。

`data` 里的内容她不会全看到。她看到的是你在 `llm_result_fields` 里列的字段；没列的话，看 `data["reply"]`。两样都没有，她只会看到「done」。文字超过 200 token 会被截断。完整规则见[控制 AI 看到什么](./entries#controlling-what-the-ai-sees)。

| `delivery` | 她怎么做 |
|---|---|
| `"proactive"`（默认） | 一有空就说出结果，和 [`respond`](#respond) 一样 |
| `"passive"` | 先不说话，以后才知道，和 [`read`](#read) 一样 |
| `"silent"` | 完全不知道 |

三种情况下，喵能力的任务窗口都会给用户列出这个办完的任务，并显示结果的开头。

`reply=True` 和 `reply=False` 是 `"proactive"` 和 `"silent"` 的旧名字，已经弃用。

### 结果的语义：任务汇报还是事件 {#result-semantics-task-report-vs-event}

默认情况下，N.E.K.O 会告诉她：你的插件办完了一个任务，请她汇报。如果入口只是查个状态，或者回一句「已经开始了」，这样说就不合适。这时把结果声明成事件，她就会当成一条新消息来回应：

```python
@plugin_entry(
    id="service_status",
    description="查一下录制程序是不是在运行。",
    llm_result_fields=["summary"],
    metadata={"result_kind": "event", "expires_in_s": 30},
)
async def service_status(self, **_):
    return Ok({"summary": "录制程序正在运行。"})
```

只想改某一次调用，就给 `finish()` 传 `meta={"agent": {"result_kind": "event", "expires_in_s": 10}}`。它优先于入口的 `metadata`。

`expires_in_s` 的意思是：过了这么多秒结果还在等，就丢掉。对入口结果来说，它只有和 `"event"` 一起用才有效。失败或被拦下的结果始终是任务汇报。
