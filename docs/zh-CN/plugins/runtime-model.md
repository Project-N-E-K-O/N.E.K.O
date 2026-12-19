# 插件怎么运行

这一页讲你的代码在哪里运行、最多能跑多久、什么时候会被停掉。写耗时的代码、定时器、后台任务，或者 `startup`、`shutdown` 钩子之前，先读这一页。[入口](./entries)是用户、Agent 或其他插件可以调用的方法。[聊天工具](./tool-calling)是角色说话时自己调用的方法。

## 长话短说 {#the-short-version}

```python
import asyncio
from pathlib import Path

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


def count_lines(path: Path) -> int:
    with path.open("rb") as file:
        return sum(1 for _ in file)


@neko_plugin
class DiaryPlugin(NekoPluginBase):
    @plugin_entry(
        id="count_lines",
        description="数一数保存的日记有多少行。",
        timeout=60.0,
        llm_result_fields=["summary"],
    )
    async def count_diary_lines(self, **_):
        path = self.data_path("diary.txt")
        if not path.is_file():
            return Err(SdkError("还没有日记。"))
        lines = await asyncio.to_thread(count_lines, path)
        return Ok({"summary": f"日记一共有 {lines} 行。"})
```

- 耗时的普通函数都交给 `asyncio.to_thread`，绝不要在 `async def` 里直接调用。
- 可能要跑好几秒甚至更久的入口，都设上 `timeout=`。
- HTTP 客户端和会话，在哪次调用里用，就在哪次调用里创建。
- 不要改动属于整个进程的东西，比如 `os.environ` 或工作目录。
- 数据一变就保存。插件一停，内存里的东西全部丢失。

## 插件在哪里运行 {#where-your-plugin-runs}

插件在主程序之外运行，方式有两种，用哪种由 N.E.K.O 决定。你的代码在两种方式下都要能正常工作。

| | 独立进程 | 共享进程 |
|---|---|---|
| 是什么 | 只跑你这一个插件的 Python 进程 | 一个 Python 进程里跑好几个插件，大家共用一个事件循环 |
| 哪些插件用它 | 插件工坊里的项目、你导入的安装包，以及符合下面任意一条的所有插件 | 从市场安装的插件，以及源码仓库里 `plugin/plugins` 下的所有插件 |

所以，你在插件工坊里开发的插件有自己的进程，而同一个插件从市场装下来，通常就要和其他插件共用一个。想在发布前先在共享进程里试试，就把插件放到[源码仓库](./quick-start)的 `plugin/plugins` 下运行。每个插件在哪里运行，可以在**插件 > 运行与租户**里看到。

只要符合下面任意一条，插件就一定有自己的进程：

