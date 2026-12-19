# アーキテクチャ概要

Project N.E.K.O. は 3 つの Python サービスで構成されます。Main Server は UI とライブセッション、Memory Server は永続メモリ、Agent Server はキャラクターが任せたタスクの記録と実行を担当します。ランチャーは単一プロセスでも複数プロセスでも起動できます。

## システム図

![アーキテクチャ](/framework.svg)

## 主要サービス

| Service | 既定ポート | Standalone entry | 役割 |
|---|---:|---|---|
| **Main Server** | 48911 | `app/main_server/__main__.py` | Web UI/static asset、REST API、browser WebSocket、character 別 session、外部 TTS |
| **Memory Server** | 48912 | `app/memory_server/__main__.py` | 会話 ingest、recent context、fact/reflection/persona、startup rendering、recall |
| **Agent / Tool Server** | 48915 | `app/agent_server/__main__.py` | capability state、NekoPower ホスト（タスク台帳、dispatch、task agent）、cancel、タスクの報告 |

各 service の FastAPI app と実装は対応 package 内にあります。特に Agent 実装は `app/agent_server/` にあります。

Agent process はさらに isolated thread で、`127.0.0.1:48916` に embedded user-plugin FastAPI service をホストします。これは第二の HTTP listener であり、第四の主要 process ではありません。

## 通信マップ

以下の図は複数プロセスの場合です。[単一プロセス](/ja/architecture/three-servers)では、管理対象の内部リクエストと Agent イベントは通常、共有イベントループ上で配信されます。

```text
Browser
  │ HTTP + WebSocket
  ▼
Main Server :48911
  ├── HTTP ───────────────> Memory Server :48912
  ├── HTTP control ───────> Agent Tool Server :48915
  ├── HTTP proxy/call ────> Embedded User-Plugin :48916
  └── ZeroMQ bridge
       PUB  :48961 ───────> Agent SUB       session/lifecycle event
       PUSH :48963 ───────> Agent PULL      reliable turn-check request
       PULL :48962 <─────── Agent PUSH      ACK、task update、報告
```

複数プロセスでは Main が 3 つの ZeroMQ ソケットをバインドし、Agent が接続します。プロセス内でイベントを配信する場合も、Main は PUB とプラグイン用の PULL を維持します。Agent の報告に HTTP フォールバックはありません。

## 主要な runtime pattern

### Character 別 ownership

`app/main_server/character_runtime.py` は `lanlan_name` ごとに一つの role-state slot を所有します。その内容は `LLMSessionManager`、async WebSocket lock、sync-message queue、cross-server connector asyncio task です。Inactive manager は長寿命 task の停止後に置換でき、active/starting manager は保持されます。

### 明示的 session mode と条件付き hot swap

Text input は `OmniOfflineClient`、audio input は `OmniRealtimeClient` を使い、manager が暗黙に failover することはありません。Pending-session preparation は turn/token threshold、renew state、queued context により開始され、すべての session start で無条件には実行されません。

### Async、thread、process 境界

- FastAPI lifecycle、WebSocket I/O、model callback、cross-server connector、Main 側 Agent bridge coordination は asyncio 上で動作します。
- 外部 TTS provider worker は character 別 thread で request/response queue を使います。
- Agent ZeroMQ bridge は synchronous socket を background receive thread で包み、Windows Proactor loop に対応します。
- Embedded user-plugin HTTP server は独自 thread で動きますが、Agent と process を共有します。
- どちらのモードでも Memory と Agent はそれぞれの状態を管理します。呼び出し側はサービスのルートとイベントブリッジを使います。

## 次へ

- [3サーバー設計](/ja/architecture/three-servers) — service ownership と startup boundary
- [データフロー](/ja/architecture/data-flow) — browser input から model output、persistence まで
- [セッション管理](/ja/architecture/session-management) — mode selection と hot-swap lifecycle
- [メモリシステム](/ja/architecture/memory-system) — persistence、automatic rendering、on-demand recall
- [Agent システム](/ja/architecture/agent-system) — タスクツール、NekoPower ホスト、報告、ターン後チェック
