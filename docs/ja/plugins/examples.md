# サンプル

そのまま動く小さなプラグインを五つ紹介します。どれも、よくある用途を一つずつ扱っています。作りたいものにいちばん近いものをコピーして、書き換えてください。

## サンプルの動かし方 {#how-to-run-an-example}

1. サンプルに書いてある ID でプラグインを作ります（ここでは `water_reminder`）。ソース版なら `uv run neko-plugin init water_reminder` を実行します。インストール版のアプリなら、**開発者センター > プラグイン工房 > 新規プラグイン**を使います。
2. `__init__.py` の中身を、サンプルの Python コードに置き換えます。
3. `# plugin.toml` と書いてあるテーブルを、`plugin.toml` の末尾に足します。ファイルのほかの部分は、そのまま残してください。
4. プラグインを起動して試します。ソース版なら、先に `uv run neko-plugin check water_reminder` を、自分のプラグインの ID で実行してください。

別の ID にするときは、`plugin.toml` の `entry` と一致するように、クラス名も変えてください。プラグイン作りが初めてなら、[クイックスタート](./quick-start)から読んでください。

## キャラクターが声をかけるリマインダー {#a-reminder-she-speaks}

ID：`water_reminder`。タイマーが 1 時間ごとに動き、キャラクターにひとこと話してもらいます。

```python
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, timer_interval


@neko_plugin
class WaterReminderPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._first_run = True

    @timer_interval(id="drink_water", seconds=3600)
    async def drink_water(self, **_):
        if self._first_run:  # タイマーは起動した直後にも一度動く
            self._first_run = False
            return
        result = self.push_message(
            parts=[{"type": "text", "text": "1 時間たちました。水を飲むよう {MASTER_NAME} に声をかけてください。"}],
            metadata={"speech_only": True},
        )
        if not result["submitted"]:
            self.logger.warning("リマインダーを送れませんでした: %s", result.get("reason"))
```

```toml
# plugin.toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "1 時間ごとに、水を飲むよう声をかけるため" }
```

