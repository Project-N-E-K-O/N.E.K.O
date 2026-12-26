# エントリーとパラメーター

エントリーは、外から呼び出せるプラグインのメソッドです。呼び出すのは、ユーザー、プラグイン自身のパネル、ほかのプラグイン、そして Agent です。ほとんどのプラグインに、少なくとも一つはあります。

Agent は、キャラクターに任されたタスクを実行する N.E.K.O の機能です。アプリでは、にゃんパワーがそのウィンドウで、メインスイッチもここにあります。

キャラクターがチャットの途中で自分から呼び出すものを作りたいなら、チャットツールのほうが向いているかもしれません。[`@plugin_entry` と `@llm_tool` の選び方](./tool-calling#choosing-an-entry-type)を読んでください。

## いちばん簡単なエントリー {#the-simplest-entry}

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="あいさつ", description="あいさつを返す")
    async def hello(self):
        return Ok({"message": "こんにちは！"})
```

- メソッドは必ず `async def` にします。普通の `def` だと、呼び出すたびに「Entry must be 'async def'」で失敗します。
- `id` は呼び出し側が使う名前で、`<plugin_id>:<entry_id>` の形で指定します。使える文字は英数字、`_`、`-` です。省略するとメソッド名になります。
- `description` は必ず書きます。AI はこれを読んでエントリーを選びます。

試すには、プラグインを起動して、**プラグイン** > 自分のプラグイン > **診断 > エントリーポイント**を開きます。エントリーの横にある**トリガー**を押してください。結果は**開発者センター > 実行履歴**に出ます。

## パラメーターを追加する {#adding-parameters}

メソッドのシグネチャに書きます。

```python
@plugin_entry(id="greet", name="名前であいさつ", description="相手の名前を呼んであいさつする")
async def greet(self, name: str, times: int = 1, **_):
    return Ok({"messages": [f"こんにちは、{name}さん！"] * times})
```

N.E.K.O はシグネチャから入力スキーマを作ります。これが、ユーザーと AI に見えるパラメーターの一覧です。既定値のないパラメーターは必須になります。

| 型注釈 | 公開される型 |
|---|---|
| `str`、`int`、`float`、`bool` | string、integer、number、boolean |
| `list`、`list[str]` | array |
| `dict` | object |
| `X \| None` | X または null |
| `Annotated[X, "説明"]` | 説明の付いた X |

それ以外の型（`Literal`、`Enum`、`date` など）は、型の情報なしで公開されます。どんな値を渡せるのかが、ユーザーにも AI にも伝わりません。そういうときは [Pydantic モデル](#many-parameters-use-a-pydantic-model)を使ってください。また、パラメーター名に `args` と `kwargs` は使わないでください。この名前のものはスキーマに載りません。

シグネチャだけで書いた場合、入力の形は伝わりますが、検証はされません。

- 値は、呼び出し側が送ったまま届きます。`times` に `"3"` や `-1` が入ることもあります。
- 必須の引数が足りないときや、メソッドにない引数が渡されたときは `TypeError` になり、呼び出しは失敗します。AI は、ありもしない引数を作ることがあります。`**_` を付けておけば無視できます。

::: tip トリガーのフォームは、スキーマより簡素です
専用の入力欄があるのは、文字列、数値、真偽値だけです。リスト、オブジェクト、`X | None` はテキスト欄になり、エントリーには文字列が届きます。既定値のない欄を空のままにすると、`""`、`0`、`false` が送られます。それ以外の値は、パネルかほかのプラグインから試してください。
:::

## パラメーターに説明を付ける {#adding-descriptions-to-parameters}

```python
from typing import Annotated


@plugin_entry(id="greet", name="名前であいさつ", description="相手の名前を呼んであいさつする")
async def greet(
    self,
    name: Annotated[str, "相手の名前"],
    times: Annotated[int, "繰り返す回数"] = 1,
    **_,
):
    return Ok({"messages": [f"こんにちは、{name}さん！"] * times})
