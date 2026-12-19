# Runtime Tools API

The plugin server uses this API to offer plugin tools to the chat model. The main server exposes it at `/api/tools` (default port `48911`). This page is for people who work on N.E.K.O itself.

> [!IMPORTANT]
> A plugin or a companion program cannot register tools here: the endpoints that change anything answer HTTP `403` to every caller except the plugin server. In a plugin, use `@llm_tool` or `self.register_llm_tool(...)`, see [Tools the character can call](/plugins/tool-calling).

## Who may call it

| Check | Applies to | Otherwise |
|---|---|---|
| The caller connects over loopback. In proxy mode (`NEKO_BEHIND_PROXY`), requests with forwarding headers such as `X-Forwarded-For` do not count as loopback | every endpoint | HTTP `403`, or `401` without instance credentials |
| With `NEKO_BEHIND_PROXY` or `NEKO_ACTIVITY_TRACKER_REMOTE`, an external caller also presents valid instance credentials, such as `Authorization: Bearer <instance_key>` or a paired browser session cookie. With `NEKO_REQUIRE_HTTPS`, plain HTTP from such a caller is refused as well, see [Docker deployment](/deployment/docker). Calls between N.E.K.O's own servers on the same machine stay on plain HTTP | every endpoint | HTTP `401` |
| The header `X-Neko-Tool-Registration-Token` carries the plugin server's credential | `/register`, `/unregister`, `/clear`, `/release-host` | HTTP `403`, `error_code` `tool_registration_forbidden` |

The credential is new at every launch. The launcher and the Docker image give the same one to both servers. If you start the main server and the Agent server as separate commands, hand both the same credential as described in [CONTRIBUTING](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/CONTRIBUTING.md), and restart them together. After a restart of the main server alone, the running plugin server gets `403`, and reloading plugins does not help.

## How long a registration lives

- Registrations are kept in the memory of the main server. They are lost when it restarts.
- An accepted registration also applies to matching characters that are loaded later, and it survives a rebuild of a character's session manager.
- If no matching character is loaded when the request arrives, the registration is refused and not remembered.
- When a character is renamed or deleted, the registrations for that character alone are dropped.
- The response is sent after the active sessions were updated. One exception: a running Gemini Live session cannot change its tools, so it keeps the old list until the next session.

## Route inventory

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/tools/register` | Register a tool, or replace one of the same `source` |
| `POST` | `/api/tools/unregister` | Remove a tool by name |
| `POST` | `/api/tools/clear` | Remove all tools of one `source` |
| `POST` | `/api/tools/release-host` | Remove the tools that a plugin host instance still owns |
| `GET` | `/api/tools` | List current registrations |
| `POST` | `/api/tools/reply-tail/subscribe`, `/unsubscribe`, `/register`, `/status`, `/cancel` | Behind `ctx.reply_tail` of the SDK, see [Images after a reply](/plugins/reply-tail). Loopback only, no registration credential |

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
  "callback_url": "http://127.0.0.1:48916/api/llm-tools/callback/weather/get_weather",
  "role": null,
  "source": "plugin:weather",
  "timeout_seconds": 30
}
```

