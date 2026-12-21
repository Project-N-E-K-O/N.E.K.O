# 示例

五个完整的小插件，每个做一件常见的事。挑一个和你的需求最接近的，复制过去再改。

## 怎么运行示例 {#how-to-run-an-example}

1. 用示例里给出的 id 新建一个插件，这里以 `water_reminder` 为例。用源码的话，运行 `uv run neko-plugin init water_reminder`。用安装版的话，打开**开发者中心** > **插件工坊** > **新建插件**。
2. 把 `__init__.py` 的内容换成示例的 Python 代码。
3. 把标着 `# plugin.toml` 的表加到 `plugin.toml` 末尾，文件里其他内容保持不变。
4. 启动插件试一试。用源码的话，先运行 `uv run neko-plugin check water_reminder`，把 id 换成你的插件的。

如果你用了别的 id，类名也要跟着改，和 `plugin.toml` 里的 `entry` 保持一致。第一次接触这些？先看[快速开始](./quick-start)。

## 让她开口提醒 {#a-reminder-she-speaks}

id：`water_reminder`。定时器每小时运行一次，请角色说句话。

```python
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, timer_interval


@neko_plugin
class WaterReminderPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._first_run = True

    @timer_interval(id="drink_water", seconds=3600)
    async def drink_water(self, **_):
        if self._first_run:  # 定时器在插件刚启动时也会运行一次
            self._first_run = False
            return
        result = self.push_message(
            parts=[{"type": "text", "text": "一个小时过去了，提醒 {MASTER_NAME} 喝点水。"}],
            metadata={"speech_only": True},
        )
        if not result["submitted"]:
            self.logger.warning("提醒没有发出去：%s", result.get("reason"))
```

```toml
# plugin.toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "每小时提醒你喝水" }
```

