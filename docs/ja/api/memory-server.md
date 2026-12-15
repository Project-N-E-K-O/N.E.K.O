# Memory Server API

**既定アドレス:** `http://127.0.0.1:48912`

**設定:** `MEMORY_SERVER_PORT`

Memory Server は、メインサーバー、チャットランタイム、プロアクティブチャット、ゲーム、同梱プラグインが使用する内部のループバックサービスです。メインサーバーから汎用プロキシとして公開されず、ルートは安定したサードパーティ HTTP 契約ではありません。外部連携では、メインサーバーの公開 API を優先してください。

スタンドアロンエントリポイントは `127.0.0.1` にバインドします。ランチャーは同じ FastAPI アプリケーションを管理対象ランタイムでホストできます。ローカルのプロセスグループ内では通常の HTTP を使用します。

## 共通規則

- `{lanlan_name}` は URL エンコードされたキャラクター名です。不正な名前は `400` になります。
- 履歴書き込みエンドポイントは、`input_history` フィールド自体が JSON 文字列化されたメッセージ配列であるオブジェクトを受け取ります。

  ```json
  {
    "input_history": "[{\"role\":\"user\",\"content\":\"こんにちは\"}]"
  }
  ```

- ストレージの選択、移行、復旧中は limited mode になります。`/health`、`/shutdown`、2 つの `/internal/storage/startup/*` 制御を除くリクエストは `409` です。

  ```json
  {
    "ok": false,
    "error_code": "storage_startup_blocked",
    "blocking_reason": "...",
    "limited_mode": true,
    "error": "..."
  }
  ```

- 一部の内部ハンドラーは、`200` 応答内の `status: "error"` または `ok: false` で運用上の失敗を示します。内部呼び出し側は HTTP ステータスと本文の両方を確認する必要があります。

## ランタイムとライフサイクルのエンドポイント

| メソッド | パス | パラメーター | 応答 |
|---|---|---|---|
| `GET` | `/health` | なし | `{"app":"N.E.K.O","service":"memory","status":"ok","instance_id":"..."}` |
| `GET` | `/summary_health` | なし | バックグラウンド要約圧縮の読み取り専用・機密情報なしのヘルススナップショット（`healthy`、`consecutive_failures`、`reason`、`last_error_at`、`first_error_at`、`dead_letter_count`、`affected_characters`、`hard_cap_trimmed_at`、`active_alert`）。生の API キーや会話本文は返しません |
| `POST` | `/release_character/{lanlan_name}` | パスに加え、必須クエリ `derived_task_claim_token`（空でない文字列）と `derived_task_claim_generation`（整数）。任意の真偽値 `hold_derived_task_admission` は既定で `false` | 派生タスクを排出して SQLite ハンドルを解放後、`{"status":"success","character_name":"...","cancelled_derived_tasks":N,"derived_task_claim_token":"..."}`。claim パラメーター不足は `400`、撤回済みまたは再送された claim は `status: "cancelled"` と `409`、不正な名前は元の HTTP エラーステータス、それ以外の失敗は `500` |
| `POST` | `/reload` | 任意の JSON オブジェクト。`resume_derived_task_names: string[]`、対応する非負整数の `resume_derived_task_generations`、または `release_derived_task_claims: {名前: token[]}` | メモリコンポーネントを再構築してアトミックに交換し、列挙された claim token だけを解放して identity generation を公開。`{"status":"success","message":"..."}` または `status: "error"` |
| `POST` | `/shutdown` | なし | スタンドアロンプロセスで shutdown が有効なら `shutdown_signal_received`、無効なら `shutdown_disabled` |
| `POST` | `/internal/storage/startup/continue` | 任意の `{"reason":"..."}` | ストレージ準備完了後に limited mode を解除: `{"ok":true,"initialized":true|false}`。まだブロック中なら `409` |
| `POST` | `/internal/storage/startup/block` | 任意の `{"reason":"..."}` | 上流の起動失敗後に limited mode を復元: `{"ok":true,"limited_mode":true,"reason":"..."}` |
| `POST` | `/internal/memory/reset_confirmed_at` | なし | Powerful Memory の `ON` → `OFF` 移行: `{"ok":true,"count":N}` または `{"ok":false,"error":"...","count":0}` |
| `POST` | `/internal/memory/notify_config_changed` | なし | 軽量な設定保存後の整合処理: コンポーネントを再構築せずに `memory` ティアの設定署名を照合し、古いバックグラウンド圧縮の dead-letter バックオフをリセットして `{"ok":true,"changed":true\|false,"instance_id":"...","clear_epoch":N}` を返します |

