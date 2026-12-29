# Config API

**プレフィックス:** `/api/config`

この router は同梱 frontend が使う provider 設定、接続 probe、モデル表示設定、locale hint、会話設定、GPT-SoVITS 検出、実行時 proxy 切替を提供します。

::: warning 内部設定 surface
同梱 UI 向けで、versioned public SDK ではありません。JSON field は provider と frontend 機能に伴って増えます。独自認証を追加しない限り loopback のみで公開してください。
:::

## Provider 設定と probe

### `POST /api/config/test_connectivity`

設定画面と同じ種類の provider probe を実行します。Pydantic body は 2 モードです。

```json
{
  "provider_key": "openai",
  "provider_scope": "core",
  "api_key": "..."
}
```

または custom endpoint:

```json
{
  "url": "https://example.test/v1",
  "api_key": "...",
  "model": "model-name",
  "provider_type": "openai_compatible",
  "sub_type": "",
  "voice_id": "",
  "is_free": false
}
```

応答は `success`、必要に応じて `error`、`error_code`、`resolved_url`。Pydantic 型エラーは `422`。network/auth/model 失敗は設定画面で分類表示するため、通常 HTTP `200` と `success: false` です。

### `POST /api/config/list_models`

設定 UI の model ID picker 向けに、upstream endpoint が提供する model を一覧します。body は connectivity test の 2 モードに対応します：

```json
{
  "provider_key": "openrouter",
  "api_key": "..."
}
```

または custom endpoint：

```json
{
  "url": "https://example.test/v1",
  "api_key": "...",
  "model_type": "conversation",
  "provider_type": "openai_compatible"
}
```

設定 UI は mask された key しか持たないため、保存済み key はこの endpoint が解決します。制約は 2 つです：

- Built-in provider：endpoint は常に `config/api_providers.json` から取ります（MiMo の Token Plan node への切り替えのみ可、HTTPS 限定）。`api_key` が mask または空なら、API Key Book の該当 provider の key を使います。
- Custom endpoint：HTTP(S) URL のみ受け付けます。`api_key` が mask の場合、`url` がその slot に保存済みの endpoint と一致するときだけ保存済み `<model_type>ModelApiKey` を再利用し、それ以外は `key_required` を返します。

成功時は `{"success": true, "models": [{"id": "...", "name": "..."}], "resolved_url": "..."}` を id 順で返し、`name` は upstream が名前を返した場合のみ含まれます。`models/` prefix を外すのは Gemini の endpoint のみで、他の id はそのまま返します。失敗時は HTTP `200` と `success: false` に加え、`unsupported`（無料版・固定モデル provider・WebSocket endpoint・`/models` なし）、`auth_failed`、`key_required`、`rate_limited`、`timeout`、`empty` などの `error_code` を返します。

### Core provider

| メソッドとパス | 用途 |
|---|---|
| `GET /api/config/core_api` | core/assist/audio provider の実効設定を取得。保存済み secret は mask されます。 |
| `POST /api/config/core_api` | 検証済み設定を merge し、影響する session を通知/再起動。UI が返した mask は新しい key として扱いません。この保存で provider またはアカウントを失う voice を使うキャラクターは、その voice が消去されます。他の voice はそのままです。`previewVoiceChanges: true` を付けると保存せず、該当するキャラクターを `voices_affected` で返します。 |
| `GET /api/config/api_providers` | runtime provider catalog と frontend metadata を返します。 |
| `GET /api/config/tts_mute` | 彼女の声がミュートかどうか（保存済みの `disableTts`）を `{ "success": true, "muted": bool }` で返します。 |
| `POST /api/config/tts_mute` | `{ "muted": bool }` を `disableTts` として保存します。`POST /api/config/core_api` と違い、ページの再読み込みも session の終了も行いません。保存した値を返します。 |

POST body は `coreApi`、`coreApiKey`、`assistApi` など同梱設定 UI の field と provider 固有 field を使う拡張可能 JSON です。

`POST /api/config/tts_mute` の body は `{ "muted": true | false }` のみです（それ以外は `400`）。他のローカル書き込みと同じく `X-CSRF-Token` ヘッダーが必要です。進行中の session は保存された値に自分で追従します。値がクールダウン（5 秒）の間変わらず、発話中でもないときに TTS worker を作り直します（ミュート中は無音の worker）。クールダウン中に元へ戻した場合は何も作り直しません。話している途中の返答は切らず、音声通話も再接続しません。realtime モデル自身の声を使う session はこのスイッチを使いません。