```

トリガーのフォームには、パラメーター名の代わりにこの説明が出ます。AI も、引数を埋める前にこれを読みます。ここに書けるのは普通の文字列だけです。`Annotated` の中の `Field(description="...")` や `tr(...)` は無視されます。

## パラメーターが多いときは Pydantic モデルを使う {#many-parameters-use-a-pydantic-model}

入力を検証したいとき、選択肢が決まっているとき、パラメーターが三つほどを超えるときは、モデルを使います。

```python
import random
from typing import Literal

from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry
from pydantic import BaseModel, Field


class RollParams(BaseModel):
    sides: Literal[6, 10, 20] = Field(default=6, description="サイコロの面の数")
    count: int = Field(default=1, ge=1, le=20, description="振るサイコロの数")


@neko_plugin
class DicePlugin(NekoPluginBase):
    @plugin_entry(
        id="roll",
        name="サイコロを振る",
        description="サイコロを一つ以上振る",
        llm_result_fields=["summary"],
    )
    async def roll(self, params: RollParams):
        rolls = [random.randint(1, params.sides) for _ in range(params.count)]
        return Ok({"summary": f"出目は {rolls}、合計 {sum(rolls)}", "rolls": rolls})
```

パラメーターが Pydantic モデル一つだけなら、そのモデルのスキーマが公開され、コードが動く前に入力が検証されます。呼び出し側は `params` で包まず、フィールドをそのまま渡します（`{"sides": 20, "count": 2}`）。入力が正しくなければ、呼び出しは「parameter validation failed」で失敗します。モデルにないフィールドは捨てられます。

入力を宣言する方法は、ほかに二つあります。

- `@plugin_entry(params=RollParams)` と書き、メソッドは `async def roll(self, sides: int, count: int)` にします。入力は検証されたうえで、別々の引数として渡されます。
- `@plugin_entry(input_schema={...})` に、自分で書いた JSON Schema を渡します。これは公開されるだけです。入力がこのとおりかどうかは、どこでも検証されません。

## 成功と失敗を返す {#returning-success-and-failure}

```python
from plugin.sdk.plugin import Err, Ok, SdkError, plugin_entry


@plugin_entry(id="divide", name="割り算", description="二つの数を割り算する")
async def divide(self, a: float, b: float, **_):
    if b == 0:
        return Err(SdkError("0 では割れません"))
    return Ok({"result": a / b})
```

| メソッドがすること | 呼び出し側に届くもの |
|---|---|
| `Ok(data)` を返す | 成功 |
| 普通の値か、Pydantic モデルのインスタンスを返す | 成功。`Ok(...)` と同じ |
| `Err(SdkError("理由"))` を返す | 失敗。エラー文の最後に、書いたメッセージが付きます |
| 例外を送出する | 失敗。エラー文の最後に、例外の文が付きます。プラグインは動き続けます |

**失敗を返すとき：** 起こりうるとわかっている失敗には `Err` を返します。メッセージはユーザーも AI も読むので、その両方に伝わるように書いてください。秘密の情報や、ユーザーが話した言葉は入れないでください。

- N.E.K.O は、メッセージの前に `Plugin '...' entry '...' execution failed: ...` という技術的な前置きを付けます。
- `SdkError` に付けた `code` は、呼び出し側には届きません。ほかのプラグインには `PLUGIN_EXECUTION_FAILED`、実行履歴には `INTERNAL` と表示されます。

**データを返すとき：** `data` は dict にします。文字列やリストをそのまま返しても、ほかのプラグインは問題なく使えます。ただしキャラクターには読めません（次の節を参照）。

- 中に入れてよいのは、文字列、数値、真偽値、`None`、リスト、dict、Pydantic モデルだけです。`tuple` や `set` が混ざっていると、「Plugin result is not MessagePack-serializable」で失敗します。リストに変換してください。
- 結果が約 4.5 MiB を超えると、呼び出しは失敗します。大きなデータは[ファイル](./storage#files)に保存して、ファイル名を返してください。

キャラクターが結果についてすぐ話すか、あとで話すか、何も話さないかを決めたいときは、最後を `return await self.finish(...)` にします。[`finish()` の届け方](./push-message#finish-delivery-modes)を参照してください。

## AI に見せる内容を選ぶ {#controlling-what-the-ai-sees}

AI に読ませるフィールドを `llm_result_fields` に並べます。Agent が呼ぶ可能性のあるエントリーには、必ず設定してください。設定しないと、キャラクターにはたいてい「done」としか伝わりません。

```python
@plugin_entry(
    id="search",
    name="検索",
    description="カタログを検索する",
    llm_result_fields=["summary"],
)
async def search(self, query: str, **_):
    items = await self._find(query)
    titles = "、".join(item["title"] for item in items[:5])
    return Ok({
        "summary": f"{len(items)} 件見つかりました：{titles}",  # AI が読むのはここ
        "items": items,  # パネルやほかのプラグインからは使える
    })
