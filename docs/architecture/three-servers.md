# Three-Server Design

The standalone development commands are `uv run python -m app.main_server`, `uv run python -m app.memory_server`, and `uv run python -m app.agent_server`. Each command executes the package's `__main__.py`; the FastAPI application and implementation stay in the package.

## Choosing a transport

The launcher normally merges the services in packaged builds (`NEKO_MERGED=1`) and runs them separately from source (`NEKO_MERGED=0`). Reusing existing services can require separate processes. In that mode, internal requests use loopback HTTP and Agent events use ZeroMQ.

**Merged mode defaults to direct delivery** once all three services pass their health checks. Delivery requires a matching process, owner event loop and launcher generation. The diagram shows examples on that loop.

```text
Main  → Memory   ASGI    /cache, /settle, /new_dialog/{lanlan_name}
Main  → Agent    ASGI    /nekopower/dispatch, /nekopower/query
Agent → Main     ASGI    /internal/agent/side_answer
Main  ↔ Agent    Events  session broadcasts, turn checks, ACKs and reports
```

For ordinary HTTP requests to a registered `127.0.0.1` service port, the internal async client keeps its signing hooks and calls the destination ASGI app with its usual middleware and routes. Once the app accepts a request, a timeout cannot trigger a second send over HTTP. Streaming requests, `/health`, `/shutdown` and services outside this launcher binding (including the plugin listener on `:48916`) keep their network paths.

Set these overrides before starting the launcher.

| Override | Effect |
|---|---|
| `NEKO_AGENT_EVENT_TRANSPORT=zmq` | Route Main ↔ Agent events through ZeroMQ. |
| `NEKO_INTERNAL_HTTP_TRANSPORT=http` | Use HTTP for all managed internal requests, including Memory. |
| `NEKO_MEMORY_TRANSPORT=http` | Disable direct delivery for Memory requests only. |

For each transport setting, unset, empty, `auto` and `inprocess` allow direct delivery when eligible. Other values select the network for that setting. The global HTTP override takes precedence over the Memory setting.

See [large-message latency and Memory workload measurements](/benchmarks/merged-service-transport-2026-12-19) for the workload, sample sizes and limitations.

## Main Server (`app/main_server/`, port 48911)

`app/main_server/__main__.py` configures Uvicorn and serves the FastAPI `app` assembled by `app/main_server/__init__.py` and `web_app.py`. `character_runtime.py` owns the per-character runtime slots.

### Startup ownership

The Main Server:

1. resolves the storage startup state and initializes `ConfigManager`;
2. optionally imports cloud-save state and asks the Memory Server to reload when an import changed runtime data;
3. loads character data and creates or preserves each character's `LLMSessionManager`, WebSocket lock, queue, and sync connector task;
4. initializes Steam/Workshop integrations and dynamic static mounts;
5. starts the Main-side Agent event bridge, background warmups, game cleanup, and token tracking;
6. exposes the assembled routers and WebSocket endpoint on `127.0.0.1:48911`.

If storage selection is blocked, the server can remain in a limited mode until the browser releases the startup barrier. Startup is therefore not just a fixed sequence of imports.

### What it owns

- browser pages and mounted frontend/model/Workshop assets;
- REST routers and `/ws/{lanlan_name}` browser sessions;
- one `LLMSessionManager` per character role;
- explicit text (`OmniOfflineClient`) or audio (`OmniRealtimeClient`) model sessions;
- external TTS worker threads and frontend 48 kHz PCM delivery;
- HTTP clients for Memory/Agent control plus the Main-owned ZeroMQ sockets;
- the per-character cross-server stream used by memory persistence, turn checks, and optional bullet forwarding.

Native realtime audio arrives at 24 kHz on the relevant provider path and is resampled by the session manager to 48 kHz. External TTS workers already return the application's output PCM contract.

## Memory Server (`app/memory_server/`, port 48912)

The memory server owns per-character persistent memory. Live working context stays in the main server's LLM session; the memory server receives completed turns, maintains durable views, renders startup context, and answers explicit recall requests.

### Durable data and derived indexes

| Data | Purpose | Backend |
|---|---|---|
| Recent history | Sliding conversation window plus an LLM-compressed memo | Per-character `recent.json` |
| Time-indexed original | Chronological source conversation history | SQLite `time_indexed_original` table |
| Facts | Extracted statements with source and processing metadata | `facts.json` plus flat `facts_archive.json` |
| Reflections | Evidence-scored observations with pending, confirmed, promoted/merged, denied, and archived states | `reflections.json` plus archive shards |
| Persona | Durable character/user profile rendered into new-dialog context | `persona.json` plus archive shards |
| Retrieval indexes | BM25 and optional local-ONNX vectors over recall candidates | Derived caches; not the source of truth |

The legacy SQLite `time_indexed_compressed` table is retained for compatibility but receives no new writes. Recent summaries stay in `recent.json`; durable abstractions now live in facts, reflections, and persona.

### Key operations