### GPT-SoVITS

| メソッドとパス | 用途 |
|---|---|
| `POST /api/config/gptsovits/list_voices` | HTTP base URL を検証し、音声一覧を proxy。 |
| `POST /api/config/gptsovits/test_connectivity` | WebSocket init/ready/synthesis を再生なしで検証。 |

いずれも設定画面の接続値を受け `success` envelope を返します。検証・接続失敗は段階により `400`、`502`、`504` です。

## Preference と会話設定

| メソッドとパス | 用途 |
|---|---|
| `GET /api/config/preferences` | モデルごとの表示 preference を取得。 |
| `POST /api/config/preferences` | 必須 `model_path`、`position`、`scale` と、任意 `parameters`、`display`、`rotation`、`viewport`、`camera_position` を保存。 |
| `POST /api/config/preferences/set-preferred` | 必須 `model_path` を preference 順序の先頭へ移動。 |
| `GET /api/config/conversation-settings` | global 会話設定と初回既定値用 telemetry branch を取得。 |
| `POST /api/config/conversation-settings` | global 会話設定を保存。`noiseReductionEnabled` は互換 active session に即時適用。 |

検証失敗は通常 `{ "success": false, "error": "..." }`、storage maintenance 中は HTTP service unavailable になる場合があります。

`GET /api/config/conversation-settings` は JSON body と `ETag` header の
両方で revision を返します。`POST` ではその ETag を `If-Match` として送り返してください。
revision が古い場合は `412 Precondition Failed` とともに現在の設定、revision、decision
metadata、ETag が返るため、caller は merge 後に retry できます。旧 client との互換性の
ため `If-Match` 省略も受け付けますが、現行 client は conditional write を使用します。
`reset` が `true` の場合、cloud restore に設定が存在しないこと自体が authoritative
です。現行 client は古い local storage から server を再投入せず、conditional
writeback の前に会話設定の既定値を具体化します。
現行 client は full-snapshot write に
`X-Conversation-Settings-Full-Snapshot: 1` を付けます。pre-hydration の
partial write は reset marker を保持し、response 側で既定値を適用できるようにします。
`independentAsrEnabled` の更新時、bundled UI は
`X-Conversation-Settings-ASR-Decision` に JSON
`{writeId, writerId, value}` decision tuple も送り、古い window request が最後に完了しても
server が古い decision を拒否できるようにします。

## ページ・言語データ

| メソッドとパス | 用途 |
|---|---|
| `GET /api/config/page_config` | 指定/現在キャラクターと Live2D、VRM、MMD、PNGTuber path を解決。任意 query `lanlan_name`。応答は `no-store`。 |
| `GET /api/config/mutation_token` | `X-CSRF-Token` header に入れる `autostart_csrf_token` だけを返します。`page_config` も返しますが、先に Steam の照会を待つことがあります。応答は `no-store`。 |
| `GET /api/config/character_reserved_fields` | frontend/backend 共通の予約 profile field 設定を返します。 |
| `GET /api/config/steam_language` | Steam locale と利用可能なら GeoIP hint を返します。 |
| `GET /api/config/user_language` | frontend/subtitle 用 user language を返します。 |

## Proxy mode

### `POST /api/config/set_proxy_mode`

現在 process の proxy 環境変数を hot switch します。

```json
{ "direct": true }
```

`true` は proxy 変数を snapshot・削除し `NO_PROXY=*` を設定、`false` は snapshot を復元します。`proxies_after` の資格情報は除去済みです。実行中 process のみ変更します。

## 実装で確認した route 一覧

```text
POST /api/config/test_connectivity
POST /api/config/list_models
GET  /api/config/core_api
POST /api/config/core_api
GET  /api/config/api_providers
GET  /api/config/tts_mute
POST /api/config/tts_mute
POST /api/config/gptsovits/list_voices
POST /api/config/gptsovits/test_connectivity
GET  /api/config/steam_language
GET  /api/config/user_language
GET  /api/config/character_reserved_fields
GET  /api/config/page_config
GET  /api/config/mutation_token
GET  /api/config/preferences
POST /api/config/preferences
POST /api/config/preferences/set-preferred
GET  /api/config/conversation-settings
POST /api/config/conversation-settings
POST /api/config/set_proxy_mode
```
