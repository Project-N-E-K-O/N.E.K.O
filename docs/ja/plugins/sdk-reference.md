# SDK リファレンス

プラグインからインポートできるもの、呼び出せるものをすべて並べ、それぞれの説明ページへのリンクを付けています。後半では、専用のページがない項目を説明します。エラー、実行の進捗、プラグイン間の呼び出し、記憶、会話、メッセージバスです。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry
```

インポート元は `plugin.sdk.plugin` だけにしてください。[アダプター](./advanced)では `plugin.sdk.adapter` も使います。N.E.K.O のそれ以外の部分は、予告なく変わることがあります。

## インポートできるもの {#imports}

| 名前 | 用途 | 詳しい説明 |
| --- | --- | --- |
| `NekoPluginBase`、`neko_plugin` | プラグインのクラス | [クイックスタート](./quick-start) |
| `plugin_entry` | エントリー | [エントリー](./entries) |
| `lifecycle`、`timer_interval`、`custom_event`、`on_event`、`quick_action`、`plugin` | ライフサイクルフック、タイマー、イベント、クイックアクション、短い書き方 | [デコレーター](./decorators) |
| `message`、`hook`、`before_entry`、`after_entry`、`around_entry`、`replace_entry` | 書いてもエラーにはなりませんが、メソッドは呼ばれません | [デコレーター](./decorators#accepted-but-never-run) |
| `PluginRouter` | エントリーを複数のファイルに分ける | [ルーター](./router) |
| `llm_tool`、`LlmToolMeta`、`LlmToolRegisterResult`、`LlmToolUnregisterResult` | キャラクターがチャット中に呼ぶツール | [キャラクターが呼べるツール](./tool-calling) |
| `Ok`、`Err`、`Result`、`unwrap`、`unwrap_or` | 結果 | [結果とエラー](#results-and-errors) |
| `SdkError`、`TransportError` | エラー | [結果とエラー](#results-and-errors) |
| `PermissionDeniedError`、`SystemPermissionDeniedError`、`PermissionState`、`FakePermissions` | 権限 | [権限](./permissions) |
| `PushMessageResult` | `push_message()` の戻り値の型 | [メッセージを送る](./push-message) |
| `ChatCard`、`PluginView`、`CardSubmissionError` | チャットのカード、タスク画面のビュー | [チャットカードとビュー](./chat-cards) |
| `ui` | パネル用の `@ui.context` と `@ui.action` | [Hosted UI](./hosted-ui) |
| `service`、`PluginServiceFacade` | 自前の Web サービス | [ローカル HTTP サービス](./static-ui#local-http-service) |
| `MemoryClient`、`MemoryTarget`、`MemorySubject`、`MemoryHit`、`MemorySearchResult`、`MemoryPersona`、`MemoryPersonaSection`、`MemoryPersonaEntry`、`MemoryError` | 記憶 | [記憶](#memory) |
| `ConversationMessage`、`ReplyOrigin`、`ConversationChange`、`InputSubmission`、`InputSubmittedEvent`、`ReplyDetail`、`ReplyEvent`、`PlaybackDetail`、`InteractionInput`、`InteractionDetail` | 会話の記録の型 | [会話](#conversations) |
| `OsActivitySnapshot`、`get_os_activity_snapshot` | ユーザーが今使っているアプリの種類 | [ユーザーの活動](#user-activity) |
| `tr`、`PluginI18n` | テキストの多言語対応 | [テキストの多言語対応](#text-in-several-languages) |
| `PluginConfig`、`PluginStore`、`Plugins`、`SystemInfo`、`PluginMeta`、`EntryKind` | 型注釈だけに使う型。自分でオブジェクトを作らないでください | |
| `PluginSettings`、`SettingsField` | 自由に使える Pydantic の基底クラス | [設定](./storage#settings) |
| `get_plugin_logger` | プラグインのクラスの外で使うロガー：`get_plugin_logger("my_plugin")` | |

## `self` にあるもの {#on-self}

| メンバー | 内容 | 詳しい説明 |
| --- | --- | --- |
| `self.plugin_id` | プラグインの ID | |
| `self.logger` | プラグインのログに書きます：`self.logger.info("%s 個のファイルを保存しました", count)`。会話の内容はログに書かないでください | |
| `self.config` | 設定 | [設定](./storage#settings) |
| `self.store`、`self.db` | キーバリューストアと SQLite データベース | [設定・データ・ファイル](./storage#key-value-store) |
| `self.state` | N.E.K.O が属性を保存するときに使います。プラグイン側では `__freezable__` に属性名を並べるだけです | [スリープをまたいで残す状態](./storage#state-kept-across-a-freeze) |
| `self.data_path()`、`self.cache_path()`、`self.shared_path()`、`self.shared_path_of()` | ファイルを置くパス | [ファイル](./storage#files) |
| `self.plugin_dir`、`self.storage_dir`、`self.runtime_config_path` | フォルダー。`self.config_dir` は `self.plugin_dir` の別名です | [ファイル](./storage#files) |
| `self.push_message()` | 何かを話したり、表示したりします | [メッセージを送る](./push-message) |
| `self.finish()` | エントリーの戻り値を作ります：`return await self.finish(...)`。`return` を忘れると何も起きません | [`finish()` の届け方](./push-message#finish-delivery-modes) |
| `self.report_status()`、`self.run_update()`、`self.export_push()` | 状態、進捗、ファイル | [状態、進捗、ファイル](#status-progress-and-files) |
| `self.plugins` | ほかのプラグインを呼びます | [ほかのプラグインを呼ぶ](#call-another-plugin) |
| `self.bus` | 会話、プッシュ、呼び出し、フレーム | [会話](#conversations)、[メッセージバス](#message-bus) |
| `self.register_dynamic_entry()`、`unregister_dynamic_entry()`、`enable_entry()`、`disable_entry()`、`is_entry_enabled()`、`list_entries()` | 実行中に追加するエントリー | [動的エントリー](./entries#dynamic-entries-register-at-runtime) |
| `self.include_router()`、`exclude_router()`、`get_router()`、`list_routers()` | ルーター | [ルーター](./router) |
| `self.register_llm_tool()`、`unregister_llm_tool()`、それぞれの `_async` 版、`list_llm_tools()` | 実行中に追加するツール | [実行時に登録する](./tool-calling#register-at-run-time) |
| `self.register_static_ui()`、`self.get_static_ui_config()` | 自前の HTML ページ | [静的ページを登録する](./static-ui#register-a-static-page) |
| `self.service` | 自前の Web サービス | [ローカル HTTP サービス](./static-ui#local-http-service) |
| `self.set_list_actions()`、`register_list_action()`、`clear_list_actions()`、`get_list_actions()` | プラグインのメニューの項目 | [プラグインのメニューに項目を足す](#actions-in-the-plugin-menu) |
| `self.i18n` | プラグインの翻訳 | [テキストの多言語対応](#text-in-several-languages) |
| `self.system_info` | N.E.K.O と Python の情報 | [システム情報](#system-information) |
| `self.metadata` | 常に `{}`。代わりに `await self.config.dump()` を使ってください | |

`__init__` を自分で書くときは、最初に `super().__init__(ctx)` を呼んでください。上のメンバーが使えるのは、そのあとです。

## `self.ctx` にあるもの {#on-self-ctx}

| メンバー | 内容 | 詳しい説明 |
| --- | --- | --- |
| `self.ctx.models.get_client()` | AI モデルを呼びます | [AI モデルを呼ぶ](./models) |
| `self.ctx.images.upload()` | プッシュに使う画像をアップロードします | [画像のアップロード](./push-message#image-upload-ctx-images-upload) |
| `self.ctx.create_card()`、`get_card()`、`create_view()`、`get_view()` | チャットのカード、タスク画面のビュー | [チャットカードとビュー](./chat-cards) |
| `self.ctx.reply_tail` | キャラクターの返信のあとに出す画像 | [返信のあとに画像を出す](./reply-tail) |
| `self.ctx.permissions` | ユーザーが何を許可したか | [権限](./permissions#read-the-state-at-run-time) |
| `self.ctx.call_chain` | どのプラグインを通ってこの呼び出しに来たか | [誰が呼んだか](#who-called-you-ctx-call-chain) |
| `self.ctx.query_memory()` | 記憶を文章で受け取ります | [記憶](#memory) |
| `self.ctx.config_path` | `plugin.toml` のパス | |
| `push_message`、`finish`、`run_update`、`export_push`、`bus`、`logger`、`plugin_id`、`metadata` | `self` にあるものと同じです。[ルーター](./router)ではこちらを使います | |

`self.ctx` には、設定、プラグインの照会、システム設定のメソッドもあります。これらは `self.config`、`self.plugins`、`self.system_info` が内部で使っているものです。`self` のほうを使ってください。

使うのは `self.ctx` で、`__init__` の引数 `ctx` ではありません。引数のほうは別のオブジェクトで、メンバーも違います。`self.ctx` には、キャラクターの名前も実行 ID もありません。どちらも呼び出しと一緒に [`_ctx`](./entries#what-your-entry-receives) で届きます。

## 結果とエラー {#results-and-errors}

結果オブジェクトを返す呼び出しと、例外を送出する呼び出しがあります。初めて使う呼び出しは、先に下の表で確かめてください。

```python
result = await self.store.get("city")
if isinstance(result, Err):
    self.logger.warning("読み込みに失敗しました: %s", result.error)
    return result
