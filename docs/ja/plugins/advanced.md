# アダプター

アダプターは、N.E.K.O を外部のプロトコルにつなぐプラグインです。そのプロトコルの形式でリクエストを受け取り、プラグインのエントリーに渡します。必要になる人は多くありません。

次のことをするだけなら、アダプターは要りません。

- **MCP サーバーを使う。** 同梱の **MCP アダプター**プラグインが MCP サーバーに接続し、そのツールを N.E.K.O のエントリーとして使えるようにします。逆方向には働きません。N.E.K.O のプラグインを MCP クライアントに提供するものではありません。
- **Web サービスを呼び出す。** 普通の[プラグイン](./quick-start)を書いてください。
- **HTTP サービスを提供する。** [ローカル HTTP サービス](./static-ui#local-http-service)を参照してください。

スレッド、ブロッキング呼び出し、イベントループについては、[プラグインの動き方](./runtime-model)にあります。

## アダプターを作る {#create-an-adapter}

```bash
uv run neko-plugin init my_bridge --type adapter
```

普通のプラグインとの違いは二つです。`plugin.toml` に `type = "adapter"` と書くことと、クラスが `NekoAdapterPlugin` を継承することです。

```toml
[plugin]
id = "my_bridge"
name = "マイブリッジ"
version = "0.1.0"
type = "adapter"
entry = "plugin.plugins.my_bridge:MyBridgePlugin"
```

`NekoPluginBase` でできることは、`NekoAdapterPlugin` でもすべてできます。

## 完全な例 {#a-complete-example}

SDK には、どのリクエストも同じ手順で処理するゲートウェイがあります。変換し、確認し、宛先を選び、呼び出し、答えを返す、という流れです。このアダプターはそれを使います。`{"entry": "hello_world:hello", "args": {}}` のような JSON のリクエストを一つ読み、そのエントリーを呼び出して、答えを返します。

リクエストはエントリーから入ってくるので、プラグイン管理画面で試せます。[クイックスタート](./quick-start)の `hello_world` プラグインを動かしておいてください。コードは `__init__.py` に書きます。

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
    """リクエストはエントリーが直接渡すので、受信も送信もしない。"""

    protocol_name = "my_protocol"

    async def start(self):
        return Ok(None)

    async def stop(self):
        return Ok(None)

    async def recv(self):
        return Err(SdkError("未使用"))

    async def send(self, response):
        return Ok(None)


class MyNormalizer:
    """外部プログラムのリクエストを変換する。"""

    async def normalize(self, incoming):
        plugin_id, _, entry_id = str(incoming.payload.get("entry", "")).partition(":")
        if not plugin_id or not entry_id:
            return Err(SdkError("entry は 'plugin_id:entry_id' の形で指定してください"))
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
        description="外部プログラムの JSON リクエストを一つ、プラグインに渡す。",
        timeout=60.0,
    )
    async def handle_request(self, line: str, **_):
        try:
            payload = json.loads(line)
        except ValueError:
            return Err(SdkError("リクエストが正しい JSON ではありません。"))
        if not isinstance(payload, dict):
            return Err(SdkError("リクエストは JSON オブジェクトにしてください。"))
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

