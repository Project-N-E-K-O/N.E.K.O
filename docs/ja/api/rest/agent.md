# Agent API

**プレフィックス:** `/api/agent`

メインサーバーがブラウザー向けに提供する、ループバック Agent Server のプロキシです。キャラクター/セッションの同期とリモート配備の安全チェックを担当した後、`TOOL_SERVER_PORT` へランタイム操作を転送します。プロキシ障害は通常 `502`、リモート配備での変更ルートはサーバーマシンの操作を防ぐため `501` です。

## 状態とコマンド

### `GET /api/agent/flags`

マスタースイッチと四つの機能スイッチ（キーボード・マウス `computer_use_enabled`、可視ブラウザー `browser_use_enabled`、サイレントヘッドレスブラウザー `headless_browser_enabled`、ユーザープラグイン `user_plugin_enabled`）を含む Agent Server の flags スナップショットを返します。プロキシ障害は `502` と `success: false` です。

### `POST /api/agent/flags`

旧式の部分更新です。ボディは `{"lanlan_name":"...","flags":{...}}`。キャラクターセッションを更新し、認識したサブフラグを転送します。キャラクター不在は `404`。転送失敗時はローカル flags を安全な無効状態へ戻し、`502` を返します。

### `GET /api/agent/state`

revision、flags、capabilities、notification 状態、進行中のタスク（`active_tasks`）を含む正式な Agent Server 状態を返します。

### `POST /api/agent/command`

推奨される変更入口です。現在のコマンドは次のとおりです。

| コマンド | 追加フィールド | 用途 |
|---|---|---|
| `set_agent_enabled` | `enabled`、任意の `profile` | マスタースイッチを切り替え。オフにすると進行中のタスクをすべて中止 |
| `set_flag` | `key`、`value` | `computer_use_enabled`、`browser_use_enabled`、`headless_browser_enabled`、`user_plugin_enabled` のいずれかを切り替え |
| `set_task_hud_visible` | `value`（真偽値）、任意の `if_unset`（`true` のときは未設定の場合だけ保存。メイン画面が以前のローカル設定を引き渡すとき用） | メイン画面にタスクパネルを表示するか。Agent プロセスが保存し（`agent_task_hud.json`）、状態スナップショットの `task_hud_visible` で配る（未設定なら `null`） |
| `refresh_state` | なし | 新しい状態を返し、ブロードキャスト |

`request_id` と `lanlan_name` は任意です。不明なコマンド/flag key は Agent Server が拒否し、上流/プロキシ障害は `502` です。

## ヘルスと capability

| メソッド | パス | 応答境界 |
|---|---|---|
| `GET` | `/api/agent/health` | `{"status":"ok","tool":{...}}`。Agent Server 不可用は `502` と `status: "down"` |
| `GET` | `/api/agent/computer_use/availability` | Agent Server が返すキーボード・マウスの準備状態と理由。agent モデルが設定済みであり（アドレス・モデル名・キーが入力済み。到達性やキー有効性を確かめるリクエストは送らず、誤ったキーは task agent が初めて使ったときに失敗する）、このマシンで入力を送れることが条件 |
| `GET` | `/api/agent/browser_use/availability` | 可視ブラウザーの準備状態と理由。使えるブラウザーがインストールされていて、agent モデルが設定済みであること（設定のみを確認し、モデルへの疎通リクエストは送らない）。ブラウザーが見つからない場合の理由コードは `AGENT_BROWSER_NOT_FOUND` |
| `GET` | `/api/agent/headless_browser/availability` | サイレントヘッドレスブラウザーの準備状態と理由。設定のみのモデル確認、インストール済みブラウザー確認、および `AGENT_BROWSER_NOT_FOUND` 理由コードは `browser_use/availability` と同じ |
| `GET` | `/api/agent/user_plugin/availability` | プラグインサービス到達性。不可用は `502` |

## タスクと管理

| メソッド | パス | 用途 |
|---|---|---|
| `GET` | `/api/agent/tasks` | タスク一覧。進行中のものと、直近 5 分以内に終了したもの |
| `GET` | `/api/agent/tasks/{task_id}` | タスクを 1 件取得 |
| `POST` | `/api/agent/tasks/{task_id}/cancel` | タスクを 1 件中止。上流 `404` を保持し、リクエスト到達後の応答タイムアウトは `504`。すでに終了したタスクには `success: false` と実際の `status` を返す |
| `GET` | `/api/agent/questions` | 回答・承認待ちの質問を一覧（`{"questions":[...]}`）。Agent Server の `/console/questions` と待機中の `enable_nekopower` カードを統合。プロキシ障害は `502` |
| `POST` | `/api/agent/commissions/{commission_id}/answer` | 待機中の質問・承認にユーザーの回答を送信（`/console/commissions/{id}/answer` へ転送、`enable_nekopower` カードはメインサーバー側で処理）。回答済み・取り下げ・置換済みは `409`（`detail.code: "not_taken"`）、未到達は `502`、結果不明は `504` |
| `POST` | `/api/agent/system_resume` | OS のスリープ復帰・ロック解除シグナル（任意の `{"buffer_seconds": <0..600>}`）を `/nekopower/system_resume` へ転送し、メインサーバーの外部 HTTP プールもリセット。ローカル限定（リモート配備は `501`）。Agent Server へ到達できない場合や拒否された場合でも外側は HTTP `200` と `{"success":true,"agent":{...}}` を返し、失敗詳細は `agent` 内（`agent.success: false` と `status_code` または `error`）に入るため、呼び出し側は `502` を期待せず `agent.success` を確認する必要がある |
| `POST` | `/api/agent/admin/control` | `{"action":"end_all"}` などの管理操作を転送。`end_all` は進行中のタスクをすべて中止する。ローカル限定 |

