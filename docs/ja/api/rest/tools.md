# ランタイムツール API

プラグインサーバーが、プラグインのツールをチャットモデルに渡すために使う API です。メインサーバーの `/api/tools`（既定のポートは `48911`）で提供されます。このページは、N.E.K.O 自体を開発する人のためのものです。

> [!IMPORTANT]
> プラグインや補助プログラムが、ここでツールを登録することはできません。何かを変更するエンドポイントは、プラグインサーバー以外の呼び出し元すべてに HTTP `403` を返します。プラグインでは `@llm_tool` か `self.register_llm_tool(...)` を使ってください。[キャラクターが呼べるツール](/ja/plugins/tool-calling)を参照してください。

## 呼び出し元の条件

| 確認すること | 対象 | 満たさない場合 |
|---|---|---|
| ループバックから接続していること。プロキシモード（`NEKO_BEHIND_PROXY`）では、`X-Forwarded-For` などの転送ヘッダーが付いたリクエストはループバックとみなしません | すべてのエンドポイント | HTTP `403`。インスタンス認証情報がなければ `401` |
| `NEKO_BEHIND_PROXY` か `NEKO_ACTIVITY_TRACKER_REMOTE` が有効なら、外部の呼び出し元は有効なインスタンス認証情報も示すこと。`Authorization: Bearer <instance_key>` や、ペアリング済みブラウザーのセッション Cookie などです。`NEKO_REQUIRE_HTTPS` が有効なら、外部からの暗号化されていない HTTP も拒否されます。[Docker デプロイ](/ja/deployment/docker)を参照してください。同じマシンの上で N.E.K.O のサーバー同士が行う呼び出しは、暗号化されていない HTTP のままです | すべてのエンドポイント | HTTP `401` |
| `X-Neko-Tool-Registration-Token` ヘッダーに、プラグインサーバーの認証情報があること | `/register`、`/unregister`、`/clear`、`/release-host` | HTTP `403`、`error_code` は `tool_registration_forbidden` |

この認証情報は起動のたびに新しくなります。ランチャーと Docker イメージは、両方のサーバーに同じものを渡します。メインサーバーと Agent サーバーを別々のコマンドで起動する場合は、[CONTRIBUTING](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/CONTRIBUTING.md) のとおりに同じ認証情報を両方へ渡し、再起動も一緒に行ってください。メインサーバーだけを再起動すると、動いているプラグインサーバーには `403` が返り、プラグインをリロードしても直りません。

## 登録が続く期間

- 登録はメインサーバーのメモリに保存され、再起動すると消えます。
- 受け付けられた登録は、条件に合うキャラクターがあとから読み込まれた場合にも適用されます。キャラクターのセッションマネージャーが作り直されても残ります。
- リクエストが届いた時点で、条件に合うキャラクターが一人も読み込まれていなければ、登録は拒否され、記憶もされません。
- キャラクターの名前を変えるか削除すると、そのキャラクターだけを対象にした登録は取り除かれます。
- 応答は、動作中のセッションを更新したあとに返ります。例外が一つあります。実行中の Gemini Live のセッションはツールを変更できないため、次のセッションまで古い一覧のままです。

## ルート一覧

| メソッド | パス | 用途 |
|---|---|---|
| `POST` | `/api/tools/register` | ツールを登録します。同じ `source` のツールがあれば置き換えます |
| `POST` | `/api/tools/unregister` | 名前を指定してツールを削除します |
| `POST` | `/api/tools/clear` | 一つの `source` のツールをすべて削除します |
| `POST` | `/api/tools/release-host` | プラグインホストのインスタンスがまだ所有しているツールを削除します |
| `GET` | `/api/tools` | 現在の登録を一覧します |
| `POST` | `/api/tools/reply-tail/subscribe`、`/unsubscribe`、`/register`、`/status`、`/cancel` | SDK の `ctx.reply_tail` が使うルートです。[返信のあとに画像を出す](/ja/plugins/reply-tail)を参照してください。ループバック専用で、登録用の認証情報は要りません |

## 登録

```http
POST /api/tools/register
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{
  "name": "get_weather",
  "description": "指定した場所の天気を調べます。",
  "parameters": {
    "type": "object",
    "properties": {
      "location": {"type": "string"}
    },
    "required": ["location"]
  },
  "callback_url": "http://127.0.0.1:48916/api/llm-tools/callback/weather/get_weather",
  "role": null,
  "source": "plugin:weather",
  "timeout_seconds": 30
}
```