- 设了 `isolation = "dedicated"`。
- 有 `vendor/` 文件夹或 `uv.lock`。
- 含有原生文件（`.pyd`、`.so`、`.dll`、`.dylib`），或者导入了 `ctypes`、`cffi`、`cython`。
- 有[本地 HTTP 服务](./static-ui#local-http-service)。
- 改动了整个进程共用的状态：`os.environ`、`sys.path`、`sys.modules`、`sys.stdout`、工作目录或信号处理函数。只读不改没关系。
- 用了 `exec`、`eval`、`compile`（`re.compile` 不算）或 `__import__`，或者调用 `importlib.import_module` 时，模块名不是直接写出来的字符串。
- 用了 `asyncio.create_subprocess_exec` 或 `asyncio.create_subprocess_shell`、事件循环上的同类方法，或者写了 `from asyncio import *`。
- 源码没法检查：有语法错误、Python 文件超过 200 个，或者有文件超过 1 MiB。

除了语法错误，这些都不算毛病，只是会多占些内存。如果是你的文件或代码造成的，`neko-plugin check` [会告诉你](./cli-reference#advisory-and-runtime-hints)。用户也可以在**插件 > 运行与租户**里给任何插件单独分一个进程。

想要一个独立进程，就在 `plugin.toml` 的 `[plugin]` 里加一行：

```toml
[plugin]
# id、name、version、entry ……
isolation = "dedicated"
```

插件一算就是好几分钟、会启动别的程序，或者用了会改动进程状态的库时，就该这样设。默认值是 `auto`。写 `shared` 也不会报错，但效果和 `auto` 一样。

## 事件循环和阻塞调用 {#event-loops-and-blocking-calls}

事件循环负责运行 `async` 代码。它一次只运行一段，只有遇到 `await` 才会切换到另一段。你的代码跑在哪个循环上，要看插件在哪里运行：

| 代码 | 在独立进程里 | 在共享进程里 |
|---|---|---|
| 导入和 `__init__` | 没有循环在运行 | 在共享循环上运行，会阻塞它。在这里调用 `asyncio.run()` 会报错 |
| `startup`、`unfreeze`、`shutdown` | 各用一个新循环，钩子返回后就关闭 | 共享循环 |
| 入口、聊天工具、自定义事件、面板数据、`config_change`、`can_freeze`、`freeze` | 共用一个循环，一直用到插件停止 | 共享循环 |
| `@timer_interval` | 每个定时器一个线程，每次运行都用一个新循环 | 共享循环上的一个任务 |

下面的规则对两种情况都适用。

### 不要阻塞循环 {#do-not-block-the-loop}

在 `async def` 里做一次阻塞调用，这个循环上的所有东西都会停住：你的其他入口、你的面板，连停止插件的请求也一样。任何超时都打断不了它。

在共享进程里，其他插件也会跟着停住。只要有一次阻塞了约一秒，或者一分钟内有三次阻塞了约 0.2 秒，N.E.K.O 就会出手：让你的插件改在独立进程里重新启动。只要版本号不变，它就一直留在那里。

常见的阻塞调用：`time.sleep`、`requests`、`urllib`、`subprocess.run`、`sqlite3`、读写大文件、长时间计算。

| 不要写 | 改成 |
|---|---|
| `time.sleep(1)` | `await asyncio.sleep(1)` |
| `requests.get(url)` | 异步客户端，比如 `httpx.AsyncClient` |
| `subprocess.run(command)` | `await asyncio.to_thread(subprocess.run, command, timeout=30)` |
| 其他耗时的函数 | `await asyncio.to_thread(function, argument)` |

- 交给 `asyncio.to_thread` 的函数没法取消。超时之后，它还会一直跑到自己返回，所以要给它单独设个时限。如果插件停止时它还在跑，你的 `shutdown` 钩子可能就不会运行。
- 要启动别的程序，尽量用 `asyncio.to_thread(subprocess.run, ...)`。`asyncio.create_subprocess_exec` 和 `asyncio.create_subprocess_shell` 在 Windows 的共享进程里会抛出 `NotImplementedError`，所以用了它们的插件会有自己的进程。N.E.K.O 只看你自己的代码：如果是某个库在用，就设 `isolation = "dedicated"`。

日志里出现这两条消息，说明循环被阻塞了：

- `Plugin event-loop stall`：消息里提到的那个入口运行期间，循环被阻塞了 5 秒以上。真正的原因也可能在别的入口。
- `Sync call '...' invoked inside handler`：你调用了某个 SDK 方法的阻塞版本。改用异步版本，加上 `await`。

### 不要把异步对象留到以后用 {#do-not-keep-async-objects-for-later}

HTTP 会话、`asyncio.Queue`、`asyncio.Event`、`asyncio.Lock` 都属于第一次用到它的那个循环。在独立进程里，`startup` 一返回，它的循环就关了。之后再用这个对象，就会报 `Event loop is closed`，或者提示它属于另一个循环。哪次调用需要，就在哪次调用里打开：

```python
async with httpx.AsyncClient(timeout=20.0) as client:
    response = await client.get(url)
```

`httpx` 是第三方包，和其他第三方包一样需要[声明](./project-python-packages)。

### 保护共用的数据 {#protect-data-you-share}

多个入口会同时运行。每到一个 `await`，别的调用就可能插进来。你自己的定时器或线程，则随时都可能运行。

- 定时器或线程也会碰到的数据，用 `threading.Lock` 保护。锁只拿一小会儿，绝不要拿着锁去 `await`。
- `asyncio.Lock` 只能防止入口之间互相干扰。

### 后台任务 {#background-work}

| 你需要 | 用什么 |
|---|---|
| 每隔几分钟做一件事 | [`@timer_interval`](./decorators#timer-interval) |
| 由一次调用启动的耗时工作 | 在入口里用 `asyncio.create_task`，然后马上返回 |
| 一直开着的连接 | 自己开一个线程，在 `startup` 里启动，在 `shutdown` 里结束 |

要长期运行的工作，不要在 `startup` 里用 `asyncio.create_task` 启动。在独立进程里，`startup` 一返回，这个任务就会被取消。

先看耗时工作怎么写。`self._jobs` 是在 `__init__` 里创建的 `set()`，它留着任务的引用，任务才不会被回收：

```python
@plugin_entry(
    id="render",
    description="生成周报。做好了她会说一声。",
    llm_result_fields=["summary"],
)
async def render(self, _ctx: dict | None = None, **_):
    character = (_ctx or {}).get("lanlan_name")
    task = asyncio.create_task(self._render(character))
    self._jobs.add(task)
    task.add_done_callback(self._jobs.discard)
    return Ok({"summary": "已经开始了，要等几分钟。"})
```

`_render` 用 [`push_message`](./push-message) 加上 `target_lanlan=character` 报告结果。错误要在它里面捕获并写进日志，因为没有人在等这个任务。插件停止时，它会被取消。如果你的插件[空闲时会冻结](#start-on-demand)，就加一个 `can_freeze` 钩子，`self._jobs` 不为空时说「现在不行」。

再看一直开着的连接：

```python
import asyncio
import threading

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class FeedPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._headline = ""

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        self._thread = threading.Thread(target=self._run, name="feed", daemon=True)
        self._thread.start()

    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 1.0)

    def _run(self):
        try:
            asyncio.run(self._listen())
        except Exception:
            self.logger.exception("新闻连接断开了")

    async def _listen(self):
        # 连接要在这里打开，和使用它的代码在同一个循环上。
        while not self._stop.is_set():
            with self._lock:
                self._headline = "还没有新闻。"
            await asyncio.sleep(0.5)

    @plugin_entry(
        id="latest",
        description="告诉用户最新的头条。",
        llm_result_fields=["headline"],
    )
    async def latest(self, **_):
        with self._lock:
            return Ok({"headline": self._headline})
```

- `shutdown` 发出停止信号后，线程必须在一秒内结束。在共享进程里，如果到时它还没结束，N.E.K.O 会重启这个共享进程，并把你的插件移到独立进程。
- 在线程里，可以在你自己的循环上 `await` SDK 调用。`push_message` 是普通调用，在任何线程里都能用。
- 定时器和线程拿不到 `_ctx`。想把消息发给正确的角色，先在某个入口里把 `_ctx.get("lanlan_name")` 存下来。

## 超时 {#timeouts}

| 什么 | 时限 | 怎么改 |
|---|---|---|
| 启动：导入、`__init__`、`startup` 和 `unfreeze` 加在一起 | 10 秒 | `[plugin_runtime]` 里的 `timeout`，最多 300 |
| 没写 `timeout=` 的入口，由用户或 Agent 调用 | 300 秒 | `@plugin_entry(timeout=...)` |
| 由其他插件调用的入口 | 看调用方的 `timeout=`：默认 10 秒，最多 60 秒。入口自己的 `timeout=` 更短时，以入口的为准 | `call_entry(..., timeout=...)` |
| 聊天工具 | 30 秒 | [`@llm_tool(timeout=...)`](./tool-calling#limits)，最多 300 |
| 给面板提供数据的 `@ui.context` | 约 4 秒 | - |
| 定时器运行一次 | 没有 | 在代码里自己设时限 |
| `can_freeze` | 5 秒 | - |
| `freeze` 加上保存状态 | 约 1.5 秒 | - |
| 停止：先结束正在运行的调用，再运行 `shutdown` | 约 1.5 秒 | - |

`@plugin_entry(timeout=0)` 会去掉用户和 Agent 调用时的时限。这样一来，调用一旦卡住，除了用户，谁也结束不了它。其他插件发起的调用，仍然受调用方的时限约束。Hosted UI 面板和[聊天卡片](./chat-cards#work-that-takes-minutes)也有[自己的时限](./hosted-ui#time-limits)。

到了时限，你的方法会在当时的 `await` 处被取消，调用方会收到一个错误。用户取消任务时也是这样。

- 收尾工作写在 `finally` 里。
- 让 `asyncio.CancelledError` 照常抛出去。如果你捕获它又返回一个值，这次调用就算成功了。
- 入口向 N.E.K.O 或其他插件发起的调用，不可能比入口本身跑得更久。

等着的只有发起调用的那一方。只要你的代码[不阻塞循环](#do-not-block-the-loop)，插件的其他调用照常同时运行。

要跑几分钟的工作，请启动一个[后台任务](#background-work)，然后马上返回。

## 启动、停止和崩溃 {#starting-stopping-and-crashes}

### 启动 {#start}

1. 导入你的模块。
2. 运行 `__init__`。
3. 恢复保存过的 [`__freezable__` 属性](./storage#state-kept-across-a-freeze)。
4. 运行 `startup`。如果第 3 步恢复了东西，接着运行 `unfreeze`。
5. 定时器第一次运行，入口也可以调用了。

模块顶层和 `__init__` 里少做事。N.E.K.O 还可能在另一个进程里导入你的模块，只为了看看它有哪些入口。所以不要在模块顶层打开连接、启动线程或写文件。

| 哪里出了问题 | 会怎样 |
|---|---|
| 导入或 `__init__` 抛出异常 | 插件启动不了 |
| `startup` 抛出异常 | 由 `startup_failure` 决定，见下文 |
| 超过时限 | 插件被停掉：`startup timed out after 10.0s` |

`[plugin_runtime]` 里的 `startup_failure` 有三个值：

- `warn`（默认）：插件照常运行，但缺了 `startup` 本该准备好的东西，这次启动会标记为「启动异常」。
- `ignore`：同上，但不做标记。
- `fail`：停掉插件，`shutdown` 也不会运行。

在 `startup` 里返回 `Err(...)` 没有任何作用。要报告失败，就抛出异常。

### 停止 {#stop}

1. 取消正在运行的调用和后台任务。定时器不再开始新的一次。
2. 运行 `shutdown`。
3. 进程结束，或者插件从共享进程里移除。

全部加起来只有约 1.5 秒，时间一到，插件就会被强行结束。崩溃之后，`shutdown` 通常根本不会运行。所以重要数据不要留到那时才保存。

**重载**就是先停止，再用新代码启动。插件工坊里的项目，N.E.K.O 会先检查 `plugin.toml` 和 Python 语法。检查没通过，旧版本就继续运行。遇到其他错误，比如导入失败，插件就会一直停着。

### 哪些会保留 {#what-is-kept}

| | 重载、停止或崩溃之后 | [冻结](#start-on-demand)之后 |
|---|---|---|
| `self` 的属性、模块变量、缓存 | 丢失 | 丢失 |
| [`__freezable__`](./storage#state-kept-across-a-freeze) 里列出的属性 | 回到上次保存的样子。需要 `backend = "file"` 和 `persist_mode` | 保留。需要 `backend = "file"` |
| `self.store`、`self.db`、`self.data_path()` 里的文件 | 保留 | 保留 |

保存下来的 `__freezable__` 状态，恢复一次之后就会删除。如果下次保存之前插件就停了，这份状态也就没了，所以它代替不了[键值存储](./storage#key-value-store)。

### 崩溃 {#crash}

入口或定时器里抛出异常不算崩溃。那次调用会失败，或者错误会写进日志，插件继续运行。

崩溃是指整个进程结束了，比如调用了 `sys.exit()`，或者原生代码出错。绝不要调用 `sys.exit()` 或 `os._exit()`。

- 在独立进程里，崩溃的插件会一直停着，直到用户启动它。[按需启动](#start-on-demand)的插件会在下次被调用时重新启动。
- 在共享进程里，一个插件崩溃会连累里面的所有插件。N.E.K.O 会把它们全部重新启动。如果进程里本来就只有这一个插件，或者它已经第二次被怀疑是祸首，就会移到独立进程。

## 按需启动 {#start-on-demand}

只负责响应调用的插件，不必一直运行。它可以先等着，不占内存，第一次被调用时才启动，闲一阵子再停下来（这叫冻结）。在 [`config.example.toml`](./plugin-toml#plugin-runtime) 里这样设：

```toml
[plugin_runtime]
auto_start = true
activation = "on_demand"
idle_freeze_seconds = 300
```

| 键 | 默认值 | 含义 |
|---|---|---|
| `activation` | `"always"` | `"on_demand"`：不随 N.E.K.O 一起启动。插件显示为**按需待命**，第一次被调用时才启动 |
| `idle_freeze_seconds` | 不设 | 连续这么多秒没有调用，就冻结插件，范围是 10 到 86400。不设的话，启动之后就一直运行 |

`config.example.toml` 只复制一次，所以你后来加进去的键，用户那边拿不到，你自己那份配置里也没有。见[一个值从哪里来](./storage#where-a-value-comes-from)。

用户可以在**插件 > 运行与租户**里改掉 `activation`。

下面的条件要全部满足。否则这两个键会被忽略，而且没有任何提示，插件会像普通插件一样启动和运行：

- `auto_start = true`，并且用户允许这个插件随 N.E.K.O 启动。
- 它的类型是 `plugin`，不是适配器，也不是插件工坊里的项目。
- 没有 [TSX 面板或使用说明](./hosted-ui)，也没有[本地 HTTP 服务](./static-ui#local-http-service)。
- 没有聊天工具（`@llm_tool`、`register_llm_tool`），没有自定义事件，也没有用 [`ctx.reply_tail`](./reply-tail)。
- 至少有一个入口不是运行时才创建的，并且每个入口公布的 schema 都带 `properties`。N.E.K.O 会替你生成这样的 schema。如果你自己写 `input_schema`，别漏了 `properties`。
- Python 文件最多 200 个，并且都能解析。

待命时，插件的任何部分都不运行：没有定时器，没有总线订阅，没有后台任务。N.E.K.O 启动之后、第一次调用之前也是这样。

- **什么时候唤醒**：它的入口被调用时，另一个[需要它某个入口](./plugin-toml#plugin-dependency)的插件启动时，用户启动它时，或者到了它自己约好的时间。
- **什么时候不会唤醒**：点击[聊天卡片](./chat-cards)上的按钮不会唤醒它。如果是用户把它停掉的，调用也不会让它启动。
- **更新之后**：如果新版本多了不能等着的东西，比如聊天工具或面板，N.E.K.O 会在大约 10 秒内自动启动它。
- **什么算空闲**：没有调用在运行，也没有新的调用进来。定时器、推送和后台任务都不算调用，所以拦不住冻结。如果你有这些东西，就加一个 [`can_freeze`](./decorators#sleep-and-wake-up) 钩子。它可以说「现在不行」，也可以要求在某个时间唤醒自己。

唤醒就是一次完整的启动，所以第一次调用会慢一些。冻结时依次是：`can_freeze`（两次）、`freeze`、保存状态、`shutdown`。之后唤醒时依次是：`startup`、`unfreeze`。

## 开发时热重载 {#hot-reload-while-developing}

从源码运行时，可以让 N.E.K.O 在你每次保存之后自动重载插件：

::: code-group

```powershell [Windows]
$env:NEKO_PLUGIN_HOT_RELOAD = "true"; uv run python launcher.py
```

```bash [macOS / Linux]
NEKO_PLUGIN_HOT_RELOAD=true uv run python launcher.py
```

:::

- 它盯着 `*.py` 和 `plugin.toml`，但不管 `vendor/` 里的。改动其他文件不会触发重载。
- 最后一次改动过去 1.5 秒后才重载。这个时间可以用 `NEKO_PLUGIN_HOT_RELOAD_DEBOUNCE` 改。
- 只重载正在运行的插件。你停掉的插件会一直停着。
- 清单或语法有错时，旧版本继续运行，日志里会有一条警告。
- 新版本启动失败时，插件会停下来。你下次保存时会再试一次。
- 打开了**开发中**的插件工坊项目不在监视范围内，要自己重载。如果有使魔（N.E.K.O 里专门干活的 Agent）在做这个项目，它可以代劳。

重载就是完整地重启一次。见[哪些会保留](#what-is-kept)。
