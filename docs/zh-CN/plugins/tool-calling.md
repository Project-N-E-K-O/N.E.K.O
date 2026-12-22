# 角色能调用的工具

用 `@llm_tool`，角色在聊天中途就能调用你插件里的方法，比如先查一下天气，再回答用户。如果她要在同一条回复里用到插件的结果，就看这一页。

## 选择 `@plugin_entry` 还是 `@llm_tool` {#choosing-an-entry-type}

| | `@plugin_entry` | `@llm_tool` |
|---|---|---|
| 谁来调用 | Agent（N.E.K.O 里负责办事的部分）、插件管理器、你的面板、其他插件 | 聊天模型，在她说话时直接调用。Agent 看不到它 |
| 结果去哪里 | 谁调用就给谁。如果是在办任务，由 Agent 向她汇报 | 直接进入她正在写的回复 |
| 适合做什么 | **大多数功能。** 耗时较长的、要改文件的，或者只是任务里的一步 | 少数几个她说话时就要用到的简短调用：查点东西、在游戏里走一步 |

- 优先用入口。她照样用得到：她把任务交给 Agent，Agent 再挑选入口。见 [Agent 怎么调用入口](./entries#how-the-agent-calls-an-entry)。
- 每次聊天请求都会带上所有工具的描述和参数。每多一个工具，就多花一些 token，模型也更难选对。
- 想两种方式都提供，就写两个小方法，共用一个辅助函数。

## 最小示例 {#smallest-example}

下面是一个插件完整的 `__init__.py`。如果还没有插件，先看[快速开始](./quick-start)。

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class DicePlugin(NekoPluginBase):
    @llm_tool(
        name="dice_roll",
        description="掷一个骰子。用户想掷骰子，或者想要一个随机数时使用。",
        parameters={
            "type": "object",
            "properties": {
                "sides": {"type": "integer", "description": "骰子有几面，比如 6 或 20"},
            },
        },
    )
    async def roll(self, sides: int = 6, **_):
        if not isinstance(sides, int) or not 2 <= sides <= 1000:
            return {
                "output": {"message": "没有掷。骰子的面数要在 2 到 1000 之间。"},
                "is_error": True,
                "error": "bad_sides",
            }
        return {"sides": sides, "result": random.randint(1, sides)}
```

启动插件，在聊天里让她掷一个 20 面的骰子。插件启动时 SDK 会注册这个工具，插件停止时再移除。`plugin.toml` 里什么都不用加。不要自己去调用 N.E.K.O 的本地服务器。

工具能不能用，先看这两条：

- 方法必须是 `async def`。写成普通的 `def` 也能注册，她也看得到，但每次调用都会失败，报错是 `Entry must be 'async def'`。
- 方法必须写在插件类上。写在 `PluginRouter` 的方法上，`@llm_tool` 不起任何作用，也没有提示。要用 router 里的功能，就在插件类上写一个简短的 `@llm_tool` 方法去调用它。

## 参数 {#parameters}

| `@llm_tool` 的参数 | 默认值 | 含义 |
|---|---|---|
| `name` | 方法名 | 模型看到的名字。见[名字](#names) |
| `description` | `""` | 工具做什么、什么时候用。模型只靠这段文字决定要不要用 |
| `parameters` | 没有参数 | 调用参数的 JSON Schema，最外层必须是对象 |
| `timeout` | `30.0` | 每次调用最多多少秒，大于 0，不超过 300。见[限制](#limits) |
| `role` | `None` | 只给某一个角色。见[哪个角色能用这个工具](#which-character-gets-the-tool) |
| `reply_tail` | `False` | 允许工具在回复后面附上图片。见[回复之后配图](./reply-tail) |
| `permissions` | 声明过的全部权限 | 只让工具用 `plugin.toml` 里的一部分权限。见[收窄某个入口或工具](./permissions#narrow-one-entry-or-tool) |

JSON Schema 要自己写。`@llm_tool` 和 `@plugin_entry` 不同，不会从方法签名里读。不写 `parameters`，模型就以为这个工具没有参数。

schema 尽量简单。它会原样发给用户的模型服务商，只要有一个 schema 被服务商拒绝，就可能让所有工具都不能用。只用 `type`、`description`、值为字符串的 `enum`、`format`、`nullable`、`properties`、`items` 和 `required`。不要用 `$ref`、`oneOf`、`anyOf`、值为数字的 `enum`，也不要把 `type` 写成列表。

### 哪些东西没人替你检查 {#what-is-not-checked-for-you}

schema 只是告诉模型该怎么填。方法运行之前，没有任何地方拿它来核对参数：

| 模型发来 | 你的方法收到 |
|---|---|
| `required` 里的键没有给值 | 一次缺这个参数的调用；Python 里没有默认值就会抛出 `TypeError` |
| 没有声明过的键 | 这个键也会传进来；没有 `**_` 就会抛出 `TypeError` |
| 类型不对，比如该是 `20` 却给了 `"20"` | 类型不对的值，原样传入 |
| 损坏的 JSON | 一个叫 `_raw` 的参数，里面是原文 |
| 不是对象的 JSON | 一个叫 `value` 的参数 |

所以每个参数都要有默认值，要接受 `**_`，值也要自己检查，就像上面的示例那样。

这些参数来自用户的对话，不要写进日志。

## 返回什么 {#what-to-return}

返回普通的 JSON 值：`str`、数字、`bool`、`list`、`dict`。里面有 `tuple`、`set` 或你自己的对象时，调用会失败（`Plugin result is not MessagePack-serializable`）。整个返回值都会进入她的上下文，所以要短。

| 你的方法 | 她得到 |
|---|---|
| 返回一个值，或者 `Ok(value)` | 这个值 |
| 返回 `{"output": X, "is_error": True, "error": "code"}` | 只有 `X` |
| 返回 `{"output": X, "images": [...]}` | `X` 和图片 |
| 抛出异常，或者返回 `Err(...)` | 你的消息，外面套着一句技术性的话（`Plugin '...' entry '...' execution failed: ...`）。异常的类名会丢失 |
| 运行时间超过 `timeout` | 超时错误 |

- 一定要说清楚发生了什么。`None` 到她那里是 `null`，她只能靠猜。
- 密钥绝不能返回，也不能放在异常里。结果和错误信息都会发给用户的模型服务商。
- 措辞怎么写，见[写给角色看的文字](./character-dialogue)。

### 错误 {#errors}

把说明放在 `output` 里面：

```python
return {
    "output": {"message": "没有找到叫这个名字的城市。"},
    "is_error": True,
    "error": "city_not_found",
}
```

`is_error` 和 `error` 只是让 N.E.K.O 把这次调用记为失败。只要有 `output`，她就看不到这两个键。如果写 `"output": None`，她读到的只有 `null`。

预料之中的失败，请返回这种格式，不要抛出异常：这样她读到什么由你来定。

返回的 dict 里只要有 `is_error`，或者同时有 `output` 和 `images`，就一定会按这种格式处理。普通数据不要用这些键。只有 `output` 或只有 `images` 的 dict 算普通数据，会整个交给她，所以成功的结果不要再套一层 `output`。

### 图片 {#pictures}

工具可以给她一张图片看。下面的方法需要 `import asyncio` 和 `import base64`：

```python
@llm_tool(name="chess_look_at_board", description="看一眼棋盘现在的样子。")
async def look_at_board(self, **_):
    jpeg = await asyncio.to_thread(self._render_board)  # 返回 bytes
    return {
        "output": {"move": 12, "to_move": "white"},
        "images": [
            {
                "data_b64": base64.b64encode(jpeg).decode("ascii"),
                "mime": "image/jpeg",
                "vision_prompt": "现在的棋盘，从白方一侧看过去。",
            }
        ],
    }
```

| 限制 | 数值 |
|---|---|
| 格式 | JPEG 或 PNG。`mime` 必须和数据一致，也可以不写 |
| `data_b64` | 不带 `data:` 前缀的 base64，最大 2 MiB。超过 500 KiB 会先压小，再以 JPEG 发送 |
| 尺寸 | 宽 × 高最多 8,294,400 像素，相当于 3840 × 2160 |
| 数量 | 每次调用 2 张，每条回复里所有工具加起来也是 2 张 |
| `vision_prompt` | 图片的说明文字，超过 2000 个字符会截断 |

- `output` 要写得不看图也能明白。语音会话里她一定看不到图，有些模型也读不了图片。
- 有图片被丢弃、压小或没有显示时，结果里的 `_image_warnings` 会告诉她。调用本身不会因此失败。
- 只有在工具返回图片的那一条回复里，她才看得到图。如果之后可能还要看，就在 `output` 里放一个 id，再做一个工具，按 id 返回图片。
- 这些图片是给她看的。想给用户看图，请用[回复之后配图](./reply-tail)或 [push_message](./push-message)。

## 名字 {#names}

- 可以用字母、数字、`_`、`-` 和 `.`，长度 1 到 64 个字符，不能全是点。否则会抛出 `ValueError`；如果是 `@llm_tool` 抛出的，插件就加载不了。尽量不要用点，有些模型服务商可能会拒绝。
- 所有插件和内置工具共用一套名字，先到先得。后来的同名注册会被拒绝，用 `@llm_tool` 时你的插件也收不到报错。所以名字开头要带上你自己的标识：用 `dice_roll`，不要用 `roll`。
- 同一个插件里有两个同名的 `@llm_tool` 方法时，其中一个会被忽略，没有任何提示。

## 运行时注册 {#register-at-run-time}

名字或参数取决于[设置](./storage#settings)时，就用这种方式。在下面的例子里，用户的电台是 `[radio]` 表里的一组名字：

```python
from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin


@neko_plugin
class RadioPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        stations = await self.config.get("radio.stations", [])
        if not stations:
            return
        self.register_llm_tool(
            name="radio_play",
            description="播放用户的一个电台。",
            parameters={
                "type": "object",
                "properties": {"station": {"type": "string", "enum": stations}},
                "required": ["station"],
            },
            handler=self._play,
        )

    async def _play(self, station: str = "", **_):
        return {"playing": station}
```

`name`、`description`、`parameters`（可以是 `None`）和 `handler` 必须给。`timeout`、`role`、`reply_tail` 和 `permissions` 的用法和装饰器里一样。处理函数必须是 `async def`，所以不能用 `lambda`。

| 调用 | 作用 |
|---|---|
| `register_llm_tool(...)` | 发出注册请求，马上返回 `True`。它不会告诉你工具有没有被接受 |
| `unregister_llm_tool(name)` | 移除工具。你的插件没有这个名字的工具时返回 `False` |
| `list_llm_tools()` | 列出你的插件登记了哪些工具，但看不出它们有没有被接受 |
| `await register_llm_tool_async(...)` | 等到答复，再把答复返回给你 |
| `await unregister_llm_tool_async(name)` | 同上，用于移除 |

要修改描述或参数，比如设置变了，就先移除工具，再带上全部参数重新注册。`role`、`timeout` 这些之前的值都不会保留。插件自己已经有同名工具时，再注册会抛出异常。

### 确认有没有成功 {#find-out-whether-it-worked}

```python
result = await self.register_llm_tool_async(
    name="radio_play",
    description="播放用户的一个电台。",
    parameters=schema,
    handler=self._play,
)
if not result["ok"]:
    self.logger.warning("radio_play 不可用：%s %s", result["error"], result["message"])
```

成不成功看 `ok`。它是 `False` 时，工具已经从你的插件里撤掉了，以后还可以用同一个名字再注册。`error` 里的这些错误码值得处理：

| `error` | 含义 | 怎么办 |
|---|---|---|
| `rejected` | 名字属于其他插件或内置工具，或者还没有加载任何角色 | 看 `failed_roles`。换个名字，或者晚点再试 |
| `in_development` | 项目在插件工坊里标着「开发中」 | 把这个开关关掉 |
| `main_server_unavailable`、`busy` | 什么都没有注册 | 晚点再试 |
| `main_server_error` | 请求被拒绝，比如 `role` 里的角色不存在 | 看 `message`，改正参数 |
| `timeout` | 没有收到答复。工具可能注册上了，也可能没有 | 先调用 `unregister_llm_tool_async(name)`，再重新注册 |
| `not_registered` | 只在移除时出现：本来就没有可移除的 | 不用管 |
| `partial_failure` | 只在移除时出现：有些角色还留着这个工具 | 再调用一次 |

其他错误码（`plugin_stopped`、`host_unavailable`、`invalid_request`）记进日志就行。

- 注册失败后，SDK 可能会自己清理。如果 `result["cleanup"]` 不是 `None`，而且它的 `ok` 是 `False`，晚点再调用一次 `unregister_llm_tool_async(name)`。
- 这两个调用最多等 `request_timeout` 秒（默认 40，最大 60），清理可能再加 15 秒。插件启动时没有这么多时间，所以在 `startup` 里要用不带 `_async` 的版本。见[超时](./runtime-model#timeouts)。
- 同一个名字的调用会排队，一个接一个执行。不要对同一个名字混用两种版本。
- 参数写错会抛出异常：`ValueError`（名字、`timeout`、`request_timeout`），`TypeError`（`handler` 不能调用），`PermissionDeniedError`（`permissions` 里有 `plugin.toml` 没声明的权限），`SdkError`（插件已经有这个名字的工具）。`register_llm_tool` 抛出的异常相同，只是不检查 `timeout`。

## 哪个角色能用这个工具 {#which-character-gets-the-tool}

`role=None` 时，所有角色都能用，包括之后才加载的角色。写成 `role="Ling"`，就只有叫这个名字的角色能用。这个角色必须已经存在，否则工具不会注册。用户给她改名或者删掉她以后，工具也就没了。

一个插件里，每个工具名只能有一份。想给两个角色用、不给第三个用，就注册两个名字不同的工具。

你的方法不知道是哪个角色在调用。如果一定要知道，就给每个角色各注册一个工具，名字和 `role` 都不同。带 `reply_tail=True` 的工具会多收到一个参数 `_ctx`，但只限于她正在回答用户打字发来的消息时。用 `(_ctx or {}).get("lanlan_name")` 读取名字。在语音会话里，或者她自己主动说话时，没有这个参数。

## 工具为什么没有出现 {#why-the-tool-does-not-show-up}

`@llm_tool` 只在插件启动时注册一次。失败了不会重试，你的插件也看不到错误。想知道原因，打开**开发者中心 > 服务器日志**，搜索工具名。看到 `LLM tool registered with main_server` 就说明成功了。用 `register_llm_tool_async` 可以在代码里得到同样的答案。

| 原因 | 怎么办 |
|---|---|
| 插件没有运行 | 启动它。带工具的插件从不进入待命，所以 `activation = "on_demand"` 对它不起作用 |
| 项目标着「开发中」（**插件工坊**里的一个开关。使魔是 N.E.K.O 里专门干活的 Agent，由它写的项目默认开着）。日志：`the plugin is in development` | 关掉开关。正在运行的插件会重载，并注册它的工具 |
| 名字已经被其他插件或内置工具占用。日志：`cross-source overwrite refused` | 换个名字 |
| `timeout` 超过 300。`@llm_tool` 和 `register_llm_tool` 会接受它，没有提示。日志：`status=422` | 用 300 或更小的值 |
| `role` 里的角色不存在。日志：`status=404` | 改正名字 |
| N.E.K.O 还在启动，或者没有加载角色。日志：`register_remote_tool HTTP error`，或者带 `failed_roles=[]` 的 `rejected` | 重载插件：**更多 > 重载** |
| `@llm_tool` 写在 `PluginRouter` 的方法上 | 移到插件类上 |
| `permissions` 里有 `plugin.toml` 没声明的权限。插件日志里有 `Entry not registered` | 声明它，或者把它去掉 |
| 语音会话已经开始了。用 Gemini Live 时，工具在会话开始时就定下来了 | 重新开始一次语音会话 |
| 聊天模型不支持工具 | 换一个模型 |

写成普通 `def`、`timeout` 超过 300，`neko-plugin check` 都会报错；写在 router 上的工具，它查不出来。

**工具注册上了，但她不用。** 改进 `description`：用用户会说的话，写清楚什么时候该用它。

**她用了，但每次调用都失败。** 日志里，工具的名字是 `__llm_tool__` 加上它自己的名字。插件自己的日志（**插件诊断 > 日志**）只显示错误的类型，比如 `error_type=TypeError`。具体的消息在**开发者中心 > 服务器日志**里，跟在 `llm_tool_callback exception` 后面。

## 限制 {#limits}

| 限制 | 数值 |
|---|---|
| `timeout` | 大于 0，最多 300 秒，默认 30 |
| 文字聊天 | 一条回复里最多 3 轮工具调用。同时发出的几个调用算一轮。用完以后，她只能不用工具直接回答 |
| 语音会话 | 所有工具加起来，15 秒内 4 次。多出来的调用不会运行，她会收到停止调用的提示 |

- 一次调用就返回足够的内容。一长串小调用会被中途截断。
- 工具运行时，她一直在等。到了超时，你的方法会被取消，请在 `finally` 里收尾。
- 耗时更长的工作，先启动一个[后台任务](./runtime-model#background-work)，返回 `{"status": "started"}` 这样的内容，再用 [push_message](./push-message) 报告结果。你的方法不知道是哪个角色，所以要看看[推送会发给谁](./push-message#who-receives-it)。
- 如果她的回复是由这样的推送引起的，默认只能使用你这个插件的工具，外加两个内置的查询工具。见[推送能用哪些工具](./push-message#which-tools-a-push-may-use)。
- 绝对不要在方法里阻塞。见[事件循环和阻塞调用](./runtime-model#event-loops-and-blocking-calls)。

N.E.K.O 各个服务器之间的 HTTP 接口约定见[运行时工具 API](/zh-CN/api/rest/tools)。插件用不了它，这样的请求会被拒绝。
