# 3サーバー設計

Standalone development command は `uv run python -m app.main_server`、`uv run python -m app.memory_server`、`uv run python -m app.agent_server` です。各 command は package の `__main__.py` を実行し、FastAPI app と実装は package 内にあります。

## 通信方式の選択

ランチャーの既定の構成は、パッケージ版では単一プロセス（`NEKO_MERGED=1`）、ソースからの起動では複数プロセス（`NEKO_MERGED=0`）です。既存サービスを再利用するときは複数プロセスに切り替わることがあります。複数プロセスでは内部リクエストにループバック HTTP、Agent イベントに ZeroMQ を使います。

**単一プロセスではプロセス内配信が既定です。** 3 サービスのヘルスチェックがすべて完了し、プロセス、所有するイベントループ、ランチャーの起動世代が一致する場合に利用できます。共有イベントループでの主な経路を示します。

```text
Main  → Memory   ASGI    /cache, /settle, /new_dialog/{lanlan_name}
Main  → Agent    ASGI    /nekopower/dispatch, /nekopower/query
Agent → Main     ASGI    /internal/agent/side_answer
Main  ↔ Agent    イベント  セッション配信、ターン後チェック、ACK、報告
```

登録済みの `127.0.0.1` のサービスポートへの通常の HTTP リクエストでは、内部の非同期クライアントが署名フックを実行し、送信先 ASGI アプリのミドルウェアとルートを直接呼び出します。アプリが受け付けた後は、タイムアウトしても HTTP で再送しません。ストリーミング、`/health`、`/shutdown`、ランチャーに登録されていないサービス（`:48916` のプラグインサービスを含む）には引き続きネットワークを使います。

ネットワーク経由に戻す場合は、起動前に次の環境変数を設定します。

| 設定 | 効果 |
|---|---|
| `NEKO_AGENT_EVENT_TRANSPORT=zmq` | Main と Agent の間のイベントに ZeroMQ を使います。 |
| `NEKO_INTERNAL_HTTP_TRANSPORT=http` | Memory を含む管理対象の内部リクエストすべてに HTTP を使います。 |
| `NEKO_MEMORY_TRANSPORT=http` | Memory 宛てのリクエストだけプロセス内配信を無効にします。 |

この 3 つの変数は、未設定、空文字列、`auto`、`inprocess` のいずれでも条件を満たせばプロセス内配信を許可します。それ以外の値では対応する通信にネットワークを使います。全体の HTTP 設定が Memory の設定に優先します。

測定条件と制約は[長いメッセージとメモリ読み書きの測定結果](/benchmarks/merged-service-transport-2026-12-19)を参照してください。

## Main Server（`app/main_server/`、ポート 48911）

`app/main_server/__main__.py` が Uvicorn を設定し、`app/main_server/__init__.py` と `web_app.py` が組み立てる FastAPI `app` を起動します。`character_runtime.py` が character 別 runtime slot を所有します。

### Startup ownership

Main Server は次を行います。

1. storage startup state を解決し、`ConfigManager` を初期化します。
2. 必要に応じて cloud-save state を import し、runtime data が変わった場合は Memory Server に reload を要求します。
3. character data を読み、character ごとの `LLMSessionManager`、WebSocket lock、queue、sync connector task を作成または保持します。
4. Steam/Workshop integration と dynamic static mount を初期化します。
5. Main 側 Agent イベントブリッジ、background warmup、game cleanup、token tracking を開始します。
6. 組み立て済み router と WebSocket endpoint を `127.0.0.1:48911` で公開します。

Storage selection が block されている場合、browser が startup barrier を解放するまで limited mode に留まれます。したがって startup は固定 import sequence ではありません。

### 所有する責務

- browser page と mount された frontend/model/Workshop asset
- REST router と `/ws/{lanlan_name}` browser session
- character role ごとの `LLMSessionManager`
- 明示的な text `OmniOfflineClient` または audio `OmniRealtimeClient` model session
- 外部 TTS worker thread と frontend 48 kHz PCM delivery
- Memory/Agent control 用 HTTP client と Main-owned ZeroMQ socket
- memory persistence、turn check、および任意の bullet 転送用の character 別 cross-server stream

該当 native realtime provider path の音声は 24 kHz で届き、session manager が 48 kHz へ resample します。外部 TTS worker はすでにアプリの output PCM contract で返します。

## Memory Server（`app/memory_server/`、ポート 48912）

Memory Server はキャラクター別の永続メモリを管理します。live working context は Main Server の LLM session に残り、Memory Server は完了 turn の受信、durable view の更新、startup context の rendering、明示的 recall request への応答を担います。

### 永続データと派生インデックス

| データ | 用途 | Backend |
|---|---|---|
| 直近履歴 | sliding conversation window と LLM 圧縮 memo | character 別 `recent.json` |
| 時間インデックス付き原文 | 時系列 source conversation history | SQLite `time_indexed_original` table |
| Fact | source と processing metadata を持つ抽出 statement | `facts.json` と flat `facts_archive.json` |
| Reflection | evidence score と pending、confirmed、promoted/merged、denied、archived state を持つ observation | `reflections.json` と archive shard |
| Persona | new-dialog context に render される durable character/user profile | `persona.json` と archive shard |
| Retrieval index | recall candidate 用 BM25 と任意の local-ONNX vector | derived cache。source of truth ではない |

旧 SQLite `time_indexed_compressed` table は互換性のため保持されますが、新規 write は行われません。Recent summary は `recent.json` に残り、durable abstraction は fact、reflection、persona が担います。

### 主な操作