- `handle_request` は、呼び出しが失敗したときも `Ok` を返します。答えの中の `success` と `error` を見てください。
- 外部プログラムから呼び出してよいプラグインは、この例の `allowed_plugin_ids` のように必ず名前で指定してください。指定しないと、すべてのプラグインのすべてのエントリーを呼び出せてしまいます。
- ほかのプラグインの呼び出しは、長くても 60 秒までです。[タイムアウト](./runtime-model#timeouts)を参照してください。

## ゲートウェイの手順 {#the-steps-of-the-gateway}

`AdapterGatewayCore` には、手順ごとにオブジェクトを一つずつ渡します。メソッドはすべて `async` で、`Ok(...)` か `Err(...)` を返します。

| 引数 | 書くメソッド | 用意されているクラス |
|---|---|---|
| `transport` | `start()`、`stop()`、`recv()`、`send(response)` と、属性 `protocol_name` | なし |
| `normalizer` | `normalize(incoming)` は `GatewayRequest` を返します | `DefaultRequestNormalizer`。受け付けるアクションは `tool_call`、`resource_read`、`event_push` だけ。宛先は設定しません |
| `policy` | `authorize(request)` は、許可するなら `Ok(None)` を返します | `DefaultPolicyEngine(allowed_plugin_ids=None, max_params_bytes=262144)`。宛先のプラグインとサイズを確認します。レート制限はありません |
| `router` | `decide(request)` は、`mode` を持つ `RouteDecision` を返します | `DefaultRouteEngine`。リクエストにプラグインとエントリーの両方があればモードは `plugin`、どちらもなければ `self`、片方だけならエラー |
| `invoker` | `invoke(request, decision)` は結果を返します | `CallablePluginInvoker(function)` は、同じ二つの引数であなたの関数を呼びます。関数からは `Ok` ではなく値をそのまま返します。失敗を知らせるには例外を送出します |
| `serializer` | `build_success_response(request, result, latency_ms)` と `build_error_response(request, error, latency_ms)` は `GatewayResponse` を返します | `DefaultResponseSerializer` |

- 表にあるのは、`Ok(...)` の中身です。
- 許可されたリクエストでは、モードが何であっても `invoker` が呼ばれます。`router` が `plugin` 以外のモードも返すなら、`decision.mode` を自分で確認してください。
- `allowed_plugin_ids` が調べるのは、宛先のあるリクエストだけです。`DefaultRequestNormalizer` は宛先を設定しないので、この二つを組み合わせるとすべて通ってしまいます。

`handle_request(request)` の戻り値は次のとおりです。

| 結果 | 意味 |
|---|---|
| `Err(...)` | `normalizer` がリクエストを拒否したか、例外を出しました |
| `Ok(response)` で `response.success` が `True` | 結果は `response.data` にあります |
| `Ok(response)` で `response.success` が `False` | `response.error.code` は `policy_denied`、`route_failed`、`invoke_failed`、`internal_error` のどれか |

## リクエストを自分で受け取る {#receive-requests-yourself}

`transport` が自分で接続を持っていても、ゲートウェイはリクエストを待ち受けず、答えも送りません。そのループは自分で書きます。

```python
import asyncio
import contextlib

from plugin.sdk.adapter import Err, GatewayError, GatewayResponse, Ok


async def _listen(self):
    serving = asyncio.create_task(self._serve())
    while not self._stop.is_set() and not serving.done():
        await asyncio.sleep(0.1)
    serving.cancel()  # 待っている recv() や呼び出しも一緒に終わる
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
            if isinstance(incoming, Err):  # 今はリクエストがない
                await asyncio.sleep(0.1)
                continue
            request = incoming.value
            answer = await self.gateway.handle_request(request)
            if isinstance(answer, Ok):
                response = answer.value
            else:  # normalizer がリクエストを拒否した
                error = GatewayError(code="invalid_request", message=str(answer.error))
                response = GatewayResponse(request_id=request.request_id, success=False, error=error)
            sent = await self.gateway.transport.send(response)
            if isinstance(sent, Err):
                self.logger.warning("An answer was not sent: %s", sent.error)
    finally:
        await self.gateway.stop()
```

- `_listen()` は自前のスレッドで動かしてください。`_stop`、起動、停止まで含めた例が、[バックグラウンド処理](./runtime-model#background-work)にあります。
- `recv()` は `await` で待つようにします。そうすればキャンセルできます。リクエストがあれば `ExternalRequest` を入れた `Ok(request)` を、なければ `Err` を返してください。
- アダプターがポートを開くなら、`system.network:listen` を宣言します。サーバーに接続するなら、`system.network:connect` を宣言します。[権限](./permissions)を参照してください。

## `NekoAdapterPlugin` で増えるもの {#what-nekoadapterplugin-adds}

ここにある補助メソッドは、使っても使わなくてもかまいません。ひとりでに動くものはありません。`await` の付いたメソッドは `Ok(...)` か `Err(...)` を返します。

| メソッド | 働き |
|---|---|
| `await forward_to_plugin(plugin_id, entry_id, payload, timeout=30.0)` | エントリーを呼び出します。結果が dict でなければ `Ok(None)` になります |
| `add_adapter_route(rule)`、`find_matching_route(protocol, action)`、`list_adapter_routes()` | ルートの一覧（下を参照）。`priority` が最も大きいものが使われます |
| `await handle_adapter_message(protocol, action, payload)` | ルートを探し、その `target` のとおりに処理します（下を参照）。ルートがなければ `Ok(None)` |
| `register_adapter_tool(name, handler)`、`get_adapter_tool(name)`、`list_adapter_tools()` | 名前と関数の対応表。探すのも呼び出すのも自分で行います |
| `register_adapter_resource(name, handler)`、`get_adapter_resource(name)`、`list_adapter_resources()` | リソース用の同じもの |
| `await register_adapter_tool_as_entry(name, handler, display_name="", description="")`、`await unregister_adapter_tool_entry(name)` | ツールを対応表に加え、[動的エントリー](./entries#dynamic-entries-register-at-runtime)にもします。入力スキーマがないので、Agent にはパラメーターがわかりません。`handler` は `async def` にしてください |

ルートは、たとえば `__init__` の中で追加します。`RouteRule` と `RouteTarget` は `plugin.sdk.adapter` にあります。

```python
self.add_adapter_route(
    RouteRule(
        protocol="my_protocol",
        action="message.*",  # 特定のアクション一つ、または "*" でもよい
        target=RouteTarget.PLUGIN,
        plugin_id="hello_world",
        entry_id="hello",
    )
)
```

`handle_adapter_message` の動きは、`target` によって変わります。

- `plugin`：メッセージをエントリーに転送します。
- `broadcast`：自分の `@on_adapter_event` メソッドを実行し、それらが返した dict を `{"responses": [...]}` にまとめて返します。
- それ以外：ペイロードをそのまま返します。

| デコレーター | メソッドが実行されるとき |
|---|---|
| `@on_adapter_startup`、`@on_adapter_shutdown` | [`startup` と `shutdown` のハンドラー](./decorators#lifecycle)の中で、`await self.adapter_startup()` や `await self.adapter_shutdown()` を呼んだとき |
| `@on_adapter_event(protocol, action)` | `handle_adapter_message` が、それに合う `broadcast` のルートを見つけたとき。引数はペイロードの dict 一つだけ |
| `@on_nonebot_message(message_type)` | 上と同じ。プロトコルは `nonebot`、アクションは `message.<type>`。NoneBot への接続は自分で用意します |
| `@on_mcp_tool(name)`、`@on_mcp_resource(name)` | ひとりでに実行されることはありません。メソッドをツールやリソースの対応表に入れるだけで、MCP サーバーは起動しません |

`AdapterMode` と、`[adapter]` の `mode` は、何も変えません。書かないでください。`mode` を書く場合、`neko-plugin check` が認めるのは `"gateway"` だけです。

実際に使われている大きな例としては、[MCP アダプター](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/mcp_adapter)を読んでみてください。ほかのプログラムを起動し、接続を開いたままにするので、`[plugin]` に `isolation = "dedicated"` を設定しています。
