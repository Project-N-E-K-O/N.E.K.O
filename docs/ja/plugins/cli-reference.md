# CLI リファレンス、チェック、デバッグ

`neko-plugin` は、プラグインの作成、チェック、テスト、ビルド、公開をするコマンドです。このページでは、すべてのコマンド、それぞれのチェックで調べる範囲、うまくいかないときの対処を説明します。

コマンドラインを使うには、ソース版の N.E.K.O が必要です（[クイックスタート](./quick-start)）。インストール版のアプリにコマンドラインはありません。代わりに**プラグイン工房**のボタンを使ってください（[AI エージェントでプラグインを作る](./coding-agents)）。

コマンドは N.E.K.O のルートで実行します。

```bash
uv run neko-plugin check hello_world
```

`plugin/plugins/` の外にあるプラグインは、フォルダーのパスで指定します。そのフォルダーの中で実行するときは、N.E.K.O のチェックアウトの場所を指定します。

```bash
uv run --project "<path to N.E.K.O>" neko-plugin check .
```

作業中は `check` を、push する前には `precheck` を実行します。`precheck` は GitHub と同じく、`lint`、`sync --clean`、テスト、パッケージのビルドを行います。

```bash
uv run neko-plugin check hello_world
uv run neko-plugin precheck hello_world
```

## コマンド {#commands}

`<plugin>` には、`plugin/plugins/` の下のフォルダー名かパスを書きます。どのコマンドも、`--help` を付けるとオプションがすべて表示されます。

