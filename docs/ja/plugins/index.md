# プラグインの概要

プラグインを使うと、N.E.K.O に新しいことを覚えさせられます。たとえば、キャラクターがチャット中に使うツール、声で知らせてくれるリマインダー、アプリの中のパネルなどです。このページでは、プラグインが何でできているかと、次に読むページを紹介します。

## 自分に合った始め方 {#pick-your-path}

| こんな人 | 始めるページ |
| --- | --- |
| コードは書かない、または AI エージェントに書いてもらいたい | [AI エージェントでプラグインを作る](./coding-agents) |
| 自分で Python を書く | [クイックスタート](./quick-start)（ソース版の N.E.K.O を使います） |
| 基本はわかっていて、知りたいことが決まっている | [下の表](#i-want-to) |
| 古い N.E.K.O 向けに書いたプラグインがある | [古いプラグインを移行する](./migration-v0.9) |
| 2026 年 11 月中旬より前にプラグインを書いた | [Plugin host changes since 2026-11-15](/changelog/plugin-host-changes)（英語・[中国語](/zh-CN/changelog/plugin-host-changes)）：本体の変更点と、プラグインの修正が必要かどうか |

公開する前に[ベストプラクティス](./best-practices)を読んでください。必ず守るルールとチェックリストがあります。

あなたが Coding Agent なら、まずプラグインのフォルダーにある `AGENTS.md` を読んでください。N.E.K.O が新しいプラグインに必ず書き込むファイルです。

## プラグインとは {#what-a-plugin-is}

プラグインは小さな Python プロジェクトです。最初に見るのは、次の二つのファイルだけです。

```text
hello_world/
├── plugin.toml   # プラグインの情報：ID、名前、バージョン、Python クラス
└── __init__.py   # プラグインの動作
```

次の `plugin.toml` と `__init__.py` があれば、それだけで一つのプラグインになります。

```toml
[plugin]
id = "hello_world"
name = "Hello World"
description = "名前を呼んであいさつします。"
version = "0.1.0"
type = "plugin"
entry = "plugin.plugins.hello_world:HelloWorldPlugin"

[plugin.sdk]
supported = ">=0.1.0,<0.3.0"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloWorldPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="あいさつ", description="名前を呼んであいさつする")
    async def hello(self, name: str = "みんな", **_):
        return Ok({"message": f"{name}、こんにちは！"})
```

これらのファイルを手で書く必要はありません。`neko-plugin init` か、プラグイン工房の**新規プラグイン**ボタンで作れます。テスト、Coding Agent 向けのガイド、Git リポジトリも一緒に用意されます。

N.E.K.O は `plugin.toml` を読み、プラグインを一覧に表示します。ユーザーがプラグインをオンにすると、N.E.K.O がクラスを読み込みます。プラグインはそのまま呼び出しを待ちます。呼び出されるたびに `async` 関数が一つ動き、`Ok(...)` か `Err(...)` を返します。

Agent は、キャラクターに代わってタスクを実行する N.E.K.O の機能です。プラグインを直接呼ぶこともあれば、使い魔（N.E.K.O のタスクエージェント）に任せることもあります。にゃんパワーは、こうした機能をまとめて扱うウィンドウで、メインスイッチもここにあります。にゃんパワーがオフの間は、どのプラグインも動きません。

「エントリー」という言葉には、二つの意味があります。

- `plugin.toml` の `[plugin].entry` は、N.E.K.O が読み込む Python クラスを指します。
- `@plugin_entry(id="hello")` は、外から呼び出せる機能を一つ宣言します。ユーザーも、Agent も、パネルも、ほかのプラグインも、この ID で呼び出します。

プラグインは N.E.K.O 本体の外で動きます。専用プロセスで動く場合も、ほかのプラグインとプロセスを共有する場合もあります。詳しくは[プラグインの動き方](./runtime-model)を参照してください。

### プラグインとアダプター {#plugin-or-adapter}

`plugin.toml` の `type` には、次のどちらかを書きます。

| `type` | 使いどころ | インポート元 |
| --- | --- | --- |
| `plugin` | ほとんどの場合 | `plugin.sdk.plugin` |
| `adapter` | 外部プロトコルからの呼び出しを受け取り、プラグインに渡す | `plugin.sdk.adapter` も使う。[アダプター](./advanced)を参照 |

## やりたいことから探す {#i-want-to}

### 機能を作る {#build-a-feature}

| やりたいこと | 読むページ |
| --- | --- |
| ユーザー、Agent、ほかのプラグインから自分のコードを呼べるようにする | [エントリーとパラメーター](./entries) |
| チャット中にキャラクターが自分で呼ぶツールを作る | [キャラクターが呼べるツール](./tool-calling) |
| エントリーとツールのどちらにするか決める | [エントリーの種類を選ぶ](./tool-calling#choosing-an-entry-type) |
| キャラクターに話してもらう、またはメッセージを送る | [メッセージを送る](./push-message) |
| キャラクターが話す文章を、正しい名前を入れて書く | [キャラクターのための文章](./character-dialogue) |
| タイマーで、または起動時や終了時にコードを動かす | [デコレーター](./decorators) |
| 設定、データ、ファイルを保存する | [設定・データ・ファイル](./storage) |
| AI モデルを呼ぶ | [AI モデルを呼ぶ](./models) |
| チャットのメッセージや記憶を読む、またはほかのプラグインを呼ぶ | [SDK リファレンス](./sdk-reference) |
| プラグインに何を許すかを宣言する | [権限](./permissions) |
| Python ライブラリを使う | [プラグインで Python パッケージを使う](./project-python-packages) |
| コードをどれくらい長く動かせるか、いつ止められるかを知る | [プラグインの動き方](./runtime-model) |

### 画面に表示する {#show-something}

| やりたいこと | 読むページ |
| --- | --- |
| アプリにパネルやガイドのページを追加する | [Hosted UI](./hosted-ui) |
| ボタン付きのカードをチャットに出す、またはタスク画面にビューを出す | [チャットカードとビュー](./chat-cards) |
| 自分の HTML ページを使う、またはローカルの Web サービスを動かす | [静的ページとローカルサービス](./static-ui) |
| キャラクターの返信のあとに画像を出す | [返信のあとに画像を出す](./reply-tail) |

### チェックして公開する {#check-and-publish}

| やりたいこと | 読むページ |
| --- | --- |
| チェックやテストを実行する、または失敗の原因を調べる | [CLI リファレンス](./cli-reference) |
| プラグインや新しいバージョンを公開する | [プラグインの公開と更新](./cli) |

### 調べる {#look-something-up}

| やりたいこと | 読むページ |
| --- | --- |
| `plugin.toml` のキーを調べる | [plugin.toml](./plugin-toml) |
| SDK のメソッドを調べる | [SDK リファレンス](./sdk-reference) |
| 大きなプラグインを複数のファイルに分ける | [PluginRouter](./router) |
| 動くサンプルをコピーする | [サンプル](./examples) |

[テーマパック](./theme-packages)は、チャットの見た目を変えるものです。プラグインではなく、コードも要りません。