- 声をかけてくれるのは、プラグインが動いている間だけです。`config.example.toml` の `auto_start = false` を `true` に変えると、N.E.K.O と一緒に起動するよう提案できます。決めるのはユーザーです。プラグイン工房のプロジェクトが自動で起動することはありません。
- ここに書く文章は、キャラクターへの伝言です。決まったセリフではなく、キャラクターが自分の言葉で話します。`{MASTER_NAME}` は、N.E.K.O がユーザーの名前に置き換えます。
- `speech_only` を付けると、この返信ではツールを使わず、話すだけになります。
- `seconds` には数値をそのまま書きます。変数を書くと `neko-plugin check` でエラーになります。
- タイマーにはキャラクターの情報がないので、このサンプルでは `target_lanlan` を指定していません。メッセージは、ページが開いているキャラクターに届きます。[誰に届くか](./push-message#who-receives-it)を参照してください。
- `submitted` でわかるのは、メッセージがプラグインから出ていったことだけです。キャラクターが話したかどうかはわかりません。

もっと詳しく：[メッセージを送る](./push-message)、[タイマー](./decorators#timer-interval)、[キャラクターのための文章](./character-dialogue)。

## チャットの中で使えるツール {#a-tool-she-can-call-in-chat}

ID：`pick_one`。ユーザーが「お茶とコーヒー、どっちにしよう」と迷っているとき、キャラクターがツールに選ばせます。

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class PickOnePlugin(NekoPluginBase):
    @llm_tool(
        name="pick_one",
        description="選択肢から一つをランダムに選ぶ。ユーザーが決められず、運任せで選んでほしいと言ったときに使う。",
        parameters={
            "type": "object",
            "properties": {
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "選ぶ候補。二つ以上",
                },
            },
            "required": ["options"],
        },
    )
    async def pick_one(self, options: list[str] | None = None, **_):
        if not isinstance(options, list) or len(options) < 2:
            return {"output": {"reason": "候補を二つ以上渡してください"}, "is_error": True, "error": "too_few_options"}
        return {"choice": random.choice(options)}
```

`plugin.toml` に足すものはありません。ツールは、プラグインが動いている間だけ使えます。

- `parameters` は自分で書きます。`@plugin_entry` と違って、シグネチャからは作られません。
- 引数は、メソッドが動く前に検証されません。そのため、サンプルでは `options` に既定値を付け、中身を確かめています。
- チャットツールは、リクエストのたびにすべてモデルへ送られます。増やしすぎないようにして、ほかの機能は[エントリー](./entries)にしてください。
- プラグイン工房のプロジェクトで**開発中**がオンになっていると、キャラクターにはそのプラグインのツールが見えません。

もっと詳しく：[キャラクターが呼べるツール](./tool-calling)。

## Web から情報を取ってくる {#fetch-something-from-the-web}

ID：`outdoor_temperature`。公開されている天気サービスに、気温を問い合わせるエントリーです。

```python
import httpx
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry
from pydantic import BaseModel, Field


class Place(BaseModel):
    latitude: float = Field(ge=-90, le=90, description="緯度。たとえば 35.68")
    longitude: float = Field(ge=-180, le=180, description="経度。たとえば 139.69")


@neko_plugin
class OutdoorTemperaturePlugin(NekoPluginBase):
    @plugin_entry(
        id="current_temperature",
        name="今の気温",
        description="指定した場所の、今の屋外の気温を調べる",
        llm_result_fields=["summary"],
    )
    async def current_temperature(self, place: Place):
        query = {"latitude": place.latitude, "longitude": place.longitude, "current": "temperature_2m"}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get("https://api.open-meteo.com/v1/forecast", params=query)
                response.raise_for_status()
                degrees = response.json()["current"]["temperature_2m"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            self.logger.warning("天気の取得に失敗しました: %s", type(exc).__name__)
            return Err(SdkError("天気サービスから応答がありませんでした。少し待ってから、もう一度試してください。"))
        return Ok({"summary": f"その場所の今の気温は {degrees} °C です。", "degrees_c": degrees})
```

```toml
# plugin.toml
[permissions.require]
"system.network:connect" = { reason = "Open-Meteo に気温を問い合わせるため", hosts = ["api.open-meteo.com"] }
```

`httpx` は外部のライブラリです。プラグインの `pyproject.toml` にある `dependencies = []` を、次のように変えます。

```toml
dependencies = ["httpx==0.28.1"]
```

続けて `uv run neko-plugin sync outdoor_temperature --clean` を実行します。インストール版のアプリでは、代わりにプロジェクトの**依存関係**タブでパッケージを追加します。終わったら、プラグインをリロードしてください。

- タイムアウトは必ず設定し、エントリー自体の制限時間より短くします。設定しないと、サーバーが応答しないときにユーザーを 300 秒待たせることがあります。
- 非同期のライブラリを使い、クライアントはエントリーの中で作ります。[イベントループとブロッキング呼び出し](./runtime-model#event-loops-and-blocking-calls)を参照してください。
- `Err` のメッセージは短くします。サーバーの応答をそのまま入れないでください。

もっと詳しく：[権限](./permissions)、[プラグインで Python パッケージを使う](./project-python-packages)。

## 再起動しても消えないメモ {#notes-that-survive-a-restart}

ID：`notes`。プラグインのキーバリューストアに文章を保存する、三つのエントリーです。

```python
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class NotesPlugin(NekoPluginBase):
    @plugin_entry(
        id="save_note",
        name="メモを保存",
        description="タイトルを付けてメモを保存する。同じタイトルのメモがあれば上書きする",
        llm_result_fields=["summary"],
    )
    async def save_note(self, title: str, text: str, **_):
        saved = await self.store.set(f"note:{title}", text)
        if isinstance(saved, Err):
            return saved
        return Ok({"summary": f"メモ「{title}」を保存しました。"})

    @plugin_entry(
        id="read_note",
        name="メモを読む",
        description="指定したタイトルのメモを読む",
        llm_result_fields=["text"],
    )
    async def read_note(self, title: str, **_):
        stored = await self.store.get(f"note:{title}")
        if isinstance(stored, Err):
            return stored
        if stored.value is None:
            return Err(SdkError("そのタイトルのメモはありません。"))
        return Ok({"text": stored.value})

    @plugin_entry(
        id="list_notes",
        name="メモの一覧",
        description="保存したメモのタイトルをすべて並べる",
        llm_result_fields=["summary"],
    )
    async def list_notes(self, **_):
        keys = await self.store.keys("note:")
        if isinstance(keys, Err):
            return keys
        titles = [key.removeprefix("note:") for key in keys.value]
        return Ok({"summary": "、".join(titles) or "メモはまだありません。", "titles": titles})
```

```toml
# plugin.toml
[plugin.store]
enabled = true
```

- `[plugin.store]` がないと何も保存されず、エラーも出ません。`set()` は何もせず、`get()` は `None` を返します。
- ストアは `Ok` か `Err` を返します。サンプルのように確かめてください。
- `list_notes` がタイトルを一つの文字列にまとめているのは、リストだと AI には長さしか見えないからです。[AI に見せる内容を選ぶ](./entries#controlling-what-the-ai-sees)を参照してください。

もっと詳しく：[設定・データ・ファイル](./storage)。

## AI モデルに頼む {#ask-an-ai-model}

ID：`summarizer`。ユーザーが N.E.K.O に設定したモデルを使うエントリーです。プラグインは、キーも接続先も持ちません。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class SummarizerPlugin(NekoPluginBase):
    @plugin_entry(
        id="summarize",
        name="要約",
        description="文章を一文か二文に要約する",
        llm_result_fields=["summary"],
        timeout=120,
    )
    async def summarize(self, text: str, **_):
        client = await self.ctx.models.get_client()
        response = await client.chat.completions.create(
            model="summary",  # plugin.toml に書いた名前。モデル自体の名前ではない
            messages=[
                {"role": "system", "content": "文章を一文か二文に要約してください。"},
                {"role": "user", "content": text},
            ],
            max_completion_tokens=256,
        )
        return Ok({"summary": response.choices[0].message.content or ""})
```

```toml
# plugin.toml
[plugin.models.summary]
label = "文章の要約"

[permissions.require]
"plugin_sdk.models:invoke" = { reason = "渡された文章を要約するため" }
```

- 開発中のプラグインでは、プラグインのページの**モデル**で一度だけモデルを選びます。選ぶまでは、呼び出しが `model_usage_not_bound` で失敗します。インストールしたプラグインでは、N.E.K.O が自動で選びます。
- エントリーに `timeout` を付けているので、モデルが応答しないときも、ユーザーを既定の 300 秒まで待たせません。
- リクエストが失敗するとクライアントが例外を送出し、エントリーもそのエラーで失敗します。例外を捕まえて自分のメッセージを返す方法は、[モデルを呼び出す](./models#call-the-model)にあります。

もっと詳しく：[AI モデルを呼ぶ](./models)。

## ほかのものから始める {#other-starting-points}

| 作りたいもの | 読むページ |
|---|---|
| ボタンやフォームのあるパネル | [Hosted UI](./hosted-ui) |
| チャットに出るカード | [チャットカード](./chat-cards) |
| 設定をもとに実行時に作るエントリー | [動的エントリー](./entries#dynamic-entries-register-at-runtime) |
| たくさんのエントリーを複数のファイルに分ける | [PluginRouter](./router) |
| ほかのプラグインの呼び出し | [ほかのプラグインを呼ぶ](./sdk-reference#call-another-plugin) |

## 参考になる実際のプラグイン {#real-plugins-to-read}

| プラグイン | 参考になるところ |
|---|---|
| [memo_reminder](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/memo_reminder) | 決めた時刻に知らせ、再起動しても消えないリマインダー。正しいキャラクターへのプッシュ。プッシュが受け付けられなかったときの再試行 |
| [web_search](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/web_search) | 再試行、代わりの手段、キャッシュを備えた Web リクエスト。設定フォーム。オンデマンドで起動し、使わない間はスリープするプラグイン |
| [lifekit](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/lifekit) | ルーターに分けた多数のエントリー。ガイド付きのパネル。八つの言語の文章。チャットのツールバーのボタン。テスト |
| [mcp_adapter](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/mcp_adapter) | 外部プロトコル用のアダプター。動的エントリー。アクションのあるパネル。再起動をまたいで残る状態 |
| [model_api_example](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/docs/examples/model_api_example) | テキスト、画像、ストリーミングの応答を扱うモデル呼び出し |

上の四つは N.E.K.O に含まれているプラグインです。中には、内部のモジュールをインポートしたり、非公開のメソッドを呼び出したりしているものがあります。そこは真似しないでください。自分のプラグインでインポートしてよいのは `plugin.sdk.plugin` だけです。アダプターなら `plugin.sdk.adapter` も使えます。
