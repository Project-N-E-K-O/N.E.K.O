# Adapters

An adapter is a plugin that connects N.E.K.O to an outside protocol. It takes requests in the form of that protocol and passes them on to plugin entries. Few authors need one.

You do not need an adapter to:

- **use an MCP server.** The bundled **MCP Adapter** plugin connects to MCP servers and offers their tools as N.E.K.O entries. It does not work the other way round: it does not offer N.E.K.O plugins to MCP clients.
- **call a web service.** Write a normal [plugin](./quick-start).
- **offer an HTTP service.** See [Local HTTP service](./static-ui#local-http-service).

Looking for threads, blocking calls or event loops? See [How a plugin runs](./runtime-model).

## Create an adapter

```bash
uv run neko-plugin init my_bridge --type adapter
```

Two things differ from a normal plugin. `plugin.toml` says `type = "adapter"`, and the class inherits `NekoAdapterPlugin`:

```toml
[plugin]
id = "my_bridge"
name = "My Bridge"
version = "0.1.0"
type = "adapter"
entry = "plugin.plugins.my_bridge:MyBridgePlugin"
```

`NekoAdapterPlugin` can do everything `NekoPluginBase` can.

## A complete example

The SDK has a gateway that takes each request through the same steps: translate, check, choose the target, call, answer. This adapter uses it. It reads one JSON request such as `{"entry": "hello_world:hello", "args": {}}`, calls that entry and returns the answer.

The request comes in through an entry, so you can try it in the plugin manager. The `hello_world` plugin from the [quick start](./quick-start) must be running. Put the code into `__init__.py`:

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
    """The entry hands the requests over, so there is nothing to receive or send."""

    protocol_name = "my_protocol"

    async def start(self):
        return Ok(None)

    async def stop(self):
        return Ok(None)

    async def recv(self):
        return Err(SdkError("not used"))

    async def send(self, response):
        return Ok(None)


class MyNormalizer:
    """Translate a request of the outside program."""

    async def normalize(self, incoming):
        plugin_id, _, entry_id = str(incoming.payload.get("entry", "")).partition(":")
        if not plugin_id or not entry_id:
            return Err(SdkError("entry must look like 'plugin_id:entry_id'"))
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
        description="Pass one JSON request of the outside program on to a plugin.",
        timeout=60.0,
    )
    async def handle_request(self, line: str, **_):
        try:
            payload = json.loads(line)
        except ValueError:
            return Err(SdkError("The request is not valid JSON."))
        if not isinstance(payload, dict):
            return Err(SdkError("The request must be a JSON object."))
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

