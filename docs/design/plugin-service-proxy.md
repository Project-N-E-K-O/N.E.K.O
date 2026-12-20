# 插件本地 HTTP / SSE / WebSocket 服务与同源反代

> 插件作者请看 [Static pages and local service](/plugins/static-ui#local-http-service)，那里有清单写法、示例和限制。本文是给改宿主的人看的设计记录。
>
> **文档性质：implemented design record。** 代码和测试是权威。本文定义 N.E.K.O 插件子进程暴露本地 HTTP/SSE/WebSocket 服务、经宿主插件服务器同源反代、并通过 `@service.asgi()` 与 `system.network:listen` 接入生命周期与权限系统的完整架构。

---

## 1. 背景与目标

传统 `mode = "static"` 插件只有静态文件托管与异步 `@plugin_entry`（`/runs`）机制，适合短任务和工具调用，不适合高频交互型 Web 应用、状态丰富的游戏/多媒体界面、以及需要自带 REST/SSE/WebSocket 后端的第三方插件（FastAPI / Starlette / Gradio / Streamlit 等）。

另一方面，直接让前端页面直连插件另开的第二个本机端口会带来跨源、全屏 SDK 失效（`display.js` 要求同源）、LAN/NAS/Docker 反向代理不可达、以及端口动态变化等问题。

因此引入「**插件独立进程本地服务端 + 宿主同源反代**」：

- 前端（无论内嵌 iframe、新标签页还是本地应用）统一只访问宿主同源路径 `/plugin/{plugin_id}/service/{path:path}`；
- 插件后端继续运行在各自的隔离插件子进程中，不进宿主进程，也不冲突各自 `vendor/` 依赖；
- `mode = "static"` 与 `mode = "service"` 共享同一个反代底座。

---

## 2. 进程与线程拓扑

```text
浏览器 / 外部本机调用方（同源 /plugin/{plugin_id}/service/...，无端口、URL 无 token）
  │  写请求：Origin + X-CSRF-Token（PluginPageMutationGuardedRoute）
  │  读请求：放行同源、本机直连与顶层 navigate；拦截不可信跨站后台 Fetch
  │  WebSocket：Origin 校验（或无 Origin 本机直连），防 CSWSH
  ▼
N.E.K.O 宿主插件服务器
└── plugin_service_proxy（/plugin/{plugin_id}/service/{path:path}）
      │  1. 校验 system.network:listen 未被拒绝（denied -> 403）
      │  2. 剥离 hop-by-hop + 宿主/外置网关凭据头；注入 X-Neko-Plugin-Token
      │  3. 隔离连接池（按 plugin_id 独立 httpx.AsyncClient）+ 流数量上限
      │  4. 响应剥离 hop-by-hop + Set-Cookie；仅重写指向插件内网地址的 Location
      ▼  loopback HTTP/WS (127.0.0.1:<OS 分配端口>, trust_env=False)
插件独立子进程（plugin/core/child_runner.py；启用服务的插件不进共享进程，也不进待机）
├── 主线程（命令事件循环）── 控制 RPC / @plugin_entry / @ui.context / PERMISSIONS_UPDATE
├── 定时器线程（如有）      ── @timer_interval
└── SDK HTTP 服务守护线程   ── uvicorn.Server（loopback:0 独立 asyncio loop）
      ├── 外层：TokenAuthAsgiMiddleware（常量时间比对 X-Neko-Plugin-Token + 注入 root_path）
      └── 内层：开发者 @service.asgi() 返回的 FastAPI / Starlette app（或 bind_port 外部进程）
```

---

## 3. Manifest 与 UI Surface 契约

### 3.1 `[plugin.service]`

```toml
[plugin.service]
enabled = true     # 启用本地服务与宿主 /plugin/{id}/service/* 反代
websocket = false  # 显式开启 WebSocket 反代（默认 false，最小暴露）
```

### 3.2 `[[plugin.ui.panel]]` `mode = "service"`

```toml
[[plugin.ui.panel]]
id = "main"
title = "My Service UI"
mode = "service"
entry = "/"        # 可选，默认 "/"；规范化后映射为 /plugin/{id}/service/<entry>
```

- `mode = "static"` 依然保留：页面由宿主 `FileResponse` 直出在 `/plugin/{id}/ui/`，页面内通过相对路径 `../service/...` 调反代端点。
- `mode = "service"` 适用于后端直出或需要服务端渲染的 UI：面板 iframe 直接挂载 `/plugin/{id}/service/...`（仅 `panel` 可用，支持 `open_in = "iframe" | "new_tab" | "same_tab"`）。iframe sandbox 保留 `allow-same-origin` 以兼容 `display.js` 与 `service.js`（因此接入方应注意封装后的第三方 Web UI 与宿主同源、共享站点存储/XSS 影响范围）。
- 当插件在列表页无显式静态 `open_ui` 目标但存在可用 `mode = "service"` 面板时，列表动作自动生成 `open_ui`（`open_in = "new_tab"`、`requires_running = true`）。
- 当插件未运行且 `surface.mode === "service"` 时，`HostedSurfaceFrame` 显示引导占位与「启动插件」按钮，复用 `usePluginStartGate()`（依次走 `uv.lock` 依赖安装 → 权限确认 → 启动），启动成功后自动加载服务 iframe。

---

## 4. SDK 契约（`plugin.sdk.plugin.service`）

### 4.1 主路径：`@service.asgi()`

```python
from fastapi import FastAPI
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, service


@neko_plugin
class MyPlugin(NekoPluginBase):
    @service.asgi()
    def create_app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/api/health")
        async def health():
            return {"ok": True}

        return app
```

- 支持同步函数（`def`）与异步函数（`async def`，启动期可用 `await self.config.get(...)` 等）。
- **依赖边界**：承载 ASGI 应用的 `uvicorn` 由宿主运行环境提供，插件开发者无需在 `pyproject.toml` 声明或 `vendor/` 打包 `uvicorn`；插件自带的 Web 框架（如 `fastapi`、`starlette`、`litestar`）仍按 `pyproject.toml` + `uv.lock` 流程声明与安装。
- SDK 自动绑定 `127.0.0.1:0` 空闲端口，在外层包裹 `TokenAuthAsgiMiddleware`（常量时间校验 `X-Neko-Plugin-Token` 后，按 ASGI 2.3 / `uvicorn --root-path` 规范原子恢复 `Host`/`scheme` 与 `root_path = "/plugin/{plugin_id}/service"` + `scope["path"]`/`raw_path` 前缀，使路由匹配、`request.url`、`url_for()`、`redirect_slashes` 与 `/docs` 全部对齐公开 URL；手写裸 ASGI 函数若不经 Starlette/FastAPI 路由器，需先从 `scope["path"]` 剥离 `scope["root_path"]` 再匹配内部路径），在 `startup` 阶段等待监听与 lifespan 就绪后通过 `STARTUP_RESULT` 回传 `service_port`；退出阶段优先停止 ASGI 服务（限时 `1.2s`）再执行后续清理。

### 4.2 逃生口：`self.service`

- `self.service.enabled`：是否启用了 `[plugin.service]`。
- `self.service.websocket_enabled`：是否开启了 WebSocket。
- `self.service.public_path`：`"/plugin/{plugin_id}/service/"`（带尾部斜杠，便于浏览器按目录解析 `./assets/...` 等相对路径资源）。
- `self.service.url`：`f"{host_base_url}/plugin/{plugin_id}/service/"`（宿主端口冲突回退后的真实反代基址）。
- `self.service.local_port`：当前绑定的内部环回端口（诊断/内部使用）。
- `self.service.token`：本次实例专属内层校验令牌 `X-Neko-Plugin-Token`。
- `self.service.bind_port(port: int)`：供 `startup` 或运行期启动外部 HTTP 子进程/框架后手动登记端口（仅允许 `1..65535`，支持启动后动态上报）。

---

## 5. 协议、性能与连接池隔离

- **HTTP/1.1 全双工流式**：
  - `GET/HEAD /plugin/{plugin_id}/service` 无尾部斜杠时返回站内路径 `307` 重定向至 `/plugin/{plugin_id}/service/`（保留 query string），使相对资源路径固定按 `/plugin/{plugin_id}/service/` 目录解析；
  - 上行大请求体经 `request.stream()` 流式转发，不在宿主整包缓冲（并对分块间停滞施加空闲超时）；
  - 下行经 `client.send(req, stream=True)` + `StreamingResponse` 分块透传（非 SSE 流式响应分块读取受 60s `DEFAULT_READ_TIMEOUT` 空闲超时保护），无损保留 `Range` / `206 Partial Content`、`ETag` / `304`、`HEAD`（只传响应头并立即关闭上游）。
- **SSE (`text/event-stream`)**：
  - 根据上游响应 `Content-Type: text/event-stream`（`200`）识别为 SSE 后，自动取消单次分块 `read` 超时，附加 `X-Accel-Buffering: no`，并在客户端断开连接或权限被吊销时立即取消并关闭上游流。
- **WebSocket**：
  - 仅在 `[plugin.service] websocket = true` 时开放，使用 `websockets` 与 Starlette `WebSocket` 进行文本/二进制帧双向转发；透传子协议协商与规范关闭码（将 1005/1006/1015 映射为 `1000`）。
- **按 `plugin_id` 隔离配额**：
  - 每个启用服务的插件拥有独立的 `httpx.AsyncClient(trust_env=False, follow_redirects=False)` 连接池：`max_connections = 32`、`max_keepalive_connections = 16`；
  - 默认超时：`connect = 2.0s`、`read = 60.0s`、`write = 60.0s`、`pool = 5.0s`；
  - 单插件活跃长连接（SSE + WebSocket）上限：`16`；
  - 插件 `stop` / `reload` / 进程死亡时，宿主立即取消活跃流并销毁该插件专属连接池；权限吊销时立即拒绝新请求并取消活跃 SSE/WebSocket 长连接。

---

## 6. 中度信任安全边界与权限集成

### 6.1 信任定位与合理防护（禁止过度防御）

插件运行在用户本机且同源，反代层不充当“防恶意本机代码提权”的沙箱，而是负责 **凭据终止（credential termination）与跨站请求收敛**，同时确保正常业务功能不受阻：

1. **外层浏览器防护**：
   - 写请求（`POST/PUT/PATCH/DELETE`）路由挂载 `PluginPageMutationGuardedRoute`（与 `/runs`、`/ui-api/push` 一致）；
   - `GET/HEAD/OPTIONS` 允许同源、无 Forwarding 元数据的本机直连、以及顶层导航（`Sec-Fetch-Mode: navigate` 且 `Sec-Fetch-Dest: document`，保障新标签页、OBS 浏览器源、以及桌面端本机环回/同源远程下的 OAuth 回跳），拦截跨站/不可信 `Referer` 子资源加载与未获信任 `Origin` 的跨站后台 Fetch（`Sec-Fetch-Site: cross-site` 且非顶层文档导航）；在远程反代场景（`NEKO_BEHIND_PROXY=1`）下，外层 `InstanceAccessMiddleware` 仍保持严格边界，不放行未鉴权的跨站跳转；
   - 响应默认补齐 `X-Frame-Options: SAMEORIGIN`（与同源前端嵌入兼容，阻止第三方站点点击劫持）；
   - WebSocket 握手在 `accept()` 前校验 `Origin`（`NEKO_BEHIND_PROXY=1` 下复用 `neko.instance_identity` 可信源校验，其余场景校验 `_trusted_origin`）或无 Forwarding 的本机直连。
2. **最小黑名单头清洗**（业务自定义头与 `Range`/`ETag` 等全部透传）：
   - **请求侧剥离**：RFC 9110 hop-by-hop 头、`Host`、`Accept-Encoding`（环回明文免除二次解压错位）、以及宿主/外置网关凭据头（`Cookie`、`Authorization`、`X-CSRF-Token`、`Forwarded`、`X-Real-IP`、`X-Forwarded-*`、`X-Neko-Plugin-Token`）。同时注入内层 `X-Neko-Plugin-Token` 与 `X-Forwarded-Proto/Host/Prefix`。
   - **响应侧剥离**：hop-by-hop 头与 `Set-Cookie`（防止覆盖同源宿主 Cookie）；补 `X-Content-Type-Options: nosniff`。
3. **重定向 `Location` 重写**：
   - 将指向 `http://127.0.0.1:<port>`、`https://localhost:<port>`、`//127.0.0.1:<port>` 等本地上游地址及未带插件公开表面前缀的相对重定向（含仅 `#fragment` 保留原 query）映射为 `/plugin/{plugin_id}/service...`；仅对已显式指向 `/plugin/{plugin_id}/service` 或 `/plugin/{plugin_id}/ui` 子树的站内路径免除重复加前缀（不豁免 `/stop` 等宿主管理路由），**外部重定向（如 OAuth 登录跳转）原样透传**。前端辅助脚本 `/plugin-ui-sdk/service.js` 在同源写请求未显式指定 `mode`（且未设 `redirect: 'manual' | 'error'`）时默认采用 `mode: 'same-origin'` 防止开放重定向外泄 `X-CSRF-Token`，同时完整保留调用方显式传入的 `mode` / `redirect` 选项。
4. **内层实例隔离**：
   - 每次启动签发 32 字节随机 `service_token`；子进程 `@service.asgi()` 默认校验 `X-Neko-Plugin-Token`，未携带或错误一律 `403` / WS `4403`，避免同机其他页面/进程绕过宿主直连内部端口。

### 6.2 权限系统接入（复用 `system.network:listen`）

- 继续使用权限目录中已有的 **`system.network:listen`**（`TIER_LOW`、8 语言 UI 文案齐全）。
- `PRIVACY_GROUPS` 中 `"listen"` 分组标记 `partial_block = True`：表示通过宿主反代暴露的服务受权限拦截（当状态为 `denied` 或权限存储读取失败时，反代层采用无状态 **fail-closed** 策略直接返回 `403 PLUGIN_PERMISSION_DENIED` 并立即切断既有 SSE/WebSocket 长连接；区别于在主事件循环做非阻断观察审计的 `capability_gate`，反代作为真实拦截边界运行在工作线程，不做退避旧缓存放行，确保吊销权限零窗口生效），而插件自行裸开 `socket` 端口仍按既有机制仅做静态披露。
- `capability_analysis.py` 静态扫描同步识别 `@service.asgi`、`service.bind_port` 与 `[plugin.service] enabled = true`。
