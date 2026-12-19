# プラグインの動き方

このページでは、あなたのコードがどこで動き、どれだけ時間をかけてよく、いつ止められるのかを説明します。時間のかかる処理、タイマー、バックグラウンド処理、`startup` や `shutdown` のハンドラーを書く前に読んでください。[エントリー](./entries)は、ユーザー、Agent、ほかのプラグインが呼び出せるメソッドです。[チャットツール](./tool-calling)は、キャラクターが会話の途中で自分から呼び出すものです。

## 要点 {#the-short-version}

```python
import asyncio
from pathlib import Path

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


def count_lines(path: Path) -> int:
    with path.open("rb") as file:
        return sum(1 for _ in file)


@neko_plugin
class DiaryPlugin(NekoPluginBase):
    @plugin_entry(
        id="count_lines",
        description="保存してある日記の行数を数える。",
        timeout=60.0,
        llm_result_fields=["summary"],
    )
    async def count_diary_lines(self, **_):
        path = self.data_path("diary.txt")
        if not path.is_file():
            return Err(SdkError("日記はまだありません。"))
        lines = await asyncio.to_thread(count_lines, path)
        return Ok({"summary": f"日記は {lines} 行あります。"})
```

- 時間のかかる普通の関数は `asyncio.to_thread` を通します。`async def` の中で直接呼ばないでください。
- 数秒より長くかかるかもしれないエントリーには、必ず `timeout=` を付けます。
- HTTP クライアントやセッションは、それを使う呼び出しの中で作ります。
- `os.environ` や作業ディレクトリなど、プロセス全体に関わるものは変更しません。
- データは変わったときに保存します。メモリ上のものは、プラグインが止まるとすべて消えます。

## プラグインが動く場所 {#where-your-plugin-runs}

プラグインは N.E.K.O 本体の外で動きます。動かし方は二通りあり、どちらにするかは N.E.K.O が決めます。コードはどちらでも動くように書いてください。

| | 専用プロセス | 共有ワーカー |
|---|---|---|
| どんなものか | あなたのプラグインだけの Python プロセス | 複数のプラグインが共有する一つの Python プロセス。イベントループも共有 |
| 対象 | プラグイン工房のプロジェクト、インポートしたプラグインパッケージ、下のリストに当てはまるすべてのプラグイン | マーケットからインストールしたプラグインと、ソース版の `plugin/plugins` にあるすべてのプラグイン |

つまり、プラグイン工房で開発している間は専用プロセスで動き、同じプラグインでもマーケットから入れるとたいてい共有ワーカーで動きます。公開前に共有ワーカーで試すには、[ソース版の N.E.K.O](./quick-start) の `plugin/plugins` に置いて起動してください。それぞれのプラグインがどこで動いているかは、**プラグイン > ランタイム**で確認できます。

次のどれかに当てはまるプラグインは、必ず専用プロセスになります。

