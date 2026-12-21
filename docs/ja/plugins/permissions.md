# 権限

プラグインがユーザーのどのデータと、パソコンのどの機能を使うのか、そしてその理由を `plugin.toml` に書きます。ユーザーは理由を読んで、権限ごとに許可するかどうかを決めます。プラグインが記憶や会話を読む、メッセージを送る、AI モデルを呼ぶ、ネットワークを使う、プログラムを起動する、環境変数を読む、自分のフォルダーの外にあるファイルに触れる、のどれかをするなら、このページを読んでください。

```toml
[permissions.require]
"system.network:connect" = { reason = "天気を調べます", hosts = ["api.example.com"] }

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "お住まいの街の予報を出すために使います" }
```

::: warning 今のところ、拒否されるとどうなるか
ユーザーが許可していない権限が使われると、N.E.K.O はその多くを記録しますが、まだブロックはしません。すでに効く拒否が一つだけあります。ユーザーが `system.network:listen` を拒否すると、プラグインの[ローカルサービス](./static-ui#local-http-service)に接続できなくなります。それでも、[どの拒否にも対処できるようにしておいてください](#handle-a-refusal)。今後のバージョンでは、プラグインを変更していなくてもブロックされるようになるかもしれません。
:::

## 使うものを宣言する {#declare-what-you-use}

権限は、次の二つのテーブルのどちらかに書きます。

- `[permissions.require]`：これがないとプラグインの意味がなくなるもの。
- `[permissions.ask]`：一つの機能だけに必要で、なくてもほかの機能は動くもの。

一つの権限を一行で書き、次のキーを使います。

| キー | 必須 | 意味 |
|---|---|---|
| `reason` | はい | 権限の横に表示される、ユーザーが読む文章。開発者ではなくユーザーに向けて書いてください |
| `hosts` | いいえ | ホスト名のリスト。`system.network:connect` だけで使えます。ユーザーに表示されますが、接続先を制限するものではありません |
| `background` | いいえ。既定は `false` | `ask` だけで使えます。ユーザーが使っていない間にもこの権限を使うなら `true`。タイマー、起動時、イベントのコールバック、バックグラウンドスレッドなどです |
| `background_reason` | `background = true` のとき | それが必要な理由 |

`require` にはバックグラウンドでの使用も含まれるので、`background` は書きません。`reason` がないなど、間違いのある宣言は、宣言していないものとして扱われます。

`system.env:read` と `system.network:listen` は、必ず `require` に書いてください。

`reason` と `background_reason` には、言語ごとに文章を書くこともできます。書かなかった言語では、まず同じ基本言語、次に `en`、最後に書いてあるもののどれかが使われます。

```toml
[permissions.ask."plugin_sdk.main_agent.messages:push"]
reason = { en = "Remind you in the chat", zh-CN = "在对话里提醒你", ja = "会話の中でお知らせします" }
background = true
background_reason = { en = "Reminders are due while you do other things", zh-CN = "提醒到点时你可能在做别的事", ja = "お知らせの時刻に、別のことをしている場合があります" }
```

### チェックで比べるもの {#what-the-check-compares}

`neko-plugin check` は Python のコードを読み、宣言と比べます。

| 見つかったもの | 結果 |
|---|---|
| 宣言していない権限を明らかに使っているコード（`subprocess.run()` など） | エラー。理由を付けて宣言してください |
| 同じ状況で、`plugin.toml` に `[permissions]` テーブルがまったくない場合 | 警告。今後のリリースでエラーになります |
| 宣言していない権限を使っているかもしれないコード | 警告。実際に使うなら宣言してください |
| 宣言はあるのに、使っている場所が見つからない | 警告。読めないファイルがあったときは情報。どこで使っているか自分でわかっていれば問題ありません |
| 中を見通せないコード。`vendor/`、動的なインポート、名前を計算して渡す `getattr`、`eval` と `exec`、`ctypes`、Python 以外のファイル | 情報。そのコードが使うものは自分で宣言してください |
| 自分で作ったスレッド、エグゼキューター、イベントループ | 情報。そこで動くものはバックグラウンドでの使用とみなされます。`asyncio.to_thread` ならそうなりません |

次の二つは、確実に使っている場合でも、「使っている可能性があります」という警告しか出ません。

- `self.push_message()` や `self.ctx.models.get_client()` のような、`self` を通した SDK の呼び出し
- ファイルへのアクセス（パスが自分のフォルダーの中かもしれないため）

何も指摘されなくても、宣言漏れがないと証明されたわけではありません。同梱したライブラリのコードも、プラグインのコードとして扱われます。

`[permissions]` というテーブルは予約されています。自分の設定には使わないでください。[UI パネル](./hosted-ui)の `permissions` リストとは関係ありません。

## 権限 ID {#permission-ids}

プラグイン管理画面では、権限がリスクごとに、高いものから順に並びます。

| ID | ユーザーに見える名前 | 宣言が必要なとき | リスク |
|---|---|---|---|
| `plugin_sdk.main_agent.memory:read` | 記憶の読み取り | `MemoryClient`、`ctx.query_memory()`、`bus.memory` | 高 |
| `plugin_sdk.main_agent.conversations:read` | 会話の読み取り | `bus.conversations`、`bus.conversations_v2`、`ctx.reply_tail.subscribe()` | 高 |
| `plugin_sdk.main_agent.messages:push` | 本体へのコンテンツ送信 | `push_message()`、チャットカードとビュー、`ctx.reply_tail.register()` | 中 |
| `plugin_sdk.models:invoke` | AI モデルを呼び出す（費用が発生する場合があります） | `ctx.models.get_client()` | 低 |
| `system.network:connect` | インターネットに接続 | 外に向けたすべての接続。同じパソコン（`localhost`）への接続も含みます | 高 |
| `system.network:listen` | ネットワークポートを開く | `[plugin.service]`、または接続を受け付けるサーバー | 低 |
| `system.fs:read` | ファイルを読み取る | 自分のフォルダーの外にあるファイルを読む。ほかのプラグインの共有ファイルも含みます | 中 |
| `system.fs:write` | ファイルを書き込む | 自分のフォルダーの外にファイルを作る、外のファイルを変える、消す | 高 |
| `system.process:spawn` | プログラムを起動 | `subprocess`、`os.startfile`、`webbrowser.open()`、`multiprocessing` | 高 |
| `system.env:read` | 環境変数を読み取る | `os.environ`、`os.getenv()`、環境変数を引き継ぐプログラムの起動 | 高 |
| `plugin_sdk.messenger.channel:bridge` | 外部メッセージチャンネルを橋渡し | N.E.K.O に組み込まれたメッセンジャー専用です。プラグイン向けの API はありません | 高 |

自分のフォルダーに権限は要りません。プラグインのコードフォルダー、`self.data_path()`、`self.cache_path()`、`self.shared_path()` がそれに当たります。設定、`self.store`、`self.db`、ログにも要りません。システムの一時フォルダー（`tempfile`）は自分のフォルダーではありません。代わりに `self.cache_path()` を使ってください。

## ユーザーに見えるもの {#what-the-user-sees}

N.E.K.O は、インストールされているすべてのプラグインのコードを `neko-plugin check` と同じ方法でスキャンします。見つかったものは、プラグインの宣言と並べてユーザーに表示されます。

**インストールするとき**：権限については何も聞かれません。

**起動の前**：ユーザーが**このプラグインを使う**をオンにするか、プラグイン診断で**起動**を押すと、まだ決まっていない権限がダイアログに並びます。それぞれにプラグインが書いた理由と、**許可**、**許可しない**のボタンが付きます。並ぶのは次のものです。

- `require` に書いたものすべて
- `system.*` の権限すべて。`ask` に書いたものも含みます
- スキャンで見つかったのに宣言されていないものすべて。**宣言なし・スキャンで検出**と表示されます

ユーザーは、答えても答えなくても、いつでも**起動**を押せます。自動起動、リロード、プラグインのカードの**その他**メニューにある**起動**では、ダイアログは出ません。

**起動したあと**：`ask` に書いたほかの権限について、プラグインの動作中に聞かれることはありません。ユーザーが決める前に使われた権限は、**プラグイン > 権限の一覧**の**対応待ち**に数えられます。モデルの呼び出し、環境変数の読み取り、ポートを開くことは記録されないので、ここには出てきません。

**いつでも**：プラグインのページの**権限**に、すべての権限が表示されます。書いた理由、ホスト、最後に記録された使用、スキャンで見つかったものもわかります。ユーザーはそこで答えを変えられます。新しい答えは、再起動しなくてもすぐプラグインに届きます。

**更新のあと**：更新のウィンドウに、増えた宣言、消えた宣言、変わった宣言が並びます。まだ決まっていないものは、次にダイアログが出る起動のときに聞かれます。

ほかにも知っておくとよいことがあります。

- `ask` の権限で**許可**を選ぶと、**使用中のみ**の意味になります。ユーザーは**権限**で**いつでも**に変えられますが、プラグインが `background = true` を宣言しているときだけです。
- **本体へのコンテンツ送信**は拒否できません。許可済みか、未決定のどちらかです。
- 使える `[permissions]` テーブルがないプラグインでは、スキャンで見つかった高リスクの権限だけを聞かれます。そのときユーザーには「プラグインは使う理由を説明していません」と表示されます。
- 答えは、プラグインの入手元にひも付いています。マーケットでの更新では残ります。アンインストールしたときや、別の入手元に変わったときは消えます。ユーザーがインポートするパッケージファイルは、中身が違えば、それぞれ新しい入手元とみなされます。

## 実行中に状態を読む {#read-the-state-at-run-time}

ユーザーが何を選んだかは、`self.ctx.permissions.get(permission_id)` でわかります。手元で調べるだけなので、待ち時間も通信もありません。`__init__` の中から使えます。

```python
state = self.ctx.permissions.get("plugin_sdk.main_agent.memory:read")
if state.status == "denied":
    return Ok({"message": "どの街ですか？"})
```

| フィールド | 値 |
|---|---|
| `status` | `granted`、`denied`、`undecided`。`once` は将来のためのもので、`granted` と同じように扱ってください |
| `background` | 答えがバックグラウンドでの使用も含むとき `True`。ユーザーが**いつでも**を選んだか、`require` の権限を許可した場合です |
| `enforced` | この権限がブロックできる種類かどうか。表示のためだけのものです。この値で機能を切り替えないでください |

存在しない ID を渡すと `ValueError` になります。

機能を飛ばすのは、`status` が `denied` のときだけにしてください。`undecided` のときはそのまま使い、[拒否されたら対処してください](#handle-a-refusal)。ほとんどの権限は、一度使われてはじめて、ユーザーが許可を決める一覧に載るからです。

ユーザーが答えを変えたときに反応するには、次のように書きます。

```python
@lifecycle(id="startup")
async def on_startup(self, **_):
    self._permission_watch = self.ctx.permissions.on_change(self._on_permission)

def _on_permission(self, permission, state):
    self.logger.info("%s の状態が %s になりました", permission, state.status)
```

コールバックは普通の関数でなければなりません。`async def` のコールバックを渡すと `TypeError` になります。処理は短くしてください。返ってきたオブジェクトの `cancel()` を呼ぶと、通知が止まります。

ほかのプラグインから呼ばれ、そのプラグインのために記憶や会話を読む場合は、両方のプラグインに権限が必要です。[誰が呼んだか](./sdk-reference#who-called-you-ctx-call-chain)を参照してください。

## 拒否に対処する {#handle-a-refusal}

拒否は `PermissionDeniedError` として届きます。届き方は API によって違います。

| 使ったもの | 届くもの |
|---|---|
| `MemoryClient`、`self.plugins.call()`、`call_entry()`、`call_event()` | `Err(...)`。中に `PermissionDeniedError` が入っています |
| `self.bus.conversations_v2` | `PermissionDeniedError` が送出されます |
| `self.ctx.query_memory()`、`self.bus.memory.get()` | `code` が `"PLUGIN_PERMISSION_DENIED"` の例外 |
| ネットワーク、ファイル、プログラム | Python の呼び出しそのものが `SystemPermissionDeniedError` を送出します。これは `PermissionError` でもあります。ライブラリが `httpx.ConnectError` のような自分のエラーに変えることもあります |

`PermissionDeniedError` には、`.permission`（権限 ID）、`.code`（常に `"PLUGIN_PERMISSION_DENIED"`）、`.reason` があります。`.reason` は `denied`、`undecided`、`not_declared`、`background`、`receiver_lacks` のどれかです。

拒否されたらその機能なしで続け、ユーザーがどうすればよいかを伝えてください。繰り返し再試行してはいけません。権限が必要な部分は、テストできるように、小さな関数に分けておきます。

```python
# plugin/plugins/city_weather/recall.py
from plugin.sdk.plugin import Err, PermissionDeniedError

MEMORY_READ = "plugin_sdk.main_agent.memory:read"


async def recall_home(permissions, client, target) -> str | None:
    """ユーザーの住んでいる場所について記憶にある内容。なければ None。"""
    if permissions.get(MEMORY_READ).status == "denied":
        return None
    result = await client.search(target=target, query="住んでいる街")
    if isinstance(result, Err):
        if isinstance(result.error, PermissionDeniedError):
            return None
        raise result.error
    return result.value.items[0].text if result.value.items else None
```

それを使うエントリーです。

```python
# plugin/plugins/city_weather/__init__.py
from plugin.sdk.plugin import (
    MemoryClient,
    MemoryTarget,
    NekoPluginBase,
    Ok,
    neko_plugin,
    plugin_entry,
)

from .recall import recall_home


@neko_plugin
class CityWeatherPlugin(NekoPluginBase):
    @plugin_entry(
        id="find_city",
        name="街を調べる",
        description="天気予報のために、ユーザーがどこに住んでいるかを調べます。",
        llm_result_fields=["message"],
    )
    async def find_city(self, _ctx: dict | None = None, **_):
        character = (_ctx or {}).get("lanlan_name")
        note = None
        if character:
            target = MemoryTarget.private(character)
            note = await recall_home(self.ctx.permissions, MemoryClient(self.ctx), target)
        if note is None:
            return Ok({"message": "どの街かわかりません。ユーザーに聞いてください。"})
        return Ok({"message": note})
```

## FakePermissions でテストする {#test-with-fakepermissions}

`FakePermissions` は、単体テストで `self.ctx.permissions` の代わりをします。ユーザーが拒否したときの動きを、これで確かめてください。

```python
# plugin/plugins/city_weather/tests/test_recall.py
import asyncio

from plugin.plugins.city_weather.recall import MEMORY_READ, recall_home
from plugin.sdk.plugin import Err, FakePermissions


class RefusingClient:
    def __init__(self, permissions):
        self.permissions = permissions

    async def search(self, **_):
        return Err(self.permissions.denial(MEMORY_READ))


def test_nothing_is_recalled_when_memory_is_refused():
    for status in ("denied", "undecided"):
        permissions = FakePermissions({MEMORY_READ: status})
        client = RefusingClient(permissions)
        assert asyncio.run(recall_home(permissions, client, target=None)) is None
```

| 呼び出し | 働き |
|---|---|
| `FakePermissions({id: status}, default="granted")` | 並べなかった ID は `default` になります。存在しない ID は `ValueError` になります。`background` も決めたいときは、状態の代わりに `{"status": "granted", "background": True}` と書きます |
| `.get(id)`、`.on_change(callback)` | 本物と同じ |
| `.set(id, status)` | 答えを変え、`on_change` のコールバックを呼びます |
| `.denial(id)` | 今の状態で拒否されるときに返るエラー。使ってよい状態なら `None` です。`messages:push`、`system.network:listen`、`system.env:read` では常に `None` です |

ネットワーク、ファイル、プログラムの呼び出しで出るエラーは、`SystemPermissionDeniedError(permission="system.network:connect", reason="denied")` で作れます。テストの動かし方は [CLI リファレンス](./cli-reference#run-the-tests)にあります。

## エントリーやツールの権限を絞り込む {#narrow-one-entry-or-tool}

この指定は省略できます。何も書かなければ、エントリー、ツール、ハンドラーは、宣言した権限をすべて必要とするものとみなされます。`permissions=[...]` を付けると、その一部だけが必要だと示せます。

```python
@llm_tool(
    name="weather",
    description="指定した街の天気予報を調べます",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}},
    permissions=["system.network:connect"],
)
async def weather(self, city: str = "", **_):
    ...
```

絞り込みは説明のためのものです。コードにできることを制限するものではなく、プラグイン管理画面でユーザーに表示されることもありません。ほとんどのプラグインには必要ありません。

使えるのは `@plugin_entry`、`@llm_tool`、`@on_event`、`@custom_event`、`@timer_interval`、`register_llm_tool()`、`register_dynamic_entry()`、それにルーターの `add_entry()` です。[`PluginRouter`](./router) では、クラス属性 `permissions = [...]` で、すべてのエントリーをまとめて絞り込めます。ほかのデコレーターに付けると、プラグインは読み込めません。

- **宣言した ID だけを書いてください**。それ以外を書くと、そのエントリー、ツール、ハンドラーは登録されません。どれがなぜ登録されなかったかは、プラグインのログに出ます。`neko-plugin check` も同じことを報告します。`register_dynamic_entry()` と `register_llm_tool()` は `PermissionDeniedError` を送出し、プラグインに組み込み済みのルーターの `add_entry()` は、それを `Err` に入れて返します。
- **古いエントリーフックは消してください**（`@hook`、`@before_entry`、`@after_entry`、`@around_entry`、`@replace_entry`）。N.E.K.O がこれらを実行することはありませんが、権限の絞り込みには今も影響します。`permissions=` のないフックがあると、対象になるすべてのエントリーの絞り込みが取り消されます。宣言していない ID を書いたフックがあると、対象のエントリーは呼び出せなくなります。
