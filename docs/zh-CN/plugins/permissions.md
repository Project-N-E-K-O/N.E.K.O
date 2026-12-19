# 权限

在 `plugin.toml` 里写明插件会用到用户的哪些数据和电脑资源，以及为什么要用。用户会看到你写的理由，并逐项决定。如果你的插件要读记忆或对话、发消息、调用 AI 模型、联网、启动程序、读环境变量，或者读写自己目录以外的文件，就需要看这一页。

```toml
[permissions.require]
"system.network:connect" = { reason = "查询天气", hosts = ["api.example.com"] }

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "按你常住的城市给出天气预报" }
```

::: warning 目前，用户拒绝后会怎样
插件用了用户没有允许的权限，N.E.K.O 目前大多只是记录，还不会拦下。已经生效的拒绝只有一种：用户拒绝 `system.network:listen` 后，插件的[本地服务](./static-ui#local-http-service)就访问不到了。即便如此，也请[处理好每一种拒绝](#handle-a-refusal)：以后的版本可能开始拦截，不会等你先改插件。
:::

## 声明你用到的权限 {#declare-what-you-use}

每项权限都写进下面两张表中的一张：

- `[permissions.require]`：没有它，插件就没法用。
- `[permissions.ask]`：只有某个功能需要它，没有它其余功能照常。

每项权限占一行，可以写这些键：

| 键 | 必填 | 含义 |
|---|---|---|
| `reason` | 是 | 用户在这项权限旁边读到的那句话。写给用户看，不是写给开发者看 |
| `hosts` | 否 | 主机名列表，只用于 `system.network:connect`。会显示给用户，但不限制实际连接 |
| `background` | 否，默认 `false` | 只能写在 `ask` 下。用户没在使用插件时也会用到这项权限，就写 `true`：比如在定时器里、启动时、事件回调里、后台线程里 |
| `background_reason` | `background = true` 时必填 | 为什么需要在后台用 |

`require` 本来就包含后台使用，所以不写 `background`。声明有错误，比如缺了 `reason`，就等于没声明。

`system.env:read` 和 `system.network:listen` 一律写在 `require` 下。

`reason` 和 `background_reason` 可以按语言分别写。没写的语言会先找同一基础语言的文本，再找 `en`，最后用你写过的某一条：

```toml
[permissions.ask."plugin_sdk.main_agent.messages:push"]
reason = { en = "Remind you in the chat", zh-CN = "在对话里提醒你", ja = "会話の中でお知らせします" }
background = true
background_reason = { en = "Reminders are due while you do other things", zh-CN = "提醒到点时你可能在做别的事", ja = "お知らせの時刻に、別のことをしている場合があります" }
```

### 检查会比对什么 {#what-the-check-compares}

`neko-plugin check` 会读你的 Python 代码，和声明做比对：

| 它发现 | 结果 |
|---|---|
| 代码明确用到了没声明的权限，比如 `subprocess.run()` | 错误。补上声明，写明理由 |
| 同上，但 `plugin.toml` 里根本没有 `[permissions]` 表 | 警告。以后的版本会改成错误 |
| 代码可能用到了没声明的权限 | 警告。确实会用到就声明 |
| 声明了，但找不到对应的用法 | 警告；有文件读不了时是提示。你知道它用在哪里就没问题 |
| 它看不透的代码：`vendor/`、动态导入、名字是算出来的 `getattr`、`eval` 和 `exec`、`ctypes`、不是 Python 的文件 | 提示。这些代码用到了什么，由你手动声明 |
| 你自己创建的线程、执行器和事件循环 | 提示。在里面运行的代码算后台使用，`asyncio.to_thread` 不算 |

有两类常见用法，即使确定用到了，也只会给出「可能用到」的警告：

- 通过 `self` 调用的 SDK，比如 `self.push_message()` 和 `self.ctx.models.get_client()`
- 文件访问，因为路径可能就在你自己的目录里

检查没报问题，不代表没有遗漏。你打包进来的库，里面的代码也算插件自己的代码。

`[permissions]` 这张表是保留的，不要拿来放自己的设置。它和 [UI 面板](./hosted-ui)的 `permissions` 列表没有关系。

## 权限 id {#permission-ids}

插件管理器按风险给权限分组，风险最高的排在最前。

| id | 用户看到的名称 | 用到这些时声明 | 风险 |
|---|---|---|---|
| `plugin_sdk.main_agent.memory:read` | 读取记忆 | `MemoryClient`、`ctx.query_memory()`、`bus.memory` | 高 |
| `plugin_sdk.main_agent.conversations:read` | 读取对话 | `bus.conversations`、`bus.conversations_v2`、`ctx.reply_tail.subscribe()` | 高 |
| `plugin_sdk.main_agent.messages:push` | 向本体发送内容 | `push_message()`、聊天卡片和视图、`ctx.reply_tail.register()` | 中 |
| `plugin_sdk.models:invoke` | 调用 AI 模型（可能产生费用） | `ctx.models.get_client()` | 低 |
| `system.network:connect` | 联网 | 任何向外的连接，连到本机（`localhost`）也算 | 高 |
| `system.network:listen` | 开放本机网络端口 | `[plugin.service]`，或任何接受连接的服务器 | 低 |
| `system.fs:read` | 读取文件 | 读取自己目录以外的文件，包括其他插件的共享文件 | 中 |
| `system.fs:write` | 写入文件 | 创建、修改或删除自己目录以外的文件 | 高 |
| `system.process:spawn` | 启动程序 | `subprocess`、`os.startfile`、`webbrowser.open()`、`multiprocessing` | 高 |
| `system.env:read` | 读取环境变量 | `os.environ`、`os.getenv()`，以及启动会继承环境变量的程序 | 高 |
| `plugin_sdk.messenger.channel:bridge` | 桥接外部聊天通道 | 留给内置的信使猫，没有对应的插件 API | 高 |

自己的目录不需要权限：插件的代码目录、`self.data_path()`、`self.cache_path()`、`self.shared_path()`。设置、`self.store`、`self.db` 和日志也不需要。系统的临时目录（`tempfile`）不算你自己的，请改用 `self.cache_path()`。

## 用户会看到什么 {#what-the-user-sees}

N.E.K.O 会用和 `neko-plugin check` 相同的方式扫描每个已安装插件的代码，把扫描结果和你的声明放在一起给用户看。

**安装时**：不询问任何权限。

**启动前**：用户打开**用这个插件**，或者在**插件诊断**里点**启动**时，会弹出对话框，列出还没决定的权限。每一项都带着你写的理由，以及**允许**和**不允许**两个按钮。对话框里会列出：

- `require` 下的全部权限
- 所有 `system.*` 权限，写在 `ask` 下的也算
- 扫描发现、但你没有声明的全部权限，标着**没声明，扫描发现**

不管有没有逐项决定，用户都可以点**启动**。自动启动、重载，以及插件卡片**更多**菜单里的**启动**，都不会弹出这个对话框。

**之后**：插件运行期间，不会再询问其余的 `ask` 权限。用户还没决定、插件就已经用过的权限，会计入**插件 > 权限总览**的**待你处理**。调用模型、读取环境变量和开放端口不做记录，所以不会出现在那里。

**任何时候**：插件详情页的**权限**列出每一项权限，带着你写的理由、主机名、最近一次有记录的使用，以及扫描发现了什么。用户可以在那里改每一项决定。你的插件马上就能拿到新的决定，不用重启。

**更新后**：更新窗口会列出新增、删除和改动过的声明。其中还没决定的权限，等下次启动弹出对话框时再问。

还有几点值得知道：

- 对 `ask` 权限点**允许**，意思是**仅在我使用时**。用户可以在**权限**里改成**任何时候**，前提是你声明了 `background = true`。
- **向本体发送内容**不能拒绝，只有允许和还没决定两种状态。
- 插件没有 `[permissions]` 表，或者这张表有错用不了时，只会询问扫描发现的高危险权限。用户这时会看到「插件没说明为什么要用」。
- 这些决定跟着插件的安装来源走。从市场更新后仍然有效；卸载插件，或者换了来源，就会清空。用户每导入一个不同的安装包，都算一个新来源。

## 运行时读取状态 {#read-the-state-at-run-time}

`self.ctx.permissions.get(permission_id)` 告诉你用户是怎么决定的。它只查本地，不用等待，也不发请求。从 `__init__` 开始就能用。

```python
state = self.ctx.permissions.get("plugin_sdk.main_agent.memory:read")
if state.status == "denied":
    return Ok({"message": "你想查哪个城市？"})
```

| 字段 | 取值 |
|---|---|
| `status` | `granted`、`denied` 或 `undecided`。`once` 是为以后预留的，当成 `granted` 处理就行 |
| `background` | 决定也包含后台使用时为 `True`：用户选了**任何时候**，或者允许了一项 `require` 权限 |
| `enforced` | 这项权限是否属于能被拦下的那一类。仅供显示，不要用它来开关功能 |

传入不存在的 id 会抛出 `ValueError`。

只有状态是 `denied` 时才跳过这个功能。状态是 `undecided` 时照常去用，并[处理好拒绝](#handle-a-refusal)：大多数权限要等你用过一次，才会出现在用户的待处理列表里。

想在用户改变决定时收到通知：

```python
@lifecycle(id="startup")
async def on_startup(self, **_):
    self._permission_watch = self.ctx.permissions.on_change(self._on_permission)

def _on_permission(self, permission, state):
    self.logger.info("%s 现在是 %s", permission, state.status)
```

回调必须是普通函数，传 `async def` 会抛出 `TypeError`。回调里的事要尽快做完。对返回的对象调用 `cancel()`，就不再接收通知。

其他插件调用你，而你替它读取记忆或对话时，两个插件都需要有这项权限。见[谁调用了你](./sdk-reference#who-called-you-ctx-call-chain)。

## 处理拒绝 {#handle-a-refusal}

拒绝以 `PermissionDeniedError` 的形式出现。它怎么到你手里，取决于你用的 API：

| 你用的是 | 你会得到 |
|---|---|
| `MemoryClient`、`self.plugins.call()`、`call_entry()`、`call_event()` | `Err(...)`，里面是 `PermissionDeniedError` |
| `self.bus.conversations_v2` | 抛出 `PermissionDeniedError` |
| `self.ctx.query_memory()`、`self.bus.memory.get()` | 抛出异常，它的 `code` 是 `"PLUGIN_PERMISSION_DENIED"` |
| 网络、文件、程序 | Python 调用本身抛出 `SystemPermissionDeniedError`。它同时也是 `PermissionError`。有的库会把它换成自己的错误，比如 `httpx.ConnectError` |

`PermissionDeniedError` 有三个属性：`.permission` 是权限 id；`.code` 固定是 `"PLUGIN_PERMISSION_DENIED"`；`.reason` 的取值有 `denied`、`undecided`、`not_declared`、`background` 和 `receiver_lacks`。

被拒绝时就不用这个功能，并告诉用户可以怎么做。不要循环重试。把依赖权限的部分单独写成一个小函数，这样才好测试：

```python
# plugin/plugins/city_weather/recall.py
from plugin.sdk.plugin import Err, PermissionDeniedError

MEMORY_READ = "plugin_sdk.main_agent.memory:read"


async def recall_home(permissions, client, target) -> str | None:
    """返回记忆里关于用户住在哪里的内容，没有则返回 None。"""
    if permissions.get(MEMORY_READ).status == "denied":
        return None
    result = await client.search(target=target, query="用户住在哪个城市")
    if isinstance(result, Err):
        if isinstance(result.error, PermissionDeniedError):
            return None
        raise result.error
    return result.value.items[0].text if result.value.items else None
```

用到它的入口：

```python
# plugin/plugins/city_weather/__init__.py
from plugin.sdk.plugin import (
    MemoryClient,
    MemoryTarget,
    NekoPluginBase,
    Ok,
    neko_plugin,
    plugin_entry,
)

from .recall import recall_home


@neko_plugin
class CityWeatherPlugin(NekoPluginBase):
    @plugin_entry(
        id="find_city",
        name="查找城市",
        description="找出用户住在哪里，用来查天气预报。",
        llm_result_fields=["message"],
    )
    async def find_city(self, _ctx: dict | None = None, **_):
        character = (_ctx or {}).get("lanlan_name")
        note = None
        if character:
            target = MemoryTarget.private(character)
            note = await recall_home(self.ctx.permissions, MemoryClient(self.ctx), target)
        if note is None:
            return Ok({"message": "不知道用户在哪个城市，请问一下用户。"})
        return Ok({"message": note})
```

## 用 FakePermissions 测试 {#test-with-fakepermissions}

单元测试里，用 `FakePermissions` 代替 `self.ctx.permissions`，就能测试用户不同意时会发生什么。

```python
# plugin/plugins/city_weather/tests/test_recall.py
import asyncio

from plugin.plugins.city_weather.recall import MEMORY_READ, recall_home
from plugin.sdk.plugin import Err, FakePermissions


class RefusingClient:
    def __init__(self, permissions):
        self.permissions = permissions

    async def search(self, **_):
        return Err(self.permissions.denial(MEMORY_READ))


def test_nothing_is_recalled_when_memory_is_refused():
    for status in ("denied", "undecided"):
        permissions = FakePermissions({MEMORY_READ: status})
        client = RefusingClient(permissions)
        assert asyncio.run(recall_home(permissions, client, target=None)) is None
```

| 调用 | 作用 |
|---|---|
| `FakePermissions({id: status}, default="granted")` | 没列出的 id 用 `default`。不认识的 id 抛出 `ValueError`。想同时设置 `background`，就把状态换成 `{"status": "granted", "background": True}` |
| `.get(id)`、`.on_change(callback)` | 和真正的一样 |
| `.set(id, status)` | 改变决定，并调用 `on_change` 回调 |
| `.denial(id)` | 当前状态下被拒绝时会得到的错误；可以使用时返回 `None`。对 `messages:push`、`system.network:listen` 和 `system.env:read` 始终是 `None` |

网络、文件和程序调用的错误，用 `SystemPermissionDeniedError(permission="system.network:connect", reason="denied")` 来构造。怎么运行测试，见 [CLI 参考](./cli-reference#run-the-tests)。

## 收窄某个入口或工具 {#narrow-one-entry-or-tool}

这一步可以不做。默认情况下，每个入口、工具和处理函数都视为需要你声明的全部权限。写上 `permissions=[...]`，就表示它只需要其中一部分：

```python
@llm_tool(
    name="weather",
    description="查询某个城市的天气预报",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}},
    permissions=["system.network:connect"],
)
async def weather(self, city: str = "", **_):
    ...
```

收窄只是一种说明，不会限制代码实际能做什么，插件管理器也不会把它显示给用户。大多数插件用不上。

可以写它的地方有 `@plugin_entry`、`@llm_tool`、`@on_event`、`@custom_event`、`@timer_interval`、`register_llm_tool()`、`register_dynamic_entry()`，以及 router 的 `add_entry()`。[`PluginRouter`](./router) 可以用类属性 `permissions = [...]` 一次收窄它的全部入口。其他装饰器不接受这个参数，写了插件会加载失败。

- **只列声明过的 id。** 否则这个入口、工具或处理函数不会注册，插件日志里会写明是哪一个、为什么。`neko-plugin check` 也会报同样的问题。`register_dynamic_entry()` 和 `register_llm_tool()` 会抛出 `PermissionDeniedError`；对已经挂上的 router 调用 `add_entry()`，错误放在返回的 `Err` 里。
- **删掉旧的入口钩子**（`@hook`、`@before_entry`、`@after_entry`、`@around_entry`、`@replace_entry`）。N.E.K.O 从来不会运行它们，但在这里仍然算数。没写 `permissions=` 的钩子，会让它指向的每个入口的收窄失效。钩子里写了没声明的 id，这些入口就没法调用了。