```

| 指定したフィールドの値 | AI が読むもの |
|---|---|
| 文字列、数値、真偽値 | その値 |
| リスト | 長さだけ。たとえば `(5 items)` |
| dict、`None`、または存在しないフィールド | なし |

- 対象になるのは、結果の dict のいちばん外側のキーだけです。
- フィールドが一つなら値だけ、複数なら `name: value, name: value` の形で見えます。
- 指定したフィールドのどれにも見せる内容がなければ、AI は最後の `run_update(message=...)` を読みます。それもなければ「done」だけです。
- 文章は 200 トークンで切られます。エラー文も同じく 200 トークンまでです。

ですから、そのまま読める一文を文字列のフィールドに入れて、そのフィールドを指定してください。配列や入れ子のオブジェクトは指定しません。

`llm_result_model=Model`（別名 `fields=Model`）を使うと、フィールドを Pydantic モデルで指定できます。この三つのオプションをどれも書かなければ、戻り値の型注釈にした Pydantic モデルが同じ働きをします。どちらの場合も、AI が読むのはモデルの**必須**フィールドだけです。既定値のあるフィールドは AI に見えません。ただし、すべてのフィールドに既定値があるときは、全部見えます。それでは困るときは `llm_result_fields` を設定してください。

`finish(data=...)` では、指定したフィールドが `data` にないときや、`data` がモデルに合わないときに、呼び出しが失敗します。この検査を省くのは `delivery="silent"` だけです。`Ok(...)` なら、足りないフィールドは AI に見えないだけで済みます。

## `@plugin_entry` のオプション {#options-of-plugin-entry}

| オプション | 既定値 | 働き |
|---|---|---|
| `id` | メソッド名 | エントリーの ID |
| `name` | ID と同じ | ユーザーに見せる名前。文字列で書きます。[複数の言語](./sdk-reference#text-in-several-languages)で出すなら `tr("key", default="...")` を使います。`tr` は `plugin.sdk.plugin` からインポートします |
| `description` | `""` | エントリーが何をするか。ユーザーと AI が読みます。文字列か `tr(...)` |
| `params` | `None` | 入力を検証する Pydantic モデル |
| `input_schema` | 自動で作られます | 入力の JSON Schema。公開されるだけ。`params` とは併用できません |
| `model_validate` | `True` | `False` にすると、モデルがあっても引数をそのまま渡します |
| `llm_result_fields` | `None` | AI が読むフィールド |
| `llm_result_model`、`fields` | `None` | 同じことをモデルで指定します。三つのうち使えるのは一つだけ |
| `output_schema` | 戻り値の型注釈から | 結果の JSON Schema。[出力契約](#output-contract)を参照 |
| `strict_output` | `False` | `True` にすると、結果が契約に合わないとき呼び出しを失敗させます |
| `timeout` | `None` | 呼び出しにかけてよい秒数。`None` なら 300 秒。`0` は無制限。[タイムアウト](./runtime-model#timeouts)を参照 |
| `permissions` | `None` | プラグインが宣言した権限のうち、このエントリーに必要なものの ID。[エントリーやツールの権限を絞り込む](./permissions#narrow-one-entry-or-tool)を参照 |
| `persist` | `None` | `True` か `False` で、呼び出しのあとに `__freezable__` の状態を保存するかどうかを上書きします。`persist_mode` が `off` の間は効きません。[スリープをまたいで残す状態](./storage#state-kept-across-a-freeze)を参照 |
| `quick_action` | `False` | エントリーをチャットのツールバーにボタンとして出します。[`@quick_action`](./decorators#quick-action) を参照 |
| `metadata` | `None` | 追加のデータ。意味が決まっているキーは、[見える範囲](#which-entries-the-agent-can-see)を決めるものと、`result_kind`、`expires_in_s`（[`finish()`](./push-message#finish-delivery-modes)） |
| `kind`、`auto_start` | `"action"`、`False` | 保存されるだけで、何にも使われません。エントリーが自分から動くことはありません。起動時の処理には [`@lifecycle(id="startup")`](./decorators#lifecycle) を使います |

## 呼び出せるメソッド {#which-methods-can-be-called}

- プラグインクラスまたは[ルーター](./router)にある、`@plugin_entry` の付いたメソッド。
- [動的エントリー](#dynamic-entries-register-at-runtime)。
- `plugin.toml` の [`[[plugin.entries]]`](./plugin-toml#plugin-entries) に名前を書いた、プラグインクラスのメソッド。ほかのプラグインからは呼び出せません。代わりに `@plugin_entry` を使ってください。

それ以外の公開メソッドも、名前で呼び出されると今のところ動くことがあります。そのときは、プラグインのログに「Deprecated plugin_entry call」と出ます。こうした呼び出しは今後のバージョンで拒否されるので、メソッドを宣言しておいてください。

名前が `_` で始まるメソッドは、決して呼び出せません。`@plugin_entry` を付けても同じです。

## 動的エントリー：実行時に登録する {#dynamic-entries-register-at-runtime}

設定の内容によって変わるなど、動かしてみるまでどんなエントリーになるかわからないときは、コードから登録します。

```toml
# config.example.toml
[commands.greet]
name = "あいさつ"
description = "相手の名前を呼んであいさつする"
template = "こんにちは、{text}さん！"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin


