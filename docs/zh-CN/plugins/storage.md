# 设置、数据与文件

用户的设置、插件要记住的东西、插件写出的文件，各自该放在哪里。保存任何东西之前先读这一页：插件的代码目录每次更新都会整个换掉。

下面这个插件能记住一个值，重启之后还在：

```toml
# plugin.toml
[plugin.store]
enabled = true
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, unwrap


@neko_plugin
class FavoriteCityPlugin(NekoPluginBase):
    @plugin_entry(id="remember_city", description="记住用户最喜欢的城市。")
    async def remember_city(self, city: str, **_):
        unwrap(await self.store.set("favorite_city", city))
        return Ok({"saved": True})

    @plugin_entry(
        id="favorite_city",
        description="说出用户最喜欢的城市。",
        llm_result_fields=["city"],
    )
    async def favorite_city(self, **_):
        city = unwrap(await self.store.get("favorite_city", default="还没有设置"))
        return Ok({"city": city})
```

`unwrap()` 取出结果里的值，出错时抛出对应的错误。`llm_result_fields` 列出 AI 可以读的字段，见[控制 AI 看到什么](./entries#controlling-what-the-ai-sees)。

## 该用哪一种 {#which-one-to-use}

| 你想保存的 | 用什么 | 怎么开启 |
| --- | --- | --- |
| 由用户设置的值 | [`self.config`](#settings) | 在 `config.example.toml` 里写一张自己的表 |
| 插件自己会改的几个值 | [`self.store`](#key-value-store) | `[plugin.store]` |
| 需要搜索或排序的大量记录 | [`self.db`](#sqlite-database) | `[plugin.database]` |
| 插件自己的文件 | [`self.data_path()`](#files) | 不用开启 |
| 丢了可以重新生成的文件 | [`self.cache_path()`](#files) | 不用开启 |
| 给其他插件读的文件 | [`self.shared_path()`](#shared-files) | 不用开启。读的那一方要声明 `[plugin.shared]` |
| 为省内存停掉插件时，还要留住的几个属性 | [`__freezable__`](#state-kept-across-a-freeze) | `[plugin_state]` |

其中只有一种需要[权限](./permissions)：读其他插件的共享文件，需要 `system.fs:read`。

## 设置 {#settings}

设置是用户可以改的值。把它们放进一张自己的表，表名随意，只是不能用 `plugin`、`plugin_runtime`、`plugin_state`、`adapter` 和 `permissions`。默认值写在 `config.example.toml` 里，和 `plugin.toml` 放在一起：

```toml
# config.example.toml
[plugin_runtime]
enabled = true
auto_start = false

[notes]
max_per_page = 20
auto_classify = true
```

按路径读取：

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class NotesPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.max_per_page = 20

    @lifecycle(id="startup")
    async def startup(self, **_):
        await self._load_settings()

    @lifecycle(id="config_change")
    async def on_config_change(self, **_):
        await self._load_settings()

    async def _load_settings(self):
        self.max_per_page = await self.config.get_int("notes.max_per_page", default=20)

    @plugin_entry(
        id="page_size",
        description="告诉用户一页能放多少条笔记。",
        llm_result_fields=["max_per_page"],
    )
    async def page_size(self, **_):
        return Ok({"max_per_page": self.max_per_page})
```

用户在插件详情页的**设置**里修改。点**保存**之后，运行中的插件用的还是旧值。要让它拿到新值，有两种办法：

- **保存并重载**或**现在重载**会重启插件。
- **热更新**把新值发给运行中的插件，并调用你的 [`config_change`](./decorators#when-settings-change) 钩子。没写这个钩子的话，页面还是会让用户重载。

### 一个值从哪里来 {#where-a-value-comes-from}

设置由三层合并而成，后面的覆盖前面的：

1. `plugin.toml`
2. 用户的那一份，也就是插件[数据目录](#files)里的 `config/plugin.toml`
3. 当前的配置方案。它是另一个文件，只存改动过的值。在插件详情页点**保存**，写的就是这里

用户的那一份只生成一次：第一次启动之前，从 `config.example.toml` 复制过来；没有这个文件，就从 `plugin.toml` 生成。此后 N.E.K.O 不会再覆盖它。所以：

- 在 `config.example.toml` 里加的新默认值，已经装了这个插件的人拿不到。所以代码里也要始终传 `default`。
- 开发时改了 `config.example.toml`，看起来会像没生效。删掉插件[数据目录](#files)里的 `config` 文件夹，再重载插件就好。注意，你在插件详情页保存过的设置也会一起删掉。
- `[plugin]` 和 `[permissions]` 始终以 `plugin.toml` 为准。`self.config` 返回的内容里没有 `[permissions]`。

### `self.config` 的方法 {#methods-of-self-config}

所有方法都是 `async`，直接返回值，不包在 `Result` 里。出错时抛出 `SdkError`。每个方法都接受 `timeout=`，默认 5 秒，修改配置方案的方法默认 10 秒。

| 调用 | 作用 |
| --- | --- |
| `get(path, default=None)` | 按用点分隔的路径取值，比如 `"notes.max_per_page"`。路径不存在时返回默认值 |
| `get_bool`、`get_int`、`get_str`（参数相同） | 同上，值的类型不对时抛出异常。`get_int` 不接受 `1.5` |
| `require(path)` | 取值。路径不存在时抛出异常 |
| `dump()` | 全部设置，一个 dict |
| `update({"notes": {"max_per_page": 50}})` | 把改动合并进用户的那一份 |
| `set("notes.max_per_page", 50)` | 写入一个值。传 dict 会替换整张表 |
| `base_dump()`、`base_get(path, default=None)` | 用户的那一份，不含配置方案 |
| `profile_list()`、`profile_active()`、`profile_get(name)`、`profile_effective(name)`、`profile_state()` | 读取配置方案 |
| `profile_create(name, initial=None, make_active=False)`、`profile_update(name, patch)`、`profile_delete(name)`、`profile_activate(name)`、`profile_ensure_active(name, initial=None)` | 修改配置方案 |

`update()` 和 `set()` 不会触发 `config_change`，优先级也低于配置方案：如果用户在插件详情页保存过同一项设置，你写的新值就不起作用。插件自己要改的值，请放进[键值存储](#key-value-store)。

这些值写在 TOML 文件里。TOML 没有空值，所以传 `None` 会报错。

设置以明文保存，密码和 API 密钥也不例外。

`PluginSettings` 和 `SettingsField` 只是供你自己使用的 Pydantic 基类。N.E.K.O 不会往里面填值，也不会根据它们生成表单。

## 设置表单 {#settings-form}

每个插件的**设置**里都有一张表单。你什么都不做时，它显示原始键名，并根据当前的值猜该用哪种控件。在 `plugin.toml` 旁边放一个 `config.schema.json`，就能给字段加上名称、说明、取值范围和翻译：

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
    "notes": {
      "type": "object",
      "title": "笔记",
      "properties": {
        "max_per_page": {
          "type": "integer",
          "title": "每页笔记数量",
          "x-title-i18n": { "en": "Notes per page", "zh-CN": "每页笔记数量" },
          "description": "一页最多放多少条笔记。",
          "minimum": 1,
          "maximum": 100,
          "default": 20
        },
        "sort_order": {
          "type": "string",
          "title": "排序方式",
          "enum": ["newest", "oldest"]
        },
        "api_key": {
          "type": "string",
          "title": "API 密钥",
          "writeOnly": true
        }
      }
    }
  }
}
```

| 关键字 | 对表单的影响 |
| --- | --- |
| `type` | `string`、`number`、`integer`、`boolean`、`object`、`array` 之一。决定用哪种控件 |
| `title`、`description` | 名称和说明文字。原始键名仍会显示在名称旁边 |
| `x-title-i18n`、`x-description-i18n` | 同上，按语言分别写。查找顺序：用户的语言、它的基础语言、`en-US`、`en`、表里的第一条文本，最后是 `title` 或 `description` |
| `properties` | 对象的字段。还没有值的字段也会显示，用户编辑后才写入 |
| `additionalProperties` | 键名事先不知道时，用来描述这些值的 schema |
| `items` | 一个 schema，用于数组的所有元素 |
| `enum` | 下拉框。可以是字符串、数字或布尔值，至少一个 |
| `minimum`、`maximum` | 数字字段的上下限 |
| `maxLength` | 文本字段的长度上限 |
| `readOnly` | 用户不能编辑这个字段和它里面的任何内容 |
| `writeOnly` | 只能和 `type: "string"` 一起用，显示成密码框。它只在屏幕上遮住值，文件里仍是明文 |
| `default` | 用户新增字段或数组元素时的初始值。它不是这项设置的默认值 |

表单只管显示，不会替你检查读到的值：`required`、`pattern`、`$ref`、`oneOf` 之类都不起作用，用户也可以直接改文件。请在代码里自己检查。

文件必须是 UTF-8 编码的 JSON，最外层是 `"type": "object"`，最大 256 KiB，最多嵌套 32 层。文件有问题时，页面会给出警告并改用普通表单。如果你给安装包写了 [`include` 列表](./cli-reference#what-goes-into-a-package)，记得把这个文件加进去。

## 键值存储 {#key-value-store}

```toml
[plugin.store]
enabled = true
```

```python
unwrap(await self.store.set("last_run", {"at": "2026-01-31", "count": 3}))
last_run = unwrap(await self.store.get("last_run", default={}))
```

所有方法都是 `async`，返回 [`Result`](./sdk-reference#which-calls-raise)。

| 方法 | `Ok` 里的值 |
| --- | --- |
| `get(key, default=None)` | 存的值，没有则是默认值 |
| `set(key, value)` | `None` |
| `delete(key)` | 键原本存在时为 `True` |
| `exists(key)` | `True` 或 `False` |
| `keys(prefix="")` | 排好序的键列表。匹配前缀时，`a` 到 `z` 不分大小写 |
| `count()` | 键的数量 |
| `dump()` | 全部的值，一个 dict |
| `clear()` | 删掉了多少个键 |

- 键是非空字符串。
- 值只能是 JSON 能表示的类型：`None`、`str`、`int`、`float`、`bool`、`list`，以及键为字符串的 `dict`。`tuple`、`set`、`datetime` 会得到 `Err`。
- **没写 `[plugin.store]` 时，什么都不会保存，也不会报错。** `set()` 照样返回 `Ok`，`get()` 返回默认值。值莫名消失时，先查这里。

## SQLite 数据库 {#sqlite-database}

```toml
[plugin.database]
enabled = true
name = "plugin.db"   # 可选；写成带文件夹的路径，插件会起不来
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry, unwrap


@neko_plugin
class NotebookPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        async with unwrap(await self.db.session()) as session:
            await session.execute(
                "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, title TEXT NOT NULL)"
            )
            await session.commit()

    @plugin_entry(id="add_note", description="用给定的标题保存一条笔记。")
    async def add_note(self, title: str, **_):
        async with unwrap(await self.db.session()) as session:
            await session.execute("INSERT INTO notes (title) VALUES (?)", (title,))
            await session.commit()
        return Ok({"saved": True})

    @plugin_entry(
        id="find_notes",
        description="按标题里的词查找已保存的笔记。",
        llm_result_fields=["titles"],
    )
    async def find_notes(self, word: str, **_):
        async with unwrap(await self.db.session()) as session:
            cursor = await session.execute(
                "SELECT title FROM notes WHERE title LIKE ? ORDER BY id DESC LIMIT 20",
                (f"%{word}%",),
            )
            rows = cursor.fetchall()
        return Ok({"titles": "；".join(row["title"] for row in rows) or "没有找到笔记。"})
```

- `session()` 返回 `Result`。数据库没有开启时是 `Err`。
- `execute()` 执行一条语句，返回普通的 `sqlite3` 游标。`commit()` 和 `rollback()` 也是 `async`。SQL 出错时，它们会抛出 `sqlite3.Error`。
- **记得调用 `commit()`。** 离开 `async with` 代码块时连接就关闭了，没提交的改动会丢失。
- 值一律用参数（`?`）传入，不要拼接字符串。
- `self.db.kv` 有[键值存储](#key-value-store)的全部方法，只少了 `dump()`，值存在这个数据库文件里。和键值存储一样，数据库没有开启时，它什么都不保存，也不提示。

## 文件 {#files}

| 调用或属性 | 目录 | 用途 |
| --- | --- | --- |
| `self.data_path("a", "b.json")` | `<数据根目录>/plugins/<插件 id>/data/` | 不能丢的文件 |
| `self.cache_path("preview.png")` | `<数据根目录>/plugins/<插件 id>/cache/` | 丢了可以重新生成的文件 |
| `self.plugin_dir` | 插件的代码目录 | 读取随插件发布的文件。绝不要往这里写 |
| `self.storage_dir` | `<数据根目录>/plugins/<插件 id>/` | `config/`、`data/`、`cache/` 都在这个目录下 |
| `self.runtime_config_path` | 上面那个目录里的 `config/plugin.toml` | 用户的那一份设置 |

这些方法只拼出路径，文件夹要自己创建。读写文件会阻塞事件循环，请放到线程里做：

```python
import asyncio
import json


async def save_report(self, report: dict) -> None:
    path = self.data_path("reports", "latest.json")

    def write() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    await asyncio.to_thread(write)
```

`data_path()` 和 `cache_path()` 不会拦下名字里的 `..`。来自用户或模型的文字，没检查过就不要当文件名用。

这里只放普通的文件和文件夹，不要放链接。只要有一个符号链接或目录联接（虚拟环境、`node_modules` 里都有），用户就没法移动数据目录。

用户没有移动过的话，数据根目录在这里：

| 系统 | 目录 |
| --- | --- |
| Windows | `%LOCALAPPDATA%\N.E.K.O` |
| macOS | `~/Library/Application Support/N.E.K.O` |
| Linux | `~/.local/share/N.E.K.O` |

更新、降级、卸载插件，都不会动设置、数据和缓存。它们跟着插件的 `id` 走：换了 `id`，插件就从零开始。

## 共享文件 {#shared-files}

每个插件都可以放出一些文件给其他插件读。文件所属的插件这样写：

```python
cities = self.shared_path("cities.json")
cities.parent.mkdir(parents=True, exist_ok=True)
cities.write_text('["Kyoto"]', encoding="utf-8")
```

要读的插件在自己的 `plugin.toml` 里写上对方的 id：

```toml
[plugin.shared]
reads = ["weather"]
```

```python
cities = self.shared_path_of("weather", "cities.json")
```

目录是 `<数据根目录>/plugin_shared/<插件 id>/`。id 里有些字符在这里的写法不一样，所以路径一律从这两个方法取。

两个方法出错时都抛出 `SdkError`，看它的 `code`：

| `code` | 含义 |
| --- | --- |
| `shared_not_declared` | `[plugin.shared] reads` 里没有对方插件的 id |
| `shared_bad_path` | 路径跑到了共享目录外面，比如用了 `..` |

- 这只是约定，不是保护。任何插件都能读写这些文件。不要把密钥放在这里，对其他插件的文件也只读不写。
- 写文件的插件卸载之后，文件还在。
- 文件可能还不存在，读之前先检查。
- 和自己的目录一样：不要放符号链接和目录联接。

## 冻结后仍保留的状态 {#state-kept-across-a-freeze}

[按需启动](./runtime-model#start-on-demand)的插件，没人用的时候可以停掉，这叫冻结。内存里的东西会全部丢失，只有列在 `__freezable__` 里的属性会留下：

```toml
# plugin.toml
[plugin_state]
backend = "file"
persist_mode = "auto"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class CounterPlugin(NekoPluginBase):
    __freezable__ = ["count"]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.count = 0

    @plugin_entry(
        id="count_up",
        description="计数加一，并告诉用户现在是几。",
        llm_result_fields=["count"],
    )
    async def count_up(self, **_):
        self.count += 1
        return Ok({"count": self.count})
```

N.E.K.O 在 `__init__` 之后、你的 `startup` 钩子之前，把保存的值写回去。不要在 `startup` 里重置它们。

| 键 | 取值 | 效果 |
| --- | --- | --- |
| `backend` | `"file"` | 存在插件的数据目录里 |
| | `"memory"` | 只在进程运行期间保留，冻结或重启后就没了 |
| | `"off"`（默认） | 其他项怎么设都不保存 |
| `persist_mode` | `"auto"` | 入口或聊天工具每次调用返回后都保存，返回 `Err` 也算 |
| | `"manual"` | 只在标了 `@plugin_entry(persist=True)` 的入口调用后保存 |
| | `"off"`（默认） | 调用后不保存 |

- 不管 `persist_mode` 是什么，冻结时都会保存一次。`"auto"` 还能应付崩溃和重启。
- 保存的状态恢复之后立刻删除，到下次保存时再写入。如果插件在那之前停了，这些值就没了。
- 在 `"auto"` 模式下，`@plugin_entry(persist=False)` 让某个入口不触发保存。模式是 `"off"` 时，`persist` 不起作用。
- 抛出异常或超时的调用不会触发保存，定时器也不会。
- 配置里没写 `persist_mode` 时，由类属性 `__persist_mode__` 决定模式。
- `backend` 写成其他值，插件会起不来。
- 能列进去的属性，值可以是 JSON 能表示的类型，也可以是 `datetime`、`date`、`timedelta`、`set`、`frozenset`、`Path` 和 `Enum`。`tuple` 恢复后会变成 `list`。只要有一个值存不了，这一次就全都不保存，插件日志里会有警告。

这个功能只适合保存少量工作状态。用户不想丢的东西，请放进[键值存储](#key-value-store)。