| コマンド | すること | 知っておくとよいオプション |
| --- | --- | --- |
| `init <id>` | `plugin/plugins/<id>/` にプラグインを作ります。専用の Git リポジトリ付きです（ブランチは `main`、コミットはまだありません）。ID は `^[a-z][a-z0-9_]*$` に合う必要があります。フォルダーがすでにあると止まります | `--name`、`--type plugin`（既定）または `adapter`、`--output <folder>`、`--remote <GitHub URL>` |
| `setup-repo <plugin>` | 既存のプラグインに、足りない補助ファイル（`README.md`、`tests/test_smoke.py`、`.gitignore`、`.vscode/`、Coding Agent 向けのガイド）を加えます。すでにあるファイルは変わりません | `--github-actions` はワークフローと `ruff.toml` を加えます。`--git` はプラグイン専用のリポジトリを作ります（コミットはしません）。`--upgrade-github-actions` は標準のワークフローを更新します。`--dry-run` を足すと、変更内容を先に確認できます。`--overwrite` は既存の補助ファイルを置き換えます。自分で加えた変更も消えます |
| `create-repo <plugin>` | `gh` を使って GitHub に公開リポジトリ `n.e.k.o_plugin_<id>` を作り、`origin` に設定します。コミットと push のコマンドを表示しますが、push はしません | `--owner <name>`、`--private`（マーケットには公開リポジトリが必要です） |
| `check <plugin>` | `plugin.toml`、コード、ファイルを調べます。プラグインは実行しません | `-s` 厳格、`-r` リリースチェック、`-r` と一緒に使う `--skip-tests` |
| `lint <plugin>` | GitHub と同じ `ruff` のチェックで、エラー、使っていない名前、インポートの順序を調べます。`# noqa` は無視されます | |
| `sync <plugin>` | `pyproject.toml` に宣言したパッケージを `vendor/` にインストールします。[Python パッケージ](./project-python-packages)を参照 | `--clean` は、宣言から外したパッケージを削除します |
| `precheck <plugin>` | GitHub と同じく、`lint`、`sync --clean`、`check -r` を順に実行します。失敗したところで止まります | `--skip-tests`、`--json` |
| `build <plugin>` | `plugin/neko_plugin_cli/target/<folder name>.neko-plugin` を作ります | `-o <file>`、`-t <folder>`、`--all`、`--bundle`（二つ以上のプラグインを一つの `.neko-bundle` にまとめます）、`--include-vendor`（[`uv.lock`](./project-python-packages#vendor-or-uv-lock) のあるプラグイン専用） |
| `analyze <plugin> <plugin>` | 一つのバンドルにまとめたいプラグインを比べます。どの SDK バージョンとパッケージが共通かを表示します | |
| `publish <plugin>` | バージョンにタグを付け、GitHub Release を待ち、マーケットに知らせます。[プラグインの公開と更新](./cli)を参照 | `--timeout`、`--market-wait` |
| `install <package>` | 何もインストールしません。パッケージはアプリの**インストール済み > その他 > インポート**から入れる、という案内を表示します | |

プラグインが `plugin/plugins/` にない場合、`check`、`lint`、`precheck`、`setup-repo`、`create-repo` では `--plugins-root <folder>` も使えます。

終了コードは次のとおりです。

| コード | 意味 |
| --- | --- |
| `0` | 成功。警告があっても変わりません |
| `1` | コマンドが失敗しました。`[FAIL]` と `[ERROR]` の行を読んでください |
| `2` | オプションの間違い。`install` は常に `2` で終わります |
| `3` | `create-repo` だけで使います。`gh` がないか、サインインしていません。表示された手順を手作業で行ってください |

`lint` は `ruff` の終了コードを返します。

## チェックのレベル {#check-levels}

Verify は、プラグインを push するたびに動く GitHub のワークフローです（[公開](./cli#_2-pass-the-checks)）。

| 調べるもの | `check` | `check -s` | `check -r` | `precheck` | GitHub の Verify |
| --- | --- | --- | --- | --- | --- |
| `plugin.toml`、`config.example.toml`、エントリークラス、デコレーター、権限、`vendor/` | 調べる | 調べる | 調べる | 調べる | 調べる |
| 補助ファイルの不足（下の一覧） | 警告 | エラー | エラー | エラー | エラー |
| コミットしていないファイル | 警告 | 警告 | エラー | エラー | push されたコミットを調べる |
| アドバイスとランタイムのヒント | 出す | 出す | 出さない | 出さない | 出さない |
| `lint` | しない | しない | しない | する | する |
| `sync --clean` | しない | しない | しない | する | する |
| `tests/` のテスト | しない | しない | する | する | する |
| パッケージのビルドとハッシュ | しない | しない | する | する | する |

- `check` が通っても、Verify が通るとは限りません。push する前に `precheck` を実行してください。
- TSX パネルの中の誤りと、普通の `def` で書いたカスタムイベントのハンドラーには、どのレベルでも気づけません。プラグインを一度 N.E.K.O で動かしてみてください。
- 補助ファイルとは、`README.md`、`tests/test_smoke.py`、`.gitignore`、`.vscode/settings.json`、`.vscode/tasks.json`、`.github/workflows/verify.yml` のことです。削除しないでください。なくなったものは `setup-repo <plugin> --github-actions` で戻せます。
- `plugin/plugins/` にあるプラグインでは、Git のチェックは省かれ、そのことを知らせる警告が一つ出ます。コミットしていないファイルには気づきません。`publish` は Git のチェックを自分で行います。
- `check -r --market-release` は `publish` が実行するチェックです。自分で実行する必要はありません。
- 出力に `market_check_mode=legacy` とあるのは正常です。[サイズとファイルの制限](./cli#limits)は調べなかったという意味です。

ラベルの意味は次のとおりです。

| ラベル | 意味 |
| --- | --- |
| `[ERROR]` | 直す必要があります。コマンドが失敗するのはエラーのときだけです。多くの場合、その下の `fix:` の行に、実行すべきコマンドがあります |
| `[WARNING]` | 読んでください。足りないもの、非推奨のもの、無視されるもの（効果のない設定など）があります |
| `[INFO]` | [権限](./permissions#declare-what-you-use)についてスキャンで見つかったこと |
| `[ADVISORY]`、`[RUNTIME-HINT]` | [下](#advisory-and-runtime-hints)を参照 |

## パッケージに入るもの {#what-goes-into-a-package}

`build` は、プラグインフォルダーをパッケージにします。ただし、`.git`、`.github`、`.vscode`、`.idea`、`.venv`、`.agents`、`.claude`、`AGENTS.md`、`CLAUDE.md`、`.DS_Store`、キャッシュ、`*.pyc`、それにいちばん上の階層の `build/` と `dist/` は除かれます。ほかはすべて入ります。`tests/` も入ります。

::: warning 手元のビルドは `.gitignore` を読みません
キーの入った `.env` ファイル、テスト用のデータ、ローカルのデータベースがプラグインフォルダーにあると、自分のパソコンで作ったパッケージに入ってしまいます。そうしたファイルはプラグインフォルダーの外に置くか、下のルールで除いてください。GitHub で作ったパッケージに入るのは、コミットしたものと `vendor/` だけです。
:::

ほかにも除きたいものがあれば、プラグインの `pyproject.toml` にルールを加えます。

```toml
[tool.neko.build]
exclude_dirs = ["tests", "design"]
exclude_files = [".env", "*.psd"]
```

| キー | 効果 |
| --- | --- |
| `exclude_dirs` | そのフォルダーを、中身ごと除きます |
| `exclude_files` | ファイルを名前かパスで除きます |
| `exclude` | 一致するパスをすべて除きます。フォルダー名だけを書いても、中のファイルは除かれません。その場合は `exclude_dirs` を使ってください |
| `include` | ルールが許可リストに変わり、どのパターンにも一致しないファイルは除かれます。`plugin.toml` や自分の `.py` ファイルも含め、必要なものをすべて書かなければなりません |

値はどれもパターンのリストです。`*` は `/` にも一致します。`/` を含まないパターンは、どのフォルダーにあるファイルでも、ファイル名だけで一致します。ほかのキーを書くと、ビルドは失敗します。

## テストを実行する {#run-the-tests}

`check -r` と `precheck` は、プラグインの `tests/` フォルダーにあるテストを `pytest` ですべて実行します。`plugin/plugins/` にあるプラグインなら、作業中にテストだけを実行することもできます。

```bash
uv run python -m pytest plugin/plugins/hello_world/tests
```

N.E.K.O の外にあるプラグインフォルダーでは、`check -r <path>` を使います。そのまま `pytest` を実行しても、SDK が見つかりません。`check -r` はコミットしていないファイルがあると止まるので、先にコミットしてください。

プラグインのオブジェクトは、動いている N.E.K.O から `ctx` を受け取ります。テスト用の代わりの `ctx` は SDK にないので、処理は普通の関数に書き、その関数をテストします。

```python
# plugin/plugins/hello_world/greeting.py
def make_greeting(name: str) -> str:
    return f"こんにちは、{name.strip() or '世界'}！"
```

```python
# plugin/plugins/hello_world/tests/test_greeting.py
from plugin.plugins.hello_world.greeting import make_greeting


def test_empty_name_falls_back() -> None:
    assert make_greeting("  ") == "こんにちは、世界！"
```

- `async def test_...` の関数は、マーカーなしで動きます。
- テストは順番を入れ替えて実行され、それぞれ 300 秒で止められます。ほかのテストの結果に頼るテストを書かないでください。
- データには架空のものを使い、ファイルは pytest の `tmp_path` にだけ書きます。本物の会話、本物の API キー、実際に動いているサービスを使ってはいけません。
- 本物の N.E.K.O のデータに書き込むテストは失敗します。プラグインのデータを保存するコードをテストするときは、先に `monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))` を呼び出してください。プラグインは N.E.K.O のデータフォルダーの外に置いてください。中に置くと、そのフォルダーは保護されず、そこに書き込むテストも成功してしまいます。
- 権限を拒否されたときのプラグインの動きをテストするには、[FakePermissions](./permissions#test-with-fakepermissions) を参照してください。

`check -r`、`precheck`、GitHub で動くテストは、プラグインが動いているときと同じように、プラグイン自身の `vendor/` のパッケージをインポートできます。`pytest` をそのまま実行したときは見つからないので、テスト対象のモジュールがそれを使うなら `check -r` を使ってください。

## アドバイスとランタイムのヒント {#advisory-and-runtime-hints}

どちらも、`-r` を付けない `check` だけが出します。これが原因で失敗することはありません。ランタイムのヒントは `[RUNTIME-HINT] runtime[DEV_CANDIDATE_ON_DEMAND]: ...` のような行です。

**アドバイス**の行は、[必ず守るルール](./best-practices)に反するコードを示します。直してください。`vendor/` と `tests/` は調べません。

| コード | 見つかったもの | すること |
| --- | --- | --- |
| `host-import` | `utils`、`config`、`plugin.core` など、N.E.K.O 内部のインポート | `plugin.sdk.plugin` からインポートします（[ルール 2](./best-practices#_2-import-only-the-public-sdk)） |
| `print` | `print(...)` | `self.logger` を使います |
| `async-blocking` | `async def` の中に直接書いた `time.sleep`、`requests.*`、`subprocess.run`、`.call`、`.check_output` | 非同期ライブラリか `asyncio.to_thread` を使います（[ルール 7](./best-practices#_7-do-not-block-the-event-loop)） |
| `eval-exec` | `eval()` または `exec()` | `json.loads` などで入力を解析します |
| `pickle` | `pickle.load`、`pickle.loads`、`pickle.Unpickler` | JSON で保存します |
| `shell-true` | `shell=True` | 引数をリストで渡します |
| `verify-false` | `verify=False` | 削除します。プライベート CA を使う場合は、その証明書のパスを渡します |

**ランタイムのヒント**は、N.E.K.O がプラグインをどう動かすかを伝えます。情報であって、間違いの指摘ではありません。

| コード | 意味 | すること |
| --- | --- | --- |
| `DEV_CANDIDATE_ON_DEMAND` | 呼び出しに答えるだけのプラグインなので、ずっと動いている必要がありません | [オンデマンド起動](./runtime-model#start-on-demand)を検討します |
| `DEV_IDLE_WAKEUP_HINT` | タイマーかバックグラウンドのループがあるため、いつスリープさせてよいか N.E.K.O にはわかりません | [`can_freeze` ハンドラー](./decorators#sleep-and-wake-up)を検討します |
| `DEV_BLOCKED_FROM_SHARED_VENDOR`、`_NATIVE`、`_SERVICE` | パッケージ、ネイティブコード、ローカルサービスのどれかを含むため、[専用プロセス](./runtime-model#where-your-plugin-runs)で動きます | 何もしなくてかまいません |
| `DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION`、`_DYNAMIC_EXEC` | プロセス全体の状態（`os.environ`、`sys.path`、`os.chdir`）を変えるか、動的なコードを実行するため、同じく専用プロセスで動きます | できれば、そのコードを取り除きます |
| `DEV_BLOCKED_FROM_SHARED_ASYNC_SUBPROCESS` | `asyncio.create_subprocess_exec` か `_shell` でプログラムを起動するため、同じく専用プロセスで動きます | できれば `asyncio.to_thread(subprocess.run, ...)` に変えます |

プラグインが[共有ワーカー](./runtime-model#where-your-plugin-runs)で動いているときは、**開発者センター > ランタイムとテナント**に、さらに二つのヒントが出ます。非同期コードの中のブロッキング呼び出しと、停止したあとに残ったスレッドです。プラグイン工房のプロジェクトは専用プロセスで動くので、この二つは出ません。

## うまく動かないとき {#when-something-does-not-work}

1. **プラグイン > インストール済み**でプラグインのカードを見ます。エラーのあとは**停止**と表示され、**診断**のリンクが出ます。プラグイン工房のプロジェクトには、もう少し詳しく**クラッシュ**、**読み込み失敗**、**依存関係が未インストール**のどれかが出ます。
2. ログを読みます。カードの**その他 > ログ**か、プラグイン工房の**ログを表示**を押すと、**プラグイン診断**が開きます。たいてい、最初の `ERROR` の行が原因です。
3. `check` を実行します。警告も読んでください。
4. 下の表でメッセージを探します。
5. できるだけ小さな入力で再現させてから、プラグインフォルダーの中で直します。

| 見えるもの | 原因 | すること |
| --- | --- | --- |
| `MissingPythonDependencies`、`PLUGIN_PYTHON_DEPENDENCIES_MISSING`、または `check` の `vendor/ is missing` | 宣言したパッケージが `vendor/` にありません | プラグインを止めて `sync --clean` を実行するか、**依存関係**タブの**インストール / 更新**を押します。そのあと起動します |
| `PLUGIN_PYTHON_DEPENDENCIES_PENDING`、または状態が**依存関係が未インストール** | プラグインに `uv.lock` が付いていて、そのパッケージがまだこのパソコンに入っていません | アプリでプラグインを起動し、**インストールして起動**を押します |
| ライブラリの `ModuleNotFoundError` | パッケージを宣言していません | `pyproject.toml` に加えて `sync` を実行します。[Python パッケージ](./project-python-packages)を参照 |
| `utils` や `plugin.sdk.shared` の `ImportError` | N.E.K.O の内部をインポートしています。内部は予告なく変わります | `plugin.sdk.plugin` を使います |
| `the code uses ... but plugin.toml does not declare it` | `[permissions]` に権限が足りません | [理由を付けて宣言する](./permissions#declare-what-you-use)か、そのコードを取り除きます |
| `Entry must be 'async def'` | エントリーが普通の関数です | `async def` にします |
| ログに `Plugin event-loop stall` | 非同期コードの中にブロッキング呼び出しがあります | [イベントループとブロッキング呼び出し](./runtime-model#event-loops-and-blocking-calls)を参照 |
| `execution timed out after 30s` | エントリーが時間の上限を超えました | [タイムアウト](./runtime-model#timeouts)を参照 |
| プラグインが起動しない、または起動が時間切れになる | `startup` の中のエラーか、時間のかかる処理です | ログを読みます。`startup` は短くしてください。[起動、停止、クラッシュ](./runtime-model#starting-stopping-and-crashes)を参照 |
| `config.example.toml` の新しい既定値が効かない | 手元にある設定のコピーが、古い値のままです | アプリで変えます。[設定](./storage#settings)を参照 |
| `self.store` の値が消えた | ストアは既定でオフです | [キーバリューストア](./storage#key-value-store)を参照 |
| キャラクターがエントリーやチャットツールを使わない | いつ使うのかが説明に書かれていないか、ツールが登録されていません | [Agent がエントリーを呼ぶしくみ](./entries#how-the-agent-calls-an-entry)か[ツールが出てこないとき](./tool-calling#why-the-tool-does-not-show-up)を参照 |
| チャットツールが失敗し、プラグインのログには `error_type=...` しかない | チャットツールのエラーメッセージは、プラグインのログには書かれません | **開発者センター > サーバーログ**で、`llm_tool_callback exception` のあとを読みます |
| `check` は通るのに、GitHub の Verify が失敗する | `check` は lint、テスト、ビルドを行いません | `precheck` を実行します |
| `ruff` が `I001` か `F401` を報告する | インポートの順序が違うか、使われていないインポートがあります | プラグインフォルダーで `uvx ruff==0.12.4 check --fix .` を実行します。インポートの順序はどのファイルでも直りますが、`__init__.py` の使っていないインポートは削除されません。それは自分で消してください |