- `handle_request` also returns `Ok` when the call failed. Look at `success` and `error` in the answer.
- Always name the plugins that outside programs may call, as `allowed_plugin_ids` does here. Without it they can call every entry of every plugin.
- A call to another plugin takes at most 60 seconds. See [Timeouts](./runtime-model#timeouts).

## The steps of the gateway

`AdapterGatewayCore` takes one object for each step. Every method is `async` and returns `Ok(...)` or `Err(...)`.

| Argument | Methods to write | Ready-made class |
|---|---|---|
| `transport` | `start()`, `stop()`, `recv()`, `send(response)`, and the attribute `protocol_name` | None |
| `normalizer` | `normalize(incoming)` returns a `GatewayRequest` | `DefaultRequestNormalizer`. Accepts only the actions `tool_call`, `resource_read` and `event_push`. Sets no target |
| `policy` | `authorize(request)` returns `Ok(None)` to allow the request | `DefaultPolicyEngine(allowed_plugin_ids=None, max_params_bytes=262144)`. Checks the target plugin and the size. There is no rate limit |
| `router` | `decide(request)` returns a `RouteDecision` with a `mode` | `DefaultRouteEngine`. Mode `plugin` if the request names a plugin and an entry, `self` if it names neither, an error if it names only one |
| `invoker` | `invoke(request, decision)` returns the result | `CallablePluginInvoker(function)` calls your function with the same two arguments. Return the plain value, not `Ok`. Raise an exception to report a failure |
| `serializer` | `build_success_response(request, result, latency_ms)` and `build_error_response(request, error, latency_ms)` return a `GatewayResponse` | `DefaultResponseSerializer` |

- The table shows what is inside `Ok(...)`.
- The invoker is called for every allowed request, whatever the mode is. If your router returns other modes than `plugin`, check `decision.mode` yourself.
- `allowed_plugin_ids` checks only requests that have a target. `DefaultRequestNormalizer` never sets one, so together they let everything through.

`handle_request(request)` returns:

| Result | Meaning |
|---|---|
| `Err(...)` | The normalizer refused the request or raised |
| `Ok(response)`, `response.success` is `True` | The result is in `response.data` |
| `Ok(response)`, `response.success` is `False` | `response.error.code` is `policy_denied`, `route_failed`, `invoke_failed` or `internal_error` |

## Receive requests yourself

If your transport has its own connection, the gateway does not wait for requests and does not send answers. Write that loop yourself:

```python
import asyncio
import contextlib

from plugin.sdk.adapter import Err, GatewayError, GatewayResponse, Ok


async def _listen(self):
    serving = asyncio.create_task(self._serve())
    while not self._stop.is_set() and not serving.done():
        await asyncio.sleep(0.1)
    serving.cancel()  # also ends a recv() or a call that still waits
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
            if isinstance(incoming, Err):  # no request at the moment
                await asyncio.sleep(0.1)
                continue
            request = incoming.value
            answer = await self.gateway.handle_request(request)
            if isinstance(answer, Ok):
                response = answer.value
            else:  # the normalizer refused the request
                error = GatewayError(code="invalid_request", message=str(answer.error))
                response = GatewayResponse(request_id=request.request_id, success=False, error=error)
            sent = await self.gateway.transport.send(response)
            if isinstance(sent, Err):
                self.logger.warning("An answer was not sent: %s", sent.error)
    finally:
        await self.gateway.stop()
```

- Run `_listen()` in a thread of your own. [Background work](./runtime-model#background-work) has a complete example with `_stop`, start and stop.
- `recv()` waits with `await`, so that it can be cancelled. It returns `Ok(request)` with an `ExternalRequest`, or an `Err` when there is none.
- If your adapter opens a port, declare `system.network:listen`. If it connects to a server, declare `system.network:connect`. See [Permissions](./permissions).

## What `NekoAdapterPlugin` adds

These helpers are optional. Nothing here runs by itself. The methods marked with `await` return `Ok(...)` or `Err(...)`.

| Method | What it does |
|---|---|
| `await forward_to_plugin(plugin_id, entry_id, payload, timeout=30.0)` | Calls an entry. A result that is not a dict becomes `Ok(None)` |
| `add_adapter_route(rule)`, `find_matching_route(protocol, action)`, `list_adapter_routes()` | A list of routes, see below. The highest `priority` wins |
| `await handle_adapter_message(protocol, action, payload)` | Looks up the route and does what its target says, see below. No route: `Ok(None)` |
| `register_adapter_tool(name, handler)`, `get_adapter_tool(name)`, `list_adapter_tools()` | A table of names and functions. You look them up and call them |
| `register_adapter_resource(name, handler)`, `get_adapter_resource(name)`, `list_adapter_resources()` | The same for resources |
| `await register_adapter_tool_as_entry(name, handler, display_name="", description="")`, `await unregister_adapter_tool_entry(name)` | Adds the tool to the table and also makes it a [dynamic entry](./entries#dynamic-entries-register-at-runtime). It has no input schema, so the Agent does not know its parameters. The handler must be `async def` |

A route, for example in `__init__`. `RouteRule` and `RouteTarget` come from `plugin.sdk.adapter`:

```python
self.add_adapter_route(
    RouteRule(
        protocol="my_protocol",
        action="message.*",  # or one exact action, or "*"
        target=RouteTarget.PLUGIN,
        plugin_id="hello_world",
        entry_id="hello",
    )
)
```

What `handle_adapter_message` does for each target:

- `plugin` forwards the message to the entry.
- `broadcast` runs your `@on_adapter_event` methods and returns `{"responses": [...]}` with the dicts they returned.
- Any other target returns the payload unchanged.

| Decorator | When the method runs |
|---|---|
| `@on_adapter_startup`, `@on_adapter_shutdown` | When you call `await self.adapter_startup()` or `await self.adapter_shutdown()` in your [`startup` and `shutdown` handlers](./decorators#lifecycle) |
| `@on_adapter_event(protocol, action)` | When `handle_adapter_message` finds a `broadcast` route for it. The method gets the payload dict as its only argument |
| `@on_nonebot_message(message_type)` | The same, for the protocol `nonebot` and the action `message.<type>`. Nothing connects to NoneBot for you |
| `@on_mcp_tool(name)`, `@on_mcp_resource(name)` | Never by itself. It only puts the method into the tool or resource table. No MCP server is started |

`AdapterMode` and `[adapter]` `mode` change nothing. Leave them out. If you write `mode`, `neko-plugin check` accepts only `"gateway"`.

For a large real example, read the [MCP Adapter](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/mcp_adapter). It sets `isolation = "dedicated"` in `[plugin]`, because it starts other programs and keeps connections open.
