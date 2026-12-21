# デコレーター

デコレーターは、プラグインのメソッドをいつ実行するかを N.E.K.O に伝えるものです。このページでは、起動時、終了時、設定が変わったとき、一定の間隔で動くコードを扱います。デコレーターはすべて `plugin.sdk.plugin` からインポートします。下の例は、`config.example.toml` のテーブル `[tea]` にある[設定](./storage#settings) `brew_minutes` を読みます。

```python
from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin, timer_interval


@neko_plugin
class TeaPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.brew_minutes = 3
        self.cups = 0

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        self.brew_minutes = await self.config.get_int("tea.brew_minutes", 3)

    @lifecycle(id="config_change")
    async def on_config_change(self, old_config, new_config, mode, **_):
        self.brew_minutes = new_config.get("tea", {}).get("brew_minutes", 3)

    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        self.logger.info("停止しました。いれたお茶は %d 杯です", self.cups)

    @timer_interval(id="report", seconds=300)
    async def report(self, **_):
        self.report_status({"status": "ready", "cups": self.cups})
```

| デコレーター | 使いどころ | 説明のあるページ |
|---|---|---|
| `@neko_plugin` | プラグインのクラスに付ける目印。上の例のとおり必須 | このページ |
| `@plugin_entry` | ユーザー、Agent、ほかのプラグインが呼び出せる機能 | [エントリー](./entries) |
| `@llm_tool` | キャラクターが会話中に呼び出すツール | [キャラクターが呼べるツール](./tool-calling) |
| `@ui.context`、`@ui.action` | パネルのデータとボタン | [Hosted UI](./hosted-ui) |
| `@lifecycle` | 起動、停止、設定の変更、スリープ | [下](#lifecycle) |
| `@timer_interval` | 数秒おき、数分おきに行う処理 | [下](#timer-interval) |
| `@custom_event` | ほかのプラグインだけが使える呼び出し口 | [下](#custom-event) |
| `@quick_action` | チャットのツールバーに出すボタン | [下](#quick-action) |

`@plugin_entry`、`@lifecycle`、`@timer_interval`、`@custom_event` には、共通のルールが二つあります。

- メソッド名を `_` で始めないでください。そういうメソッドは、何の知らせもなく無視されます。
- 同じデコレーターの中で、同じ `id` を二度使わないでください。二つのメソッドの `id` が重なると、動くのは片方だけです。これも何の知らせもありません。

書いても何もしないデコレーターもあります。[書いても実行されないもの](#accepted-but-never-run)を参照してください。

## @lifecycle {#lifecycle}

| `id` | 実行されるとき | 書き方 | 例外が出たとき |
|---|---|---|---|
| `startup` | 起動のたび。`__init__` のあと、エントリーやタイマーより前 | `async def` | プラグインは動きますが、起動に問題があったと表示されます。[ほかの扱いに変える](./runtime-model#start)こともできます |
| `shutdown` | 停止のたび。停止、リロード、スリープに入るとき、N.E.K.O の終了時。クラッシュのあとは当てにしないでください | `async def` か `def` | ログに残ります |
| `config_change` | 動いているプラグインに新しい設定が送られたとき | `async def` か `def` | ユーザーにエラーが表示されます |
| `can_freeze` | プラグインをスリープさせる前 | `async def` か `def`。普通の `def` はスレッドで動きます | プラグインは起きたままです |
| `freeze` | スリープに入る直前 | `async def` | プラグインは起きたままです |
| `unfreeze` | 保存した状態が復元されたとき、`startup` のあと | `async def` | ログに残ります |

- `async def` が必要なところに普通の `def` を書くと、まったく実行されません。ログには `Lifecycle handler 'startup' must be 'async def'` と出ます。
- 戻り値が使われるのは `can_freeze` だけです。`startup` から `Err(...)` を返しても、失敗したことは伝わりません。例外を送出してください。
- `startup` に使える時間は約 10 秒、`shutdown` は約 1.5 秒です。[タイムアウト](./runtime-model#timeouts)を参照してください。
- `startup`、エントリー、`shutdown` は、それぞれ別のイベントループで動くことがあります。一方で開いた HTTP セッションを、もう一方で使わないでください。[イベントループ](./runtime-model#event-loops-and-blocking-calls)を参照してください。

### 設定が変わったとき {#when-settings-change}

`config_change` が実行されるのは、動いているプラグインの設定をユーザーが保存し、続けて**ホットアップデート**を押したときです。保存しただけでは呼ばれません。このハンドラーがなくても `self.config` は新しい値になりますが、ユーザーはプラグインのリロードを求められます。

| 引数 | 値 |
|---|---|
| `old_config`、`new_config` | 変更前と変更後のすべての設定。dict で渡されます |
| `mode` | **ホットアップデート**のあとは `"sync"`。HTTP API を呼ぶプログラムは、`"temporary"`（プラグインが止まるまで有効）や `"permanent"`（保存もする）も送れます |

- この時点で、`self.config` はもう新しい値を返します。
- `"temporary"` のときにハンドラーで例外が出ると、古い値に戻ります。
- ハンドラーが終わるまで新しい呼び出しは待たされます。短く済ませてください。
- プラグインが自分の[設定](./storage#settings)を変えたときは実行されません。`self.config.update(...)` のあとで、自分の属性も自分で更新してください。

### スリープと再開 {#sleep-and-wake-up}

`can_freeze` と `freeze` が呼ばれるのは、[オンデマンドで起動する](./runtime-model#start-on-demand)プラグインが `idle_freeze_seconds` を設定しているときだけです。`unfreeze` は、保存した状態が復元された起動のたびに実行されます。

`can_freeze` がないプラグインは、いつスリープさせてもよいとみなされます。呼び出しのない間にも何かをするプラグインなら、足してください。

```python
@lifecycle(id="can_freeze")
async def can_freeze(self, **_):
    if self._jobs:
        return {"allow": False, "reason": "レポートを作成中です"}
    if self._next_reminder is not None:
        return {"allow": True, "wake_at": self._next_reminder.isoformat()}
    return True
```

| 戻り値 | 意味 |
|---|---|
| `True`、または何も返さない | スリープしてかまいません |
| `False` | 今はスリープしません |
| `{"allow": True または False, "reason": "...", "wake_at": "..."}` | 上と同じ意味で、理由を付けられます（240 文字まで）。`allow: True` のときに `wake_at` を付けると、その時刻にプラグインが再び起動します。最大で 10 秒ほど遅れます |
| それ以外の値、例外、5 秒以内に応答がないとき | 今はスリープしません |

- スリープのたびに二度聞かれます。「今はスリープしない」と答えると、およそ 10 秒おきにまた聞かれます。すばやく答え、何も変更しないでください。
- `wake_at` は ISO 8601 形式の時刻です。タイムゾーンがなければ UTC とみなされるので、タイムゾーン付きの `datetime` を使ってください。読み取れない値は無視されます。
- `wake_at` は、N.E.K.O を終了すると忘れられます。ユーザーが止めたプラグインには効きません。

`freeze` は、[`__freezable__`](./storage#state-kept-across-a-freeze) に名前を書いた属性を更新できる最後の機会です。使える時間は、保存も含めて約 1.5 秒です。`shutdown` はそのあとに実行され、そこでの変更は保存されません。

次に起動するとき、これらの属性は `startup` より前に復元されています。`startup` で初期値に戻さないでください。

## @timer_interval {#timer-interval}

プラグインが動いている間、メソッドを繰り返し実行します。

```python
@timer_interval(id="check_news", seconds=900)
async def check_news(self, **_):
    if not self._started:
        self._started = True  # 起動直後の一回は飛ばす
        return
    await self._fetch_news()
```

`self._started` は `__init__` で `False` にしておきます。

| 引数 | 既定値 | 意味 |
|---|---|---|
| `id` | 必須 | ログに出る名前 |
| `seconds` | 必須 | 実行と実行の間隔。0 より大きい整数。数字をそのまま書きます。変数を書くと `neko-plugin check` がエラーにします |
| `auto_start` | `True` | `False` にすると一度も実行されません。あとから始める方法もありません |
| `permissions` | `None` | [エントリーやツールの権限を絞り込む](./permissions#narrow-one-entry-or-tool)を参照 |
| `name`、`description`、`metadata` | | 保存されるだけ |

- メソッドは `async def` にします。引数は渡されず、戻り値は無視されます。
- 最初の実行は `startup` のすぐあとです。
- 間隔は、実行が終わったところから数えます。同じタイマーの実行が重なることはありません。
- 実行中に例外が出ると、エラーがログに残り、次の実行は予定どおり行われます。
- 実行に制限時間はありません。ネットワークの呼び出しには自分で付けてください。
- タイマーはエントリーと同時に動くことがあります。[共有するデータを守ってください](./runtime-model#protect-data-you-share)。
- プラグインがスリープしている間、タイマーは動きません。

## @custom_event {#custom-event}

ほかのプラグインから呼び出せるメソッドです。ただし、プラグイン管理画面の一覧には出ず、Agent にも渡されません。そうする必要がなければ、[`@plugin_entry`](./entries) を使ってください。そのほうが試すのも簡単です。

```python
@custom_event(event_type="sync", id="refresh")
async def refresh(self, source: str = "", **_):
    return Ok({"refreshed": True})
```

ほかのプラグインは、次のように呼び出します。

```python
result = await self.plugins.call_event("my_plugin:sync:refresh", {"source": "diary"})
```

- メソッドは `async def` にします。引数は名前で渡され、チェックはされません。知らない引数が来ると `TypeError` になるので、`**_` を残しておいてください。
- 呼び出した側には、[`call_entry`](./sdk-reference#call-another-plugin) と同じように `Ok` か `Err` が返ります。`timeout=` を渡さなければ、待つのは 10 秒です。
- `event_type` は、`plugin_entry`、`lifecycle`、`message`、`timer` 以外なら自由に決められます。
- `auto_start=True` と `trigger_method="auto"` を両方付けると、`startup` のあとに引数なしで一度だけ実行されます。`trigger_method` にそれ以外の働きはありません。
- `@on_event(event_type=..., id=...)` は、このデコレーターの一般形です。こちらは `auto_start=True` だけで、同じように一度実行されます。
- カスタムイベントのあるプラグインは、[オンデマンドで起動](./runtime-model#start-on-demand)できません。

## @quick_action {#quick-action}

エントリーを、チャットのツールバーのボタンとして出します。ユーザーがプラグインをツールバーにピン留めして押すと、クイックアクションが並びます。

```python
@plugin_entry(id="roll", name="サイコロを振る", description="サイコロを一つ振る。", llm_result_fields=["summary"])
@quick_action(icon="play", priority=10)
async def roll(self, **_):
    return Ok({"summary": f"{random.randint(1, 6)} が出ました。"})
```

- `@plugin_entry` の下に書きます。
- 表示されるのは、必須パラメーターのないエントリーだけです。
- ボタンの名前はエントリーの `name` です。`priority` が大きいほど先に並びます。
- `icon` には `bolt`、`star`、`puzzle`、`sliders`、`gear`、`search`、`external`、`link`、`music`、`palette`、`play`、`watch`、`export`、`translate`、`choices`、`screenshot`、`image-add`、`props` のどれかを書きます。それ以外は、絵文字も含めてすべて `bolt` になります。
- 押すと、結果の `summary`、`message`、`text`、`title`、`result` のどれかにあるテキストが、400 文字までユーザーに表示されます。20 秒たっても結果が出なければ「バックグラウンドで実行中」と表示され、結果はそこには出ません。
- `@plugin_entry(quick_action=True)` でも同じことができます。アイコンと優先順位は指定できません。
- Agent がそのエントリーをいつ使うかには影響しません。

ピン留めしたプラグインを押したときの動きを選ぶには、[`[plugin.toolbar]`](./plugin-toml#plugin-toolbar) を参照してください。

## 書いても実行されないもの {#accepted-but-never-run}

次のものは、書いてもエラーになりませんが、何の働きもしません。使わないでください。

| コード | 代わりに使うもの |
|---|---|
| `@message(...)` | [会話](./sdk-reference#conversations)を監視します。ほかのプラグインからこのメソッドを呼ぶこともできません |
| `@before_entry`、`@after_entry`、`@around_entry`、`@replace_entry`、`@hook` | エントリーの中か、エントリーから呼ぶメソッドに書きます |
| `@lifecycle(id="reload")` | `shutdown` と `startup`。リロードでは両方が実行されます |
| `@plugin_entry` の `auto_start=True` | `@lifecycle(id="startup")`。エントリーそのものは使えますが、ひとりでに実行されることはありません |
| `@timer_interval(auto_start=False)` | `auto_start` は書かないでください |

古いエントリーフックは削除してください。実行はされませんが、[権限を絞り込む](./permissions#narrow-one-entry-or-tool)ときには数に入ります。

## 短い書き方：`plugin.*` {#short-form-plugin}

`from plugin.sdk.plugin import plugin` とすると、同じデコレーターを短い名前で使えます。`@plugin.entry`、`@plugin.lifecycle`、`@plugin.timer`、`@plugin.custom_event`、`@plugin.event` です。引数は変わりません。
