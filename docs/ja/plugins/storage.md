# 設定・データ・ファイル

ユーザーが変えた設定、プラグインが覚えておくこと、プラグインが書き出すファイルを、それぞれどこに置くかを説明します。何かを保存する前に読んでください。プラグインのコードフォルダーは、更新のたびに丸ごと入れ替わります。

再起動しても一つの値を覚えているプラグインは、次のように書けます。

```toml
# plugin.toml
[plugin.store]
enabled = true
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, unwrap


@neko_plugin
class FavoriteCityPlugin(NekoPluginBase):
    @plugin_entry(id="remember_city", description="ユーザーの好きな街を覚えます。")
    async def remember_city(self, city: str, **_):
        unwrap(await self.store.set("favorite_city", city))
        return Ok({"saved": True})

    @plugin_entry(
        id="favorite_city",
        description="ユーザーの好きな街を答えます。",
        llm_result_fields=["city"],
    )
    async def favorite_city(self, **_):
        city = unwrap(await self.store.get("favorite_city", default="まだ決まっていません"))
        return Ok({"city": city})
```

`unwrap()` は結果から値を取り出します。失敗していれば、そのエラーを送出します。`llm_result_fields` には、AI に読ませてよい項目を書きます。詳しくは [AI に見せる内容を選ぶ](./entries#controlling-what-the-ai-sees)を参照してください。

## どれを使うか {#which-one-to-use}

| 残したいもの | 使うもの | 有効にする方法 |
| --- | --- | --- |
| ユーザーが決める値 | [`self.config`](#settings) | `config.example.toml` に自分のテーブルを書く |
| プラグイン自身が書き換える少数の値 | [`self.store`](#key-value-store) | `[plugin.store]` |
| 検索や並べ替えをする大量のレコード | [`self.db`](#sqlite-database) | `[plugin.database]` |
| 自分のファイル | [`self.data_path()`](#files) | 不要 |
| 作り直せるファイル | [`self.cache_path()`](#files) | 不要 |
| ほかのプラグインに読ませるファイル | [`self.shared_path()`](#shared-files) | 不要。読む側が `[plugin.shared]` を宣言します |
| メモリ節約のためにプラグインが止められても残したい、少数の属性 | [`__freezable__`](#state-kept-across-a-freeze) | `[plugin_state]` |

この中で[権限](./permissions)が必要なのは一つだけです。ほかのプラグインの共有ファイルを読むときに `system.fs:read` が要ります。

## 設定 {#settings}

設定とは、ユーザーが変えてよい値のことです。自分で名前を付けたテーブルに入れます。`plugin`、`plugin_runtime`、`plugin_state`、`adapter`、`permissions` という名前は使えません。既定値は、`plugin.toml` と同じ場所に置く `config.example.toml` に書きます。

```toml
# config.example.toml
[plugin_runtime]
enabled = true
auto_start = false

[notes]
max_per_page = 20
auto_classify = true
```

値はパスを指定して読みます。

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class NotesPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.max_per_page = 20

    @lifecycle(id="startup")
    async def startup(self, **_):
        await self._load_settings()

    @lifecycle(id="config_change")
    async def on_config_change(self, **_):
        await self._load_settings()

    async def _load_settings(self):
        self.max_per_page = await self.config.get_int("notes.max_per_page", default=20)

    @plugin_entry(
        id="page_size",
        description="1 ページに入るノートの数を答えます。",
        llm_result_fields=["max_per_page"],
    )
    async def page_size(self, **_):
        return Ok({"max_per_page": self.max_per_page})
```

ユーザーは、プラグインのページの**設定**で値を変えます。**保存**を押しただけでは、動いているプラグインの値は古いままです。新しい値は、次のどちらかで届きます。

- **保存してリロード**、または**今すぐリロード**を押すと、プラグインが再起動します。
- **ホットアップデート**を押すと、動いているプラグインに新しい値が渡り、[`config_change`](./decorators#when-settings-change) ハンドラーが呼ばれます。ハンドラーがなければ、ページはやはりリロードを求めます。

### 値はどこから来るか {#where-a-value-comes-from}

設定は三つの層を重ねたものです。あとのものほど優先されます。

1. `plugin.toml`
2. ユーザー用のコピー。プラグインの[データフォルダー](#files)にある `config/plugin.toml` です
3. 使用中のプロファイル。変えた値だけを書いた別のファイルです。プラグインのページで**保存**を押すと、ここに書き込まれます

ユーザー用のコピーは、最初の起動の前に一度だけ `config.example.toml` から作られます。このファイルがなければ `plugin.toml` から作られます。その後、N.E.K.O がこのコピーを上書きすることはありません。そのため、次の点に気をつけてください。

- `config.example.toml` に新しい既定値を足しても、すでにプラグインを入れている人には届きません。コードでも必ず `default` を渡してください。
- 開発中に `config.example.toml` を直しても、何も変わらないように見えます。プラグインの[データフォルダー](#files)にある `config` フォルダーを消して、プラグインをリロードしてください。プラグインのページで保存した内容も一緒に消えます。
- `[plugin]` と `[permissions]` は、常に `plugin.toml` から読まれます。`self.config` が返す内容に `[permissions]` は含まれません。

### `self.config` のメソッド {#methods-of-self-config}

すべて `async` です。`Result` ではなく、値をそのまま返します。失敗すると `SdkError` を送出します。どれも `timeout=` を受け取ります（既定は 5 秒、プロファイルを変更するものは 10 秒）。

| 呼び出し | 働き |
| --- | --- |
| `get(path, default=None)` | `"notes.max_per_page"` のようにドットで区切ったパスの値。パスがなければ既定値 |
| `get_bool`、`get_int`、`get_str`（引数は同じ） | 上と同じ。値の型が違えば例外を送出します。`get_int` は `1.5` を受け付けません |
| `require(path)` | 値。パスがなければ例外を送出します |
| `dump()` | すべての設定を dict で返します |
| `update({"notes": {"max_per_page": 50}})` | 変更をユーザー用のコピーにマージします |
| `set("notes.max_per_page", 50)` | 値を一つ書き込みます。dict を渡すとテーブル全体を置き換えます |
| `base_dump()`、`base_get(path, default=None)` | プロファイルを重ねる前の、ユーザー用のコピー |
| `profile_list()`、`profile_active()`、`profile_get(name)`、`profile_effective(name)`、`profile_state()` | プロファイルを読みます |
| `profile_create(name, initial=None, make_active=False)`、`profile_update(name, patch)`、`profile_delete(name)`、`profile_activate(name)`、`profile_ensure_active(name, initial=None)` | プロファイルを変更します |

`update()` と `set()` は `config_change` を呼びません。また、プロファイルのほうが優先されます。ユーザーがプラグインのページで同じ設定を保存していると、書き込んだ値は効きません。プラグイン自身が書き換える値は[キーバリューストア](#key-value-store)に入れてください。

値は TOML ファイルに書き込まれます。TOML には空の値がないので、`None` を渡すとエラーになります。

設定はパスワードや API キーも含めて、平文で保存されます。

`PluginSettings` と `SettingsField` は、自分のコードで使うための Pydantic の基底クラスにすぎません。N.E.K.O が値を入れることも、そこからフォームを作ることもありません。

## 設定フォーム {#settings-form}

**設定**には、どのプラグインでもフォームが表示されます。何も用意しなければ、キーの名前がそのまま並び、入力欄の種類は今の値から推測されます。`plugin.toml` と同じ場所に `config.schema.json` を置くと、項目に名前、説明、範囲、翻訳を付けられます。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
    "notes": {
      "type": "object",
      "title": "ノート",
      "properties": {
        "max_per_page": {
          "type": "integer",
          "title": "1 ページのノート数",
          "x-title-i18n": { "en": "Notes per page", "ja": "1 ページのノート数" },
          "description": "1 ページに表示するノートの数です。",
          "minimum": 1,
          "maximum": 100,
          "default": 20
        },
        "sort_order": {
          "type": "string",
          "title": "並び順",
          "enum": ["newest", "oldest"]
        },
        "api_key": {
          "type": "string",
          "title": "API キー",
          "writeOnly": true
        }
      }
    }
  }
}
```

| キーワード | フォームでの働き |
| --- | --- |
| `type` | `string`、`number`、`integer`、`boolean`、`object`、`array` のどれか一つ。入力欄の種類が決まります |
| `title`、`description` | 項目名と説明。元のキーも項目名の横に表示されます |
| `x-title-i18n`、`x-description-i18n` | 言語ごとの項目名と説明。探す順番は、ユーザーの言語、その基本言語、`en-US`、`en`、この中に書いた最初のテキスト、最後に `title` または `description` です |
| `properties` | オブジェクトの中の項目。まだ値がない項目も表示され、ユーザーが編集したときだけ書き込まれます |
| `additionalProperties` | 名前を前もって決められないキーの、値のスキーマ |
| `items` | 配列のすべての要素に使う、一つのスキーマ |
| `enum` | 選択肢のリスト。文字列、数値、真偽値を、一つ以上書きます |
| `minimum`、`maximum` | 数値の範囲 |
| `maxLength` | テキストの長さの上限 |
| `readOnly` | その項目と、その中の項目をユーザーが編集できなくなります |
| `writeOnly` | `type: "string"` のときだけ使えます。パスワード用の入力欄になります。隠れるのは画面の上だけで、ファイルには平文で残ります |
| `default` | ユーザーが項目や配列の要素を追加したときの、最初の値。設定の既定値ではありません |

フォームは表示のためのもので、コードが読む値を検査してはくれません。`required`、`pattern`、`$ref`、`oneOf` などは効きませんし、ユーザーはファイルを直接編集することもできます。値はコードの中で確かめてください。

ファイルは UTF-8 の JSON で、いちばん上の階層に `"type": "object"` が必要です。大きさは 256 KiB、深さは 32 階層までです。壊れているときは、警告と、スキーマなしのフォームが表示されます。パッケージに [`include` リスト](./cli-reference#what-goes-into-a-package)があるなら、このファイルも書き足してください。

## キーバリューストア {#key-value-store}

```toml
[plugin.store]
enabled = true
```

```python
unwrap(await self.store.set("last_run", {"at": "2026-01-31", "count": 3}))
last_run = unwrap(await self.store.get("last_run", default={}))
```

メソッドはすべて `async` で、[`Result`](./sdk-reference#which-calls-raise) を返します。

| メソッド | `Ok` の値 |
| --- | --- |
| `get(key, default=None)` | 値、または既定値 |
| `set(key, value)` | `None` |
| `delete(key)` | キーがあれば `True` |
| `exists(key)` | `True` または `False` |
| `keys(prefix="")` | 並べ替え済みのキーのリスト。`prefix` は `a` から `z` の大文字と小文字を区別しません |
| `count()` | キーの数 |
| `dump()` | すべての値を入れた dict |
| `clear()` | 削除したキーの数 |

- キーは空でない文字列です。
- 値に使えるのは JSON で表せるものです。`None`、`str`、`int`、`float`、`bool`、`list`、それにキーが文字列の `dict` です。`tuple`、`set`、`datetime` を渡すと `Err` が返ります。
- **`[plugin.store]` がないと、何も保存されず、エラーも出ません**。`set()` はそのまま `Ok` を返し、`get()` は既定値を返します。値が消えるときは、まずここを確かめてください。

## SQLite データベース {#sqlite-database}

```toml
[plugin.database]
enabled = true
name = "plugin.db"   # 省略できます。フォルダーを含めるとプラグインは起動しません
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry, unwrap


@neko_plugin
class NotebookPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        async with unwrap(await self.db.session()) as session:
            await session.execute(
                "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, title TEXT NOT NULL)"
            )
            await session.commit()

    @plugin_entry(id="add_note", description="指定されたタイトルでノートを保存します。")
    async def add_note(self, title: str, **_):
        async with unwrap(await self.db.session()) as session:
            await session.execute("INSERT INTO notes (title) VALUES (?)", (title,))
            await session.commit()
        return Ok({"saved": True})

    @plugin_entry(
        id="find_notes",
        description="保存したノートを、タイトルに含まれる言葉で探します。",
        llm_result_fields=["titles"],
    )
    async def find_notes(self, word: str, **_):
        async with unwrap(await self.db.session()) as session:
            cursor = await session.execute(
                "SELECT title FROM notes WHERE title LIKE ? ORDER BY id DESC LIMIT 20",
                (f"%{word}%",),
            )
            rows = cursor.fetchall()
        return Ok({"titles": "; ".join(row["title"] for row in rows) or "ノートは見つかりませんでした。"})
```

- `session()` は `Result` を返します。データベースが有効になっていなければ `Err` です。
- `execute()` は SQL 文を一つ実行し、普通の `sqlite3` カーソルを返します。`commit()` と `rollback()` も `async` です。SQL が失敗すると、どれも `sqlite3.Error` を送出します。
- **`commit()` を忘れずに呼んでください**。`async with` ブロックを抜けると接続が閉じ、コミットしていない変更は失われます。
- 値は必ずパラメーター（`?`）で渡してください。文字列として SQL に埋め込んではいけません。
- `self.db.kv` には、`dump()` を除いて[キーバリューストア](#key-value-store)と同じメソッドがあり、値はこのデータベースファイルに入ります。ストアと同じく、データベースが有効になっていなければ、何も保存されず、エラーも出ません。

## ファイル {#files}

| 呼び出し・属性 | フォルダー | 用途 |
| --- | --- | --- |
| `self.data_path("a", "b.json")` | `<データルート>/plugins/<プラグイン ID>/data/` | なくしては困るファイル |
| `self.cache_path("preview.png")` | `<データルート>/plugins/<プラグイン ID>/cache/` | 作り直せるファイル |
| `self.plugin_dir` | プラグインのコードフォルダー | 同梱したファイルを読むため。ここには絶対に書き込まないでください |
| `self.storage_dir` | `<データルート>/plugins/<プラグイン ID>/` | `config/`、`data/`、`cache/` が入っているフォルダー |
| `self.runtime_config_path` | そのフォルダーの `config/plugin.toml` | 設定のユーザー用コピー |

これらのメソッドはパスを組み立てるだけです。フォルダーは自分で作ってください。ファイルの読み書きはイベントループを止めてしまうので、スレッドで行います。

```python
import asyncio
import json


async def save_report(self, report: dict) -> None:
    path = self.data_path("reports", "latest.json")

    def write() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    await asyncio.to_thread(write)
```

`data_path()` と `cache_path()` は、名前に `..` が入っていても止めません。ユーザーやモデルから受け取ったテキストを、確かめずにファイル名として渡さないでください。

置くのは普通のファイルとフォルダーだけにして、リンクは置かないでください。シンボリックリンクやジャンクション（仮想環境や `node_modules` に含まれています）があると、ユーザーがデータフォルダーを移動できなくなります。

ユーザーが移動していなければ、データルートは次の場所です。

| システム | フォルダー |
| --- | --- |
| Windows | `%LOCALAPPDATA%\N.E.K.O` |
| macOS | `~/Library/Application Support/N.E.K.O` |
| Linux | `~/.local/share/N.E.K.O` |

設定、データ、キャッシュは、プラグインを更新しても、古いバージョンに戻しても、アンインストールしても残ります。これらはプラグインの `id` にひも付いています。`id` を変えると、空の状態から始まります。

## 共有ファイル {#shared-files}

どのプラグインも、ほかのプラグインに読ませるファイルを公開できます。ファイルの持ち主は、次のように書き込みます。

```python
cities = self.shared_path("cities.json")
cities.parent.mkdir(parents=True, exist_ok=True)
cities.write_text('["Kyoto"]', encoding="utf-8")
```

読む側のプラグインは、自分の `plugin.toml` に持ち主の ID を書きます。

```toml
[plugin.shared]
reads = ["weather"]
```

```python
cities = self.shared_path_of("weather", "cities.json")
```

フォルダーは `<データルート>/plugin_shared/<プラグイン ID>/` です。ID に含まれる文字によっては、フォルダー名が ID と同じになりません。パスは必ずこの二つのメソッドで取得してください。

どちらのメソッドも、失敗すると `SdkError` を送出します。理由は `code` でわかります。

| `code` | 意味 |
| --- | --- |
| `shared_not_declared` | `[plugin.shared] reads` に相手のプラグインの ID がありません |
| `shared_bad_path` | `..` などで、パスが共有フォルダーの外に出ています |

- これは取り決めであって、ファイルを保護するしくみではありません。どのプラグインも、これらのファイルを読んだり書き換えたりできます。秘密の情報は絶対に置かず、ほかのプラグインのファイルは読み取り専用として扱ってください。
- 書き込んだプラグインをアンインストールしても、ファイルは残ります。
- ファイルがまだないこともあります。読む前に確かめてください。
- 自分のフォルダーと同じく、シンボリックリンクやジャンクションは置かないでください。

## スリープをまたいで残す状態 {#state-kept-across-a-freeze}

[オンデマンドで起動する](./runtime-model#start-on-demand)プラグインは、誰も使っていない間は止められることがあります。これをスリープと呼びます（コードや設定での名前は freeze です）。メモリ上のものはすべて失われますが、`__freezable__` に並べた属性だけは残ります。

```toml
# plugin.toml
[plugin_state]
backend = "file"
persist_mode = "auto"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class CounterPlugin(NekoPluginBase):
    __freezable__ = ["count"]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.count = 0

    @plugin_entry(
        id="count_up",
        description="数を一つ増やして、今の数を答えます。",
        llm_result_fields=["count"],
    )
    async def count_up(self, **_):
        self.count += 1
        return Ok({"count": self.count})
```

N.E.K.O は、`__init__` のあと、`startup` ハンドラーの前に、保存した値を書き戻します。`startup` で初期化し直さないでください。

| キー | 値 | 働き |
| --- | --- | --- |
| `backend` | `"file"` | プラグインのデータフォルダーに保存します |
| | `"memory"` | プロセスが動いている間だけ残ります。スリープや再起動で消えます |
| | `"off"`（既定） | ほかの指定に関係なく、何も保存しません |
| `persist_mode` | `"auto"` | エントリーやチャットツールが結果を返すたびに保存します。`Err` を返したときも保存します |
| | `"manual"` | `@plugin_entry(persist=True)` を付けたエントリーのあとだけ保存します |
| | `"off"`（既定） | 呼び出しのあとには保存しません |

- `persist_mode` がどれでも、スリープに入るときには状態が保存されます。`"auto"` にしておくと、クラッシュや再起動のあとにも状態を戻せます。
- 保存した状態は、復元するとすぐに削除され、次に保存するときにまた書き込まれます。その前にプラグインが止まると、値は失われます。
- `@plugin_entry(persist=False)` を付けると、`"auto"` のときでも、そのエントリーのあとだけは保存しません。`"off"` のときは、`persist` を付けても効きません。
- 例外やタイムアウトで終わった呼び出しのあとは保存しません。タイマーのあとも保存しません。
- 設定に `persist_mode` がないときは、クラス属性 `__persist_mode__` の値が使われます。
- `backend` にこれ以外の値を書くと、プラグインは起動しません。
- 並べられるのは、JSON で表せる値を持つ属性と、`datetime`、`date`、`timedelta`、`set`、`frozenset`、`Path`、`Enum` です。`tuple` は `list` になって戻ります。保存できない値が一つでもあると、全体の保存が失敗し、プラグインのログに警告が出ます。

これは、作業中の小さな状態を残すためのものです。なくなるとユーザーが困るものは、[キーバリューストア](#key-value-store)に入れてください。
