# 古いプラグインを移行する

古いバージョンの N.E.K.O 向けに書かれたプラグインのためのページです。表から古い書き方を探し、新しい書き方に置き換えてください。新しくプラグインを作るなら、[クイックスタート](./quick-start)から始めてください。

古い書き方の多くは `neko-plugin check` で見つかります。

```bash
uv run neko-plugin check my_plugin
```

次にプラグインを起動し、すべてのエントリーを一度ずつ使って、ログに `Deprecated` と `must be 'async def'` がないか確かめてください。ログの開き方は[うまく動かないとき](./cli-reference#when-something-does-not-work)にあります。

## もう動かないもの {#no-longer-works}

ここから直してください。これが残っていると、プラグインが読み込まれないか、その部分が動きません。

| 古い書き方 | 新しい書き方 |
| --- | --- |
| `type = "script"` | [普通のプラグイン](#package-types) |
| `type = "extension"`、`[plugin.host]`、`plugin.sdk.extension` | [ルーターか普通のプラグイン](#package-types) |
| `from plugin._types.result import ...` | `from plugin.sdk.plugin import Err, Ok, Result, SdkError` |
| ただの `def` で書いたエントリー | `async def`。直さないと、呼び出しが毎回 "Entry must be 'async def'" で失敗します |
| ただの `def` で書いた `startup`、`freeze`、`unfreeze` のフック | `async def`。直さないと、フックが動きません |
| `@message(...)` | 実行されません。代わりに[会話](./sdk-reference#conversations)を監視してください |
| `@hook`、`@before_entry`、`@after_entry`、`@around_entry`、`@replace_entry` | 実行されません。コードをエントリーの中に移してください |
| `self.memory` と古い `MemoryClient` | [記憶](#memory) |
| `where_in`、`where_eq`、`where_contains` などの `where_*` メソッド、`get_message_plane_all` | [バスの検索とウォッチャー](#bus-queries-and-watchers) |
| `/api/tools/register` に自分で送る HTTP リクエスト | 403 で拒否されます。[`@llm_tool`](./tool-calling) を使ってください |
| `self.register_music_domains(...)` | `push_message()` で [`media_allowlist_add`](./push-message#play-audio) アクションを送ります |
| `persist_mode = "always"` または `"disabled"` | `"auto"` または `"off"`。[スリープをまたいで残す状態](./storage#state-kept-across-a-freeze)を参照 |

## まだ動くが、直しておくもの {#still-works-but-change-it}

今後のリリースで使えなくなることがあります。

| 古い書き方 | 新しい書き方 |
| --- | --- |
| `message_type`、`content`、`delivery` などを使う `push_message()` | [`push_message` v2](#push-message-v2) |
| `finish()` の `reply=True`、`reply=False` | `delivery="proactive"`、`delivery="silent"` |
| デコレーターがなく、ほかから名前で呼ばれているメソッド | [`@plugin_entry`](./entries) で宣言します |
| `plugin.toml` の `[plugin_runtime]` と、自分のプラグインの設定 | [`config.example.toml`](./storage#settings) に移します |
| `[plugin_checkpoint] freeze_mode` | `[plugin_state] persist_mode` |
| `call_chain.allows()` の `memory.read`、`conversations.read`、`messages.push` | 正式な[権限 ID](./permissions#permission-ids) |

ほかに、一度だけやっておくことが二つあります。

- [`[permissions]`](./permissions) テーブルを追加します。自分の設定に同じ名前のテーブルをすでに使っているなら、そのテーブルの名前を変えてください。
- `plugin.toml` に [`[plugin.sdk]`](./plugin-toml#plugin-sdk) を追加します。

## パッケージの種類 {#package-types}

**script** は、普通のプラグインに変えます。`plugin.toml` に `type = "plugin"` と書くか、`type` を消し、クラスを作ります。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class MyPlugin(NekoPluginBase):
    @plugin_entry(id="run", description="スクリプトがしていた処理を実行します。", llm_result_fields=["summary"])
    async def run(self, **_):
        return Ok({"summary": "スクリプトを実行しました。"})
```

**extension** は、`type = "extension"` と `[plugin.host]` を削除します。そのうえで、どちらかを選びます。

- 拡張していたプラグインも自分で管理しているなら、コードを[ルーター](./router)としてそちらに移します。
- 管理していないなら、独立した普通のプラグインにします。必要なときに[相手のプラグインを呼びます](./sdk-reference#call-another-plugin)。

使っていた名前は `plugin.sdk.plugin` からインポートしてください。

## `push_message` v2 {#push-message-v2}

```python
# 古い書き方
self.push_message(
    message_type="proactive_notification",
    content="ダウンロードが終わりました。",
    delivery="passive",
)

# 新しい書き方
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "ダウンロードが終わりました。"}],
)
```

古いフィールドは `message_type`、`description`、`content`、`binary_data`、`binary_url`、`mime`、`delivery`、`reply`、`unsafe`、`fast_mode` です。どれを使っても `DeprecationWarning` が出ます。それぞれを何に置き換えるかは、[`push_message` の v1 から v2 への移行](/changelog/plugin-push-message-v2)にあります。今の使い方は[メッセージを送る](./push-message)で説明しています。

## バスの検索とウォッチャー {#bus-queries-and-watchers}

| 古い書き方 | 新しい書き方 |
| --- | --- |
| `records.where_eq("type", "plugin_started")` | `records.filter(type="plugin_started")` |
| `records.where_in("source", ["a", "b"])` | `records.where(lambda record: record.source in ("a", "b"))` |
| `records.where_contains("content", "雨")` | `records.where(lambda record: "雨" in (record.content or ""))` |
| `records.where_regex("content", "...")` | `records.filter(content_re="...")`。ほかに `type_re`、`source_re`、`plugin_id_re` |
| `records.where_gt(...)`、`where_ge`、`where_lt`、`where_le` | `records.filter(priority_min=5, since_ts=start, until_ts=end)`、または `where(function)` |
| 二つのリストを `+`、`&`、`-`、`merge()`、`intersection()`、`difference()` で組み合わせる | レコードの ID を使い、自分のコードで処理します |
| `get_message_plane_all(...)` | `await self.bus.messages.get(max_count=...)`。最大 1000 件 |
| `async def` の中の `watcher.start()` | `await asyncio.to_thread(watcher.start)` |

`where(...)` を使ったあとのリストは監視できません。詳しいルールは[メッセージバス](./sdk-reference#message-bus)にあります。

## 記憶 {#memory}

| 古いクライアントで読んでいたもの | 新しい書き方 |
| --- | --- |
| ユーザーが最近言ったこと | `await self.bus.memory.get(bucket_id=character)` |
| キャラクターが覚えていること（文章） | `await self.ctx.query_memory(character, "話題")` |
| キャラクターが覚えていること（リスト） | `await MemoryClient(self.ctx).search(target=MemoryTarget.private(character), query="話題")` |

`character` はキャラクターの名前です。エントリーには [`_ctx["lanlan_name"]`](./entries#what-your-entry-receives) として届きます。新しい `MemoryClient` は `plugin.sdk.plugin` にあります。古いものと同じなのは名前だけです。三つとも権限の宣言が必要です。[記憶](./sdk-reference#memory)を参照してください。
