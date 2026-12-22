# チャットカードとビュー

ボタンの付いた小さな HTML のカードを出せます。チャットのメッセージとして出すもの（カード）と、にゃんパワーのタスク画面のタブとして出すもの（ビュー）があります。TSX も JavaScript もパネルも要りません。

| | カード | ビュー |
|---|------|------|
| 場所 | チャットのメッセージの間 | にゃんパワーのタスク画面で、**タスク**の隣 |
| 作り方 | `await self.ctx.create_card(...)` | `await self.ctx.create_view(...)` |
| 数 | 送った数だけ | プラグインとキャラクターの組み合わせごとに一つ。新しいものが古いものを置き換えます |
| 向いているもの | 提案、結果、選択 | 進み具合や、ずっと見えていてほしいもの |

## ボタン付きのカード {#a-card-with-a-button}

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class TeaTimerPlugin(NekoPluginBase):
    @plugin_entry(id="offer_tea", description="お茶のタイマーをすすめるカードを出す。")
    async def offer_tea(self, **_):
        card = await self.ctx.create_card(
            html='<p>お茶を 3 分蒸らしますか？</p><button data-neko-action="start">開始</button>',
            css="button { padding: 8px 16px; }",
            actions={"start": {"entry": "start_tea", "args": {"minutes": 3}}},
            summary="お茶のタイマーを始めますか？",
        )
        return Ok({"card_id": card.id})

    @ui.action()
    @plugin_entry(
        id="start_tea",
        description="お茶のタイマーを開始する。",
        metadata={"agent_hidden": True},
    )
    async def start_tea(self, minutes: int, _ctx: dict | None = None, **_):
        # ここで自分のタイマーを開始する
        card_id = (_ctx or {}).get("card_id")
        if card_id:
            card = self.ctx.get_card(card_id)
            await card.update(
                html=f"<p>{minutes} 分のタイマーを始めました。</p>",
                summary="お茶のタイマーを開始しました",
                actions={},
            )
        return Ok({"message": "タイマーを開始しました"})
```

`plugin.toml` で権限を宣言します。宣言がないと `neko-plugin check` が指摘します。

```toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "ボタン付きのカードをチャットに出すため" }
```

ボタンのしくみは次のとおりです。

1. `data-neko-action="start"` は、`actions` のキーを指します。使えるのは本物の `<button>` だけです。
2. `entry` は、同じプラグインのエントリーを指します。そのエントリーに `@ui.action` が付いていないと、ボタンを押しても失敗します。
3. `args` は引数で、カードを作るときに決まります。カードは入力欄の内容を読み取れません。
4. エントリーが動いている間、ボタンは押せなくなり、カードの下の行に「実行中…」と出ます。
5. エントリーが終わると、その行に `Ok({...})` の `message` のテキストが出ます。なければ「完了」と出ます。

カードの下の行については、次のことを知っておいてください。

- 押されたボタンが `update()` でなくなった場合や、エントリーが終わったあとに `update()` した場合、この行は消えます。カードを更新するときは、例のように結果を `html` に入れてください。
- 例外が起きると、例外のメッセージが出ます。`Err(...)` の場合は、先頭に技術的な文字列 `Plugin '...' entry '...' execution failed:` が付きます。起こりうるとわかっている問題なら、`Ok({...})` でわかりやすい `message` を返してください。
- ボタンを押してもプラグインは起動しません。プラグインがオフか[待機中](./runtime-model#start-on-demand)なら、この行にプラグインが起動していないと出ます。カードにボタンを付けるプラグインでは、`activation = "on_demand"` を使わないでください。

## 呼び出しの一覧 {#the-calls}

| 呼び出し | パラメーター |
|------|------------|
| `create_card` | `html` と `summary` は必須。`css`、`actions`、`target_lanlan` は省略できます |
| `create_view` | `title` と `html` は必須。`css`、`actions`、`summary`（既定は title と同じ）、`target_lanlan` は省略できます |
| `card.update`、`view.update` | `html`、`css`、`summary`、`actions` のうち必要なもの。ビューでは `title` も使えます |
| `view.close()` | ビューを消します。カードにはこの呼び出しがありません |
| `get_card(id)`、`get_view(id)` | ID からカードやビューをもう一度取り出します。`target_lanlan` は省略できます。カードがまだあるかどうかは確認しません |

- `update()` が変えるのは、渡したものだけです。`actions={}` はボタンを動かなくするだけなので、`html` も一緒に変えてください。`css=""` にすると自分のスタイルが消えます。
- `summary` は文字だけの版です。チャットをコピーしたり書き出したりするときと、スクリーンリーダーが読む名前に使われます。
- `target_lanlan` は、カードを出す相手のキャラクターです。指定しなければ、今の呼び出しのキャラクターに出ます。そのあとの更新も、すべて同じキャラクターに届きます。
- タイマーやスレッドには「今の呼び出し」がありません。そこでは `target_lanlan` を渡してください。渡さないと、開いているキャラクターがちょうど一人のときだけカードが出ます。それ以外のときは捨てられます。
- `await` が終わるのはカードを渡し終えたときで、ユーザーが見たときではありません。渡せなかったときは `CardSubmissionError` になります（`plugin.sdk.plugin` からインポートします）。エラーメッセージの最後には、[これらの理由](./push-message#submission-result)のどれかが入ります。

## ボタンのエントリーが受け取るもの {#what-the-button-entry-receives}

必要なら、エントリーに `_ctx: dict | None = None` を付けます。

| `_ctx` のキー | 入っているとき |
|---------------|--------------|
| `card_id` | カードかビューから呼ばれた |
| `view_id` | ビューから呼ばれた |
| `lanlan_name` | カード、ビュー、Agent のどれかから呼ばれた |

Agent、ほかのプラグイン、自分のパネルも、同じエントリーを呼べます。カードがなくても動くように、例のように `.get()` を使ってください。ほかのキーは[エントリーに渡されるもの](./entries#what-your-entry-receives)に載っています。

ボタンは、別のウィンドウでもう一度押されることがあります。それで困るなら、二度動いても大丈夫なエントリーにしてください。

ボタンから呼ばれたエントリーの中では、`run_update()` と `export_push()` はエラーになります。[「実行」になるのは一部の呼び出しだけ](./sdk-reference#run-update)だからです。進み具合は `update()` で見せてください。

## 何分もかかる作業 {#work-that-takes-minutes}

エントリーが終わるまで、ボタンは処理中のままです。待つのは最大でおよそ 5 分で、それを過ぎると、動いている `async` のエントリーはキャンセルされます。`timeout` をもっと長くしても同じです。ユーザーをそんなに待たせないよう、バックグラウンドのタスクを始めてすぐに戻り、ビューの更新はそのタスクから行ってください。

```python
import asyncio
from html import escape