@neko_plugin
class CommandsPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def on_startup(self, **_):
        config = await self.config.dump()
        for command_id, command in config.get("commands", {}).items():
            self.register_dynamic_entry(
                entry_id=command_id,
                handler=self._make_handler(command.get("template", "{text}")),
                name=command.get("name", command_id),
                description=command.get("description", ""),
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string", "description": "差し込む文字"}},
                    "required": ["text"],
                },
                llm_result_fields=["output"],
            )

    def _make_handler(self, template: str):
        async def handler(text: str = "", **_):
            return Ok({"output": template.replace("{text}", text)})

        return handler
```

呼び出し側から見れば、普通のエントリーと同じです。違いは次のとおりです。

- ハンドラーは必ず `async def` にします。
- `input_schema` は自分で書きます。ハンドラーから自動では作られず、入力の検証もありません。
- `params`、`strict_output`、`quick_action`、`persist`、`metadata` はありません。そのため、動的エントリーを Agent から隠すことはできません。
- すでにある ID を使うと `SdkError` が発生します。捕まえないと、`startup` ハンドラーごと失敗します。
- エントリーがあるのは、プラグインが動いている間だけです。起動するたびに登録し直してください。

`register_dynamic_entry()` には `entry_id` と `handler` を渡します。この二つは必須です。そのほかに `name`、`description`、`input_schema`、`timeout`、`llm_result_fields`、`output_schema`、`permissions` を渡せます。意味は [`@plugin_entry`](#options-of-plugin-entry) と同じです。`plugin.toml` で宣言していない権限を渡すと `PermissionDeniedError` が発生し、エントリーは登録されません。

次の呼び出しは、どれも `async` ではありません。`await` を付けないでください。

| 呼び出し | 働き |
|---|---|
| `self.register_dynamic_entry(...)` | エントリーを追加します。`True` を返します |
| `self.unregister_dynamic_entry(id)` | エントリーを取り除きます |
| `self.disable_entry(id)`、`self.enable_entry(id)` | 無効と有効を切り替えます。無効の間は誰にも見えず、呼び出しは「not found」で失敗します |
| `self.is_entry_enabled(id)` | `True` か `False`。そのエントリーがなければ `None` |
| `self.list_entries(include_disabled=False)` | dict のリスト。ライフサイクルのハンドラーやタイマーも含めて、プラグインのハンドラーが一つずつ入ります。動的エントリーは `item["dynamic"]` が `True` |

`unregister_dynamic_entry`、`disable_entry`、`enable_entry` が効くのは、動的エントリーだけです。ほかの ID を渡しても何も変わらず、`False` が返ります。

## 出力契約 {#output-contract}

出力契約は、結果がどんな形になるかを呼び出し側に伝えるものです。これがあると、ほかのプラグインが安心して結果を使えます。使うのがユーザーとキャラクターだけなら、この節は飛ばしてかまいません。

```python
from plugin.sdk.plugin import plugin_entry
from pydantic import BaseModel


