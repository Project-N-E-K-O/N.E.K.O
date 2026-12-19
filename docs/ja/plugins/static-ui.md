# 静的ページとローカルサービス

プラグインに、好きな JavaScript を使った自前の HTML ページを持たせたり、自前の Web サーバーを N.E.K.O のアドレスから使えるようにしたりできます。このページが必要になるのは、[TSX パネル](./hosted-ui)では足りないときです。ボタン、フォーム、表だけなら、TSX パネルのほうが手間がかかりません。

## 静的ページを登録する {#register-a-static-page}

`static` というフォルダーに `index.html` を置きます。

```text
my_plugin/
  plugin.toml
  __init__.py
  static/index.html
```

これだけです。マニフェストに何も書かず、Python コードがなくても、プラグインのページの**パネル**に表示されます。アドレスは `/plugin/my_plugin/ui/` です。`static/` のほかのファイルも同じ場所から配信されるので、`<script src="app.js">` は `static/app.js` を読み込みます。プラグインがオフの間も、ページは開けます。

タイトル、二つ目以降のページ、権限が必要なときは、パネルを宣言します。

```toml
[[plugin.ui.panel]]
id = "main"
title = "マイプラグイン"
entry = "static/index.html"
permissions = ["state:read", "file:download"]

[[plugin.ui.panel]]
id = "reports"
title = "レポート"
entry = "static/reports.html"
```

