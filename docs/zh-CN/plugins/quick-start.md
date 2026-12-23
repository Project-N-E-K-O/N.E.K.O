# 创建你的第一个插件

这一页带你从一台什么都没装的电脑开始，做出一个能在 N.E.K.O 里运行的 Hello World 插件。它写给会 Python、并且用 N.E.K.O 源码开发的人。

如果你用的是安装版，或者想让 AI 编程工具来写代码，请看[用 AI 零基础做插件](./coding-agents)。

## 1. 检查工具 {#_1-check-the-tools}

打开终端，运行：

```bash
git --version
uv --version
node --version
```

每条命令都要打印出版本号。缺哪个就装哪个：

| 工具 | 用来做什么 | 安装 |
| --- | --- | --- |
| Git | 获取 N.E.K.O 源码；每个插件也都是一个独立的 Git 仓库 | [Git 下载页](https://git-scm.com/downloads) |
| uv | 管理 Python 和所有 Python 包，你不用自己装 Python | [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/) |
| Node.js 22（22.12 或更新），或者 24 及以上 | 第 8 步构建 N.E.K.O 的网页 | [Node.js 下载页](https://nodejs.org/) |

## 2. 获取 N.E.K.O 源码 {#_2-get-the-n-e-k-o-source}

插件 CLI 是 N.E.K.O 源码的一部分，不能单独安装。

```bash
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
```

`--filter=blob:none` 能让下载量小一些。如果你已经有一份源码，直接进入那个目录，不用再克隆。如果 `git clone` 说目录已经存在，先看看里面是什么，别急着删。

## 3. 安装 Python 环境 {#_3-install-the-python-environment}

在 N.E.K.O 仓库根目录运行：

```bash
uv sync
uv run neko-plugin --help
```

第一次运行 `uv sync` 会下载 Python 和许多包，要等一阵子。

帮助信息里会列出 `init`、`check`、`sync`、`build`、`publish` 等命令。[CLI 参考](./cli-reference)对每个命令都有说明。

这一页里所有 `uv run ...` 命令，都要在 N.E.K.O 仓库根目录运行。

## 4. 创建插件 {#_4-create-the-plugin}

```bash
uv run neko-plugin init hello_world --name "Hello World"
```

`hello_world` 是插件 ID，以小写字母开头，只能用小写字母、数字和下划线。`--name` 是用户看到的名称，不写就用 ID。

这条命令会在 `plugin/plugins/hello_world/` 里建好项目：

```text
plugin/plugins/hello_world/
├── plugin.toml             # 插件是什么
├── __init__.py             # 插件做什么
├── config.example.toml     # 新用户的初始设置
├── pyproject.toml          # Python 库
├── tests/test_smoke.py
├── README.md
├── AGENTS.md, CLAUDE.md    # 给 AI 编程工具看的说明
├── .agents/skills/neko-plugin/
├── .github/workflows/      # GitHub 用的 verify.yml 和 release.yml
├── ruff.toml, .gitignore, .vscode/
└── .git/                   # 插件自己的 Git 仓库
```

N.E.K.O 直接从这个目录运行插件，不用再复制到别处。如果目录已经存在，`init` 会停下来，什么都不改。

插件运行时写出的数据放在用户数据目录里，不在这里。见[设置、数据与文件](./storage)。

## 5. 运行第一次检查 {#_5-run-the-first-check}

```bash
uv run neko-plugin check hello_world
```

新项目会显示：

```text
[OK] hello_world: check found 0 error(s), 1 warning(s)
```

这一条警告说的是：`plugin/plugins` 里的插件不做 Git 检查。这是正常的。不过这样一来，`check` 也不会提醒你提交代码。

`[FAIL]` 表示有错误。很多消息下面会有一行 `fix:`，告诉你该怎么做。新出现的警告也要看：有的警告说明某项设置没有生效。`[ADVISORY]` 和 `[RUNTIME-HINT]` 开头的行只是建议，不计入数量，[CLI 参考](./cli-reference#advisory-and-runtime-hints)里有说明。

## 6. 看懂插件配置 {#_6-look-at-the-plugin-configuration}

打开 `plugin/plugins/hello_world/plugin.toml`：

```toml
[plugin]
id = "hello_world"
name = "Hello World"
version = "0.1.0"
type = "plugin"
entry = "plugin.plugins.hello_world:HelloWorldPlugin"

[plugin.sdk]
recommended = ">=0.1.0,<0.2.0"
supported = ">=0.1.0,<0.3.0"
```

- `id` 用来识别插件，必须和目录名一致。以后不要改它。
- `entry` 指向要加载的 Python 类，格式是 `模块路径:类名`。

给别人用之前，在 `[plugin]` 下面补上 `description`，再写一句话的 `short_description`。Agent（N.E.K.O 里负责办事的部分）就靠这两段文字挑插件。所有的键都列在 [plugin.toml](./plugin-toml) 里。

`config.example.toml` 里是新用户的初始设置：

```toml
[plugin_runtime]
enabled = true
auto_start = false
```

- `auto_start = false` 表示，在用户开启插件之前，它不会跟着 N.E.K.O 一起启动。
- 第一次启动插件之前，N.E.K.O 会把这个文件复制一份，只复制这一次。之后你再改它，你自己那份设置还是旧值。见[设置](./storage#settings)。

## 7. 写第一个功能 {#_7-write-the-first-feature}

打开 `plugin/plugins/hello_world/__init__.py`，里面已经有一个入口：

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloWorldPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="Hello", description="Say hello")
    async def hello(self, name: str = "World", **_):
        return Ok({"message": f"Hello, {name}!"})
```

| 代码 | 含义 |
| --- | --- |
| `@neko_plugin` | 标明这是插件类 |
| `NekoPluginBase` | 给这个类提供日志、设置、存储等能力 |
| `@plugin_entry(...)` | 让别人可以用 ID `hello` 调用这个函数 |
| `async def` | 每个入口都必须这样写 |
| `name: str = "World"` | 一个可选的文本参数 |
| `**_` | 接住函数没有写出来的所有参数。没有它，AI 凭空多传一个参数，调用就会失败 |
| `Ok({...})` | 成功的结果 |

把最后一行改成：

```python
return Ok({"message": f"你好，{name}，欢迎来到 N.E.K.O！"})
```

保存文件，再运行一次 `uv run neko-plugin check hello_world`。

入口和工具不是一回事：工具是角色在聊天时自己决定调用的。见[选择 `@plugin_entry` 还是 `@llm_tool`](./tool-calling#choosing-an-entry-type)。

## 8. 在 N.E.K.O 里运行 {#_8-run-it-in-n-e-k-o}

先构建一次 N.E.K.O 的网页：

::: code-group

```powershell [Windows]
.\build_frontend.bat
```

```bash [macOS / Linux]
./build_frontend.sh
```

:::

以后每次用 `git pull` 更新源码，都要重新运行 `uv sync` 和这个脚本。

如果电脑上还有安装版 N.E.K.O，先把它彻底退出。它还开着的话，启动器会立刻退出，并显示「Another N.E.K.O runtime already holds the single-instance lock」。源码版和安装版的用户数据大部分是共用的。想让两个同时运行，就要给其中一个单独设置目录和端口，做法见[开发者笔记](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/contributing/developer-notes.md)里的「Two backends on one machine」。

启动 N.E.K.O：

```bash
uv run python launcher.py
```

这个终端从现在起归 N.E.K.O 用，别关掉它，其他命令在另一个终端里运行。按 Ctrl+C 可以停止 N.E.K.O。

打开它打印出来的地址，一般是 `http://127.0.0.1:48911`，然后试用插件：

1. 打开喵能力窗口，确认喵能力是开着的。[怎么打开插件管理器](./coding-agents#how-to-open-plugin-manager)里写了要点哪里。它关着时，所有插件都不运行。
2. 进入**插件 > 已安装**。没看到 **Hello World** 就点**更多 > 刷新**。**更多**是页面右上角的三个点。
3. 点 **Hello World** 卡片上的**更多**按钮，选**日志**，会打开**插件诊断**页。
4. 点上方的**启动**。
5. 打开**入口点**标签页，点 **Hello** 旁边的**触发**。
6. 填上 `name`，再点**触发**。「触发成功」只说明调用已经发出去了。
7. 进入**开发者中心 > 运行记录**，选最新的一条。**输出结果**里就是你的消息。如果这条记录显示**失败**，原因也在这里。

卡片上的开关也能启动插件，但还多做一件事：以后每次启动 N.E.K.O，这个插件都会跟着启动。

## 9. 修改并重载 {#_9-change-it-and-reload}

开发时一直开着**插件诊断**页就好：

1. 保存改动。
2. 运行 `uv run neko-plugin check hello_world`。
3. 点页面上的**重载**。
4. 再点一次**触发**。如果失败了，看**日志**标签页。

想让插件在每次保存后自动重载，就在启动 N.E.K.O 时设置 `NEKO_PLUGIN_HOT_RELOAD=true`。见[开发时热重载](./runtime-model#hot-reload-while-developing)。

要用 Python 库，就把它加进 `pyproject.toml` 的 `dependencies`，运行 `uv run neko-plugin sync hello_world --clean`，然后重载。见[在插件里使用 Python 包](./project-python-packages)。

## 10. 测试和打包 {#_10-test-and-package-it}

```bash
uv run neko-plugin check -r hello_world
```

这条命令还会运行 `tests/` 里的测试，并试着打一次包，看能不能成功。发布之前再运行 `precheck`，它[检查得更多](./cli-reference#check-levels)。

要把插件交给别人，就打一个包：

```bash
uv run neko-plugin build hello_world --out hello_world.neko-plugin
```

对方用**插件 > 已安装 > 更多 > 导入**把它装上，再打开插件卡片上的开关就能用了。自己开发时不需要打包。

## 下一步 {#next-steps}

| 我想…… | 看这里 |
| --- | --- |
| 继续写之前，先了解规则 | [最佳实践](./best-practices) |
| 加上参数、校验和返回结果 | [入口与参数](./entries) |
| 让她说话，或者给她一个工具 | [消息推送](./push-message)、[角色能调用的工具](./tool-calling) |
| 做一个面板 | [Hosted UI](./hosted-ui) |
| 抄一个更大的例子 | [示例](./examples) |
| 把插件放到市场上 | [发布和更新插件](./cli) |
| 查其他主题 | [插件概览](./#i-want-to) |
