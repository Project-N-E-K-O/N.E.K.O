# plugin.toml 参考

`plugin.toml` 的每张表、每个键都能在这里查到。每个键只写一行，想看详细说明就点链接。

## 一份完整的例子 {#a-complete-example}

插件有两个配置文件。`plugin.toml` 说明这个插件是什么，用户不会去改它：

```toml
[plugin]
id = "smart_notes"
name = "智能笔记"
version = "1.2.0"
entry = "plugin.plugins.smart_notes:SmartNotesPlugin"
description = "管理用户的笔记：搜索、新建、按文件夹归类。"
short_description = "搜索、新建和归类用户的笔记。"
keywords = ['\bnotes?\b', "memo", "笔记", "メモ"]

[plugin.author]
name = "Alice"

[plugin.sdk]
recommended = ">=0.1.0,<0.2.0"
supported = ">=0.1.0,<0.3.0"

[plugin.store]
enabled = true

[plugin.models.sorting]
label = "把笔记归类到文件夹"

[[plugin.ui.panel]]
id = "main"
title = "智能笔记"
entry = "ui/panel.tsx"

[permissions.ask]
"plugin_sdk.models:invoke" = { reason = "把新笔记归类到文件夹" }
```

旁边的 `config.example.toml` 放用户可以改的默认值：

```toml
[plugin_runtime]
enabled = true
auto_start = false

[notes]
max_per_page = 20
```