class SearchReply(BaseModel):
    summary: str
    count: int


@plugin_entry(id="search", name="検索", description="カタログを検索する")
async def search(self, query: str, **_) -> SearchReply:
    return SearchReply(summary="3 件見つかりました", count=3)
```

| 宣言のしかた | 公開される | 呼び出しのたびに検査される |
|---|---|---|
| 戻り値の型注釈 `-> Model` または `-> Model \| None` | はい | はい |
| `output_schema={...}` | はい | いいえ。`strict_output` も効きません |

`list[Model]` など、ほかの型注釈では何も宣言されません。両方書いた場合は `output_schema` が優先されます。

検査では、`Ok(...)` の中の値、そのまま返した値、または `finish()` の `data` からモデルを組み立てます。モデルのインスタンスを返した場合は、正しいものとして扱います。`Err` は検査しません。

- 合わない場合、通常はプラグインのログに警告が出るだけで、呼び出し側には結果がそのまま届きます。警告に載るのはフィールド名とエラーの種類だけで、値は載りません。同じ内容の警告は、多くても 1 分に一度です。
- `strict_output=True` なら、呼び出しはコード `PLUGIN_OUTPUT_SCHEMA_VIOLATION` で失敗します。ほかのプラグインは、このコードを `result.error.code` で、問題のフィールドを `result.error.details["issues"]` で読めます。実行の記録にも、同じコードと詳細が残ります。コードがすでに済ませた処理は、元に戻りません。

返すのはモデルのインスタンスにしてください。そこから作った dict ではいけません。エイリアス、`exclude=True`、独自のシリアライザーがあると、書き出した dict の形が変わって、モデルに合わなくなることがあります。

この型注釈は、AI が何を読むかも決めます。[AI に見せる内容を選ぶ](#controlling-what-the-ai-sees)を参照してください。`register_dynamic_entry()` にも `output_schema` を渡せますが、公開されるだけです。`[[plugin.entries]]` に書いた `output_schema` と `strict_output` は無視されます。

## Agent がエントリーを呼ぶしくみ {#how-the-agent-calls-an-entry}

Agent がエントリーを探すのは、キャラクターからタスクを任されたときだけです。すべてのメッセージを読んでいるわけではありません。

### エントリーの選ばれ方 {#how-an-entry-is-picked}

1. すべてのプラグイン、エントリー、パラメーターを並べた一覧が 3,000 トークンを超えるときは、先にプラグインを絞り込みます。残るのは、`keywords` が一致したもの、文章の近さで上位 10 件に入ったもの、小さなモデルが `short_description` を見て選んだものです。
2. 次に、モデルが `plugin_id` と `entry_id` を一つ選んで、引数を埋めます。存在しないものを挙げた場合、直接の呼び出しは行われません。
3. 合うエントリーがないときや、手順がいくつも必要なときは、タスクが使い魔（N.E.K.O のタスクエージェント）に渡ります。使い魔は自分で作業を進め、エントリーをツールとして呼び出せます。

| | 直接の呼び出し（手順 2） | 使い魔（手順 3） |
|---|---|---|
| プラグインについて見えるもの | ID と `description` | 名前 |
| エントリーについて見えるもの | ID と `description` | 名前と `description`。合わせて 200 トークンまで |
| パラメーターについて見えるもの | 最初の 8 個の名前、型、`enum` の値（先頭 12 個）、説明（80 トークンまで）。どれが必須かもわかります | `input_schema` の全体 |

プラグインを書くときは、次の点に気をつけてください。

- `description` には、エントリーが何をするか、いつ使うかを、ユーザーが実際に使う言葉で書きます。
- どのパラメーターにも短い説明を付けます。大事なものを先に並べます。
- `plugin.toml` に `description`、`short_description`、`keywords` を書きます。[それぞれの使われ方](./plugin-toml#how-description-short-description-and-keywords-are-used)を参照してください。

### Agent に見えるエントリー {#which-entries-the-agent-can-see}

Agent は、次のものを対象から外します。

- 止まっているプラグイン（[待機中](./runtime-model#start-on-demand)のプラグインは使えるものとして扱います）
- にゃんパワーそのもの、またはにゃんパワーのプラグイン利用がオフの間は、すべてのプラグイン
- `plugin.toml` に `passive = true` と書いたプラグイン
- `metadata` の `agent_hidden` が `True` のエントリーと、`agent_auto`、`agent_exposed`、`llm_exposed` のどれかが `False` のエントリー
- 直接の呼び出しでは、**開発中**をオンにしたプラグイン工房のプロジェクト。使い魔からは呼び出せます。プラグインが使い魔のプロジェクトのものなら、呼び出せるのはそのプロジェクトの使い魔だけです

```python
@plugin_entry(
    id="internal_sync",
    name="同期",
    description="キャッシュを更新する",
    metadata={"agent_hidden": True},
)
async def internal_sync(self, **_):
    return Ok({"synced": True})