- `entry` は `static/` で始めてください。ほかのフォルダーのページを書くと、パネルは代わりに `static/index.html` を開きます。
- ほかのページを宣言する場合でも、`static/index.html` は必要です。
- `file:download` があると、ページからダウンロードを始められます。保存先はユーザーのブラウザーが決めます。
- TSX パネルもあり、その `id` が `main` でない場合は、両方のパネルが表示されます。自動で出るほうを隠すには、`[plugin.ui]` に `expose_legacy_static_panel = false` と書きます。
- `index.ja.html` のような翻訳版のファイルは使えません。画面のテキストは[ページから](#requests-the-page-can-send)読み込んでください。ユーザーが言語を変えると、ページは読み込み直されます。

**ほかのフォルダーを使う。** `startup` ハンドラーから `register_static_ui()` を呼びます。

```python
@lifecycle(id="startup")
async def startup(self, **_):
    if not self.register_static_ui("web"):
        self.logger.warning("web/index.html がありません")
```

フォルダーか、その中の `index.html` がないときは `False` を返します。フォルダーはプラグインフォルダーの中に置きます。シンボリックリンクは使えません。プラグインが自分で書き出すページには、データフォルダーを使い、フルパスを渡します：`str(self.data_path("web"))`。このページも自動のパネルとして表示されますが、プラグインがオンの間だけです。

**キャッシュ。** 入口のページはキャッシュされません。ほかのファイルは使うたびに確認され、サイズか更新日時が変わったときだけダウンロードし直されます。そのため、更新は次の読み込みで反映されます。サイズも日時も同じままファイルを置き換えるときは、ファイル名を変えてください。大きな画像などを、確認なしでブラウザーのキャッシュから使わせるには、`startup` ハンドラーで `register_static_ui("static", cache_control="max-age=3600")` を呼びます。

**ページは N.E.K.O とアドレスを共有します。** `localStorage` はほかのプラグインも同じ場所を使うので、キーの先頭にプラグイン ID を付けてください。外部から来たテキストを `innerHTML` に入れてはいけません。中に隠されたスクリプトが N.E.K.O を操作できてしまいます。

## ページからプラグインを呼ぶ {#call-your-plugin-from-the-page}

`POST /runs` でエントリーの実行を始め、終わるまで待ってから結果を読みます。プラグインの `@plugin_entry` ならどれでも呼べます。`@ui.action` は要りません。`my_plugin` は自分のプラグイン ID に変えてください。この例が呼ぶエントリー `greet` は、`name` を受け取り、`Ok({"message": ...})` を返します。

```html
<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>マイプラグイン</title>
    <script src="/plugin-ui-sdk/service.js"></script>
  </head>
  <body>
    <button id="greet">あいさつする</button>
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
          answer.textContent = (await callEntry("greet", { name: "ミカ" })).message
        } catch (error) {
          answer.textContent = error.message
        }
      }
    </script>
  </body>
</html>
```

`callEntry()` は `Ok(...)` の中の値を返します。エントリーが `Err(...)` を返したとき、例外を送出したとき、プラグインがオフのときは、実行は `failed` で終わり、理由は `run.error.message` に入ります。そこでは、自分で書いたエラー文の前に、`Plugin '...' entry '...' execution failed: ...` という技術的な前置きが付きます。自分の文章だけを見せたいときは、`Ok({...})` に入れて返してください。[待機](./runtime-model#start-on-demand)中のプラグインは、この呼び出しで起動します。

`timeout` を指定していないエントリーは 300 秒で止められ、実行は `timeout` で終わります。[タイムアウト](./runtime-model#timeouts)を参照してください。

### ページから送れるリクエスト {#requests-the-page-can-send}

| リクエスト | 用途 |
|---------|---------|
| `POST /runs`（`{ plugin_id, entry_id, args, idempotency_key? }`） | エントリーの実行を始めます。応答は `{ run_id, status }` です |
| `GET /runs/{run_id}` | `status` は `queued`、`running`、`cancel_requested`、`succeeded`、`failed`、`canceled`、`timeout` のどれかです。ほかに `error` も入ります。エントリーが報告していれば、`progress`、`stage`、`message` も入ります。`succeeded` になると、`result_refs` にエントリーの戻り値の `export_item_id` が入ります |
| `GET /runs/{run_id}/export` | 結果。使い方は上の例のとおりです。一度に返るのは 200 件です。`?limit=` で 2000 件まで変えられます。続きがあるときは `next_after` が入ります。それを `?after=` に付けて送ると、次の分が返ります |
| `POST /runs/{run_id}/cancel` | 実行を止めます |
| `GET /plugin/{plugin_id}/ui-api/events` | イベントストリーム。自分のプラグインの実行が終わると `{ "type": "run", "run_id": ..., "status": ... }` が届くので、何度も問い合わせずに済みます。`type` が違うメッセージは無視してください |
| `GET /plugin/{plugin_id}/ui-api/locale` | `{ "locale": "zh-TW" }`：N.E.K.O の言語。`zh-CN`、`zh-TW`、`en`、`ja`、`ko`、`ru`、`es`、`pt` のどれかです |
| `GET /plugin/{plugin_id}/ui-api/i18n/{locale}.json` | プラグインのファイル `i18n/{locale}.json`。その言語がなければ 404 が返るので、基準の言語を読み込んでください。ブラウザーは応答を 5 分間保持します |

届いたかわからない `POST /runs` を送り直すときは、同じ `idempotency_key`（空白だけでなければ、どんな文字列でもかまいません）を付けます。N.E.K.O に最初の実行がまだ残っていれば、それが返り、エントリーが二重に動くことはありません。`args` は比較されないので、新しい操作には毎回新しいキーを使ってください。

N.E.K.O が残す終了済みの実行は、既定では、すべてのプラグインを合わせて新しいほうから 500 件だけです。

絶えず変わるデータには、自前のイベントストリームを持つ[ローカル HTTP サービス](#local-http-service)を使ってください。

## CSRF トークン {#csrf-token}

N.E.K.O への `POST`、`PUT`、`PATCH`、`DELETE` リクエストには、毎回 `X-CSRF-Token` ヘッダーを付けます。ヘルパーを使えば自動で付きます。

```html
<script src="/plugin-ui-sdk/service.js"></script>
```

- `NekoPluginService.fetch(url, options)` は `fetch()` と同じ引数を取ります。同じアドレスへの書き込みリクエストにトークンを付けます。古いトークンが拒否されたら、一度だけ新しいトークンを取得し直します。
- `NekoPluginService.getCsrfToken({ forceRefresh })` は、トークンそのものを返します。

ヘルパーを使わない場合は、`GET /security/csrf-token` の `csrf_token` を読み、`X-CSRF-Token` として送ります。応答が `403` で、応答ヘッダーに `X-CSRF-Failure: token` があれば、新しいトークンを取得して、もう一度だけ試してください。

トークンは毎回送ってください。普通にインストールした N.E.K.O は、古いページが動き続けるように、`POST /runs` などプラグインのページがよく使う一部のリクエストを、トークンなしでも受け付けます。ただし、これに頼らないでください。プラグインを起動、停止、変更するリクエストには必ずトークンが必要で、公開サーバーの運営者はすべてのリクエストで必須にすることもできます。その場合、トークンがなければ `403` とコード `csrf_validation_failed` が返ります。間違ったトークンは、どの環境でも拒否されます。

TSX パネルとチャットカードでは、この作業は要りません。N.E.K.O が代わりにトークンを送ります。

## 集中モードと全画面表示 {#focus-and-fullscreen}

パネルは、表示を広げるようユーザーに頼めます。`focus` はサイドバーとページの操作部を隠します。`fullscreen` は画面全体に広げます。そのたびにユーザーへ確認が出ます。ガイドでは使えません。

静的ページやサービスページでは、次のように書きます。

```html
<script src="/plugin-ui-sdk/display.js"></script>
<button id="expand">広げる</button>
<script>
  document.getElementById("expand").onclick = async () => {
    const result = await NekoPluginDisplay.requestMode("focus")
    if (result.status !== "applied") console.log("広げられませんでした:", result.status)
  }
</script>
```

TSX パネルでは、同じ関数が `props.api.display` にあります。

```tsx
const result = await props.api.display.requestMode("fullscreen")
```

| 関数 | 結果 |
|----------|--------|
| `requestMode("focus" \| "fullscreen")` | ユーザーが答えたあとに `{ status, state, reason? }` |
| `exit()` | `{ status, state, reason? }`。前の配置に戻します |
| `getState()` | `{ mode, supportedModes }`。`mode` は `normal`、`focus`、`fullscreen` のどれかです |
| `onStateChange(listener)` | 変わるたびに `listener(state)` を呼びます。返ってくる関数を呼ぶと通知が止まります。TSX では、`useEffect` のクリーンアップでその関数を呼んでください |

| `status` | 意味 |
|----------|---------|
| `applied` | 切り替わりました。または、すでにそのモードでした |
| `declined` | ユーザーが断りました |
| `unsupported` | モードが `supportedModes` にない、パネルが見えていない、またはページが単独のタブで開かれています |
| `busy` | ほかのリクエストか、ほかの全画面表示がまだ開いています |
| `cancelled` | パネルが閉じられたか、置き換えられました |
| `failed` | ブラウザーが拒否しました。もう一方のモードに自動で切り替わることはありません |

集中モードは Esc で終わります。自分のダイアログを Esc で閉じる場合は、そのキーハンドラーで `event.preventDefault()` を呼んでください。呼ばないと、一度のキー操作でダイアログが閉じ、集中モードも終わってしまいます。TSX コンポーネントの `Modal` は、すでにそうしています。

## ローカル HTTP サービス {#local-http-service}

FastAPI、Starlette などの ASGI アプリを、プラグインの中で動かせます。N.E.K.O は、自分のアドレスの `/plugin/{plugin_id}/service/` でこのアプリを公開します。HTTP、Server-Sent Events（SSE）、WebSocket に対応しています。刻々と変わるデータを見せるとき、細かいリクエストが多いとき、すでにある Web アプリを使うときに向いています。

```toml
[plugin.service]
enabled = true

[[plugin.ui.panel]]
id = "main"
title = "ライブ"
mode = "service"
entry = "/"

[permissions.require]
"system.network:listen" = { reason = "N.E.K.O の中にライブページを表示します" }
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

`pyproject.toml` の依存関係に `fastapi` を加えます。[プラグインで Python パッケージを使う](./project-python-packages)を参照してください。サーバープログラム本体（uvicorn）は N.E.K.O に含まれています。

知っておくことは次のとおりです。

- `create_app` は `def` でも `async def` でもかまいません。`startup` ハンドラーのあとに動くので、`startup` で作ったものはもう使えます。例外が出た場合や、アプリの準備が 10 秒以内に終わらない場合は、プラグインのログに `Error starting plugin service` と出ます。[`startup` が失敗した](./runtime-model#start)ときと同じく、プラグインのほかの部分は動き続けます。
- ページの中のアドレスは、先頭に `/` を付けずに書きます（`api/clock`）。静的ページからは `../service/api/clock` でサービスに届きます。
- 書き込みリクエストには `NekoPluginService.fetch()` を使います。[CSRF トークン](#csrf-token)を参照してください。
- ルートは、エントリーや `create_app` とは別のスレッドで、専用のイベントループの上で動きます。非同期クライアントは `create_app` ではなく、アプリの `lifespan` の中で開いてください。`asyncio` のロック、キュー、クライアントを、ルートとエントリーで共有しないでください。共有するデータは `threading.Lock` で守ります。[イベントループとブロッキング呼び出し](./runtime-model#event-loops-and-blocking-calls)を参照してください。
- `mode = "service"` が使えるのはパネルだけです。`entry` はファイルではなくアプリのルートで、既定値は `/` です。このパネルを使うには、プラグインがオンになっている必要があります。オフのときは起動ボタンが表示されます。
- ユーザーが `system.network:listen` を拒否すると、N.E.K.O は `403` を返し、開いているストリームを閉じます。[権限](./permissions)を参照してください。
- サービスを持つプラグインは、必ず専用プロセスで動き、待機に入りません。

**WebSocket** は、`[plugin.service]` に `websocket = true` と書くまで使えません。書いておけば、ブラウザーから `ws://` か `wss://` で `/plugin/{plugin_id}/service/<your route>` に接続できます。

**自分で起動するサーバー**、たとえばサブプロセスで動かす Gradio のプログラムの場合は、`@service.asgi()` を使いません。サーバーが `127.0.0.1` で待ち受け始めたら、`self.service.bind_port(8501)` を呼びます。N.E.K.O を通ってきたリクエストには `X-Neko-Plugin-Token` ヘッダーが付いています。これを `self.service.token` と比べてください。比べないと、同じパソコンで動くどのプログラムからも、サーバーを直接呼べてしまいます。`@service.asgi()` なら、この確認は自動で行われます。N.E.K.O はリクエストを渡す前に、パスから `/plugin/{plugin_id}/service` を取り除きます。サーバーが絶対アドレスを書き出す場合は、サーバー側の公開パスに `self.service.public_path` を設定してください。プログラムの起動には、権限 `system.process:spawn` も必要です。

| `self.service` | 意味 |
|----------------|---------|
| `enabled`、`websocket_enabled` | `plugin.toml` に書かれている値 |
| `public_path` | `/plugin/{plugin_id}/service/` |
| `url` | 同じパスの前に N.E.K.O のアドレスを付けたもの |
| `local_port` | このパソコンでのサーバーのポート。なければ `None` |
| `token` | 今回の起動での `X-Neko-Plugin-Token` の値 |
| `bind_port(port)` | 自分で起動したサーバーをつなぎます。サービスが有効でなければ `RuntimeError`、1 から 65535 の範囲外なら `ValueError` を送出します |

**ログイン。** N.E.K.O は、リクエストから `Cookie` と `Authorization` を、応答から `Set-Cookie` を取り除きます。そのため、Cookie や `Authorization` ヘッダーを使うログインは動きません。自分で付けたほかのヘッダーは、そのまま通ります。

| プラグインごとの上限 | 値 |
|------------------|-------|
| 同時に処理するリクエスト | 32。超えた分は 5 秒待ち、そのあと `504` になります |
| 開いている SSE と WebSocket のストリーム | 16 |
| アプリが応答を始めるまでの時間と、応答の途中で間が空く時間 | 60 秒。SSE は、いったん始まれば、もっと長く間が空いてもかまいません |
| WebSocket のメッセージ一つ | 16 MiB |

| 応答 | `X-Error-Code` | 原因 |
|--------|----------------|-------|
| 503 | `PLUGIN_SERVICE_UNAVAILABLE` | プラグインがオフ、サービスが有効でない、またはアプリが起動しませんでした |
| 503 | `PLUGIN_SERVICE_STREAM_LIMIT` | ストリームが 16 本開いています |
| 502 | `PLUGIN_SERVICE_BAD_GATEWAY` | サーバーが接続を受け付けないか、接続を切りました |
| 504 | `PLUGIN_SERVICE_TIMEOUT` | アプリが時間内に応答しませんでした |
| 403 | `PLUGIN_PERMISSION_DENIED` | ユーザーが `system.network:listen` を拒否しました |
| 403 | `csrf_validation_failed` | トークンが間違っている、トークンがない、ほかの Web サイトからの書き込みリクエストである、のどれかです |
| 403 | `origin_not_allowed`、`cross_site_blocked` | ほかの Web サイトからの読み取りリクエストです |

拒否された WebSocket は、開くことがありません。ブラウザーが返すのはどの場合も終了コード `1006` で、理由はわかりません。プラグインがオンか、`websocket = true` と書いてあるか、権限が拒否されていないか、開いているストリームが 16 本より少ないか、アプリにそのルートがあって接続を受け入れているか、の順に確かめてください。
