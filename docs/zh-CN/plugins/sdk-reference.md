# SDK 参考

插件能导入、能调用的东西都列在这里，并注明详细说明在哪一页。后半页讲没有单独成页的内容：错误、运行进度、调用其他插件、记忆、对话和消息总线。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry
```

只从 `plugin.sdk.plugin` 导入。[适配器](./advanced)还会用到 `plugin.sdk.adapter`。N.E.K.O 的其他模块随时会变，不另行通知。

## 可以导入的名字 {#imports}

| 名字 | 用来做什么 | 在哪一页 |
| --- | --- | --- |
| `NekoPluginBase`、`neko_plugin` | 插件类 | [快速开始](./quick-start) |
| `plugin_entry` | 入口 | [入口与参数](./entries) |
| `lifecycle`、`timer_interval`、`custom_event`、`on_event`、`quick_action`、`plugin` | 生命周期钩子、定时器、事件、快捷动作、简写形式 | [装饰器](./decorators) |
| `message`、`hook`、`before_entry`、`after_entry`、`around_entry`、`replace_entry` | 写上不报错，但方法永远不会被调用 | [装饰器](./decorators#accepted-but-never-run) |
| `PluginRouter` | 把入口分到几个文件里 | [拆成多个文件](./router) |
| `llm_tool`、`LlmToolMeta`、`LlmToolRegisterResult`、`LlmToolUnregisterResult` | 角色聊天时能调用的工具 | [角色能调用的工具](./tool-calling) |
| `Ok`、`Err`、`Result`、`unwrap`、`unwrap_or` | 结果 | [结果和错误](#results-and-errors) |
| `SdkError`、`TransportError` | 错误 | [结果和错误](#results-and-errors) |
| `PermissionDeniedError`、`SystemPermissionDeniedError`、`PermissionState`、`FakePermissions` | 权限 | [权限](./permissions) |
| `PushMessageResult` | `push_message()` 返回值的类型 | [消息推送](./push-message) |
| `ChatCard`、`PluginView`、`CardSubmissionError` | 聊天里的卡片、任务窗口里的视图 | [聊天卡片和视图](./chat-cards) |
| `ui` | 面板用的 `@ui.context` 和 `@ui.action` | [面板](./hosted-ui) |
| `service`、`PluginServiceFacade` | 你自己的 Web 服务 | [本地 HTTP 服务](./static-ui#local-http-service) |
| `MemoryClient`、`MemoryTarget`、`MemorySubject`、`MemoryHit`、`MemorySearchResult`、`MemoryPersona`、`MemoryPersonaSection`、`MemoryPersonaEntry`、`MemoryError` | 记忆 | [记忆](#memory) |
| `ConversationMessage`、`ReplyOrigin`、`ConversationChange`、`InputSubmission`、`InputSubmittedEvent`、`ReplyDetail`、`ReplyEvent`、`PlaybackDetail`、`InteractionInput`、`InteractionDetail` | 对话记录的类型 | [对话](#conversations) |
| `OsActivitySnapshot`、`get_os_activity_snapshot` | 用户正在用哪一类程序 | [用户在做什么](#user-activity) |
| `tr`、`PluginI18n` | 多语言文本 | [多语言文本](#text-in-several-languages) |
| `PluginConfig`、`PluginStore`、`Plugins`、`SystemInfo`、`PluginMeta`、`EntryKind` | 类型，只在写类型标注时有用。不要自己创建这些对象 | |
| `PluginSettings`、`SettingsField` | Pydantic 基类，给你自己用 | [设置](./storage#settings) |
| `get_plugin_logger` | 在插件类以外的代码里写日志：`get_plugin_logger("my_plugin")` | |

## `self` 上有什么 {#on-self}

| 成员 | 是什么 | 在哪一页 |
| --- | --- | --- |
| `self.plugin_id` | 插件的 id | |
| `self.logger` | 写插件日志：`self.logger.info("保存了 %s 个文件", count)`。对话原文绝不能写进日志 | |
| `self.config` | 设置 | [设置](./storage#settings) |
| `self.store`、`self.db` | 键值存储和 SQLite 数据库 | [设置、数据与文件](./storage#key-value-store) |
| `self.state` | N.E.K.O 用它保存属性。你只要把属性名列进 `__freezable__` | [冻结后仍保留的状态](./storage#state-kept-across-a-freeze) |
| `self.data_path()`、`self.cache_path()`、`self.shared_path()`、`self.shared_path_of()` | 存放文件用的路径 | [文件](./storage#files) |
| `self.plugin_dir`、`self.storage_dir`、`self.runtime_config_path` | 各个文件夹。`self.config_dir` 是 `self.plugin_dir` 的另一个名字 | [文件](./storage#files) |
| `self.push_message()` | 说一句话，或者显示点什么 | [消息推送](./push-message) |
| `self.finish()` | 生成入口的返回值：`return await self.finish(...)`。漏了 `return` 就什么都不会发生 | [`finish()` 的投递模式](./push-message#finish-delivery-modes) |
| `self.report_status()`、`self.run_update()`、`self.export_push()` | 状态、进度和文件 | [状态、进度和文件](#status-progress-and-files) |
| `self.plugins` | 调用其他插件 | [调用其他插件](#call-another-plugin) |
| `self.bus` | 对话、推送、调用和画面 | [对话](#conversations)、[消息总线](#message-bus) |
| `self.register_dynamic_entry()`、`unregister_dynamic_entry()`、`enable_entry()`、`disable_entry()`、`is_entry_enabled()`、`list_entries()` | 运行中添加的入口 | [动态入口](./entries#dynamic-entries-register-at-runtime) |
| `self.include_router()`、`exclude_router()`、`get_router()`、`list_routers()` | router | [拆成多个文件](./router) |
| `self.register_llm_tool()`、`unregister_llm_tool()`，两者都有带 `_async` 的版本，以及 `list_llm_tools()` | 运行中添加的工具 | [运行时注册](./tool-calling#register-at-run-time) |
| `self.register_static_ui()`、`self.get_static_ui_config()` | 你自己的 HTML 页面 | [注册静态页面](./static-ui#register-a-static-page) |
| `self.service` | 你自己的 Web 服务 | [本地 HTTP 服务](./static-ui#local-http-service) |
| `self.set_list_actions()`、`register_list_action()`、`clear_list_actions()`、`get_list_actions()` | 插件菜单里的菜单项 | [插件菜单里的操作](#actions-in-the-plugin-menu) |
| `self.i18n` | 你的翻译 | [多语言文本](#text-in-several-languages) |
| `self.system_info` | N.E.K.O 和 Python 的信息 | [系统信息](#system-information) |
| `self.metadata` | 永远是 `{}`。请改用 `await self.config.dump()` | |

自己写 `__init__` 时，先调用 `super().__init__(ctx)`。上面这些成员在那之后才有。

## `self.ctx` 上有什么 {#on-self-ctx}

| 成员 | 是什么 | 在哪一页 |
| --- | --- | --- |
| `self.ctx.models.get_client()` | 调用 AI 模型 | [调用 AI 模型](./models) |
| `self.ctx.images.upload()` | 上传推送要用的图片 | [上传图片](./push-message#image-upload-ctx-images-upload) |
| `self.ctx.create_card()`、`get_card()`、`create_view()`、`get_view()` | 聊天里的卡片、任务窗口里的视图 | [聊天卡片和视图](./chat-cards) |
| `self.ctx.reply_tail` | 跟在她某条回复后面的图片 | [回复之后配图](./reply-tail) |
| `self.ctx.permissions` | 用户允许了什么 | [权限](./permissions#read-the-state-at-run-time) |
| `self.ctx.call_chain` | 这次调用是经过哪些插件来的 | [谁调用了你](#who-called-you-ctx-call-chain) |
| `self.ctx.query_memory()` | 文本形式的记忆 | [记忆](#memory) |
| `self.ctx.config_path` | `plugin.toml` 的路径 | |
| `push_message`、`finish`、`run_update`、`export_push`、`bus`、`logger`、`plugin_id`、`metadata` | 和 `self` 上的一样。在 [router](./router) 里要用这边的 | |

`self.ctx` 上那些读写配置、查询插件和系统设置的方法，是 `self.config`、`self.plugins` 和 `self.system_info` 的底层形式。请用后面这三个。

要用 `self.ctx`，别用 `__init__` 的参数 `ctx`。那是另一个对象，成员也不一样。`self.ctx` 上没有角色名，也没有 run id，它们随每次调用传进来，在 [`_ctx`](./entries#what-your-entry-receives) 里。

## 结果和错误 {#results-and-errors}

有的调用返回结果对象，有的直接抛出异常。第一次用某个调用之前，先查下面的表。

```python
result = await self.store.get("city")
if isinstance(result, Err):
    self.logger.warning("读取失败：%s", result.error)
    return result
