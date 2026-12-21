# 返信のあとに画像を出す

`ctx.reply_tail` を使うと、キャラクターのテキスト返信のすぐあとに、スタンプなどの画像を出せます。画像はユーザーだけに向けたものです。キャラクターには見えず、新しい返信も始まりません。

いちばん小さな完成例です。およそ五回に一回の返信のあとに、プラグインの `stickers` フォルダーから GIF をランダムに一つ選んで付けます。

```python
import asyncio
import random

from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class StickerPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        try:
            result = await self.ctx.reply_tail.subscribe("after_reply")
        except Exception as error:
            self.logger.warning("スタンプを使えません: %s", type(error).__name__)
        else:
            if not result["ok"]:
                self.logger.warning("スタンプを使えません: %s", result["reason"])

    @plugin_entry(
        id="after_reply",
        description="テキスト返信が終わるたびに N.E.K.O が呼び出す。",
        metadata={"agent_hidden": True},
    )
    async def after_reply(self, text: str, user_text: str, has_attachments: bool, _ctx: dict | None = None):
        original = (_ctx or {}).get("host_reply")
        if original is None or has_attachments:
            return
        image = await self.select_image(user_text, text)
        if image is None:
            return
        await self.ctx.reply_tail.register(
            original,
            registration_id="sticker",
            parts=[{"type": "image", "data": image, "mime": "image/gif"}],
        )

    async def select_image(self, user_text: str, text: str) -> bytes | None:
        # ここに自分の選び方を書く。二つの文章はログに残さない
        if random.random() > 0.2:
            return None
        stickers = sorted((self.plugin_dir / "stickers").glob("*.gif"))
        if not stickers:
            return None
        return await asyncio.to_thread(random.choice(stickers).read_bytes)
```

画像を付けられるのは、ユーザーが**チャットに入力した**メッセージへの返信だけです。リアルタイム音声、音声入力、キャラクターから話し始めたメッセージ、プッシュへの返信、Agent からのメッセージには付きません。それ以外のときに画像を見せたければ、[`push_message()`](./push-message) を使ってください。