- `isolation = "dedicated"` を設定している。
- `vendor/` フォルダーか `uv.lock` がある。
- ネイティブファイル（`.pyd`、`.so`、`.dll`、`.dylib`）を含むか、`ctypes`、`cffi`、`cython` をインポートしている。
- [ローカル HTTP サービス](./static-ui#local-http-service)を持っている。
- `os.environ`、`sys.path`、`sys.modules`、`sys.stdout`、作業ディレクトリ、シグナルハンドラーなど、プロセス全体の状態を変更している。読むだけなら問題ありません。
- `exec`、`eval`、`compile`（`re.compile` は除く）、`__import__` を使っている。または、文字列で直接書かれていない名前を `importlib.import_module` に渡している。
- `asyncio.create_subprocess_exec` か `asyncio.create_subprocess_shell`、またはイベントループの同じ働きのメソッドを使っている。`from asyncio import *` と書いた場合も当てはまります。
- ソースコードを検査できない。構文エラーがある、Python ファイルが 200 個を超える、1 MiB を超えるファイルがある、のいずれかの場合です。

構文エラーを除けば、どれも間違いではありません。メモリを多めに使うだけです。ファイルやコードが原因でこうなるときは、`neko-plugin check` が[教えてくれます](./cli-reference#advisory-and-runtime-hints)。ユーザーも、**プラグイン > ランタイム**で好きなプラグインを専用プロセスに切り替えられます。

自分から専用プロセスを希望するには、`plugin.toml` の `[plugin]` に一行足します。

```toml
[plugin]
# id、name、version、entry など
isolation = "dedicated"
```

何分も計算し続けるプラグイン、ほかのプログラムを起動するプラグイン、プロセス全体の状態を変えるライブラリを使うプラグインで使ってください。既定値は `auto` です。`shared` と書いてもエラーにはなりませんが、`auto` と同じ動きになります。

## イベントループとブロッキング呼び出し {#event-loops-and-blocking-calls}

`async` のコードを動かすのがイベントループです。一度に一つずつ実行し、`await` のところでだけ別の処理に切り替わります。どのループで動くかは、プラグインが動く場所によって変わります。

| コード | 専用プロセス | 共有ワーカー |
|---|---|---|
| インポートと `__init__` | ループはまだ動いていません | 共有ループの上で動き、その間ループをふさぎます。ここで `asyncio.run()` を呼ぶとエラーになります |
| `startup`、`unfreeze`、`shutdown` | それぞれに新しいループ。ハンドラーが戻ると閉じます | 共有ループ |
| エントリー、チャットツール、カスタムイベント、パネルのデータ、`config_change`、`can_freeze`、`freeze` | プラグインが止まるまで続く一つのループ | 共有ループ |
| `@timer_interval` | タイマーごとにスレッドが一つ。実行のたびに新しいループ | 共有ループ上のタスク |

以下のルールは、どちらの場合にも当てはまります。

### ループをふさがない {#do-not-block-the-loop}

`async def` の中でブロッキング呼び出しをすると、そのループの上にあるものがすべて止まります。ほかのエントリーも、パネルも、プラグインを止める要求さえも止まります。どのタイムアウトでも打ち切れません。

共有ワーカーでは、ほかのプラグインまで止まります。およそ 1 秒のブロックが一回、または 0.2 秒ほどのブロックが 1 分以内に三回あると、N.E.K.O が対処します。あなたのプラグインを専用プロセスで起動し直し、バージョンが変わるまでそのままにします。

よくあるブロッキング呼び出しは、`time.sleep`、`requests`、`urllib`、`subprocess.run`、`sqlite3`、大きなファイルの読み書き、長い計算です。

| これの代わりに | こう書く |
|---|---|
| `time.sleep(1)` | `await asyncio.sleep(1)` |
| `requests.get(url)` | `httpx.AsyncClient` のような非同期クライアント |
| `subprocess.run(command)` | `await asyncio.to_thread(subprocess.run, command, timeout=30)` |
| そのほかの遅い関数 | `await asyncio.to_thread(function, argument)` |

- `asyncio.to_thread` に渡した関数は、途中でキャンセルできません。タイムアウトのあとも、自分で戻るまで動き続けます。関数そのものにも制限時間を付けてください。プラグインを止めるときにまだ動いていると、`shutdown` ハンドラーが実行されないことがあります。
- プログラムを起動するときは、なるべく `asyncio.to_thread(subprocess.run, ...)` を使ってください。`asyncio.create_subprocess_exec` と `asyncio.create_subprocess_shell` は Windows の共有ワーカーで `NotImplementedError` になるため、これらを使うプラグインは専用プロセスで動きます。N.E.K.O が調べるのは自分で書いたコードだけです。ライブラリが使っている場合は、`isolation = "dedicated"` を設定してください。

次の二つのログは、ループがふさがっているしるしです。

- `Plugin event-loop stall`：そこに名前が出ているエントリーの実行中に、ループが 5 秒を超えてふさがりました。原因は別のエントリーかもしれません。
- `Sync call '...' invoked inside handler`：SDK メソッドのブロッキング版を呼んでいます。非同期版を `await` してください。

### 非同期オブジェクトを使い回さない {#do-not-keep-async-objects-for-later}

HTTP セッション、`asyncio.Queue`、`asyncio.Event`、`asyncio.Lock` は、最初に使ったループに結び付きます。専用プロセスでは、`startup` のループは `startup` が戻った時点で閉じます。そのあとで使おうとすると、`Event loop is closed` か、ループが違うというエラーになります。必要とする呼び出しの中で開いてください。

```python
async with httpx.AsyncClient(timeout=20.0) as client:
    response = await client.get(url)
```

`httpx` は外部のパッケージです。ほかのパッケージと同じように[宣言してください](./project-python-packages)。

### 共有するデータを守る {#protect-data-you-share}

エントリーは同時に動きます。`await` のたびに、別の呼び出しが割り込む可能性があります。自分のタイマーやスレッドは、いつ動いてもおかしくありません。

- タイマーやスレッドも触るデータには `threading.Lock` を使います。ロックするのはほんの一瞬だけにし、ロックしたまま `await` をまたがないでください。
- `asyncio.Lock` で守れるのは、エントリー同士だけです。

### バックグラウンド処理 {#background-work}

| やりたいこと | 使うもの |
|---|---|
| 数分おきに何かをする | [`@timer_interval`](./decorators#timer-interval) |
| 呼び出しをきっかけに長い処理を一つ走らせる | エントリーの中で `asyncio.create_task` を呼び、すぐに戻ります |
| つなぎっぱなしの接続 | 自前のスレッド。`startup` で始め、`shutdown` で終わらせます |

長く続ける処理のために、`startup` の中で `asyncio.create_task` を呼ばないでください。専用プロセスでは、`startup` が戻るとそのタスクはキャンセルされます。

長い処理の例です。`self._jobs` は `__init__` で作った `set()` で、タスクが途中で消えないように保持します。

```python
@plugin_entry(
    id="render",
    description="週次レポートを作る。できあがったらキャラクターが知らせる。",
    llm_result_fields=["summary"],
)
async def render(self, _ctx: dict | None = None, **_):
    character = (_ctx or {}).get("lanlan_name")
    task = asyncio.create_task(self._render(character))
    self._jobs.add(task)
    task.add_done_callback(self._jobs.discard)
    return Ok({"summary": "作り始めました。数分かかります。"})
```

`_render` は、[`push_message`](./push-message) に `target_lanlan=character` を付けて結果を知らせます。このタスクを待っている人はいないので、エラーは `_render` の中で捕まえてログに残してください。プラグインが止まると、タスクはキャンセルされます。[アイドル時にスリープする](#start-on-demand)プラグインなら、`self._jobs` が空でない間は断る `can_freeze` ハンドラーを足してください。

つなぎっぱなしの接続の例です。

```python
import asyncio
import threading

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class FeedPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._headline = ""

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        self._thread = threading.Thread(target=self._run, name="feed", daemon=True)
        self._thread.start()

    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 1.0)

    def _run(self):
        try:
            asyncio.run(self._listen())
        except Exception:
            self.logger.exception("フィードの接続が終了しました")

    async def _listen(self):
        # 接続はここで、実際に使うループの上で開く
        while not self._stop.is_set():
            with self._lock:
                self._headline = "まだニュースはありません。"
            await asyncio.sleep(0.5)

    @plugin_entry(
        id="latest",
        description="最新の見出しを伝える。",
        llm_result_fields=["headline"],
    )
    async def latest(self, **_):
        with self._lock:
            return Ok({"headline": self._headline})
```

- `shutdown` がイベントをセットしてから 1 秒以内に、スレッドが終わるようにしてください。共有ワーカーでまだスレッドが残っていると、N.E.K.O はそのワーカーを再起動し、あなたのプラグインを専用プロセスに移します。
- スレッドの中では、自分のループの上で SDK の呼び出しを `await` できます。`push_message` は普通の関数呼び出しなので、どのスレッドからでも使えます。
- タイマーやスレッドには `_ctx` がありません。正しいキャラクターに届けるには、先にエントリーの中で `_ctx.get("lanlan_name")` を保存しておきます。

## タイムアウト {#timeouts}

| 対象 | 上限 | 変え方 |
|---|---|---|
| 起動：インポート、`__init__`、`startup`、`unfreeze` の合計 | 10 秒 | `[plugin_runtime]` の `timeout`。最大 300 |
| `timeout=` のないエントリーを、ユーザーか Agent が呼んだとき | 300 秒 | `@plugin_entry(timeout=...)` |
| ほかのプラグインから呼ばれたエントリー | 呼び出し側の `timeout=`。既定は 10 秒、最大 60 秒。エントリー自身の `timeout=` の方が短ければ、そちらが効きます | `call_entry(..., timeout=...)` |
| チャットツール | 30 秒 | [`@llm_tool(timeout=...)`](./tool-calling#limits)。最大 300 |
| パネルのデータ、`@ui.context` | 約 4 秒 | - |
| タイマーの一回の実行 | なし | 自分のコードで制限を付けます |
| `can_freeze` | 5 秒 | - |
| `freeze` と状態の保存 | 約 1.5 秒 | - |
| 停止：実行中の呼び出しを終わらせ、`shutdown` を実行するまで | 約 1.5 秒 | - |

`@plugin_entry(timeout=0)` にすると、ユーザーと Agent からの呼び出しには上限がなくなります。応答しなくなった呼び出しを終わらせられるのは、ユーザーだけです。ほかのプラグインからの呼び出しには、呼び出し側の上限がそのまま効きます。Hosted UI のパネルと[チャットカード](./chat-cards#work-that-takes-minutes)にも[独自の上限](./hosted-ui#time-limits)があります。

上限に達すると、メソッドはそのとき待っている `await` の位置でキャンセルされ、呼び出し側にはエラーが返ります。ユーザーがタスクをキャンセルしたときも同じです。

- 後始末は `finally` で行います。
- `asyncio.CancelledError` は握りつぶさず、そのまま通してください。捕まえて値を返すと、呼び出しは成功したことになります。
- エントリーから N.E.K.O やほかのプラグインを呼び出すとき、その呼び出しがエントリー自身より長く続くことはありません。

待つのは呼び出した側だけです。コードが[ループをふさがない](#do-not-block-the-loop)かぎり、プラグインへのほかの呼び出しは同時に動きます。

何分もかかる処理は、[バックグラウンド処理](#background-work)として始めて、すぐに戻ってください。

## 起動、停止、クラッシュ {#starting-stopping-and-crashes}

### 起動 {#start}

1. モジュールがインポートされます。
2. `__init__` が実行されます。
3. 保存されていた [`__freezable__` の属性](./storage#state-kept-across-a-freeze)が復元されます。
4. `startup` が実行されます。手順 3 で復元したものがあるときは、続けて `unfreeze` も実行されます。
5. タイマーが初めて動き、エントリーを呼び出せるようになります。

モジュールのトップレベルと `__init__` は軽くしておいてください。N.E.K.O は、エントリーを読み取るためだけに、別のプロセスでモジュールをインポートすることがあります。モジュールのトップレベルで接続を開いたり、スレッドを始めたり、ファイルを書いたりしないでください。

| 起きたこと | 結果 |
|---|---|
| インポートか `__init__` で例外が出た | プラグインは起動しません |
| `startup` で例外が出た | `startup_failure` の設定による（下を参照） |
| 制限時間を過ぎた | プラグインは停止します：`startup timed out after 10.0s` |

`[plugin_runtime]` の `startup_failure` には三つの値があります。

- `warn`（既定）：`startup` が準備するはずだったものがないまま動きます。不完全な起動という印が付きます。
- `ignore`：同じですが、印は付きません。
- `fail`：プラグインは止まります。`shutdown` は実行されません。

`startup` から `Err(...)` を返しても、何も変わりません。失敗を知らせるには例外を送出してください。

### 停止 {#stop}

1. 実行中の呼び出しとバックグラウンドのタスクがキャンセルされます。タイマーは次の実行を始めません。
2. `shutdown` が実行されます。
3. プロセスが終わるか、共有ワーカーからプラグインが外されます。

ここまで全部で約 1.5 秒です。それを過ぎると強制的に終了します。クラッシュしたときは、たいてい `shutdown` がまったく実行されません。大事なデータの保存を `shutdown` に任せないでください。

**リロード**は、いったん停止してから新しいコードで起動することです。プラグイン工房のプロジェクトでは、N.E.K.O がまず `plugin.toml` と Python の構文を確認します。そこで失敗すれば、古いバージョンが動き続けます。インポートの失敗など、それ以外のエラーのときは、プラグインは止まったままになります。

### 残るもの {#what-is-kept}

| | リロード、停止、クラッシュのあと | [スリープ](#start-on-demand)のあと |
|---|---|---|
| `self` の属性、モジュール変数、キャッシュ | 消えます | 消えます |
| [`__freezable__`](./storage#state-kept-across-a-freeze) に名前を書いた属性 | 最後に保存した時点の値。`backend = "file"` と `persist_mode` が必要 | 残ります。`backend = "file"` が必要 |
| `self.store`、`self.db`、`self.data_path()` のファイル | 残ります | 残ります |

保存された `__freezable__` の状態は、復元した時点で削除されます。次に保存する前に止まると失われるので、[キーバリューストア](./storage#key-value-store)の代わりにはなりません。

### クラッシュ {#crash}

エントリーやタイマーで例外が出ても、それはクラッシュではありません。その呼び出しが失敗するか、エラーがログに残るだけで、プラグインは動き続けます。

クラッシュとは、`sys.exit()` やネイティブコードのエラーなどでプロセスが終わることです。`sys.exit()` と `os._exit()` は絶対に呼ばないでください。

- 専用プロセスでは、クラッシュしたプラグインはユーザーが起動するまで止まったままです。[オンデマンドで起動する](#start-on-demand)プラグインは、次の呼び出しでまた起動します。
- 共有ワーカーでは、一つのクラッシュでそこにいるプラグインがすべて落ちます。N.E.K.O が全部を起動し直します。ワーカーに一つだけで動いていたプラグインと、原因と疑われたのが二回目のプラグインは、専用プロセスに移ります。

## オンデマンド起動 {#start-on-demand}

呼び出しに答えるだけのプラグインは、ずっと動いている必要がありません。メモリを使わずに待機し、最初の呼び出しで起動し、しばらくしたらまたスリープできます。[`config.example.toml`](./plugin-toml#plugin-runtime) で設定します。

```toml
[plugin_runtime]
auto_start = true
activation = "on_demand"
idle_freeze_seconds = 300
```

| キー | 既定値 | 意味 |
|---|---|---|
| `activation` | `"always"` | `"on_demand"` にすると、N.E.K.O と一緒には起動しません。状態は「**待機（オンデマンド）**」と表示され、最初の呼び出しで起動します |
| `idle_freeze_seconds` | なし | 呼び出しがないままこの秒数が過ぎると、プラグインをスリープさせます。10 から 86400 まで。設定しなければ、一度起動したら動き続けます |

`config.example.toml` がコピーされるのは一度だけです。あとから足したキーは、ユーザーの環境にも自分の環境にも届きません。[値はどこから来るか](./storage#where-a-value-comes-from)を参照してください。

`activation` は、ユーザーが**プラグイン > ランタイム**で上書きできます。

次の条件をすべて満たす必要があります。一つでも欠けると、どちらのキーも何の知らせもなく無視され、普通のプラグインと同じように起動して動き続けます。

- `auto_start = true` で、ユーザーが N.E.K.O と一緒に起動することを許可している。
- 種類が `plugin` である。アダプターやプラグイン工房のプロジェクトは対象外。
- [TSX のパネルやガイド](./hosted-ui)も、[ローカル HTTP サービス](./static-ui#local-http-service)もない。
- チャットツール（`@llm_tool`、`register_llm_tool`）もカスタムイベントもなく、[`ctx.reply_tail`](./reply-tail) も使っていない。
- 実行時に作るのではないエントリーが少なくとも一つあり、すべてのエントリーが `properties` を含むスキーマを公開している。スキーマは N.E.K.O が作ってくれます。`input_schema` を自分で書くなら、`properties` を入れてください。
- Python ファイルが 200 個以下で、すべて構文解析できる。

待機中は、プラグインのものは何も動きません。タイマーも、バスの購読も、バックグラウンドのタスクも止まっています。N.E.K.O を起動した直後も、最初の呼び出しまでは同じです。

- **再開するとき**：エントリーが呼ばれたとき、[そのエントリーを必要とする](./plugin-toml#plugin-dependency)ほかのプラグインが起動したとき、ユーザーが起動したとき、プラグインが自分で頼んでおいた時刻になったとき。
- **再開しないとき**：[チャットカード](./chat-cards)のボタンを押しても再開しません。ユーザーが止めたプラグインは、呼び出しがあっても起動しません。
- **更新のあと**：チャットツールやパネルのように、待機したままでは使えないものが新しいバージョンで増えると、N.E.K.O がおよそ 10 秒以内に自動で起動します。
- **アイドルとみなすとき**：実行中の呼び出しがなく、新しい呼び出しも来ない間です。タイマー、プッシュ、バックグラウンド処理は呼び出しに数えないので、プラグインを起こしておくことはできません。そうした処理があるなら、[`can_freeze`](./decorators#sleep-and-wake-up) ハンドラーを足してください。スリープを断ったり、決まった時刻に起こすよう頼んだりできます。

再開は一からの起動なので、最初の呼び出しは時間がかかります。スリープに入るときは、`can_freeze`（二回）、`freeze`、状態の保存、`shutdown` の順に動きます。再開するときは、`startup`、`unfreeze` の順です。

## 開発中のホットリロード {#hot-reload-while-developing}

ソース版では、保存するたびに N.E.K.O がプラグインをリロードするようにできます。

::: code-group

```powershell [Windows]
$env:NEKO_PLUGIN_HOT_RELOAD = "true"; uv run python launcher.py
```

```bash [macOS / Linux]
NEKO_PLUGIN_HOT_RELOAD=true uv run python launcher.py
```

:::

- 監視するのは `*.py` と `plugin.toml` です。`vendor/` の中は見ません。ほかのファイルを変えてもリロードは起きません。
- 最後の変更から 1.5 秒後にリロードします。この時間は `NEKO_PLUGIN_HOT_RELOAD_DEBOUNCE` で変えられます。
- リロードするのは動いているプラグインだけです。止めたプラグインは止まったままです。
- マニフェストか構文が壊れているときは、古いバージョンが動き続け、ログに警告が出ます。
- 新しいバージョンが起動に失敗すると、プラグインは止まります。次に保存したときにもう一度試します。
- **開発中**をオンにしたプラグイン工房のプロジェクトは監視しません。自分でリロードしてください。使い魔（N.E.K.O のタスクエージェント）がそのプロジェクトで作業しているなら、使い魔もリロードできます。

リロードは完全な再起動です。[残るもの](#what-is-kept)を参照してください。