city = result.value

city = unwrap(result)              # 値を返す。失敗ならエラーを送出する
city = unwrap_or(result, "京都")    # 値を返す。失敗なら既定値を返す
```

- `Ok` は `.value` を持ちます。`Err` は `.error` を持ち、中身はたいてい `SdkError` です。
- `if result:` は、`Err` のときも真になります。`isinstance(result, Err)` か `result.is_ok()` で判定してください。
- `SdkError` には `.code` と `.details` があります。どちらも `None` のことがあります。`TransportError` と `PermissionDeniedError` は `SdkError` の一種なので、`except SdkError` で一緒に捕まえられます。`CardSubmissionError` は `SdkError` ではありません。
- 自分のエラーは `return Err(SdkError("どの街ですか？"))` のように返します。エントリーが例外を送出しても同じように失敗し、例外の文章が伝わります。[成功と失敗の返し方](./entries#returning-success-and-failure)を参照してください。

### 例外を送出する呼び出し {#which-calls-raise}

| 呼び出し | `await` | 失敗したとき |
| --- | --- | --- |
| `self.plugins.*` | 必要 | `Err` を返します |
| `self.store.*`、`self.db.session()`、`self.db.kv.*` | 必要 | `Err` を返します |
| データベースセッションの `execute()`、`commit()`、`rollback()` | 必要 | `sqlite3.Error` を送出します |
| `self.system_info.*` | 必要 | `Err` を返します |
| `MemoryClient(self.ctx).search()`、`.get_persona()` | 必要 | `Err` を返します |
| `MemoryTarget.*`、`MemorySubject.*` | 不要 | `ValueError` を送出します |
| `self.config.*` | 必要 | `SdkError` を送出します |
| `self.ctx.models.get_client()` | 必要 | `SdkError` を送出します。モデルの呼び出しは `openai.APIError` を送出します |
| `self.bus.conversations_v2.*` と、そのウォッチャーの `start()` | 必要 | `RuntimeError` か `TimeoutError` を送出します |
| `self.bus.messages`、`events`、`lifecycle`、`frames`、`conversations`、`memory` の `get()` | 必要 | `RuntimeError` か `TimeoutError` を送出します |
| バスのウォッチャーの `start()` | **不要** | `RuntimeError` か `TimeoutError` を送出します。[変化を監視する](#watch-for-changes)を参照 |
| `self.ctx.query_memory()` | 必要 | `RuntimeError` か `TimeoutError` を送出します |
| `self.run_update()`、`self.export_push()` | 必要 | `RuntimeError` か `TimeoutError` を送出します。データが大きすぎるときや、形式に合わないときは `ValueError` です |
| `self.ctx.images.upload()` | 必要 | `RuntimeError` か `TimeoutError` を送出します。画像が大きすぎるときは `ValueError`、画像ではないデータなら `OSError` です |
| `self.ctx.create_card()`、`create_view()` と、その結果の `update()`、`close()` | 必要 | `CardSubmissionError` を送出します |
| `self.push_message()` | **不要** | `{"submitted": False, "reason": ...}` を返します。`await` は付けないでください。付けると、メッセージを送ったあとで例外になります |
| `self.finish()` | 必要 | データが[宣言したフィールド](./entries#controlling-what-the-ai-sees)に合わないと `ValueError` を送出します |
| `self.register_llm_tool_async()`、`unregister_llm_tool_async()` | 必要 | `ok` と `error` を持つ dict を返します。例外になるのは、引数の誤りと名前の重複だけです |
| `self.shared_path()`、`self.shared_path_of()` | 不要 | `SdkError` を送出します |
| `self.register_static_ui()` | 不要 | `False` を返します |
| `self.report_status()` | 不要 | ログに書くだけです |
| `get_os_activity_snapshot()` | 必要 | データのないスナップショットを返します |

引数が間違っていると、`ValueError` や `TypeError` も送出されます。`SdkError` と `CardSubmissionError` は `RuntimeError` でもあります。ここに挙げたエラーの多くには `code` があります。`getattr(error, "code", None)` で読んでください。

## 状態、進捗、ファイル {#status-progress-and-files}

### `report_status(status)` {#report-status-status}

プラグイン全体の状態を設定します。ほかのプラグインからは `self.plugins.list()` で見えます。

```python
self.report_status({"status": "syncing", "files": 12})
```

呼ぶたびに dict 全体が置き換わります。`status` の文字列を必ず入れてください。ないと、ほかのプラグインからは `unknown` に見えます。

### `run_update(...)` {#run-update}

現在の実行の進捗を知らせます。「実行」とは、N.E.K.O が記録を残す、一回のエントリー呼び出しのことです。ユーザーは**開発者センター > 実行履歴**で確認できます。

```python
for index, page in enumerate(pages, start=1):
    await self.run_update(progress=index / len(pages), step=index, step_total=len(pages))
    await self._import_page(page)
