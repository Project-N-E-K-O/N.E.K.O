# AI モデルを呼ぶ

プラグインから AI モデルに文章を作らせることができます。要約、翻訳、分類、画像の説明などに使えます。接続先のアドレスや API キーを書く必要はありません。何のためにモデルが必要かをプラグインが宣言し、どのモデルを使うかはユーザーが決めます。

## 用途を宣言する {#declare-a-usage}

用途とは、モデルを使う目的のことです。目的ごとに、自分で名前を付けます。権限と一緒に `plugin.toml` に宣言してください。

```toml
[plugin.models.summary]
label = "記事の要約"
description = "長い記事を 3 文にまとめます。"

[permissions.require]
"plugin_sdk.models:invoke" = { reason = "渡された記事を要約します" }
```

| キー | 既定値 | 意味 |
| --- | --- | --- |
| 用途の名前（`summary`） | | 英小文字、数字、`_`。英小文字で始め、64 文字まで。ユーザーの選択はこの名前で保存されるので、あとから変えないでください |
| `label` | 必須 | モデルを選ぶときにユーザーが読む名前。256 文字まで。前後に空白は入れられません |
| `description` | `""` | ユーザー向けの補足。2048 文字まで |
| `required` | `true` | この用途がなくてもプラグインが動くなら `false`。変わるのはユーザーへの見せ方だけです |
| `capabilities` | `["text"]` | モデルに必要な機能。`text`、`image_input`、`tool_calling`、`streaming` から、使うものをすべて書きます |

これ以外のキーを書くとエラーになります。

用途は目的ごとに分けて宣言してください。そうすれば、ユーザーは簡単な仕事に小さなモデルを、難しい仕事に強力なモデルを割り当てられます。

## モデルを呼び出す {#call-the-model}

```python
from openai import APIError
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class SummaryPlugin(NekoPluginBase):
    @plugin_entry(
        id="summarize",
        description="文章を 3 文に要約します。",
        timeout=90,
        llm_result_fields=["summary"],
    )
    async def summarize(self, text: str, **_):
        try:
            client = await self.ctx.models.get_client()
            response = await client.chat.completions.create(
                model="summary",
                messages=[
                    {"role": "system", "content": "文章を 3 文で要約してください。"},
                    {"role": "user", "content": text},
                ],
                max_completion_tokens=400,
            )
        except (APIError, SdkError) as error:
            self.logger.warning("要約に失敗しました: %s", error.code)
            if error.code == "model_usage_not_bound":
                return Err(SdkError("先に、プラグインのページの「モデル」でモデルを選んでください"))
            return Err(SdkError("モデルから返事がありませんでした。しばらくしてからもう一度試してください"))
        return Ok({"summary": response.choices[0].message.content or ""})
```