- **Ingest and settle** completed turns, preserving the timestamped original history
- **Compress** the recent sliding window without replacing the chronological source record
- **Extract and refine** facts, detect evidence, synthesize reflections, and promote or merge stable observations into persona
- **Render** persona, usable reflections, and recent context for `/new_dialog`
- **Recall on demand** through time-only lookup or hybrid BM25/optional-vector retrieval with Reciprocal Rank Fusion (RRF); this latency-sensitive tool path does not add an LLM rerank
- **Recover and audit** mutations with cursors, an outbox, an event log, reconciliation, decay, and archive sweeps
- **Review recent history** through `/memory_browser`; that UI does not directly edit facts, reflections, or persona

`app/memory_server/__main__.py` is the standalone Uvicorn entry. The package can also be imported and mounted by the launcher. A storage startup barrier can keep mutation-heavy runtime work limited until the Main Server confirms the active storage root.

See [Memory System](/architecture/memory-system) for the complete lifecycle and automatic-versus-on-demand context boundary.

## Agent Server (`app/agent_server/`, ports 48915 and 48916)

`app/agent_server/__main__.py` starts the package's Tool Server FastAPI app on `127.0.0.1:48915`. The implementation is split across `api_runtime.py`, `api_routes.py`, `capabilities.py`, `results.py`, `plugin_host.py`, `nekopower_mount.py`, and `nekopower_builtins.py`. The NekoPower host that keeps and carries out tasks lives in `nekopower/host/`.

During Agent startup, the process initializes capability state (from local conditions only; the agent model is not sent any request) and the Agent-side event bridge, and registers the NekoPower host. Registering builds nothing: the host's ledger, the agent runtime, and the capability gateway are created on first use. `plugin_host.py` starts the embedded user-plugin FastAPI listener on `127.0.0.1:48916` in an isolated thread. User-plugin execution remains gated by its feature flag and plugin lifecycle even though the listener is part of the same process.

### HTTP ownership

- **`:48915` Tool Server** — Agent flags/capabilities, the internal dispatch, query and ask_session routes behind the main dialogue's task tools, task inspection, cancellation, health, and the deferred-completion callback.
- **`:48916` embedded user-plugin service** — installed plugin discovery, run lifecycle, market bridge targets, and deferred plugin completion support.

The Main Server proxies the public `/api/agent/*` surface to these internal services. Browser code should treat the Main Server response as authoritative rather than calling process-local objects.

### ZeroMQ ownership

Separate processes use the ZeroMQ connections below. Set `NEKO_AGENT_EVENT_TRANSPORT=zmq` to use the same connections in merged mode. The Agent connects the corresponding SUB/PULL/PUSH sockets. Background threads receive messages on synchronous sockets.

| Default address | Pattern | Bind owner | Direction | Purpose |
|---|---|---|---|---|
| `tcp://127.0.0.1:48961` | PUB / SUB | Main | Main → Agent | Session and lifecycle events |
| `tcp://127.0.0.1:48963` | PUSH / PULL | Main | Main → Agent | Reliable `turn_check_request` queue |
| `tcp://127.0.0.1:48962` | PUSH / PULL | Main (`PULL`) | Agent → Main | ACKs, status, task updates, and reports |

In direct mode Main sends a session broadcast once to the local Agent and once to external subscribers via PUB on `:48961`. The local Agent does not subscribe to that socket. Main leaves `:48963` unbound and keeps PULL on `:48962` for plugin messages. Neither delivery path retries a failed broadcast on the other path.

Both modes preserve the event snapshot, turn-check ACKs and retries. The destination service waits for admitted local work during shutdown. Agent reports remain in the host's outbox until the bridge accepts them. There is no HTTP fallback for events.

### Task execution path

1. The main dialogue model calls its `dispatch_task` tool. `main_logic/core/tool_calling.py` posts the sentence to `/nekopower/dispatch` on the Tool Server and returns the receipt to the model.
2. The task brain (`nekopower/host/task_brain.py`) files a commission in its ledger. The first round is local and answered within about a second; the second round runs in the background.
3. The decision model selects a plugin entry and calls it directly through the plugin service's `/runs` protocol. When no entry fits or the task needs several steps, the commission goes to a task agent (shown to the user as a familiar).
4. A task agent runs in the agent runtime (`nekopower/runtime/`) and reaches plugin entries, MCP tools, keyboard-and-mouse, and the browser through the capability gateway.
5. Every status change is sent as `task_update`. Results, questions, and corrections are written to the outbox and sent through the Agent bridge. The Main bridge updates the browser and queues model-visible reports on the matching `LLMSessionManager`.
6. When a turn the user started ends without a tool call that acts, `main_logic/cross_server.py` sends a `turn_check_request` to the Agent bridge. The Main bridge waits for an ACK and retries once on timeout.

Stopping writes `cancelled` to the ledger before the plugin run is cancelled or the task agent's session is closed, so late output cannot overwrite a stopped commission. A deferred plugin result keeps its commission `working` until the completion endpoint is called or the timeout fails it.

See [Agent System](/architecture/agent-system) for dispatch, the turn check, flags, and delivery semantics.