```

| 引数（すべて省略可） | 制限 |
| --- | --- |
| `progress` | `0.0` から `1.0` までの割合。`50` は拒否されます |
| `step`、`step_total` | 整数。`step` が `step_total` を超えてはいけません |
| `stage` | 128 文字まで |
| `message` | 512 文字まで |
| `eta_seconds` | 負の数は不可 |
| `metrics` | dict |
| `run_id` | 既定は現在の実行 |
| `timeout` | 既定は `5.0` 秒 |

`ok`、`applied`、`run_id`、`status`、`updated_at` を持つ dict を返します。

すべての呼び出しが「実行」になるわけではありません。`run_update()` と `export_push()` が使えるかどうかは、エントリーの起動元で決まります。

| エントリーの起動元 | 二つのメソッドの動作 |
| --- | --- |
| Agent、プラグイン管理画面、[チャットのツールバー](./decorators#quick-action)、[自前の HTML ページ](./static-ui#call-your-plugin-from-the-page) | 使えます |
| [パネル](./hosted-ui)、[カード](./chat-cards)のボタン | `RuntimeError` を送出します（"run not found"） |
| タイマー、ライフサイクルフック、チャットツール、ほかのプラグイン | `RuntimeError` を送出します（"run_id is required"） |

エントリーの起動元がいくつもある場合は、エラーを捕まえて、進捗なしで処理を続けてください。

### `export_push(...)` {#export-push}

文章、JSON データ、ファイルを現在の実行に添付します。ユーザーは、その実行の出力から開けます。Agent は読みません。キャラクターに伝えたいことは、エントリーの戻り値に入れてください。

```python
await self.export_push(
    export_type="text", text=report, label="レポート", delivery="silent"
)
await self.export_push(
    export_type="binary", binary_data=png, mime="image/png", label="グラフ", delivery="silent"
)
```

`delivery="silent"` は必ず付けてください。付けないと、`llm_result_fields` を宣言したエントリーでは `ValueError` になります。付けなくてもよいのは、宣言したフィールドがすべてそろった JSON を渡すときだけです。

| `export_type` | 必須の引数 |
| --- | --- |
| `"text"` | `text` |
| `"json"` | `json_data` |
| `"url"` | `url` |
| `"binary"` | `binary_data`。最大 256 KiB。`mime` も付けてください |
| `"binary_url"` | `binary_url`。`mime` も付けてください |

省略できる引数は `label`、`description`、`metadata`、`run_id`、`timeout=5.0` です。`{"export_item_id": ...}` を返します。使える起動元は [`run_update()`](#run-update) と同じです。

## ほかのプラグインを呼ぶ {#call-another-plugin}

```python
result = await self.plugins.call_entry("weather:forecast", {"city": "京都"}, timeout=20)
if isinstance(result, Err):
    self.logger.warning("天気の呼び出しに失敗しました: %s", result.error.code)
    return Err(SdkError("天気プラグインから返事がありませんでした"))