| Field | Requirements | Default |
|---|---|---|
| `name` | String, 1–64 characters | required |
| `description` | Tool description shown to the model | `""` |
| `parameters` | JSON Schema object for the arguments. Passed to the model provider unchanged | empty object schema |
| `callback_url` | HTTP or HTTPS URL on `localhost`, `127.0.0.0/8`, `::1` or an IPv4-mapped loopback address | required |
| `role` | Name of a loaded character; `null` means every character, also ones loaded later | `null` |
| `source` | Owner of the tool. The plugin server always sends `plugin:<plugin_id>` | `"external"` |
| `timeout_seconds` | Greater than 0 and at most 300 | `30` |
| `reply_tail` | Send `host_reply` with each call, see [Callback](#callback) | `false` |
| `registration_id` | 1–64 characters. Identifies this one registration, so that `/unregister` can target it. Use a new one for every registration, also for a retry, or leave it out | generated |
| `permissions` | At most 64 permission ids, each `[A-Za-z0-9_.:-]{1,128}`. Resolved by the plugin host from `plugin.toml` | `null` |
| `risk_tier` | Highest tier of those permissions: `"high"`, `"medium"`, `"low"` or `"safe"` | `null` |
| `host_instance_id`, `host_pid`, `host_process_started_at` | See [Plugin host cleanup](#plugin-host-cleanup) | `null` |

An unknown `role` returns HTTP `404`. Schema errors, including a `callback_url` that is not loopback, return HTTP `422`.

```json
{
  "ok": true,
  "registered": "get_weather",
  "registration_id": "5f0c6d0e6f0b4c0f9d2c1f0a7b3e4d21",
  "affected_roles": ["Lanlan"],
  "failed_roles": []
}
```

`ok` is `true` when at least one character accepted the tool. Characters whose session could not be updated are listed in `failed_roles` as `{"role", "error"}`.

### Refusals

A tool is replaced only by a registration with the same `source`. If another plugin or a built-in tool holds the name on any target, the whole request is refused. The answer is still HTTP `200`:

```json
{
  "ok": false,
  "registered": "get_weather",
  "registration_id": "5f0c6d0e6f0b4c0f9d2c1f0a7b3e4d21",
  "affected_roles": [],
  "failed_roles": [{"role": "Lanlan", "error": "cross-source overwrite refused"}]
}
```

A conflict with a stored registration has the error `cross-source ledger overwrite refused`. Its `role` is `"*"` if that registration is for all characters.

If no character is loaded, or every one of them failed, `ok` is `false` and `error` is `"no role accepted the registration"`. `failed_roles` is empty when no character is loaded. When every session update failed, the tool stays registered, so the caller should send `/unregister`: with the same `role`, its own `source` as `expected_source`, and the `registration_id` of this answer as `expected_registration_id`. Then a newer registration of the same tool stays.

## Callback

When the model calls the tool, the main server sends `POST` to `callback_url`:

```json
{
  "name": "get_weather",
  "arguments": {"location": "Shanghai"},
  "call_id": "call_123",
  "raw_arguments": "{\"location\":\"Shanghai\"}"
}
```

For a tool registered with `reply_tail`, the body also has `host_reply` when the reply supports it. If the model sent invalid JSON, `arguments` is `{"_raw": "<text>"}`; JSON that is not an object arrives as `{"value": ...}`.

A successful callback returns any JSON value in `output`:

```json
{"output": {"temperature_c": 28}, "is_error": false}
```

A tool-level error, without failing the HTTP exchange:

```json
{"output": {"message": "location not found"}, "is_error": true, "error": "location_not_found"}
```

| Response | What the model gets |
|---|---|
| Object with `output` | only the value of `output`. `is_error` and `error` are not shown to it |
| Object with `is_error` but without `output` | the whole object, without `images` |
| Any other JSON value | the whole value |
| Not JSON | the text |
| HTTP `4xx` or `5xx`, a timeout, or a failed connection | a tool error with a short description |

An object with `output` or `is_error` can also carry `images`. For the format and limits, see [Pictures](/plugins/tool-calling#pictures).

The plugin server's own callback route is `/api/llm-tools/callback/{plugin_id}/{tool_name}`. It runs the plugin's handler and builds this response from the handler's return value.

For sources that begin with `plugin:`, three connection failures in a row remove the tools with the same source, callback origin and host instance from all characters. Read timeouts, HTTP errors and `is_error` responses do not count.

The arguments come from the user's conversation. Treat them as private, and do not write them to a log.

## Unregister

```http
POST /api/tools/unregister
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"name": "get_weather", "role": null, "expected_source": "plugin:weather"}
```

| Field | Meaning |
|---|---|
| `name` | Required |
| `role` | One existing character; `null` means all |
| `expected_source` | Remove the tool only where this source owns it |
| `expected_registration_id` | Remove it only where it is this registration |
| `expected_host_instance_id` | Remove it only where this host instance owns it |

The response has `ok`, `removed` (boolean), `name`, `affected_roles`, `failed_roles` and `refused_roles`. `ok` is `false` only when some characters failed and nothing was removed.

`refused_roles` lists the characters where an `expected_*` field did not match, as `{"role", "owned_by"}`. If only the registration differs, the item also has `"reason": "different registration"` and the `registration_id` that holds the name. This needs `expected_source` in the request.

## Clear

```http
POST /api/tools/clear
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"source": "plugin:weather", "role": null}
```

`source` must not be empty (HTTP `422`). As in `/unregister`, an unknown `role` returns HTTP `404`. The response has `ok`, `removed` (a number), `source`, `affected_roles` and `failed_roles`. Clearing a `plugin:<id>` source also ends that plugin's reply-completed subscriptions.

## Plugin host cleanup

The plugin host adds three optional fields to registrations with a `plugin:` source:

| Field | Meaning |
|---|---|
| `host_instance_id` | A new ID for each host startup, 1–64 characters |
| `host_pid` | The local host process ID, a positive integer |
| `host_process_started_at` | The process creation time in Unix seconds, a positive finite number |

With all three, the main server removes the tools of a host that is gone. It requests `GET /health` at the callback origin about every five seconds and compares the returned `host_instance_id`. A live host has about 60 seconds to answer for the first time. Three checks in a row that find the host unreachable, or one answer from a different instance, remove the old instance's tools. Without these fields, the tools of a dead host are removed only after failed callbacks.

On normal shutdown, the plugin host asks for the cleanup itself:

```http
POST /api/tools/release-host
Content-Type: application/json
X-Neko-Tool-Registration-Token: <token>

{"host_instance_id": "<instance ID>"}
```

The response is `{"ok": true, "removed": <count>}`, counted over all characters. Repeating the request is safe. A tool that a new instance registered again belongs to that instance, even with the same name and port.

## List

`GET /api/tools` lists every loaded character. `GET /api/tools?role=Lanlan` selects one and returns HTTP `404` if it does not exist. Built-in tools are listed too, with `is_remote` `false`. `permissions` and `risk_tier` are `null` for built-in tools and for plugins without a valid `[permissions]` table.

```json
{
  "ok": true,
  "tools_by_role": {
    "Lanlan": [
      {
        "name": "get_weather",
        "description": "Get weather for a location.",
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

## In the source tree

Built-in tools do not use this API. Code inside the main server puts a `ToolDefinition` with a local `handler` into the character's `ToolRegistry`. `LLMSessionManager.register_tool_and_sync(...)` does that and also updates the running session.

| File | Contents |
|---|---|
| [`main_routers/tool_router.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_routers/tool_router.py) | These endpoints, the stored registrations and the callback request |
| [`main_logic/tool_calling.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/main_logic/tool_calling.py) | `ToolRegistry`, the result format and the picture limits |
| [`plugin/server/messaging/llm_tool_registry.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/server/messaging/llm_tool_registry.py) | The plugin server's requests to this API |
| [`plugin/server/routes/llm_tools.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/server/routes/llm_tools.py) | The callback route of the plugin server |
| [`plugin/sdk/plugin/llm_tool.py`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/plugin/llm_tool.py) | `@llm_tool` |
