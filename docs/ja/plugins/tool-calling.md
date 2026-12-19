# キャラクターが呼べるツール

`@llm_tool` を付けると、キャラクターがチャットの途中でプラグインのメソッドを呼び出せるようになります。たとえば、答える前に天気を調べられます。同じ返信の中でプラグインの結果が必要なら、このページを読んでください。

## `@plugin_entry` と `@llm_tool` の選び方 {#choosing-an-entry-type}

| | `@plugin_entry` | `@llm_tool` |
|---|---|---|
| 呼び出すのは | Agent（タスクを実行する N.E.K.O の機能）、プラグイン管理画面、自分のパネル、ほかのプラグイン | チャットのモデル。キャラクターが話している最中に直接呼び出します。Agent には見えません |
| 結果の行き先 | 呼び出した相手。タスクの中で呼ばれたときは、Agent がキャラクターに報告します | キャラクターが書いている途中の返信に、そのまま入ります |
| 向いているもの | **ほとんどの機能。** 時間がかかるもの、ファイルを変更するもの、タスクの一部になるもの | 話しながら使う、短い呼び出しを少しだけ。調べもの、ゲームで自分の番を進めるなど |

- 迷ったらエントリーにしてください。それでもキャラクターは使えます。キャラクターが Agent にタスクを任せ、Agent がエントリーを選びます。[Agent がエントリーを呼ぶしくみ](./entries#how-the-agent-calls-an-entry)を参照してください。
- どのツールも、説明とパラメーターがチャットのリクエストのたびに送られます。ツールが一つ増えるごとにトークンがかかり、正しいツールを選ぶのも難しくなります。
- 同じ機能を両方の形で出したいときは、小さなメソッドを二つ書いて、共通の処理を一つにまとめてください。

## いちばん小さな例 {#smallest-example}

プラグインの `__init__.py` はこれで全部です。まだプラグインがないなら、先に[クイックスタート](./quick-start)を読んでください。

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class DicePlugin(NekoPluginBase):
    @llm_tool(
        name="dice_roll",
        description="サイコロを一つ振る。サイコロを振ってほしい、ランダムな数がほしい、と頼まれたときに使う。",
        parameters={
            "type": "object",
            "properties": {
                "sides": {"type": "integer", "description": "面の数。たとえば 6 や 20"},
            },
        },
    )
    async def roll(self, sides: int = 6, **_):
        if not isinstance(sides, int) or not 2 <= sides <= 1000:
            return {
                "output": {"message": "振れませんでした。面の数は 2 から 1000 までです。"},
                "is_error": True,
                "error": "bad_sides",
            }
        return {"sides": sides, "result": random.randint(1, sides)}
```

プラグインを起動して、チャットで「20 面のサイコロを振って」と頼んでみてください。ツールは、プラグインの起動時に SDK が登録し、停止時に取り除きます。`plugin.toml` に足すものはありません。N.E.K.O のローカルサーバーを自分で呼び出さないでください。

そもそも動くかどうかは、次の二つで決まります。

- メソッドは必ず `async def` にします。普通の `def` でも登録され、キャラクターにも見えますが、呼び出すたびに `Entry must be 'async def'` で失敗します。
- メソッドはプラグインクラスに置きます。`PluginRouter` のメソッドに `@llm_tool` を付けても何も起こらず、メッセージも出ません。プラグインクラスに短い `@llm_tool` メソッドを書いて、そこからルーターを呼んでください。

## パラメーター {#parameters}

| `@llm_tool` の引数 | 既定値 | 意味 |
|---|---|---|
| `name` | メソッド名 | モデルに見える名前。[名前](#names)を参照 |
| `description` | `""` | ツールが何をするか、いつ使うか。モデルはこの文章だけを見て判断します |
| `parameters` | パラメーターなし | 引数の JSON Schema。いちばん外側は object にします |
| `timeout` | `30.0` | 呼び出し一回にかけてよい秒数。0 より大きく 300 以下。[制限](#limits)を参照 |
| `role` | `None` | 一人のキャラクターだけに渡します。[ツールを使えるキャラクター](#which-character-gets-the-tool)を参照 |
| `reply_tail` | `False` | 返信のあとに、ツールから画像を付けられるようにします。[返信のあとに画像を出す](./reply-tail)を参照 |
| `permissions` | 宣言した権限すべて | `plugin.toml` の権限のうち、このツールで使うものだけに絞り込みます。[エントリーやツールの権限を絞り込む](./permissions#narrow-one-entry-or-tool)を参照 |

JSON Schema は自分で書きます。`@plugin_entry` と違って、`@llm_tool` はメソッドのシグネチャを読みません。`parameters` を書かないと、モデルには「引数のないツール」と伝わります。

スキーマは簡単な形にしてください。ユーザーが使っているモデルのプロバイダーに、そのまま送られるからです。プロバイダーが受け付けないスキーマが一つあるだけで、すべてのツールが使えなくなることもあります。使ってよいのは `type`、`description`、文字列の `enum`、`format`、`nullable`、`properties`、`items`、`required` だけです。`$ref`、`oneOf`、`anyOf`、数値の `enum`、型を並べたリストは避けてください。

### 自動では検証されないもの {#what-is-not-checked-for-you}

スキーマは、モデルに形を伝えるだけのものです。メソッドが動く前に、引数がスキーマどおりか調べることはありません。

| モデルが送ってきたもの | メソッドに届くもの |
|---|---|
| `required` のキーに値がない | その引数のない呼び出し。Python 側に既定値がなければ `TypeError` になります |
| 宣言していないキー | そのキーも届きます。`**_` がなければ `TypeError` になります |
| 違う型。たとえば `20` のはずが `"20"` | 違う型のまま届きます |
| 壊れた JSON | `_raw` という引数一つに、元の文字列が入ります |
| object ではない JSON | `value` という引数一つ |

ですから、どの引数にも既定値を付け、`**_` を受け取り、値は自分で確かめてください。上の例もそうしています。

引数には、ユーザーの会話の内容が入ります。ログに書かないでください。

## 何を返すか {#what-to-return}

`str`、数値、`bool`、`list`、`dict` といった、普通の JSON の値を返します。`tuple`、`set`、自作のオブジェクトが入っていると、呼び出しは失敗します（`Plugin result is not MessagePack-serializable`）。返した値は丸ごとキャラクターのコンテキストに入るので、短くまとめてください。

| メソッドがすること | キャラクターに届くもの |
|---|---|
| 値か `Ok(value)` を返す | その値 |
| `{"output": X, "is_error": True, "error": "code"}` を返す | `X` だけ |
| `{"output": X, "images": [...]}` を返す | `X` と画像 |
| 例外を送出するか、`Err(...)` を返す | 書いたメッセージが、技術的な文に埋め込まれて届きます（`Plugin '...' entry '...' execution failed: ...`）。例外のクラス名は消えます |
| `timeout` より長くかかる | タイムアウトのエラー |

- 何が起きたかを必ず伝えてください。`None` を返すとキャラクターには `null` と見え、推測するしかなくなります。
- 秘密の情報は、戻り値にも例外にも入れないでください。結果もエラー文も、ユーザーが使っているモデルのプロバイダーに送られます。
- 文章の書き方は、[キャラクターのための文章](./character-dialogue)を参照してください。

### エラー {#errors}

説明は `output` の中に書きます。

```python
return {
    "output": {"message": "その名前の都市は見つかりませんでした。"},
    "is_error": True,
    "error": "city_not_found",
}
```

`is_error` と `error` は、呼び出しが失敗したことを N.E.K.O に知らせる印です。`output` があるとき、キャラクターにはどちらも見えません。`"output": None` にすると、キャラクターが読むのは `null` だけになります。

起こりうるとわかっている失敗では、例外を送出せずに、この形で返してください。そうすれば、キャラクターが読む言葉を自分で決められます。

`is_error` というキーがある dict と、`output` と `images` の両方がある dict は、いつでもこの形として読まれます。普通のデータにこれらのキーを使わないでください。`output` だけ、または `images` だけの dict は普通のデータとみなされ、丸ごとキャラクターに届きます。ですから、成功した結果を `output` で包む必要はありません。

### 画像 {#pictures}

ツールは、キャラクターに画像を見せられます。次のメソッドには `import asyncio` と `import base64` が必要です。

```python
@llm_tool(name="chess_look_at_board", description="チェス盤の今の様子を見る。")
async def look_at_board(self, **_):
    jpeg = await asyncio.to_thread(self._render_board)  # bytes を返す
    return {
        "output": {"move": 12, "to_move": "white"},
        "images": [
            {
                "data_b64": base64.b64encode(jpeg).decode("ascii"),
                "mime": "image/jpeg",
                "vision_prompt": "白の側から見た、今の盤面。",
            }
        ],
    }
```

| 制限 | 値 |
|---|---|
| 形式 | JPEG か PNG。`mime` はデータと一致させます。省略してもかまいません |
| `data_b64` | `data:` の付かない base64。最大 2 MiB。500 KiB を超えると、縮小して JPEG で送られます |
| 大きさ | 幅 × 高さが 8,294,400 ピクセルまで。3840 × 2160 と同じ |
| 枚数 | 一回の呼び出しで 2 枚まで。一回の返信でも、全ツール合わせて 2 枚まで |
| `vision_prompt` | 画像の説明文。2000 文字で切られます |

- `output` は、画像がなくても意味が通るように書いてください。音声セッションではキャラクターに画像が見えません。画像を読めないモデルもあります。
- 捨てられた画像、縮小された画像、表示されなかった画像は、結果の `_image_warnings` でキャラクターに伝わります。呼び出し自体は失敗しません。
- キャラクターが画像を見られるのは、ツールが画像を返した、その返信の間だけです。あとでまた必要になりそうなら、`output` に ID を入れておき、その ID の画像を返すツールを用意してください。
- ここで返す画像は、キャラクターが見るためのものです。ユーザーに画像を見せるには、[返信のあとに画像を出す](./reply-tail)方法か [push_message](./push-message) を使ってください。

## 名前 {#names}

- 使える文字は英数字、`_`、`-`、`.` で、長さは 1 から 64 文字です。`.` だけの名前は使えません。この決まりに合わない名前は `ValueError` になり、`@llm_tool` の場合はプラグイン自体が読み込まれません。`.` は受け付けないプロバイダーがあるかもしれないので、避けてください。
- 名前は、すべてのプラグインと組み込みツールの間で重複できません。早い者勝ちで、あとから同じ名前を登録しても拒否されます。`@llm_tool` では、プラグインにエラーも届きません。`roll` ではなく `dice_roll` のように、自分のプラグインだとわかる言葉を先頭に付けてください。
- 一つのプラグインに同じ名前の `@llm_tool` メソッドが二つあると、片方は何のメッセージもなく無視されます。

## 実行時に登録する {#register-at-run-time}

名前やパラメーターが[設定](./storage#settings)によって変わるときに使います。次の例では、ユーザーのラジオ局が、`[radio]` テーブルに名前のリストとして入っています。

```python
from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin


@neko_plugin
class RadioPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        stations = await self.config.get("radio.stations", [])
        if not stations:
            return
        self.register_llm_tool(
            name="radio_play",
            description="ユーザーが登録したラジオ局を一つ流す。",
            parameters={
                "type": "object",
                "properties": {"station": {"type": "string", "enum": stations}},
                "required": ["station"],
            },
            handler=self._play,
        )

    async def _play(self, station: str = "", **_):
        return {"playing": station}
```

`name`、`description`、`parameters`（`None` でもよい）、`handler` は必須です。`timeout`、`role`、`reply_tail`、`permissions` は、デコレーターと同じように使えます。ハンドラーは `async def` でなければならないので、`lambda` は使えません。

| 呼び出し | 働き |
|---|---|
| `register_llm_tool(...)` | 登録を送り、すぐに `True` を返します。ツールが受け付けられたかどうかはわかりません |
| `unregister_llm_tool(name)` | ツールを取り除きます。その名前のツールがプラグインになければ `False` |
| `list_llm_tools()` | プラグインが持っているツール。受け付けられたかどうかはわかりません |
| `await register_llm_tool_async(...)` | 結果が出るまで待って、それを返します |
| `await unregister_llm_tool_async(name)` | 取り除くときに、同じことをします |

設定が変わったときなど、説明やパラメーターを変えたいときは、いったん登録を解除し、すべての引数を渡して登録し直します。`role` や `timeout` などは引き継がれません。プラグインがすでに持っている名前で登録しようとすると、エラーになります。

### うまく登録できたか確かめる {#find-out-whether-it-worked}

```python
result = await self.register_llm_tool_async(
    name="radio_play",
    description="ユーザーが登録したラジオ局を一つ流す。",
    parameters=schema,
    handler=self._play,
)
if not result["ok"]:
    self.logger.warning("radio_play を登録できませんでした: %s %s", result["error"], result["message"])
```

見るのは `ok` です。`False` なら、ツールはもうプラグインから取り除かれています。あとで同じ名前を登録し直せます。`error` のうち、対処できるのは次のコードです。

| `error` | 意味 | どうするか |
|---|---|---|
| `rejected` | その名前をほかのプラグインか組み込みツールが使っています。またはキャラクターが一人も読み込まれていません | `failed_roles` を見ます。別の名前にするか、あとでもう一度試します |
| `in_development` | プラグイン工房で、プロジェクトが「開発中」になっています | スイッチをオフにします |
| `main_server_unavailable`、`busy` | 何も登録されませんでした | あとでもう一度試します |
| `main_server_error` | リクエストが拒否されました。たとえば、`role` のキャラクターが存在しません | `message` を読んで、引数を直します |
| `timeout` | 応答がありませんでした。ツールは登録されたかもしれないし、されていないかもしれません | `unregister_llm_tool_async(name)` を呼んでから、登録し直します |
| `not_registered` | 取り除くときだけ。取り除くものがありませんでした | 何もしなくてかまいません |
| `partial_failure` | 取り除くときだけ。まだツールが残っているキャラクターがいます | もう一度呼びます |

ほかのコード（`plugin_stopped`、`host_unavailable`、`invalid_request`）は、ログに残すためのものです。

- 登録に失敗したあと、SDK が自分で後始末をすることがあります。`result["cleanup"]` が `None` ではなく、その `ok` が `False` なら、あとで `unregister_llm_tool_async(name)` を呼んでください。
- どちらの呼び出しも、最長で `request_timeout` 秒待ちます（既定は 40、最大 60）。後始末で、さらに 15 秒かかることがあります。プラグインの起動に使える時間はこれより短いので、`startup` では `_async` の付かないほうを使ってください。[タイムアウト](./runtime-model#timeouts)を参照してください。
- 同じ名前に対する呼び出しは、一つずつ順番に実行されます。一つの名前で二つの方法を混ぜないでください。
- 引数が間違っていると例外になります。`ValueError`（名前、`timeout`、`request_timeout`）、`TypeError`（`handler` が呼び出せない）、`PermissionDeniedError`（`permissions` に `plugin.toml` で宣言していないものがある）、`SdkError`（プラグインがすでにその名前を持っている）です。`register_llm_tool` も同じ例外を送出しますが、`timeout` は調べません。

## ツールを使えるキャラクター {#which-character-gets-the-tool}

`role=None` なら、すべてのキャラクターがツールを使えます。あとから読み込まれたキャラクターも同じです。`role="Ling"` なら、その名前のキャラクターだけが使えます。実在するキャラクターの名前を書いてください。存在しないと、ツールは登録されません。ユーザーがそのキャラクターの名前を変えたり削除したりすると、ツールもなくなります。

一つのプラグインは、同じ名前のツールを一つしか持てません。三人のうち二人だけに使わせたいときは、名前の違うツールを二つ登録してください。

どのキャラクターが呼び出したかは、メソッドには伝わりません。それを知る必要があるなら、キャラクターごとに、名前と `role` を変えたツールを一つずつ登録します。`reply_tail=True` のツールには、追加の引数 `_ctx` が届きます。ただし、ユーザーが入力したメッセージにキャラクターが答えているときだけです。名前は `(_ctx or {}).get("lanlan_name")` で読みます。音声セッションのときと、キャラクターが自分から話しているときは入っていません。

## ツールが出てこないとき {#why-the-tool-does-not-show-up}

`@llm_tool` が登録されるのは、プラグインが起動するときの一度だけです。失敗してもやり直しはなく、プラグインにエラーも届きません。原因を調べるには、**開発者センター > サーバーログ**を開いて、ツール名で検索します。`LLM tool registered with main_server` があれば、登録は成功しています。コードの中では、`register_llm_tool_async` で同じことがわかります。

| 原因 | どうするか |
|---|---|
| プラグインが動いていない | 起動します。ツールのあるプラグインは待機しないので、`activation = "on_demand"` は効きません |
| プロジェクトが「開発中」になっている（**プラグイン工房**にあるスイッチ。N.E.K.O のタスクエージェントである使い魔が書いたプロジェクトでは、最初からオン）。ログ：`the plugin is in development` | オフにします。動いているプラグインはリロードされ、ツールが登録されます |
| その名前を、ほかのプラグインか組み込みツールが使っている。ログ：`cross-source overwrite refused` | 別の名前にします |
| `timeout` が 300 を超えている。`@llm_tool` と `register_llm_tool` は、何も言わずに受け付ける。ログ：`status=422` | 300 以下にします |
| `role` のキャラクターが存在しない。ログ：`status=404` | 名前を直します |
| N.E.K.O がまだ起動中だった、またはキャラクターが一人も読み込まれていなかった。ログ：`register_remote_tool HTTP error`、または `failed_roles=[]` の付いた `rejected` | プラグインをリロードする：**その他 > リロード** |
| `@llm_tool` が `PluginRouter` のメソッドに付いている | プラグインクラスに移します |
| `permissions` に、`plugin.toml` で宣言していないものがある。プラグインのログに `Entry not registered` と出る | 宣言するか、取り除きます |
| 音声セッションがすでに始まっていた。Gemini Live では、使えるツールが開始時に決まる | 音声セッションを始め直します |
| チャットのモデルがツールに対応していない | 別のモデルを選びます |

普通の `def` と 300 を超える `timeout` は、`neko-plugin check` がエラーとして知らせます。router に書いたツールは知らせません。

**登録されているのに、使ってくれないとき：** `description` を見直します。いつ使うのかを、ユーザーが使いそうな言葉で書いてください。

**使ってくれるのに、毎回失敗するとき：** ログでは、ツールは `__llm_tool__` のあとに名前を付けた形で出てきます。プラグインのログ（**プラグイン診断 > ログ**）に出るのは、`error_type=TypeError` のようなエラーの種類だけです。メッセージは、**開発者センター > サーバーログ** の `llm_tool_callback exception` のあとにあります。

## 制限 {#limits}

| 制限 | 値 |
|---|---|
| `timeout` | 0 より大きく 300 秒以下。既定は 30 |
| テキストチャット | 一回の返信につき、ツールの呼び出しは 3 ラウンドまで。同時に行った複数の呼び出しは、合わせて 1 ラウンドと数えます。そのあとは、ツールなしで答えることになります |
| 音声セッション | 全ツール合わせて、15 秒間に 4 回まで。それを超えた呼び出しは実行されず、キャラクターには呼び出しをやめるよう伝わります |

- 一度の呼び出しで十分な情報を返してください。小さな呼び出しを何度も重ねると、途中で打ち切られます。
- ツールが動いている間、キャラクターは待っています。時間切れになるとメソッドはキャンセルされるので、後始末は `finally` で行ってください。
- 時間のかかる作業は[バックグラウンド処理](./runtime-model#background-work)として始め、`{"status": "started"}` のような値を返しておき、結果は [push_message](./push-message) で知らせます。メソッドにはキャラクターがわからないので、[プッシュが誰に届くか](./push-message#who-receives-it)を確認してください。
- そうしたプッシュから始まった返信で、キャラクターが既定で使えるのは、自分のプラグインのツールと、組み込みの検索ツール二つだけです。[プッシュで使えるツール](./push-message#which-tools-a-push-may-use)を参照してください。
- メソッドの中で処理をブロックしないでください。[イベントループとブロッキング呼び出し](./runtime-model#event-loops-and-blocking-calls)を参照してください。

N.E.K.O のサーバー間の HTTP の取り決めは、[ランタイムツール API](/ja/api/rest/tools)にあります。プラグインからは使えません。リクエストは拒否されます。