forecast = result.value
```

メソッドはすべて `async` で、[`Result`](#results-and-errors) を返します。

| メソッド | `Ok` の値 |
| --- | --- |
| `call_entry("plugin:entry", params=None, timeout=10.0)` | エントリーが返したもの |
| `call_entry_json("plugin:entry", args=None, timeout=10.0)` | 上と同じ。ただし、dict でも `None` でもなければ `Err` |
| `call_event("plugin:event_type:event_id", params=None, timeout=10.0)`、`call_event_json(...)` | [カスタムイベント](./decorators#custom-event)に対して、上の二つと同じことをします |
| `call(plugin_id=, event_type=, event_id=, params=None, timeout=10.0)` | 上と同じ。三つの部分を別々に渡します |
| `list(enabled=None, timeout=5.0)` | dict のリスト：`plugin_id`、`name`、`description`、`version`、`sdk_version`、`status`、`enabled`。`enabled=True` か `False` を渡すと、当てはまるプラグインだけ |
| `list_ids(enabled=None, timeout=5.0)` | 上と同じ。ID だけのリスト |
| `get(plugin_id, timeout=5.0)` | そのプラグインの dict、または `None` |
| `exists(plugin_id, timeout=5.0)` | インストール済みなら `True`。無効になっていることもあります |
| `require(plugin_id, timeout=5.0)` | dict。インストールされていなければ `Err` |
| `require_enabled(plugin_id, timeout=5.0)` | 上と同じ。プラグインが無効なときも `Err` |

`timeout` はキーワード引数で渡してください。

- **値**：相手のエントリーが `Ok(data)` を返すと、`data` が届きます。`self.finish(data=...)` を返すと、`finish()` が作ったオブジェクトが丸ごと届き、データは `result.value["data"]` に入っています。
- **時間**：何を渡しても、一回の呼び出しは最長 60 秒です。エントリーの中では、自分のエントリーの時間が切れたときにも終わります。もっと長くかかる処理では、相手のエントリーがすぐに結果を返し、残りはあとで知らせるようにします。
- **待機**：[オンデマンドで起動する](./runtime-model#start-on-demand)プラグインは、呼び出されると起動します。
- **有効でも、動いているとは限りません**：今動いているかどうかは `status` でわかります。呼び出しが届くまでに変わることもあるので、呼び出しのエラーは必ず処理してください。

| `result.error.code` | 意味 |
| --- | --- |
| `PLUGIN_NOT_FOUND` | インストールされていないか、オフになっています |
| `PLUGIN_NOT_READY`、`PLUGIN_UNAVAILABLE` | クラッシュした、ちょうどスリープに入るところだった、呼び出し中に停止した、のどれかです。時間をおいて試してください |
| `PLUGIN_EXECUTION_FAILED` | エントリーが `Err` を返した、例外を送出した、存在しない、のどれかです。理由はメッセージに入っています。相手のプラグインが付けた `code` は渡されません |
| `PLUGIN_OUTPUT_SCHEMA_VIOLATION` | 結果が[出力契約](./entries#output-contract)に反しています |
| `DEADLINE_EXCEEDED` | 時間切れ |
| `BUSY` | 同時の呼び出しが多すぎます |
| `CALL_DEPTH_EXCEEDED` | プラグインからプラグインへの呼び出しが、16 段を超えて重なりました。たいていは、プラグイン同士が循環して呼び合っています |
| `PLUGIN_PERMISSION_DENIED` | ユーザーが[権限](./permissions#handle-a-refusal)を拒否しました |
| `None` | 呼び方が間違っています。参照が `plugin:entry` の形ではない、`timeout` が 0 以下、`_json` 付きの呼び出しが dict 以外を受け取った、のどれかです |
| その他のコード | 呼び出しが相手に届きませんでした |

### 誰が呼んだか：`ctx.call_chain` {#who-called-you-ctx-call-chain}

```python
chain = self.ctx.call_chain
chain.callers        # ここまでに通ったプラグインの ID。最初のものが先頭。なければ ()
chain.origin.kind    # "run"、"chat_tool"、"chat_hook"、"ui_action"、"plugin_self"、"system" のどれか
chain.origin.ref     # 実行 ID などの ID、または None
chain.depth          # 自分より前の段数
for hop in chain.hops:  # すべての段。最後が自分のプラグイン
    self.logger.info("%s %s", hop.plugin_id, hop.event_id)
