# TTS パイプライン

> **ステータス: 現行の契約。** `main` で実装済みの external TTS runtime を説明します。2026-12-03 にコードと照合済みで、TTS の事前接続と HTTP 接続の再利用（#3985、#3989、#4002）を含みます。

N.E.K.O. には `OmniRealtimeClient` の provider-native audio と、プロジェクトの external TTS runtime という2つの音声出力経路があります。本ページの queue/worker pipeline は後者であり、すべての音声セッションが使うわけではありません。

## 経路選択

`LLMSessionManager._resolve_session_use_tts()` が external runtime の使用を決定します。

| 状況 | 音声経路 |
|---|---|
| Text session | External TTS runtime |
| 対応 provider-native voice の audio session | Realtime provider native audio |
| Custom/clone voice または指定 external provider の audio session | External TTS runtime |
| Free realtime service の livestream route | Server-native audio |
| `DISABLE_TTS` | Dummy worker、音声なし |

Voice routing は構造化された source/provider/reference、現在の model config、保存済み clone metadata を使います。Voice ID は provider をまたいで一意ではありません。

## External runtime

```text
LLM text delta
    │ provider class に応じた normalize / strip
    ▼
thread-safe request Queue
    │ (speech_id, text) / control sentinel
    ▼
provider worker thread
    │ provider protocol + source-rate conversion
    ▼
thread-safe response Queue ──> async response handler
                                  │
                                  ├─ JSON {type: "audio_chunk", speech_id}
                                  └─ following WebSocket binary PCM frame
```

Queue と daemon thread は `LLMSessionManager` ごとに所有されます。Provider protocol が異なっても worker signature は `(request_queue, response_queue, api_key, voice_id)` です。

Worker は大きく2種類です。

- `ws_bistream`: long-lived WebSocket で text fragment と audio を双方向 streaming。Qwen、Step、CosyVoice など。Provider cadence を乱さないよう CJK whitespace normalization を省略します。
- `http_sentence`: 清掃済み text を sentence 単位で synthesis request にします。OpenAI、Gemini、MiniMax、MiMo、Doubao など。

どちらも Markdown marker と括弧内 stage direction を発話対象から除外します。

## Provider dispatch

`main_logic/tts_client.get_tts_worker()` はまず `utils/tts/provider_registry.py` から priority 順に special provider を選び、その後 native/core default に fallback します。

| Priority | Provider | 選択条件 |
|---:|---|---|
| 10 | GPT-SoVITS | 有効な local custom TTS |
| 20 | vLLM-Omni | 明示 endpoint/model 選択 |
| 30 | MiniMax | Clone metadata |
| 40 | ElevenLabs | Clone/design voice metadata |
| 50 | CosyVoice | Clone metadata |
| 60 | MiMo | Selected preset または clone metadata |
| 65 | Doubao TTS | Clone metadata |

Special route がなければ Qwen、free service、Step、CogTTS/GLM、Gemini、OpenAI、Grok の core default を使います。Unsupported native combination は無関係な provider を呼ばず dummy worker に fallback します。

Selection と credential は同時に解決されます。Provider-specific API-key override により、別の TTS config slot の credential を誤用しません。

## Streaming と完了

LLM delta は `speech_id` 付きです。Worker 未 ready 時は `tts_pending_chunks` に text を保存し、worker の `__ready__` 後に順番どおり flush します。

| Item | 意味 |
|---|---|
| `(speech_id, text)` | 現在の utterance の text を合成 |
| `(None, None)` | 現 utterance を finish/flush。worker は生存 |
| `("__interrupt__", None)` | 現 synthesis を停止し late callback を mute |
| `("__shutdown__", None)` | worker thread を終了 |
| `("__preconnect__", None)` | 次の speech の socket を今すぐ開く。対応 worker にのみ送信（下記参照） |

Done marker は readiness と pending-text flush の両方が満たされるまで遅延します。Speech-ID check により古い turn の done が新 turn を終了させません。

## 事前接続と接続の再利用

Text session では、最初の text が届いてからではなく、モデルが考えている間に TTS 接続を開きます（#3985、#3989）。

1. `OmniOfflineClient` は `stream_text` と `prompt_ephemeral` でモデル request を送る直前に、同期 callback `on_response_start` を呼びます。断られた proactive reply では呼ばれず、callback の例外は無視されます。
2. Core はこの callback を `main_logic/core/tts_runtime.py` の `request_tts_preconnect()` に結び付けます。Worker が対応し、`use_tts` が有効で、TTS quota がブロックされておらず、worker thread が ready かつ生存している場合にのみ、`TTS_PRECONNECT_SENTINEL`（`"__preconnect__"`）を request queue に入れます。
3. Worker は callable に `supports_preconnect = True` を付けて対応を宣言します。Core は `worker_supports_preconnect()` で読み取り、`functools.partial` も展開します。対応を宣言している worker は free、Step、Qwen、Grok、ElevenLabs です。非対応 worker は sentinel を speech ID と誤読するため、core は broadcast しません。