city = result.value

city = unwrap(result)            # 取出值，出错时抛出那个错误
city = unwrap_or(result, "京都")  # 取出值，出错时用默认值
```

- `Ok` 的值在 `.value`。`Err` 的错误在 `.error`，一般是 `SdkError`。
- `if result:` 永远成立，是 `Err` 也一样。请用 `isinstance(result, Err)` 或 `result.is_ok()` 判断。
- `SdkError` 有 `.code` 和 `.details`，两个都可能是 `None`。`TransportError` 和 `PermissionDeniedError` 都属于 `SdkError`，所以 `except SdkError` 也能接住它们。`CardSubmissionError` 不属于。
- 返回自己的错误这样写：`return Err(SdkError("要查哪个城市？"))`。入口里抛出异常，效果也是失败，错误文字就是异常的文字。见[返回成功和失败](./entries#returning-success-and-failure)。

### 哪些调用会抛出异常 {#which-calls-raise}

| 调用 | 要 `await` 吗 | 失败时 |
| --- | --- | --- |
| `self.plugins.*` | 要 | 返回 `Err` |
| `self.store.*`、`self.db.session()`、`self.db.kv.*` | 要 | 返回 `Err` |
| 数据库会话的 `execute()`、`commit()`、`rollback()` | 要 | 抛出 `sqlite3.Error` |
| `self.system_info.*` | 要 | 返回 `Err` |
| `MemoryClient(self.ctx).search()`、`.get_persona()` | 要 | 返回 `Err` |
| `MemoryTarget.*`、`MemorySubject.*` | 不要 | 抛出 `ValueError` |
| `self.config.*` | 要 | 抛出 `SdkError` |
| `self.ctx.models.get_client()` | 要 | 抛出 `SdkError`。之后调用模型时抛出 `openai.APIError` |
| `self.bus.conversations_v2.*`，以及它的监听器的 `start()` | 要 | 抛出 `RuntimeError` 或 `TimeoutError` |
| `self.bus.messages`、`events`、`lifecycle`、`frames`、`conversations` 和 `memory` 的 `get()` | 要 | 抛出 `RuntimeError` 或 `TimeoutError` |
| 消息总线监听器的 `start()` | **不要** | 抛出 `RuntimeError` 或 `TimeoutError`。见[监听变化](#watch-for-changes) |
| `self.ctx.query_memory()` | 要 | 抛出 `RuntimeError` 或 `TimeoutError` |
| `self.run_update()`、`self.export_push()` | 要 | 抛出 `RuntimeError`、`TimeoutError`；数据太大或不合要求时抛出 `ValueError` |
| `self.ctx.images.upload()` | 要 | 抛出 `RuntimeError`、`TimeoutError`；图片太大时抛出 `ValueError`，数据不是图片时抛出 `OSError` |
| `self.ctx.create_card()`、`create_view()`，以及返回对象的 `update()` 和 `close()` | 要 | 抛出 `CardSubmissionError` |
| `self.push_message()` | **不要** | 返回 `{"submitted": False, "reason": ...}`。千万别 `await` 它：那样会抛出异常，而消息其实已经发出去了 |
| `self.finish()` | 要 | 数据和[声明的字段](./entries#controlling-what-the-ai-sees)对不上时抛出 `ValueError` |
| `self.register_llm_tool_async()`、`unregister_llm_tool_async()` | 要 | 返回带 `ok` 和 `error` 的 dict。只有参数写错或名字已被占用时才抛出异常 |
| `self.shared_path()`、`self.shared_path_of()` | 不要 | 抛出 `SdkError` |
| `self.register_static_ui()` | 不要 | 返回 `False` |
| `self.report_status()` | 不要 | 只写一条日志 |
| `get_os_activity_snapshot()` | 要 | 返回一份没有数据的快照 |

参数写错时还可能抛出 `ValueError` 或 `TypeError`。`SdkError` 和 `CardSubmissionError` 同时也是 `RuntimeError`。这些错误大多带有 `code`，用 `getattr(error, "code", None)` 读取。

## 状态、进度和文件 {#status-progress-and-files}

### `report_status(status)` {#report-status-status}

设置整个插件的状态。其他插件能在 `self.plugins.list()` 里看到。

```python
self.report_status({"status": "syncing", "files": 12})
```

每次调用都会换掉整个 dict，所以每次都要带上文字 `status`。不带的话，其他插件看到的是 `unknown`。

### `run_update(...)` {#run-update}

报告当前这次运行的进度。一次运行（run），就是一次由 N.E.K.O 留下记录的入口调用。用户在**开发者中心 > 运行记录**里看得到。

```python
for index, page in enumerate(pages, start=1):
    await self.run_update(progress=index / len(pages), step=index, step_total=len(pages))
    await self._import_page(page)
