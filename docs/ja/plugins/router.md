# PluginRouter：大きなプラグインをファイルに分ける

`PluginRouter` を使うと、プラグインのエントリーの一部を別のファイルに置けます。エントリーが五つ以上になるなど、メインのファイルが長くなってきたら使ってください。エントリーが一つから三つなら、すべてメインクラスに書けば十分です。

ルーターは、コードを整理するためだけのしくみです。ルーターのエントリーも同じプラグインのもので、プロセス、設定、権限は共通です。ユーザーからは、すべてのエントリーを持つ一つのプラグインに見えます。

## ルーターを書く {#write-a-router}

```text
plugin/plugins/toolbox/
├── __init__.py          ← メインのプラグイン。ルーターを組み込む
├── plugin.toml
└── routers/
    ├── __init__.py      ← 空のファイル
    ├── convert.py
    └── countdown.py
```

```python
# routers/countdown.py
from datetime import date
from typing import Annotated

from plugin.sdk.plugin import Err, Ok, PluginRouter, SdkError, plugin_entry


class CountdownRouter(PluginRouter):
    def __init__(self):
        super().__init__(name="countdown")

    @plugin_entry(
        id="days_until",
        name="あと何日",
        description="指定した日付まであと何日あるかを数える",
        llm_result_fields=["summary"],
    )
    async def days_until(self, target_date: Annotated[str, "2027-01-31 のような形式の日付"], **_):
        try:
            days = (date.fromisoformat(target_date) - date.today()).days
        except ValueError:
            return Err(SdkError("日付は 2027-01-31 のような形式で指定してください"))
        return Ok({"summary": f"{target_date} まであと {days} 日です", "days": days})
```

```python
# routers/convert.py
from plugin.sdk.plugin import Ok, PluginRouter, plugin_entry


class ConvertRouter(PluginRouter):
    def __init__(self):
        super().__init__(name="convert")

    @plugin_entry(
        id="km_to_miles",
        name="キロメートルをマイルに",
        description="距離をキロメートルからマイルに換算する",
        llm_result_fields=["summary"],
    )
    async def km_to_miles(self, km: float, **_):
        return Ok({"summary": f"{km} km は {km * 0.621371:.2f} マイルです"})
```

```python
# __init__.py
from plugin.sdk.plugin import NekoPluginBase, neko_plugin

from .routers.convert import ConvertRouter
from .routers.countdown import CountdownRouter


@neko_plugin
class ToolboxPlugin(NekoPluginBase):
    __routers__ = [CountdownRouter, ConvertRouter]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router_cls in self.__routers__:
            self.include_router(router_cls())
```

**どちらの手順も必要です。** `__init__` の中の `include_router()` は、エントリーを実行できるようにします。`__routers__` は、N.E.K.O の一覧にエントリーが載るようにします。

| 忘れたもの | どうなるか |
|---|---|
| `include_router()` | エントリーは一覧に出ますが、呼び出しはすべて「not found」のエラーになります |
| `__routers__` | エントリーは実行できますが、ユーザーと Agent からは見えません。パネルのアクションから見つからないことがあります。[reply-tail](./reply-tail) の対象にできません。30 秒を超える `timeout` は効きません |

`plugin.toml` の `[plugin].entry` には必ずメインクラスを書きます。ルーターは書けません。`include_router()` はルーターをバインドした後に `on_mount()` を同期的に呼び出し、`exclude_router()` はアンバインド前に `on_unmount()` を同期的に呼び出します。どちらも同期メソッドである必要があり、`async def` フックは await されず警告が出ます。`on_unmount()` は `exclude_router()` を明示的に呼んだときだけ実行され、プラグインの停止やリロード時には自動的には呼ばれません。プラグインのライフサイクル全体で解放すべきリソースは、`on_mount()` と対になる前提にせず `@lifecycle(id="shutdown")` で解放してください。`on_unmount()` が例外を送出した場合でも今回の登録は削除され、このプラグイン上に同じルーターのマウント参照が他に残っておらず、かつこのプラグインにバインドされたままであればアンバインドも完了します。例外はそのまま `exclude_router()` の呼び出し元へ伝播します。

## ルーターの中で使えるデコレーター {#what-works-in-a-router}