4 つの `/internal/*` エンドポイントは、メインプロセスと Memory Server プロセス間の制御プレーンです。ユーザー向け管理ルートとして公開しないでください。

`/release_character` と `/reload` の claim フィールドも loopback のライフサイクル制御です。呼び出し側は操作ごとに opaque token を生成し、現在の recent identity generation を取得して、再試行と補償で同じ token を再利用する必要があります。release 成功後も claim は、`/reload` がその token を明示的に解放するか結果 identity を公開するまで有効です。公開時は古い generation の claim だけを削除し、公開 generation の並行 claim は保持します。リポジトリ内の呼び出し側は generation を独自に推測せず、character router の helper を使用してください。

## 会話永続化エンドポイント

以下の 4 エンドポイントは、前述の `input_history` リクエスト形式を使用します。

### `POST /cache/{lanlan_name}`

ターン終了時の軽量経路です。空でない履歴をフォアグラウンド圧縮なしで `recent.json` に追加し、生の時系列行を `time_indexed.db` に保存し、永続的なターン後シグナル処理を登録します。リクエスト中に Stage-1 の事実抽出 LLM は実行しません。

```json
{ "status": "cached", "count": 2 }
```

空のメッセージ配列は `count: 0`。失敗時は `{"status":"error","message":"..."}` です。

### `POST /process/{lanlan_name}`

`/settle/{lanlan_name}` への後方互換転送エイリアスです。`detailed` 省略時は `false` になります。`{"status": "processed"}`（または `{"status": "pending", "pending_steps": [...]}`。`pending_steps` の意味は下の `/settle/{lanlan_name}` を参照）を返します。失敗時は `{"status":"error","message":"..."}` です。

### `POST /renew/{lanlan_name}`

`/settle/{lanlan_name}` への後方互換転送エイリアスです。`detailed` 省略時は `true` になります。`{"status": "processed"}`（または `{"status": "pending", "pending_steps": [...]}`。`pending_steps` の意味は下の `/settle/{lanlan_name}` を参照）を返します。失敗時は `{"status":"error","message":"..."}` です。

### `POST /settle/{lanlan_name}`

統合された会話確定エンドポイントです。`input_history` が空配列の場合は、すでに `/cache` で保存済みの会話を時間インデックスやターン後処理を繰り返さずに確定します（明示的な `language` がある場合はロケール更新を行います）。空でない場合は `recent.json` への追記、時間インデックスへの保存、ターン後処理の登録をまとめて実行します。要約圧縮は常にバックグラウンドワーカーへ委譲され、`detailed` 省略時は `true` です（ホットリセット時は `true`、通常セッション終了時は `false`）。

```json
{ "status": "settled" }
```

永続化または後続ステップの一部がその場で完了しなかった場合は `{"status": "pending", "pending_steps": [...]}`（`"recent"`、`"summary"`、`"time_index"`、`"post_turn"` を含み得ます）を返します。`"summary"`、`"time_index"`、`"post_turn"` は修復・再試行が登録またはキュー投入されますが、`"recent"` が含まれる場合、会話テキストは**まだ** `recent.json` に書き込まれておらず、プロセス内メモリに保持されたまま次回の `recent` 書き込みを待ちます（独立したバックグラウンド修復タスクは登録されません）。失敗時は `{"status":"error","message":"..."}` です。