```

| 参数（都可以不写） | 限制 |
| --- | --- |
| `progress` | `0.0` 到 `1.0` 的小数。写 `50` 会被拒绝 |
| `step`、`step_total` | 整数。`step` 不能大于 `step_total` |
| `stage` | 128 个字符 |
| `message` | 512 个字符 |
| `eta_seconds` | 不能是负数 |
| `metrics` | 一个 dict |
| `run_id` | 默认是当前这次运行 |
| `timeout` | 默认 `5.0` 秒 |

返回一个 dict，有 `ok`、`applied`、`run_id`、`status` 和 `updated_at`。

不是每次调用都算一次运行。`run_update()` 和 `export_push()` 能不能用，要看入口是怎么启动的：

| 谁启动了你的代码 | 这两个方法 |
| --- | --- |
| Agent、插件管理器、[聊天工具栏](./decorators#quick-action)，或[你自己的 HTML 页面](./static-ui#call-your-plugin-from-the-page) | 能用 |
| [面板](./hosted-ui)，或[卡片](./chat-cards)上的按钮 | 抛出 `RuntimeError`（「run not found」） |
| 定时器、生命周期钩子、聊天工具，或其他插件 | 抛出 `RuntimeError`（「run_id is required」） |

如果一个入口有好几种启动方式，就接住这个错误，不报进度，接着往下做。

### `export_push(...)` {#export-push}

给当前这次运行附上一段文本、一份 JSON 数据或一个文件。用户在这次运行的输出里能找到。Agent 不会读它：要让她知道的事，写进入口的返回值。

```python
await self.export_push(
    export_type="text", text=report, label="报告", delivery="silent"
)
await self.export_push(
    export_type="binary", binary_data=png, mime="image/png", label="图表", delivery="silent"
)
```

每次都要写 `delivery="silent"`。不写的话，只要入口声明了 `llm_result_fields`，这个调用就会抛出 `ValueError`，除非你导出的是包含所有这些字段的 JSON。

| `export_type` | 必须给的参数 |
| --- | --- |
| `"text"` | `text` |
| `"json"` | `json_data` |
| `"url"` | `url` |
| `"binary"` | `binary_data`，最多 256 KiB。另外写上 `mime` |
| `"binary_url"` | `binary_url`。另外写上 `mime` |

可选参数：`label`、`description`、`metadata`、`run_id`、`timeout=5.0`。返回 `{"export_item_id": ...}`。哪些情况下能用，和 [`run_update()`](#run-update) 一样。

## 调用其他插件 {#call-another-plugin}

```python
result = await self.plugins.call_entry("weather:forecast", {"city": "京都"}, timeout=20)
if isinstance(result, Err):
    self.logger.warning("天气插件调用失败：%s", result.error.code)
    return Err(SdkError("天气插件没有回应"))
