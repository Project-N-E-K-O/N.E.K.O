# 入口与参数

入口是插件里供别人调用的方法：用户、你自己的面板、其他插件和 Agent 都可以调用。几乎每个插件都至少有一个入口。

Agent 是 N.E.K.O 里负责办事的部分：角色把任务交给它，它去办。「喵能力」是它在应用里的窗口和总开关。

如果你想让角色在聊天时自己调用某个功能，更合适的可能是聊天工具。见[选择 `@plugin_entry` 还是 `@llm_tool`](./tool-calling#choosing-an-entry-type)。

## 最简单的入口 {#the-simplest-entry}

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="打招呼", description="说一声你好")
    async def hello(self):
        return Ok({"message": "你好！"})
```

- 方法必须写成 `async def`。写成普通的 `def`，每次调用都会失败，报错是「Entry must be 'async def'」。
- `id` 是调用方用的名字，完整写法是 `<plugin_id>:<entry_id>`。只用字母、数字、`_` 和 `-`。不写就用方法名。
- `description` 一定要写。AI 靠它挑选入口。

想试一下，就启动插件，打开**插件** > 你的插件 > **诊断** > **入口点**，点入口旁边的**触发**。结果在**开发者中心** > **运行记录**里看。

## 加上参数 {#adding-parameters}

参数直接写在方法签名里：

```python
@plugin_entry(id="greet", name="问候", description="按名字向一个人问好")
async def greet(self, name: str, times: int = 1, **_):
    return Ok({"messages": [f"你好，{name}！"] * times})
```

N.E.K.O 会根据签名生成输入 schema，也就是用户和 AI 看到的参数列表。没有默认值的参数是必填的。

| 类型注解 | 公布出去的类型 |
|---|---|
| `str`、`int`、`float`、`bool` | string、integer、number、boolean |
| `list`、`list[str]` | array |
| `dict` | object |
| `X \| None` | X 或 null |
| `Annotated[X, "text"]` | 带描述的 X |

其他注解（`Literal`、`Enum`、`date` 等）公布出去时不带类型，用户和 AI 都不知道能填哪些值。这种情况请用 [Pydantic 模型](#many-parameters-use-a-pydantic-model)。参数不要叫 `args` 或 `kwargs`，这两个名字不会出现在 schema 里。

普通签名只描述输入，不检查输入：

- 调用方传什么，你就收到什么。`times` 可能是 `"3"`，也可能是 `-1`。
- 少传了必填参数，或者多传了方法里没有的参数，都会抛出 `TypeError`，这次调用就失败了。AI 有时会编出不存在的参数，加上 `**_` 就能忽略它们。

::: tip 触发表单比你的 schema 简单
只有字符串、数字和布尔值有对应的输入控件。列表、对象和 `X | None` 只有一个文本框，入口收到的是字符串。没有默认值的字段留空时，会传 `""`、`0` 或 `false`。要测试其他值，请从面板或另一个插件调用。
:::

## 给参数加描述 {#adding-descriptions-to-parameters}

```python
from typing import Annotated


@plugin_entry(id="greet", name="问候", description="按名字向一个人问好")
async def greet(
    self,
    name: Annotated[str, "对方的名字"],
    times: Annotated[int, "重复几次"] = 1,
    **_,
):
    return Ok({"messages": [f"你好，{name}！"] * times})
```

触发表单会显示这段描述，不再显示参数名。AI 填参数之前也会先读它。这里只能写普通字符串，`Annotated` 里的 `Field(description="...")` 和 `tr(...)` 都会被忽略。

## 参数多时用 Pydantic 模型 {#many-parameters-use-a-pydantic-model}

需要检查输入、只允许几个固定选项，或者参数超过三个左右时，就用模型：

```python
import random
from typing import Literal

from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry
from pydantic import BaseModel, Field


class RollParams(BaseModel):
    sides: Literal[6, 10, 20] = Field(default=6, description="每个骰子有几面")
    count: int = Field(default=1, ge=1, le=20, description="掷几个骰子")