```

- `None` になることはありません。タイマーなど、呼び出しの外では、自分のプラグインだけが入っています。
- `chain.allows("plugin_sdk.main_agent.memory:read")` は、呼び出しチェーン上のすべてのプラグインがこの[権限](./permissions)を持っているかを返します。これは目安で、最終的な判定ではありません。情報がないときも `False` になります。そのときは `chain.rights_known` も `False` です。
- `asyncio.to_thread` ではチェーンが引き継がれます。自分で作ったスレッドやエグゼキューターでは失われ、そこからの要求は自分のプラグインだけが出したものとして扱われます。引き継ぐには、エントリーの中で `context = contextvars.copy_context()` を呼び、`threading.Thread(target=context.run, args=(work,))` でスレッドを始めます。
- チェーンは呼び出しと一緒に終わります。エントリーが値を返したあとも続くバックグラウンドタスクからは、自分のプラグインしか見えません。

## 記憶 {#memory}

記憶は、ユーザーの個人的なデータです。[`[permissions]`](./permissions) で `plugin_sdk.main_agent.memory:read` を宣言し、読んだ内容は絶対にログに書かないでください。

| 知りたいこと | 使うもの |
| --- | --- |
| ある話題についてキャラクターが覚えていること（リスト） | `MemoryClient(self.ctx).search()` |
| 同じ内容を、そのままプロンプトに入れられる文章で | `self.ctx.query_memory()` |
| 過去一時間にユーザーが言ったこと | `self.bus.memory.get()` |

```toml
# plugin.toml
[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "以前キャラクターに話したことを調べます" }
```

```python
from plugin.sdk.plugin import (
    Err,
    MemoryClient,
    MemoryTarget,
    NekoPluginBase,
    Ok,
    SdkError,
    neko_plugin,
    plugin_entry,
)


@neko_plugin
class RecallPlugin(NekoPluginBase):
    @plugin_entry(
        id="recall",
        description="ある話題について、キャラクターが覚えていることを調べます。",
        llm_result_fields=["memories"],
    )
    async def recall(self, topic: str, _ctx: dict | None = None, **_):
        character = (_ctx or {}).get("lanlan_name")
        if not character:
            return Err(SdkError("キャラクターから頼まれたときだけ使えます"))
        found = await MemoryClient(self.ctx).search(
            target=MemoryTarget.private(character),
            query=topic,
        )
        if isinstance(found, Err):
            return found
        memories = "\n".join(hit.text for hit in found.value.items)
        return Ok({"memories": memories or "何も見つかりませんでした。"})
```

### `MemoryClient` {#memoryclient}

`await search(*, target, query=None, time=None, language=None, budget_ms=None, timeout=5.0)`

- `query` と `time` のどちらか、または両方を渡します。`time` は年、月、日、時、または範囲で、`"2026"`、`"2026-05"`、`"2026-05-01"`、`"2026-05-01T14"`、`"2026-05-01/2026-05-07"` のように書きます。読み取れない値だと `query` だけが使われます。そのとき `query` もなければ、空のリストが返ります。
- `budget_ms` は検索にかける時間の上限です。使い切ると、キーワード検索の結果だけが返ります。
- `language` は `"en"` のようなコードです。省略すると、キャラクターの言語が使われます。
- `Ok` には `MemorySearchResult` が入っていて、`items`、`candidates_total`、`elapsed_ms` を持ちます。各項目は `MemoryHit` で、`id`、`text`、`kind`、`entity`、`subject`、`retrieval_score`、`created_at`、`event_start_at`、`event_end_at` を持ちます。

`await get_persona(*, target, timeout=5.0)`

- `Ok` には `MemoryPersona` が入っています。`sections` の各要素は `entity` と `entries` を持ち、`entries` の各項目は `id`、`text`、`source`、`protected`、`suppressed` を持ちます。
- `MemoryTarget.private()` のターゲットだけで使えます。

| ターゲット | 誰についての記憶か |
| --- | --- |
| `MemoryTarget.private(character)` | キャラクターとユーザー |
| `MemoryTarget.scoped(character, [subject, ...])` | グループチャットに関する対象。一つから八つまで：`MemorySubject.group_chat(platform, conversation_id)`、`MemorySubject.participant(platform, actor_id)`、`MemorySubject.group_participant(platform, conversation_id, actor_id)` |

| `error.code` | 意味 |
| --- | --- |
| `INVALID_ARGUMENT` | 引数が間違っているか、`query` も `time` もありません |
| `CAPABILITY_UNAVAILABLE` | できない操作です。たとえば、グループに対する `get_persona()` |
| `MEMORY_NOT_READY`、`MEMORY_UNAVAILABLE` | 記憶の機能がまだ起動中か、動いていません |
| `MEMORY_TIMEOUT` | 時間切れ |
| `BUSY` | 記憶への同時の要求が多すぎます |
| `PLUGIN_PERMISSION_DENIED` | ユーザーが拒否しました。[拒否に対処する](./permissions#handle-a-refusal)を参照 |
| `MEMORY_REQUEST_TOO_LARGE`、`MEMORY_RESPONSE_TOO_LARGE` | 1 MiB を超えました |
| `MEMORY_` で始まるほかのコード | 読み取りに失敗しました |

### `query_memory` {#query-memory}

```python
answer = await self.ctx.query_memory(character, "好きな食べ物", timeout=5.0)
text = answer["result"]
```

最初の引数はキャラクターの名前です（SDK での引数名は `bucket_id` です）。`text` は番号付きのリストで、キャラクターのプロンプトの言語で書かれています。当てはまるものがなければ `""` です。エラーには `MEMORY_QUERY_NOT_READY` や `MEMORY_QUERY_UNAVAILABLE` のような `code` があります。

### ユーザーの最近の言葉 {#recent-words-of-the-user}

```python
records = await self.bus.memory.get(bucket_id=character, limit=20)
words = [record.payload["content"] for record in records]
```

- `bucket_id` はキャラクターの名前です。`"default"` にすると、すべてのキャラクターが対象になります。
- `bucket_id` ごとに、過去一時間の入力を最新の 200 件まで保持します。文字で打ったものも、声で話したものも含みます。受け取れるのは新しいほうから `limit` 件で、いちばん新しいものが最後に並びます。N.E.K.O を閉じると何も残りません。
- レコードにあるのは `payload` だけです。中身は `content`、`lanlan`（キャラクター）、`is_voice`、`_ts`（Unix 時刻）、`event_id`、`type`、`source` を持つ dict です。

これはキャラクターの長期記憶ではありません。新しいメッセージに反応したいときは[会話](#conversations)を使ってください。

## 会話 {#conversations}

`self.bus.conversations_v2` で、話された内容を読んだり、新しい発言があったときに通知を受け取ったりできます。`plugin_sdk.main_agent.conversations:read` を宣言してください。ウォッチャーは、ユーザーがプラグインを使っていない間も動くので、`background = true` が必要です。

```toml
[permissions.ask."plugin_sdk.main_agent.conversations:read"]
reason = "あなたが送ったメッセージの数を数えます"
background = true
background_reason = "メッセージが届くのは、プラグインを使っているときではなく、チャットをしているときだからです"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class MessageCounterPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.count = 0
        self._watcher = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        watcher = self.bus.conversations_v2.watch(role="user")

        @watcher.subscribe(on="record")
        async def on_message(message):
            self.count += 1

        await watcher.start()
        self._watcher = watcher

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._watcher is not None:
            await self._watcher.stop()

    @plugin_entry(
        id="message_count",
        description="プラグインが起動してからユーザーが送ったメッセージの数を答えます。",
        llm_result_fields=["count"],
    )
    async def message_count(self, **_):
        return Ok({"count": self.count})