**要約アラートの配信と分離プロセス時のメタデータ:** 単一プロセス統合のデスクトップモードでは、プロセス内通知シンクが要約アラートをフロントエンドへ即時配信し、重複トーストを防ぐため HTTP 応答のアラートメタデータを省略します。分離プロセス構成（プロセス内通知シンク未登録）では、バックグラウンド圧縮のアラートは後続の成功した `/process`・`/renew`・`/settle` 応答（`/cache` には付与しません）に相乗りする形で返され、`summary_alert_instance_id`、`summary_alert_clear_epoch`、`summary_alerts`（`instance_id`・`seq`・`code`・`details` を含む順序付き配列）、および `summary_alert`（最新項目）が含まれます。そのため、ある確定処理中に非同期起動されたバックグラウンド失敗は次の確定応答でメインプロセスへ届きます。正常かつ `clear_epoch == 0` の応答ではアラートメタデータフィールドを意図的に省略しています（分離プロセス構成で `memory_server` を単独再起動した場合、アプリ内で API またはサブスクリプション設定を保存すると整合処理が走り、古いオフライン復旧可能通知が撤回されます）。

## コンテキストと想起のエンドポイント

### `GET /new_dialog/{lanlan_name}`

新しいモデルセッション用の `text/plain` コンテキストを返します。有効なキャラクターでは、persona、アクティブな pending/confirmed reflections、動的な内面コンテキスト、最近の履歴、会話間隔のヒント、祝日コンテキストをレンダリングします。コールドスタートでは `wait_summary=false`（既定）のままバックグラウンド要約ワーカーを待たずにディスクから直接読み込みます。ホットスワップ準備では `wait_summary=true`（および `until=<boundary_id>`）を渡し、バックグラウンド要約の完了を待ちます。未知のキャラクターは空文字列です。

このエンドポイントは事実のセマンティック想起を実行しません。セマンティックまたは時間指定の想起は、モデルの `recall_memory` ツールが `/query_memory` を別途呼び出します。

### `GET /get_recent_history/{lanlan_name}`

ローカライズされた整形済み履歴文字列を返します。未知のキャラクターには、ローカライズされた「履歴なし」の文字列を返します。ゲーム開始前のコンテキストで使用され、`/new_dialog` の完全なプロンプトコンテキストとは異なります。

### `POST /query_memory/{lanlan_name}`

アクティブな facts、アクティブな reflections、アーカイブ済み facts を対象に、構造化された想起を行います。

```json
{
  "query": "ユーザーが好きな食べ物は？",
  "time": "2026-05-01/2026-05-07"
}
```

両方とも任意の文字列です。ルーティングは次のとおりです。

| 入力 | 動作 |
|---|---|
| `query` のみ | BM25 と任意の cosine 想起を reciprocal-rank fusion で統合 |
| `query` と有効な `time` | 時間窓でハードフィルターした後、ハイブリッドなセマンティック想起 |
| 有効な `time` のみ | 指定イベント時間窓からの距離で facts と reflections を並べる |
| どちらもなし | 空の `results` 配列を返す |
| 無効な `time` と `query` | 無効な時間窓を無視し、query のみの想起にフォールバック |

`time` は時間単位（`2026-05-01T14`）、日、月、年、または `/`・`..` で区切った 2 トークンの範囲を受け付けます。完全な ISO タイムスタンプは、その時刻を含む 1 時間に切り下げられます。

通常の応答:

```json
{
  "results": [
    {
      "id": "fact_...",
      "text": "元のメモリテキスト",
      "tier": "fact",
      "entity": "master",
      "score": 0.032787,
      "created_at": "2026-05-02T10:00:00",
      "event_start_at": "2026-05-01T00:00:00",
      "event_end_at": null
    }
  ],
  "query": "ユーザーが好きな食べ物は？",
  "candidates_total": 12,
  "elapsed_ms": 7.4
}
```

`tier` は `fact`、`reflection`、`fact_archive` のいずれかです。時間のみの結果には入力 `time` も含まれ、`score: null` になります。ランタイムで fact/reflection ストアが未初期化の場合は `503`。その他の想起エラーは、`error_code: "hybrid_recall_failed"` を含む空の成功応答へ縮退し、生の例外詳細は返しません。