@neko_plugin
class DicePlugin(NekoPluginBase):
    @plugin_entry(
        id="roll",
        name="掷骰子",
        description="掷一个或多个骰子",
        llm_result_fields=["summary"],
    )
    async def roll(self, params: RollParams):
        rolls = [random.randint(1, params.sides) for _ in range(params.count)]
        return Ok({"summary": f"掷出了 {rolls}，合计 {sum(rolls)}", "rolls": rolls})
```

如果方法只有一个参数，而且类型是 Pydantic 模型，公布出去的就是这个模型的 schema，输入也会先校验，再运行你的代码。调用方直接传字段（`{"sides": 20, "count": 2}`），不用套一层 `params`。输入不符合要求时调用失败，报错是「parameter validation failed」。模型里没有的字段会被丢掉。

声明输入还有两种写法：

- `@plugin_entry(params=RollParams)`，方法写成 `async def roll(self, sides: int, count: int)`。输入先校验，再拆成一个个参数传进来。
- `@plugin_entry(input_schema={...})`，JSON Schema 由你自己写。它只用来公布，不会拿来检查输入。

## 返回成功和失败 {#returning-success-and-failure}

```python
from plugin.sdk.plugin import Err, Ok, SdkError, plugin_entry


@plugin_entry(id="divide", name="除法", description="两个数相除")
async def divide(self, a: float, b: float, **_):
    if b == 0:
        return Err(SdkError("不能除以零"))
    return Ok({"result": a / b})
```

| 你的写法 | 调用方得到 |
|---|---|
| 返回 `Ok(data)` | 成功 |
| 返回普通的值，或者 Pydantic 模型实例 | 成功，和 `Ok(...)` 一样 |
| 返回 `Err(SdkError("原因"))` | 调用失败，错误信息以你写的消息结尾 |
| 抛出异常 | 调用失败，错误信息以异常的消息结尾。插件会继续运行 |

**失败。** 预料之中的失败用 `Err` 返回。用户和 AI 都会看到这条消息，所以要写得让他们看得懂。密钥和用户说过的话不要写进去。

- N.E.K.O 会在你的消息前面加一段技术性的前缀：`Plugin '...' entry '...' execution failed: ...`。
- `SdkError` 上的 `code` 传不到调用方。其他插件看到的是 `PLUGIN_EXECUTION_FAILED`，运行记录里显示的是 `INTERNAL`。

**数据。** `data` 请用 dict。只返回一个字符串或列表，其他插件能用，但角色读不到（见下一节）。

- 只用字符串、数字、布尔值、`None`、列表、dict 和 Pydantic 模型。里面如果有 `tuple` 或 `set`，调用会失败，报错是「Plugin result is not MessagePack-serializable」。先转成列表。
- 结果超过约 4.5 MiB 时调用会失败。数据太大就存成[文件](./storage#files)，返回文件名。

想决定她是马上说这个结果、晚点再说，还是根本不说，就在最后写 `return await self.finish(...)`。见 [`finish()` 的投递模式](./push-message#finish-delivery-modes)。

## 控制 AI 看到什么 {#controlling-what-the-ai-sees}

把要给 AI 读的字段列在 `llm_result_fields` 里。凡是 Agent 可能调用的入口，都应该设置它。不设置的话，角色通常只能看到一个「done」。

```python
@plugin_entry(
    id="search",
    name="搜索",
    description="搜索商品目录",
    llm_result_fields=["summary"],
)
async def search(self, query: str, **_):
    items = await self._find(query)
    titles = "；".join(item["title"] for item in items[:5])
    return Ok({
        "summary": f"找到 {len(items)} 条结果：{titles}",  # AI 读这个
        "items": items,  # 面板和其他插件仍然拿得到
    })