| フィールド | 要件 | 既定値 |
|---|---|---|
| `name` | 1–64 文字の文字列 | 必須 |
| `description` | モデルに見せるツールの説明 | `""` |
| `parameters` | 引数の JSON Schema オブジェクト。そのままモデルのプロバイダーに渡されます | 空のオブジェクトスキーマ |
| `callback_url` | `localhost`、`127.0.0.0/8`、`::1`、または IPv4-mapped ループバックアドレスの HTTP / HTTPS URL | 必須 |
| `role` | 読み込まれているキャラクターの名前。`null` は全キャラクターを指し、あとから読み込まれるキャラクターも含みます | `null` |
| `source` | ツールの所有者。プラグインサーバーは常に `plugin:<plugin_id>` を送ります | `"external"` |
| `timeout_seconds` | 0 より大きく 300 以下 | `30` |
| `reply_tail` | 呼び出しのたびに `host_reply` を送ります。[コールバック](#コールバック)を参照してください | `false` |
| `registration_id` | 1–64 文字。この登録を見分ける ID で、`/unregister` で対象を指定するのに使えます。登録のたびに、やり直すときも、新しい値にしてください。省略してもかまいません | 自動生成 |
| `permissions` | 権限 ID を 64 個まで。それぞれ `[A-Za-z0-9_.:-]{1,128}`。プラグインホストが `plugin.toml` から読み取ります | `null` |
| `risk_tier` | それらの権限のうち最も高いリスク：`"high"`、`"medium"`、`"low"`、`"safe"` | `null` |
| `host_instance_id`、`host_pid`、`host_process_started_at` | [プラグインホストの後片付け](#プラグインホストの後片付け)を参照してください | `null` |

知らない `role` には HTTP `404` が返ります。ループバックではない `callback_url` など、スキーマのエラーには HTTP `422` が返ります。

```json
{
  "ok": true,
  "registered": "get_weather",
  "registration_id": "5f0c6d0e6f0b4c0f9d2c1f0a7b3e4d21",
  "affected_roles": ["Lanlan"],
  "failed_roles": []
}
```

少なくとも一人のキャラクターがツールを受け入れると、`ok` は `true` になります。セッションを更新できなかったキャラクターは、`failed_roles` に `{"role", "error"}` の形で入ります。

### 拒否される場合

ツールを置き換えられるのは、同じ `source` の登録だけです。対象のどれか一つでも、ほかのプラグインか組み込みツールがその名前を使っていれば、リクエスト全体が拒否されます。それでも応答は HTTP `200` です。

```json
{
  "ok": false,
  "registered": "get_weather",
  "registration_id": "5f0c6d0e6f0b4c0f9d2c1f0a7b3e4d21",
  "affected_roles": [],
  "failed_roles": [{"role": "Lanlan", "error": "cross-source overwrite refused"}]
}
```

保存済みの登録と衝突した場合のエラーは `cross-source ledger overwrite refused` です。その登録が全キャラクター向けなら、`role` は `"*"` になります。

キャラクターが一人も読み込まれていないか、全員で失敗した場合は、`ok` が `false`、`error` が `"no role accepted the registration"` になります。キャラクターが読み込まれていなければ、`failed_roles` は空です。すべてのセッションの更新に失敗した場合、ツールは登録されたまま残るので、呼び出し元は `/unregister` を送ってください。`role` は登録時と同じにし、`expected_source` に自分の `source`、`expected_registration_id` にこの応答の `registration_id` を入れます。こうすれば、あとから登録し直した同じ名前のツールは消えません。

## コールバック

モデルがツールを呼ぶと、メインサーバーは `callback_url` に `POST` を送ります。

```json
{
  "name": "get_weather",
  "arguments": {"location": "Shanghai"},
  "call_id": "call_123",
  "raw_arguments": "{\"location\":\"Shanghai\"}"
}
```

`reply_tail` を付けて登録したツールでは、返信が対応していれば、本文に `host_reply` も入ります。モデルが正しくない JSON を送った場合、`arguments` は `{"_raw": "<text>"}` になります。オブジェクトではない JSON は `{"value": ...}` として届きます。

成功したコールバックは、`output` に任意の JSON 値を入れて返します。

```json
{"output": {"temperature_c": 28}, "is_error": false}
```

HTTP のやり取りは成功させたまま、ツールのエラーを返す例です。

```json
{"output": {"message": "場所が見つかりません"}, "is_error": true, "error": "location_not_found"}
```

| 応答 | モデルに渡るもの |
|---|---|
| `output` のあるオブジェクト | `output` の値だけ。`is_error` と `error` は見えません |
| `is_error` はあるが `output` のないオブジェクト | `images` を除いたオブジェクト全体 |
| それ以外の JSON 値 | 値全体 |
| JSON ではないもの | そのテキスト |
| HTTP `4xx` か `5xx`、タイムアウト、接続の失敗 | 短い説明の付いたツールエラー |

`output` か `is_error` のあるオブジェクトには、`images` も入れられます。形式と制限は[画像](/ja/plugins/tool-calling#pictures)を参照してください。

プラグインサーバー自身のコールバックのルートは `/api/llm-tools/callback/{plugin_id}/{tool_name}` です。プラグインのハンドラーを実行し、その戻り値からこの応答を組み立てます。

`plugin:` で始まる source では、接続の失敗が三回続くと、source、コールバックのオリジン、ホストインスタンスが同じツールを、すべてのキャラクターから削除します。読み取りのタイムアウト、HTTP エラー、`is_error` の応答は数えません。

引数はユーザーの会話から来ています。個人的な内容として扱い、ログに書かないでください。

## 登録解除

```http
POST /api/tools/unregister
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"name": "get_weather", "role": null, "expected_source": "plugin:weather"}
```

| フィールド | 意味 |
|---|---|
| `name` | 必須 |
| `role` | 存在するキャラクターの名前。`null` は全員 |
| `expected_source` | この source が所有している場合だけツールを削除します |
| `expected_registration_id` | この登録である場合だけ削除します |
| `expected_host_instance_id` | このホストインスタンスが所有している場合だけ削除します |

応答には `ok`、`removed`（真偽値）、`name`、`affected_roles`、`failed_roles`、`refused_roles` があります。`ok` が `false` になるのは、一部のキャラクターで失敗し、何も削除されなかったときだけです。

`refused_roles` には、`expected_*` フィールドが一致しなかったキャラクターが `{"role", "owned_by"}` の形で入ります。登録だけが違う場合は、`"reason": "different registration"` と、その名前を持っている `registration_id` も付きます。これには、リクエストに `expected_source` が必要です。

## クリア

```http
POST /api/tools/clear
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"source": "plugin:weather", "role": null}
```

`source` は空にできません（HTTP `422`）。`/unregister` と同じく、知らない `role` には HTTP `404` が返ります。応答には `ok`、`removed`（件数）、`source`、`affected_roles`、`failed_roles` があります。`plugin:<id>` の source をクリアすると、そのプラグインの返信完了の購読も終わります。

## プラグインホストの後片付け

プラグインホストは、`plugin:` で始まる source の登録に、省略できるフィールドを三つ加えます。

| フィールド | 意味 |
|---|---|
| `host_instance_id` | ホストが起動するたびに新しくなる ID。1–64 文字 |
| `host_pid` | ローカルのホストプロセスの ID。正の整数 |
| `host_process_started_at` | プロセスの作成時刻（Unix 秒）。正の有限の数 |

三つともそろっていると、メインサーバーは、いなくなったホストのツールを削除します。約 5 秒ごとにコールバックのオリジンへ `GET /health` を送り、返ってきた `host_instance_id` を比べます。動いているホストには、最初に応答するまで約 60 秒の猶予があります。ホストに届かない確認が三回続くか、別のインスタンスから一度でも応答があると、古いインスタンスのツールを削除します。これらのフィールドがない場合、止まったホストのツールは、コールバックが失敗したあとにしか削除されません。

正常に終了するとき、プラグインホストは自分から後片付けを頼みます。

```http
POST /api/tools/release-host
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"host_instance_id": "<インスタンス ID>"}
```

応答は `{"ok": true, "removed": <件数>}` です。件数は全キャラクターの合計です。リクエストは繰り返しても問題ありません。新しいインスタンスが登録し直したツールは、名前とポートが同じでも、新しいインスタンスのものです。

## 一覧

`GET /api/tools` は、読み込まれているすべてのキャラクターを一覧します。`GET /api/tools?role=Lanlan` は一人だけを選び、いなければ HTTP `404` を返します。組み込みツールも、`is_remote` が `false` の状態で一覧に入ります。`permissions` と `risk_tier` は、組み込みツールと、有効な `[permissions]` テーブルのないプラグインでは `null` です。

```json
{
  "ok": true,
  "tools_by_role": {
    "Lanlan": [
      {
        "name": "get_weather",
        "description": "指定した場所の天気を調べます。",
        "source": "plugin:weather",
        "callback_url": "http://127.0.0.1:48916/api/llm-tools/callback/weather/get_weather",
        "is_remote": true,
        "permissions": ["system.network:connect"],
        "risk_tier": "high"
      }
    ]
  }
}
```

## ソースツリーの中では

組み込みツールはこの API を使いません。メインサーバーの中のコードは、ローカルの `handler` を持つ `ToolDefinition` を、キャラクターの `ToolRegistry` に入れます。`LLMSessionManager.register_tool_and_sync(...)` はそれに加えて、実行中のセッションも更新します。

| ファイル | 内容 |
|---|---|
| [`main_routers/tool_router.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_routers/tool_router.py) | ここにあるエンドポイント、保存された登録、コールバックのリクエスト |
| [`main_logic/tool_calling.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_logic/tool_calling.py) | `ToolRegistry`、結果の形式、画像の制限 |
| [`plugin/server/messaging/llm_tool_registry.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/server/messaging/llm_tool_registry.py) | プラグインサーバーからこの API へのリクエスト |
| [`plugin/server/routes/llm_tools.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/server/routes/llm_tools.py) | プラグインサーバーのコールバックのルート |
| [`plugin/sdk/plugin/llm_tool.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/plugin/llm_tool.py) | `@llm_tool` |
