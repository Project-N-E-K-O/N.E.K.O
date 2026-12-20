# 迁移旧插件

如果你的插件是给旧版 N.E.K.O 写的，就看这一页。在表里找到旧写法，换成新的。要写新插件，请从[快速开始](./quick-start)看起。

很多旧写法 `neko-plugin check` 都能找出来：

```bash
uv run neko-plugin check my_plugin
```

然后启动插件，把每个入口都用一遍，再到日志里找 `Deprecated` 和 `must be 'async def'`。怎么打开日志，见[出了问题怎么办](./cli-reference#when-something-does-not-work)。

## 已经不能用的 {#no-longer-works}

先改这些。不改的话，插件会加载不了，或者相关的那部分不会运行。

| 旧写法 | 新写法 |
| --- | --- |
| `type = "script"` | [普通插件](#package-types) |
| `type = "extension"`、`[plugin.host]`、`plugin.sdk.extension` | [router 或普通插件](#package-types) |
| `from plugin._types.result import ...` | `from plugin.sdk.plugin import Err, Ok, Result, SdkError` |
| 用普通 `def` 写的入口 | `async def`。否则每次调用都会失败，报「Entry must be 'async def'」 |
| 用普通 `def` 写的 `startup`、`freeze` 和 `unfreeze` 钩子 | `async def`。否则钩子不会运行 |
| `@message(...)` | 它永远不会运行。改成监听[对话](./sdk-reference#conversations) |
| `@hook`、`@before_entry`、`@after_entry`、`@around_entry`、`@replace_entry` | 它们永远不会运行。把代码写进入口里 |
| `self.memory` 和旧的 `MemoryClient` | [记忆](#memory) |
| `where_in`、`where_eq`、`where_contains` 等 `where_*` 方法，`get_message_plane_all` | [总线查询](#bus-queries-and-watchers) |
| 自己向 `/api/tools/register` 发 HTTP 请求 | 会被拒绝，返回 403。改用 [`@llm_tool`](./tool-calling) |
| `self.register_music_domains(...)` | 用 `push_message()` 发 [`media_allowlist_add`](./push-message#play-audio) 操作 |
| `persist_mode = "always"` 或 `"disabled"` | `"auto"` 或 `"off"`。见[冻结后仍保留的状态](./storage#state-kept-across-a-freeze) |

## 还能用，但该换了 {#still-works-but-change-it}

以后的版本可能会去掉它们。

| 旧写法 | 新写法 |
| --- | --- |
| 带 `message_type`、`content`、`delivery` 等参数的 `push_message()` | [`push_message` v2](#push-message-v2) |
| `finish()` 里的 `reply=True`、`reply=False` | `delivery="proactive"`、`delivery="silent"` |
| 没有装饰器、却被人按名字调用的方法 | 用 [`@plugin_entry`](./entries) 声明 |
| 写在 `plugin.toml` 里的 `[plugin_runtime]` 和你自己的设置 | 搬到 [`config.example.toml`](./storage#settings) |
| `[plugin_checkpoint] freeze_mode` | `[plugin_state] persist_mode` |
| `call_chain.allows()` 里的 `memory.read`、`conversations.read`、`messages.push` | 完整的[权限 id](./permissions#permission-ids) |

还有两件事，做一次就好：

- 加上 [`[permissions]`](./permissions) 表。如果你的插件已经有一张同名的表放自己的设置，把你那张改个名。
- 在 `plugin.toml` 里加上 [`[plugin.sdk]`](./plugin-toml#plugin-sdk)。

## 包类型 {#package-types}

**Script。** 改成普通插件：`plugin.toml` 里写 `type = "plugin"`，或者干脆不写 `type`，再写一个类：

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class MyPlugin(NekoPluginBase):
    @plugin_entry(id="run", description="完成原来那个脚本做的事。", llm_result_fields=["summary"])
    async def run(self, **_):
        return Ok({"summary": "脚本跑完了。"})
```

**Extension。** 删掉 `type = "extension"` 和 `[plugin.host]`，然后二选一：

- 它扩展的那个插件也是你在维护：把代码搬过去，做成一个 [router](./router)。
- 不是你在维护：把它改成独立的普通插件，需要时[调用那个插件](./sdk-reference#call-another-plugin)。

以前用到的名字，都改成从 `plugin.sdk.plugin` 导入。

## `push_message` v2 {#push-message-v2}

```python
# 旧写法
self.push_message(
    message_type="proactive_notification",
    content="下载完成了。",
    delivery="passive",
)

# 新写法
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "下载完成了。"}],
)
```

旧字段有 `message_type`、`description`、`content`、`binary_data`、`binary_url`、`mime`、`delivery`、`reply`、`unsafe` 和 `fast_mode`。用到任何一个都会出现 `DeprecationWarning`。每个字段换成什么，见 [`push_message`：从 v1 到 v2](/changelog/plugin-push-message-v2)。现在的用法见[消息推送](./push-message)。

## 总线查询和监听器 {#bus-queries-and-watchers}

| 旧写法 | 新写法 |
| --- | --- |
| `records.where_eq("type", "plugin_started")` | `records.filter(type="plugin_started")` |
| `records.where_in("source", ["a", "b"])` | `records.where(lambda record: record.source in ("a", "b"))` |
| `records.where_contains("content", "下雨")` | `records.where(lambda record: "下雨" in (record.content or ""))` |
| `records.where_regex("content", "...")` | `records.filter(content_re="...")`。还有 `type_re`、`source_re`、`plugin_id_re` |
| `records.where_gt(...)`、`where_ge`、`where_lt`、`where_le` | `records.filter(priority_min=5, since_ts=start, until_ts=end)`，或 `where(function)` |
| 用 `+`、`&`、`-`、`merge()`、`intersection()` 或 `difference()` 合并两个列表 | 在自己的代码里按记录的 id 处理 |
| `get_message_plane_all(...)` | `await self.bus.messages.get(max_count=...)`，最多 1000 条记录 |
| 在 `async def` 里写 `watcher.start()` | `await asyncio.to_thread(watcher.start)` |

用过 `where(...)` 的列表就不能监听了。完整规则见[消息总线](./sdk-reference#message-bus)。

## 记忆 {#memory}

| 以前用旧客户端做什么 | 新写法 |
| --- | --- |
| 读用户最近说的话 | `await self.bus.memory.get(bucket_id=character)` |
| 读她记得的事，得到文本 | `await self.ctx.query_memory(character, "话题")` |
| 读她记得的事，得到列表 | `await MemoryClient(self.ctx).search(target=MemoryTarget.private(character), query="话题")` |

`character` 是角色的名字，入口从 [`_ctx["lanlan_name"]`](./entries#what-your-entry-receives) 拿到它。新的 `MemoryClient` 从 `plugin.sdk.plugin` 导入，和旧的只是同名。这三种都要先声明权限。见[记忆](./sdk-reference#memory)。