ユーザー向けツールループ内のハイブリッド想起では、LLM による最終リランキングを行いません。任意のローカル embedding サービスが無効またはウォームアップ中でも、BM25 は使用できます。

### `GET /search_for_memory/{lanlan_name}/{query}` <Badge type="warning" text="非推奨" />

旧呼び出し側を壊さないためだけの互換エンドポイントです。セマンティック想起はすでに行わず、ローカライズされたプレースホルダーテキストを返します。新しいコードは `POST /query_memory/{lanlan_name}` を使用してください。

### `GET /get_settings/{lanlan_name}`

レンダリング済み persona とアクティブな reflections を整形文字列として返します。persona データが利用できない場合は、旧 settings レンダラーへフォールバックします。未知のキャラクターには空の settings 文字列を返します。

### `GET /get_persona/{lanlan_name}`

キャラクターの完全な内部 persona JSON オブジェクトを返します。現在のメモリブラウザー経路はこのルートを呼び出しておらず、内部または診断用途のために予約されています。persona スキーマはバージョン管理された内部データであり、安定した編集契約ではありません。

### `GET /last_conversation_gap/{lanlan_name}`

```json
{ "gap_seconds": 1820.5 }
```

以前の会話がない場合は `-1`。予期しない失敗は `500` と `{"gap_seconds":-1,"error":"server_error"}` を返します。

## Reflection とプロアクティブチャットのエンドポイント

### `POST /reflect/{lanlan_name}`

reflection の合成を要求し、適用される自動昇格経路をスケジュールします。現在のプロアクティブチャットは、遅延が重要な経路でこのエンドポイントを呼びません。通常のライフサイクルは、定期的なバックグラウンド合成・昇格ループが担います。

```json
{
  "reflection": null,
  "auto_transitions": 0
}
```

利用できる場合、`reflection` に合成結果が入ります。昇格は fire-and-forget のため、`auto_transitions` は常に `0` です。

### `GET /followup_topics/{lanlan_name}`

表示済みとは記録せずに、プロアクティブチャットの話題候補を返します。

```json
{ "topics": [], "commitment": null }
```

`commitment` は、常駐領域にあるキャラクターの未履行の約束のうち、2 日以内で最も早く期限が来るもので、`{"id": "pin_...", "text": "...", "due": "YYYY-MM-DD"}` の形をとります。該当がなければ `null` です。日付のない約束、12 時間以内に渡した約束、最近本人が口にした約束は返しません。

呼び出し側は、実際に使用した reflection ID と、モデルに渡した約束 ID を `/record_surfaced` に送信する必要があります。

### `POST /record_surfaced/{lanlan_name}`

```json
{ "reflection_ids": ["reflection_..."], "commitment_ids": ["pin_..."] }
```

プロアクティブチャットで表示した reflections を記録し、クールダウンを更新します。空または省略された配列は no-op です。応答は `{"ok":true}` で、`commitment_ids` が空でない場合は `commitments_recorded` も含みます。常駐領域がこの提示を実際に書き込んだときだけ `true` になり、呼び出し側はこれを見て約束を再送するかどうかを決めます。それ以外の保存失敗はログに記録されますが、呼び出し側を失敗させません。

### `POST /cancel_correction/{lanlan_name}`

信頼された手動編集の後、実行中の最近のメモリ修正をキャンセルします。

```json
{ "status": "cancelled" }
```

実行中の修正がなければ `{"status":"no_task"}` を返します。

## 証拠分析エンドポイント

### `GET /api/memory/funnel/{lanlan_name}`

**クエリパラメーター**

| 名前 | 型 | 必須 | 既定値 |
|---|---|---:|---|
| `since` | ISO 8601 日時 | いいえ | 現在時刻の 7 日前 |
| `until` | ISO 8601 日時 | いいえ | 現在時刻 |

キャラクターのイベントログから、読み取り専用の遷移件数を返します。

