# Plugin model slots

**Status: current contract** of the host side. Plugin authors read
[Call an AI model](/plugins/models) instead: how to declare a usage, call the
model, and handle the errors.

The host stores plugin-only model settings in the selected runtime root's
`config/plugin_models.json`. This configuration is independent of Main/Agent
model slots and does not trigger `/api/config/core_api` session reloads.

Configuration, binding management, model adapters, authenticated plugin SDK
access, execution/accounting policies and the Plugin API configuration UI form
one independent plugin-model workflow.

## User workflow

Open the page **Plugin API** from **Developer center > Model slots** in the
NekoPower window (`/model-api`), or from the API settings page. Create a named slot, choose its protocol, enter
the provider's API prefix, model and key, then select the model capabilities.
Save the slot before testing it. A connection test makes a short model request;
ordinary save operations only change configuration.

In the **Models** section of a plugin's page, its manifest-declared model usages
appear as binding controls. Select a compatible saved slot for each required usage and optionally
bind additional usages. Several plugins or usages can share a slot. The slot
page lists those bindings in reverse and prevents deleting a slot still in use.
Use **Unbind** beside a listed consumer to remove a binding, including one left
behind after uninstalling a plugin or removing a usage from its manifest.
Plugins without declarations retain their existing management workflow.

Changing a slot or binding applies to subsequent calls. Active calls retain
their resolved configuration snapshot. Plugin-model settings do not close a
Main conversation, reload its roles, or change Agent inference configuration.

The same page exposes recent request statuses and token usage. Its totals cover
retained local history and distinguish reported, partial and unknown usage;
they are not a complete provider billing report. For a runnable developer
example, see [text, image and streaming calls](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/examples/model_api_example/README.md).

## Manifest declarations

```toml
[plugin.models.analysis]
label = "Content analysis"
required = true
capabilities = ["image_input"]
```

Usage IDs are stable, lowercase identifiers, up to 64 characters. Supported
capability declarations are `text`, `image_input`, `tool_calling`, and `streaming`.
Omitted capabilities default to `text`; omitted `required` defaults to true.
Declarations come from the installed manifest, not plugin runtime overrides.
Existing plugins without declarations continue to work.
`neko-plugin check` validates `[plugin.models.*]` with the same schema the
server reads declarations with and reports a mismatch as an error.

## Storage and management API

The version-1 document contains `slots` keyed by host-generated stable IDs,
`bindings` keyed by plugin ID, then usage ID, and a `seed_version` recording
which default-slot seeding generation has been applied. Each binding points to one slot ID.
A slot contains `name`, `source`, `protocol` (`openai_chat` or `anthropic_messages`),
`base_url`, `model`, `api_key`, `capabilities`, `defaults`, `timeout_seconds`, and
an optional `fallback_slot_id`. Defaults hold only `max_output_tokens`
(1–1,000,000, matching the request limit). There is no default temperature: plugin
model requests carry none (`scripts/check_no_temperature.py`).
A `temperature` in a saved document or a save request from an older plugin
manager is dropped with a warning instead of failing validation, and the next
save removes it from the document. These fields
configure subsequent execution; saving does not make a model request or prove
provider capabilities.

### Host-follow slots

`source` is `manual` (the default, preserving existing documents) or
`host_follow`. A host-follow slot sets `host_api` to a main-app model tier
and stores no `base_url`, `model` or `api_key`; those belong to the main app's
`core_config.json`. The followable tiers are the table `HOST_API_MODEL_TYPES`
in `plugin/server/domain/model_config.py`. Plugins and task agents are one
thing in the main app, so plugins draw only on the familiar tiers: today
`agent_advanced` (the advanced familiar model, which is the general familiar
model unless the user configures it separately), `agent` (the general
familiar model that task agents, keyboard-and-mouse control and the browser
use) and `agent_small` (the small familiar model, which is the main app's
recognition (small) model unless the user configures it separately). A further tier is one more
row there plus the `HostApi` literal, and on the panel side the
`HostApiSource` type (`frontend/plugin-manager/src/types/model-api.ts`), the
option in `ModelApi.vue` and the `hostApi` / `hostHint` strings in all eight
languages (`frontend/plugin-manager/src/i18n/model-api/<locale>.ts`). The chat, memory and voice tiers stay the main app's
own and are not followable. Each value is the `model_type` passed to
`get_model_api_config`. At
call time the gateway resolves the slot through `get_model_api_config` and
materializes an executable snapshot, so main-app provider, key and custom-API
changes apply to the next request without notification hooks. Anthropic
providers resolve to the `anthropic_messages` protocol automatically.