`config.example.toml` 只在第一次启动前复制一次。之后再改它，你的用户拿不到，你自己那一份也不会变。见[一个值从哪里来](./storage#where-a-value-comes-from)。

`config.example.toml` 里不能有 `[plugin]`。它的那些表写在 `plugin.toml` 里也有效，只是 `neko-plugin check` 会对 `[plugin_runtime]` 和与插件 id 同名的表给出警告。

## 全部的表 {#all-tables}

| 表 | 用来做什么 | 在哪里说明 |
|---|---|---|
| [`[plugin]`](#plugin) | id、名称、版本、入口类、给 Agent 看的文字 | 本页 |
| [`[plugin.author]`](#plugin-author) | 谁写的 | 本页 |
| [`[plugin.sdk]`](#plugin-sdk) | 支持哪些 SDK 版本 | 本页 |
| [`[plugin.i18n]`](#plugin-i18n) | 翻译 | 本页 |
| [`[[plugin.dependency]]`](#plugin-dependency) | 依赖哪些其他插件 | 本页 |
| [`[[plugin.entries]]`](#plugin-entries) | 覆盖某个入口对外公布的信息 | 本页 |
| [`[plugin.toolbar]`](#plugin-toolbar) | 点聊天工具栏上的插件按钮时做什么 | 本页 |
| [`[plugin.ui]`](#plugin-ui) | 面板和使用说明 | [Hosted UI](./hosted-ui) |
| [`[plugin.store]`、`[plugin.database]`、`[plugin.shared]`、`[plugin.config_profiles]`](#data-and-settings) | 数据和设置 | [设置、数据与文件](./storage) |
| [`[plugin_state]`](#data-and-settings) | 冻结后仍保留的属性 | [设置、数据与文件](./storage#state-kept-across-a-freeze) |
| [`[plugin.models.<usage>]`](#plugin-models-usage) | 要调用的 AI 模型 | [调用 AI 模型](./models) |
| [`[plugin.service]`](#plugin-service) | 插件自带的本地 Web 服务 | [本地 HTTP 服务](./static-ui#local-http-service) |
| [`[plugin.safety]`](#plugin-safety) | 事件循环上的阻塞调用 | [事件循环和阻塞调用](./runtime-model#event-loops-and-blocking-calls) |
| [`[plugin_runtime]`](#plugin-runtime) | 启动、超时、隔离 | [插件怎么运行](./runtime-model) |
| [`[permissions]`](#permissions) | 要向用户申请什么 | [权限](./permissions) |
| [`[adapter]`](#adapter) | 只用于适配器 | [适配器](./advanced) |
| [其他任何表](#your-own-tables) | 你自己的设置 | [设置、数据与文件](./storage#settings) |

`plugin.toml` 的这些表里出现不认识的键，`neko-plugin check` 会报出来，`[adapter]` 除外。顶层的表名写错了，比如 `[plugin_runtme]`，它不会报：那会被当成你自己的表。

有两样东西在 `pyproject.toml` 里设置，不在这里：[Python 包](./project-python-packages)，以及[安装包里有什么](./cli-reference#what-goes-into-a-package)。

## `[plugin]` {#plugin}

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `id` | 字符串 | 必填 | 唯一的 id。可用字母、数字、`_` 和 `-`。要发布到市场的话：以小写字母开头，之后只用 `a-z`、`0-9`、`_`，最多 100 个字符 |
| `name` | 字符串 | 必填 | 显示给用户的名称 |
| `version` | 字符串 | 必填 | `X.Y.Z`，后面可以再跟别的文字。发布到市场时最多 50 个字符 |
| `entry` | 字符串 | 必填 | 插件类的位置，写成 `module.path:ClassName`，通常是 `plugin.plugins.<id>:ClassName` |
| `type` | `"plugin"`、`"adapter"` | `"plugin"` | 只有[适配器](./advanced)才写 `"adapter"` |
| `description` | 字符串 | 空 | 插件做什么。用户和 Agent 都会读 |
| `short_description` | 字符串 | 由 `description` 生成 | 给 Agent 看的一句话，最多用到 150 token |
| `keywords` | 字符串列表 | 空 | 匹配规则，匹配上了 Agent 就会考虑这个插件 |
| `passive` | 布尔 | `false` | `true`：Agent 从不挑选这个插件 |
| `dependencies` | 字符串列表 | 空 | [依赖的插件](#plugin-dependency)的 id，不是 Python 包 |
| `previous_ids` | 字符串列表 | 空 | 这个插件以前用过的 id |
| `isolation` | `"auto"`、`"dedicated"` | `"auto"` | `"dedicated"`：始终使用独立进程。见[插件在哪里运行](./runtime-model#where-your-plugin-runs) |

- **第一次发布之后就不要再改 `id`。** 用户的设置和数据都属于这个 id。换了 id 就是一个全新的插件，什么数据都没有。`previous_ids` 不会搬动任何东西，它的作用只有一个：旧 id 的插件还装着时，拒绝安装新的。
- `entry` 指的是 N.E.K.O 要加载的类。这个类继承 `NekoPluginBase`，并带有 `@neko_plugin`。不要和你写给 [`@plugin_entry`](./entries) 的 id 弄混。

### `description`、`short_description` 和 `keywords` 怎么用 {#how-description-short-description-and-keywords-are-used}

角色把一件事交给 Agent 时，Agent 会读这些文字。

- **`description`**：Agent 挑选插件和入口时读。写清插件做什么、什么时候该用它。
- **`short_description`**：装的插件太多、Agent 要先粗选一轮时读。把最重要的词放在最前面，因为在某些模型设置下只读前 24 个 token。如果你没写它，而 `description` 又超过 150 token，N.E.K.O 会让小模型写一份，这要花用户一次模型请求。
- **`keywords`**：正则表达式，在文字的任何位置都能匹配，不分大小写。所以 `"air"` 也会匹配到「repair」。只想匹配整个单词，就用单引号写成 `'\bair\b'`。中文和日文的词不要用 `\b`：词与词之间没有空格，很少能匹配上。匹配到的插件会进入候选名单，但不保证会被调用。

Agent 怎么挑选和调用入口，见[入口与参数](./entries#how-the-agent-calls-an-entry)。

## `[plugin.author]` {#plugin-author}

| 键 | 类型 | 含义 |
|---|---|---|
| `name` | 字符串 | 显示在插件详情页上 |
| `email` | 字符串 | 用户把鼠标移到名字上时显示；没写名字时直接显示它 |

`url` 可以写，但不会显示在任何地方。

## `[plugin.sdk]` {#plugin-sdk}

| 键 | 类型 | 含义 |
|---|---|---|
| `supported` | 字符串 | 插件支持的版本 |
| `untested` | 字符串 | 另外还允许运行的版本。N.E.K.O 会在日志里写一条警告 |
| `recommended` | 字符串 | 测试最充分的版本。超出范围只在日志里警告 |
| `conflicts` | 字符串列表 | 绝不能在这些版本上运行，即使别的键允许 |

当前的 SDK 版本是 `0.1.0`。范围写成 `">=0.1.0,<0.2.0"` 这样。

写了 `supported`，而当前版本既不在 `supported` 也不在 `untested` 里，插件就不会加载。`supported`、`untested` 或 `conflicts` 里有读不懂的范围，结果也一样。没有这张表时，`neko-plugin check` 会给出警告。

## `[plugin.i18n]` {#plugin-i18n}

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `default_locale` | 字符串 | `"en"` | 没有用户所用语言的文本时，改用哪种语言 |
| `locales_dir` | 字符串 | `"i18n"` | 放语言文件的文件夹，每种语言一个 JSON。写相对路径，必须在插件文件夹内 |

默认值合适的话，这张表可以不写。文件名是 `en.json`、`zh-CN.json` 这样。有三个键用来翻译插件在插件管理器里的名称和说明。键名要像下面这样写全，嵌套的对象不会被读取：

```json
{
  "plugin.name": "智能笔记",
  "plugin.description": "管理你的笔记：搜索、新建、按文件夹归类。",
  "plugin.short_description": "搜索、新建和归类你的笔记。"
}
```

Agent 也会读这些翻译，用的是 N.E.K.O 当前设置的语言。所以要和 `plugin.toml` 里的文字一样认真写。

查找文本的顺序是：用户的语言（`pt-BR`）、它的基础语言（`pt`）、`zh-CN`（用户用的是其他中文变体时）、`default_locale`、`en`。这些文件里都没有对应的键时，才用 `plugin.toml` 里的文字。你自己的键怎么用，见[多语言文本](./sdk-reference#text-in-several-languages)。

## `[[plugin.dependency]]` {#plugin-dependency}

你的插件依赖另一个插件时，通常写一个 id 列表就够了：

```toml
[plugin]
dependencies = ["weather"]
```

要限定版本，就给每个插件写一个 `[[plugin.dependency]]` 块：

```toml
[[plugin.dependency]]
id = "weather"
untested = ">=1.0.0,<3.0.0"
recommended = ">=1.2.0,<2.0.0"
```

| 键 | 类型 | 含义 |
|---|---|---|
| `id` | 字符串 | 这个插件必须已安装并启用，不要求正在运行 |
| `providers` | 字符串列表 | 和 `id` 类似，但列出的插件有一个就行 |
| `entry` | 字符串 | 必须有正在运行的插件提供这个入口：`"entry_id"` 或 `"plugin_id:entry_id"` |
| `custom_event` | 字符串 | 必须有正在运行的插件提供这个自定义事件：`"type:id"` 或 `"plugin_id:type:id"`。不能和 `entry` 一起用 |
| `untested` | 字符串 | **必填**，写了 `conflicts = true` 时除外。你接受的版本 |
| `supported` | 字符串 | 另外还接受的版本 |
| `recommended` | 字符串 | 超出范围只在日志里警告 |
| `conflicts` | 字符串列表，或 `true` | 不接受的版本。`true` 要和 `id` 一起写：那个插件已安装并启用时，你的插件不启动 |

每个块都要有 `id`、`providers`、`entry`、`custom_event` 中的一个。用 `entry` 时，如果提供它的插件正在[待命](./runtime-model#start-on-demand)，会先把它启动起来。只要有一样不满足，你的插件就不会启动，错误是 `PLUGIN_DEPENDENCY_CHECK_FAILED`，并附上原因。怎么使用那个插件，见[调用其他插件](./sdk-reference#call-another-plugin)。

## `[[plugin.entries]]` {#plugin-entries}

很少用到。写一个这样的块，不改代码就能改变 N.E.K.O 对外公布的某个入口的信息：

```toml
[[plugin.entries]]
id = "search"
description = "按关键词搜索用户的笔记。"
timeout = 60
```

- `id` 是已有入口的 id，或者插件类里某个普通方法的名字。这样的普通方法，其他插件调用不了。想让它们能调用，请改用 [`@plugin_entry`](./entries)。
- 可以设置 `name`、`description`、`input_schema`、`timeout`、`metadata`、`llm_result_fields`、`llm_result_schema`、`quick_action` 和 `quick_action_config`，含义和 [`@plugin_entry`](./entries#options-of-plugin-entry) 里的相同。没写的键沿用装饰器里的值。
- 装饰器也设了 `timeout` 时，以较短的为准。
- `output_schema`、`strict_output`、`permissions` 和 `persist` 写在这里不起作用，请写在装饰器上。
- 写成 `[plugin.entries.search]` 不起作用。最多允许 1024 个块。

## `[plugin.toolbar]` {#plugin-toolbar}

用户可以把你的插件固定到聊天工具栏。这张表用来建议点按钮时做什么：

```toml
[plugin.toolbar]
default_action = "entry"
entry_id = "new_note"
motif = "envelope-heart"
```

| 键 | 类型 | 含义 |
|---|---|---|
| `default_action` | 字符串 | 下表中的一个值，默认 `"auto"` |
| `entry_id` | 字符串 | 只和 `"entry"` 一起用，这时必填。这个入口不能有必填参数，不需要加 `@quick_action` |
| `motif` | 字符串 | 按钮上的图案 |

| `default_action` | 点一下会 |
|---|---|
| `"auto"` | 按顺序看下面三种，用插件具备的第一种 |
| `"quick_actions"` | 显示插件的 [`@quick_action`](./decorators#quick-action) 入口 |
| `"panel"` | 打开它的面板 |
| `"toggle"` | 开启或关闭插件 |
| `"entry"` | 运行一个入口 |

始终以用户自己的选择为准。插件做不到你建议的事时，比如写了 `"panel"` 却没有面板，按钮就按 `"auto"` 处理。只要有一个键或值写错，整张表都会被忽略。

可用的图案：`daimao`、`cat-bell`、`fish-cookie`、`yarn-ball`、`sleepy-cat`、`cat-teacup`、`cat-alarm`、`orbit-bridge`、`ears-hoops`、`heart-wings`、`crystal-wand`、`cloud-moon`、`crescent-lantern`、`sakura-blossom`、`ribbon`、`envelope-heart`、`paper-plane`、`four-leaf-clover`、`strawberry-cake`、`sunny-umbrella`、`music-note`、`retro-gamepad`、`cat-headphones`、`pocket-camera`、`star-loupe`、`magic-potion`、`paw`、`open-grimoire`、`hairpin`、`tail-star`。

## `[plugin.ui]` {#plugin-ui}

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `enabled` | 布尔 | `true` | `false` 会隐藏下面声明的所有面板和使用说明 |
| `expose_legacy_static_panel` | 布尔 | `true` | `false` 会隐藏为[静态页面](./static-ui#register-a-static-page)自动生成的面板 |

每个 `[[plugin.ui.panel]]`、`[[plugin.ui.guide]]` 或 `[[plugin.ui.docs]]` 块添加一个页面：

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `entry` | 字符串 | 必填 | 插件文件夹里的文件。HTML 页面必须放在 `static/` 里。`mode = "service"` 时写的是服务的路径，默认 `"/"` |
| `id` | 字符串 | 取自文件名，取不到则为 `"main"` | 页面的 id |
| `title` | 字符串，或 `{ "$i18n" = "key", default = "..." }` | 同 `id` | 显示给用户的标题 |
| `mode` | `"hosted-tsx"`、`"markdown"`、`"static"`、`"service"` | 由扩展名决定：`.tsx`、`.md`、`.html` | 页面怎么显示。`"service"` 只能用于面板 |
| `context` | 字符串 | 同 `id` | 由哪个 `@ui.context` 方法给页面提供数据 |
| `permissions` | 字符串列表 | 面板：`state:read`、`config:read`、`action:call`。其他：`state:read` | 页面可以做什么。和 [`[permissions]`](#permissions) 不是一回事 |

写了 `permissions`，你的列表就会替换掉默认值。`file:download` 和 `document:parse` 从不默认开启。`config:write`、`logs:read` 和 `runs:read`，以及 `open_in`、`url`、`ui_path` 和 `available` 这几个键，可以写，但不起作用。例子见 [Hosted UI](./hosted-ui)。

## 数据和设置 {#data-and-settings}

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `[plugin.store].enabled` | 布尔 | `false` | 开启 [`self.store`](./storage#key-value-store) |
| `[plugin.database].enabled` | 布尔 | `false` | 开启 [`self.db`](./storage#sqlite-database) |
| `[plugin.database].name` | 字符串 | `"plugin.db"` | 数据库的文件名，不带文件夹 |
| `[plugin.shared].reads` | 字符串列表 | 空 | 你要读哪些插件的[共享文件](./storage#shared-files)，写它们的 id |
| `[plugin.config_profiles].files` | 表 | 无 | 配置方案的名字和对应的 TOML 文件。配置方案会覆盖[设置](./storage#settings)，里面不能有 `[plugin]` |
| `[plugin.config_profiles].active` | 字符串 | 无 | 当前使用的配置方案 |
| `[plugin_state].backend` | `"file"`、`"memory"`、`"off"` | `"off"` | [保存的属性](./storage#state-kept-across-a-freeze)放在哪里 |
| `[plugin_state].persist_mode` | `"auto"`、`"manual"`、`"off"` | 类属性 `__persist_mode__`，没有则为 `"off"` | 每次入口调用后都保存，只在 `persist=True` 的入口调用后保存，或者调用后不保存 |

`backend` 写成其他值，插件会启动失败。`persist_mode` 写成其他值，运行时会忽略。写在 `plugin.toml` 里时 `neko-plugin check` 会报错误，写在 `config.example.toml` 里时不会。

## `[plugin.models.<usage>]` {#plugin-models-usage}

插件调用 AI 模型的每种用途，各写一张表。用户可以给每种用途选一个模型。`<usage>` 是你取的名字：以小写字母开头，之后用 `a-z`、`0-9`、`_`，最多 64 个字符。

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `label` | 字符串 | 必填 | 显示给用户的名称，最多 256 个字符 |
| `description` | 字符串 | 空 | 给用户的说明，最多 2048 个字符 |
| `required` | 布尔 | `true` | 插件是否离不开它 |
| `capabilities` | 字符串列表 | `["text"]` | 模型必须具备的能力：`text`、`image_input`、`tool_calling`、`streaming` |

写了其他键会报错。还要声明权限 `plugin_sdk.models:invoke`。怎么调用模型，见[调用 AI 模型](./models)。

## `[plugin.service]` {#plugin-service}

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `enabled` | 布尔 | `false` | 插件在自己的进程里提供 HTTP 服务 |
| `websocket` | 布尔 | `false` | 也允许 WebSocket 连接 |

还要在 `require` 下声明权限 `system.network:listen`。见[本地 HTTP 服务](./static-ui#local-http-service)。

## `[plugin.safety]` {#plugin-safety}

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `sync_call_in_handler` | `"warn"`、`"reject"` | `"warn"` | 在事件循环上发起阻塞的 SDK 调用时，只在日志里警告，还是抛出 `RuntimeError` |

## `[plugin_runtime]` {#plugin-runtime}

这张表写在 `config.example.toml` 里。

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `enabled` | 布尔 | `true` | `false`：插件处于停用状态，直到用户启动它 |
| `auto_start` | 布尔 | `false` | 随 N.E.K.O 一起启动。见下文 |
| `timeout` | 大于 0、不超过 300 的数 | `10` | 插件[启动](./runtime-model#timeouts)最多可以花多少秒 |
| `startup_failure` | `"warn"`、`"fail"`、`"ignore"` | `"warn"` | `startup` 钩子抛出异常时怎么办。依次是：继续运行并把这次启动标为降级、停止、只记日志 |
| `activation` | `"always"`、`"on_demand"` | `"always"` | `"on_demand"`：有入口被调用时才启动。对不少插件无效，比如有 TSX 面板或聊天工具的。见[按需启动](./runtime-model#start-on-demand) |
| `idle_freeze_seconds` | 整数，10 到 86400 | 无 | 只和 `"on_demand"` 一起用：空闲这么多秒后再停下。不写就一直运行 |
| `isolation` | `"auto"`、`"dedicated"` | `"auto"` | 和 [`[plugin]`](#plugin) 里的相同。两处只要有一处写了 `"dedicated"`，就以它为准 |

`enabled` 和 `auto_start` 只是建议，以用户的选择为准。不管你在这里写什么，刚装好的插件都不会自己启动。要由用户通过**用这个插件**或**更多 > 开机自动启动**来开启。这个选择在更新后保留，卸载插件后清除。

## `[permissions]` {#permissions}

```toml
[permissions.require]
"system.network:connect" = { reason = "查询天气", hosts = ["api.example.com"] }

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "按你常住的城市给出天气预报" }
```

| 单项权限的键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `reason` | 字符串，或者按语言分别写文本的表 | 必填 | 显示给用户 |
| `hosts` | 字符串列表 | 无 | 只用于 `system.network:connect`。显示给用户 |
| `background` | 布尔 | `false` | 只能写在 `ask` 下：用户没在使用插件时也会用到 |
| `background_reason` | 同 `reason` | `background = true` 时必填 | 为什么要在后台用 |

全部权限 id，以及用户会看到什么，见[权限](./permissions)。

## `[adapter]` {#adapter}

只用于 `type = "adapter"`。

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `mode` | `"gateway"` | 无 | 仅作说明，可以不写 |
| `priority` | 整数 | `0` | 适配器先于其他插件启动，数字小的在前 |

## 你自己的表 {#your-own-tables}

上面没列出来的表都归你，用来放自己的设置。默认值写在 `config.example.toml` 里：

```toml
[notes]
max_per_page = 20
```

```python
max_per_page = await self.config.get_int("notes.max_per_page", default=20)
```

想给用户一张带名称和取值范围的表单，见[设置表单](./storage#settings-form)。