- 完了 turn を**取り込み・settle**し、timestamp 付き original history を保持
- chronological source record を置換せず、recent sliding window を**圧縮**
- fact の抽出・整理、evidence 検出、reflection 合成、stable observation の persona への promote/merge
- `/new_dialog` 用に persona、利用可能な reflection、recent context を**render**
- time-only lookup または BM25/任意 vector retrieval と Reciprocal Rank Fusion（RRF）で**オンデマンド recall**。この latency-sensitive tool path は追加 LLM rerank を行わない
- cursor、outbox、event log、reconciliation、decay、archive sweep による**復旧と監査**
- `/memory_browser` で**recent history を review**。この UI は fact、reflection、persona を直接編集しない

`app/memory_server/__main__.py` が standalone Uvicorn entry です。launcher は package を import/mount することもできます。Storage startup barrier により、Main Server が active storage root を確認するまで mutation-heavy runtime work を limited に保てます。

完全な lifecycle と automatic/on-demand context の境界は[メモリシステム](/ja/architecture/memory-system)を参照してください。

## Agent Server（`app/agent_server/`、ポート 48915 / 48916）

`app/agent_server/__main__.py` は package の Tool Server FastAPI app を `127.0.0.1:48915` で起動します。実装は `api_runtime.py`、`api_routes.py`、`capabilities.py`、`results.py`、`plugin_host.py`、`nekopower_mount.py`、`nekopower_builtins.py` に分割されています。タスクを記録して実行する NekoPower ホストは `nekopower/host/` にあります。

Agent startup では capability state（ローカルの条件だけを見て、agent モデルへリクエストは送りません）と Agent 側イベントブリッジ を初期化し、NekoPower ホストを登録します。登録では何も作りません。ホストの台帳、agent runtime、能力ゲートウェイは、最初に必要になった時点で作られます。`plugin_host.py` は isolated thread で embedded user-plugin FastAPI listener を `127.0.0.1:48916` に起動します。Listener が同一 process にあっても、user-plugin execution は feature flag と plugin lifecycle gate の対象です。

### HTTP ownership

- **`:48915` Tool Server** — Agent flag/capability、メイン対話のタスクツールが使う内部の dispatch / query / ask_session ルート、task の参照、cancel、health、deferred 完了コールバック
- **`:48916` embedded user-plugin service** — installed plugin discovery、run lifecycle、market bridge target、deferred plugin completion support

Main Server は公開 `/api/agent/*` surface をこれら内部 service へ proxy します。Browser code は process-local object を呼ばず、Main Server response を authoritative state として扱います。

### ZeroMQ ownership

次の表は複数プロセスでの起動時、または `NEKO_AGENT_EVENT_TRANSPORT=zmq` を設定した場合の接続です。Agent は対応する SUB/PULL/PUSH ソケットに接続し、バックグラウンドスレッドで同期ソケットからメッセージを受信します。

| 既定アドレス | Pattern | Bind owner | 方向 | 用途 |
|---|---|---|---|---|
| `tcp://127.0.0.1:48961` | PUB / SUB | Main | Main → Agent | Session/lifecycle event |
| `tcp://127.0.0.1:48963` | PUSH / PULL | Main | Main → Agent | Reliable `turn_check_request` queue |
| `tcp://127.0.0.1:48962` | PUSH / PULL | Main（`PULL`） | Agent → Main | ACK、status、task update、報告 |

プロセス内配信では、Main は同じセッションイベントをローカルの Agent に 1 回渡し、`:48961` の PUB で外部の購読者にも 1 回配信します。ローカルの Agent はそのポートを購読しません。一方の配信が失敗しても、もう一方で再送しません。Main は `:48963` をバインドせず、プラグインのメッセージを受信するために `:48962` の PULL を維持します。

どちらの方式でもイベントのスナップショット、ターン後チェックの ACK と再試行は維持されます。終了時には送信先のサービスが受け付けたローカルタスクの完了を待ちます。タスクの報告はブリッジが受け取るまでホストの outbox に残ります。イベントの HTTP フォールバックはありません。

### Task execution path

1. メインの対話モデルが `dispatch_task` ツールを呼びます。`main_logic/core/tool_calling.py` がその一文を Tool Server の `/nekopower/dispatch` へ POST し、レシートをモデルへ返します。
2. タスクブレイン（`nekopower/host/task_brain.py`）が台帳に依頼を登録します。第一ラウンドはローカルで行い、およそ 1 秒以内にレシートを返します。第二ラウンドはバックグラウンドで進みます。
3. 判断モデルがプラグインエントリを選び、プラグインサービスの `/runs` プロトコルで直接呼びます。合うエントリがない、または複数ステップが必要な場合は、依頼を task agent（画面上では「使い魔」）へ渡します。
4. task agent は agent runtime（`nekopower/runtime/`）で動き、能力ゲートウェイ経由でプラグインエントリ、MCP ツール、キーボード・マウス、ブラウザーを使います。
5. 状態が変わるたびに `task_update` を送ります。結果、質問、訂正はまず outbox に書き、Agent ブリッジで送ります。Main bridge が browser を更新し、モデルに見せる報告を対応する `LLMSessionManager` へ queue します。
6. ユーザーが始めたターンが、実際に手を動かすツールを呼ばずに終わると、`main_logic/cross_server.py` が Agent ブリッジに `turn_check_request` を送ります。Main bridge は ACK を待ち、timeout 時に一度 retry します。

中止では、プラグインの Run を取り消したり task agent のセッションを閉じたりする前に、台帳の状態を `cancelled` と書きます。そのため、遅れて届いた出力が中止済みの依頼を上書きすることはありません。プラグインが deferred の結果を返した依頼は、completion endpoint が呼ばれるか timeout で失敗になるまで `working` のままです。

dispatch、ターン後チェック、flag、delivery semantics は [Agent システム](/ja/architecture/agent-system)を参照してください。