```

### メッセージを読む {#read-messages}

読めるのは、N.E.K.O を起動してからのメッセージだけです。

| メソッド | 戻り値 |
| --- | --- |
| `await get(*, character=None, role=None, kind=None, input_source=None, origin_kind=None, max_count=50, order="asc", since_ts=None, timeout=5.0)` | `ConversationMessage` のリスト。最大 1000 件。`order="desc"` で新しい順になります |
| `await get_message(message_id, *, timeout=5.0)` | そのメッセージ、または `None` |
| `await get_reply(reply_id, *, timeout=5.0)` | `ReplyDetail`、または `None`。約 10 分間残ります |
| `await get_interaction(input_id, *, timeout=5.0)` | `input` と `replies` を持つ `InteractionDetail`、または `None`。ユーザーの入力一つと、それへの返信をまとめたものです。約 10 分間残ります |

`ConversationMessage` には次のフィールドがあります。

| フィールド | 値 |
| --- | --- |
| `id` | メッセージの ID |
| `character` | キャラクターの名前 |
| `role` | `"user"`、`"assistant"`、`"instruction"`（キャラクターに話をさせるための、画面に出ない文章）、`"unknown"` のどれか |
| `kind` | たとえば `"user_message"`、`"assistant_message"`、`"proactive_reply"`、`"proactive_instruction"` |
| `text` | 文章、または `None` |
| `input_source` | ユーザーのメッセージなら `"text"` か `"voice"`、それ以外は `"unknown"` |
| `input_id`、`reply_id` | 入力とその返信の対応を示します。`None` のこともあります |
| `origin` | 返信がどこから来たか（`kind`、`is_proactive`、`plugin_id`、`task_id`）、または `None` |
| `observed_at`、`occurred_at` | 秒単位の Unix 時刻。`occurred_at` は `None` のこともあります |

### 新しいメッセージを追う {#follow-new-messages}

`watch(*, character=None, role=None, kind=None, input_source=None, origin_kind=None, view_limit=None)` はウォッチャーを返します。先にコールバックを登録し、それから `await watcher.start()` を呼びます。終えるときは `await watcher.stop()` です。

| `subscribe(on=...)` | いつ | コールバックが受け取るもの |
| --- | --- | --- |
| `"record"` | 新しいメッセージが来たとき | `ConversationMessage` |
| `"message.updated"` | メッセージが訂正されたとき | `ConversationMessage` |
| `"change"` | 開始時に一度、その後は最新のメッセージ（`view_limit` 件。既定は 50）が変わるたび | `current`、`added`、`updated`、`removed` と、`"initial"` か `"update"` が入る `reason` を持つ `ConversationChange` |
| `"input.submitted"` | ユーザーが何か送ったとき。キャラクターはまだ答えていません | `InputSubmittedEvent`。その `submission` は `id`、`character`、`text`、`input_source`、`observed_at` を持ちます |
| `"reply.started"`、`"reply.updated"`、`"reply.closed"` | キャラクターの返信が始まったとき、変わったとき、終わったとき | `ReplyEvent`。その `reply` は `ReplyDetail` で、`id`、`input_id`、`text`、`text_state`、`close_reason`、`playbacks` などを持ちます |
| `"playback.started"`、`"playback.stopped"` | キャラクターの声が始まったとき、止まったとき | `reply_id`、`state`、`stop_reason` などを持つ `PlaybackDetail` |

- コールバックは `def` でも `async def` でもかまいません。中で例外が出てもログに残るだけで、ウォッチャーは止まりません。
- 一つのコールバックは、イベントを順番に処理します。遅すぎると、待っているイベントが古いものから捨てられます。その数は `watcher.dropped` でわかります。
- `start()` のあとで `subscribe()` を呼ぶと `RuntimeError` になります。イベントに合わない絞り込み条件は `ValueError` になります。たとえば `role="user"` と `"reply.started"` の組み合わせです。
- 停止中やスリープ中のプラグインには何も届きません。

## メッセージバス {#message-bus}

`self.bus` では、N.E.K.O のほかの部分が何をしているかもわかります。できるのは読むことと監視することです。何かを送りたいときは、[`push_message`](./push-message) を使うか、[ほかのプラグインを呼んで](#call-another-plugin)ください。

| `self.bus.` | 内容 | `type`、`timestamp`、`plugin_id` 以外のフィールド |
| --- | --- | --- |
| `messages` | プラグインが `push_message` で送ったもの | `content`（テキストの部分、または `None`）、`source`、`priority`、`metadata`、`message_id` |
| `events` | Agent、プラグイン管理画面、チャットのツールバー、HTML ページからのエントリー呼び出し。パネルやほかのプラグインからの呼び出しは入りません。`type` は `"plugin_triggered"` です | `entry_id`、`args`、`event_id` |
| `lifecycle` | プラグインの起動と停止。`type` は、たとえば `"plugin_started"`、`"plugin_stopped"`、`"plugin_idle_frozen"`、`"plugin_deleted"` | `lifecycle_id`、`detail`（一部のイベントに付く追加情報の dict。なければ `None`） |
| `frames` | 最近 AI モデルに送られた画像 | [フレーム](#frames)を参照 |
| `conversations` | [会話](#conversations)の古い形 | `conversations_v2` を使ってください |

```python
records = await self.bus.lifecycle.get(max_count=50)
started = records.filter(type="plugin_started").sort(by="timestamp", reverse=True).limit(10)
names = [record.plugin_id for record in started]
```

`await get(plugin_id=None, max_count=50, since_ts=None, timeout=5.0)` は、新しいほうから `max_count` 件のレコードをリストで返します。上限は 1000 件です。並び順は引数によって変わるので、順番が大事なら `sort()` を使ってください。N.E.K.O を閉じると何も残りません。リストでは次の操作ができます。

- `filter(type=..., plugin_id=..., source=..., kind=..., priority_min=..., since_ts=..., until_ts=...)`。時刻は秒単位の Unix 時刻です。`type`、`plugin_id`、`source`、`kind` は、`type_re="^plugin_st"` のように `_re` を付けると正規表現になります。`content_re` は内容を検索します。
- `filter(function)` か `where(function)`。それ以外の条件に使います。
- `sort(by="timestamp", reverse=True)`、`limit(10)`、`count()`、`dump()`、`for record in records`、`records[0]`。

`messages`、`events`、`lifecycle`、`frames` に権限は要りません。どのプラグインでも読めます。個人的な内容が入っていることもあります。プラグインで読む場合は、説明文にそう書いてください。

### 変化を監視する {#watch-for-changes}

監視できるのは `messages`、`events`、`lifecycle` だけです。

```python
import asyncio

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class StartLogPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.started = []
        self._watcher = None

    @lifecycle(id="startup")
    async def startup(self, **_):
        records = await self.bus.lifecycle.get(max_count=50)
        watcher = records.filter(type="plugin_started").watch()

        @watcher.subscribe(on="add")
        def on_started(delta):
            self.started.extend(record.plugin_id for record in delta.added)

        await asyncio.to_thread(watcher.start)
        self._watcher = watcher

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        if self._watcher is not None:
            await asyncio.to_thread(self._watcher.stop)

    @plugin_entry(
        id="started_plugins",
        description="このプラグインよりあとに起動したプラグインを一覧にします。",
        llm_result_fields=["plugins"],
    )
    async def started_plugins(self, **_):
        return Ok({"plugins": ", ".join(self.started) or "なし"})
