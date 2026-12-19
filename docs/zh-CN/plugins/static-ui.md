# 静态页面和本地服务

给插件做一个自己的 HTML 页面，JavaScript 想怎么写都行；或者在 N.E.K.O 的地址下运行你自己的 Web 服务器。[TSX 面板](./hosted-ui)不够用时，才需要看这一页。只是按钮、表单和表格的话，TSX 面板更省事。

## 注册静态页面 {#register-a-static-page}

在名为 `static` 的文件夹里放一个 `index.html`：

```text
my_plugin/
  plugin.toml
  __init__.py
  static/index.html
```

这样就好了。不用改清单，也不用写 Python 代码，页面就会出现在插件详情页的**面板**里。它的地址是 `/plugin/my_plugin/ui/`。`static/` 里的其他文件也在同一个地址下，所以 `<script src="app.js">` 加载的就是 `static/app.js`。插件关着时，这个页面也能打开。

想要标题、更多页面或者某个权限，就把面板声明出来：

```toml
[[plugin.ui.panel]]
id = "main"
title = "我的插件"
entry = "static/index.html"
permissions = ["state:read", "file:download"]

[[plugin.ui.panel]]
id = "reports"
title = "报告"
entry = "static/reports.html"
```

- `entry` 必须以 `static/` 开头。如果页面在别的文件夹里，面板打开的会是 `static/index.html`。
- 就算声明了其他页面，也必须有 `static/index.html`。
- `file:download` 让页面可以发起下载。文件存到哪里，由用户的浏览器决定。
- 如果你还有一个 TSX 面板，而它的 `id` 不是 `main`，两个面板都会显示。要隐藏自动出现的那个，在 `[plugin.ui]` 里设置 `expose_legacy_static_panel = false`。
- 没有 `index.ja.html` 这种翻译副本。文本要[在页面里](#requests-the-page-can-send)加载。用户切换语言时，页面会重新加载。

**换一个文件夹。** 在 `startup` 钩子里调用 `register_static_ui()`：

```python
@lifecycle(id="startup")
async def startup(self, **_):
    if not self.register_static_ui("web"):
        self.logger.warning("找不到 web/index.html")
```

文件夹或其中的 `index.html` 不存在时，它返回 `False`。这个文件夹必须在插件文件夹里，而且不能是符号链接。如果页面由插件自己生成，就放在它的数据文件夹里，并传入完整路径：`str(self.data_path("web"))`。这样的页面也会作为自动面板出现，但只在插件开着时才有。

**缓存。** 入口页面从不缓存。其他文件每次使用时都会检查一遍，只有大小或修改时间变了才重新下载，所以更新后下次加载就能看到。如果替换了文件，大小和时间却都没变，就给它换个名字。想让浏览器不询问就直接用自己的副本（比如大图片），在 `startup` 钩子里调用 `register_static_ui("static", cache_control="max-age=3600")`。

**这个页面和 N.E.K.O 共用一个地址。** `localStorage` 的键要以你的插件 id 开头，因为其他插件用的是同一份存储。千万不要把外部来的文本放进 `innerHTML`：里面如果藏着脚本，就可能控制 N.E.K.O。

## 从页面调用你的插件 {#call-your-plugin-from-the-page}

用 `POST /runs` 启动一个入口，等它结束，再读取结果。插件的任何 `@plugin_entry` 都可以，不需要 `@ui.action`。把 `my_plugin` 换成你的插件 id。这个例子调用入口 `greet`，它接收 `name`，返回 `Ok({"message": ...})`。

```html
<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>我的插件</title>
    <script src="/plugin-ui-sdk/service.js"></script>
  </head>
  <body>
    <button id="greet">打招呼</button>
    <p id="answer"></p>
    <script>
      async function getJson(url) {
        const answer = await fetch(url)
        if (!answer.ok) throw new Error(`HTTP ${answer.status}`)
        return answer.json()
      }

      async function callEntry(entryId, args) {
        const started = await NekoPluginService.fetch("/runs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ plugin_id: "my_plugin", entry_id: entryId, args }),
        })
        if (!started.ok) throw new Error(`HTTP ${started.status}`)
        const { run_id } = await started.json()

        let run
        for (;;) {
          run = await getJson(`/runs/${run_id}`)
          if (run.status === "succeeded") break
          if (["failed", "canceled", "timeout"].includes(run.status)) {
            throw new Error(run.error?.message || run.status)
          }
          await new Promise((resolve) => setTimeout(resolve, 300))
        }

        for (let after = ""; ; ) {
          const page = await getJson(`/runs/${run_id}/export?after=${encodeURIComponent(after)}`)
          const result = page.items.find((item) => run.result_refs.includes(item.export_item_id))
          if (result || !page.next_after) return result?.json?.data
          after = page.next_after
        }
      }

      document.getElementById("greet").onclick = async () => {
        const answer = document.getElementById("answer")
        try {
          answer.textContent = (await callEntry("greet", { name: "小雨" })).message
        } catch (error) {
          answer.textContent = error.message
        }
      }
    </script>
  </body>
</html>
```

`callEntry()` 返回你的 `Ok(...)` 里的值。如果入口返回 `Err(...)`、抛出异常，或者插件关着，这次运行会以 `failed` 结束，原因在 `run.error.message` 里。你自己写的错误文本前面会带一段技术性的前缀：`Plugin '...' entry '...' execution failed: ...`。想显示一句干净的话，就把它放进 `Ok({...})` 返回。[待命](./runtime-model#start-on-demand)中的插件会被这次调用启动。

没有自己设置 `timeout` 的入口，300 秒后会被停掉，这次运行以 `timeout` 结束。见[超时](./runtime-model#timeouts)。

### 页面能发送的请求 {#requests-the-page-can-send}

| 请求 | 用途 |
|---------|---------|
| `POST /runs`，内容是 `{ plugin_id, entry_id, args, idempotency_key? }` | 启动一个入口，返回 `{ run_id, status }` |
| `GET /runs/{run_id}` | `status` 是 `queued`、`running`、`cancel_requested`、`succeeded`、`failed`、`canceled` 或 `timeout`。另外还有 `error`，入口上报过的话还有 `progress`、`stage`、`message`。`succeeded` 之后，`result_refs` 里是入口返回值的 `export_item_id` |
| `GET /runs/{run_id}/export` | 结果，用法见上面的例子。一次给 200 条，可以用 `?limit=` 调整，最多 2000 条。还有更多时会带上 `next_after`，把它作为 `?after=` 传回去就能取下一批 |
| `POST /runs/{run_id}/cancel` | 停止这次运行 |
| `GET /plugin/{plugin_id}/ui-api/events` | 事件流。你的插件有一次运行结束时，它会发来 `{ "type": "run", "run_id": ..., "status": ... }`，这样就不用反复查询了。`type` 是别的值的消息请忽略 |
| `GET /plugin/{plugin_id}/ui-api/locale` | `{ "locale": "zh-TW" }`：N.E.K.O 当前的语言，是 `zh-CN`、`zh-TW`、`en`、`ja`、`ko`、`ru`、`es`、`pt` 之一 |
| `GET /plugin/{plugin_id}/ui-api/i18n/{locale}.json` | 你的插件里的文件 `i18n/{locale}.json`。没有这种语言时返回 404，这时就加载你的基准语言。浏览器会把结果保留 5 分钟 |

`POST /runs` 中途丢了、需要重发时，用同一个 `idempotency_key`。只要 N.E.K.O 还留着第一次的那次运行，你就会拿到它，入口不会跑两遍。每个新的动作都要换一个新的 `idempotency_key`，因为 `args` 不参与比较。

N.E.K.O 默认只保留最近结束的 500 次运行，所有插件加在一起算。

如果数据一直在变，就用[本地 HTTP 服务](#local-http-service)，自己提供事件流。

## CSRF token {#csrf-token}

发给 N.E.K.O 的每个 `POST`、`PUT`、`PATCH` 和 `DELETE` 请求都要带上请求头 `X-CSRF-Token`。用这个辅助脚本就不用自己管：

```html
<script src="/plugin-ui-sdk/service.js"></script>
```

- `NekoPluginService.fetch(url, options)` 的参数和 `fetch()` 一样。发往同一地址的写请求，它会自动加上 token；旧 token 被拒绝时，它会重新取一次。
- `NekoPluginService.getCsrfToken({ forceRefresh })` 直接给你 token。

不用辅助脚本的话，从 `GET /security/csrf-token` 读出 `csrf_token`，作为 `X-CSRF-Token` 发送。如果返回 `403`，并且响应头里有 `X-CSRF-Failure: token`，就取一个新 token，再试一次。

在普通安装的 N.E.K.O 上，由 N.E.K.O 自己提供的页面不发 token 也能用，因为这时 N.E.K.O 只检查请求从哪里来。别的地址或端口上的页面不一样：要先由管理员[放行它的来源](/zh-CN/config/environment-vars#plugin-runtime)。公开服务器的管理员可以要求必须带 token。这样的服务器会拒绝不带 token 的页面，返回 `403` 和错误码 `csrf_validation_failed`。错误的 token 在哪里都会被拒绝。

TSX 面板和聊天卡片不用管这个，N.E.K.O 会替它们发送 token。

## 专注模式和全屏 {#focus-and-fullscreen}

面板可以要求更大的空间。`focus` 隐藏侧栏和页面上的操作按钮，`fullscreen` 占满整个屏幕。每次都会先问用户。使用说明不能用这个功能。

在静态页面或服务页面里：

```html
<script src="/plugin-ui-sdk/display.js"></script>
<button id="expand">放大</button>
<script>
  document.getElementById("expand").onclick = async () => {
    const result = await NekoPluginDisplay.requestMode("focus")
    if (result.status !== "applied") console.log("没有放大：", result.status)
  }
</script>
```

在 TSX 面板里，同样的函数在 `props.api.display` 上：

```tsx
const result = await props.api.display.requestMode("fullscreen")
```

| 函数 | 结果 |
|----------|--------|
| `requestMode("focus" \| "fullscreen")` | 用户回答之后得到 `{ status, state, reason? }` |
| `exit()` | `{ status, state, reason? }`。回到之前的布局 |
| `getState()` | `{ mode, supportedModes }`。`mode` 是 `normal`、`focus` 或 `fullscreen` |
| `onStateChange(listener)` | 每次变化时调用 `listener(state)`。返回一个用来停止监听的函数。在 TSX 里，把这个函数放到 effect 的清理函数里调用 |

| `status` | 含义 |
|----------|---------|
| `applied` | 已经切换，或者面板本来就是这个模式 |
| `declined` | 用户拒绝了 |
| `unsupported` | `supportedModes` 里没有这个模式，面板不可见，或者页面是在单独的标签页里打开的 |
| `busy` | 还有别的请求没结束，或者别的全屏画面还开着 |
| `cancelled` | 面板关闭了，或者换成了别的 |
| `failed` | 浏览器拒绝了。不会自动改用另一个模式 |

在专注模式里，按 Esc 会退出专注模式。如果你自己的对话框也用 Esc 关闭，就在按键处理函数里调用 `event.preventDefault()`。否则按一次键，对话框关了，专注模式也退出了。TSX 组件里的 `Modal` 已经这样做了。

## 本地 HTTP 服务 {#local-http-service}

在插件里运行你自己的 FastAPI、Starlette 或其他 ASGI 应用。N.E.K.O 把它放在自己地址下的 `/plugin/{plugin_id}/service/`，支持 HTTP、服务器推送事件（SSE）和 WebSocket。适合实时数据、大量的小请求，或者已经写好的 Web 应用。

```toml
[plugin.service]
enabled = true

[[plugin.ui.panel]]
id = "main"
title = "实时"
mode = "service"
entry = "/"

[permissions.require]
"system.network:listen" = { reason = "在 N.E.K.O 里显示它的实时页面" }
```

```python
import asyncio
import json
import time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, service

PAGE = """<!doctype html>
<meta charset="utf-8">
<p id="clock">...</p>
<script>
  const events = new EventSource("api/clock")
  events.onmessage = (event) => {
    document.getElementById("clock").textContent = JSON.parse(event.data).time
  }
</script>
"""


@neko_plugin
class LiveClockPlugin(NekoPluginBase):
    @service.asgi()
    def create_app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/", response_class=HTMLResponse)
        async def index() -> str:
            return PAGE

        @app.get("/api/clock")
        async def clock() -> StreamingResponse:
            async def stream():
                while True:
                    message = json.dumps({"time": time.strftime("%H:%M:%S")})
                    yield f"data: {message}\n\n"
                    await asyncio.sleep(1)

            return StreamingResponse(stream(), media_type="text/event-stream")

        return app
```

把 `fastapi` 加进 `pyproject.toml` 的依赖里，见[在插件里使用 Python 包](./project-python-packages)。服务器程序本身（uvicorn）由 N.E.K.O 自带。

要知道的几件事：

- `create_app` 可以是 `def`，也可以是 `async def`。它在 `startup` 钩子之后运行，所以你在 `startup` 里创建的东西这时已经准备好了。如果它抛出异常，或者应用 10 秒内没准备好，插件日志里会有 `Error starting plugin service`。插件的其他部分照常运行，和 [`startup` 失败](./runtime-model#start)时一样。
- 页面里的地址不要以 `/` 开头（写 `api/clock`）。静态页面用 `../service/api/clock` 访问这个服务。
- 写请求用 `NekoPluginService.fetch()`，见 [CSRF token](#csrf-token)。
- 你的路由有自己的事件循环，和入口、`create_app` 不在同一个线程里。异步客户端要在应用的 `lifespan` 里打开，不要在 `create_app` 里打开。路由和入口之间不要共用 `asyncio` 的锁、队列或客户端。共用的数据用 `threading.Lock` 保护。见[事件循环和阻塞调用](./runtime-model#event-loops-and-blocking-calls)。
- `mode = "service"` 只能用在面板上。这时 `entry` 是应用里的一条路由，不是文件，默认是 `/`。插件开着时面板才能用，否则它会显示一个启动按钮。
- 如果用户拒绝了 `system.network:listen`，N.E.K.O 会返回 `403`，并关闭已经打开的流。见[权限](./permissions)。
- 带服务的插件总是有自己的独立进程，也从不进入待命。

**WebSocket** 默认是关的，在 `[plugin.service]` 里写上 `websocket = true` 才会打开。之后浏览器用 `ws://` 或 `wss://` 连接 `/plugin/{plugin_id}/service/<你的路由>`。

**自己启动的服务器**，比如子进程里的 Gradio 程序：不写 `@service.asgi()`，等它开始监听 `127.0.0.1` 后，调用 `self.service.bind_port(8501)`。经过 N.E.K.O 的请求都带有请求头 `X-Neko-Plugin-Token`。要拿它和 `self.service.token` 比对，否则电脑上的任何程序都能直接调用你的服务器。用 `@service.asgi()` 时，这一步已经替你做了。N.E.K.O 转发请求前，会从路径里去掉 `/plugin/{plugin_id}/service`。如果你的服务器会输出绝对地址，就把它的公开路径设成 `self.service.public_path`。启动程序还需要 `system.process:spawn` 权限。

| `self.service` | 含义 |
|----------------|---------|
| `enabled`、`websocket_enabled` | `plugin.toml` 里写的值 |
| `public_path` | `/plugin/{plugin_id}/service/` |
| `url` | 同上，前面加上 N.E.K.O 的地址 |
| `local_port` | 你的服务器在这台电脑上的端口，没有时是 `None` |
| `token` | 这次启动的 `X-Neko-Plugin-Token` 的值 |
| `bind_port(port)` | 接入你自己启动的服务器。服务没有启用时抛出 `RuntimeError`，端口不在 1 到 65535 之间时抛出 `ValueError` |

**登录。** N.E.K.O 会去掉请求里的 `Cookie` 和 `Authorization`，以及响应里的 `Set-Cookie`。靠 cookie 或 `Authorization` 请求头的登录方式不能用。你自己的其他请求头会原样通过。

| 每个插件的限制 | 值 |
|------------------|-------|
| 同时处理的请求 | 32 个。多出来的等 5 秒，然后收到 `504` |
| 打开的 SSE 和 WebSocket 流 | 16 个 |
| 应用开始响应前的时间，以及响应的两段数据之间的间隔 | 60 秒；SSE 开始之后可以停得更久 |
| 一条 WebSocket 消息 | 16 MiB |

| 响应 | `X-Error-Code` | 原因 |
|--------|----------------|-------|
| 503 | `PLUGIN_SERVICE_UNAVAILABLE` | 插件关着，服务没有启用，或者你的应用没有启动起来 |
| 503 | `PLUGIN_SERVICE_STREAM_LIMIT` | 已经有 16 个流开着 |
| 502 | `PLUGIN_SERVICE_BAD_GATEWAY` | 你的服务器不接受连接，或者中途断开了连接 |
| 504 | `PLUGIN_SERVICE_TIMEOUT` | 你的应用没有及时响应 |
| 403 | `PLUGIN_PERMISSION_DENIED` | 用户拒绝了 `system.network:listen` |
| 403 | `csrf_validation_failed` | token 错误或缺失，或者写请求来自别的网站 |
| 403 | `origin_not_allowed`、`cross_site_blocked` | 读请求来自别的网站 |

WebSocket 被拒绝时根本不会打开。不管什么原因，浏览器给出的关闭码都是 `1006`，不会说明为什么。按这个顺序检查：插件开着；写了 `websocket = true`；权限没有被拒绝；打开的流不到 16 个；你的应用有这条路由，并且接受了连接。
