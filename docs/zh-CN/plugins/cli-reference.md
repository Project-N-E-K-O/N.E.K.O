# CLI 参考、检查和调试

`neko-plugin` 用来创建、检查、测试、构建和发布插件。这一页列出所有命令，说明每种检查包含什么，以及出了问题该怎么办。

这个命令行工具需要一份 N.E.K.O 源码（见[快速开始](./quick-start)）。安装版没有命令行，请用**插件工坊**里的按钮（见[用 AI 零基础做插件](./coding-agents)）。

在 N.E.K.O 根目录运行命令：

```bash
uv run neko-plugin check hello_world
```

如果插件文件夹不在 `plugin/plugins/` 里，就写它的路径。如果终端就在这样的文件夹里，要指明 N.E.K.O 源码在哪里：

```bash
uv run --project "<N.E.K.O 的路径>" neko-plugin check .
```

平时写代码，运行 `check`。推送之前，运行 `precheck`。它做的事和 GitHub 一样：`lint`、`sync --clean`、测试，再构建一次安装包。

```bash
uv run neko-plugin check hello_world
uv run neko-plugin precheck hello_world
```

## 命令 {#commands}

`<plugin>` 是 `plugin/plugins/` 里的文件夹名，或者一个路径。任何命令加上 `--help`，都会列出全部选项。