`main_logic/tts_client/_preconnect.py` の共通部品 `SpareSocket` は、どの speech にも結び付かない予備 socket を開き、次の新しい speech がそれを引き継ぎます。15 秒引き継がれなければ閉じ、同時に開く接続は最大 1 本です。Handshake に失敗した、またはサーバーに切られた予備 socket は、通常の接続経路に黙って fallback します。Qwen、Grok、ElevenLabs では、前の round が終わっていればその socket をバックグラウンドで閉じてから予備 socket を開きます。Qwen と ElevenLabs は transport（TCP、TLS、WebSocket upgrade）だけを先に開き、Qwen の `session.update` は引き続き最初の text を待ちます。CosyVoice は SDK が接続を管理するため事前接続はありません。

Qwen の全 socket は `close_timeout` が 0.3 秒です（`_QWEN_CLOSE_TIMEOUT_SECONDS`、#4002）。DashScope が close frame に約 2 秒後まで応答しないためです。発話経路の close はバックグラウンドで行い、次の接続はその完了を待ちます。

HTTP sentence 系 worker（Gemini、MiniMax、CogTTS/GLM、Doubao、MiMo、Qwen token plan worker）は `main_logic/tts_client/_http_pool.py` の `make_tts_http_client()` で client を作ります。OpenAI 互換 worker は同じ keep-alive と retry を持つ独自の httpx client を渡します。Pool の idle 接続は httpx 既定の 5 秒ではなく 55 秒保持され（`DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS`）、再利用した接続が response header 受信前に切れていた場合、再送可能な request を 1 回だけ再送します（#3989）。

## 中断

新しいユーザー活動が現在の発話を preempt したとき、session/turn path が中断を開始します。汎用 provider `on_interrupt` callback に依存しません。

`_clear_tts_pipeline()` は待機中の音声を取り除き、稼働中のワーカーに `__interrupt__` を送信して正規化状態をリセットします。同じ世代の `__interrupt_ack__` を期限まで待ち、所有権を再確認してから遅れて届いた音声と保留中のテキストを破棄します。

Frontend には中断された `speech_id` を含む user activity も届き、正しい utterance の playback を停止できます。Mirror-speech が native-audio session でも external worker を保持し得るため、interruption gate は `use_tts` ではなく worker liveness です。

## Audio contract とバックプレッシャー

Worker は response queue に入れる前に provider output を 48,000 Hz、mono、signed 16-bit little-endian PCM に変換します。多くの provider は 24 kHz ですが、GPT-SoVITS などは異なる source rate を使えるため、resampler は各 worker が所有します。

ブラウザは `audio_chunk` JSON header の次に raw binary audio を受けます。`speech_id` は header にあり PCM 内にはありません。

マイク入力キューは TTS のリクエストキュー、レスポンスキューから独立しています。マイク入力キューは音声 2 秒分、かつ 256 フレームまで保持します。満杯になるとイベントループに一度制御を返し、経路を再確認します。有効なフレームを再試行しても追加できない場合はキューを空にして、そのターンを中止します。

## エラー復旧

Worker は response queue から ready、reconnecting、warning、error を報告します。Runtime は credential rejection、rate limit、quota、policy block、connection failure などを分類します。

Retryable error は当初 silent retry し、繰り返し失敗後に frontend へ通知します。Non-retryable code は即時通知します。Delayed respawn は expected session/TTS mode を確認し、変更済み session の worker を復活させません。

## Voice 作成と preview

Voice management は streaming synthesis と別です。

| Endpoint | 用途 |
|---|---|
| `POST /api/characters/voice_clone` | Multipart clone flow |
| `POST /api/characters/voice_clone_direct` | Direct/provider-specific clone |
| `POST /api/characters/voice_design_preview` | ElevenLabs design preview |
| `POST /api/characters/voice_design_create` | Designed voice の保存 |
| `GET /api/characters/voices` | 有効な voice catalog |
| `GET /api/characters/voice_preview` | Provider-aware preview |

Clone endpoint は DashScope 専用ではありません。CosyVoice 国内/国際、MiniMax 国内/国際、ElevenLabs、MiMo、vLLM-Omni、Doubao TTS に対称な分岐があります。Remote voice ID を返す provider もあれば、reference audio をローカル保存して synthesis ごとに inline する provider もあります。

## 実装マップ

| 関心事 | File |
|---|---|
| 経路選択、テキストの正規化と音声フレーム | `main_logic/core/tts_runtime.py` |
| ワーカーの起動制御、キューの引き継ぎ、中断と配信 | `main_logic/core/tts_pipeline.py` |
| リソースの解放と所有権の記録 | `main_logic/core/tts_lifecycle.py`, `main_logic/core/tts_records.py` |
| Provider dispatch/registration | `main_logic/tts_client/__init__.py` |
| Provider worker | `main_logic/tts_client/workers/` |
| 事前接続の予備 socket、HTTP keep-alive pool | `main_logic/tts_client/_preconnect.py`、`main_logic/tts_client/_http_pool.py` |
| Dispatch metadata | `utils/tts/provider_registry.py` |
| Native voice routing | `utils/tts/native_voice_registry.py` |
| Voice source storage | `utils/voice_config.py` |
| Clone/design endpoint | `main_routers/characters_router/voice_cloning.py` |
| Preview/catalog | `main_routers/characters_router/voice_preview.py` |