A host-follow OpenAI-protocol request is shaped the way the main app sends
the same task agent model (`adapt_host_follow_request` in
`plugin/server/infrastructure/host_model_slots.py`, mirroring
`nekopower/dsh/forward.py:prepare_request`): the output budget moves to the
field the endpoint honours (`config.providers.get_token_limit_field`, e.g.
`max_tokens` for DeepSeek and GLM, value unchanged); the task agent
`extra_body` (`get_agent_extra_body` + `rewrite_router_reasoning`, e.g.
thinking off) is merged in without overriding any field the request already
carries, and its tool fields (`tools`, `tool_choice`, ...; e.g. step-2-mini's
built-in web_search) are never injected, so tool use stays the plugin's
decision and the `tool_calling` capability check holds; and provider cache headers from `get_cache_kwargs` are added. The
stream_options retry re-derives the same request. Manual slots and the
Messages protocol are sent unadapted.

An unconfigured main-app tier returns `host_api_not_configured` (409); a
followed tier whose address is not HTTP(S) returns `host_api_unsupported`
(409) rather than silently substituting another tier. A temperature in the
followed tier's provider settings is never merged into the request. Slot views include a read-only `host_status` summary (configured
flag, resolved model, protocol, free-tier flag, or an error code with an
actionable message) that never contains credentials. Connection tests resolve
host-follow slots the same way.

A host-follow fallback slot stays unresolved until a fallback actually runs,
so an unusable backup (for example an unconfigured tier) cannot reject a healthy
primary. Fallback resolution errors are final and never cascade further.