forecast = result.value
```

这些方法都是 `async`，都返回 [`Result`](#results-and-errors)。

| 方法 | `Ok` 里的值 |
| --- | --- |
| `call_entry("plugin:entry", params=None, timeout=10.0)` | 那个入口返回的内容 |
| `call_entry_json("plugin:entry", args=None, timeout=10.0)` | 同上，但内容既不是 dict 也不是 `None` 时给 `Err` |
| `call_event("plugin:event_type:event_id", params=None, timeout=10.0)`、`call_event_json(...)` | 同上，调用的是[自定义事件](./decorators#custom-event) |
| `call(plugin_id=, event_type=, event_id=, params=None, timeout=10.0)` | 同上，三个部分分开写 |
| `list(enabled=None, timeout=5.0)` | 一组 dict：`plugin_id`、`name`、`description`、`version`、`sdk_version`、`status`、`enabled`。写 `enabled=True` 或 `False` 时，只给对应的插件 |
| `list_ids(enabled=None, timeout=5.0)` | 同上，只给 id |
| `get(plugin_id, timeout=5.0)` | 某个插件的 dict，没有就是 `None` |
| `exists(plugin_id, timeout=5.0)` | 插件装了就是 `True`，但它可能被停用了 |
| `require(plugin_id, timeout=5.0)` | 插件的 dict，没装时是 `Err` |
| `require_enabled(plugin_id, timeout=5.0)` | 同上，插件被停用时也是 `Err` |

`timeout` 要写成关键字参数。

- **拿到的值。** 对方入口返回 `Ok(data)`，你拿到的就是 `data`。对方返回 `self.finish(data=...)`，你拿到的是外面那一整层，数据在 `result.value["data"]`。
- **时间。** 不管你写多少，一次调用最多 60 秒。在入口里调用时，你自己的入口超时了，它也跟着结束。更久的活，让对方入口先返回，做完再报告。
- **待命。** [按需启动](./runtime-model#start-on-demand)的插件，会因为这次调用而启动。
- **没停用不等于在运行。** 插件此刻是不是在运行，看 `status`。等你的调用到了，情况可能已经变了，所以调用出错总是要处理。

| `result.error.code` | 含义 |
| --- | --- |
| `PLUGIN_NOT_FOUND` | 插件没装，或者关着 |
| `PLUGIN_NOT_READY`、`PLUGIN_UNAVAILABLE` | 插件崩溃了、正要冻结，或者在调用途中停了。过一会儿再试 |
| `PLUGIN_EXECUTION_FAILED` | 入口返回了 `Err`、抛了异常，或者根本不存在。原因写在错误文字里。对方自己设的 `code` 不会传过来 |
| `PLUGIN_OUTPUT_SCHEMA_VIOLATION` | 结果不符合[输出契约](./entries#output-contract) |
| `DEADLINE_EXCEEDED` | 超时 |
| `BUSY` | 同一时间的调用太多 |
| `CALL_DEPTH_EXCEEDED` | 插件调插件，一层套一层超过了 16 层。多半是几个插件在互相绕圈调用 |
| `PLUGIN_PERMISSION_DENIED` | 用户拒绝了某项[权限](./permissions#handle-a-refusal) |
| `None` | 是你的调用写错了：引用不是 `plugin:entry` 这种形式，`timeout` 不大于 0，或者 `_json` 调用拿到的不是 dict |
| 其他错误码 | 调用没有送到 |

### 谁调用了你：`ctx.call_chain` {#who-called-you-ctx-call-chain}

```python
chain = self.ctx.call_chain
chain.callers        # 一路调用到这里的插件 id，最先发起的排在最前。没有就是 ()
chain.origin.kind    # "run"、"chat_tool"、"chat_hook"、"ui_action"、"plugin_self" 或 "system"
chain.origin.ref     # 一个 id，比如 run id，也可能是 None
chain.depth          # 你前面有几步
for hop in chain.hops:  # 每一步。最后一步是你的插件
    self.logger.info("%s %s", hop.plugin_id, hop.event_id)