```

| 列出的字段的值 | AI 读到 |
|---|---|
| 字符串、数字、布尔值 | 值本身 |
| 列表 | 只有长度，比如 `(5条)` |
| dict、`None`，或者字段不存在 | 什么都没有 |

- 只认 dict 结果最外层的键。
- 只有一个字段时，只显示它的值。有多个时，显示成 `name: value, name: value`。
- 如果列出的字段都没有内容可显示，AI 读到的是你最后一次 `run_update(message=...)` 的消息，没有的话就只有「done」。
- 文字超过 200 token 会被截断。错误信息也一样，最多 200 token。

所以，把一句写好的、完整的话放进一个字符串字段，再把这个字段列出来。不要列数组或嵌套对象。

`llm_result_model=Model`（或者它的别名 `fields=Model`）改用 Pydantic 模型来指定字段。这三个选项都没设时，Pydantic 返回注解也有同样的作用。这两种情况下，AI 只读模型里的**必填**字段。有默认值的字段 AI 看不到，除非所有字段都有默认值。想要别的效果，就设置 `llm_result_fields`。

用 `finish(data=...)` 时，如果 `data` 里缺了列出的字段，或者 `data` 不符合模型，调用会失败。只有 `delivery="silent"` 会跳过这项检查。用 `Ok(...)` 时，缺的字段只是不显示。

## `@plugin_entry` 的选项 {#options-of-plugin-entry}

| 选项 | 默认值 | 作用 |
|---|---|---|
| `id` | 方法名 | 入口的 id |
| `name` | 同 `id` | 显示给用户的名字。可以是字符串；需要[多语言](./sdk-reference#text-in-several-languages)时写 `tr("key", default="...")`。`tr` 从 `plugin.sdk.plugin` 导入 |
| `description` | `""` | 入口做什么，给用户和 AI 看。字符串或 `tr(...)` |
| `params` | `None` | 用来校验输入的 Pydantic 模型 |
| `input_schema` | 自动生成 | 输入的 JSON Schema，只公布，不校验。不能和 `params` 一起用 |
| `model_validate` | `True` | 设成 `False` 后，即使有模型也直接传入原始参数 |
| `llm_result_fields` | `None` | AI 读哪些字段 |
| `llm_result_model`、`fields` | `None` | 同上，用模型来写。三个里只能用一个 |
| `output_schema` | 取自返回注解 | 结果的 JSON Schema。见[输出契约](#output-contract) |
| `strict_output` | `False` | 设成 `True` 后，结果不符合契约时调用失败 |
| `timeout` | `None` | 一次调用最多能跑多少秒。`None` 表示 300 秒。`0` 表示不限时。见[超时](./runtime-model#timeouts) |
| `permissions` | `None` | 这个入口需要哪些权限 id，从插件声明过的里面选。见[收窄某个入口或工具](./permissions#narrow-one-entry-or-tool) |
| `persist` | `None` | 设成 `True` 或 `False`，单独决定这次调用之后要不要保存 `__freezable__` 里的状态。`persist_mode` 是 `off` 时不起作用。见[冻结后仍保留的状态](./storage#state-kept-across-a-freeze) |
| `quick_action` | `False` | 在聊天工具栏里为这个入口提供一个按钮。见 [`@quick_action`](./decorators#quick-action) |
| `metadata` | `None` | 附加数据。有特定含义的键：[可见性](#which-entries-the-agent-can-see)相关的键，以及 `result_kind` 和 `expires_in_s`（见 [`finish()`](./push-message#finish-delivery-modes)） |
| `kind`、`auto_start` | `"action"`、`False` | 会存下来，但没有任何地方用到。入口不会自己运行，要在启动时做事就用 [`@lifecycle(id="startup")`](./decorators#lifecycle) |

## 哪些方法可以被调用 {#which-methods-can-be-called}

- 带 `@plugin_entry` 的方法，写在插件类或 [router](./router) 里都行。
- [动态入口](#dynamic-entries-register-at-runtime)。
- 插件类的方法，名字写在 `plugin.toml` 的 [`[[plugin.entries]]`](./plugin-toml#plugin-entries) 里。其他插件不能调用这种入口，请改用 `@plugin_entry`。

除此之外的公开方法，有人按名字调用时，目前仍可能运行，插件日志里会出现「Deprecated plugin_entry call」。以后的版本会拒绝这种调用，所以请把方法声明成入口。

名字以 `_` 开头的方法永远不能被调用，加了 `@plugin_entry` 也不行。

## 动态入口：运行时注册 {#dynamic-entries-register-at-runtime}

有些入口要到运行时才知道，比如由设置决定的，这时就在代码里注册：

```toml
# config.example.toml
[commands.greet]
name = "问候"
description = "按名字向一个人问好"
template = "你好，{text}！"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin


@neko_plugin
class CommandsPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def on_startup(self, **_):
        config = await self.config.dump()
        for command_id, command in config.get("commands", {}).items():
            self.register_dynamic_entry(
                entry_id=command_id,
                handler=self._make_handler(command.get("template", "{text}")),
                name=command.get("name", command_id),
                description=command.get("description", ""),
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string", "description": "要填进去的文字"}},
                    "required": ["text"],
                },
                llm_result_fields=["output"],
            )

    def _make_handler(self, template: str):
        async def handler(text: str = "", **_):
            return Ok({"output": template.replace("{text}", text)})

        return handler
```

对调用方来说，动态入口和其他入口用起来一样。不同的地方有：

- 处理函数必须是 `async def`。
- `input_schema` 要自己写。它不会根据处理函数生成，输入也从不校验。
- 没有 `params`、`strict_output`、`quick_action`、`persist` 和 `metadata`，所以没法对 Agent 隐藏动态入口。
- id 已经存在时会抛出 `SdkError`。不捕获的话，你的 `startup` 钩子就会失败。
- 入口只在插件运行期间存在，每次启动都要重新注册。

`register_dynamic_entry()` 接受 `entry_id` 和 `handler`，这两个必须给。另外还接受这些选项，含义和 [`@plugin_entry`](#options-of-plugin-entry) 里的相同：`name`、`description`、`input_schema`、`timeout`、`llm_result_fields`、`output_schema`、`permissions`。如果写了 `plugin.toml` 里没有声明的权限，会抛出 `PermissionDeniedError`，入口也不会注册。

下面这些调用都不是 `async`，不要写 `await`：

| 调用 | 作用 |
|---|---|
| `self.register_dynamic_entry(...)` | 添加入口，返回 `True` |
| `self.unregister_dynamic_entry(id)` | 移除入口 |
| `self.disable_entry(id)`、`self.enable_entry(id)` | 关掉和打开入口。关掉期间谁都看不到它，调用会失败，报错是「not found」 |
| `self.is_entry_enabled(id)` | 返回 `True` 或 `False`，没有这个入口时返回 `None` |
| `self.list_entries(include_disabled=False)` | 返回一个 dict 列表，插件的每个处理函数对应一项，包括生命周期钩子和定时器。动态入口的 `item["dynamic"]` 是 `True` |

`unregister_dynamic_entry`、`disable_entry` 和 `enable_entry` 只对动态入口有效。传入其他 id 时什么都不改，返回 `False`。

## 输出契约 {#output-contract}

输出契约告诉调用方结果长什么样，其他插件就可以放心依赖它。如果你的入口只给用户和角色用，可以跳过这一节。

```python
from plugin.sdk.plugin import plugin_entry
from pydantic import BaseModel


class SearchReply(BaseModel):
    summary: str
    count: int


@plugin_entry(id="search", name="搜索", description="搜索商品目录")
async def search(self, query: str, **_) -> SearchReply:
    return SearchReply(summary="找到 3 条结果", count=3)
