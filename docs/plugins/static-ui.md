# Static pages and local service

Give your plugin its own HTML page, written with any JavaScript you like, or run your own web server behind N.E.K.O's address. You need this page when a [TSX panel](./hosted-ui) is not enough. For buttons, forms and tables, the TSX panel is less work.

## Register a static page

Put an `index.html` into a folder named `static`:

```text
my_plugin/
  plugin.toml
  __init__.py
  static/index.html
```

That is all. The page appears under **Panel** on the plugin's page, with no manifest entry and no Python code. Its address is `/plugin/my_plugin/ui/`. Other files in `static/` are served next to it, so `<script src="app.js">` loads `static/app.js`. The page also opens while the plugin is off.

Declare the panel when you want a title, more pages or a permission:

```toml
[[plugin.ui.panel]]
id = "main"
title = "My Plugin"
entry = "static/index.html"
permissions = ["state:read", "file:download"]

[[plugin.ui.panel]]
id = "reports"
title = "Reports"
entry = "static/reports.html"
```

- `entry` must start with `static/`. For a page in another folder, the panel opens `static/index.html` instead.
- `static/index.html` must exist, even if you declare other pages.
- `file:download` lets the page start downloads. The user's browser decides where the file goes.
- If you also have a TSX panel and its `id` is not `main`, both panels are shown. To hide the automatic one, set `expose_legacy_static_panel = false` in `[plugin.ui]`.
- There are no translated copies such as `index.ja.html`. Load the texts [from the page](#requests-the-page-can-send). The page is loaded again when the user changes the language.

**Another folder.** Call `register_static_ui()` from the `startup` handler:

```python
@lifecycle(id="startup")
async def startup(self, **_):
    if not self.register_static_ui("web"):
        self.logger.warning("web/index.html is missing")
```

It returns `False` when the folder or its `index.html` does not exist. The folder must be inside the plugin folder and must not be a symbolic link. For pages that your plugin writes itself, use its data folder and pass the full path: `str(self.data_path("web"))`. This page appears as the automatic panel too, but only while the plugin is on.

**Caching.** The entry page is never cached. Every other file is checked on each use and downloaded again only when its size or modification time changed, so an update is visible on the next load. If you replace a file and keep both its size and its time, change its name. To let browsers use their copy without asking, for example for big images, call `register_static_ui("static", cache_control="max-age=3600")` in the `startup` handler.

**The page shares an address with N.E.K.O.** Start your `localStorage` keys with your plugin id, because other plugins use the same storage. Never put text from outside into `innerHTML`: a script hidden in it could control N.E.K.O.

## Call your plugin from the page

Start an entry with `POST /runs`, wait until it ends, then read the result. Any `@plugin_entry` of your plugin works; `@ui.action` is not needed. Change `my_plugin` to your plugin id. This example calls an entry `greet` that takes `name` and returns `Ok({"message": ...})`.

```html
<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>My Plugin</title>
    <script src="/plugin-ui-sdk/service.js"></script>
  </head>
  <body>
    <button id="greet">Greet</button>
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
          answer.textContent = (await callEntry("greet", { name: "Mika" })).message
        } catch (error) {
          answer.textContent = error.message
        }
      }
    </script>
  </body>
</html>
```

`callEntry()` returns the value inside your `Ok(...)`. If the entry returns `Err(...)`, raises, or the plugin is off, the run ends as `failed` with the reason in `run.error.message`. Your own error text comes after a technical prefix there: `Plugin '...' entry '...' execution failed: ...`. To show a clean sentence, return it in `Ok({...})`. A plugin on [standby](./runtime-model#start-on-demand) is started by the call.

An entry without its own `timeout` is stopped after 300 seconds, and the run ends as `timeout`. See [Timeouts](./runtime-model#timeouts).

### Requests the page can send

| Request | Purpose |
|---------|---------|
| `POST /runs` with `{ plugin_id, entry_id, args, idempotency_key? }` | Starts an entry. Answers `{ run_id, status }` |
| `GET /runs/{run_id}` | `status` is `queued`, `running`, `cancel_requested`, `succeeded`, `failed`, `canceled` or `timeout`. Also `error`, and `progress`, `stage`, `message` if the entry reports them. After `succeeded`, `result_refs` holds the `export_item_id` of the value your entry returned |
| `GET /runs/{run_id}/export` | The results, as in the example: 200 at a time, or as many as `?limit=` says, at most 2000. If there are more, `next_after` is set. Send it as `?after=` to get the next ones. |
| `POST /runs/{run_id}/cancel` | Stops the run |
| `GET /plugin/{plugin_id}/ui-api/events` | An event stream. It sends `{ "type": "run", "run_id": ..., "status": ... }` when a run of your plugin ends, so you do not have to ask again and again. Ignore messages with another `type` |
| `GET /plugin/{plugin_id}/ui-api/locale` | `{ "locale": "zh-TW" }`: the language of N.E.K.O, one of `zh-CN`, `zh-TW`, `en`, `ja`, `ko`, `ru`, `es`, `pt` |
| `GET /plugin/{plugin_id}/ui-api/i18n/{locale}.json` | The file `i18n/{locale}.json` of your plugin. A missing language answers 404: load your base language then. Browsers keep the answer for 5 minutes |

Send the same `idempotency_key`, any text that is not blank, when you repeat a `POST /runs` that got lost. As long as N.E.K.O still keeps the first run, you get that one back, and the entry does not run twice. Use a new key for every new action, because `args` are not compared.

By default, N.E.K.O keeps the 500 newest finished runs of all plugins together.

For data that changes all the time, use a [local HTTP service](#local-http-service) with its own event stream.

## CSRF token

Send the header `X-CSRF-Token` with every `POST`, `PUT`, `PATCH` and `DELETE` request to N.E.K.O. The helper does it for you:

```html
<script src="/plugin-ui-sdk/service.js"></script>
```

- `NekoPluginService.fetch(url, options)` takes the same arguments as `fetch()`. It adds the token to write requests to the same address, and fetches a new token once if the old one is refused.
- `NekoPluginService.getCsrfToken({ forceRefresh })` gives you the token itself.

Without the helper, read `csrf_token` from `GET /security/csrf-token` and send it as `X-CSRF-Token`. If the answer is `403` with the response header `X-CSRF-Failure: token`, get a new token and try once more.

Always send the token. For `POST /runs` and a few other requests that plugin pages use, a normal installation also accepts a page without one, so that older pages keep working. Do not rely on it. Requests that start, stop or change plugins always need the token, and the operator of a public server can require it everywhere. Without it, the answer is then `403` with the code `csrf_validation_failed`. A wrong token is always refused.

TSX panels and chat cards do not need this. N.E.K.O sends the token for them.

## Focus and fullscreen

A panel can ask for more room. `focus` hides the sidebar and the page controls. `fullscreen` fills the screen. The user is asked each time. Guides cannot use it.

In a static page or a service page:

```html
<script src="/plugin-ui-sdk/display.js"></script>
<button id="expand">Expand</button>
<script>
  document.getElementById("expand").onclick = async () => {
    const result = await NekoPluginDisplay.requestMode("focus")
    if (result.status !== "applied") console.log("Not expanded:", result.status)
  }
</script>
```

In a TSX panel, the same functions are in `props.api.display`:

```tsx
const result = await props.api.display.requestMode("fullscreen")
```

| Function | Result |
|----------|--------|
| `requestMode("focus" \| "fullscreen")` | `{ status, state, reason? }` after the user has answered |
| `exit()` | `{ status, state, reason? }`. Back to the layout from before |
| `getState()` | `{ mode, supportedModes }`. `mode` is `normal`, `focus` or `fullscreen` |
| `onStateChange(listener)` | Calls `listener(state)` on every change. Returns a function that stops it. In TSX, call that function in the cleanup of your effect |

| `status` | Meaning |
|----------|---------|
| `applied` | Done, or the panel was already in this mode |
| `declined` | The user said no |
| `unsupported` | The mode is not in `supportedModes`, the panel is not visible, or the page was opened in its own tab |
| `busy` | Another request or another fullscreen view is still open |
| `cancelled` | The panel was closed or replaced |
| `failed` | The browser refused. There is no automatic switch to the other mode |

In focus mode, Esc leaves focus mode. If your own dialog closes on Esc, call `event.preventDefault()` in its key handler. Otherwise one key press closes the dialog and leaves focus mode too. `Modal` of the TSX components does this already.

## Local HTTP service

Run your own FastAPI, Starlette or other ASGI app inside the plugin. N.E.K.O serves it at `/plugin/{plugin_id}/service/`, on its own address, with HTTP, server-sent events (SSE) and WebSocket. Use it for live data, many small requests, or an existing web app.

```toml
[plugin.service]
enabled = true

[[plugin.ui.panel]]
id = "main"
title = "Live"
mode = "service"
entry = "/"

[permissions.require]
"system.network:listen" = { reason = "Show its live page inside N.E.K.O" }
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

Add `fastapi` to the dependencies in `pyproject.toml`: see [Use Python packages in a plugin](./project-python-packages). The server program itself (uvicorn) comes with N.E.K.O.

What to know:

- `create_app` can be `def` or `async def`. It runs after the `startup` handler, so things you create in `startup` are ready. If it raises, or the app is not ready within 10 seconds, the plugin log shows `Error starting plugin service`. The rest of the plugin keeps running, as after a [failed `startup`](./runtime-model#start).
- Use addresses without a leading `/` in your page (`api/clock`). A static page reaches the service at `../service/api/clock`.
- Use `NekoPluginService.fetch()` for write requests: see [CSRF token](#csrf-token).
- Your routes run on their own event loop in another thread than your entries and `create_app`. Open async clients in the `lifespan` of your app, not in `create_app`. Do not share `asyncio` locks, queues or clients between routes and entries. Protect shared data with `threading.Lock`. See [Event loops and blocking calls](./runtime-model#event-loops-and-blocking-calls).
- `mode = "service"` works for panels only. `entry` is a route of your app, not a file, and defaults to `/`. The panel needs the plugin to be on; otherwise it shows a start button.
- If the user refuses `system.network:listen`, N.E.K.O answers `403` and closes open streams. See [Permissions](./permissions).
- A plugin with a service always has its own process and is never put on standby.

**WebSocket** is off until you write `websocket = true` in `[plugin.service]`. The browser then connects to `/plugin/{plugin_id}/service/<your route>` with `ws://` or `wss://`.

**A server you start yourself**, for example a Gradio program in a subprocess: leave out `@service.asgi()` and call `self.service.bind_port(8501)` when it listens on `127.0.0.1`. Requests that come through N.E.K.O carry the header `X-Neko-Plugin-Token`. Compare it with `self.service.token`, otherwise every program on the computer can call your server directly. `@service.asgi()` does this check for you. N.E.K.O removes `/plugin/{plugin_id}/service` from the path before it passes a request on. If your server writes absolute addresses, set its public path to `self.service.public_path`. Starting a program also needs the permission `system.process:spawn`.

| `self.service` | Meaning |
|----------------|---------|
| `enabled`, `websocket_enabled` | What `plugin.toml` says |
| `public_path` | `/plugin/{plugin_id}/service/` |
| `url` | The same with N.E.K.O's address in front |
| `local_port` | Port of your server on this computer, or `None` |
| `token` | Value of `X-Neko-Plugin-Token` for this start |
| `bind_port(port)` | Connects a server you started. Raises `RuntimeError` if the service is not enabled, `ValueError` outside 1 to 65535 |

**Logins.** N.E.K.O removes `Cookie` and `Authorization` from requests and `Set-Cookie` from answers. A login that uses cookies or the `Authorization` header does not work. Other headers of your own pass through.

| Limit per plugin | Value |
|------------------|-------|
| Requests at the same time | 32. More wait for 5 seconds, then get `504` |
| Open SSE and WebSocket streams | 16 |
| Time until your app starts to answer, and between two parts of an answer | 60 seconds; SSE may pause longer once it has started |
| One WebSocket message | 16 MiB |

| Answer | `X-Error-Code` | Cause |
|--------|----------------|-------|
| 503 | `PLUGIN_SERVICE_UNAVAILABLE` | The plugin is off, the service is not enabled, or your app did not start |
| 503 | `PLUGIN_SERVICE_STREAM_LIMIT` | 16 streams are open |
| 502 | `PLUGIN_SERVICE_BAD_GATEWAY` | Your server does not accept connections, or broke the connection |
| 504 | `PLUGIN_SERVICE_TIMEOUT` | Your app did not answer in time |
| 403 | `PLUGIN_PERMISSION_DENIED` | The user refused `system.network:listen` |
| 403 | `csrf_validation_failed` | Wrong or missing token, or a write request from another website |
| 403 | `origin_not_allowed`, `cross_site_blocked` | A read request from another website |

A refused WebSocket never opens. The browser reports close code `1006` in every case and does not say why. Check in this order: the plugin is on, `websocket = true`, the permission is not refused, fewer than 16 streams are open, your app has the route and accepts the connection.