| 命令 | 作用 | 值得了解的选项 |
| --- | --- | --- |
| `init <id>` | 在 `plugin/plugins/<id>/` 里创建插件，带有自己的 Git 仓库（分支 `main`，还没有提交）。ID 必须符合 `^[a-z][a-z0-9_]*$`。文件夹已经存在时会停下。 | `--name`、`--type plugin`（默认）或 `adapter`、`--output <folder>`、`--remote <GitHub URL>` |
| `setup-repo <plugin>` | 给已有的插件补上缺少的配套文件：`README.md`、`tests/test_smoke.py`、`.gitignore`、`.vscode/`、给 AI 编程工具看的说明。已有的文件不动。 | `--github-actions` 加上工作流和 `ruff.toml`。`--git` 创建插件自己的仓库，不提交。`--upgrade-github-actions` 更新标准工作流，加上 `--dry-run` 可以先预览。`--overwrite` 替换已有的配套文件，你改过的内容也会丢。 |
| `create-repo <plugin>` | 用 `gh` 创建公开的 GitHub 仓库 `n.e.k.o_plugin_<id>`，并设为 `origin`。它会打印提交和推送的命令，但自己从不推送。 | `--owner <name>`、`--private`（市场要求仓库公开） |
| `check <plugin>` | 检查 `plugin.toml`、代码和文件。不运行你的插件。 | `-s` 严格检查，`-r` 发布检查，`--skip-tests` 和 `-r` 一起用 |
| `lint <plugin>` | 运行和 GitHub 上一样的 `ruff` 检查：错误、没用到的名字、导入顺序。`# noqa` 不起作用。 | |
| `sync <plugin>` | 把 `pyproject.toml` 里声明的包装进 `vendor/`。见 [Python 包](./project-python-packages)。 | `--clean` 移除你不再声明的包 |
| `precheck <plugin>` | 像 GitHub 那样，依次运行 `lint`、`sync --clean` 和 `check -r`。哪一步失败就停在哪一步。 | `--skip-tests`、`--json` |
| `build <plugin>` | 构建 `plugin/neko_plugin_cli/target/<folder name>.neko-plugin`。 | `-o <file>`、`-t <folder>`、`--all`、`--bundle`（把两个或更多插件装进一个 `.neko-bundle`）、`--include-vendor`（只用于带 [`uv.lock`](./project-python-packages#vendor-or-uv-lock) 的插件） |
| `analyze <plugin> <plugin>` | 比较你想放进同一个整合包的几个插件：它们都支持哪些 SDK 版本，又共用哪些包。 | |
| `publish <plugin>` | 给版本打标签，等 GitHub Release 完成，再通知市场。见[发布和更新插件](./cli)。 | `--timeout`、`--market-wait` |
| `install <package>` | 什么也不安装。它只会告诉你，安装包要在应用里导入：**已安装 > 更多 > 导入**。 | |

如果你的插件不在 `plugin/plugins/` 里，`check`、`lint`、`precheck`、`setup-repo` 和 `create-repo` 还可以加 `--plugins-root <folder>`。

退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功。有警告也算成功。 |
| `1` | 命令失败了。看 `[FAIL]` 和 `[ERROR]` 开头的行。 |
| `2` | 选项写错了。`install` 总是以 `2` 结束。 |
| `3` | 只有 `create-repo` 会用：没有 `gh`，或者 `gh` 没有登录。按打印出来的步骤手动完成。 |

`lint` 返回的是 `ruff` 的退出码。

## 检查级别 {#check-levels}

Verify 是 GitHub 上的工作流，每次推送插件后都会运行（见[发布](./cli#_2-pass-the-checks)）。

| 检查什么 | `check` | `check -s` | `check -r` | `precheck` | GitHub 上的 Verify |
| --- | --- | --- | --- | --- | --- |
| `plugin.toml`、`config.example.toml`、入口类、装饰器、权限、`vendor/` | 是 | 是 | 是 | 是 | 是 |
| 缺少配套文件（列表见下文） | 警告 | 错误 | 错误 | 错误 | 错误 |
| 没提交的文件 | 警告 | 警告 | 错误 | 错误 | 检查推送上去的提交 |
| 建议和运行提示 | 是 | 是 | 否 | 否 | 否 |
| `lint` | 否 | 否 | 否 | 是 | 是 |
| `sync --clean` | 否 | 否 | 否 | 是 | 是 |
| `tests/` 里的测试 | 否 | 否 | 是 | 是 | 是 |
| 构建安装包并校验哈希 | 否 | 否 | 是 | 是 | 是 |

- `check` 通过，不代表 Verify 也会通过。推送之前要运行 `precheck`。
- TSX 面板里的错误、写成普通 `def` 的自定义事件处理函数，哪个级别都查不出来。在 N.E.K.O 里实际运行一次插件。
- 配套文件是 `README.md`、`tests/test_smoke.py`、`.gitignore`、`.vscode/settings.json`、`.vscode/tasks.json` 和 `.github/workflows/verify.yml`。不要删掉它们。缺了的话，`setup-repo <plugin> --github-actions` 会补回来。
- 对 `plugin/plugins/` 里的插件，这些命令会跳过 Git 检查，并打印一条警告说明这一点。所以它们不会发现没提交的文件。`publish` 会自己做 Git 检查。
- `check -r --market-release` 是 `publish` 会运行的检查，不需要你手动运行。
- 输出里有 `market_check_mode=legacy` 是正常的，意思是没有检查[大小和文件限制](./cli#limits)。

各种标签的含义：

| 标签 | 含义 |
| --- | --- |
| `[ERROR]` | 必须修好。只有错误会让命令失败。下面常有一行 `fix:`，写着该运行的命令。 |
| `[WARNING]` | 要看一下。有东西缺失、已弃用或者被忽略了，比如某个设置不起作用。 |
| `[INFO]` | 扫描发现的[权限](./permissions#declare-what-you-use)情况。 |
| `[ADVISORY]`、`[RUNTIME-HINT]` | 见[下文](#advisory-and-runtime-hints)。 |

## 安装包里有什么 {#what-goes-into-a-package}

`build` 会打包整个插件文件夹，但不包括这些：`.git`、`.github`、`.vscode`、`.idea`、`.venv`、`.agents`、`.claude`、`AGENTS.md`、`CLAUDE.md`、`.DS_Store`、各种缓存、`*.pyc`，以及最外层的 `build/` 和 `dist/`。其他的都会打包，包括 `tests/`。

::: warning 本地构建不看 `.gitignore`
插件文件夹里如果有带密钥的 `.env` 文件、测试数据或本地数据库，在你自己的电脑上构建时，它们都会进入安装包。把这类文件放在插件文件夹外面，或者用下面的规则排除。GitHub 构建的安装包只包含你提交过的内容和 `vendor/`。
:::

想多排除一些，就在插件的 `pyproject.toml` 里加规则：

```toml
[tool.neko.build]
exclude_dirs = ["tests", "design"]
exclude_files = [".env", "*.psd"]
```

| 键 | 作用 |
| --- | --- |
| `exclude_dirs` | 排除这些文件夹，连同里面的所有东西 |
| `exclude_files` | 按文件名或路径排除文件 |
| `exclude` | 排除所有匹配的路径。只写文件夹名，去不掉里面的文件，要用 `exclude_dirs`。 |
| `include` | 把规则变成白名单：没有匹配上任何一条的文件都会排除。这时所有文件都得列出来，包括 `plugin.toml` 和你的 `.py` 文件。 |

每个值都是一组匹配规则。`*` 也能匹配 `/`。不带 `/` 的规则也会拿去匹配单独的文件名。写了其他键，构建会失败。

## 运行测试 {#run-the-tests}

`check -r` 和 `precheck` 用 `pytest` 运行插件 `tests/` 文件夹里的所有测试。插件在 `plugin/plugins/` 里的话，平时可以只运行测试：

```bash
uv run python -m pytest plugin/plugins/hello_world/tests
```

插件文件夹在 N.E.K.O 之外的话，用 `check -r <path>`。直接运行 `pytest` 找不到 SDK。有没提交的文件时 `check -r` 会停下，所以先提交。

插件对象的 `ctx` 来自运行中的 N.E.K.O，SDK 没有提供测试用的替身。把逻辑写成普通函数，测试这些函数：

```python
# plugin/plugins/hello_world/greeting.py
def make_greeting(name: str) -> str:
    return f"你好，{name.strip() or '世界'}！"
```

```python
# plugin/plugins/hello_world/tests/test_greeting.py
from plugin.plugins.hello_world.greeting import make_greeting


def test_empty_name_falls_back() -> None:
    assert make_greeting("  ") == "你好，世界！"
```

- `async def test_...` 函数不需要加标记就能运行。
- 测试的顺序是打乱的，每个测试最多运行 300 秒。不要让一个测试依赖另一个。
- 用编造的数据，文件只写到 pytest 的 `tmp_path` 里。不要用真实的对话、真实的 API 密钥或线上服务。
- 测试如果往你真实的 N.E.K.O 数据里写东西，就会失败。要测试保存插件数据的代码，先调用 `monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))`。插件不要放在 N.E.K.O 的数据文件夹里：放在里面时，那个文件夹不受保护，往里写的测试照样会通过。
- 想测试用户拒绝某个权限后插件怎么做，见 [FakePermissions](./permissions#test-with-fakepermissions)。

用 `check -r`、`precheck` 以及在 GitHub 上跑测试时，测试能导入插件自己 `vendor/` 里的包，和插件运行时一样。直接运行 `pytest` 则找不到它们，所以要测的模块用到这些包时，请用 `check -r`。

## 建议和运行提示 {#advisory-and-runtime-hints}

只有不带 `-r` 的 `check` 会打印它们，而且从来不会让检查失败。运行提示长这样：`[RUNTIME-HINT] runtime[DEV_CANDIDATE_ON_DEMAND]: ...`。

**建议**指出违反了某条[硬性规则](./best-practices)的代码，要改掉。`vendor/` 和 `tests/` 不在扫描范围内。

| 代号 | 在你的代码里发现了 | 怎么办 |
| --- | --- | --- |
| `host-import` | 导入了 N.E.K.O 的内部模块，比如 `utils`、`config` 或 `plugin.core` | 从 `plugin.sdk.plugin` 导入（[规则 2](./best-practices#_2-import-only-the-public-sdk)） |
| `print` | `print(...)` | 用 `self.logger` |
| `async-blocking` | 直接在 `async def` 里写了 `time.sleep`、`requests.*`、`subprocess.run`、`.call` 或 `.check_output` | 用异步库或 `asyncio.to_thread`（[规则 7](./best-practices#_7-do-not-block-the-event-loop)） |
| `eval-exec` | `eval()` 或 `exec()` | 解析输入，比如用 `json.loads` |
| `pickle` | `pickle.load`、`pickle.loads`、`pickle.Unpickler` | 存成 JSON |
| `shell-true` | `shell=True` | 把参数写成列表传进去 |
| `verify-false` | `verify=False` | 去掉它。用的是私有 CA 的话，传入证书的路径。 |

**运行提示**说明 N.E.K.O 会怎样运行这个插件。它们只是信息，不是错误。

| 代号 | 含义 | 怎么办 |
| --- | --- | --- |
| `DEV_CANDIDATE_ON_DEMAND` | 插件只负责响应调用，不需要一直运行 | 可以考虑[按需启动](./runtime-model#start-on-demand) |
| `DEV_IDLE_WAKEUP_HINT` | 插件有定时器或后台循环，N.E.K.O 判断不了它什么时候可以冻结 | 可以考虑加一个 [`can_freeze` 钩子](./decorators#sleep-and-wake-up) |
| `DEV_BLOCKED_FROM_SHARED_VENDOR`、`_NATIVE`、`_SERVICE` | 插件自带了包、原生代码或本地服务，所以有[自己的独立进程](./runtime-model#where-your-plugin-runs) | 什么都不用做 |
| `DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION`、`_DYNAMIC_EXEC` | 同上，原因是它改了整个进程的状态（`os.environ`、`sys.path`、`os.chdir`），或者运行了动态代码 | 能去掉就去掉这些代码 |
| `DEV_BLOCKED_FROM_SHARED_ASYNC_SUBPROCESS` | 同上，原因是它用 `asyncio.create_subprocess_exec` 或 `_shell` 启动程序 | 可以的话改用 `asyncio.to_thread(subprocess.run, ...)` |

如果插件在[共享进程](./runtime-model#where-your-plugin-runs)里运行，**开发者中心 > 运行与租户**还会显示两种提示：异步代码里的阻塞调用，以及停止后遗留的线程。插件工坊里的项目有自己的独立进程，所以不会出现这两种。

## 出了问题怎么办 {#when-something-does-not-work}

1. 在**插件 > 已安装**里看插件的卡片。出错后，它会显示**已停止**，并有一个**诊断**链接。插件工坊里的项目会说得更具体：**已崩溃**、**加载失败**或**依赖未安装**。
2. 看它的日志：卡片上的**更多 > 日志**，或者插件工坊里的**查看日志**。两者都会打开**插件诊断**。第一行 `ERROR` 通常就是原因。
3. 运行 `check`。警告也要看。
4. 在下面的表里找到对应的消息。
5. 用最小的输入重现问题，然后在你的插件文件夹里修好它。

| 你看到的 | 原因 | 怎么办 |
| --- | --- | --- |
| `MissingPythonDependencies`、`PLUGIN_PYTHON_DEPENDENCIES_MISSING`，或者 `check` 报 `vendor/ is missing` | 声明过的包不在 `vendor/` 里 | 停止插件，运行 `sync --clean`，或者在**依赖**标签页点**安装 / 更新**。然后启动插件。 |
| `PLUGIN_PYTHON_DEPENDENCIES_PENDING`，或者状态是**依赖未安装** | 插件带有 `uv.lock`，它的包还没有装到这台电脑上 | 在应用里启动插件，然后点**安装并启动** |
| 某个库报 `ModuleNotFoundError` | 这个包没有声明 | 加到 `pyproject.toml` 里，再同步。见 [Python 包](./project-python-packages)。 |
| `utils` 或 `plugin.sdk.shared` 报 `ImportError` | 你导入了 N.E.K.O 的内部模块，它们随时会变，不会另行通知 | 用 `plugin.sdk.plugin` |
| `the code uses ... but plugin.toml does not declare it` | `[permissions]` 里少了一个权限 | [声明它，并写上理由](./permissions#declare-what-you-use)，或者去掉这段代码 |
| `Entry must be 'async def'` | 这个入口是普通函数 | 改成 `async def` |
| 日志里有 `Plugin event-loop stall` | 异步代码里有阻塞调用 | 见[事件循环和阻塞调用](./runtime-model#event-loops-and-blocking-calls) |
| `execution timed out after 30s` | 入口运行的时间超过了上限 | 见[超时](./runtime-model#timeouts) |
| 插件启动不了，或者启动超时 | `startup` 里有错误，或者做的事太慢 | 看日志。`startup` 里少做事。见[启动、停止和崩溃](./runtime-model#starting-stopping-and-crashes)。 |
| `config.example.toml` 里的新默认值不起作用 | 你自己的那份设置里还是旧值 | 在应用里改。见[设置](./storage#settings)。 |
| `self.store` 里的值没了 | 键值存储默认是关的 | 见[键值存储](./storage#key-value-store) |
| 角色从来不用这个入口或聊天工具 | 描述里没写清楚什么时候该用它，或者工具没有注册上 | 见 [Agent 怎么调用入口](./entries#how-the-agent-calls-an-entry)或[工具为什么没有出现](./tool-calling#why-the-tool-does-not-show-up) |
| 聊天工具失败，插件日志里只有 `error_type=...` | 插件日志里从来不写聊天工具的错误消息 | 到**开发者中心 > 服务器日志**里看，就在 `llm_tool_callback exception` 后面 |
| `check` 通过了，GitHub 上的 Verify 却没通过 | `check` 不运行 lint、测试和构建 | 运行 `precheck` |
| `ruff` 报告 `I001` 或 `F401` | 导入没有排序，或者没有用到 | 在插件文件夹里运行 `uvx ruff==0.12.4 check --fix .`。它会把所有文件的导入排好序，但不会删掉 `__init__.py` 里没用到的导入，那些要手动删。 |