```

| 声明方式 | 是否公布 | 每次调用是否检查 |
|---|---|---|
| 返回注解 `-> Model` 或 `-> Model \| None` | 是 | 是 |
| `output_schema={...}` | 是 | 否，`strict_output` 对它不起作用 |

其他注解（比如 `list[Model]`）不算声明。两种都写了，以 `output_schema` 为准。

检查时会用返回的数据构造一次模型。数据取自 `Ok(...)` 里的值、直接返回的值，或者 `finish()` 的 `data`。直接返回模型实例时不再检查，`Err` 也不检查。

- 默认情况下，结果不符合契约时，只在插件日志里写一条警告，调用方拿到的结果不变。警告里只有字段名和错误类型，没有具体的值。同样的问题一分钟最多记一次。
- 设置 `strict_output=True` 后，不符合时调用失败，错误码是 `PLUGIN_OUTPUT_SCHEMA_VIOLATION`。其他插件可以从 `result.error.code` 读到错误码，从 `result.error.details["issues"]` 读到有问题的字段。运行记录里也有同样的错误码和详情。你的代码已经做过的事不会撤销。

请返回模型实例本身，不要返回由它转成的 dict。别名、`exclude=True` 和自定义序列化器都可能改变转出来的 dict，让它不再符合模型。

这个返回注解同时也决定 AI 读到什么，见[控制 AI 看到什么](#controlling-what-the-ai-sees)。`register_dynamic_entry()` 也接受 `output_schema`，只公布，不检查。写在 `[[plugin.entries]]` 下面的 `output_schema` 和 `strict_output` 会被忽略。

## Agent 怎么调用入口 {#how-the-agent-calls-an-entry}

只有角色把任务交给 Agent 时，它才会去找入口。它并不会读每一条消息。

### 入口是怎么选出来的 {#how-an-entry-is-picked}

1. 所有插件、入口和参数列在一起，如果超过 3,000 token，就先筛一遍插件。留下来的是：`keywords` 匹配上的插件、文本最相近的十个，以及一个小模型根据 `short_description` 挑出来的。
2. 再由一个模型选出一个 `plugin_id` 和 `entry_id`，并填好参数。如果它写了不存在的 id，就不会直接调用任何入口。
3. 没有合适的入口，或者任务要分好几步，就交给使魔（N.E.K.O 里专门干活的 Agent）。使魔独立干活，可以把入口当工具来调用。

| | 直接调用（第 2 步） | 使魔（第 3 步） |
|---|---|---|
| 能看到插件的 | id 和 `description` | 名字 |
| 能看到入口的 | id 和 `description` | 名字和 `description`，合起来最多 200 token |
| 能看到参数的 | 前 8 个参数：名字、类型、`enum` 的前 12 个值，描述最多 80 token。还有哪些是必填的 | 完整的 `input_schema` |

所以你要做的是：

- 在 `description` 里写清楚入口做什么、什么时候用，措辞贴近用户平时的说法。
- 每个参数都写一句简短的描述，重要的放前面。
- 在 `plugin.toml` 里写好 `description`、`short_description` 和 `keywords`。见[它们怎么用](./plugin-toml#how-description-short-description-and-keywords-are-used)。

### Agent 能看到哪些入口 {#which-entries-the-agent-can-see}

Agent 会跳过这些：

- 已经停止的插件（[待命](./runtime-model#start-on-demand)中的插件算可用）
- 全部插件：喵能力关着，或者在喵能力里关掉了插件功能时
- `plugin.toml` 里写了 `passive = true` 的插件
- `metadata` 里 `agent_hidden` 为 `True`，或者 `agent_auto`、`agent_exposed`、`llm_exposed` 为 `False` 的入口
- 直接调用时，还会跳过插件工坊里开着**开发中**的项目。使魔仍然能调用它们。如果插件属于某个使魔项目，就只有那个项目里的使魔能调用

```python
@plugin_entry(
    id="internal_sync",
    name="同步",
    description="刷新缓存",
    metadata={"agent_hidden": True},
)
async def internal_sync(self, **_):
    return Ok({"synced": True})
```

隐藏的入口仍然可以从插件管理器、面板和其他插件调用。

用户还可以在喵能力里设置**插件入口**这项权限：

- 默认允许调用。
- 设成询问后，Agent 的调用会等用户回答了再继续。
- 设成**禁止**后，Agent 完全不使用插件入口。

### 入口会收到什么 {#what-your-entry-receives}

除了参数，调用还可能带上一个叫 `_ctx` 的 dict。想要它就在方法里声明这个参数，没声明就会被丢掉。

```python
@plugin_entry(id="whoami", name="我是谁", description="说出当前角色的名字")
async def whoami(self, _ctx: dict | None = None):
    return Ok({"character": (_ctx or {}).get("lanlan_name")})