```

- 它不会是 `None`。不在调用里的时候（比如在定时器里），链上只有你自己的插件。
- `chain.allows("plugin_sdk.main_agent.memory:read")` 告诉你链上是不是每个插件都有这项[权限](./permissions)。它只供参考，不是最终判定。什么都查不到时它也是 `False`，这时 `chain.rights_known` 是 `False`。
- `asyncio.to_thread` 会带上调用链。自己开的线程或执行器会丢掉它，之后的请求就只算你这个插件发的。想保留的话，在入口里先 `context = contextvars.copy_context()`，再用 `threading.Thread(target=context.run, args=(work,))` 开线程。
- 调用结束，链也就结束了。入口返回以后还在跑的后台任务，只看得到你自己的插件。

## 记忆 {#memory}

记忆是用户的隐私。先在 [`[permissions]`](./permissions) 里声明 `plugin_sdk.main_agent.memory:read`，读到的内容绝不能写进日志。

| 你想要 | 用什么 |
| --- | --- |
| 关于某个话题她记得什么，拿到一个列表 | `MemoryClient(self.ctx).search()` |
| 同样的内容，拿到能直接放进提示词的文本 | `self.ctx.query_memory()` |
| 用户最近一小时说过的话 | `self.bus.memory.get()` |

```toml
# plugin.toml
[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "查一查你以前跟她说过什么" }
```

```python
from plugin.sdk.plugin import (
    Err,
    MemoryClient,
    MemoryTarget,
    NekoPluginBase,
    Ok,
    SdkError,
    neko_plugin,
    plugin_entry,
)


@neko_plugin
class RecallPlugin(NekoPluginBase):
    @plugin_entry(
        id="recall",
        description="查一查角色记得哪些和某个话题有关的事。",
        llm_result_fields=["memories"],
    )
    async def recall(self, topic: str, _ctx: dict | None = None, **_):
        character = (_ctx or {}).get("lanlan_name")
        if not character:
            return Err(SdkError("只有角色来问的时候才能用"))
        found = await MemoryClient(self.ctx).search(
            target=MemoryTarget.private(character),
            query=topic,
        )
        if isinstance(found, Err):
            return found
        memories = "\n".join(hit.text for hit in found.value.items)
        return Ok({"memories": memories or "什么都没找到。"})
```

### `MemoryClient` {#memoryclient}

`await search(*, target, query=None, time=None, language=None, budget_ms=None, timeout=5.0)`

- `query` 和 `time` 给一个或两个都给。`time` 可以是年、月、日、小时，也可以是一段时间：`"2026"`、`"2026-05"`、`"2026-05-01"`、`"2026-05-01T14"`、`"2026-05-01/2026-05-07"`。`time` 认不出来时只按 `query` 查；这时要是没给 `query`，得到的就是空列表。
- `budget_ms` 限制搜索能花多少时间。时间用完，就只有关键词搜索的结果。
- `language` 是 `"en"` 这样的语言代码。不写就用角色的语言。
- `Ok` 里是 `MemorySearchResult`，有 `items`、`candidates_total` 和 `elapsed_ms`。每一项是一个 `MemoryHit`，有 `id`、`text`、`kind`、`entity`、`subject`、`retrieval_score`、`created_at`、`event_start_at` 和 `event_end_at`。

`await get_persona(*, target, timeout=5.0)`

- `Ok` 里是 `MemoryPersona`：`sections` 里的每一节有 `entity` 和 `entries`，`entries` 里的每一条有 `id`、`text`、`source`、`protected` 和 `suppressed`。
- 只支持 `private` 目标。

| 目标 | 记忆范围 |
| --- | --- |
| `MemoryTarget.private(character)` | 角色和用户之间 |
| `MemoryTarget.scoped(character, [subject, ...])` | 群聊里的一到八个对象：`MemorySubject.group_chat(platform, conversation_id)`、`MemorySubject.participant(platform, actor_id)`、`MemorySubject.group_participant(platform, conversation_id, actor_id)` |

| `error.code` | 含义 |
| --- | --- |
| `INVALID_ARGUMENT` | 参数写错，或者 `query` 和 `time` 都没给 |
| `CAPABILITY_UNAVAILABLE` | 做不到，比如对群聊调用 `get_persona()` |
| `MEMORY_NOT_READY`、`MEMORY_UNAVAILABLE` | 记忆还在启动，或者没在运行 |
| `MEMORY_TIMEOUT` | 超时 |
| `BUSY` | 同时查记忆的请求太多 |
| `PLUGIN_PERMISSION_DENIED` | 用户拒绝了。见[处理拒绝](./permissions#handle-a-refusal) |
| `MEMORY_REQUEST_TOO_LARGE`、`MEMORY_RESPONSE_TOO_LARGE` | 超过 1 MiB |
| 其他 `MEMORY_` 开头的错误码 | 读取失败 |

### `query_memory` {#query-memory}

```python
answer = await self.ctx.query_memory(character, "喜欢吃什么", timeout=5.0)
text = answer["result"]
```

第一个参数是角色的名字，虽然 SDK 里叫它 `bucket_id`。`text` 是一份编号列表，语言和角色提示词一致；没有相关内容时是 `""`。错误带有 `code`，比如 `MEMORY_QUERY_NOT_READY` 或 `MEMORY_QUERY_UNAVAILABLE`。

### 用户最近说的话 {#recent-words-of-the-user}

```python
records = await self.bus.memory.get(bucket_id=character, limit=20)
words = [record.payload["content"] for record in records]
```

- `bucket_id` 是某个角色的名字，写 `"default"` 就是所有角色。
- 每个 `bucket_id` 都保留过去一小时里最近的 200 次输入，打字和说话都算。你拿到的是其中最新的 `limit` 条，最新的排在最后。N.E.K.O 一关，就全部清空。
- 一条记录只有 `payload`，它是一个 dict，有 `content`、`lanlan`（角色）、`is_voice`、`_ts`（Unix 时间）、`event_id`、`type` 和 `source`。

这不是她的长期记忆。想在来新消息时做点什么，用[对话](#conversations)。

## 对话 {#conversations}

`self.bus.conversations_v2` 能读到双方说了什么，有新内容时也会通知你。先声明 `plugin_sdk.main_agent.conversations:read`。用户没在用你的插件时，监听器也在运行，所以要写 `background = true`：

```toml
[permissions.ask."plugin_sdk.main_agent.conversations:read"]
reason = "数一数你发了多少条消息"
background = true
background_reason = "消息是你聊天时来的，那时你并没有在用这个插件"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class MessageCounterPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.count = 0
        self._watcher = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        watcher = self.bus.conversations_v2.watch(role="user")

        @watcher.subscribe(on="record")
        async def on_message(message):
            self.count += 1

        await watcher.start()
        self._watcher = watcher

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._watcher is not None:
            await self._watcher.stop()

    @plugin_entry(
        id="message_count",
        description="说出插件启动以来用户发了多少条消息。",
        llm_result_fields=["count"],
    )
    async def message_count(self, **_):
        return Ok({"count": self.count})
