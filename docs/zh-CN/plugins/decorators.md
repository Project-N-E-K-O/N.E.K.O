# 装饰器

装饰器告诉 N.E.K.O，什么时候运行你插件里的某个方法。这一页讲启动时、停止时、设置变化时运行的代码，还有定时运行的代码。所有装饰器都来自 `plugin.sdk.plugin`。下面的例子从 `config.example.toml` 的 `[tea]` 表里读取 `brew_minutes` 这项[设置](./storage#settings)。

```python
from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin, timer_interval


@neko_plugin
class TeaPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.brew_minutes = 3
        self.cups = 0

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        self.brew_minutes = await self.config.get_int("tea.brew_minutes", 3)

    @lifecycle(id="config_change")
    async def on_config_change(self, old_config, new_config, mode, **_):
        self.brew_minutes = new_config.get("tea", {}).get("brew_minutes", 3)

    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        self.logger.info("停止了，一共泡了 %d 杯", self.cups)

    @timer_interval(id="report", seconds=300)
    async def report(self, **_):
        self.report_status({"status": "ready", "cups": self.cups})
```

| 装饰器 | 用来做什么 | 详见 |
|---|---|---|
| `@neko_plugin` | 标记插件类。必须有，写法见上 | 本页 |
| `@plugin_entry` | 用户、Agent 或其他插件可以调用的功能 | [入口](./entries) |
| `@llm_tool` | 角色聊天时调用的工具 | [角色能调用的工具](./tool-calling) |
| `@ui.context`、`@ui.action` | 面板的数据和按钮 | [Hosted UI](./hosted-ui) |
| `@lifecycle` | 启动、停止、设置变化、冻结 | [下文](#lifecycle) |
| `@timer_interval` | 每隔几秒或几分钟做一件事 | [下文](#timer-interval) |
| `@custom_event` | 只有其他插件能发起的调用 | [下文](#custom-event) |
| `@quick_action` | 聊天工具栏里的按钮 | [下文](#quick-action) |

`@plugin_entry`、`@lifecycle`、`@timer_interval` 和 `@custom_event` 都要遵守两条规则：

- 方法名不能以 `_` 开头。这样的方法会被忽略，而且没有任何提示。
- 同一种装饰器里，每个 `id` 只能用一次。两个方法用了同一个 `id`，就只有一个会运行，同样没有提示。

有些装饰器写了不报错，却什么都不做。见[写了也不会运行的](#accepted-but-never-run)。

## @lifecycle {#lifecycle}

| `id` | 什么时候运行 | 必须写成 | 抛出异常时 |
|---|---|---|---|
| `startup` | 每次启动时，在 `__init__` 之后，在所有入口和定时器之前 | `async def` | 插件照样运行，但会标成启动异常；也可以[改成别的处理方式](./runtime-model#start) |
| `shutdown` | 每次停止时：停止、重载、冻结、N.E.K.O 关闭。崩溃之后别指望它会运行 | `async def` 或 `def` | 写进日志 |
| `config_change` | 新设置发给正在运行的插件时 | `async def` 或 `def` | 用户会看到错误 |
| `can_freeze` | 冻结插件之前 | `async def` 或 `def`。普通的 `def` 在线程里运行 | 插件不会冻结 |
| `freeze` | 马上要冻结时 | `async def` | 插件不会冻结 |
| `unfreeze` | 在 `startup` 之后，前提是恢复了保存的状态 | `async def` | 写进日志 |

- 该写 `async def` 的地方写成普通的 `def`，就根本不会运行。日志里会写 `Lifecycle handler 'startup' must be 'async def'`。
- 只有 `can_freeze` 的返回值有用。在 `startup` 里返回 `Err(...)` 不算报告失败，要抛出异常才行。
- `startup` 约有 10 秒，`shutdown` 约有 1.5 秒。见[超时](./runtime-model#timeouts)。
- `startup`、你的入口和 `shutdown` 可能运行在不同的事件循环上。不要在一处打开 HTTP 会话，又拿到另一处去用。见[事件循环](./runtime-model#event-loops-and-blocking-calls)。

### 设置变化时 {#when-settings-change}

用户保存了某个正在运行的插件的设置，再点**热更新**，就会运行 `config_change`。只保存不会触发它。没有这个钩子，`self.config` 也能拿到新值，但用户还是会被要求重载插件。

| 参数 | 值 |
|---|---|
| `old_config`、`new_config` | 变化之前和之后的全部设置，都是 dict |
| `mode` | 点了**热更新**之后是 `"sync"`。调用 HTTP API 的程序还可以发 `"temporary"`（只管到插件停止）或 `"permanent"`（同时保存） |

- 这时 `self.config` 返回的已经是新值。
- 在 `"temporary"` 模式下，如果钩子抛出异常，会恢复成旧值。
- 它没运行完，新的调用就得等着，所以别让它跑太久。
- 插件自己改[设置](./storage#settings)时不会触发它。`self.config.update(...)` 之后，要自己更新属性。

### 冻结和唤醒 {#sleep-and-wake-up}

只有插件设成了[按需启动](./runtime-model#start-on-demand)，并且设了 `idle_freeze_seconds`，才会调用 `can_freeze` 和 `freeze`。`unfreeze` 不一样：任何一次启动，只要恢复了保存的状态，就会运行它。

没有 `can_freeze`，插件随时都可能被冻结。如果你的插件在两次调用之间也有事要做，就加上它：

```python
@lifecycle(id="can_freeze")
async def can_freeze(self, **_):
    if self._jobs:
        return {"allow": False, "reason": "正在生成报告"}
    if self._next_reminder is not None:
        return {"allow": True, "wake_at": self._next_reminder.isoformat()}
    return True
```

| 返回 | 含义 |
|---|---|
| `True`，或者什么都不返回 | 可以冻结 |
| `False` | 现在不行 |
| `{"allow": True or False, "reason": "...", "wake_at": "..."}` | 同上，还能附上原因（最多 240 个字符）。`allow: True` 时，`wake_at` 会让插件到那个时间重新启动，最多晚 10 秒左右 |
| 其他任何值、抛出异常，或者 5 秒内没有回答 | 现在不行 |

- 每次冻结之前会问它两遍。回答「现在不行」之后，大约每 10 秒会再问一次。回答要快，也不要顺手改动什么。
- `wake_at` 是 ISO 8601 格式的时间。不带时区就当作 UTC，所以要用带时区的 `datetime`。读不懂的值会被忽略。
- N.E.K.O 一关闭，`wake_at` 就作废了。如果插件是用户停掉的，它也不起作用。

要更新 [`__freezable__`](./storage#state-kept-across-a-freeze) 里列出的属性，`freeze` 是最后的机会。连保存在内，一共约有 1.5 秒。`shutdown` 在它之后运行，在那里做的改动不会保存。

下次启动时，这些属性在 `startup` 运行之前就已经恢复好了。不要在 `startup` 里重置它们。

## @timer_interval {#timer-interval}

插件运行期间，每隔一段时间就运行一次这个方法。

```python
@timer_interval(id="check_news", seconds=900)
async def check_news(self, **_):
    if not self._started:
        self._started = True  # 跳过刚启动时的那一次
        return
    await self._fetch_news()
```

`self._started` 在 `__init__` 里设为 `False`。

| 参数 | 默认值 | 含义 |
|---|---|---|
| `id` | 必填 | 日志里显示的名字 |
| `seconds` | 必填 | 两次运行之间的间隔，是大于 0 的整数。直接写数字：`neko-plugin check` 不接受变量 |
| `auto_start` | `True` | 设成 `False` 就永远不会运行，之后也没有办法启动它 |
| `permissions` | `None` | 见[收窄某个入口或工具](./permissions#narrow-one-entry-or-tool) |
| `name`、`description`、`metadata` | | 只是存下来，没有别的作用 |

- 方法必须是 `async def`。它不会收到参数，返回值也会被忽略。
- `startup` 一结束，就运行第一次。
- 间隔从一次运行结束时算起。同一个定时器的两次运行绝不会重叠。
- 某次运行抛出异常，错误会写进日志，下一次照常运行。
- 运行没有时限。给你的网络调用设一个。
- 定时器可能和入口同时运行，记得[保护共用的数据](./runtime-model#protect-data-you-share)。
- 插件冻结时，定时器不运行。

## @custom_event {#custom-event}

这样的方法可以由其他插件调用，但不会列在插件管理器里，也不会提供给 Agent。如果你不需要这一点，就用 [`@plugin_entry`](./entries)，它更容易测试。

```python
@custom_event(event_type="sync", id="refresh")
async def refresh(self, source: str = "", **_):
    return Ok({"refreshed": True})
```

其他插件这样调用它：

```python
result = await self.plugins.call_event("my_plugin:sync:refresh", {"source": "diary"})
```

- 方法必须是 `async def`。参数按名字传入，不做检查。遇到不认识的参数会抛出 `TypeError`，所以要留着 `**_`。
- 调用方会得到 `Ok` 或 `Err`，和 [`call_entry`](./sdk-reference#call-another-plugin) 一样。不传 `timeout=` 的话，它等 10 秒。
- `event_type` 可以随便起，但不能用 `plugin_entry`、`lifecycle`、`message` 和 `timer`。
- 同时写上 `auto_start=True` 和 `trigger_method="auto"`，这个方法会在 `startup` 之后运行一次，不带参数。`trigger_method` 没有别的作用。
- `@on_event(event_type=..., id=...)` 是这个装饰器的通用写法。用它时，只写 `auto_start=True` 就够了，同样会运行那一次。
- 有自定义事件的插件不能[按需启动](./runtime-model#start-on-demand)。

## @quick_action {#quick-action}

把入口变成聊天工具栏里的一个按钮。用户把插件放到工具栏上，点一下，就能看到它的快捷动作。

```python
@plugin_entry(id="roll", name="掷骰子", description="掷一个骰子。", llm_result_fields=["summary"])
@quick_action(icon="play", priority=10)
async def roll(self, **_):
    return Ok({"summary": f"你掷出了 {random.randint(1, 6)} 点。"})
```

- 写在 `@plugin_entry` 下面。
- 只显示没有必填参数的入口。
- 按钮上的文字是入口的 `name`。`priority` 越大，排得越靠前。
- `icon` 可以是 `bolt`、`star`、`puzzle`、`sliders`、`gear`、`search`、`external`、`link`、`music`、`palette`、`play`、`watch`、`export`、`translate`、`choices`、`screenshot`、`image-add`、`props`。写成别的，包括 emoji，都显示 `bolt`。
- 点击之后，用户会看到结果里 `summary`、`message`、`text`、`title` 或 `result` 的文字，最多 400 个字符。过了 20 秒还没有结果，就显示「已在后台执行」，之后的结果不会再显示在那里。
- `@plugin_entry(quick_action=True)` 效果一样，只是不能设图标和优先级。
- 它不影响 Agent 什么时候使用这个入口。

想决定点击工具栏上的插件时发生什么，见 [`[plugin.toolbar]`](./plugin-toml#plugin-toolbar)。

## 写了也不会运行的 {#accepted-but-never-run}

下面这些写法，N.E.K.O 不会报错，但它们什么都不做。不要用。

| 代码 | 改用 |
|---|---|
| `@message(...)` | 监听[对话](./sdk-reference#conversations)。其他插件也没法调用这个方法 |
| `@before_entry`、`@after_entry`、`@around_entry`、`@replace_entry`、`@hook` | 把代码写进入口，或者写进入口调用的方法 |
| `@lifecycle(id="reload")` | `shutdown` 和 `startup`。重载时这两个都会运行 |
| `@plugin_entry` 里的 `auto_start=True` | `@lifecycle(id="startup")`。入口本身能用，但绝不会自己运行 |
| `@timer_interval(auto_start=False)` | 去掉 `auto_start` |

旧的入口钩子要删掉。它们从不运行，但[收窄权限](./permissions#narrow-one-entry-or-tool)时仍然会算上它们。

## 简写：`plugin.*` {#short-form-plugin}

`from plugin.sdk.plugin import plugin` 提供同样的装饰器，只是名字更短：`@plugin.entry`、`@plugin.lifecycle`、`@plugin.timer`、`@plugin.custom_event` 和 `@plugin.event`。参数都一样。