```

| 键 | 值 | 哪些调用会带上 |
|---|---|---|
| `channel` | `"run"`（Agent、触发按钮或聊天工具栏）、`"ui"`（你的面板）、`"chat_card"`（卡片上的按钮）或 `"plugin_to_plugin"`（其他插件） | 所有调用 |
| `run_id` | 这次调用的 id | 所有调用，其他插件发起的除外 |
| `lanlan_name` | 这次调用属于哪个角色 | Agent 或卡片 |
| `conversation_id` | 对话的 id，有对话时才有 | Agent |
| `entry_timeout` | 入口的 `timeout`，单位是秒。`None` 表示入口没有设置，运行到 300 秒会结束 | Agent |
| `latest_user_request` | 用户的原话。绝对不要写进日志 | Agent |

卡片上的按钮还会多带[几个键](./chat-cards#what-the-button-entry-receives)。

- 每个键都用 `.get()` 读。大多数键并不是每次调用都有。
- 其他插件可以往 `_ctx` 里放自己的键。把它当作参考，不能用它证明是谁在调用。
- 推送消息时，把 `lanlan_name` 传给 `target_lanlan`。见[谁会收到](./push-message#who-receives-it)。

### 结果会怎么处理 {#what-happens-to-the-result}

| | 直接调用 | 使魔调用 |
|---|---|---|
| 谁来读 | 角色，由她告诉用户 | 使魔。整个任务办完，用户才会知道 |
| 设置了 `llm_result_fields` | 只有列出的字段 | 只有列出的字段 |
| 没设置 | `data["reply"]` 是非空字符串就用它，否则用最后一次 [`run_update(message=...)`](./sdk-reference#run-update) 的消息，再没有就是「done」 | 同样的文本，后面再接上 JSON 格式的 `data`。最多 4,000 token |
| `finish()` 的 `delivery`、`result_kind` 和 `expires_in_s` | 生效 | 忽略 |

`data` 里有些键有固定含义，调用成功时也一样。不要拿它们做别的用途。

| `data` 里的键 | 直接调用 | 使魔调用 |
|---|---|---|
| `status: "error"` | 任务失败 | 这次调用失败 |
| `needs_confirmation: true`，或 `status: "confirm_required"` | 任务停下来。她照常读到结果，可以去问用户 | 用这段文本去问用户，再把回答交给使魔 |
| `action: "clarify"`，或 `status: "clarify"` / `"blocked"` | 任务停下来。她照常读到结果，可以去问用户 | 告诉使魔什么都没有执行 |
| `observation_only: true` | 上面三行都不再生效 | 上面三行都不再生效 |
| `deferred: true` | 任务一直不结束，一小时后按失败处理 | 告诉使魔结果晚点才来 |

不要返回 `deferred: true`，SDK 里没有办法把这样的任务标记为完成。请先返回一个普通的结果，比如「已经开始」，办完了再用 [`push_message`](./push-message) 把结果发出去。

### 使魔调用时 {#when-a-familiar-calls-it}

每只使魔在自己的会话里干活。用户在**事务所**窗口里能看着它干，也能跟它说话（喵能力首页 > **打开事务所**）。

- **不是每一种使魔都能用插件。** 内置的和 DSH 的能用。跑在别家 agent 上的使魔，比如 Codex、Claude Code，拿不到插件，也不知道有哪些插件。
- **你的入口不是一个单独的工具。** 使魔只有一个调用插件的工具，在里面写上你入口的名字：`plugin__<插件 id>__<入口 id>`。这样拼出来不能直接当工具名的（id 里有别的字符、有 `__`，或者太长），会改动一下，末尾带一小段哈希，以搜索返回的名字为准。它靠搜索或者清单找到这个名字，所以入口的 `name` 和 `description` 决定找不找得到。
- **用户看到的是一步**，写的就是这个名字，所以 id 要起得让人看得懂。点开这一步能看到参数和结果，各最多 4000 个字符。更长的可以看全文，除非它特别大（超过 4 MB），或者这个会话存下的已经很多。
- **参数和结果会留在会话里。** 别把密码、令牌、密钥放进去。
- **要用户确认的结果**（`needs_confirmation: true`）会变成会话里的一张问话卡。使魔不能替用户回答。
- **面板、聊天卡片和表单不会出现在那里。** 要用户给的东西，做成入口的参数，或者让他事先在你的面板里设好。

### 停止任务 {#stopping}

用户停止任务时，这个任务正在运行的入口调用都会取消。处理办法和[超时](./runtime-model#timeouts)时一样：在 `finally` 里收尾，让 `asyncio.CancelledError` 照常抛出去。