```

### 读消息 {#read-messages}

只能读到 N.E.K.O 这次启动以来的消息。

| 方法 | 返回 |
| --- | --- |
| `await get(*, character=None, role=None, kind=None, input_source=None, origin_kind=None, max_count=50, order="asc", since_ts=None, timeout=5.0)` | 一组 `ConversationMessage`，最多 1000 条。`order="desc"` 把最新的排在最前 |
| `await get_message(message_id, *, timeout=5.0)` | 一条消息，或 `None` |
| `await get_reply(reply_id, *, timeout=5.0)` | 一个 `ReplyDetail`，或 `None`。大约保留 10 分钟 |
| `await get_interaction(input_id, *, timeout=5.0)` | 一个 `InteractionDetail`，有 `input` 和 `replies`：用户的一次输入，和对它的回复。也可能是 `None`。大约保留 10 分钟 |

`ConversationMessage` 有这些字段：

| 字段 | 值 |
| --- | --- |
| `id` | 消息的 id |
| `character` | 角色的名字 |
| `role` | `"user"`、`"assistant"`、`"instruction"`（让她开口的隐藏文本）或 `"unknown"` |
| `kind` | 比如 `"user_message"`、`"assistant_message"`、`"proactive_reply"`、`"proactive_instruction"` |
| `text` | 文字，或 `None` |
| `input_source` | 用户的消息是 `"text"` 或 `"voice"`，其他都是 `"unknown"` |
| `input_id`、`reply_id` | 把一次输入和它的回复对上。可能是 `None` |
| `origin` | 一条回复是怎么来的：`kind`、`is_proactive`、`plugin_id`、`task_id`。也可能是 `None` |
| `observed_at`、`occurred_at` | Unix 时间，单位是秒。`occurred_at` 可能是 `None` |

### 跟踪新消息 {#follow-new-messages}

`watch(*, character=None, role=None, kind=None, input_source=None, origin_kind=None, view_limit=None)` 返回一个监听器（watcher）。先挂好回调，再 `await watcher.start()`。用完后 `await watcher.stop()`。

| `subscribe(on=...)` | 什么时候 | 回调收到 |
| --- | --- | --- |
| `"record"` | 来了一条新消息 | `ConversationMessage` |
| `"message.updated"` | 一条消息被更正 | `ConversationMessage` |
| `"change"` | 开始时来一次，之后最近的消息一有变化就来（看最近多少条由 `view_limit` 定，默认 50） | `ConversationChange`，有 `current`、`added`、`updated`、`removed`，以及 `reason`：`"initial"` 或 `"update"` |
| `"input.submitted"` | 用户发了东西，她还没回答 | `InputSubmittedEvent`。它的 `submission` 有 `id`、`character`、`text`、`input_source`、`observed_at` |
| `"reply.started"`、`"reply.updated"`、`"reply.closed"` | 她的回复开始、变化、结束 | `ReplyEvent`。它的 `reply` 是 `ReplyDetail`，有 `id`、`input_id`、`text`、`text_state`、`close_reason`、`playbacks` 等 |
| `"playback.started"`、`"playback.stopped"` | 她开始出声、停止出声 | `PlaybackDetail`，有 `reply_id`、`state`、`stop_reason` 等 |

- 回调可以是 `def`，也可以是 `async def`。里面抛出的异常会写进日志，监听器不会因此结束。
- 同一个回调会逐个处理事件。处理得太慢，等得最久的事件会被丢掉，丢了多少看 `watcher.dropped`。
- `start()` 之后再 `subscribe()` 会抛出 `RuntimeError`。过滤条件和事件对不上会抛出 `ValueError`，比如 `role="user"` 配 `"reply.started"`。
- 插件停了或冻结了，就什么都收不到。

## 消息总线 {#message-bus}

`self.bus` 还能让你看到 N.E.K.O 其他部分在做什么。它只能读和监听。要发东西，用 [`push_message`](./push-message) 或[调用其他插件](#call-another-plugin)。

| `self.bus.` | 里面是什么 | 记录的字段（`type`、`timestamp` 和 `plugin_id` 之外） |
| --- | --- | --- |
| `messages` | 各个插件用 `push_message` 发出的内容 | `content`（文字部分，或 `None`）、`source`、`priority`、`metadata`、`message_id` |
| `events` | Agent、插件管理器、聊天工具栏或 HTML 页面对入口的调用。面板和其他插件的调用不在里面。`type` 是 `"plugin_triggered"` | `entry_id`、`args`、`event_id` |
| `lifecycle` | 插件的启动和停止。`type` 比如 `"plugin_started"`、`"plugin_stopped"`、`"plugin_idle_frozen"` 或 `"plugin_deleted"` | `lifecycle_id`、`detail`（有些事件附带的更多信息，是 dict；没有就是 `None`） |
| `frames` | 最近发给 AI 模型的几张画面 | 见[画面](#frames) |
| `conversations` | [对话](#conversations)的旧形式 | 请用 `conversations_v2` |

```python
records = await self.bus.lifecycle.get(max_count=50)
started = records.filter(type="plugin_started").sort(by="timestamp", reverse=True).limit(10)
names = [record.plugin_id for record in started]
```

`await get(plugin_id=None, max_count=50, since_ts=None, timeout=5.0)` 返回一个列表，里面是最新的记录，最多 1000 条。记录的顺序和参数有关，在意顺序就用 `sort()`。N.E.K.O 一关，就全部清空。列表上可以用这些：

- `filter(type=..., plugin_id=..., source=..., kind=..., priority_min=..., since_ts=..., until_ts=...)`。时间是 Unix 时间，单位是秒。前四个加上 `_re` 就是正则表达式，比如 `type_re="^plugin_st"`。`content_re` 在内容里找。
- 别的条件用 `filter(function)` 或 `where(function)`
- `sort(by="timestamp", reverse=True)`、`limit(10)`、`count()`、`dump()`、`for record in records`、`records[0]`

`messages`、`events`、`lifecycle` 和 `frames` 不需要权限，任何插件都能读。里面可能有隐私内容。你的插件如果要读它们，请在插件描述里说明。

### 监听变化 {#watch-for-changes}

只有 `messages`、`events` 和 `lifecycle` 能监听。

```python
import asyncio

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class StartLogPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.started = []
        self._watcher = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        records = await self.bus.lifecycle.get(max_count=50)
        watcher = records.filter(type="plugin_started").watch()

        @watcher.subscribe(on="add")
        def on_started(delta):
            self.started.extend(record.plugin_id for record in delta.added)

        await asyncio.to_thread(watcher.start)
        self._watcher = watcher

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._watcher is not None:
            await asyncio.to_thread(self._watcher.stop)

    @plugin_entry(
        id="started_plugins",
        description="列出在这个插件之后启动的插件。",
        llm_result_fields=["plugins"],
    )
    async def started_plugins(self, **_):
        return Ok({"plugins": ", ".join(self.started) or "没有"})