### タスクオブジェクト

タスクは、NekoPower の台帳にある依頼一件を HUD 向けに表したものです。`GET /api/agent/tasks` は `{"tasks":[...]}` を返します。状態スナップショットの `active_tasks` と WebSocket の `agent_task_update` メッセージにも同じオブジェクトが入ります。

| フィールド | 意味 |
|---|---|
| `id` | 依頼 ID |
| `status` | `queued`、`running`、`waiting_user`、`completed`、`blocked`、`failed`、`cancelled` のいずれか |
| `type` | `user_plugin`（プラグインエントリの直接呼び出し）、`task_agent`（task agent が作業中。画面上では「使い魔」）、`task`（登録済みで担当が未定） |
| `start_time`、`end_time` | ISO タイムスタンプ。`end_time` はタスク終了後に入る |
| `params` | `description`（タイトル）と `instruction`（dispatch された一文）。`user_plugin` のタスクには `plugin_id`、`entry_id`、`plugin_name` も入る |
| `lanlan_name` | タスクの持ち主であるキャラクター |
| `error` | 理由。`failed`、`blocked`、`cancelled` のタスクに入る |
| `question`、`sub_questions` | `question` は `waiting_user` 中に質問・承認の選択肢を保持（それ以外は `null`）。`sub_questions` は子 task agent からの待機中質問（任意） |
| `familiar` | `task_agent` タスクに付く任意の `{"session_id","preset","title","level","leveled","reached"}`。担当の使い魔と、この依頼でレベルが上がったかを表す |
| `progress`、`stage`、`message`、`step`、`step_total` | 直接呼び出したプラグインエントリが報告する進捗（任意） |

`waiting_user` は、ユーザーの回答または承認を待っている状態で、進行中として数えます。`blocked` は、ほかの条件が整わないと続けられず、結果が出ないまま止まった状態です。フィールドは今後追加されることがあります。

## キーボード・マウスと二系統ブラウザーのツール

キーボード・マウス操作（`keyboard_mouse`）、可視ブラウザー操作（`browser`）、サイレントヘッドレスブラウザー操作（`headless_browser`）は三組の組み込みツールで、task agent（画面上では「使い魔」）が一歩ずつ呼び出します。[Agent System](/ja/architecture/agent-system) を参照してください。両系統のブラウザー操作には、このマシンにインストールされている Chromium 系ブラウザー（Chrome、Edge、Brave、Chromium）を使います。アプリケーションにブラウザーは同梱されず、起動時にダウンロードもしません。

| メソッド | パス | 用途 |
|---|---|---|
| `GET` | `/api/agent/builtin/activity` | いま、どのタスクがキーボード・マウスまたは可視ブラウザーを使っているか（サイレントな `headless_browser` は含まない） |
| `POST` | `/api/agent/builtin/stop` | `keyboard_mouse`、`browser`、または `headless_browser` を使っているタスクを中止（`group` 省略時は三組すべて） |
| `GET` | `/api/agent/builtin/browser/settings` | ブラウザーツールがどのブラウザーをどう使うかの設定と、このマシンで見つかったブラウザー |
| `POST` | `/api/agent/builtin/browser/settings` | 上記の設定を変更 |

リモート配備では、この四つはいずれも `501` を返します。

### `GET /api/agent/builtin/activity`

`{"activity":[...]}` を返します。使用中の `keyboard_mouse` または可視 `browser` の占有ごとに 1 件が入り、どちらも使われていなければ空のリストです（`headless_browser` はオーバーレイバナーを出さずに静かに動くため含まれません）。

```json
{"group": "browser", "state": "started", "commission_id": "...", "window": null}
```

| フィールド | 意味 |
|---|---|
| `group` | `keyboard_mouse`（デスクトップ全体）または `browser`（可視ブラウザー） |
| `state` | このレスポンスでは常に `started`。後述の WebSocket メッセージでは `started` または `ended` |
| `commission_id` | その組を占有しているタスク。タスクオブジェクトの `id` と同じ値 |
| `window` | 可視ブラウザーの場合、操作対象のウィンドウが分かった後は `{"browser","pid","window_id","bounds"}`、それまでは `null`。`pid` はそのウィンドウが属するブラウザープロセスで、ブラウザー自身が報告した値です。ブラウザーが報告しない場合はアプリケーションが起動したプロセスになり、それもなければ `null` です。キーボード・マウスでは常に `null` |