```

隠したエントリーも、プラグイン管理画面、パネル、ほかのプラグインからは使えます。

にゃんパワーでは、ユーザーが**プラグインの入口**という権限も設定できます。

- 既定では、呼び出しが許可されています。
- 確認する設定にすると、Agent の呼び出しは、ユーザーが答えるまで待ちます。
- **禁止**にすると、Agent はプラグインのエントリーをまったく使いません。

### エントリーに渡されるもの {#what-your-entry-receives}

引数のほかに、`_ctx` という dict が付いてくることがあります。受け取るには、パラメーターとして宣言します。宣言しなければ捨てられます。

```python
@plugin_entry(id="whoami", name="私はだれ", description="今のキャラクターの名前を答える")
async def whoami(self, _ctx: dict | None = None):
    return Ok({"character": (_ctx or {}).get("lanlan_name")})
```

| キー | 値 | 入っているとき |
|---|---|---|
| `channel` | `"run"`（Agent、トリガーのボタン、チャットのツールバー）、`"ui"`（自分のパネル）、`"chat_card"`（カードのボタン）、`"plugin_to_plugin"`（ほかのプラグイン） | どこから呼ばれても |
| `run_id` | この呼び出しの ID | ほかのプラグイン以外から呼ばれたとき |
| `lanlan_name` | この呼び出しの元になったキャラクターの名前 | Agent かカードから呼ばれたとき |
| `conversation_id` | 会話の ID。会話があるときだけ | Agent から呼ばれたとき |
| `entry_timeout` | エントリーの `timeout`（秒）。`None` ならエントリー側の設定なし。その場合も 300 秒で打ち切られます | Agent から呼ばれたとき |
| `latest_user_request` | ユーザーが話した言葉そのもの。決してログに残さないでください | Agent から呼ばれたとき |

カードのボタンから呼ばれたときは、[さらにいくつかのキー](./chat-cards#what-the-button-entry-receives)が付きます。

- どのキーも `.get()` で読んでください。ほとんどのキーは、呼ばれ方によっては入っていません。
- ほかのプラグインは、`_ctx` に好きなキーを入れられます。手がかりとして使い、呼び出し元の証明とは考えないでください。
- メッセージをプッシュするときは、`lanlan_name` を `target_lanlan` に渡してください。[誰に届くか](./push-message#who-receives-it)を参照してください。

### 結果の扱われ方 {#what-happens-to-the-result}

| | 直接の呼び出し | 使い魔からの呼び出し |
|---|---|---|
| 結果を読むのは | キャラクター。読んだ内容をユーザーに伝えます | 使い魔。ユーザーが知るのは、タスク全体が終わったとき |
| `llm_result_fields` があるとき | 指定したフィールドだけ | 指定したフィールドだけ |
| ないとき | `data["reply"]` が空でない文字列ならそれ。なければ最後の [`run_update(message=...)`](./sdk-reference#run-update)。それもなければ「done」 | 同じ文のあとに、JSON にした `data`。4,000 トークンまで |
| `finish()` の `delivery`、`result_kind`、`expires_in_s` | 効きます | 無視されます |

`data` のキーには、意味が決まっているものがあります。成功した結果の中でも同じ意味になるので、ほかの用途には使わないでください。

| `data` のキー | 直接の呼び出し | 使い魔からの呼び出し |
|---|---|---|
| `status: "error"` | タスクは失敗になります | 呼び出しは失敗になります |
| `needs_confirmation: true`、または `status: "confirm_required"` | タスクはそこで止まります。キャラクターはいつもどおり結果を読み、ユーザーに聞けます | その文でユーザーに確認し、答えが使い魔に届きます |
| `action: "clarify"`、または `status: "clarify"` / `"blocked"` | タスクはそこで止まります。キャラクターはいつもどおり結果を読み、ユーザーに聞けます | 何も実行されなかったことが、使い魔に伝わります |
| `observation_only: true` | 上の三行の働きを止めます | 上の三行の働きを止めます |
| `deferred: true` | タスクは終わらないまま残り、1 時間後に失敗します | 結果はあとで届く、と使い魔に伝わります |

`deferred: true` は返さないでください。そうして残ったタスクを完了させる方法が、SDK にはありません。「開始しました」のような普通の結果を返し、終わったら [`push_message`](./push-message) で結果を送ってください。

### 使い魔が呼び出すとき {#when-a-familiar-calls-it}

使い魔はそれぞれ自分のセッションで作業します。ユーザーは**事務所**ウィンドウで作業の様子を見たり、話しかけたりできます（にゃんパワーのホーム > **事務所を開く**）。

- **すべての種類の使い魔がプラグインを使えるわけではありません。** 使えるのは内蔵の使い魔と DSH の使い魔です。Codex や Claude Code など、他社のエージェントで動く使い魔には、プラグインは渡されず、どんなプラグインがあるかも知らされません。
- **エントリーは単独のツールにはなりません。** 使い魔が持つのは、プラグインを呼び出すためのツール 1 つです。その中でエントリーの名前 `plugin__<プラグイン id>__<エントリー id>` を指定します。そのままではツール名にできないもの（id にほかの文字や `__` を含む、長すぎるなど）は形が変わり、末尾に短いハッシュが付きます。検索が返す名前が正しい名前です。使い魔は検索か一覧でこの名前を見つけるので、見つかるかどうかはエントリーの `name` と `description` で決まります。
- **ユーザーには 1 つの手順として見えます。** 表示されるのも同じ名前なので、人が読んで分かる id を付けてください。手順を開くと、引数と結果がそれぞれ 4,000 文字まで表示されます。長いものは全文を読めますが、特に大きいもの（4 MB 超）や、セッションの保存量がすでに多いときは読めません。
- **引数と結果はセッションに残ります。** パスワード、トークン、キーは入れないでください。
- **確認を求める結果**（`needs_confirmation: true`）は、セッションの中の質問カードになります。使い魔が代わりに答えることはできません。
- **パネル、チャットカード、フォームはそこには表示されません。** ユーザーに入れてもらうものはエントリーの引数にするか、前もってパネルで設定してもらってください。

### 中止 {#stopping}

ユーザーがタスクを止めると、実行中のエントリーの呼び出しはキャンセルされます。動きは[タイムアウト](./runtime-model#timeouts)のときと同じです。後始末は `finally` で行い、`asyncio.CancelledError` はそのまま通してください。
