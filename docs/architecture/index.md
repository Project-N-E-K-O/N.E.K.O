# Architecture Overview

## The cognitive architecture {#cognition}

A Live model carries the conversation happening now. A relationship lasts longer. N.E.K.O. brings conversation, judgment, identity and action together in one character so she can stay with you while other work continues.

![Brainstem connects Talker, Thinker, Worker and Persona around Yui, coordinating when she listens, speaks and acts.](/cognition.svg)

| Role | Responsibility | Where it lives |
|---|---|---|
| **Talker** | Listen, handle interruptions and answer in the character’s voice. | Main conversation and expression layer |
| **Thinker** | Weigh relevant facts and offer advice while it is still useful. | Independent reasoning and session branches |
| **Persona** | Keep the character’s identity, preferences and memories. Recall what matters now. | Character profile, memory service and activity history |
| **Worker** | Run tools, plugins or a familiar. Track the task and its actual outcome. | Timers, task host and plugins |

**Brainstem** · The outer network represents local control shared by all four roles. It coordinates attention, input ownership, interruptions, expiry and resource budgets. It can respond to a change of plan even while a model is still thinking.

### Why this fits Live models

- **Keep listening.** A task can progress in its own session. The first voice reply does not have to wait for an independent reasoning call.
- **Keep context focused.** A role session can use `fork` to start a branch. The branch can `publish` a compact result. The conversation can `read` it after checking the role, revision and expiry. Detailed work stays in the branch.
- **Respect the moment.** Interrupting speech, cancelling a task and retiring stale advice have different effects. A finished task still needs a suitable opportunity to speak.

These four roles describe work shared by code and models. The implementation uses three Python services. Live refers to real-time voice and vision models as a category. Interruption, tool use and context updates vary by provider.

::: tip Source preview
The role runtime is on by default. Set `NEKO_ROLE_RUNTIME=0` and restart to turn it off. Independent reasoning needs an explicit `NEKO_ROLE_RUNTIME=1`, `NEKO_DELIBERATION=1` and a configured decision source. Model calls may cost extra. [Setup and rollback](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/role-runtime-preview.zh-CN.md) · [Independent reasoning](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/role-deliberation.zh-CN.md) (Chinese)
:::

[About N.E.K.O.](/about)

## Service deployment

Project N.E.K.O. has three Python services. Main owns the UI and live sessions, Memory owns durable memory, and Agent records and carries out the character's tasks. The launcher can run them together or in separate processes.

::: details Show the service and module diagram
![Architecture](/framework.svg)
:::

## Principal services

| Service | Default port | Standalone entry | Role |
|---|---:|---|---|
| **Main Server** | 48911 | `app/main_server/__main__.py` | Web UI/static assets, REST API, browser WebSocket, per-character sessions, external TTS |
| **Memory Server** | 48912 | `app/memory_server/__main__.py` | Conversation ingest, recent context, facts/reflections/persona, startup rendering, and recall |
| **Agent Server / Tool Server** | 48915 | `app/agent_server/__main__.py` | Capability state, the NekoPower host (task ledger, dispatch, task agents), cancellation, and task reports |

Each service's FastAPI application and implementation live in the matching package. In particular, the Agent implementation is `app/agent_server/`.

The Agent process also hosts an embedded user-plugin FastAPI service on `127.0.0.1:48916` in an isolated thread. It is a second HTTP listener, not a fourth principal process.

## Communication map

This map shows separate processes. The [merged launcher](/architecture/three-servers) normally delivers managed internal requests and Agent events on the shared event loop.

```text
Browser
  │ HTTP + WebSocket
  ▼
Main Server :48911
  ├── HTTP ───────────────> Memory Server :48912
  ├── HTTP control ───────> Agent Tool Server :48915
  ├── HTTP proxy/calls ───> Embedded User-Plugin :48916
  └── ZeroMQ bridge
       PUB  :48961 ───────> Agent SUB       session/lifecycle events
       PUSH :48963 ───────> Agent PULL      reliable turn-check requests
       PULL :48962 <─────── Agent PUSH      ACKs, task updates, reports
```

In separate processes Main binds the three ZeroMQ sockets and Agent connects to them. In merged mode with direct event delivery, Main keeps PUB and the plugin PULL socket. Agent reports have no HTTP fallback.

## Key runtime patterns

### Per-character ownership

`app/main_server/character_runtime.py` owns one role-state slot per `lanlan_name`: an `LLMSessionManager`, an async WebSocket lock, a sync-message queue, and a cross-server connector asyncio task. Inactive managers can be replaced after their long-lived tasks are shut down; active or starting managers are preserved.

### Explicit session modes and conditional hot swap

Text input uses `OmniOfflineClient`; audio input uses `OmniRealtimeClient`. The manager does not silently fail over between them. Pending-session preparation is triggered by turn/token thresholds, renew state, or queued context, rather than unconditionally on every session start.

### Async, thread, and process boundaries

- FastAPI lifecycle, WebSocket I/O, model callbacks, cross-server connectors, and the Main-side Agent bridge coordination run on asyncio.
- External TTS provider workers run in per-character threads behind request/response queues.
- The Agent ZeroMQ bridge uses background receive threads around synchronous sockets so it works with the Windows Proactor loop.
- The embedded user-plugin HTTP server runs in its own thread but shares the Agent process.
- Memory and Agent own their state in both modes. Callers use service routes and the event bridge.

## Next

- [Three-Server Design](/architecture/three-servers) — service ownership and startup boundaries
- [Data Flow](/architecture/data-flow) — browser input through model output and persistence
- [Session Management](/architecture/session-management) — mode selection and hot-swap lifecycle
- [Memory System](/architecture/memory-system) — persistence, automatic rendering, and on-demand recall
- [Agent System](/architecture/agent-system) — task tools, the NekoPower host, reports, and the turn check