When an attempt resolves to the built-in free credentials (`free-access`), it
consumes one unit of the shared free daily quota with source
`plugin:<plugin_id>:<usage_id>` immediately before each upstream send —
primary attempts, host-follow fallback attempts, internal stream re-sends and
connection-test probes alike, each judged on the exact credential snapshot it
will send, whatever the slot's source (a manual slot holding a copied free
key is metered too). The reservation runs only after the request passed validation, so a
locally rejected request (HTTP 400, no upstream send) consumes nothing. Exhaustion
returns `agent_quota_exceeded` (429); because the attempt was rejected before
any content reached the plugin, a configured fallback slot (for example the
user's paid manual slot) still serves the call. This metering is independent
of which Agent model the main app uses: a paid Agent model does not exempt
free-tier plugin calls. Any other key, whether in a manual slot or a paid
main-app API, is never metered.

After a committed install, `notify_install_committed` binds still-unbound
declared usages to the shared host-follow familiar slot (reused across
plugins) on a background thread, never on the event
loop. Only usages the user has never bound or unbound are auto-bound: a
recorded binding version marks prior user intent, so an explicit unbind
survives updates and reinstalls. Existing bindings are never overwritten;
usages the shared slot cannot serve stay unbound for explicit user choice.
Auto-bind failures only log a warning and never fail the install. Note that a
freshly installed plugin can therefore call the main app's familiar model —
including a paid user key, which is not metered — without further setup;
unbinding a usage in the manager opts it out permanently.

One default host-follow slot — "Familiar model" (`agent`, `text` +
`streaming` + `tool_calling` + `image_input`) — is seeded so the panel is
usable without
manual setup. Seeding runs best-effort at plugin-server startup and lazily on
the first slot list or install commit, under the store's write transaction;
during a read-only maintenance window the list still serves the existing
document and seeding retries later. Seed IDs are deterministic and the
document records a `seed_version`, so seeding happens exactly once: a deleted
default is never resurrected — including by a later install's auto-bind — and
a tier the user already covers with their own host-follow slot is not
duplicated.

### In-process resolution

Callers outside the plugin server (the NekoPower host in the agent process)
use `plugin/server/infrastructure/model_slot_resolver.py`: it reads the same
`plugin_models.json` and resolves host-follow slots with the gateway's code,
so it works whether or not the plugin server runs, and it never writes.
`list_model_slots()` returns every slot without endpoint or credential (name,
source, followed tier, capabilities, and what it resolves to right now or an
`error_code`). `resolve_model_slot(slot_id, require=...)` returns endpoint,
model, protocol, capabilities, required client headers, whether the credential
is the built-in free one, and the credential (kept out of `repr`). Failures
raise `ModelSlotUnavailable` with `slot_not_found`, `model_config_unreadable`,
`host_api_not_configured`, `host_api_unsupported` or `capability_missing`.
Both read files synchronously; async callers use a worker thread.

NekoPower's per-preset model settings (`role_models.json`, #3991) use this
resolver: a preset can point at a slot only if the slot declares
`tool_calling` (`nekopower/host/role_models.py`). When the slot cannot be
resolved, the session uses the preset's default for that start. Only
`slot_not_found`, `capability_missing` and `slot_changed` settle the session on
that default; other failures keep the stored setting to try again next start.

All endpoints are served by the plugin HTTP app under `/api/model-config` and
use its existing management access policy.

| Method | Path | Purpose |
| --- | --- | --- |
| GET / POST | `/slots` | List / create slots |
| GET / PATCH / DELETE | `/slots/{slot_id}` | Read / edit / delete a slot |
| POST | `/slots/{slot_id}/test` | Test the saved slot with a short text request |
| GET | `/plugins/{plugin_id}/bindings` | Declarations, bindings and readiness |
| PUT | `/plugins/{plugin_id}/bindings/{usage_id}` | Bind with `{"slot_id":"...", "expected_version":0}` |
| DELETE | `/plugins/{plugin_id}/bindings/{usage_id}` | Remove with `?expected_version=0` |

Slot responses include `id` and `bound_by` (plugin/usage references). Nonempty
keys are replaced with `__NEKO_SECRET_MASKED__`; `api_key_preview` contains only
the first six and last four characters separated by `......`. Keys of ten or
fewer characters are fully masked; if the preview would equal the entire key,
it is fully masked as well. The UI displays this preview, and copying returns
masked text only. A PATCH with an omitted `api_key` preserves the stored value. A supplied
`api_key` is a literal replacement (including mask-like strings); an explicit
empty string clears it. Response previews and sentinels are display-only and
must not be echoed in updates. The UI tracks edits separately from the preview.
Changing the endpoint or protocol of a credentialed slot requires an explicit
key update, including an empty string for an unauthenticated endpoint. URLs
cannot contain credentials, a query, or a fragment.

Binding reads include a per-usage `version`; slot `bound_by` entries include the
same version. PUT requires `expected_version` in its JSON body, and DELETE
requires an `expected_version` query parameter. Both check and advance that
version within the storage write transaction. Stale writes return
`MODEL_BINDING_CONFLICT` (409); the UI reloads the current state without retrying
the old action automatically. Versions start at zero for existing configurations
and are persisted in `binding_versions`, including after an unbind (even an
already-empty unbind), so delayed requests cannot resurrect removed bindings.

Bindings must reference declared usages and meet their capabilities. Renaming
a slot preserves its ID and bindings. Removing a used slot returns 409 until
bindings and fallback references are removed. Cleanup of stale bindings is
allowed after uninstall or manifest changes; disabling a plugin does not erase
its bindings. Readiness describes configuration, not network availability, and
does not change plugin startup behavior.

Writes use the existing storage-maintenance transaction and atomic JSON writer.
Malformed or unsupported stored documents are reported without overwriting
them. Whole-root migrations carry the file; legacy imports keep an existing
target file intact instead of merging credentials and endpoints. These local
credentials are not added to character cloud-save exports.

### Saved-slot connection tests

`POST /api/model-config/slots/{slot_id}/test` uses the same management access
dependency as the settings routes. It reads only the saved slot; request-body
fields cannot override its endpoint, model or credential. The request contains
`Reply with OK.` and `max_completion_tokens: 16` (mapped to Anthropic's
`max_tokens`). Its total timeout is the shorter of the slot timeout and 15
seconds, and fallback is disabled so another
model cannot disguise this slot's failure. This tests text connectivity, not
every selected capability or exact wording of the returned text.

Tests use the application model executor, sharing admission limits, cancellation,
safe errors and token accounting with plugin requests. Browser disconnects
cancel the probe and release upstream resources. Successful responses contain
`slot_id`, `status: "success"`, `duration_ms`, `usage_status`, and normalized
`usage` (or `null` if unavailable); provider response text is not returned.
Failures use the management API's safe `detail.code`/`detail.message` format.

Local history identifies these explicit user actions as
`plugin_id: "@host:model_probe"`, `usage_id: "connection_test"`. The reserved
identity cannot match a valid installed plugin ID and requires no plugin
registry entry or binding. Tests are included in slot usage and ordinary token
totals, while remaining distinguishable from actual plugin calls.

## Internal Chat Completions execution

`ModelGatewayService` accepts an already-resolved `ModelSlot` and an OpenAI-shaped
request. The authenticated route resolves the plugin's declared usage and
binding before calling it; supplying an arbitrary slot is not a plugin API.

- `await service.complete(slot, request)` returns a Chat Completion dictionary.
- `service.stream(slot, request)` yields SSE bytes for `stream=true`, ending with
  one `[DONE]` only when the upstream protocol finishes successfully. A consumer
  that stops early must close the iterator. Cancellation releases HTTP resources.
- Request `model` is the usage alias; only the outgoing request contains the
  configured real model. Responses and chunks use the requested alias.

Both backends support text, ordered user image parts (HTTP(S) or base64 data
URLs), ordinary function tools, complete tool-result histories, and streaming.
The service does not execute tools or add Main's role prompts, history or tools.
Standard empty fields from OpenAI SDK assistant messages can be replayed in a
subsequent tool round. Images are not downloaded, resized or converted to text.

The accepted request fields are `model`, `messages`, `stream`, `stream_options`
(`include_usage`), `tools`, `tool_choice`, `parallel_tool_calls`, `max_tokens`,
`max_completion_tokens`, `temperature`, `top_p`, `stop`, `n` (only 1), and
`response_format`. A `temperature` is accepted whatever its value so plugins
written for the earlier gateway keep working, then dropped before the request
is sent; the gateway logs a warning once per plugin usage per process, and the
provider default applies. Explicit request values override slot defaults. An omitted
output budget defaults to 1024 tokens. Unknown fields, unsupported modalities,
unmatched tool results and missing declared slot capabilities are rejected.

The final message may be an assistant message with `"prefix": true` and
nonempty text content, for chat prefix completion (DeepSeek's form: the model
continues that text instead of answering it). The mark is accepted nowhere
else, never added by the gateway, and forwarded as sent on the OpenAI backend;
providers that do not support it may reject the request, and the plugin
decides what to do then. The Anthropic backend sends a final assistant message
as its native prefill and drops the mark; Anthropic rejects a prefill that
ends in whitespace.

The OpenAI adapter forwards the supported Chat Completions request and preserves
response/chunk extensions without claiming that they work across providers.
The Anthropic adapter converts to native Messages and maps text, tool calls,
finish reasons and usage back. Anthropic-specific reasoning and citations are
not exposed. Message names, non-auto image detail, strict function schemas,
and non-text `response_format` have no supported mapping and
are explicitly rejected for that backend. OpenAI JSON output is passed through
only when the selected upstream model supports it.

OpenAI `base_url` is the API prefix (typically ending in `/v1`). Anthropic bases
may include or omit the final `/v1`. Credentials are placed only in the relevant
upstream authentication header; redirects are never followed. Vendor error
bodies are replaced with safe OpenAI-shaped errors.

Each low-level attempt owns and closes its HTTP client without SDK retries.
The HTTP route wraps attempts in the execution policy described below. Upstream
streaming usage is requested for OpenAI, but forwarded to the caller only when
`include_usage=true`; internal observation is independent of that presentation.
If an OpenAI-compatible endpoint rejects the injected `stream_options` with a
4xx before any stream data and the plugin did not request usage itself, the
stream is retried once without it and that endpoint skips the option for the
rest of the process; usage for those streams is recorded as unknown. A final
usage-only chunk marks usage as reported even if the caller closes before `[DONE]`.
Requests and responses are bounded to 16 MiB and SSE events to 1 MiB, including
unterminated lines. These are transport limits, not token-budget estimates.

## Plugin SDK and instance access

Inside an async plugin handler, use the public context without importing host
configuration or `utils`:

```python
client = await self.ctx.models.get_client()
response = await client.chat.completions.create(
    model="analysis",  # manifest usage ID, not a slot ID or provider model name
    messages=[{"role": "user", "content": "Analyze this text"}],
)
text = response.choices[0].message.content
```

This is an official `AsyncOpenAI` client pointing to the plugin HTTP service's
`/api/models/v1` base. The sole execution route is `POST /chat/completions`.
Other OpenAI SDK endpoints are not implemented. Streaming uses the same method
with `stream=True`; close its stream context if stopping consumption early:

```python
stream = await client.chat.completions.create(
    model="analysis",
    messages=[{"role": "user", "content": "Analyze this text"}],
    stream=True,
)
async with stream:
    async for chunk in stream:
        # Consume content/tool-call deltas in the plugin's own business logic.
        pass
```

The host passes a fresh instance token through process startup arguments. It is
not a supplier key and is never stored in plugin config or environment variables.
The gateway uses it to identify the plugin, then checks its current manifest,
binding and slot capabilities. A restart replaces the prior token. Failed
startup, stop, freeze and process death invalidate access and cancel associated
requests without touching a newer instance's token. This follows the existing
local plugin trust model; it is not a filesystem sandbox for Python plugins.

Get the client inside the current handler's event loop. The SDK reuses it only
within that loop, disables automatic retries and environment HTTP proxies, and
uses a 360-second transport timeout. Host lifecycle wrappers close clients before
temporary or command loops exit. Final context closure prevents new clients.
The plugin HTTP service owns supplier requests; its existing separate event loop
is used in embedded mode. Main sessions and Agent inference loops are not used.

Authentication failures return OpenAI-shaped 401 errors. Undeclared/unbound
usages return 403, and incompatible bindings return 409. Supplier/validation
failures before the first stream event retain their HTTP error status; failures
after headers produce an SDK-readable SSE error without a success terminator.
Disconnect and revocation release upstream resources, including during stream
prefetch and response handoff. Supplier errors never echo raw error bodies.

## Deadline, concurrency and fallback

After authentication, body parsing and binding resolution, one monotonic
deadline is established from the primary slot's `timeout_seconds`. Queueing,
request preparation, provider I/O, generation, backpressure and fallback share
that budget. When a fallback slot is configured, the primary attempt may use at
most two thirds of the budget, measured from request start; for streams that
limit applies only until the primary produces its first non-empty chunk.
Exceeding it is reported as `upstream_timeout`, so a stalled primary still
leaves time for the fallback. Without a fallback the primary keeps the whole
budget. HTTP response sends use the same deadline, so a connected client
that stops reading cannot hold a send indefinitely. Only a final error frame
gets a bounded 100 ms flush window beyond that deadline; model work, fallback
and ordinary content sends never use it. Upstream resource cleanup remains
protected finalization work. Local accounting is queued separately and never
delays response delivery or cancellation. If
an error cannot be flushed in time, the SDK sees a closed response stream rather
than a success terminator.

The default executor admits four active requests and sixteen waiting requests.
Overflow returns `model_gateway_busy` (429); a deadline expiring in the queue
returns `gateway_timeout` (504) without starting an upstream attempt. The limiter
belongs to the plugin HTTP application's loop, not Main or Agent inference.

Streaming uses one producer task and a one-item queue. The task owns its timeout
and provider iterator across route prefetch and ASGI response tasks. It reports
completion/errors independently of queue capacity, and emits `[DONE]` after
successful upstream completion, cleanup and accounting enqueue. It does not wait
for accounting to reach disk. Consumer cancellation and service shutdown
cancel that producer and await its cleanup.

A request can try its configured fallback slot once, only for connection,
upstream timeout, rate-limit or server failures. It never retries the primary
automatically. Authentication, invalid input, redirects and malformed responses
do not trigger fallback. Both slot configurations are captured together. The
fallback must cover the primary capabilities and must pass protocol/request
validation again. No fallback occurs after the first chunk has been yielded to
the HTTP response path; unobserved primary chunks are discarded before switching.

## Local usage history

`GET /api/model-config/usage` returns recent request records and a summary. It
accepts optional `plugin_id`, `slot_id`, and `limit` (1–1000, default 100). The
summary covers the entire retained matching window, not just the displayed
page. It explicitly reports `window: "recent_retained"`; it is not an unlimited
per-plugin billing history.

`config/plugin_model_usage.json` retains at most 1000 logical requests. Each has
one server-generated request ID and up to four attempt IDs (primary and one
fallback, each with at most one stream-options compatibility retry), with plugin/usage/
slot identity, configured protocol/model, timestamps, duration, execution status
and safe error codes. Attempt counts distinguish actual send attempts from
validation and queue failures. Bodies, URLs, headers, keys, instance tokens and
arbitrary provider fields are never included. Execution success is not an
acknowledgement that the plugin consumed every response byte.

Usage has three states:

- `reported`: a complete nonstreaming usage report or a completed stream.
- `partial`: the last valid cumulative snapshot from an incomplete stream.
- `unknown`: no usable counters were received; values remain absent, not zero.

Snapshots replace previous snapshots rather than being summed per chunk. The
local summary adds known counters and separately reports completeness counts.
Only `reported` usage from started upstream attempts is sent to the existing
`TokenTracker`, under generic `plugin_model` / `plugin_gateway` labels. Request,
plugin and slot identifiers remain local. Failed attempts with complete usage
are counted too. Bounded request-ID deduplication prevents repeated finalizers
from incrementing totals again.

A rejected request and its compatibility retry have separate attempt records.
Reported counters from the rejected request are retained on that failed attempt;
the retry starts with unknown usage and only records its own provider counters.
The retry shares the original deadline and does not add another fallback.

The OpenAI SDK statistics hook bypasses only the configured local gateway
origin (scheme, hostname and effective port) and `/api/models/v1` path. Other
loopback services retain ordinary tracking. This also handles forked plugin
processes inheriting Agent's hook; ordinary Main/Agent and external provider
requests keep their existing tracking.
A standalone gateway starts a periodic tracker saver only if none is active and
stops only the task it owns. Usage persistence failure is logged without changing
the model result; corrupted history is preserved instead of overwritten.

Each executor owns one background accounting writer and a queue of at most 256
pending records, plus the current write. Completed model calls enqueue once;
there is no accounting retry that could double-count them. Recent usage is
eventually visible, so an immediate read may precede persistence. If the queue
fills, further records are dropped with a warning and a shutdown drop count;
model requests still complete normally.

Shutdown first closes model requests so their final records can be queued, then
allows up to two seconds in total for the accounting writer and recorder to
finish. Pending records left at that deadline are reported as unconfirmed and
no longer awaited. An interrupted response or stopped plugin does not wait for
that shutdown drain. An abrupt process exit can lose records still in memory.

The serial writer performs file writes in a daemon thread with inherited
storage-transaction context. This prevents a blocked accounting write from
holding up the event loop's default-executor shutdown. Python cannot interrupt
an OS filesystem operation already in progress: that write may finish later,
and any storage lock it owns remains held until it returns. General Main/Agent
TokenTracker periodic-save and exit behavior is unchanged by this policy.


An uncertain binding write (network failure or HTTP 5xx) is confirmed with
`POST /plugins/{plugin_id}/bindings/{usage_id}/confirm` and
`{"expected_version": N}` before the UI reads configuration again. Within the
write transaction, confirmation advances version N without changing the
binding, or retains a newer version if another write already committed. Thus
the original write can no longer commit after confirmation. This applies to
both PUT and DELETE; it is not a retry of the user's mutation.
If confirmation fails, the UI hides potentially stale binding data and displays
a localized unconfirmed-result message. Refresh retries confirmation before
reading state. Pending confirmations survive navigation and page reload in
session storage when available (otherwise in memory); no credentials are stored.

Pending confirmation versions only increase: a late failure from an older
request cannot replace a newer pending version, and an in-flight confirmation
must fence the latest pending version before it is removed. Confirmation returns
the current binding; when it matches the requested target (including unbound),
the client returns success rather than rethrowing the lost-response error.
If a subsequent refresh confirms an initially unknown result, the UI removes
the unknown warning and reports failure only if the requested target differs.