画像を付けるには `plugin_sdk.main_agent.messages:push` の権限が必要です。`subscribe()` には `plugin_sdk.main_agent.conversations:read` も必要です。エントリーが会話の文章を受け取るからです。どちらも `plugin.toml` で宣言します。[権限](./permissions#declare-what-you-use)を参照してください。

```toml
[permissions.require]
"plugin_sdk.main_agent.conversations:read" = { reason = "会話に合うスタンプを選ぶため" }
"plugin_sdk.main_agent.messages:push" = { reason = "キャラクターの返信のあとにスタンプを出すため" }
```

## 二つの方法 {#two-ways}

| | 誰が決めるか | 使う場面 |
|---|---|---|
| [ツール呼び出しのあと](#fixed-follow-up-after-a-tool-call) | キャラクターがあなたの `@llm_tool` を呼ぶ | キャラクターがツールでしたことに、画像が結び付いているとき |
| [返信のたびに](#decide-after-any-reply) | プラグインが、返信が終わるごとに決める | 自分のルールで決め、キャラクターは画像のことを知らなくてよいとき |

どちらの場合も、`host_reply` というコンテキストを受け取り、`ctx.reply_tail.register()` に渡します。これは、その一回の呼び出しと、その一つの返信だけのものです。中身を変えずに渡し、あとで使うために取っておいたり、ログに残したりしないでください。

## ツール呼び出しのあとに決まった画像を出す {#fixed-follow-up-after-a-tool-call}

ツールに `reply_tail=True` を付けます。ハンドラーは `_ctx` か `**kwargs` を受け取れる必要があります。

```python
@llm_tool(
    name="draw_card",
    description="山札からカードを一枚引き、どのカードだったかをユーザーに伝える。",
    reply_tail=True,
)
async def draw_card(self, _ctx: dict | None = None, **_):
    card = self.deck.draw()
    original = (_ctx or {}).get("host_reply")
    if original is not None:
        try:
            await self.ctx.reply_tail.register(
                original,
                registration_id="card",
                parts=[{"type": "image", "data": card.image, "mime": "image/png"}],
            )
        except Exception as error:
            self.logger.warning("カードの画像を付けられませんでした: %s", type(error).__name__)
    return {"card": card.name}
```

画像は、返信が終わって最後の文が出たあとに表示されます。ツールの中で返信を待たないでください。キャラクターが続きを話すのは、ツールが値を返してからです。

リアルタイム音声など、画像を付けられない返信では `host_reply` がありません。その場合でも役に立つ結果を返すツールにしてください。キャラクター自身に見てほしい画像は、これとは別のしくみです。[画像](./tool-calling#pictures)を参照してください。

## 返信のたびに自分で決める {#decide-after-any-reply}

`await self.ctx.reply_tail.subscribe("after_reply")` を呼ぶと、返信が終わるたびに、N.E.K.O がエントリー `after_reply` を呼び出します。エントリーが受け取るのは次のものです。

| 引数 | 値 |
|---|---|
| `text` | チャットに表示されたとおりの、キャラクターの返信 |
| `user_text` | ユーザーのメッセージ |
| `has_attachments` | プラグインがこの返信にすでに画像を付けていれば `True`（たとえばツールから） |
| `_ctx["host_reply"]` | `register()` に渡すコンテキスト |
| `_ctx["lanlan_name"]` | キャラクターの名前 |

- エントリーが終わる前に `register()` を呼んでください。あとから呼んでも拒否されます。
- 戻り値は無視されます。チャットはエントリーが終わるのを待ちません。
- 失敗した返信、途中で止められた返信、空の返信では呼ばれません。
- `metadata={"agent_hidden": True}` を付けると、Agent がこのエントリーをタスクとして呼ぶことはなくなります。

`subscribe()` のオプションです。

| 引数 | 既定値 | 意味 |
|---|---|---|
| `role` | なし | 一人のキャラクターの名前。指定しなければ、すべてのキャラクターの返信が対象です |
| `handler_timeout` | `15.0` | エントリーが使える秒数。15 を超える値はエラーになります |

同じエントリーでもう一度 `subscribe()` を呼ぶと、前の購読は新しいものに置き換わり、まだ動いている呼び出しはキャンセルされます。購読を解除するときは `await self.ctx.reply_tail.unsubscribe("after_reply")` を呼びます。プラグインを停止したときも、購読は終わります。

エントリーの ID は `_` で始めてはいけません。また、N.E.K.O がそのエントリーを知っている必要があります。使えるのは次のものです。

- プラグインクラスの `@plugin_entry` メソッド
- `plugin.toml` の `[[plugin.entries]]` で、プラグインクラスのメソッドを指しているもの
- `register_dynamic_entry()` で追加したエントリー
- `__routers__` に入れたルーターのエントリー。`prefix` のないルータークラスか、ルーターのインスタンスです。インスタンスの場合は、prefix も ID に含めます

`include_router()` に渡しただけのルーターのエントリーは使えません。[PluginRouter](./router) を参照してください。`subscribe()` はこれを確認しません。`ok` は返りますが、エントリーは一度も呼ばれません。

N.E.K.O は購読の情報をメモリに置いています。プラグインの動作中に N.E.K.O のメインサービスが再起動したときや、プラグインの起動時にメインサービスにつながらなかったときは、購読がない状態になります。プラグインをリロードするか、`subscribe()` をもう一度呼んでください。

## 制限とエラー {#limits-and-errors}

| 制限 | 値 |
|---|---|
| 一回の `register()` で渡せる画像 | 1 枚か 2 枚。type が `image` の part だけです |
| 一回の `register()` のサイズ | エンコード後で 2 MiB。画像ファイルにして約 1.5 MiB です |
| 画像の渡し方 | `data` と、`image/` で始まる `mime`。または [`ctx.images.upload()`](./push-message#image-upload-ctx-images-upload) が返した part。Web サイトの URL は使えません |
| `data` の形式 | PNG、JPEG、GIF、WebP、BMP |
| `data` のピクセル数 | フレーム数 × 幅 × 高さが最大 16777216、フレーム数は最大 300。静止画は一フレームと数えます |
| アニメーション | `data` で送ればそのまま動きます。アップロードした画像は最初のフレームだけになります |
| `host_reply` の有効期間 | 呼び出しの開始から 120 秒。それより長くかかった返信では、画像が失われます |
| チャットが折りたたまれているとき | キャラクターの返信が見えるようになるまで、画像は最大 120 秒待ちます。過ぎると捨てられます |
| 購読の数 | プラグインごとに 2、全プラグインの合計で 8 |
| 同時に動くエントリーの呼び出し | 全プラグインの合計で 8。それを超えた分は飛ばされます |
| `text` と `user_text` の長さ | それぞれ 65,536 文字。超えるとエントリーは呼ばれません |

複数のプラグインが一つの返信に画像を付けたとき、その順序は決まっていません。

`register()`、`status()`、`cancel()` は dict を返します。`status` は何が起きたかを示します。`accepted` は、`registered` と `submitted` のときに `True` です。

| `status` | 意味 |
|---|---|
| `registered` | 受け付けました。返信が終わると送られます |
| `submitted` | チャットのページに送りました。表示されたという保証ではありません |
| `cancelled` | 送られません。`reason` を見てください |
| `failed` | 拒否されたか、失われました。`reason` を見てください |
| `uncertain` | 送っている途中か、送信が途中で切れました。送り直さないでください |

今の状態をもう一度知りたいときは `await self.ctx.reply_tail.status(original, registration_id="card")` を使います。まだ送られていない画像は `await self.ctx.reply_tail.cancel(original, registration_id="card")` で取り消せます。同じ ID と同じコンテキストで `register()` をもう一度呼んでも、新しく送られるものはありません。`duplicate` が `True` になった、今の状態が返ります。

| `reason` | どうするか |
|---|---|
| `invalid_context` | `host_reply` を変えずに、120 秒以内に渡してください |
| `invalid_attachment` | type が `image` の part を 1 個か 2 個渡してください。それぞれ `data` か `url` のどちらか一方だけを入れます。ID は 1 から 128 文字です |
| `attachment_too_large` | 画像を小さくしてください |
| `invalid_image` | 上の形式の画像として読めない、ピクセルやフレームが多すぎる、`mime` が画像のものではない、または Web サイトの URL です |
| `reply_closed` | 返信はもう閉じています。ツールやエントリーが終わる前に `register()` を呼んでください |
| `registration_not_found` | この ID の画像はありません |
| `capacity` | 全プラグインの合計で、処理が多すぎます。この画像は見送ってください。`subscribe()` の場合は、あとでもう一度試してください |
| `plugin_capacity` | `subscribe()` だけで出ます。このプラグインの購読がすでに 2 件あります。先に一つ解除してください |

これ以外の理由は、普通に起こる失敗です。たとえば `reply_interrupted`、`expired`、`connection_changed`、`hook_failed` があります。ユーザーが返信を止めた、ページが再読み込みされた、エントリーが失敗した、といった場合です。そのままにしておいてかまいません。自動で送り直されることはありません。

どの呼び出しも、N.E.K.O が応答しないときは例外を送出することがあります。`timeout` 秒（既定は 5、最大 30）が過ぎると `httpx` のエラーになります。ツールと `startup` の中では、上の例のように例外を捕まえてください。そうすれば、画像が出なくてもほかの処理は止まりません。同じ画像を `push_message()` で送り直さないでください。最初の呼び出しが成功しているかもしれないからです。
