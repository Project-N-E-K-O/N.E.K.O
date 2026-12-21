# 最初のプラグインを作る

何も入っていないパソコンから始めて、Hello World プラグインが N.E.K.O で動くところまで進みます。自分で Python を書く人が、ソース版の N.E.K.O で作業するためのページです。

インストール版のアプリを使っている人や、AI エージェントにコードを書いてもらいたい人は、[AI エージェントでプラグインを作る](./coding-agents)を読んでください。

## 1. ツールを確認する {#_1-check-the-tools}

ターミナルを開いて、次を実行します。

```bash
git --version
uv --version
node --version
```

どのコマンドもバージョンを表示するはずです。足りないものはインストールしてください。

| ツール | 使いみち | インストール |
| --- | --- | --- |
| Git | N.E.K.O の取得。プラグインも一つずつ独立した Git リポジトリになります | [Git のダウンロード](https://git-scm.com/downloads) |
| uv | Python とすべての Python パッケージ。Python を自分で入れる必要はありません | [uv のインストールガイド](https://docs.astral.sh/uv/getting-started/installation/) |
| Node.js 22（22.12 以降）、または 24 以降 | 手順 8 で N.E.K.O の Web ページをビルドする | [Node.js のダウンロード](https://nodejs.org/) |

## 2. N.E.K.O のソースを取得する {#_2-get-the-n-e-k-o-source}

プラグイン CLI は N.E.K.O のソースに含まれています。単独ではインストールできません。

```bash
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
```

`--filter=blob:none` を付けると、ダウンロードが小さくなります。すでにチェックアウトがあるなら、クローンし直さずにそのフォルダーへ移動してください。フォルダーがすでにあるために `git clone` が止まったら、消す前に必ず中身を確かめてください。

## 3. Python の環境を用意する {#_3-install-the-python-environment}

N.E.K.O リポジトリのルートで実行します。

```bash
uv sync
uv run neko-plugin --help
```

初回の `uv sync` は、Python とたくさんのパッケージをダウンロードします。しばらく時間がかかります。

ヘルプには `init`、`check`、`sync`、`build`、`publish` などのコマンドが並びます。全部の説明は [CLI リファレンス](./cli-reference)にあります。

このページの `uv run ...` コマンドは、どれも N.E.K.O リポジトリのルートで実行してください。

## 4. プラグインを作成する {#_4-create-the-plugin}

```bash
uv run neko-plugin init hello_world --name "Hello World"
```

`hello_world` はプラグイン ID です。英小文字で始め、英小文字、数字、アンダースコアだけを使います。`--name` はユーザーに見える名前です。省略すると ID がそのまま使われます。

このコマンドは `plugin/plugins/hello_world/` にプロジェクトを作ります。

```text
plugin/plugins/hello_world/
├── plugin.toml             # プラグインの情報
├── __init__.py             # プラグインの動作
├── config.example.toml     # 新しいユーザーの最初の設定
├── pyproject.toml          # Python ライブラリ
├── tests/test_smoke.py
├── README.md
├── AGENTS.md, CLAUDE.md    # Coding Agent 向けのガイド
├── .agents/skills/neko-plugin/
├── .github/workflows/      # GitHub 用の verify.yml と release.yml
├── ruff.toml, .gitignore, .vscode/
└── .git/                   # プラグイン専用の Git リポジトリ
```

N.E.K.O はこのフォルダーからプラグインを直接動かします。別の場所にコピーしないでください。フォルダーがすでにあるときは、`init` は何も変更せずに止まります。

プラグインが実行中に書き込むデータは、ここではなくユーザーデータのフォルダーに入ります。[設定・データ・ファイル](./storage)を参照してください。

## 5. 最初のチェックを実行する {#_5-run-the-first-check}

```bash
uv run neko-plugin check hello_world
```

作ったばかりのプロジェクトでは、次のように表示されます。

```text
[OK] hello_world: check found 0 error(s), 1 warning(s)
```

この警告は、`plugin/plugins` にあるプラグインでは Git のチェックを省く、という知らせです。出ていて問題ありません。ただし、ここでは `check` がコミット忘れを教えてくれない、ということでもあります。

`[FAIL]` はエラーがあるという意味です。多くのメッセージには、下に `fix:` の行が付いていて、直し方が書いてあります。新しい警告が出たら、それも読んでください。設定が無視されているという知らせかもしれません。`[ADVISORY]` と `[RUNTIME-HINT]` の行はアドバイスで、件数には入りません。説明は [CLI リファレンス](./cli-reference#advisory-and-runtime-hints)にあります。

## 6. プラグインの設定ファイルを見る {#_6-look-at-the-plugin-configuration}

`plugin/plugins/hello_world/plugin.toml` を開きます。

```toml
[plugin]
id = "hello_world"
name = "Hello World"
version = "0.1.0"
type = "plugin"
entry = "plugin.plugins.hello_world:HelloWorldPlugin"

[plugin.sdk]
recommended = ">=0.1.0,<0.2.0"
supported = ">=0.1.0,<0.3.0"
```

- `id` はプラグインを見分けるための ID です。フォルダー名と同じにします。あとから変えないでください。
- `entry` は Python クラスを `module.path:ClassName` の形で指します。

ほかの人に使ってもらう前に、`[plugin]` の下に `description` と、一行の `short_description` を書き足してください。Agent（タスクを実行する N.E.K.O の機能）は、この文章を見てプラグインを選びます。すべてのキーは [plugin.toml](./plugin-toml) にあります。

`config.example.toml` には、新しいユーザーの最初の設定を書きます。

```toml
[plugin_runtime]
enabled = true
auto_start = false
```

- `auto_start = false` だと、ユーザーがオンにするまで、プラグインは N.E.K.O と一緒に起動しません。
- N.E.K.O は、最初に起動する前に一度だけこのファイルをコピーします。あとで編集しても、手元のコピーの値は変わりません。[設定](./storage#settings)を参照してください。

## 7. 最初の機能を書く {#_7-write-the-first-feature}

`plugin/plugins/hello_world/__init__.py` を開きます。エントリーが一つ、すでに書かれています。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloWorldPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="Hello", description="Say hello")
    async def hello(self, name: str = "World", **_):
        return Ok({"message": f"Hello, {name}!"})
```

| コード | 意味 |
| --- | --- |
| `@neko_plugin` | プラグインのクラスであることを示します |
| `NekoPluginBase` | ログ、設定、保存などの機能をクラスに与えます |
| `@plugin_entry(...)` | この関数を `hello` という ID で呼び出せるようにします |
| `async def` | どのエントリーにも必要 |
| `name: str = "World"` | 省略できるテキストのパラメーター |
| `**_` | 関数で名前を挙げていない引数をまとめて受け取ります。これがないと、AI が勝手に足した引数のせいで呼び出しが失敗します |
| `Ok({...})` | 成功の結果 |

最後の行を書き換えます。

```python
return Ok({"message": f"{name}さん、N.E.K.O へようこそ！"})
```

ファイルを保存して、もう一度 `uv run neko-plugin check hello_world` を実行します。

エントリーと、キャラクターがチャット中に自分で呼ぶツールは別のものです。[エントリーの種類を選ぶ](./tool-calling#choosing-an-entry-type)を参照してください。

## 8. N.E.K.O で動かす {#_8-run-it-in-n-e-k-o}

N.E.K.O の Web ページを一度だけビルドします。

::: code-group

```powershell [Windows]
.\build_frontend.bat
```

```bash [macOS / Linux]
./build_frontend.sh
```

:::

`git pull` でチェックアウトを更新したら、`uv sync` とこのスクリプトをもう一度実行してください。

インストール版の N.E.K.O があるなら、完全に終了しておきます。動いたままだと、ランチャーは「Another N.E.K.O runtime already holds the single-instance lock」と表示してすぐに終わります。ソース版は、ユーザーデータのほとんどをアプリと共有します。両方を同時に動かすには、どちらかに専用のフォルダーとポートを割り当てます。[開発者ノート](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/contributing/developer-notes.md)の「Two backends on one machine」を見てください。

N.E.K.O を起動します。

```bash
uv run python launcher.py
```

このターミナルは N.E.K.O が使います。開いたままにして、ほかのコマンドは別のターミナルで実行してください。Ctrl+C で N.E.K.O が止まります。

表示されたアドレス（ふつうは `http://127.0.0.1:48911`）を開いて、プラグインを試します。

1. にゃんパワーのウィンドウを開き、にゃんパワーがオンになっていることを確かめます。どこを押すかは[プラグイン管理画面の開き方](./coding-agents#how-to-open-plugin-manager)にあります。オフの間は、どのプラグインも動きません。
2. **プラグイン > インストール済み**を開きます。**Hello World** が見当たらなければ、**その他 > 表示を更新**を押します。**その他**は、ページ右上の三つの点です。
3. **Hello World** のカードの**その他**ボタンを押し、**ログ**を選びます。**プラグイン診断**のページが開きます。
4. 上の**起動**を押します。
5. **エントリーポイント**タブを開き、**Hello** の横の**トリガー**を押します。
6. `name` を入力して**トリガー**を押します。「トリガー成功」は、呼び出しを送ったという意味でしかありません。
7. **開発者センター > 実行履歴**を開き、いちばん新しい実行を選びます。**出力結果**にメッセージが入っています。実行が**失敗**になっているときは、理由もそこにあります。

カードのスイッチでもプラグインを起動できます。違いが一つあります。スイッチをオンにすると、それ以降、プラグインは毎回 N.E.K.O と一緒に起動します。

## 9. 変更してリロードする {#_9-change-it-and-reload}

作業中は**プラグイン診断**のページを開いたままにします。

1. 変更を保存します。
2. `uv run neko-plugin check hello_world` を実行します。
3. ページの**リロード**を押します。
4. もう一度**トリガー**を押します。失敗したら、**ログ**タブを読みます。

保存のたびに自動でリロードするには、`NEKO_PLUGIN_HOT_RELOAD=true` を付けて N.E.K.O を起動します。[開発中のホットリロード](./runtime-model#hot-reload-while-developing)を参照してください。

Python ライブラリを使うときは、`pyproject.toml` の `dependencies` に追加し、`uv run neko-plugin sync hello_world --clean` を実行してからリロードします。[プラグインで Python パッケージを使う](./project-python-packages)を参照してください。

## 10. テストしてパッケージにする {#_10-test-and-package-it}

```bash
uv run neko-plugin check -r hello_world
```

`tests/` のテストも実行し、パッケージを一度ビルドして、きちんと作れるか確かめます。公開する前には `precheck` を実行してください。[さらに多くの項目](./cli-reference#check-levels)をチェックします。

ほかの人に渡すファイルは、次のコマンドで作ります。

```bash
uv run neko-plugin build hello_world --out hello_world.neko-plugin
```

受け取った人は、**プラグイン > インストール済み > その他 > インポート**で取り込み、カードのスイッチをオンにします。自分で開発するだけなら、パッケージは要りません。

## 次のステップ {#next-steps}

| やりたいこと | 読むページ |
| --- | --- |
| 続きを書く前にルールを知る | [ベストプラクティス](./best-practices) |
| パラメーター、入力の検証、結果を追加する | [エントリーとパラメーター](./entries) |
| キャラクターに話してもらう、またはツールを渡す | [メッセージを送る](./push-message)、[キャラクターが呼べるツール](./tool-calling) |
| パネルを作る | [Hosted UI](./hosted-ui) |
| もっと大きなサンプルをコピーする | [サンプル](./examples) |
| プラグインをマーケットに出す | [プラグインの公開と更新](./cli) |
| ほかの話題を探す | [プラグインの概要](./#i-want-to) |
