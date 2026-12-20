# PluginRouter：把大插件拆成多个文件

`PluginRouter` 把插件的一部分入口放进单独的文件。主文件越写越长时就用它，比如入口有五个或更多。只有一到三个入口的话，全部写在主类里就好。

router 只是整理代码的一种办法。它的入口还是属于同一个插件，进程、设置和权限都一样。用户看到的是一个插件，所有入口都在里面。

## 写一个 router {#write-a-router}

```text
plugin/plugins/toolbox/
├── __init__.py          ← 主插件，挂载各个 router
├── plugin.toml
└── routers/
    ├── __init__.py      ← 空文件
    ├── convert.py
    └── countdown.py
```

```python
# routers/countdown.py
from datetime import date
from typing import Annotated

from plugin.sdk.plugin import Err, Ok, PluginRouter, SdkError, plugin_entry


class CountdownRouter(PluginRouter):
    def __init__(self):
        super().__init__(name="countdown")

    @plugin_entry(
        id="days_until",
        name="还有几天",
        description="算一算离某个日期还有多少天",
        llm_result_fields=["summary"],
    )
    async def days_until(self, target_date: Annotated[str, "日期，比如 2027-01-31"], **_):
        try:
            days = (date.fromisoformat(target_date) - date.today()).days
        except ValueError:
            return Err(SdkError("日期要写成 2027-01-31 这样"))
        return Ok({"summary": f"离 {target_date} 还有 {days} 天", "days": days})
```

```python
# routers/convert.py
from plugin.sdk.plugin import Ok, PluginRouter, plugin_entry


class ConvertRouter(PluginRouter):
    def __init__(self):
        super().__init__(name="convert")

    @plugin_entry(
        id="km_to_miles",
        name="公里换算英里",
        description="把距离从公里换算成英里",
        llm_result_fields=["summary"],
    )
    async def km_to_miles(self, km: float, **_):
        return Ok({"summary": f"{km} 公里是 {km * 0.621371:.2f} 英里"})
```

```python
# __init__.py
from plugin.sdk.plugin import NekoPluginBase, neko_plugin

from .routers.convert import ConvertRouter
from .routers.countdown import CountdownRouter


@neko_plugin
class ToolboxPlugin(NekoPluginBase):
    __routers__ = [CountdownRouter, ConvertRouter]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router_cls in self.__routers__:
            self.include_router(router_cls())
```

**两步缺一不可。** `__init__` 里的 `include_router()` 让入口能运行，`__routers__` 让 N.E.K.O 把它们列出来。

| 忘了写 | 会怎样 |
|---|---|
| `include_router()` | 入口会列出来，但每次调用都失败，报「not found」 |
| `__routers__` | 入口能运行，但用户和 Agent 看不到。面板动作可能找不到它们。它们也不能当 [`ctx.reply_tail`](./reply-tail) 的目标入口。超过 30 秒的 `timeout` 不起作用 |

`plugin.toml` 里的 `[plugin].entry` 必须指向主类，绝不能指向 router。`include_router()` 会在绑定 router 后同步调用 `on_mount()`，`exclude_router()` 会在解绑前同步调用 `on_unmount()`；这两个回调必须保持同步（`async def` 回调不会被 await，且会发出警告）。`on_unmount()` 只在显式调用 `exclude_router()` 时触发，插件停止或重载时不会自动调用；需要随插件生命周期释放的资源请放在 `@lifecycle(id="shutdown")` 中，不要按成对回调假设在 `on_mount()` 中申请未回收资源。即使 `on_unmount()` 抛出异常，本次注册仍会被移除；只要该 router 在当前插件中不再有其他挂载引用且仍绑定到当前插件，就会完成解绑；异常会继续向 `exclude_router()` 的调用方传播。

## 哪些装饰器在 router 里有效 {#what-works-in-a-router}

