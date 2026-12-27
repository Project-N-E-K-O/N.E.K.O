# アーキテクチャ概要

## 認知アーキテクチャ {#cognition}

Live モデルが支えるのは、今この瞬間の会話です。二人の関係は、その先へと続きます。N.E.K.O. では対話、判断、人格、実行をひとりのキャラクターの中で結び、作業中でもあなたの話に耳を傾けられるように設計しています。

![中央の Yui を囲む Brainstem が Talker、Thinker、Worker、Persona をつなぎ、聞く、話す、行動するタイミングを調整します。](/cognition.svg)

| 役割 | 担当 | 実装箇所 |
|---|---|---|
| **Talker** | 話を聞き、割り込みに応じ、彼女らしい声で答えます。 | メインの会話と表現層 |
| **Thinker** | 必要な事実を比較し、今の状況に合う提案を考えます。 | 独立した推論とセッションの分岐 |
| **Persona** | 人格や好み、二人の思い出を保ち、今の話題に関係するものを呼び出します。 | キャラクター設定、記憶サービス、活動記録 |
| **Worker** | ツールやプラグイン、使い魔で作業を進め、実際の結果を伝えます。 | タイマー、タスク管理、プラグイン |

**Brainstem** · 外周のネットワークは、四つの役割が共有するローカル制御を表します。注意の配分、入力先、割り込み、有効期限、リソースの割り当てを管理し、モデルが考えている最中にも割り込みに応じます。

### Live モデルを生かす仕組み

- **会話を続ける。** タスクは独自のセッションで進行します。独立した推論の完了を待たずに声で応答できます。
- **必要な情報を絞る。** キャラクターのセッションを `fork` で分岐し、要点を `publish` します。会話側ではキャラクター、版、有効期限を確認してから `read` で読みます。作業の詳細は分岐先に残ります。
- **話すタイミングを選ぶ。** 発話の中断、タスクの取り消し、古い提案の失効は別々に扱います。作業が終わっても、今伝えるべきかを判断します。

四つの役割をプログラムやモデルが分担します。実装は三つの Python サービスで構成されます。ここでの Live はリアルタイム音声・映像モデルの総称です。割り込み、ツール、コンテキストの更新方法はプロバイダーによって異なります。

::: tip ソース版で試す
キャラクターランタイムは初期状態で有効です。無効にするには `NEKO_ROLE_RUNTIME=0` を設定して再起動します。独立した推論には `NEKO_ROLE_RUNTIME=1` と `NEKO_DELIBERATION=1` の明示的な設定、および推論先の設定が必要です。モデルの呼び出しには別途料金がかかる場合があります。[試用と切り戻し](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/role-runtime-preview.zh-CN.md) · [独立した推論](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/role-deliberation.zh-CN.md)（中国語）
:::

[N.E.K.O. について](/ja/about)

## サービス構成

Project N.E.K.O. は 3 つの Python サービスで構成されます。Main Server は UI とライブセッション、Memory Server は永続メモリ、Agent Server はキャラクターが任せたタスクの記録と実行を担当します。ランチャーは単一プロセスでも複数プロセスでも起動できます。

::: details サービスとモジュールの構成図を見る
![アーキテクチャ](/framework.svg)
:::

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