from plugin.sdk.plugin import CardSubmissionError, NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class DownloaderPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._jobs = set()

    @plugin_entry(id="offer_file", description="ダウンロードできるファイルを表示する。")
    async def offer_file(self, name: str, **_):
        await self.ctx.create_view(
            title="ダウンロード",
            html=f'<p>{escape(name)}</p><button data-neko-action="get">ダウンロード</button>',
            actions={"get": {"entry": "download_file", "args": {"name": name}}},
        )
        return Ok({"shown": True})

    @ui.action()
    @plugin_entry(
        id="download_file",
        description="ファイルを一つダウンロードする。",
        metadata={"agent_hidden": True},
    )
    async def download_file(self, name: str, _ctx: dict | None = None, **_):
        view_id = (_ctx or {}).get("view_id")
        view = self.ctx.get_view(view_id) if view_id else None
        job = asyncio.create_task(self._download(name, view))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return Ok({"message": "ダウンロードを開始しました"})

    async def _download(self, name, view):
        await self._show(view, f"<p>{escape(name)} をダウンロードしています…</p>")
        try:
            await asyncio.sleep(40)  # 実際の作業はここに書く
            result = "の準備ができました"
        except Exception as error:
            self.logger.warning("ダウンロードに失敗しました: %s", type(error).__name__)
            result = "をダウンロードできませんでした"
        await self._show(view, f"<p>{escape(name)} {result}。</p>")

    async def _show(self, view, html):
        if view is None:
            return
        try:
            await view.update(html=html, actions={})
        except CardSubmissionError as error:
            self.logger.warning("ビューを更新できませんでした: %s", error)
```

[バックグラウンド処理](./runtime-model#background-work)も参照してください。ビューを閉じても、タスクは止まりません。

## HTML とスタイル {#html-and-styles}

- スクリプトと `onclick` は動きません。フォームとフレームも使えません。
- リンクはユーザーのブラウザーで開きます。
- 画像には `https://` か `data:` の URL が必要です。
- 一回の呼び出しで送れるのは、全部で [512 KiB](./push-message#the-whole-push) までです。大きな `data:` の画像が入っているなど、これを超えるカードは `CardSubmissionError` になります。
- 外部から来たテキストは `html.escape()` に通してください。
- `html`、`css`、`summary`、`title` は普通の文字列にします。そうでないと `TypeError` になります。`tr(...)` は使えず、テキストが自動で翻訳されることもありません。
- カードは、チャットのフォント、文字の色、明るい配色か暗い配色かを引き継ぎます。背景は透明で、余白は 12 px です。`background` を設定するなら `color` も設定してください。そうしないと、もう一方のテーマで文字が読めなくなることがあります。
- カードの高さは 640 px まで伸びます。それを超えるとスクロールします。

## カードとビューにできないこと {#what-cards-and-views-do-not-do}

- キャラクターはカードやビューのことを知りません。カードを出しても返信は始まらず、中身もキャラクターには渡りません。話してほしいときは [`push_message`](./push-message) を使ってください。
- カードとビューは保存されません。再起動したときや、カードがチャットから流れて消えたときは、なくなります。誰もチャットを開いていなければ、カードは失われます。
- なくなったカードやビューが、更新で戻ってくることはありません。新しく作ってください。

ビューには、次の決まりもあります。

- 最初のビューは、タスク画面を開きます。そのあとのビューはタブに点が付くだけなので、ユーザーが見ているものはそのままです。更新でタブが切り替わることはありません。
- ユーザーはいつでもビューを閉じられます。閉じられたビューや、置き換えられたビューへの更新は無視されます。