- 插件运行着才会有提醒。把 `config.example.toml` 里的 `auto_start = false` 改成 `true`，表示建议插件随 N.E.K.O 一起启动，最后由用户决定。插件工坊里的项目永远不会自己启动。
- 这段文字是给她的便条，不是固定台词，她会用自己的话说出来。N.E.K.O 会把 `{MASTER_NAME}` 换成用户的名字。
- 加了 `speech_only`，她这次回应时就不会使用工具，只说话。
- `seconds` 必须直接写数字。写成变量的话，`neko-plugin check` 不会通过。
- 定时器不知道当前是哪个角色，所以示例没有设置 `target_lanlan`。这时消息会发给当前开着页面的那个角色。见[谁会收到](./push-message#who-receives-it)。
- `submitted` 只说明消息已经离开插件，不代表她已经说了。

延伸阅读：[消息推送](./push-message)、[定时器](./decorators#timer-interval)、[写给角色看的文字](./character-dialogue)。

## 她在聊天时能调用的工具 {#a-tool-she-can-call-in-chat}

id：`pick_one`。用户说「喝茶还是喝咖啡，我选不出来」，她就让工具来选。

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class PickOnePlugin(NekoPluginBase):
    @llm_tool(
        name="pick_one",
        description="从几个选项里随机选一个。用户拿不定主意，想让你随便帮忙选一个时使用。",
        parameters={
            "type": "object",
            "properties": {
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可以选的选项，至少两个",
                },
            },
            "required": ["options"],
        },
    )
    async def pick_one(self, options: list[str] | None = None, **_):
        if not isinstance(options, list) or len(options) < 2:
            return {"output": {"reason": "至少要给两个选项"}, "is_error": True, "error": "too_few_options"}
        return {"choice": random.choice(options)}
```

不需要再加别的表。插件运行期间，这个工具就一直在。

- `parameters` 要自己写。它和 `@plugin_entry` 不同，不会根据签名生成。
- 方法运行之前没有人检查参数，所以示例给 `options` 设了默认值，还检查了一遍。
- 每次请求都会把所有聊天工具一起发给模型，所以工具要少加。其他功能都用[入口](./entries)。
- 如果插件是插件工坊里的项目，而且开着**开发中**，她就看不到它的工具。

延伸阅读：[角色能调用的工具](./tool-calling)。

## 从网上取数据 {#fetch-something-from-the-web}

id：`outdoor_temperature`。一个向公共天气服务查询气温的入口。

```python
import httpx
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry
from pydantic import BaseModel, Field


class Place(BaseModel):
    latitude: float = Field(ge=-90, le=90, description="纬度，比如 35.68")
    longitude: float = Field(ge=-180, le=180, description="经度，比如 139.69")


@neko_plugin
class OutdoorTemperaturePlugin(NekoPluginBase):
    @plugin_entry(
        id="current_temperature",
        name="当前气温",
        description="查询某个地点现在的室外气温",
        llm_result_fields=["summary"],
    )
    async def current_temperature(self, place: Place):
        query = {"latitude": place.latitude, "longitude": place.longitude, "current": "temperature_2m"}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get("https://api.open-meteo.com/v1/forecast", params=query)
                response.raise_for_status()
                degrees = response.json()["current"]["temperature_2m"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            self.logger.warning("天气请求失败：%s", type(exc).__name__)
            return Err(SdkError("天气服务没有回应，请稍后再试。"))
        return Ok({"summary": f"那里现在 {degrees} °C。", "degrees_c": degrees})
```

```toml
# plugin.toml
[permissions.require]
"system.network:connect" = { reason = "向 Open-Meteo 查询气温", hosts = ["api.open-meteo.com"] }
```

`httpx` 是第三方库。在插件的 `pyproject.toml` 里，把 `dependencies = []` 改成：

```toml
dependencies = ["httpx==0.28.1"]
```

然后运行 `uv run neko-plugin sync outdoor_temperature --clean`。用安装版的话，就在项目的**依赖**标签页里添加这个包。做完以后重载插件。

- 一定要设置超时，而且要比入口自己的超时短。不设的话，服务器没有回应时，用户可能要等 300 秒。
- 使用异步库，并且在入口里面创建客户端。见[事件循环和阻塞调用](./runtime-model#event-loops-and-blocking-calls)。
- `Err` 的消息要简短，不要把原始响应放进去。

延伸阅读：[权限](./permissions)、[在插件里使用 Python 包](./project-python-packages)。

## 重启后还在的笔记 {#notes-that-survive-a-restart}

id：`notes`。三个入口，把文本存在插件的键值存储里。

```python
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class NotesPlugin(NekoPluginBase):
    @plugin_entry(
        id="save_note",
        name="保存笔记",
        description="按标题保存一条笔记。标题相同的旧笔记会被替换",
        llm_result_fields=["summary"],
    )
    async def save_note(self, title: str, text: str, **_):
        saved = await self.store.set(f"note:{title}", text)
        if isinstance(saved, Err):
            return saved
        return Ok({"summary": f"笔记「{title}」已保存。"})

    @plugin_entry(
        id="read_note",
        name="读笔记",
        description="按标题读取一条笔记",
        llm_result_fields=["text"],
    )
    async def read_note(self, title: str, **_):
        stored = await self.store.get(f"note:{title}")
        if isinstance(stored, Err):
            return stored
        if stored.value is None:
            return Err(SdkError("没有这个标题的笔记。"))
        return Ok({"text": stored.value})

    @plugin_entry(
        id="list_notes",
        name="列出笔记",
        description="列出所有已保存笔记的标题",
        llm_result_fields=["summary"],
    )
    async def list_notes(self, **_):
        keys = await self.store.keys("note:")
        if isinstance(keys, Err):
            return keys
        titles = [key.removeprefix("note:") for key in keys.value]
        return Ok({"summary": "、".join(titles) or "还没有笔记。", "titles": titles})
```

```toml
# plugin.toml
[plugin.store]
enabled = true
```

- 没有 `[plugin.store]` 时什么都不会保存，也不报错：`set()` 什么都不做，`get()` 返回 `None`。
- 键值存储的方法返回 `Ok` 或 `Err`，照示例那样检查。
- AI 只能读到列表的长度，所以 `list_notes` 把标题拼成了一个字符串。见[控制 AI 看到什么](./entries#controlling-what-the-ai-sees)。

延伸阅读：[设置、数据与文件](./storage)。

## 调用 AI 模型 {#ask-an-ai-model}

id：`summarizer`。这个入口使用用户在 N.E.K.O 里配置好的模型，插件里既没有密钥，也没有地址。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class SummarizerPlugin(NekoPluginBase):
    @plugin_entry(
        id="summarize",
        name="总结",
        description="用一两句话总结一段文本",
        llm_result_fields=["summary"],
        timeout=120,
    )
    async def summarize(self, text: str, **_):
        client = await self.ctx.models.get_client()
        response = await client.chat.completions.create(
            model="summary",  # plugin.toml 里的名字，不是模型的名字
            messages=[
                {"role": "system", "content": "用一两句话总结这段文本。"},
                {"role": "user", "content": text},
            ],
            max_completion_tokens=256,
        )
        return Ok({"summary": response.choices[0].message.content or ""})
```

```toml
# plugin.toml
[plugin.models.summary]
label = "总结文本"

[permissions.require]
"plugin_sdk.models:invoke" = { reason = "总结你给它的文本" }
```

- 插件还在开发时，要在插件详情页的**模型**里选一次模型。没选之前，调用会失败，错误码是 `model_usage_not_bound`。插件是安装来的话，N.E.K.O 会自动选一个。
- 入口设置了 `timeout`，这样模型没有回应时，用户不用等满默认的 300 秒。
- 请求失败时，客户端会抛出异常，入口也就带着这个错误失败。[调用模型](./models#call-the-model)里讲了怎么捕获它，再返回你自己写的消息。

延伸阅读：[调用 AI 模型](./models)。

## 其他起点 {#other-starting-points}

| 你想要 | 看这里 |
|---|---|
| 带按钮和表单的面板 | [Hosted UI](./hosted-ui) |
| 聊天里的卡片 | [聊天卡片](./chat-cards) |
| 运行时根据设置生成入口 | [动态入口](./entries#dynamic-entries-register-at-runtime) |
| 入口很多，拆成几个文件 | [PluginRouter](./router) |
| 调用另一个插件 | [调用其他插件](./sdk-reference#call-another-plugin) |

## 可以参考的真实插件 {#real-plugins-to-read}

| 插件 | 可以看什么 |
|---|---|
| [memo_reminder](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/memo_reminder) | 在指定时间提醒，重启后仍然有效；推送给正确的角色；推送没被接受时重试 |
| [web_search](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/web_search) | 带重试、备用方案和缓存的网络请求；设置表单；按需启动、空闲时冻结的插件 |
| [lifekit](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/lifekit) | 很多入口拆到多个 router；带使用说明的面板；八种语言的文本；聊天工具栏按钮；测试 |
| [mcp_adapter](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/mcp_adapter) | 对接外部协议的适配器；动态入口；带操作的面板；重启后仍保留的状态 |
| [model_api_example](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/docs/examples/model_api_example) | 用文本、图片调用模型，以及流式回答 |

前四个是 N.E.K.O 自带的插件，其中有些导入了内部模块，或者调用了私有方法，这部分不要照抄。你的插件只从 `plugin.sdk.plugin` 导入，适配器还可以从 `plugin.sdk.adapter` 导入。