- `get_client()` は公式の `AsyncOpenAI` クライアントを返します。`openai` は N.E.K.O に含まれているので、自分でインストールしないでください。
- `model` には `plugin.toml` に書いた用途の名前を渡します。実際のモデル名を渡しても動きません。
- `get_client()` は、使う関数の中で呼んでください。クライアントを `self` に取っておいてはいけません。クライアントは一つの[イベントループ](./runtime-model#do-not-keep-async-objects-for-later)に属していて、別のループから呼ぶと「Connection error」で失敗します。クライアントを自分で閉じることもしないでください。
- エントリーには `timeout=` を付けてください。付けないと、一回の呼び出しに 300 秒かかることがあります。モデルに与えられる時間は、ユーザーが延ばさない限り 60 秒なので、90 くらいがちょうどよい値です。[タイムアウト](./runtime-model#timeouts)も参照してください。
- 使えるのは `client.chat.completions.create()` だけです。埋め込み、ファイル、音声、画像生成、Responses API は使えません。
- `create()` が受け取るのは、`model`、`messages`、`stream`、`stream_options`、`tools`、`tool_choice`、`parallel_tool_calls`、`max_completion_tokens` または `max_tokens`、`top_p`、`stop`、`response_format` です。`seed` など、それ以外の引数を渡すと `unsupported_parameter` で失敗します。
- `system` メッセージは、`user` と `assistant` のメッセージより前にまとめて置きます。

### ストリーミング {#streaming}

用途に `capabilities = ["text", "streaming"]` を宣言します。途中でやめたときにリクエストも終わるように、`async with` を使ってください。

```python
stream = await client.chat.completions.create(
    model="summary",
    messages=[{"role": "user", "content": text}],
    stream=True,
)
parts = []
async with stream:
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            parts.append(chunk.choices[0].delta.content)
text = "".join(parts)
```

### 画像 {#images}

用途に `capabilities = ["text", "image_input"]` を宣言します。この例の用途は `[plugin.models.describe]` です。

```python
response = await client.chat.completions.create(
    model="describe",
    messages=[{
        "role": "user",
        "content": [
            {"type": "text", "text": "この写真には何が写っていますか？"},
            {"type": "image_url", "image_url": {"url": image_url}},
        ],
    }],
)
```

`image_url` には、`http(s)` のアドレスか、base64 のデータ URL（`data:image/png;base64,...`。JPEG、PNG、WebP、GIF）を渡します。画像はそのままモデルに送られ、N.E.K.O が縮小することはありません。アドレスを渡した場合はモデルのサービスが画像をダウンロードするので、誰でも開けるアドレスでなければなりません。

テキスト、画像、ストリーミングをすべて使う完全なプラグインが [`docs/examples/model_api_example`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/examples/model_api_example/README.md) にあります。

## ユーザーが割り当てるもの {#what-the-user-binds}

ユーザーは、用途ごとにモデルスロットを割り当てます。スロットとは保存されたモデルのことで、アドレス、モデル名、キー、機能、タイムアウトが入っています。プラグインからは、そのどれも見えません。

- **インストールや更新のあと**は、新しい用途が「Familiar model」というスロットに割り当てられます。N.E.K.O がタスクに使うモデルです。ほとんどのユーザーは何もしなくて済みます。ユーザーがこのスロットや割り当てを消した場合、N.E.K.O が元に戻すことはありません。
- **開発中**は、プラグインがインストールされていないので、何も割り当てられていません。プラグインのページを開き、**モデル**でスロットを選んでください。
- ユーザーは、そこでいつでも割り当てを変えられます。次の呼び出しから新しいモデルが使われます。スロットそのものは**開発者センター > モデルスロット**で管理します。最近の呼び出しとトークン数もそこで見られます。

必須の用途に何も割り当てられていなくても、プラグインは起動します。その場合、呼び出しが `model_usage_not_bound` で失敗します。プラグインのページの**モデル**でモデルを選ぶよう、ユーザーに伝えてください。

モデルを呼び出すたびに、ユーザーに料金がかかることがあります。無料のモデルでは、一回の呼び出しごとに一日の上限を消費します。この上限は、ユーザーが使うすべてのプラグインとタスクで共有されています。はっきりした理由がなければ、タイマーの中でモデルを呼ばないでください。

## 制限とエラー {#limits-and-errors}

| 制限 | 値 |
| --- | --- |
| 長さを指定しないときの回答の長さ | 1024 トークン。スロットに別の値が設定されていれば、その値。`max_completion_tokens` を渡してください |
| 一回の呼び出しにかけられる時間 | スロットのタイムアウト。既定は 60 秒、最長 300 秒 |
| 同時に受け付ける呼び出し | すべてのプラグインを合わせて、実行中が 4、待機中が 16 |
| 大きさ | リクエストもレスポンスも 16 MiB まで |
| `temperature` | 渡せますが、無視されます |
| `n` | 1 だけ |
| `max_completion_tokens` と `max_tokens` | どちらか片方だけ |
| 自動での再試行 | クライアントは再試行しません。N.E.K.O がリクエストを送り直すことはあります（下を参照） |

N.E.K.O が自分でリクエストを送り直すのは、次の三つの場合です。使い回した接続がすでに切れていたとき。ストリーミングでトークン数を数えるためのオプションを、モデルのサービスが拒否したとき。スロットの呼び出しが失敗し、ユーザーがそのスロットに**フォールバックスロット**を設定していたとき。送るたびに、そのモデルへのリクエストが一回増えます。

単体テストの中など、N.E.K.O のモデルを使えない場所では、`get_client()` が `SdkError` を送出します。コードは `MODEL_GATEWAY_UNAVAILABLE` です。

呼び出しに失敗すると、`openai` パッケージの例外が送出されます。どれも `APIError` で捕まえられます。理由は `error.code` でわかります。

| `error.code` | HTTP | 対処 |
| --- | --- | --- |
| `model_usage_not_declared` | 403 | `model=` が `plugin.toml` の名前と一致していません。名前を直して、プラグインをリロードしてください |
| `model_usage_not_bound` | 403 | **モデル**でモデルを選ぶよう、ユーザーに伝えてください |
| `model_capability_mismatch` | 409 | 選ばれたモデルに、宣言した機能が足りません。別のモデルを選ぶよう、ユーザーに伝えてください |
| `unsupported_capability` | 400 | 画像、ツール、ストリーミングのどれかを使いましたが、選ばれたモデルが対応していません。その機能を宣言してください |
| `host_api_not_configured`、`host_api_unsupported` | 409 | ユーザーが N.E.K.O の API 設定でモデルを設定する必要があります |
| `invalid_request`、`unsupported_parameter`、`unsupported_modality` | 400 | リクエストが間違っています。`error.param` が問題の項目を示します |
| `request_too_large` | 413 | リクエストが 16 MiB を超えています。文章を減らすか、画像を小さくしてください |
| `model_gateway_busy` | 429 | 同時の呼び出しが多すぎます。しばらくしてから試してください |
| `agent_quota_exceeded` | 429 | 無料モデルの一日の上限を使い切りました。再試行しないでください |
| `upstream_rate_limited` | 429 | モデルのサービスが、時間を空けるよう求めています |
| `gateway_timeout`、`upstream_timeout` | 504 | 時間がかかりすぎました。文章を減らすか、短い回答を求めてください |
| `upstream_authentication_failed` | 502 | スロットのキーが間違っています |
| `upstream` を含むほかのコード | 400、502 | モデルのサービスが失敗したか、リクエストを拒否しました |

これ以外のコードは、N.E.K.O が呼び出しを処理できなかったことを表します。終了処理の途中だった場合などです。接続が切れたときはコードがなく、`error.code` は `None` になります。

ストリーミングでは、最初の部分が届いたあと、途中でエラーになることもあります。ループも `try` の中に入れてください。

送った文章や受け取った文章は、絶対にログに残さないでください。個人的な内容かもしれません。

仕様の全体は [Plugin model slots](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/plugin-model-slots.md) にあります。