| 装饰器 | 在 router 里 |
|---|---|
| `@plugin_entry`、`@quick_action`、`@ui.action` | 有效 |
| `@timer_interval`、`@custom_event`、`@on_event` | 在 `__init__` 里挂载 router 时有效 |
| `@lifecycle` | 主类没有同 id 的钩子时才会运行。如果两个 router 都有，只运行最后挂载的那个。生命周期钩子还是写在主类上 |
| `@llm_tool`、`@ui.context` | 会被忽略，而且没有警告。写在主类上。见[角色能调用的工具](./tool-calling)和 [`@ui.context`](./hosted-ui#ui-context) |

主类可以调用 router 的方法：`await self.get_router("countdown").days_until("2027-01-31")`。这里的名字就是传给 `super().__init__(name=...)` 的那个，没传就是类名。找不到这个 router 时，`get_router()` 返回 `None`。`self.list_routers()` 返回所有名字。

router 可以用类属性 `permissions = [...]`，一次收窄自己所有入口的权限。见[收窄某个入口或工具](./permissions#narrow-one-entry-or-tool)。

## router 里能用到什么 {#what-a-router-can-use}

| 在 router 里 | 是什么 |
|---|---|
| `self.config`、`self.store`、`self.db` | 插件的[设置和数据](./storage) |
| `self.logger` | 插件的日志 |
| `self.plugins` | [调用其他插件](./sdk-reference#call-another-plugin) |
| `self.ctx` | `finish()`、`push_message()`、`run_update()`、`models`、`permissions`，以及上下文里的其他内容 |
| `self.plugin_id` | 插件的 id |
| `self.report_status(...)` | 设置插件的状态 |
| `self.main_plugin` | 主插件实例，其余的都在它上面：你自己的方法、`i18n`、`data_path()`、`register_dynamic_entry()` |

router 自己没有 `self.finish()` 和 `self.push_message()`，这样写会抛出 `AttributeError`。请写 `return await self.ctx.finish(...)` 和 `self.ctx.push_message(...)`。

这些都要等 `include_router()` 之后才能用。在 router 自己的 `__init__` 里，`self.config`、`self.ctx` 等等都还是 `None`，而 `self.main_plugin` 会抛出异常。

几个 router 都要用的代码，写在主类上，通过 `self.main_plugin` 调用。不带状态的函数可以放进单独的模块，在 router 里用 `from .._api import fetch` 导入。

## 入口 id 不能重复 {#entry-ids-must-be-unique}

- 同一个 router 里出现两个相同的 id，哪怕一个是入口、一个是定时器：插件的所有 router 都会失效，`register_dynamic_entry()` 也会失败。日志里会写「Failed to collect entries」。
- 主类和 router 里有相同的 id：主类的生效，没有警告。
- 两个 router 里有相同的 id：最后挂载的那个生效，没有警告。

如果两个 `@plugin_entry` 方法的 id 相同，`neko-plugin check` 会给出警告。

## 带前缀的 router {#prefixed-routers}

`self.include_router(CountdownRouter(), prefix="time_")` 会给这个 router 里的每个 id 加上前缀，`days_until` 就变成了 `time_days_until`。

::: warning 列在 `__routers__` 里的类，不要用 `prefix`
N.E.K.O 从类上读取 id，看不到前缀。它会列出调不通的 `days_until`，却不知道有 `time_days_until`。请把前缀直接写进入口 id：`id="time_days_until"`。
:::

只有想把同一个 router 类用两次时，才需要前缀。这时先创建好实例，然后列出和挂载的都是这几个实例：

```python
work = CountdownRouter()
work.set_prefix("work_")
home = CountdownRouter()
home.set_prefix("home_")


@neko_plugin
class ToolboxPlugin(NekoPluginBase):
    __routers__ = [work, home]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router in self.__routers__:
            self.include_router(router)
```

## 运行时增减入口 {#add-or-remove-entries-while-running}

- **增加**：调用 `self.main_plugin.register_dynamic_entry(...)`。见[动态入口](./entries#dynamic-entries-register-at-runtime)。`await self.add_entry(...)` 加的入口也能调用，但谁也不会在列表里看到它。
- **关掉**：如果设置里关了这个功能，就让入口返回 `Err`。也可以用动态入口，再调用 `disable_entry()`。
- 不要把主类上的 `self.exclude_router(router)` 当开关用。调用这个 router 的入口会马上开始失败，但入口还列在那里，已经在跑的定时器也会继续跑。

## 一个真实的例子 {#a-real-example}

内置的[生活助手](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/lifekit)插件有 12 个 router，每个功能一个，共用的辅助函数放在 `_api.py`、`_geo.py` 和 `_chat.py` 里。
