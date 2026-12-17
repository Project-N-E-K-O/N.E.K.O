# Runtime Tools API

The runtime-tools API lets the plugin server register plugin HTTP callbacks as model-callable tools. The main server exposes it at `/api/tools`; registrations are applied to the current per-character session managers and synchronized to active model sessions before mutation calls return.

> [!IMPORTANT]
> This is a local integration contract, not a remote administration API. Every endpoint accepts loopback clients only. Callback URLs are also restricted to `localhost`, `127.0.0.0/8`, `::1`, or an IPv4-mapped loopback address over HTTP or HTTPS. Other callers receive HTTP `403`; non-loopback callback URLs fail validation with HTTP `422`. When `NEKO_BEHIND_PROXY` or `NEKO_ACTIVITY_TRACKER_REMOTE` is enabled, loopback callers must also present valid instance credentials (such as `Authorization: Bearer <instance_key>` or a paired browser session cookie); otherwise requests fail with HTTP `401`.

`POST /api/tools/register`, `/unregister`, `/clear` and `/release-host` additionally require the plugin server's per-launch credential in the `X-Neko-Tool-Registration-Token` header; other callers receive HTTP `403`. Plugins register tools through `@llm_tool` (see [Registering LLM Tool Calls](/plugins/tool-calling)). `GET /api/tools` needs no tool registration credential.

Registrations are runtime state. They are not persisted across a server restart and a global registration applies only to the character session managers that exist when the request is handled.

## Route inventory

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/tools/register` | Register or replace a remote model-callable tool |
| `POST` | `/api/tools/unregister` | Remove a tool by name |
| `POST` | `/api/tools/clear` | Remove tools carrying a given `source` tag |
| `POST` | `/api/tools/release-host` | Remove tools still owned by a plugin host instance |
| `GET` | `/api/tools` | List current registrations |

## Register

```http
POST /api/tools/register
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{
  "name": "get_weather",
  "description": "Get weather for a location.",
  "parameters": {
    "type": "object",
    "properties": {
      "location": {"type": "string"}
    },
    "required": ["location"]
  },
  "callback_url": "http://127.0.0.1:9333/tools/get_weather",
  "role": null,
  "source": "plugin:weather",
  "timeout_seconds": 30
}
```

| Field | Requirements | Default |
|---|---|---|
| `name` | String, 1–64 characters | required |
| `description` | Tool description shown to the model | `""` |
| `parameters` | JSON Schema object for tool arguments | empty object schema |
| `callback_url` | Loopback HTTP/HTTPS URL | required |
| `role` | Existing character name; `null` targets every current role | `null` |
| `source` | Lifecycle tag used by `clear`; plugins should use `plugin:<id>` | `"external"` |
| `timeout_seconds` | Greater than 0 and at most 300 | `30` |
| `permissions` | Optional list of permission IDs resolved by the plugin host from `plugin.toml` | `null` |
| `risk_tier` | Optional highest permission tier (`"high"`, `"medium"`, `"low"`, `"safe"`) | `null` |

Registration replaces a same-named tool in each target registry. An unknown non-null `role` returns HTTP `404`. Schema errors return HTTP `422`.

The response distinguishes complete, partial, and total failure:

```json
{
  "ok": true,
  "registered": "get_weather",
  "affected_roles": ["Lanlan"],
  "failed_roles": []
}
```

`ok` is false when no role accepted the registration. A partial success keeps `ok: true` and describes synchronization failures in `failed_roles`.

## Callback contract

When the model calls a remote tool, the main server sends:

```json
{
  "name": "get_weather",
  "arguments": {"location": "Shanghai"},
  "call_id": "call_123",
  "raw_arguments": "{\"location\":\"Shanghai\"}"
}
```

A successful callback can return any JSON value through `output`:

```json
{"output": {"temperature_c": 28}, "is_error": false}
```

To return a tool-level error without failing the HTTP exchange:

```json
{"error": "location not found", "is_error": true}
```

The dispatcher treats HTTP `4xx`/`5xx` as tool errors. A non-JSON response is passed through as text output. A request timeout or connection failure also becomes a model-visible tool error.

For sources beginning with `plugin:`, three consecutive connection-level failures evict the tools matching the source, callback origin, and host instance (if supplied) from all character registries. Read timeouts, HTTP error responses, and tool-level `is_error` responses do not count toward eviction.

Callback payloads may contain model-generated arguments derived from user conversation. Keep callbacks local and apply the same privacy handling as the plugin's other user-data paths.

## Unregister and clear

Remove one name from all roles:

```http
POST /api/tools/unregister
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"name": "get_weather", "role": null}
```

Remove every tool registered by one source:

```http
POST /api/tools/clear
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"source": "plugin:weather", "role": null}
```

Both endpoints can target one existing character with `role`. Their responses include `affected_roles` and `failed_roles`; `unregister` returns a boolean `removed`, while `clear` returns the number removed.

## Plugin host cleanup

The plugin host includes three optional fields on registrations with a `plugin:` source:

| Field | Meaning |
|---|---|
| `host_instance_id` | A new ID for each host startup, 1–64 characters |
| `host_pid` | The local host process ID, a positive integer |
| `host_process_started_at` | The process creation time in Unix seconds, a positive finite number |

Providing all three enables proactive cleanup. The main server checks the callback origin's `GET /health` about every five seconds and compares the returned `host_instance_id`. It allows a live host up to about 60 seconds to finish starting before its first successful check; after that, the host is checked as if it had already answered. Three consecutive checks indicating that the host is unreachable, or confirmation that the address belongs to a different instance, remove the old instance's tools from the character registries and replay ledger and schedule an active-session refresh. Registrations without this metadata retain the existing cleanup on callback connection failures.

On normal shutdown, the plugin host requests cleanup immediately:

```http
POST /api/tools/release-host
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"host_instance_id": "<instance ID>"}
```

The response is `{"ok": true, "removed": <count>}`, with a count of removals across character registries. Repeating the request is safe. A tool re-registered by a new instance belongs to that instance even if it uses the same name and port. An `unregister` request can also supply `expected_host_instance_id` to restrict removal to a specific instance.

## List

`GET /api/tools` lists every current role. `GET /api/tools?role=Lanlan` selects one role and returns HTTP `404` if it does not exist. For plugin tools registered by a host that resolved `plugin.toml`, `permissions` and `risk_tier` report the read-only permission summary (`null` when undeclared or unparsed, e.g. built-in tools or legacy plugins without `[permissions]`).

```json
{
  "ok": true,
  "tools_by_role": {
    "Lanlan": [
      {
        "name": "get_weather",
        "description": "Get weather for a location.",
        "source": "plugin:weather",
        "callback_url": "http://127.0.0.1:9333/tools/get_weather",
        "is_remote": true,
        "permissions": ["system.network:connect"],
        "risk_tier": "high"
      }
    ]
  }
}
```
