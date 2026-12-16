# Memory API

**Prefix:** `/api/memory`

This is the main server's browser and settings API for memory. It exposes recent-memory editing, memory feature toggles, character-memory renaming, local repetition insights, habitual-phrase avoid-list management, external memory import, and user-initiated cleanup of legacy storage. It is not a generic proxy for the process-local [Memory Server API](/api/memory-server).

All routes are declared without a trailing slash. Write operations can return `409` while cloud storage is in maintenance or read-only mode.

## Endpoint summary

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/memory/recent_files` | List logical recent-memory filenames |
| `GET` | `/api/memory/recent_file` | Read one recent-memory file |
| `POST` | `/api/memory/recent_file/save` | Replace one character's recent-memory history |
| `POST` | `/api/memory/update_catgirl_name` | Compatibility alias for the full character rename transaction |
| `GET` | `/api/memory/review_config` | Read the automatic recent-memory review toggle |
| `POST` | `/api/memory/review_config` | Update the automatic recent-memory review toggle |
| `GET` | `/api/memory/powerful_memory_config` | Read the powerful-memory toggle |
| `POST` | `/api/memory/powerful_memory_config` | Update the powerful-memory toggle and run any required migration |
| `GET` | `/api/memory/insight_characters` | List characters eligible for repetition-insight analysis |
| `POST` | `/api/memory/repetition_insights` | Run local-only repetition analysis on persisted assistant replies |
| `POST` | `/api/memory/repetition_effects/reset` | Clear local anti-repeat effect aggregates for one character |
| `GET` | `/api/memory/habitual_phrases` | Read a character's habitual-phrase avoid list and panel state |
| `POST` | `/api/memory/habitual_phrases/override` | Allow, suppress, or clear a user override on one habitual phrase |
| `POST` | `/api/memory/habitual_phrases/recompute` | Recompute a character's habitual-phrase avoid list immediately |
| `POST` | `/api/memory/external_import/preview` | Preview OpenClaw, Hermes, or Molili Markdown/ZIP imports without writing |
| `POST` | `/api/memory/external_import/commit` | Commit a previewed external memory import into a character's stores |
| `GET` | `/api/memory/external_import/progress` | Poll active external-import progress counters for a character |
| `GET` | `/api/memory/farewell-summary` | Read-only memory summary for the desktop exit farewell card |
| `GET` | `/api/memory/summary_health` | Read-only proxy for background summary compression health and active alerts |
| `GET` | `/api/memory/legacy/scan` | Scan user-visible legacy memory roots without changing them |
| `POST` | `/api/memory/legacy/purge` | Delete explicitly selected entries from scanned legacy roots |

## Recent memory files

The browser API retains the logical filename `recent_<character>.json` for compatibility. Current storage resolves that name to `memory/<character>/recent.json`; legacy flat files are still readable during migration.

### `GET /api/memory/recent_files`

No parameters.

The route searches both the active and project memory roots, deduplicates logical filenames, and returns them in sorted order.

```json
{
  "files": ["recent_小天.json", "recent_小夜.json"]
}
```

### `GET /api/memory/recent_file`

**Query parameters**

| Name | Type | Required | Description |
|---|---|---:|---|
| `filename` | string | yes | Logical filename such as `recent_小天.json`; path separators and `..` are rejected |

The `content` field is the file's UTF-8 JSON text, not a parsed message array.

```json
{
  "content": "[{\"type\":\"human\",\"data\":{...}}]",
  "fingerprint": "b4c1000000000000000000000000000000000000000000000000000000000000",
  "identity_token": "a7e3111111111111111111111111111111111111111111111111111111111111"
}
```

`fingerprint` and `identity_token` are opaque snapshot tokens. A client that
edits this content must retain both values and return them unchanged with the
corresponding save request.

Errors use `{"success": false, "error": "..."}` with `400` for an invalid filename and `404` when the logical file cannot be resolved.

### `POST /api/memory/recent_file/save`

Replaces the selected character's recent history and cancels any in-flight review for that character so the manual edit can take effect.

**Request body**

```json
{
  "filename": "recent_小天.json",
  "fingerprint": "b4c1000000000000000000000000000000000000000000000000000000000000",
  "identity_token": "a7e3111111111111111111111111111111111111111111111111111111111111",
  "chat": [
    { "role": "human", "text": "Hello!" },
    { "role": "ai", "text": "Hi there!" }
  ]
}
```

| Field | Type | Required | Description |
|---|---|---:|---|
| `filename` | string | yes | Must match `recent_<character>.json`; the character name is derived from this field |
| `fingerprint` | string | yes | Opaque content token returned by the GET used to populate this edit |
| `identity_token` | string | yes | Opaque file-identity token returned by the same GET |
| `chat` | array | yes | Replacement history, up to 10,000 entries |
| `chat[].role` | string | yes | Stored message type, normally `human`, `ai`, or `system` |
| `chat[].text` | string | no | Message text; defaults to an empty string |
| `chat[].source_index` | integer | no | Index of this entry in the array returned by the GET; used only to place entries |
| `chat[].theater` | boolean | no | Marks an entry that stands for a theater memory message; it is never written as ordinary text |

Each message is limited to 32,768 text characters and the request to 2,097,152 text characters in total. Unknown fields on a chat entry are not persisted.

Theater memory messages (theater episode capsules) are read-only here. Every
theater message of the current snapshot is kept verbatim, metadata included, at
its original position, whatever the posted `chat` contains for it; only ordinary
messages are replaced. If a client without `source_index` posts an entry that
matches no stored message while a theater message is also unmatched, the save is
rejected with `409` and `code: "RECENT_FILE_THEATER_READONLY"`.

Success:

```json
{
  "success": true,
  "need_refresh": true,
  "catgirl_name": "小天",
  "fingerprint": "d8f2222222222222222222222222222222222222222222222222222222222222",
  "identity_token": "a7e3111111111111111111111111111111111111111111111111111111111111"
}
```

Validation failures return `400` with `success: false`. Missing snapshot tokens
or a concurrent file/identity change returns `409`; conflicts use
`code: "RECENT_FILE_CONFLICT"` and include the current tokens. On conflict,
GET the file again and merge the user's edits before saving. Do not replay the
old `chat` merely with the returned tokens. A successful response returns the
tokens for a subsequent edit. A storage failure returns `success: false` and an
`error` field; cloud-storage maintenance is also reported as `409`.

## Character memory rename

### `POST /api/memory/update_catgirl_name`

Compatibility alias for the canonical
`POST /api/characters/catgirl/{old_name}/rename` transaction. It drains memory
review/compression tasks, publishes the character rename, migrates all memory
and card state, reloads the memory server, and rolls back on failure. A legacy
follow-up call after that transaction already committed succeeds as an
idempotent no-op.

```json
{
  "old_name": "旧名字",
  "new_name": "新名字"
}
```

Both fields are required strings. Historical `old_name` values may contain dots; `new_name` uses the current character-name rules and cannot be a reserved route name.

```json
{
  "success": true,
  "memory_renamed": true,
  "memory_server_reloaded": true
}
```

An idempotent follow-up returns `changed: false`, `already_renamed: true`, and
`exists_after`. This no-op is allowed only when configuration already contains
the new name and the old storage is gone. If configuration was published but
old storage remains, the route returns `409` instead of hiding a partial rename;
repair it through the canonical character-management endpoint. Invalid or
missing names return `400`. The operation can also return `409` when storage is
not writable.

## Memory feature toggles

### `GET /api/memory/review_config`

Returns whether automatic review and correction of recent memory is enabled. The default is `true` when the setting is absent.

```json
{ "enabled": true }
```

Reads wait for pending memory-toggle writes before returning the persisted value. Missing files or setting keys default to `true`. Unreadable files, malformed JSON, a non-object configuration, or a non-boolean setting return HTTP `503` with `{"error": "..."}` and no `enabled` value. An invalid setting value additionally returns `"code": "invalid_memory_setting"`; the browser offers an explicit on/off repair choice. A valid boolean POST can repair that setting while preserving other fields.

### `POST /api/memory/review_config`

The body must be a JSON object with a required boolean `enabled`; malformed JSON, a missing field, or any other type returns HTTP `400` with `{"success": false, "error": "..."}`. Read or save failures return `success: false` without replacing an unreadable, malformed, or non-object configuration. Only a missing file starts a new configuration. The two memory-toggle updates are serialized through any required migration and file save. When saving powerful memory as `false`, migration runs unless the stored value is already the boolean `false`; an invalid legacy value is treated as unknown.

```json
{ "enabled": false }
```

The route persists `recent_memory_auto_review` in `core_config.json`.

```json
{ "success": true, "enabled": false }
```

Failures use `{"success": false, "error": "..."}`. Storage maintenance can return `409`.

### `GET /api/memory/powerful_memory_config`

Returns the `powerful_memory_enabled` setting. The default is `true` for existing installations without an explicit value.

```json
{ "enabled": true }
```

Reads wait for pending memory-toggle writes before returning the persisted value. Missing files or setting keys default to `true`. Unreadable files, malformed JSON, a non-object configuration, or a non-boolean setting return HTTP `503` with `{"error": "..."}` and no `enabled` value. An invalid setting value additionally returns `"code": "invalid_memory_setting"`; the browser offers an explicit on/off repair choice. A valid boolean POST can repair that setting while preserving other fields.

### `POST /api/memory/powerful_memory_config`

The body must be a JSON object with a required boolean `enabled`; malformed JSON, a missing field, or any other type returns HTTP `400` with `{"success": false, "error": "..."}`. Read or save failures return `success: false` without replacing an unreadable, malformed, or non-object configuration. Only a missing file starts a new configuration. The two memory-toggle updates are serialized through any required migration and file save. When saving powerful memory as `false`, migration runs unless the stored value is already the boolean `false`; an invalid legacy value is treated as unknown.

```json
{ "enabled": false }
```

The powerful-memory switch controls the evidence-driven LLM paths, including signal analysis, merge-on-promotion, rebuttal checks, negative-target checks, fact deduplication, and persona corrections. The lightweight feedback path remains available when powerful memory is off.

An `ON` to `OFF` transition first asks the memory-server process to reset the age anchor on confirmed reflections. This prevents old confirmed entries from being promoted immediately by the time-driven fallback. The configuration is saved only after that migration succeeds.

Success:

```json
{ "success": true, "enabled": false }
```

Migration or persistence failure:

```json
{ "success": false, "error": "migration HTTP 409" }
```

## Repetition insights and anti-repeat effects

### `GET /api/memory/insight_characters`

No parameters.

Returns the sorted list of character names accepted by `POST /api/memory/repetition_insights`. It combines configured characters with real, non-symlink, non-legacy-vector-store character memory directories and recent-memory files on disk.

```json
{
  "characters": ["小天", "小夜"]
}
```

### `POST /api/memory/repetition_insights`

Runs a local-only analysis of persisted assistant replies without calling an LLM or sending data off-device. The route forwards to the memory server's `/internal/memory/{character_name}/repetition_insights`, strips internal `_anti_repeat_response_ids`, and enriches the report with local anti-repeat `effectiveness` and folded `associations`.

**Request body**

| Field | Type | Required | Default | Description |
|---|---|---:|---|---|
| `character_name` | string | yes | — | Target character name |
| `language` | string | yes | — | One of `en`, `es`, `pt`, `ru`, `ja`, `ko`, `zh-CN`, `zh-TW` |
| `assistant_message_limit` | integer | no | `100` | Number of latest assistant messages to inspect (`3`–`100`) |
| `effect_days` | integer | no | `30` | Fallback effect window (`7`, `30`, or `90`); retained for older client compatibility |

Returns `200` with `success: true`, `schema_version`, `artifact_type`, `character_name`, `language`, `parameters`, `summary`, `candidates`, `effectiveness`, and `associations`. Invalid character names, unsupported languages, or miner errors return `422`; missing characters return `404`; an unavailable memory server or active write fence returns `503`.

### `POST /api/memory/repetition_effects/reset`

Clears only the local anti-repeat effect aggregates for an existing character.

**Request body**

```json
{
  "character_name": "小天"
}
```

Returns `{"success": true, "character_name": "小天", "cleared": true}` on success, `422` for an invalid character name, `404` when the character is not found, and `503` when the effect store is unavailable.

## Habitual phrases avoid list

### `GET /api/memory/habitual_phrases`

Returns the character's habitual-phrase avoid-list panel as the next session start will apply it.

**Query parameters**

| Name | Type | Required | Description |
|---|---|---:|---|
| `character_name` | string | yes | Target character name |
| `ui_language` | string | no | Browser UI language fallback when no durable character prompt locale is stored |

Returns `200` with `success`, `character_name`, `switches` (`natural_expression`, `review`), `rules` (`min_sessions`, `session_gap_minutes`, `max_items`, `candidate_pool`, `prompt_max_tokens`, `refresh_interval_hours`, `max_age_days`), `next_refresh_at`, `computed_at`, `language`, `language_matches`, `stale`, `parameters`, `source`, `review`, `entries`, `injected`, and `overrides`. Invalid names return `422`, missing characters return `404`, and store unavailability returns `503`.

### `POST /api/memory/habitual_phrases/override`

Sets or clears a user override (`allow`, `suppress`, or `clear`) for one phrase, then returns the refreshed panel payload from `GET /api/memory/habitual_phrases`.

**Request body**

| Field | Type | Required | Description |
|---|---|---:|---|
| `character_name` | string | yes | Target character name |
| `phrase` | string | yes | Phrase text (`1`–`200` characters) |
| `action` | string | yes | `"allow"`, `"suppress"`, or `"clear"` |
| `ui_language` | string | no | Optional UI language hint (up to `32` characters) |

Invalid names or invalid phrases return `422`; missing characters return `404`; active restore/maintenance mode or store unavailability returns `503`.

### `POST /api/memory/habitual_phrases/recompute`

Triggers an immediate recomputation of the character's habitual-phrase avoid list via the memory server (130-second forwarding timeout) and returns the refreshed panel payload.

**Request body**

| Field | Type | Required | Description |
|---|---|---:|---|
| `character_name` | string | yes | Target character name |
| `ui_language` | string | no | Optional UI language hint (up to `32` characters) |

Returns `409` with `{"success": false, "error": "already recomputing"}` if a recomputation is already in progress for that character, `422` for an invalid name, `404` when not found, and `503` when recomputation is unavailable.

## External memory import

### `POST /api/memory/external_import/preview`

Parses OpenClaw, Hermes, or Molili Markdown files or ZIP archives without writing memory files. Non-multipart requests that declare a valid integer `Content-Length` header exceeding `EXTERNAL_IMPORT_MAX_REQUEST_BODY_BYTES` are capped by middleware; `multipart/*` requests and chunked or other requests without a valid integer `Content-Length` pass through.

**Request body**

| Field | Type | Required | Description |
|---|---|---:|---|
| `character_name` | string | yes | Target character name (allows dots; max `50` chars) |
| `source_format` | string | no | `"auto"` (default), `"openclaw"`, `"hermes"`, or `"molili"` |
| `files` | array | no | List of `{path/name, content}` objects; mutually exclusive with `archive_b64` |
| `archive_b64` | string | no | Base64-encoded ZIP archive (optional `data:` prefix); mutually exclusive with `files` |

Returns `success`, `character_name`, `source_format`, `files`, `counts` (`persona`, `facts`, `daily`), `candidate_count`, `persona_fusion_calls`, `persona_candidate_tokens`, `daily_extraction_calls`, `daily_candidate_tokens`, `warning_count`, `warnings` (at most 20), `candidates` (at most 100), and `truncated_preview`. Molili archives also include `character_card`, `master_profile`, `skipped`, and `snapshot_time`. Non-multipart requests whose valid integer `Content-Length` header exceeds `EXTERNAL_IMPORT_MAX_REQUEST_BODY_BYTES` are rejected earlier by `InboundBodySizeLimitMiddleware` with HTTP `413` and `{"ok": false, "error_code": "payload_too_large", "max_bytes": ..., "error": ...}` (not `{success, error}`); `multipart/*` requests and chunked or other requests without a valid integer `Content-Length` pass through to the application without middleware `413` rejection. Import field/file validation and OpenClaw/Hermes Markdown/ZIP (`ExternalMemoryImportError`) parsing failures return `400`; malformed request-body JSON decoding failures (such as `{`), invalid ZIP container errors (`zipfile.BadZipFile`) under `source_format: "molili"` (currently not wrapped as `ExternalMemoryImportError`), and other unexpected errors return `500`.

### `POST /api/memory/external_import/commit`

Merges a previewed external memory import into the character's memory stores via `POST /internal/memory/import_external_markdown` (480-second forwarding timeout).

**Request body**

Accepts the same `character_name`, `source_format`, and `files` / `archive_b64` fields as `preview`, plus:

| Field | Type | Required | Description |
|---|---|---:|---|
| `acknowledge_warnings` | boolean | conditional | Must be `true` when suspicious-instruction warnings are present; otherwise returns `409` |
| `render_language` | string | no | Validated render-only locale fallback; never persists as a durable language preference |

On success returns `success: true`, `need_refresh: true`, `memory_server_reloaded: true`, `status: "success"`, `character_name`, `source_format`, `imported_files`, `added_persona`, `added_facts`, `skipped_duplicates`, and `warning_count`. Non-multipart requests whose valid integer `Content-Length` header exceeds `EXTERNAL_IMPORT_MAX_REQUEST_BODY_BYTES` are rejected earlier by `InboundBodySizeLimitMiddleware` with HTTP `413` and `{"ok": false, "error_code": "payload_too_large", "max_bytes": ..., "error": ...}` (not `{success, error}`); `multipart/*` requests and chunked or other requests without a valid integer `Content-Length` pass through to the application without middleware `413` rejection. Router/memory-server errors: `400` (import field/file validation or OpenClaw/Hermes Markdown/ZIP `ExternalMemoryImportError` parsing failure, or upstream rejection without a partial/too-large error code), `409` (unacknowledged warnings or cloud-storage maintenance), `413` (`error_code: "external_import_too_large"` with `partial_import`), `500` (`error_code: "external_import_partial"` with `partial_import`, malformed request-body JSON decoding failures such as `{`, invalid ZIP container errors `zipfile.BadZipFile` under `source_format: "molili"`, or other unexpected failures), and `504` (`error_code: "external_import_timeout"` on forwarding client timeout). On `504`, the import may still be running on the memory server (read timeout after dispatch) or may not have started (connect or pool timeout); callers can check `GET /api/memory/external_import/progress` (one in-memory entry per character, which may still reflect a prior run or be overwritten by an overlapping request) or retry the import (fused persona batches and already completed daily diary entries skip reprocessing via fingerprint deduplication, without guaranteeing whole-import or concurrent idempotency).

### `GET /api/memory/external_import/progress`

Polls the memory server's in-memory progress counters for an external import.

**Query parameters**

| Name | Type | Required | Description |
|---|---|---:|---|
| `character_name` | string | yes | Target character name (allows dots; max `50` chars) |

Returns `{"success": true, "active": false}` when no progress entry is currently registered for that character in the current memory-server process (before any import reaches registration, or when an import request was rejected before registering progress), `{"success": true, "active": true, "stage": "persona"|"daily", "persona_total": ..., "persona_done": ..., "daily_total": ..., "daily_done": ..., "finished": false, "started_at": ...}` while active, or `{"success": true, "active": false, "finished": true, ...}` with the retained final stage and counters once the run exits (whether succeeded, failed, or partially completed). Progress is tracked as a single in-memory entry per character, so a new or overlapping import replaces any previous entry for that character. Invalid names return `400`; non-200 HTTP status codes from the memory server are forwarded verbatim, and forwarding failures return `502`.

## Farewell summary

### `GET /api/memory/farewell-summary`

Read-only summary of the currently selected character, shown on the desktop app's exit farewell card. The desktop main process calls it over loopback with a 1.2-second timeout, so the route only reads local files: it calls no model, triggers no sync, and writes nothing.

```json
{
  "memory_count": 128,
  "conversation_count": 342,
  "flashback": {
    "id": "fact_20260314103000_ab12cd34",
    "text": "Master loves curling up at home with a book on rainy days",
    "date": "2026-03-14"
  }
}
```

| Field | Meaning |
|---|---|
| `memory_count` | Local memories, counted like the community card's `totalMemoryCount`: `facts.json` and `facts_archive.json` deduplicated, machine-log rows excluded. |
| `conversation_count` | User messages in the character's `time_indexed.db` (one per conversation turn). Omitted when the database is missing or unreadable. |
| `flashback` | One older memory worth recalling, or `null`. |
| `flashback.id` | Memory ID; IDs that are not plain strings become an opaque stable token. |
| `flashback.text` | The memory text, whitespace collapsed, at most 200 characters. |
| `flashback.date` | Local date (`YYYY-MM-DD`) the memory happened, or was recorded when no event time exists. |

The flashback is drawn only from shareable memories, using the same rules as `/api/card-drop/facts`: private, redacted, machine-log and `neko_visit` rows are skipped, as are archived rows carrying `subject_archived_at` or `arbitration_*`. Memories less than 7 days old are never chosen. Among the rest, memories of importance 5 or higher are preferred, and one is drawn from the oldest quarter weighted by importance, so consecutive calls can differ.

When no character is selected the response is `{"flashback": null}`; when anything fails the counts are omitted rather than returning an error.

## Summary health

### `GET /api/memory/summary_health`

No parameters.

Read-only proxy to the memory server's `GET /summary_health` endpoint (see [Memory Server API](/api/memory-server)). Reports whether background recent-history summarization is healthy without ever exposing raw API keys or dialogue text.

```json
{
  "healthy": true,
  "consecutive_failures": 0,
  "reason": null,
  "last_error_at": null,
  "first_error_at": null,
  "dead_letter_count": 0,
  "affected_characters": [],
  "hard_cap_trimmed_at": null,
  "active_alert": null
}
```

When background summary compression encounters persistent errors, `healthy` becomes `false`, `reason` carries a stable machine-readable code (`auth_or_quota`, `model_or_endpoint`, `rate_limit_or_network`, `invalid_request`, `invalid_output`, or `persist_failed`), and `active_alert` holds the active alert descriptor (`instance_id`, `seq`, `code`, `details`). If the memory server is unreachable or returns a non-200 response, the proxy returns a degraded `200` snapshot with `healthy: false`, `reason: "memory_server_unavailable"`, `affected_characters: []`, and `active_alert: null`.

## Legacy memory cleanup

Legacy cleanup is an explicit two-step operation: scan first, then submit selected absolute paths. The scan never migrates or deletes data.

### `GET /api/memory/legacy/scan`

No parameters.

The response identifies candidate roots outside the active runtime memory directory and describes each direct child. `size_bytes` is `-1` when size calculation is unavailable or exceeds the safety scan limit.

```json
{
  "success": true,
  "runtime_memory_dir": "C:\\...\\memory",
  "legacy_roots": [
    {
      "root": "C:\\...\\old-root\\memory",
      "source": "legacy_app_root",
      "exists": true,
      "entries": [
        {
          "name": "小天",
          "path": "C:\\...\\old-root\\memory\\小天",
          "is_dir": true,
          "size_bytes": 12345,
          "is_unlinked": false,
          "runtime_has_same_name": true
        }
      ]
    }
  ],
  "total_entries": 1,
  "total_size_bytes": 12345
}
```

Unexpected scan failures return `500` with `success: false`.

### `POST /api/memory/legacy/purge`

This is destructive. Send only paths returned as entries by the latest scan.

```json
{
  "paths": [
    "C:\\...\\old-root\\memory\\小天"
  ]
}
```

`paths` must be a non-empty array of absolute paths. Every path must resolve strictly below a currently recognized legacy root. The route rejects relative paths, `..` segments, the root directory itself, and the active runtime memory directory. Missing targets count as already removed, making retries idempotent.

Deletion is best-effort per entry. A successful request can therefore contain both `removed` and `errors`:

```json
{
  "success": true,
  "removed": ["C:\\...\\old-root\\memory\\小天"],
  "errors": [
    { "path": "C:\\...\\not-allowed", "error": "..." }
  ]
}
```

Malformed bodies return `400`; no recognized legacy roots returns `409`; initialization failure returns `500`.
