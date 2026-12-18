# TTS Pipeline

> **Status: current contract.** Describes the external TTS runtime as implemented on `main`; checked against the code on 2026-12-03, including TTS preconnect and HTTP connection reuse (#3985, #3989, #4002).

N.E.K.O. has two speech-output paths: provider-native audio from an `OmniRealtimeClient`, and the project's external TTS runtime. The queue-and-worker pipeline described here is the second path; it is not used for every voice session.

## Path selection

`LLMSessionManager._resolve_session_use_tts()` decides whether to start the external runtime.

| Situation | Speech path |
|---|---|
| Text session | External TTS runtime |
| Voice session with a supported provider-native voice | Realtime provider native audio |
| Voice session with a custom/cloned voice or selected external provider | External TTS runtime |
| Livestream route using the free realtime service | Server-native audio |
| `DISABLE_TTS` | Dummy worker; no synthesized audio |

Voice routing is based on structured voice source/provider/reference data, current model configuration, and stored clone metadata. A voice ID alone is not globally unique across providers.

## External runtime

```text
LLM text delta
    │ normalize/strip text according to provider class
    ▼
thread-safe request Queue
    │ (speech_id, text) / control sentinels
    ▼
provider worker thread
    │ provider protocol + source-rate conversion
    ▼
thread-safe response Queue ──> async response handler
                                  │
                                  ├─ JSON {type: "audio_chunk", speech_id}
                                  └─ following WebSocket binary PCM frame
```

The queues and daemon thread are owned per `LLMSessionManager`. Provider workers share the callable contract `(request_queue, response_queue, api_key, voice_id)` even though their network protocols differ.

There are two broad worker classes:

- `ws_bistream`: streams text fragments and audio over a long-lived WebSocket. Qwen, Step, and CosyVoice are examples. Text fragments bypass CJK whitespace normalization so client-side buffering does not disturb provider cadence.
- `http_sentence`: segments cleaned text into synthesis requests. OpenAI, Gemini, MiniMax, MiMo, Doubao, and similar workers use this pattern.

Markdown markers and bracketed stage directions are stripped from spoken text for both classes.

## Provider dispatch

`main_logic/tts_client.get_tts_worker()` first asks `utils/tts/provider_registry.py` for the first selected special provider in priority order, then falls back to native/core defaults.

Current registered special routes include:

| Priority | Provider | Selection |
|---:|---|---|
| 10 | GPT-SoVITS | Enabled local custom TTS |
| 20 | vLLM-Omni | Explicit endpoint/model selection |
| 30 | MiniMax | Clone metadata |
| 40 | ElevenLabs | Clone or designed voice metadata |
| 50 | CosyVoice | Clone metadata |
| 60 | MiMo | Selected preset or clone metadata |
| 65 | Doubao TTS | Clone metadata |

If no special route wins, core-provider defaults cover Qwen, the free service, Step, CogTTS/GLM, Gemini, OpenAI, and Grok. An unsupported native combination falls back to the dummy worker rather than silently calling an unrelated provider.

Selection and credentials are resolved together. In particular, provider-specific API-key overrides prevent a worker from accidentally inheriting credentials from a different TTS configuration slot.

## Streaming and completion

LLM deltas are tagged with a `speech_id`. If a provider worker is not ready, text is held in `tts_pending_chunks`. The worker emits `__ready__`; the async handler then flushes the pending text in order.

Control items have distinct meanings:

| Item | Meaning |
|---|---|
| `(speech_id, text)` | Synthesize text for the current utterance |
| `(None, None)` | Finish and flush the current utterance; keep the worker alive |
| `("__interrupt__", None)` | Stop the current synthesis and mute late provider callbacks |
| `("__shutdown__", None)` | Exit the worker thread |
| `("__preconnect__", None)` | Open the next speech's socket now; sent only to workers that support it (see below) |

The done marker is deferred until both worker readiness and pending-text flush are satisfied. A speech-ID check prevents an old turn's delayed done marker from terminating a newer turn.

## Preconnect and connection reuse

Text sessions open the TTS connection while the model is still thinking, instead of after the first text arrives (#3985, #3989):

1. `OmniOfflineClient` calls its synchronous `on_response_start` callback in `stream_text` and `prompt_ephemeral` just before the model request is sent. A declined proactive reply does not fire it, and callback errors are ignored.
2. Core binds the callback to `request_tts_preconnect()` in `main_logic/core/tts_runtime.py`. It queues `TTS_PRECONNECT_SENTINEL` (`"__preconnect__"`) only when the worker supports it, `use_tts` is on, the TTS quota is not blocked, and the worker thread is ready and alive.
3. A worker declares support with `supports_preconnect = True` on its callable; core reads it through `worker_supports_preconnect()`, which also unwraps `functools.partial`. Workers that declare it: free, Step, Qwen, Grok, and ElevenLabs. An unaware worker would read the sentinel as a speech ID, so core never broadcasts it.

The shared `SpareSocket` in `main_logic/tts_client/_preconnect.py` opens a spare socket that is not bound to any speech; the next new speech adopts it. An unadopted spare is closed after 15 seconds, at most one connection is open at a time, and a failed or server-closed spare falls back silently to the normal connect path. For Qwen, Grok, and ElevenLabs, a finished previous round's socket is closed in the background before the spare opens. Qwen and ElevenLabs pre-open only the transport (TCP, TLS, WebSocket upgrade); Qwen's `session.update` still waits for the first text. CosyVoice has no preconnect because its SDK manages the connection.

Qwen sockets use a 0.3-second `close_timeout` (`_QWEN_CLOSE_TIMEOUT_SECONDS`, #4002), because DashScope answers a close frame only after about 2 seconds. Speech-path closes run in the background; the next connect still waits for them to finish.

HTTP sentence workers (Gemini, MiniMax, CogTTS/GLM, Doubao, MiMo, and the Qwen token-plan worker) build their clients with `make_tts_http_client()` in `main_logic/tts_client/_http_pool.py`; the OpenAI-compatible worker passes its own httpx client with the same keep-alive and retry. Idle pooled connections are kept for 55 seconds (`DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS`) instead of httpx's default 5, and a replayable request is resent once when a reused connection turns out to be dead before any response headers arrive (#3989).

## Interruption

Interruption is initiated by the session/turn handling path when new user activity preempts current speech; it is not a generic provider `on_interrupt` callback.

`_clear_tts_pipeline()` drains queued audio, sends `__interrupt__` to the live worker and resets the text normalizer. It waits up to the configured deadline for the matching `__interrupt_ack__`. Draining preserves handler wakeups and other acknowledgements. The interrupt must still own the output before clearing late audio or pending text.

The frontend also receives user-activity data containing the interrupted `speech_id`, allowing playback to stop the correct utterance. Worker liveness, not `use_tts`, gates interruption because mirror-speech features can keep an external worker alive even during a native-audio session.

## Audio contract and backpressure

Workers convert provider output to mono, signed 16-bit little-endian PCM at 48,000 Hz before placing it on the response queue. Many providers originate at 24 kHz, but GPT-SoVITS and other configurable services can use different source rates; each worker owns the correct resampler.

The browser receives a JSON `audio_chunk` header followed by raw binary audio. `speech_id` is carried in the header, not inside the PCM frame.

The separate microphone input queue holds up to two seconds of audio and 256 frames. When full, ingress yields once and rechecks the route. If a valid retry still fails, it clears the backlog and aborts the interrupted turn.

## Error recovery

Workers report structured readiness, reconnecting, warning, and error messages through the response queue. The runtime classifies common failures such as rejected credentials, rate limits, quota, policy blocks, and connection failures.

Retryable failures are retried quietly at first; the frontend is notified after repeated failure. Non-retryable codes are reported immediately. A delayed respawn is guarded by the expected session and TTS mode so it cannot resurrect a worker for a session that has already changed.

## Voice creation and preview

Voice management is separate from streaming synthesis:

| Endpoint | Purpose |
|---|---|
| `POST /api/characters/voice_clone` | Multipart clone flow |
| `POST /api/characters/voice_clone_direct` | Direct/provider-specific clone flow |
| `POST /api/characters/voice_design_preview` | ElevenLabs voice-design preview |
| `POST /api/characters/voice_design_create` | Save a designed voice |
| `GET /api/characters/voices` | Effective voice catalog |
| `GET /api/characters/voice_preview` | Provider-aware preview |

The clone endpoint is not DashScope-only. It has explicit, symmetric branches for CosyVoice domestic/international, MiniMax domestic/international, ElevenLabs, MiMo, vLLM-Omni, and Doubao TTS. Some providers return a remote voice ID; others store reference audio locally and inline it on every synthesis request.

## Implementation map

| Concern | File |
|---|---|
| Path selection, text normalization and audio frames | `main_logic/core/tts_runtime.py` |
| Worker admission, queue handoff, interruptions and delivery | `main_logic/core/tts_pipeline.py` |
| Retirement and ownership records | `main_logic/core/tts_lifecycle.py`, `main_logic/core/tts_records.py` |
| Provider dispatch and registration | `main_logic/tts_client/__init__.py` |
| Provider workers | `main_logic/tts_client/workers/` |
| Preconnect spare socket, HTTP keep-alive pool | `main_logic/tts_client/_preconnect.py`, `main_logic/tts_client/_http_pool.py` |
| Dispatch metadata | `utils/tts/provider_registry.py` |
| Native voice routing | `utils/tts/native_voice_registry.py` |
| Voice source storage | `utils/voice_config.py` |
| Clone and design endpoints | `main_routers/characters_router/voice_cloning.py` |
| Preview and voice catalog | `main_routers/characters_router/voice_preview.py` |
