# 插件概览

插件给 N.E.K.O 添新本事：角色聊天时能用的工具、由她开口说的提醒、应用里的一个面板。这一页讲插件由什么组成，以及接下来该看哪一页。

## 选你的起点 {#pick-your-path}

| 你的情况 | 从这里开始 |
| --- | --- |
| 不写代码，或者想让 AI 编程工具来写 | [用 AI 零基础做插件](./coding-agents) |
| 自己写 Python | [快速开始](./quick-start)，需要 N.E.K.O 源码 |
| 已经会基础，只想查某个主题 | [下面的表](#i-want-to) |
| 手上有给旧版 N.E.K.O 写的插件 | [迁移旧插件](./migration-v0.9) |
| 插件写于 2026 年 11 月中之前 | [插件作者须知：本体变更记录](/zh-CN/changelog/plugin-host-changes)：本体改了什么、你的插件要不要改 |

::: tip 插件是 2026 年 11 月中之前写的？
那之后本体改了不少：推送、生命周期钩子、权限、共享进程等。[插件作者须知：本体变更记录](/zh-CN/changelog/plugin-host-changes)开头就是一张「必须改」自查表。
:::

发布之前先读[最佳实践](./best-practices)，里面有必须遵守的规则和一份检查清单。

如果你自己就是 AI 编程工具，先读插件目录里的 `AGENTS.md`。每次新建插件，N.E.K.O 都会写好这个文件。

## 插件是什么 {#what-a-plugin-is}

插件是一个小型 Python 项目。刚开始只需要关心两个文件：

```text
hello_world/
├── plugin.toml   # 插件是什么：ID、名称、版本、Python 类
└── __init__.py   # 插件做什么
```

下面这个 `plugin.toml` 加上这个 `__init__.py`，就是一个完整的插件：

```toml
[plugin]
id = "hello_world"
name = "Hello World"
description = "按名字跟人打招呼。"
version = "0.1.0"
type = "plugin"
entry = "plugin.plugins.hello_world:HelloWorldPlugin"

[plugin.sdk]
supported = ">=0.1.0,<0.3.0"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloWorldPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="打招呼", description="跟指定的人打个招呼")
    async def hello(self, name: str = "世界", **_):
        return Ok({"message": f"你好，{name}！"})
```

这些文件不用手写。`neko-plugin init` 和插件工坊的**新建插件**按钮都会替你生成，还会一并建好测试、给 AI 编程工具看的说明和 Git 仓库。

N.E.K.O 读取 `plugin.toml`，把插件显示在列表里。用户开启插件后，N.E.K.O 加载这个类，插件就开始等待调用。每次调用会运行一个 `async` 函数，返回 `Ok(...)` 或 `Err(...)`。

Agent 是 N.E.K.O 里替角色办事的部分。它可以直接调用插件，也可以把任务派给使魔（N.E.K.O 里专门干活的 Agent）。「喵能力」是管理这一切的窗口，上面有一个总开关。喵能力关着时，所有插件都不运行。

「入口」这个词有两个意思：

- `plugin.toml` 里的 `[plugin].entry` 写的是 N.E.K.O 要加载哪个 Python 类。
- `@plugin_entry(id="hello")` 声明一个可供调用的功能。用户、Agent、面板和其他插件都用这个 ID 来调用它。

插件在主程序之外运行，可能有自己的进程，也可能和其他插件共用一个。详见[插件怎么运行](./runtime-model)。

### 普通插件还是适配器 {#plugin-or-adapter}

`plugin.toml` 里的 `type` 有两个值：

| `type` | 什么时候用 | 从哪里导入 |
| --- | --- | --- |
| `plugin` | 几乎所有情况 | `plugin.sdk.plugin` |
| `adapter` | 接收外部协议发来的调用，再转给插件 | 还要用 `plugin.sdk.adapter`，见[适配器](./advanced) |

## 我想…… {#i-want-to}

### 做一个功能 {#build-a-feature}

| 我想…… | 看这里 |
| --- | --- |
| 让用户、Agent 或其他插件调用我的代码 | [入口与参数](./entries) |
| 给她一个工具，聊天时由她自己调用 | [角色能调用的工具](./tool-calling) |
| 弄清楚该用入口还是工具 | [选择 `@plugin_entry` 还是 `@llm_tool`](./tool-calling#choosing-an-entry-type) |
| 让她说点什么，或者给她发一条消息 | [消息推送](./push-message) |
| 写要她说的内容，并且把名字写对 | [写给角色看的文字](./character-dialogue) |
| 定时运行代码，或者在启动、关闭时运行 | [装饰器](./decorators) |
| 保存设置、数据或文件 | [设置、数据与文件](./storage) |
| 调用 AI 模型 | [调用 AI 模型](./models) |
| 读取聊天消息或记忆，或者调用其他插件 | [SDK 参考](./sdk-reference) |
| 声明我的插件可以做什么 | [权限](./permissions) |
| 使用 Python 库 | [在插件里使用 Python 包](./project-python-packages) |
| 知道代码最多能跑多久、什么时候会被停掉 | [插件怎么运行](./runtime-model) |

### 显示内容 {#show-something}

| 我想…… | 看这里 |
| --- | --- |
| 在应用里加一个面板或使用说明页 | [Hosted UI](./hosted-ui) |
| 在聊天里放一张带按钮的卡片，或者在任务窗口里放一个视图 | [聊天卡片和视图](./chat-cards) |
| 用自己写的 HTML 页面，或者运行一个本地 Web 服务 | [静态页面和本地服务](./static-ui) |
| 在她的某句回复之后发一张图 | [回复之后配图](./reply-tail) |

### 检查和发布 {#check-and-publish}

| 我想…… | 看这里 |
| --- | --- |
| 运行检查和测试，或者查清楚为什么失败 | [CLI 参考](./cli-reference) |
| 发布插件或者新版本 | [发布和更新插件](./cli) |

### 查资料 {#look-something-up}

| 我想…… | 看这里 |
| --- | --- |
| 查 `plugin.toml` 的某个键 | [plugin.toml](./plugin-toml) |
| 查 SDK 的某个方法 | [SDK 参考](./sdk-reference) |
| 把一个大插件拆成几个文件 | [PluginRouter](./router) |
| 抄一个能跑的例子 | [示例](./examples) |

[主题包](./theme-packages)用来改变聊天界面的样子。它不是插件，也不需要写代码。