```

- **`start()` と `stop()` はブロッキング呼び出しです**。必ず `asyncio.to_thread` で実行してください。`async def` の中で直接呼ぶと、`start()` は `RuntimeError` になります。
- リストは、`get()`、上に挙げた引数の `filter()`、`sort(by=...)`、`limit()` だけで作ってください。`filter(function)`、`where(...)`、`sort(key=...)` のあとで `watch()` を呼ぶと `TypeError` になります。
- `on` は `"add"`、`"del"`、`"change"` のどれかです。`"change"` は、追加と削除のどちらでも呼ばれます。
- コールバックは普通の関数にしてください。`async def` で書いても `await` されません。コールバックはイベントループ上で動くので、短く済ませてください。中で出た例外は、ログにも残らず消えます。
- `delta.added` には新しいレコード、`delta.current` にはリスト全体が入ります。

### フレーム {#frames}

`self.bus.frames` には、AI モデルが最近受け取った画像が数枚入っています。既定は 4 枚です。新しい画像を要求することはできません。

```python
frames = await self.bus.frames.get(max_count=4)
latest = frames.sort(by="timestamp", reverse=True).limit(1)
```

| フィールド | 値 |
| --- | --- |
| `frame_id` | ID。すでに見たフレームを飛ばすのに使います |
| `image_base64`、`mime` | 画像。たいていは JPEG |
| `source` | `screen`、`camera`、`user`、`plugin`、`callback`、`proactive`、`unknown` のどれか |
| `captured_at` | 秒単位の Unix 時刻 |
| `lanlan_name`、`turn_id`、`generation` | キャラクターと、会話のどこで送られたか |
| `metadata` | ツールが返した画像なら `{"tool_name": ...}` |

- どのフレームも、抜けていることがあります。全部見られることも、同じものをもう一度取り出せることも、当てにしないでください。
- テキストチャットでは、ユーザーが共有したものはすべて `source` が `user` になります。画面、カメラ、送った画像のどれでも同じです。音声チャットでは `screen` と `camera` が区別されます。
- `plugin` は、プラグインがモデルに渡した画像という意味です。ユーザーが見ているものを示すわけではありません。

## テキストの多言語対応 {#text-in-several-languages}

[`[plugin.i18n]`](./plugin-toml#plugin-i18n) を設定し、言語ごとの JSON ファイルをフォルダーに置きます。テキストの使い方は二通りあります。

| | `tr("greeting", default="こんにちは")` | `self.i18n.t("greeting", name="Alice")` |
| --- | --- | --- |
| 使う場所 | デコレーターと `ui` のラベル：名前、説明、ボタン | 自分のコードの中 |
| 言語 | ユーザーの言語 | `locale=` で渡した言語。省略するとプラグインの `default_locale` |
| 戻り値 | N.E.K.O があとでテキストに置き換える参照 | 完成したテキスト |

`self.i18n.t()` は、ユーザーの言語を知りません。`locale`、`default_locale`、`en` の順に探します。最初の二つは、基本言語でも探します（`fr-CA` なら `fr`）。中国語の場合は、どの種類でも `zh-CN` も試します。どれにも見つからなければ、`default=` の値か、キーそのものが返ります。テキストの中の `{name}` は、引数 `name` の値に置き換わります。

## プラグインのメニューに項目を足す {#actions-in-the-plugin-menu}

プラグインのカードのメニューと、プラグインのページの**その他**に項目を追加します。`startup` で呼んでください。

```python
self.register_list_action({
    "id": "manual",
    "kind": "url",
    "label": {"en": "Open the manual", "ja": "説明書を開く"},
    "target": "https://example.com/manual",
})
```

| キー | 値 |
| --- | --- |
| `id` | 必須。同じ ID で登録すると、前の項目と置き換わります |
| `kind` | `"url"`：Web のアドレス。`"ui"`：自前の[静的ページ](./static-ui)、`/plugin/{plugin_id}/ui/`。`"route"`：プラグイン管理画面のページ。必ず指定してください。`kind` がない項目や、知らない `kind` の項目は、何の知らせもなく捨てられます |
| `target` | アドレス。`{plugin_id}` は実際の ID に置き換わります。`"route"` では `/` で始めてください |
| `label` | 文字列、`tr(...)`、または言語ごとのテキストを入れた dict |
| `open_in` | `"new_tab"`（既定）か `"same_tab"`。`"same_tab"` は、静的ページなど N.E.K.O 自身のページでだけ使えます |
| `confirm_message` | 実行前にユーザーに確認する文章。文字列、または言語ごとのテキスト |
| `danger`、`disabled`、`requires_running` | `True` か `False` |

`set_list_actions([...])` はすべての項目を置き換えます。`clear_list_actions()` はすべて削除します。

## システム情報 {#system-information}

診断用です。三つとも `async` で、[`Result`](#results-and-errors) を返します。

| `self.system_info` のメソッド | `Ok` の値 |
| --- | --- |
| `get_python_env()` | `python`（バージョン、パス）と `os`（システム、リリース、アーキテクチャ）を持つ dict |
| `get_server_settings(timeout=5.0)` | プラグインシステムの設定。キューの大きさや時間の制限など |
| `get_system_config(timeout=5.0)` | 同じ内容。`{"config": ...}` の中に入っています |

## ユーザーの活動 {#user-activity}

```python
from plugin.sdk.plugin import get_os_activity_snapshot

snapshot = await get_os_activity_snapshot(self.plugin_id)
busy = snapshot.privacy_state == "visible" and snapshot.foreground_category == "gaming"
```

| フィールド | 値 |
| --- | --- |
| `privacy_state` | `"visible"`、`"private"`（プライバシーモードがオン、またはプライベートなアプリが前面にある）、`"unavailable"`（このシステムでは調べられない）のどれか |
| `foreground_category` | `gaming`、`work`、`entertainment`、`communication`、`own_app`、`private`、`unknown`、または `None` |
| `system_idle_seconds` | キーボードもマウスも使われていない秒数、または `None` |
| `os_signals_available` | ほかの値が空なら `False` |

ウィンドウのタイトルやプログラムの名前は手に入りません。**`"private"` が返る前提で作ってください**。ユーザーが**プライバシーモード**をオフにするまで、この値のままです。この情報がなくても動くプラグインにしてください。
