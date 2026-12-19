# 适配器

适配器是一种插件，用来把 N.E.K.O 和外部协议接起来。它接收外部协议格式的请求，再转给插件的入口。大多数作者用不到它。

下面这些情况不需要适配器：

- **使用 MCP 服务器**。自带的 **MCP 适配器**插件会连接 MCP 服务器，把它们的工具变成 N.E.K.O 的入口。反过来不行：它不会把 N.E.K.O 的插件提供给 MCP 客户端。
- **调用 Web 服务**。写一个普通的[插件](./quick-start)就行。
- **提供 HTTP 服务**。见[本地 HTTP 服务](./static-ui#local-http-service)。

想找线程、阻塞调用或事件循环的内容？见[插件怎么运行](./runtime-model)。

## 创建适配器 {#create-an-adapter}

```bash
uv run neko-plugin init my_bridge --type adapter
```

它和普通插件有两处不同：`plugin.toml` 里写着 `type = "adapter"`，类继承的是 `NekoAdapterPlugin`。

```toml
[plugin]
id = "my_bridge"
name = "我的桥接"
version = "0.1.0"
type = "adapter"
entry = "plugin.plugins.my_bridge:MyBridgePlugin"
```

`NekoPluginBase` 能做的，`NekoAdapterPlugin` 都能做。

## 完整的例子 {#a-complete-example}

SDK 里有一个网关，每个请求都要走同样的几步：转换、检查、选目标、调用、答复。下面的适配器就用它。它读取一个 JSON 请求，比如 `{"entry": "hello_world:hello", "args": {}}`，调用那个入口，再返回答复。

请求是从一个入口进来的，所以可以直接在插件管理器里试。[创建你的第一个插件](./quick-start)里的 `hello_world` 要先运行起来。把代码放进 `__init__.py`：

```python
import json
from dataclasses import asdict
from uuid import uuid4

from plugin.sdk.adapter import (
    AdapterGatewayCore,
    CallablePluginInvoker,
    DefaultPolicyEngine,
    DefaultResponseSerializer,
    DefaultRouteEngine,
    ExternalRequest,
    GatewayAction,
    GatewayRequest,
    NekoAdapterPlugin,
)
from plugin.sdk.plugin import Err, Ok, SdkError, neko_plugin, plugin_entry, unwrap


class NoTransport:
    """请求由入口递过来，所以这里没有东西要收发。"""

    protocol_name = "my_protocol"

    async def start(self):
        return Ok(None)

    async def stop(self):
        return Ok(None)

    async def recv(self):
        return Err(SdkError("用不到"))

    async def send(self, response):
        return Ok(None)


class MyNormalizer:
    """转换外部程序发来的请求。"""

    async def normalize(self, incoming):
        plugin_id, _, entry_id = str(incoming.payload.get("entry", "")).partition(":")
        if not plugin_id or not entry_id:
            return Err(SdkError("entry 要写成 'plugin_id:entry_id' 这样"))
        return Ok(
            GatewayRequest(
                request_id=incoming.request_id,
                protocol=incoming.protocol,
                action=GatewayAction.TOOL_CALL,
                source_app=incoming.connection_id,
                trace_id=incoming.request_id,
                params=incoming.payload.get("args") or {},
                target_plugin_id=plugin_id,
                target_entry_id=entry_id,
            )
        )


@neko_plugin
class MyBridgePlugin(NekoAdapterPlugin):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.gateway = AdapterGatewayCore(
            transport=NoTransport(),
            normalizer=MyNormalizer(),
            policy=DefaultPolicyEngine(allowed_plugin_ids={"hello_world"}),
            router=DefaultRouteEngine(),
            invoker=CallablePluginInvoker(self._call),
            serializer=DefaultResponseSerializer(),
        )

    async def _call(self, request, decision):
        result = await self.plugins.call_entry(
            f"{decision.plugin_id}:{decision.entry_id}",
            request.params,
            timeout=request.timeout_s,
        )
        return unwrap(result)

    @plugin_entry(
        id="handle_request",
        description="把外部程序的一个 JSON 请求转给插件。",
        timeout=60.0,
    )
    async def handle_request(self, line: str, **_):
        try:
            payload = json.loads(line)
        except ValueError:
            return Err(SdkError("请求不是合法的 JSON。"))
        if not isinstance(payload, dict):
            return Err(SdkError("请求必须是一个 JSON 对象。"))
        answer = await self.gateway.handle_request(
            ExternalRequest(
                protocol="my_protocol",
                connection_id="local",
                request_id=uuid4().hex,
                action="call",
                payload=payload,
            )
        )
        if isinstance(answer, Err):
            return answer
        return Ok(asdict(answer.value))
```

- 就算调用失败，`handle_request` 返回的也是 `Ok`。要看答复里的 `success` 和 `error`。
- 外部程序可以调用哪些插件，一定要写明，就像这里的 `allowed_plugin_ids`。不写的话，它们能调用所有插件的所有入口。
- 调用另一个插件最多 60 秒。见[超时](./runtime-model#timeouts)。

## 网关的步骤 {#the-steps-of-the-gateway}

`AdapterGatewayCore` 的每一步都要一个对象。所有方法都是 `async` 的，返回 `Ok(...)` 或 `Err(...)`。

| 参数 | 要写的方法 | 现成的类 |
|---|---|---|
| `transport` | `start()`、`stop()`、`recv()`、`send(response)`，以及属性 `protocol_name` | 没有 |
| `normalizer` | `normalize(incoming)` 返回 `GatewayRequest` | `DefaultRequestNormalizer`。只接受 `tool_call`、`resource_read` 和 `event_push` 这几种 action，不设置目标 |
| `policy` | `authorize(request)` 返回 `Ok(None)` 表示放行 | `DefaultPolicyEngine(allowed_plugin_ids=None, max_params_bytes=262144)`。检查目标插件和大小，不限制请求频率 |
| `router` | `decide(request)` 返回带 `mode` 的 `RouteDecision` | `DefaultRouteEngine`。请求里插件和入口都写了，模式就是 `plugin`；都没写，就是 `self`；只写了一个，就报错 |
| `invoker` | `invoke(request, decision)` 返回结果 | `CallablePluginInvoker(function)` 用同样的两个参数调用你的函数。直接返回值，不要包成 `Ok`。要报告失败，就抛出异常 |
| `serializer` | `build_success_response(request, result, latency_ms)` 和 `build_error_response(request, error, latency_ms)` 返回 `GatewayResponse` | `DefaultResponseSerializer` |

- 表里写的是 `Ok(...)` 里面的内容。
- 只要请求放行了，不管是什么模式，都会调用 invoker。如果你的 router 会返回 `plugin` 以外的模式，要自己检查 `decision.mode`。
- `allowed_plugin_ids` 只检查带目标的请求。`DefaultRequestNormalizer` 从不设置目标，所以这两个一起用，等于什么都放行。

`handle_request(request)` 的返回值：

| 结果 | 含义 |
|---|---|
| `Err(...)` | normalizer 拒绝了请求，或者抛出了异常 |
| `Ok(response)`，`response.success` 是 `True` | 结果在 `response.data` 里 |
| `Ok(response)`，`response.success` 是 `False` | `response.error.code` 是 `policy_denied`、`route_failed`、`invoke_failed` 或 `internal_error` |

## 自己接收请求 {#receive-requests-yourself}

如果你的 transport 有自己的连接，网关不会替你等请求，也不会替你发答复。这个循环要自己写：

```python
import asyncio
import contextlib

from plugin.sdk.adapter import Err, GatewayError, GatewayResponse, Ok


async def _listen(self):
    serving = asyncio.create_task(self._serve())
    while not self._stop.is_set() and not serving.done():
        await asyncio.sleep(0.1)
    serving.cancel()  # 还在等待的 recv() 或调用也会一起结束
    with contextlib.suppress(asyncio.CancelledError):
        await serving

async def _serve(self):
    started = await self.gateway.start()
    if isinstance(started, Err):
        self.logger.error("The gateway did not start: %s", started.error)
        return
    try:
        while True:
            incoming = await self.gateway.transport.recv()
            if isinstance(incoming, Err):  # 现在没有请求
                await asyncio.sleep(0.1)
                continue
            request = incoming.value
            answer = await self.gateway.handle_request(request)
            if isinstance(answer, Ok):
                response = answer.value
            else:  # normalizer 拒绝了请求
                error = GatewayError(code="invalid_request", message=str(answer.error))
                response = GatewayResponse(request_id=request.request_id, success=False, error=error)
            sent = await self.gateway.transport.send(response)
            if isinstance(sent, Err):
                self.logger.warning("An answer was not sent: %s", sent.error)
    finally:
        await self.gateway.stop()
```

- 在你自己的线程里运行 `_listen()`。[后台任务](./runtime-model#background-work)里有一个完整的例子，包括 `_stop`、怎么启动和停止。
- `recv()` 要用 `await` 等待，这样才能被取消。有请求时返回 `Ok(request)`，里面是 `ExternalRequest`；没有请求就返回 `Err`。
- 适配器要打开端口，就声明 `system.network:listen`。要连接服务器，就声明 `system.network:connect`。见[权限](./permissions)。

## `NekoAdapterPlugin` 多了什么 {#what-nekoadapterplugin-adds}

这些辅助方法可用可不用，没有一个会自己运行。标了 `await` 的方法返回 `Ok(...)` 或 `Err(...)`。

| 方法 | 做什么 |
|---|---|
| `await forward_to_plugin(plugin_id, entry_id, payload, timeout=30.0)` | 调用一个入口。结果不是 dict 的话，会变成 `Ok(None)` |
| `add_adapter_route(rule)`、`find_matching_route(protocol, action)`、`list_adapter_routes()` | 一份路由列表，见下文。`priority` 最大的优先 |
| `await handle_adapter_message(protocol, action, payload)` | 查找路由，然后按它的目标处理，见下文。没有路由时返回 `Ok(None)` |
| `register_adapter_tool(name, handler)`、`get_adapter_tool(name)`、`list_adapter_tools()` | 一张表，记着名字和对应的函数。查找和调用都由你自己来 |
| `register_adapter_resource(name, handler)`、`get_adapter_resource(name)`、`list_adapter_resources()` | 同上，用于资源 |
| `await register_adapter_tool_as_entry(name, handler, display_name="", description="")`、`await unregister_adapter_tool_entry(name)` | 把工具加进表里，同时把它变成[动态入口](./entries#dynamic-entries-register-at-runtime)。它没有输入 schema，所以 Agent 不知道它有哪些参数。处理函数必须是 `async def` |

下面是一条路由，可以写在 `__init__` 里。`RouteRule` 和 `RouteTarget` 来自 `plugin.sdk.adapter`：

```python
self.add_adapter_route(
    RouteRule(
        protocol="my_protocol",
        action="message.*",  # 也可以写一个确切的 action，或者 "*"
        target=RouteTarget.PLUGIN,
        plugin_id="hello_world",
        entry_id="hello",
    )
)
```

`handle_adapter_message` 对每种目标的处理：

- `plugin`：把消息转给入口。
- `broadcast`：运行你的 `@on_adapter_event` 方法，返回 `{"responses": [...]}`，里面是它们返回的 dict。
- 其他目标：原样返回 payload。

| 装饰器 | 方法什么时候运行 |
|---|---|
| `@on_adapter_startup`、`@on_adapter_shutdown` | 你在 [`startup` 和 `shutdown` 钩子](./decorators#lifecycle)里调用 `await self.adapter_startup()` 或 `await self.adapter_shutdown()` 时 |
| `@on_adapter_event(protocol, action)` | `handle_adapter_message` 为它找到 `broadcast` 路由时。方法只收到一个参数，就是 payload 这个 dict |
| `@on_nonebot_message(message_type)` | 同上，协议是 `nonebot`，action 是 `message.<type>`。连接 NoneBot 的部分要你自己写 |
| `@on_mcp_tool(name)`、`@on_mcp_resource(name)` | 永远不会自己运行。它只把方法放进工具表或资源表，不会启动 MCP 服务器 |

`AdapterMode` 和 `[adapter]` 里的 `mode` 不起任何作用，不用写。真要写 `mode` 的话，`neko-plugin check` 只接受 `"gateway"`。

想看一个大一点的真实例子，请读 [MCP 适配器](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/mcp_adapter)。它在 `[plugin]` 里设了 `isolation = "dedicated"`，因为它会启动其他程序，还要一直开着连接。