| デコレーター | ルーターの中では |
|---|---|
| `@plugin_entry`、`@quick_action`、`@ui.action` | 使えます |
| `@timer_interval`、`@custom_event`、`@on_event` | `__init__` でルーターを組み込んでいれば使えます |
| `@lifecycle` | メインクラスに同じ ID のハンドラーがないときだけ実行されます。二つのルーターにあれば、最後に組み込んだほうだけが動きます。ライフサイクルのハンドラーはメインクラスに置いてください |
| `@llm_tool`、`@ui.context` | 警告もなく無視されます。メインクラスに置いてください。[キャラクターが呼べるツール](./tool-calling)と [`@ui.context`](./hosted-ui#ui-context) を参照 |

メインクラスからルーターのメソッドを呼ぶには、`await self.get_router("countdown").days_until("2027-01-31")` と書きます。ここで使う名前は `super().__init__(name=...)` に渡したものです。渡していなければクラス名になります。その名前のルーターがないとき、`get_router()` は `None` を返します。`self.list_routers()` はすべての名前を返します。

ルーターにクラス属性 `permissions = [...]` を書くと、そのルーターのすべてのエントリーの権限を絞り込めます。[エントリーやツールの権限を絞り込む](./permissions#narrow-one-entry-or-tool)を参照してください。

## ルーターから使えるもの {#what-a-router-can-use}

| ルーターの中で | 何か |
|---|---|
| `self.config`、`self.store`、`self.db` | プラグインの[設定とデータ](./storage) |
| `self.logger` | プラグインのログ |
| `self.plugins` | [ほかのプラグインの呼び出し](./sdk-reference#call-another-plugin) |
| `self.ctx` | `finish()`、`push_message()`、`run_update()`、`models`、`permissions` など、コンテキストのすべて |
| `self.plugin_id` | プラグインの ID |
| `self.report_status(...)` | プラグインの状態を設定します |
| `self.main_plugin` | メインのプラグインのインスタンス。残りはすべてここにある：自分で書いたメソッド、`i18n`、`data_path()`、`register_dynamic_entry()` |

ルーター自身には `self.finish()` も `self.push_message()` もありません。呼ぶと `AttributeError` になります。`return await self.ctx.finish(...)` や `self.ctx.push_message(...)` と書いてください。

どれも、使えるのは `include_router()` のあとだけです。ルーター自身の `__init__` の中では、`self.config` や `self.ctx` などはまだ `None` で、`self.main_plugin` はエラーになります。

いくつものルーターで使うコードはメインクラスに置き、`self.main_plugin` を通して呼び出します。状態を持たない関数なら、専用のモジュールに分けてもかまいません。ルーターからは `from .._api import fetch` のようにインポートします。

## エントリーの ID は重複させない {#entry-ids-must-be-unique}

- 一つのルーターの中で同じ ID を二度使うと、プラグインのどのルーターも動かなくなり、`register_dynamic_entry()` も失敗します。エントリーとタイマーの ID が重なった場合も同じです。ログには「Failed to collect entries」と出ます。
- メインクラスとルーターで ID が重なると、メインクラスのほうが使われます。警告は出ません。
- 二つのルーターで ID が重なると、最後に組み込んだほうが使われます。警告は出ません。

二つの `@plugin_entry` メソッドの ID が同じときは、`neko-plugin check` が警告します。

## プレフィックス付きのルーター {#prefixed-routers}

`self.include_router(CountdownRouter(), prefix="time_")` とすると、ルーターの中のすべての ID の前にプレフィックスが付きます。`days_until` は `time_days_until` になります。

::: warning `__routers__` に書いたクラスに `prefix` を使わない
N.E.K.O は ID をクラスから読み取るので、プレフィックスに気付きません。一覧に載るのは呼び出せない `days_until` のほうで、`time_days_until` のことは知らないままです。プレフィックスはエントリーの ID に直接書いてください：`id="time_days_until"`。
:::

プレフィックスが必要になるのは、同じルータークラスを二つ使うときだけです。その場合は先にインスタンスを作り、`__routers__` にも `include_router()` にも、その同じインスタンスを渡します。

```python
work = CountdownRouter()
work.set_prefix("work_")
home = CountdownRouter()
home.set_prefix("home_")


@neko_plugin
class ToolboxPlugin(NekoPluginBase):
    __routers__ = [work, home]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router in self.__routers__:
            self.include_router(router)
```

## 実行中にエントリーを増やす、減らす {#add-or-remove-entries-while-running}

- **増やす**：`self.main_plugin.register_dynamic_entry(...)` を呼びます。[動的エントリー](./entries#dynamic-entries-register-at-runtime)を参照してください。`await self.add_entry(...)` でもエントリーを呼び出せるようになりますが、どの一覧にも出ません。
- **使えなくする**：設定で機能がオフなら、エントリーから `Err` を返します。または、動的エントリーにして `disable_entry()` を使います。
- メインクラスの `self.exclude_router(router)` を、オンオフの切り替えに使わないでください。そのルーターのエントリーはすぐに呼び出せなくなりますが、一覧には残ります。すでに動いているタイマーも動き続けます。

## 実際の例 {#a-real-example}

組み込みプラグインの [LifeKit](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/lifekit) には、機能ごとに一つずつ、合わせて 12 個のルーターがあります。共通の補助関数は `_api.py`、`_geo.py`、`_chat.py` に置いています。
