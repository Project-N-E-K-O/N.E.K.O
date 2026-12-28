# Config API

**Prefix:** `/api/config`

This router exposes the configuration used by the first-party frontend: provider setup, connectivity probes, model display preferences, locale hints, conversation settings, GPT-SoVITS discovery, and runtime proxy selection.

::: warning Internal configuration surface
These routes are designed for the bundled UI, not as a versioned public configuration SDK. JSON field sets can grow with provider and frontend features. Keep the service loopback-only unless you add your own authentication and authorization layer.
:::

## Provider configuration and probes

### `POST /api/config/test_connectivity`

Runs the same class of provider probe used by the setup UI. The Pydantic body supports two modes:

```json
{
  "provider_key": "openai",
  "provider_scope": "core",
  "api_key": "..."
}
```

or a custom endpoint:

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

Response fields are `success`, and when relevant `error`, `error_code`, and `resolved_url`. Pydantic type errors return `422`; network/auth/model failures normally return `200` with `success: false` so the setup UI can display the classified error.

### `POST /api/config/list_models`

Lists the models an upstream endpoint offers, for the model ID pickers in the setup UI. The body mirrors the two connectivity modes:

```json
{
  "provider_key": "openrouter",
  "api_key": "..."
}
```

or a custom endpoint:

```json
{
  "url": "https://example.test/v1",
  "api_key": "...",
  "model_type": "conversation",
  "provider_type": "openai_compatible"
}
```

The setup UI only holds masked keys, so the endpoint resolves stored keys itself, within two limits:

- Built-in provider: the endpoint always comes from `config/api_providers.json` (only MiMo may switch to its Token Plan nodes, and only over HTTPS). A masked or empty `api_key` uses the provider's API Key Book entry.
- Custom endpoint: only HTTP(S) URLs are accepted. A masked `api_key` reuses the stored `<model_type>ModelApiKey` only while `url` is the endpoint saved for that slot; otherwise the response is `key_required`.

On success the response is `{"success": true, "models": [{"id": "...", "name": "..."}], "resolved_url": "..."}`, sorted by id; `name` appears only when the upstream reports one. The `models/` prefix is dropped only for Gemini's endpoint; other ids are returned as reported. Failures return `200` with `success: false` and an `error_code` such as `unsupported` (free tier, fixed-model provider, WebSocket endpoint, or no `/models` route), `auth_failed`, `key_required`, `rate_limited`, `timeout`, or `empty`.

### Core provider endpoints

| Method and path | Purpose |
|---|---|
| `GET /api/config/core_api` | Read the effective core/assist/audio provider configuration. Stored secrets are masked before they are returned. |
| `POST /api/config/core_api` | Merge validated provider settings into the core configuration and notify/restart affected sessions. A masked secret sent back by the UI is not treated as a replacement key. Characters whose voice loses its provider or account through this save have that voice cleared; other voices are kept. With `previewVoiceChanges: true` nothing is saved and the answer lists those characters in `voices_affected`. |
| `GET /api/config/api_providers` | Return the provider catalog and frontend metadata loaded from the runtime provider configuration. |
| `GET /api/config/tts_mute` | Read whether her voice is muted: `{ "success": true, "muted": bool }`, the saved `disableTts` switch. |
| `POST /api/config/tts_mute` | Save `{ "muted": bool }` as `disableTts` without the reset of `POST /api/config/core_api`: no page reload, no session ended. Answers with the saved value. |

The POST body follows the field names returned to the first-party setup UI (for example `coreApi`, `coreApiKey`, `assistApi`, and provider-specific fields). This is a flexible JSON object rather than a fixed Pydantic schema.

`POST /api/config/tts_mute` takes exactly `{ "muted": true | false }` (anything else is `400`) and needs the `X-CSRF-Token` header like the other local writes. A live session follows the saved switch by itself: once it has stayed put for a cooldown (5 seconds) and nothing is being said, the TTS worker is rebuilt from it (a silent one while muted). Switched back within the cooldown, nothing is rebuilt. A reply already being spoken is not cut, and a voice call is not reconnected. Sessions whose voice comes from the realtime model itself do not use the switch.

### GPT-SoVITS

| Method and path | Purpose |
|---|---|
| `POST /api/config/gptsovits/list_voices` | Validate the supplied HTTP base URL and proxy the service's voice-list request. |
| `POST /api/config/gptsovits/test_connectivity` | Exercise the GPT-SoVITS WebSocket init/ready/synthesis flow without playing the result. |

Both take the connection settings used by the setup UI and return a `success` envelope. Upstream validation or connection failures may use `400`, `502`, or `504` depending on the failure stage.

## Preferences and conversation settings

| Method and path | Purpose |
|---|---|
| `GET /api/config/preferences` | Read per-model display preferences. |
| `POST /api/config/preferences` | Save one model's `model_path`, `position`, and `scale`, plus optional `parameters`, `display`, `rotation`, `viewport`, and `camera_position`. |
| `POST /api/config/preferences/set-preferred` | Move the required `model_path` to the front of the preference order. |
| `GET /api/config/conversation-settings` | Read global conversation settings and the telemetry branch used for first-launch defaults. |
| `POST /api/config/conversation-settings` | Save global conversation settings. Updating `noiseReductionEnabled` is applied to active compatible sessions. |

Preference validation failures are usually represented as `{ "success": false, "error": "..." }`. Storage maintenance mode can instead surface an HTTP service-unavailable response.

`GET /api/config/conversation-settings` returns a revision in both the JSON
body and an `ETag` header. Send that ETag back as `If-Match` on `POST`; a stale
revision returns `412 Precondition Failed` with the current settings, revision,
decision metadata, and ETag so the caller can merge and retry. Omitting
`If-Match` remains supported for older clients, but current clients should use
the conditional write.
When `reset` is `true`, the absence of restored cloud settings is
authoritative. Current clients materialize conversation-setting defaults before
their conditional writeback instead of repopulating the server from stale local
storage.
Current clients mark full-snapshot writes with
`X-Conversation-Settings-Full-Snapshot: 1`; partial pre-hydration writes leave
the reset marker intact so their response can still apply defaults.
For `independentAsrEnabled`, the bundled UI also sends
`X-Conversation-Settings-ASR-Decision` with its JSON
`{writeId, writerId, value}` decision tuple; this lets the server reject an
older window's request even when it finishes last.

## Page and language data

| Method and path | Purpose |
|---|---|
| `GET /api/config/page_config` | Resolve the named/current character and model paths for Live2D, VRM, MMD, or PNGTuber. Optional query: `lanlan_name`. Response is `no-store`. |
| `GET /api/config/mutation_token` | Return only `autostart_csrf_token`, the value for the `X-CSRF-Token` header. `page_config` returns it too, but may wait for a Steam query first. Response is `no-store`. |
| `GET /api/config/character_reserved_fields` | Return the reserved character-profile field configuration shared by frontend and backend validation. |
| `GET /api/config/steam_language` | Return the Steam locale plus GeoIP-derived locale hints when available. |
| `GET /api/config/user_language` | Return the user's configured language for frontend/subtitle use. |

## Proxy mode

### `POST /api/config/set_proxy_mode`

Hot-switches process proxy environment variables:

```json
{ "direct": true }
```

`direct: true` snapshots and removes proxy variables and sets `NO_PROXY=*`; `false` restores the snapshot. The response includes sanitized `proxies_after` values with credentials removed. This changes the running process only.

## Implementation-verified route inventory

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