```json
{
  "lanlan_name": "小天",
  "since": "2026-05-01T00:00:00",
  "until": "2026-05-08T00:00:00",
  "counts": {
    "facts_added": 3,
    "reflections_synthesized": 1,
    "reflections_confirmed": 1,
    "reflections_promoted": 0,
    "reflections_merged": 0,
    "reflections_denied": 0,
    "reflections_archived": 0,
    "persona_entries_added": 0,
    "persona_entries_rewritten": 0,
    "persona_entries_archived": 0
  }
}
```

不正な日時または `since > until` は `400` です。

件数はジャーナルに残っているイベントだけが対象です。適用済みの履歴はバックグラウンドで
整理されるため（既定では直近 7 日分、最大 256 KiB を保持）、それより前を含む期間は
実際より少なく数えられます。

## ストレージバックエンド

メモリデータは `memory/<character>/` 単位で分離されます。主要ストアは次のとおりです。

| ストア | 用途 |
|---|---|
| `recent.json` と `recent_meta.json` | 作業中の最近の履歴と圧縮メタデータ |
| `time_indexed.db` / `time_indexed_original` | 生の時系列会話行とタイムスタンプ |
| `facts.json` と `facts_archive.json` | アクティブな抽出済み facts と古いアーカイブ facts |
| `reflections.json` と `reflection_archive/` | アクティブな reflection ライフサイクルと分割アーカイブ |
| `persona.json`、`persona_corrections.json`、`persona_archive/` | レンダリングされる長期 persona、修正状態、分割アーカイブ |
| `events.ndjson`、`outbox.ndjson`、`cursors.json` | 永続的な遷移ログ、再試行可能な作業キュー、バックグラウンドループのカーソル |
| その他の sidecar | 表示クールダウン、合成バックオフ、保留中の fact 重複排除、その他の復旧可能な worker 状態 |

`time_indexed_compressed` は互換用テーブルにすぎません。新しいサマリーは書き込まれず、永続的な抽象は facts、reflections、persona entries で表現されます。`retrieve_summary_by_timeframe` は非推奨で、データを返しません。

独立した embedding データベースはありません。任意のローカル CPU ONNX embeddings は、テキストとモデルのフィンガープリントとともにアクティブな項目へキャッシュされます。ベクトルは遅延ロードされ、モデル、ランタイム、互換 CPU 経路、最低 RAM のいずれかが利用できない場合は自動的に無効化されます。その場合も BM25 による想起は継続します。

## 現在のモデル tier

モデルは設定済み tier から選択され、メモリコードに provider のモデル名はハードコードされません。

| 処理 | 現在の tier またはランタイム |
|---|---|
| 任意の cosine 想起および重複排除候補用のローカルテキスト embeddings | `data/embedding_models/<profile>/` 内の CPU ONNX profile。API モデル tier は不使用 |
| 最近の履歴圧縮とレビュー、事実抽出、証拠シグナル検出、reflection 合成・精錬とフィードバックチェック、fact 重複排除判断、persona 修正/精錬、reflection promotion merge | `summary`（レビュー、修正、精錬、マージの呼び出しは thinking を有効のまま） |
| ネガティブキーワードの対象分類、および recall リランキングのチャット LLM フォールバック（レイテンシ重視） | `emotion` |
| ユーザー向け `POST /query_memory` の統合 | LLM tier なし。BM25 + 任意の cosine + reciprocal-rank fusion |

これらは現在の実装既定値であり、API の保証ではありません。運用者は tier ごとに、基盤モデル、base URL、認証情報を設定します。

## 主な呼び出し側

- `main_logic/cross_server.py` が `/cache` と `/settle` を駆動します（`/process` と `/renew` は後方互換の settlement エイリアスとして残しています）。
- チャットライフサイクルと同梱チャネルが `/new_dialog` を取得し、モデルのツールハンドラーが `/query_memory` を呼びます。
- プロアクティブチャットは `/followup_topics` を読み、実際に使用した reflections を `/record_surfaced` で記録します。
- キャラクター管理は `/reload` と `/release_character` を使用し、公開メモリブラウザーは最近の履歴を手動編集した後に `/cancel_correction` を使用します。
- メインサーバーが、ストレージ起動制御、shutdown、Powerful Memory の移行呼び出しを担当します。