```

- **`start()` 和 `stop()` 是阻塞调用。** 一律用 `asyncio.to_thread` 运行。在 `async def` 里直接调用 `start()` 会抛出 `RuntimeError`。
- 列表只能用 `get()`、带上面那些参数的 `filter()`、`sort(by=...)` 和 `limit()` 拼出来。用过 `filter(function)`、`where(...)` 或 `sort(key=...)` 之后，`watch()` 会抛出 `TypeError`。
- `on` 是 `"add"`、`"del"` 或 `"change"`。`"change"` 表示前两种都算。
- 回调必须是普通函数。写成 `async def` 的话，没有代码会去 `await` 它，等于没写。回调跑在事件循环上，要写得短。里面的异常会直接消失，日志里也没有。
- `delta.added` 是新增的记录，`delta.current` 是整个列表。

### 画面 {#frames}

`self.bus.frames` 保留 AI 模型最近收到的几张画面，默认 4 张。你没法要求它再截一张新的。

```python
frames = await self.bus.frames.get(max_count=4)
latest = frames.sort(by="timestamp", reverse=True).limit(1)
```

| 字段 | 值 |
| --- | --- |
| `frame_id` | 画面的 id。用它跳过看过的画面 |
| `image_base64`、`mime` | 图片，一般是 JPEG |
| `source` | `screen`、`camera`、`user`、`plugin`、`callback`、`proactive` 或 `unknown` |
| `captured_at` | Unix 时间，单位是秒 |
| `lanlan_name`、`turn_id`、`generation` | 哪个角色，以及在对话的哪个位置发出的 |
| `metadata` | 画面由工具返回时，是 `{"tool_name": ...}` |

- 哪一张都可能缺。别指望每张都能看到，也别指望看过的下次还在。
- 文字聊天里，用户分享的东西来源都是 `user`：屏幕、摄像头和发来的图片。语音聊天会分清 `screen` 和 `camera`。
- `plugin` 表示图片是某个插件交给模型的，不代表用户正在看它。

## 多语言文本 {#text-in-several-languages}

先配好 [`[plugin.i18n]`](./plugin-toml#plugin-i18n)，在那个文件夹里给每种语言放一个 JSON 文件。之后有两种用法：

| | `tr("greeting", default="你好")` | `self.i18n.t("greeting", name="小雨")` |
| --- | --- | --- |
| 用在哪里 | 装饰器和 `ui` 的标签里：名称、描述、按钮 | 你的代码里 |
| 用哪种语言 | 用户的语言 | 你用 `locale=` 指定的语言。不写就是插件的 `default_locale` |
| 返回 | 一个引用，由 N.E.K.O 稍后换成文字 | 最终的文字 |

`self.i18n.t()` 不知道用户用什么语言。它先找 `locale`，再找 `default_locale`，两者都会再试一次基础语言（`fr-CA` 会试 `fr`），最后找 `en`。只要是中文，不管哪一种，还会试 `zh-CN`。都没有的话，返回 `default=` 的值，或者键名本身。文字里的 `{name}` 会换成参数 `name`。

## 插件菜单里的操作 {#actions-in-the-plugin-menu}

在插件卡片的菜单里，以及插件详情页的**更多**里，加上自己的菜单项。在 `startup` 里调用：

```python
self.register_list_action({
    "id": "manual",
    "kind": "url",
    "label": {"en": "Open the manual", "zh-CN": "打开说明书"},
    "target": "https://example.com/manual",
})
```

| 键 | 值 |
| --- | --- |
| `id` | 必填。同一个 id 会换掉先前的操作 |
| `kind` | `"url"`：一个网址。`"ui"`：你的[静态页面](./static-ui)，`/plugin/{plugin_id}/ui/`。`"route"`：插件管理器里的某一页。一定要写。`kind` 缺失或认不出来，这个操作就会被丢掉，也没有提示 |
| `target` | 地址。`{plugin_id}` 会自动填上。`"route"` 的地址以 `/` 开头 |
| `label` | 一段文字、一个 `tr(...)`，或者按语言分别写文字的 dict |
| `open_in` | `"new_tab"`（默认）或 `"same_tab"`。`"same_tab"` 只对 N.E.K.O 自己的页面有效，比如你的静态页面 |
| `confirm_message` | 先向用户确认。一段文字，或者每种语言一段 |
| `danger`、`disabled`、`requires_running` | `True` 或 `False` |

`set_list_actions([...])` 换掉全部操作。`clear_list_actions()` 清空它们。

## 系统信息 {#system-information}

排查问题时用。三个方法都是 `async`，都返回 [`Result`](#results-and-errors)。

| `self.system_info` 的方法 | `Ok` 里的值 |
| --- | --- |
| `get_python_env()` | 一个 dict，有 `python`（版本、路径）和 `os`（系统、版本、架构） |
| `get_server_settings(timeout=5.0)` | 插件系统的设置，比如队列大小和各种时限 |
| `get_system_config(timeout=5.0)` | 同上，外面多一层 `{"config": ...}` |

## 用户在做什么 {#user-activity}

```python
from plugin.sdk.plugin import get_os_activity_snapshot

snapshot = await get_os_activity_snapshot(self.plugin_id)
busy = snapshot.privacy_state == "visible" and snapshot.foreground_category == "gaming"
```

| 字段 | 值 |
| --- | --- |
| `privacy_state` | `"visible"`、`"private"`（开着隐私模式，或者前台是私密程序）或 `"unavailable"`（这个系统上做不到） |
| `foreground_category` | `gaming`、`work`、`entertainment`、`communication`、`own_app`、`private`、`unknown`，或 `None` |
| `system_idle_seconds` | 键盘和鼠标多少秒没动过，或 `None` |
| `os_signals_available` | 其他值都为空时是 `False` |

窗口标题和程序名你永远拿不到。**多半会是 `"private"`。** 用户不关掉**隐私模式**，它就一直是这个值。写插件时，要让它没有这些信息也能正常工作。