プロキシ障害は `502` で、空の `activity` と `error` を返します。

タスクが `keyboard_mouse` または可視 `browser` を使い始めたとき、または使い終えたとき、メインサーバーは同じオブジェクトを WebSocket メッセージ `{"type":"agent_builtin_activity","activity":{...}}` として、接続中のすべてのページへ送ります。一回の使用で `started` が複数回届くことがあります。ブラウザーはタスクの最初の呼び出しで起動するため、ウィンドウが初めて分かったときと、ウィンドウが動いたときに、もう一度送られます。`ended` が送られるのは、task agent の実行が終わったとき、タスクが終了または失敗したとき、ユーザーの回答待ちになったとき、中止されたときです。ページは最新のオブジェクトを `window._agentBuiltinActivity[group]` に保持し、`detail` にそのオブジェクトを入れた `neko-agent-builtin-activity` DOM イベントを発行します。ページ自身は何も描画しません。

### `POST /api/agent/builtin/stop`

ボディ: 任意で `{"group":"keyboard_mouse"}`、`{"group":"browser"}`、または `{"group":"headless_browser"}`。`group` を省くと三組すべてを中止します。レスポンスは `{"success":true,"stopped":["<タスク ID>", ...]}` で、何も使われていなければリストは空です。処理の内容は、その組を占有しているタスクに対する `POST /api/agent/tasks/{task_id}/cancel` と同じです。不明な group は `400`、リクエスト到達後の応答タイムアウトは `504` です。

ボディには `commission_id` も指定できます。この中止がどのタスクを対象にしているかを示す値で、`agent_builtin_activity` メッセージに入っているものです。指定した場合、そのタスクが対象の組を使っているときだけ中止します。別のタスクが使っている組は中止せず、レスポンスに `not_stopped` が加わります。形は `[{"group":"browser","commission_id":"<使っているタスクの ID>"}, ...]` で、該当がなければ空のリストです。中止リクエストは途中で遅れることがあり、届いた時点では元のタスクが終わって別のタスクがその組を使っている場合があります。`commission_id` を付けておけば、その別のタスクを誤って中止しません。`commission_id` を省いた場合、または `null` を指定した場合、動作とレスポンスは変わりません。それ以外で空でない文字列ではない値（空文字列、数値、リストなど）は `400` を返します。

### `GET /api/agent/builtin/browser/settings`

```json
{
  "settings": {"mode": "own_profile", "executable": null, "headless": false},
  "modes": ["own_profile", "attach"],
  "browsers": [{"kind": "chrome", "name": "Google Chrome", "executable": "..."}]
}
```

`browsers` はこのマシンで見つかったブラウザーで、優先して使うものが先頭です。`kind` は `chrome`、`edge`、`brave`、`chromium`、`custom` のいずれかです。

| 設定 | 意味 |
|---|---|
| `mode` | `own_profile`（既定）: ユーザーのブラウザーを、データルート配下の専用プロファイルディレクトリ（`nekopower/browser_profile`）で起動する。使うサイトには、そこで一度ログインすればよい。`attach`: ユーザーが今使っているブラウザーを操作する。Chrome 144 以降が必要で、ユーザー自身が `chrome://inspect/#remote-debugging` でリモートデバッグをオンにし、接続のたびにブラウザー側で許可する |
| `executable` | 自動で見つけたものの代わりに使うブラウザーのパス。`null` なら自動で探す |
| `headless` | ウィンドウを出さずにブラウザーを起動する。`own_profile` のときだけ有効 |

### `POST /api/agent/builtin/browser/settings`

ボディ: `mode`、`executable`、`headless` のうち変更したいもの。省いたフィールドは現在の値のままです。レスポンスは上のオブジェクトに `"success":true` を加えたものです。不明な `mode`、または存在しないファイルを指す `executable` は `400` です。変更は次に起動するブラウザーから有効になり、ブラウザーツールが起動していたブラウザーは閉じられます。保存した設定がそれまでと同じ場合は、そのままです。

## UI ヘルパールート

| メソッド | パス | 境界 |
|---|---|---|
| `GET` | `/api/agent/user_plugin/dashboard` | ローカルプラグイン dashboard へリダイレクト。検証済みの `v` とループバック `yui_opener_origin` を受理 |

Dashboard はブラウザーヘルパーであり、タスク API ではありません。ブラウザーからタスクを送るルートはありません。タスクはメインの対話モデルが `dispatch_task` ツールで任せ、メインサーバーが Agent Server の内部ルート `/nekopower/dispatch` へ転送します。[Agent Server API](/ja/api/agent-server) を参照してください。
