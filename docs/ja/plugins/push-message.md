# メッセージを送る

`push_message()` を使うと、プラグインからいつでも会話に何かを届けられます。キャラクターに話してほしい出来事、知っておいてほしい背景、チャットの吹き出し、音楽などです。エントリーの結果がキャラクターに届くしくみも、このページで説明します。

いちばん小さな完成例です。プラグインが起動した直後と、その後 1 時間ごとに、キャラクターがストレッチをすすめます。

```python
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, timer_interval


@neko_plugin
class StretchPlugin(NekoPluginBase):
    @timer_interval(id="stretch", seconds=3600, description="軽いストレッチをすすめる。")
    async def stretch(self, **_):
        self.push_message(
            parts=[{"type": "text", "text": "{MASTER_NAME} はそろそろ立ち上がって、少し体を伸ばすとよさそうです。"}],
            metadata={"speech_only": True},
        )
```

キャラクターは、この文章を読み上げるわけではありません。プラグインからのメッセージとして受け取り、自分の言葉で話します。[`speech_only`](#speech-only-speech-only) は「話すだけでよく、ツールは使わなくてよい」という宣言です。こうした文章の書き方は[キャラクターのための文章](./character-dialogue)で説明しています。

`plugin.toml` で権限を宣言し、ユーザーに見せる理由を書きます。詳しくは[権限](./permissions#declare-what-you-use)を参照してください。

```toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "キャラクターが軽いストレッチをすすめられるようにするため" }
```

## どの呼び出しを使うか {#which-call-do-i-need}

| やりたいこと | 使うもの |
|---|---|
| キャラクターに何かを伝える、テキストや画像を表示する、曲を流す | `self.push_message(...)`（このページ） |
| キャラクターが頼まれて実行したエントリーの結果を伝える | エントリーの戻り値。[`finish()` の届け方](#finish-delivery-modes)を参照 |
| キャラクターが呼び出したツールに答える | ツールの戻り値。[何を返すか](./tool-calling#what-to-return)を参照 |
| チャットやタスク画面に、ボタンや自分で作ったレイアウトを出す | `create_card()` / `create_view()`。[カード](./chat-cards)を参照 |
| キャラクターの返信のすぐあとに画像を出す | `ctx.reply_tail`。[返信のあとに画像を出す](./reply-tail)を参照 |

一つの出来事には、一つの方法だけを使ってください。エントリーの中で `ai_behavior="respond"` のプッシュを送り、さらに普通の結果も返すと、キャラクターは同じ知らせを二度受け取ります。

## パラメーター {#parameters}

`self.push_message(...)` は普通の関数です。`await` は付けません。引数はすべて名前を付けて渡します。

| パラメーター | 既定値 | 意味 |
|---|---|---|
| `parts` | なし | 送る内容。dict のリストです。[`parts` の種類](#parts-types)を参照 |
| `visibility` | `[]` | ユーザーに見せる場所。`"chat"`、`"hud"`、その両方、またはどこにも出さない |
| `ai_behavior` | `"respond"` | キャラクターが内容をどう扱うか。`"respond"`、`"read"`、`"blind"` のどれか |
| `target_lanlan` | なし | 受け取るキャラクターの名前。[誰に届くか](#who-receives-it)を参照 |
| `priority` | `0` | 待っている `respond` のプッシュの順番。数が大きいほど先になります |
| `coalesce_key` | なし | 同じキーのプッシュがまだ待っていれば、新しいもので置き換えます。[後述](#keep-waiting-pushes-fresh)します |
| `metadata` | なし | 意味が決まっているキーは [`speech_only`](#speech-only-speech-only) と [`expires_in_s`](#keep-waiting-pushes-fresh) です。自分で決めたキーはメッセージと一緒に保存されます |
| `source` | `""` | 自由に付けられるタグ。メッセージと一緒に保存されます。ユーザーには見えません。チャットの吹き出しに出るのはプラグイン ID です |

- `visibility` や `ai_behavior` に未知の値を渡すと `ValueError` になります。
- 型が違うと `TypeError` になります。たとえば `["chat"]` ではなく `visibility="chat"` と書いた場合、`parts` の要素が dict でない場合、`data` が bytes でない場合です。
- `parts` の `type` や `action` が未知の値のときは、エラーにならず、何も起こりません。

古いパラメーター（`message_type`、`content`、`binary_data`、`delivery`、`reply` など）もまだ動きますが、`neko-plugin check` が警告を出します。今後のリリースで削除される予定です。[新旧の対応表](/changelog/plugin-push-message-v2)を参照してください。

### 独立した二つの軸 {#the-two-axes}

`visibility` と `ai_behavior` は互いに影響しません。前者はユーザーに対する設定、後者はキャラクターに対する設定です。

| `visibility` | ユーザーに見えるもの |
|---|---|
| `[]`（既定） | プラグインからは何も見えません。キャラクターが返信すれば、その返信だけが見えます |
| `["chat"]` | チャットの吹き出しにテキストと画像が出ます。吹き出しにはプラグイン ID が付きます |
| `["hud"]` | 実行中のタスクを表示する小さなフローティングウィンドウ（タスク HUD）に、プラグイン名付きで一言出ます。約 4 秒で消え、長いテキストはもう少し残ります。実行中のタスクがないときは、HUD が自分から出てきて表示します |

ユーザーに必ず見てほしいものには `"chat"` を使ってください。HUD の一言は数秒で消えます。どちらの場合も、その時点でキャラクターのページ（キャラクターが表示されているウィンドウ）が開いている必要があります。開いていなければ、テキストは失われます。

HUD の一言について、知っておくことが 6 つあります。

- ほかの場所では見えないテキストのためのものです。`"chat"` も指定した場合や、`ai_behavior="respond"` を使った場合、この一言は出ません。テキストは、**にゃんパワー**ボタンで開く小さなパネルのステータス行に入るだけです。
- 古い書き方の `delivery="silent"` と `reply=False` でも、この一言は出ません。テキストはこれまでどおり、そのステータス行に入るだけです。一言を出すには `visibility=["hud"], ai_behavior="blind"` を指定してください。
- 短く書いてください。HUD が折りたたまれている間は、最初の 8 行までしか表示されません。全文は、ユーザーが HUD を開くと見られます。
- 有効なのは最新の 1 件だけです。前の一言が表示されている間に届いたプッシュは、それが終わるのを待ちます。ほかに待っているものがあれば置き換えます。
- 1 つのプラグインの一言が自分から出てくるのは、1 分間に 3 回までです。それを超えると、最新の 1 件が待ちます。
- ユーザーはタスク HUD をオフにできます。オフのときは何も表示されません。

| `ai_behavior` | キャラクターの動き |
|---|---|
| `"respond"`（既定） | 内容を読み、手が空きしだい話し始めます |
| `"read"` | 内容を読みますが、黙っています。あとで話題にすることはあります |
| `"blind"` | 内容をまったく知りません |

## よく使う組み合わせ {#common-combinations}

```python
# 1. キャラクターがそのことを話す
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} が試合に 3 対 1 で勝ちました。"}],
    metadata={"speech_only": True},
)

# 2. キャラクターは知っているが、自分からは話し始めない
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "{MASTER_NAME} が新しい試合を始めました。"}],
)

# 3. ユーザー向けのチャットの吹き出し。キャラクターは知らない
self.push_message(
    visibility=["chat"],
    ai_behavior="blind",
    parts=[{"type": "text", "text": "リプレイ：https://example.com/replays/42"}],
)

# 4. テキストと画像を、ユーザーとキャラクターの両方に
self.push_message(
    visibility=["chat"],
    parts=[
        {"type": "text", "text": "{MASTER_NAME} の試合の最終スコアボードです。"},
        {"type": "image", "data": image_bytes, "mime": "image/png"},
    ],
)
```

ユーザーには細かい内容をすべて見せて、キャラクターには要点だけ話してほしいときは、プッシュを二つ送ります。詳しい内容は 3 番の形で、短くまとめたものは 1 番の形で送ってください。

## `parts` の種類 {#parts-types}

| `type` | フィールド | 効果 |
|---|---|---|
| `text` | `text`（文字列） | テキスト |
| `image` | `data`（bytes）と `mime`。または [`ctx.images.upload()`](#image-upload-ctx-images-upload) が返した part | 画像 |
| `ui_action` | `action` と、それぞれに必要なフィールド | 音声を再生します。[後述](#play-audio)します |
| `audio`、`video` | | 受け付けますが、キャラクターにもチャットにも届きません |

- **JSON ではなく文章を書いてください。** プッシュのテキスト全体が JSON オブジェクトだと、キャラクターに届くのは `message` か `content` キーの値だけです。どちらもない場合や、テキストが JSON 配列の場合は、「通知を受信」とだけ届きます。HUD に出るのも、同じように削られたテキストです。チャットの吹き出しには元のテキストが出ます。
- **画像の URL は使えません。** `url` が Web サイトを指す画像は無視されます。プラグインで画像をダウンロードし、その bytes を送ってください。`data` と `url` を両方持つ part は捨てられます。
- **画像の形式。** チャットの吹き出しに出せるのは PNG、JPEG、GIF、WebP、BMP で、`mime` が `image/` で始まるものだけです。フレーム数は最大 300、フレーム数 × 幅 × 高さは最大 16777216 です。静止画は一フレームと数えます。これを超えた画像は吹き出しに出ません。
- **順序。** チャットの吹き出しは `parts` の順序を守ります。キャラクターには、先に画像がすべて届き、そのあとにテキストがひとまとまりで届きます。どの画像の説明なのかは、一つのテキストの中に書いてください。たとえば「最初の画像は…、次の画像は…」のようにします。
- **アニメーション。** GIF、WebP、APNG は、`data` に bytes を入れて送れば、チャットの吹き出しの中で動きます。キャラクターに見えるのは最初のフレームだけです。
- **書式。** チャットの吹き出しは Markdown を表示できます。空白と改行をそのまま残したいときは、[カード](./chat-cards)で `<pre><code>` を使ってください。
- **リンク、ファイルパス、コード**は、キャラクターが読む前に短くされることがあります（[リンク、パス、コード](./character-dialogue#links-paths-and-code)を参照）。これらはチャットの吹き出しに入れてください。

### 名前の入る文章 {#role-aware-text}

ユーザーの名前は `{MASTER_NAME}`、キャラクターの名前は `{LANLAN_NAME}` と書きます。N.E.K.O が実際の名前に置き換えます。f-string の中では `{{MASTER_NAME}}` のように波かっこを二重にしてください。詳しくは[文章の中の名前](./character-dialogue#names-in-your-text)を参照してください。

### 音声を再生する {#play-audio}

チャットのページが再生するのは、あらかじめ登録された音楽サイトの音声だけです。それ以外のサイトを使うときは、ホストを追加します。ページを再読み込みすると追加したホストは消えるので、何かを再生するプッシュには毎回入れてください。

```python
from urllib.parse import quote

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry

MUSIC_HOST = "music.example.com"


@neko_plugin
class RadioPlugin(NekoPluginBase):
    @plugin_entry(id="play_track", description="ラジオのアーカイブから、ID で指定した曲を一曲流す。")
    async def play_track(self, track_id: str, **_):
        url = f"https://{MUSIC_HOST}/tracks/{quote(track_id, safe='')}.mp3"
        result = self.push_message(
            ai_behavior="blind",
            parts=[
                {"type": "ui_action", "action": "media_allowlist_add", "domains": [MUSIC_HOST]},
                {"type": "ui_action", "action": "media_play_url", "url": url, "name": track_id},
            ],
        )
        if not result["submitted"]:
            return Err(SdkError("プレーヤーにつながりませんでした"))
        return Ok({"reply": f"{track_id} の再生をプレーヤーに頼みました。"})
```

| `action` | フィールド |
|---|---|
| `media_play_url` | `url`（必須）、`name`、`artist` |
| `media_allowlist_add` | `domains`：`https://` の URL で使うホスト名のリスト。サブドメインも含みます。`http_urls`：`http://` の URL 全体のリスト。完全に一致したものだけが対象です |

上の例のように、自分で決めたホストだけを追加してください。ホストや URL 全体を引数から受け取ってはいけません。モデルや見知らぬ人が書いたものかもしれないからです。

`visibility` と `ai_behavior` は `ui_action` に影響しません。実際に再生されたかどうかは、プラグインには知らされません。プラグインの Web ページからホストを追加することはできないので、`ui_action` は Python から送ってください。

## 誰に届くか {#who-receives-it}

プッシュは一人のキャラクターに届きます。その名前を `target_lanlan` に渡してください。エントリーでは、`_ctx` から名前を取り出せます。

```python
@plugin_entry(id="start_watch", description="配信ルームを見守り、起きたことを知らせる。")
async def start_watch(self, room: str, _ctx: dict | None = None, **_):
    # あとでタイマーやバックグラウンドの処理から送るプッシュのために、名前を覚えておく
    self.character = (_ctx or {}).get("lanlan_name")
    ...
```

- `__init__` で `self.character = None` としておきます。そうすれば、エントリーが一度も呼ばれないうちでも、タイマーからプッシュを送れます。
- 名前が入るのは、Agent、カード、ビューがエントリーを呼んだときです。プラグイン管理画面、自分のパネル、ほかのプラグインからの呼び出しには、名前がありません。
- `push_message()` は、呼び出し元のキャラクターを自動では選びません。
- 名前がないときや、その名前のキャラクターがいないときは、ページが開いているキャラクターに届きます。ページが一つも開いていない場合と、複数のキャラクターのページが開いている場合は、プッシュは捨てられます。それでも `submitted` は `True` です。
- 複数のキャラクターに届けたいときは、一人ずつプッシュを送ってください。
- `ui_action` は、名前がないときや、その名前のキャラクターがいないとき、開いているすべてのページに届きます。
- `@llm_tool` のハンドラーには、どのキャラクターが呼んだのかは通常知らされません。[ツールを使えるキャラクター](./tool-calling#which-character-gets-the-tool)を参照してください。

## プッシュで使えるツール {#which-tools-a-push-may-use}

プッシュは、ユーザーの頼みごとではありません。キャラクターがプッシュに応えるとき、既定で使えるのは次のものだけです。

- **そのプラグイン自身**が登録した[チャットツール](./tool-calling)
- 組み込みの検索ツール二つ（キャラクターの記憶と、ナレッジベース）

使い魔（N.E.K.O のタスクエージェント）に仕事を任せること、設定を変えること、ほかのプラグインのツールを呼ぶことはできません。それでもモデルが呼び出そうとした場合、その呼び出しは実行されず、会話履歴にも残りません。メッセージに頼みごとが含まれていても、まだ何も済んでいないことはキャラクターに伝えられています。キャラクターは、誰が何を望んでいるのかをユーザーに話し、ユーザーの返事を待ちます。

- **作業は自分のコードで済ませ**、結果をプッシュしてください。キャラクターがやってくれることを当てにしないでください。
- ほかのプラグインを使うときは、[`self.plugins.call_entry(...)`](./sdk-reference#call-another-plugin) でそのエントリーを呼びます。
- ユーザーは、にゃんパワーの**設定 > よく使う設定 > プラグインのプッシュ**で、特定のプラグインだけをこの制限から外したり、制限そのものをオフにしたりできます。同梱の「メモリマインダー」は最初から外れています。プラグインの側から外すよう求めることはできないので、外れている前提の機能は作らないでください。
- 複数のプッシュに、一つのターンでまとめて応えることがあります。そのときは、プッシュを送ったそれぞれのプラグインのツールを使えます。制限のないものにも同じターンで応える場合は、すべてのツールが使えます。制限のないものとは、制限から外れたプラグインのプッシュ、タスクの結果、N.E.K.O 自身のメッセージです。
- この制限は、リアルタイム音声、`ai_behavior="read"`、ユーザーの次のメッセージと一緒に届くプッシュには適用されません。

### 話すだけでよいとき：`speech_only` {#speech-only-speech-only}

ひとこと話すだけでよいプッシュなら、そう宣言します。

```python
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} が戦車を撃破しました。"}],
    metadata={"speech_only": True},
)
```

キャラクターには、このターンは話すだけだと伝えられます。それでもモデルがツールを呼び出した場合、その呼び出しは実行されず、会話履歴にも残りません。

- 試合の実況、お知らせ、そして他人の言葉を伝えるもの（配信のコメント、グループのメッセージ、投げ銭のコメント）では、必ず宣言してください。宣言がないと、見知らぬ人のひとことで、キャラクターがあなたのプラグインのツールを呼び出してしまうことがあります。
- キャラクターに自分のプラグインのツールを呼んでほしいときは、宣言しないでください。
- 有効なのは真偽値の `True` だけです。N.E.K.O が文章から推測することはありません。
- 制限から外れたプラグインでも、ユーザーが制限をオフにしていても、この宣言は有効です。
- 一つのターンに複数のプッシュがある場合、すべてが宣言していれば、ツールは一つも動きません。そうでなければ、上の検索ツール二つと、宣言していないプッシュを送ったプラグインのツールを使えます。
- 上の制限と同じく、リアルタイム音声、`"read"`、ユーザーの次のメッセージと一緒に届くプッシュでは効果がありません。

## いつ話すか {#when-she-speaks}

### `respond` {#respond}

`respond` のプッシュは、キャラクターの手が空くまで待ちます。次の条件がそろうと、手が空いたことになります。

- 書いている途中でも話している途中でもなく、最後の言葉が終わってから 2 秒以上たっている
- リアルタイム音声では、ユーザーが 8 秒間黙っている
- ミニゲームや「一緒に見る」が会話を引き継いでいない

手が空くと、待っているものすべてに**一つの**ターンで応えます。`priority` が高いものが先で、同じなら届いた順です。優先度がどれだけ高くても、キャラクターの話を途中で止めることはありません。

| 場合 | どうなるか |
|---|---|
| キャラクターの手が空かず、プッシュが 90 秒より長く待った | 捨てられます |
| 一人のキャラクターに 50 個を超えるプッシュ、または 32 MiB を超える画像がたまった | 優先度のいちばん低いプッシュから捨てられます。同じ優先度なら新しいものが先です |
| ユーザーがキャラクターを引っ込めている（猫モード）、または指定したキャラクターのページが閉じている | 50 個までのプッシュが**時間の制限なしに**待ちます。それを超えると、いちばん古いものから捨てられます。キャラクターは戻ってきてから応えます |

### `read` {#read}

- テキストチャットでは、ユーザーの次のメッセージと一緒にキャラクターに届きます。
- リアルタイム音声では、音声セッションがバックグラウンドで更新されたときにテキストが届きます。それまでに数ターンかかることがあります。待てない内容なら `respond` を使ってください。
- 待てるプッシュは 50 個までです。それを超えると、いちばん古いものから捨てられます。時間の制限はありません。

### 待っているプッシュを古くしない {#keep-waiting-pushes-fresh}

プッシュが捨てられたか、置き換えられたか、話されたかは、プラグインには知らされません。スコア、進み具合、センサーの値など、時間がたつと古くなるものには、次の二つを両方設定してください。

```python
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": f"スコアは今、{home} 対 {away} です。"}],
    coalesce_key=f"{self.plugin_id}:score",
    metadata={"expires_in_s": 60},
    target_lanlan=self.character,
)
```

- `coalesce_key`：同じキーのプッシュが待っていれば、新しいプッシュで置き換えます。メッセージの種類ごとに一つのキーを使ってください。キーはすべてのプラグインで共有されるので、先頭に自分のプラグイン ID を付けます。キーがなければ、何も置き換えません。
- `metadata["expires_in_s"]`：この秒数が過ぎてもまだ待っているプッシュは捨てられます。0 より大きい数にしてください。それ以外の値は無視されます。

どちらも `respond` と `read` の両方で使えます。ただし、`read` のプッシュの画像は取り消せません。画像はすぐに渡されるからです。

## サイズの制限 {#size-limits}

### テキスト {#text}

| テキスト | 上限 |
|---|---|
| 一つのプッシュのうち、キャラクターが読むテキスト | 1,000 トークン |
| 一つのターンでキャラクターが読むテキスト（待っているプッシュの合計） | 3,000 トークン |
| HUD のテキスト | 200 トークン |

これより長いテキストは、末尾が切り落とされます。ターンに入りきらない `read` のプッシュは切り落とされず、次のターンを待ちます。チャットの吹き出しにはテキストがすべて出ます。

### 画像 {#images}

| 画像の用途 | 枚数 | 合計サイズ |
|---|---|---|
| `respond` | 8 | 8 MiB |
| `read` | 3 | 8 MiB |
| `["chat"]` | 8 | `data` に入れた画像は 8 MiB、アップロードした画像は上限なし |

- `respond`：キャラクターに届くのは、一つのプッシュにつき最初の 8 枚です。この上限はターン全体にも当てはまります。画像が入りきらないプッシュは、次のターンを待ちます。
- `read`：一つのプッシュから最初の 8 枚を取り、テキストチャットではそのうち**最後の** 3 枚だけを残します。この 3 枚分の枠は、すべてのプラグインで共有です。会話が行われていないとき、画像は捨てられます。
- どんな大きさの画像を送っても、キャラクターが見るのは最大 1280 × 720 ピクセルです。チャットの吹き出しでは、送った大きさのままです。
- 音声モデルが画像を見られない場合、`respond` の画像は言葉による説明になってキャラクターに届き、`read` の画像は捨てられます。

### プッシュ全体 {#the-whole-push}

`parts` と `metadata` をすべて含めたプッシュ全体の上限は、`MESSAGE_PLANE_PAYLOAD_MAX_BYTES` = 524288 バイト（512 **KiB**）です。`data` に入れた画像はファイルサイズの 4/3 を使うので、画像一枚なら**約 383 KiB**までです。どちらも既定値で、N.E.K.O を動かす人は、環境変数 `NEKO_MESSAGE_PLANE_PAYLOAD_MAX_BYTES` で上限を変えられます。

大きすぎるプッシュはまったく送られず、テキストも一緒に失われます。戻り値に `payload_too_large` と出て、プラグインのログにはどの part が大きすぎるかが出ます。もっと大きな画像には `ctx.images.upload()` を使ってください。

## 画像のアップロード：`ctx.images.upload()` {#image-upload-ctx-images-upload}

`data` に入らない大きな画像を受け取り、`push_message()` で使える画像の part を返します。

```python
try:
    image_part = await self.ctx.images.upload(image_bytes)
except Exception as error:
    # 大きすぎる、画像ではない、または時間内に応答がない
    self.logger.warning("画像をアップロードできませんでした: %s", type(error).__name__)
else:
    self.push_message(
        visibility=["chat"],
        parts=[{"type": "text", "text": "{MASTER_NAME} に頼まれた写真です。"}, image_part],
    )
```

アップロードしただけでは、画面には何も出ず、キャラクターにも何も伝わりません。返ってきた part はすぐにプッシュし、保存しないでください。画像はメモリにしか置かれないので、再起動したときや、新しい画像がたくさん届いたときに消えます。

| 制限 | 値 | 超えた場合 |
|---|---|---|
| ファイルサイズ | `MAX_SOURCE_IMAGE_BYTES` = 33554432（32 MiB） | `ValueError` |
| 幅 × 高さ | `MAX_SOURCE_IMAGE_PIXELS` = 16777216 | `ValueError` |
| JPEG に変換したあとのサイズ | `MAX_UPLOADED_IMAGE_BYTES` = 8388608（8 MiB） | `ValueError` |
| いちばん長い辺 | `MAX_IMAGE_EDGE` = 2048 | 縮小します。エラーにはなりません |
| `timeout` | 3 秒、最大 30 秒 | `TimeoutError` |

画像ではないファイルは `OSError`、アップロードの失敗は `RuntimeError` になります。

結果は必ず一フレームの JPEG です。アニメーションは最初のフレームだけが残り、透明な部分は白くなります。`mime` 引数は受け付けますが、無視されます。

ライフサイクルのハンドラー（`startup`、`shutdown`、`freeze` など）の中からは呼べません。呼ぶと `RuntimeError` になります。

## 送信の結果 {#submission-result}

`push_message()` は dict を返します。`submitted` は、プッシュがプラグインから送り出されたかどうかを示します。キャラクターに届いたか、キャラクターが応えたか、音声が再生されたかまではわかりません。

```python
result = self.push_message(parts=[{"type": "text", "text": "ダウンロードが終わりました。"}])
if not result["submitted"]:
    # ログに残すのは理由だけ。メッセージの本文は残さない
    self.logger.warning("プッシュを送れませんでした: %s", result.get("reason"))
```

| `reason` | 意味 | どうするか |
|---|---|---|
| `backpressure` | 一度に送られたメッセージが多すぎます | 少し待ってからもう一度送ります |
| `transport_error` | 送信に失敗しました | 少し待ってからもう一度送ります |
| `transport_unavailable` | N.E.K.O につながっていません | 少し待ってからもう一度送ります |
| `payload_too_large` | プッシュが[サイズの上限](#the-whole-push)を超えています | 小さくします。同じプッシュは何度送っても失敗します |

失敗したプッシュを N.E.K.O が送り直すことはありません。

`submitted` が `True` なのに何も起こらないときは、次の点を確認してください。

1. そのキャラクターのページだけが開いていて、ほかのキャラクターのページは開いていない。または `target_lanlan` を指定している。[誰に届くか](#who-receives-it)を参照してください。
2. `ai_behavior` が `"respond"` になっている。`"read"` のプッシュは、ユーザーの次のメッセージを待ちます。
3. キャラクターの手が空かない状態が、90 秒より長く続いていない。[いつ話すか](#when-she-speaks)を参照してください。
4. テキストが JSON ではなく、普通の文になっている。[`parts` の種類](#parts-types)を参照してください。

## `finish()` の届け方 {#finish-delivery-modes}

エントリーが終わると、その結果は `push_message()` を使わなくてもキャラクターに届きます。この節で説明するのは、Agent がエントリーを直接呼んだ場合です。結果はタスクを頼んだキャラクターに届くので、名前を指定する必要はありません。

ほかの相手がエントリーを呼んだときは、`delivery`、`result_kind`、`expires_in_s` は効きません。結果は、使い魔、プラグイン管理画面、自分のパネル、ほかのプラグインなど、呼び出し元に返ります。[Agent がエントリーを呼ぶしくみ](./entries#how-the-agent-calls-an-entry)を参照してください。

```python
@plugin_entry(
    id="sync_notes",
    description="ユーザーのノートを同期する。",
    llm_result_fields=["summary"],
)
async def sync_notes(self, **_):
    count = await self.sync_all()
    return await self.finish(data={"summary": f"{count} 件のノートを同期しました。"}, delivery="passive")
```

`finish()` は何も送りません。戻り値を組み立てるだけなので、必ず `return await self.finish(...)` と書いてください。`Ok({...})` を返すのは、`delivery="proactive"` と同じです。

キャラクターに `data` の全部が見えるわけではありません。見えるのは `llm_result_fields` に並べたフィールドです。何も並べなければ `data["reply"]` が見えます。どちらもなければ、「done」とだけ伝えられます。テキストは 200 トークンで切られます。詳しい決まりは [AI に見せる内容を選ぶ](./entries#controlling-what-the-ai-sees)にあります。

| `delivery` | キャラクターの動き |
|---|---|
| `"proactive"`（既定） | 手が空きしだい結果を伝えます。[`respond`](#respond) と同じです |
| `"passive"` | 黙っていて、あとで知ります。[`read`](#read) と同じです |
| `"silent"` | 結果を知ることはありません |

どの場合も、にゃんパワーのタスク画面には、終わったタスクが結果の冒頭と一緒に並ぶので、ユーザーはそこで確認できます。

`reply=True` と `reply=False` は、`"proactive"` と `"silent"` の古い書き方で、非推奨です。

### 結果の意味：タスクの報告か、イベントか {#result-semantics-task-report-vs-event}

既定では、キャラクターには「プラグインのタスクが終わったので報告するように」と伝えられます。状態の確認や「開始しました」という返事では、これは不自然です。そういう結果はイベントとして宣言してください。そうすると、キャラクターは応えるべき新しいメッセージとして受け取ります。

```python
@plugin_entry(
    id="service_status",
    description="レコーダーが動いているか確認する。",
    llm_result_fields=["summary"],
    metadata={"result_kind": "event", "expires_in_s": 30},
)
async def service_status(self, **_):
    return Ok({"summary": "レコーダーは動いています。"})
```

一回の呼び出しだけ変えたいときは、`finish()` に `meta={"agent": {"result_kind": "event", "expires_in_s": 10}}` を渡します。エントリーの `metadata` より優先されます。

`expires_in_s` を付けると、この秒数が過ぎてもまだ待っている結果は捨てられます。エントリーの結果では、`"event"` と一緒に使ったときだけ効きます。失敗した結果と、途中で行き詰まった結果は、必ずタスクの報告になります。
