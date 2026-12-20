# plugin.toml リファレンス

`plugin.toml` のテーブルとキーを調べるためのページです。説明はキーごとに一行だけです。詳しい説明が別のページにあるものには、リンクを付けています。

## 完全な例 {#a-complete-example}

プラグインには設定ファイルが二つあります。`plugin.toml` は、どんなプラグインかを書くファイルです。ユーザーが編集することはありません。

```toml
[plugin]
id = "smart_notes"
name = "スマートノート"
version = "1.2.0"
entry = "plugin.plugins.smart_notes:SmartNotesPlugin"
description = "ユーザーのノートを管理します。検索、作成、フォルダーへの整理ができます。"
short_description = "ユーザーのノートを検索、作成、整理します。"
keywords = ['\bnotes?\b', "memo", "笔记", "メモ"]

[plugin.author]
name = "Alice"

[plugin.sdk]
recommended = ">=0.1.0,<0.2.0"
supported = ">=0.1.0,<0.3.0"

[plugin.store]
enabled = true

[plugin.models.sorting]
label = "ノートのフォルダー分け"

[[plugin.ui.panel]]
id = "main"
title = "スマートノート"
entry = "ui/panel.tsx"

[permissions.ask]
"plugin_sdk.models:invoke" = { reason = "新しいノートをフォルダーに振り分けます" }
```

`plugin.toml` と同じ場所に置く `config.example.toml` には、ユーザーが変えられる設定の既定値を書きます。

```toml
[plugin_runtime]
enabled = true
auto_start = false

[notes]
max_per_page = 20
```

`config.example.toml` がコピーされるのは、最初の起動の前の一度だけです。あとから書き換えても、すでに使っているユーザーにも、自分の手元のコピーにも反映されません。[値はどこから来るか](./storage#where-a-value-comes-from)を参照してください。

`config.example.toml` に `[plugin]` を書いてはいけません。このファイルに入れるテーブルは `plugin.toml` に書いても動きますが、`[plugin_runtime]` と、プラグインの ID と同じ名前のテーブルには `neko-plugin check` が警告を出します。

## すべてのテーブル {#all-tables}

| テーブル | 役割 | 詳しい説明 |
|---|---|---|
| [`[plugin]`](#plugin) | ID、名前、バージョン、エントリークラス、Agent 向けの説明文 | このページ |
| [`[plugin.author]`](#plugin-author) | 作者 | このページ |
| [`[plugin.sdk]`](#plugin-sdk) | 対応する SDK のバージョン | このページ |
| [`[plugin.i18n]`](#plugin-i18n) | 翻訳 | このページ |
| [`[[plugin.dependency]]`](#plugin-dependency) | 必要とするほかのプラグイン | このページ |
| [`[[plugin.entries]]`](#plugin-entries) | エントリーの公開内容を上書きする | このページ |
| [`[plugin.toolbar]`](#plugin-toolbar) | チャットのツールバーのボタンを押したときの動作 | このページ |
| [`[plugin.ui]`](#plugin-ui) | パネルとガイド | [Hosted UI](./hosted-ui) |
| [`[plugin.store]`、`[plugin.database]`、`[plugin.shared]`、`[plugin.config_profiles]`](#data-and-settings) | データと設定 | [設定・データ・ファイル](./storage) |
| [`[plugin_state]`](#data-and-settings) | スリープをまたいで残す属性 | [設定・データ・ファイル](./storage#state-kept-across-a-freeze) |
| [`[plugin.models.<usage>]`](#plugin-models-usage) | 呼び出す AI モデル | [AI モデルを呼ぶ](./models) |
| [`[plugin.service]`](#plugin-service) | プラグインの中で動くローカル Web サーバー | [ローカル HTTP サービス](./static-ui#local-http-service) |
| [`[plugin.safety]`](#plugin-safety) | イベントループ上のブロッキング呼び出し | [イベントループとブロッキング呼び出し](./runtime-model#event-loops-and-blocking-calls) |
| [`[plugin_runtime]`](#plugin-runtime) | 起動、タイムアウト、専用プロセス | [プラグインの動き方](./runtime-model) |
| [`[permissions]`](#permissions) | ユーザーに求める権限 | [権限](./permissions) |
| [`[adapter]`](#adapter) | アダプター専用 | [アダプター](./advanced) |
| [それ以外のテーブル](#your-own-tables) | 自分の設定 | [設定・データ・ファイル](./storage#settings) |

`plugin.toml` のこれらのテーブルに知らないキーがあると、`neko-plugin check` が報告します。`[adapter]` だけは例外です。`[plugin_runtme]` のようにいちばん上のテーブル名を書き間違えても、報告されません。自分で作ったテーブルとみなされるためです。

ここではなく `pyproject.toml` に書くものが二つあります。[Python パッケージ](./project-python-packages)と、[パッケージに入るもの](./cli-reference#what-goes-into-a-package)です。

## `[plugin]` {#plugin}

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `id` | 文字列 | 必須 | ほかと重ならない ID。英字、数字、`_`、`-` が使えます。マーケットに出すなら、先頭は英小文字、残りは `a-z`、`0-9`、`_` で、100 文字まで |
| `name` | 文字列 | 必須 | ユーザーに表示される名前 |
| `version` | 文字列 | 必須 | `X.Y.Z`。うしろに文字を続けてもかまいません。マーケットでは 50 文字まで |
| `entry` | 文字列 | 必須 | プラグインクラスの `module.path:ClassName`。普通は `plugin.plugins.<id>:ClassName` |
| `type` | `"plugin"`、`"adapter"` | `"plugin"` | `"adapter"` は[アダプター](./advanced)のときだけ使います |
| `description` | 文字列 | 空 | プラグインにできること。ユーザーと Agent が読みます |
| `short_description` | 文字列 | `description` から作成 | Agent 向けの一文。使われるのは 150 トークンまで |
| `keywords` | 文字列のリスト | 空 | Agent がこのプラグインを候補に入れるきっかけになるパターン |
| `passive` | 真偽値 | `false` | `true` にすると、Agent はこのプラグインを選びません |
| `dependencies` | 文字列のリスト | 空 | [必要とするプラグイン](#plugin-dependency)の ID。Python パッケージではありません |
| `previous_ids` | 文字列のリスト | 空 | このプラグインが以前使っていた ID |
| `isolation` | `"auto"`、`"dedicated"` | `"auto"` | `"dedicated"` にすると、必ず専用プロセスで動きます。[プラグインが動く場所](./runtime-model#where-your-plugin-runs)を参照 |

- **最初のリリースのあとは、`id` を絶対に変えないでください**。ユーザーの設定とデータは ID にひも付いています。ID が変わると、データのない新しいプラグインになります。`previous_ids` を書いても、何も引き継がれません。古い ID のプラグインが入っている間、インストールを拒否するだけです。
- `entry` は N.E.K.O が読み込むクラスを指します。このクラスは `NekoPluginBase` を継承し、`@neko_plugin` を付けます。[`@plugin_entry`](./entries) に付ける ID とは別のものです。

### `description`、`short_description`、`keywords` の使われ方 {#how-description-short-description-and-keywords-are-used}

Agent は、キャラクターからタスクを任されたときに、これらの文章を読みます。

- **`description`** は、Agent がプラグインとエントリーを選ぶときに読みます。プラグインに何ができるか、いつ使うかを書いてください。
- **`short_description`** は、プラグインがたくさん入っていて、Agent が先に候補を絞るときに読みます。大事な言葉を最初に置いてください。モデルの設定によっては、最初の 24 トークンしか読まれません。これを書かず、`description` が 150 トークンより長いと、N.E.K.O が小さなモデルに書かせます。そのぶん、ユーザーのモデルへのリクエストが一回増えます。
- **`keywords`** は正規表現です。文章のどこにあっても一致し、大文字と小文字は区別しません。そのため `"air"` は「repair」にも一致します。単語全体に一致させたいときは、シングルクォートで囲んで `'\bair\b'` と書きます。中国語や日本語の言葉に `\b` は使わないでください。単語の間に空白がないので、ほとんど一致しません。一致したプラグインは候補に入りますが、必ず呼び出されるわけではありません。

Agent がエントリーを選んで呼び出す流れは、[エントリー](./entries#how-the-agent-calls-an-entry)にあります。

## `[plugin.author]` {#plugin-author}

| キー | 型 | 意味 |
|---|---|---|
| `name` | 文字列 | プラグインのページに表示されます |
| `email` | 文字列 | 名前にマウスを重ねると表示されます。名前がなければ、その位置に表示されます |

`url` も書けますが、どこにも表示されません。

## `[plugin.sdk]` {#plugin-sdk}

| キー | 型 | 意味 |
|---|---|---|
| `supported` | 文字列 | プラグインが動くバージョン |
| `untested` | 文字列 | そのほかに動くかもしれないバージョン。N.E.K.O がログに警告を書きます |
| `recommended` | 文字列 | いちばんよくテストしたバージョン。外れていても、ログに警告が出るだけです |
| `conflicts` | 文字列のリスト | 動かしてはいけないバージョン。ほかのキーで許可していても、こちらが優先されます |

今の SDK のバージョンは `0.1.0` です。範囲は `">=0.1.0,<0.2.0"` のように書きます。

`supported` があって、バージョンが `supported` にも `untested` にも入っていなければ、プラグインは読み込まれません。`supported`、`untested`、`conflicts` に読み取れない範囲があるときも同じです。このテーブルがないと、`neko-plugin check` が警告を出します。

## `[plugin.i18n]` {#plugin-i18n}

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `default_locale` | 文字列 | `"en"` | ユーザーの言語がないときに使う言語 |
| `locales_dir` | 文字列 | `"i18n"` | 言語ごとの JSON ファイルを置くフォルダー。プラグインフォルダーの中の相対パス |

既定値のままでよければ、このテーブルは要りません。ファイルの名前は `en.json`、`zh-CN.json` のようになります。次の三つのキーを書くと、プラグイン管理画面に出る名前と説明文が翻訳されます。キーは、この例のように略さずに書いてください。入れ子のオブジェクトは読まれません。

```json
{
  "plugin.name": "スマートノート",
  "plugin.description": "ノートを管理します。検索、作成、フォルダーへの整理ができます。",
  "plugin.short_description": "ノートを検索、作成、整理します。"
}
```

Agent も、N.E.K.O に設定されている言語の翻訳を読みます。`plugin.toml` の文章と同じように、ていねいに書いてください。

テキストは、ユーザーの言語（`pt-BR`）、その基本言語（`pt`）、ほかの種類の中国語なら `zh-CN`、`default_locale`、`en` の順に探します。`plugin.toml` のテキストが使われるのは、どのファイルにもそのキーがないときだけです。自分で決めたキーについては、[テキストの多言語対応](./sdk-reference#text-in-several-languages)を参照してください。

## `[[plugin.dependency]]` {#plugin-dependency}

ほかのプラグインが必要なときは、たいてい ID を並べるだけで足ります。

```toml
[plugin]
dependencies = ["weather"]
```

バージョンも指定したいときは、プラグインごとに `[[plugin.dependency]]` ブロックを一つ書きます。

```toml
[[plugin.dependency]]
id = "weather"
untested = ">=1.0.0,<3.0.0"
recommended = ">=1.2.0,<2.0.0"
```

| キー | 型 | 意味 |
|---|---|---|
| `id` | 文字列 | このプラグインがインストールされ、有効になっていること。動いている必要はありません |
| `providers` | 文字列のリスト | `id` と同じですが、この中のどれか一つがあれば足ります |
| `entry` | 文字列 | 動いているプラグインに、このエントリーがあること。`"entry_id"` または `"plugin_id:entry_id"` |
| `custom_event` | 文字列 | 動いているプラグインに、このカスタムイベントがあること。`"type:id"` または `"plugin_id:type:id"`。`entry` と一緒には使えません |
| `untested` | 文字列 | `conflicts = true` のとき以外は**必須**。受け入れるバージョン |
| `supported` | 文字列 | そのほかに受け入れるバージョン |
| `recommended` | 文字列 | 外れていても、ログに警告が出るだけです |
| `conflicts` | 文字列のリスト、または `true` | 受け入れないバージョン。`id` と一緒に `true` を書くと、相手のプラグインがインストールされて有効な間、自分のプラグインは起動しません |

どのブロックにも、`id`、`providers`、`entry`、`custom_event` のどれか一つが必要です。`entry` の場合、そのエントリーを持つプラグインが[待機](./runtime-model#start-on-demand)中なら、先にそちらが起動します。足りないものがあると、自分のプラグインは起動せず、`PLUGIN_DEPENDENCY_CHECK_FAILED` というエラーと理由が出ます。ほかのプラグインの使い方は、[ほかのプラグインを呼ぶ](./sdk-reference#call-another-plugin)を参照してください。

## `[[plugin.entries]]` {#plugin-entries}

めったに使いません。N.E.K.O がエントリーについて公開する内容を、コードを変えずに変えるためのブロックです。

```toml
[[plugin.entries]]
id = "search"
description = "ユーザーのノートをキーワードで検索します。"
timeout = 60
```

- `id` には、すでにあるエントリーの ID か、プラグインクラスの普通のメソッドの名前を書きます。普通のメソッドは、ほかのプラグインからは呼び出せません。呼び出せるようにするには、代わりに [`@plugin_entry`](./entries) を付けてください。
- 書けるのは、`name`、`description`、`input_schema`、`timeout`、`metadata`、`llm_result_fields`、`llm_result_schema`、`quick_action`、`quick_action_config` です。意味は [`@plugin_entry`](./entries#options-of-plugin-entry) と同じです。書かなかったキーは、デコレーターの値のままです。
- デコレーターにも `timeout` があるときは、短いほうが使われます。
- `output_schema`、`strict_output`、`permissions`、`persist` は、ここに書いても効きません。デコレーターに書いてください。
- `[plugin.entries.search]` という書き方は効きません。ブロックは 1024 個までです。

## `[plugin.toolbar]` {#plugin-toolbar}

ユーザーは、プラグインをチャットのツールバーにピン留めできます。このテーブルには、そのボタンを押したときのおすすめの動作を書きます。

```toml
[plugin.toolbar]
default_action = "entry"
entry_id = "new_note"
motif = "envelope-heart"
```

| キー | 型 | 意味 |
|---|---|---|
| `default_action` | 文字列 | 下の値のどれか。既定は `"auto"` |
| `entry_id` | 文字列 | `"entry"` のときだけ使い、そのときは必須です。必須パラメーターのあるエントリーは指定できません。`@quick_action` は付いていなくてもかまいません |
| `motif` | 文字列 | ボタンの絵 |

| `default_action` | 押したとき |
|---|---|
| `"auto"` | 次の三つのうち、プラグインが持っている最初のものになります |
| `"quick_actions"` | プラグインの [`@quick_action`](./decorators#quick-action) エントリーを表示します |
| `"panel"` | パネルを開きます |
| `"toggle"` | プラグインのオンとオフを切り替えます |
| `"entry"` | エントリーを一つ実行します |

ユーザー自身の選択が、いつも優先されます。パネルがないのに `"panel"` と書くなど、プラグインにできない動作を指定すると、ボタンは `"auto"` と同じ動きをします。キーや値が一つでも間違っていると、テーブル全体が無視されます。

使える絵は次のとおりです。`daimao`、`cat-bell`、`fish-cookie`、`yarn-ball`、`sleepy-cat`、`cat-teacup`、`cat-alarm`、`orbit-bridge`、`ears-hoops`、`heart-wings`、`crystal-wand`、`cloud-moon`、`crescent-lantern`、`sakura-blossom`、`ribbon`、`envelope-heart`、`paper-plane`、`four-leaf-clover`、`strawberry-cake`、`sunny-umbrella`、`music-note`、`retro-gamepad`、`cat-headphones`、`pocket-camera`、`star-loupe`、`magic-potion`、`paw`、`open-grimoire`、`hairpin`、`tail-star`。

## `[plugin.ui]` {#plugin-ui}

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `enabled` | 真偽値 | `true` | `false` にすると、下で宣言するパネルとガイドがすべて隠れます |
| `expose_legacy_static_panel` | 真偽値 | `true` | `false` にすると、[静的ページ](./static-ui#register-a-static-page)に自動で作られるパネルが隠れます |

`[[plugin.ui.panel]]`、`[[plugin.ui.guide]]`、`[[plugin.ui.docs]]` のブロック一つにつき、ページが一つ増えます。

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `entry` | 文字列 | 必須 | プラグインフォルダーの中のファイル。HTML ページは `static/` の中に置きます。`mode = "service"` のときは自分のサービスのパスで、既定は `"/"` |
| `id` | 文字列 | ファイル名から。なければ `"main"` | ページの ID |
| `title` | 文字列、または `{ "$i18n" = "key", default = "..." }` | `id` の値 | ユーザーに表示されるタイトル |
| `mode` | `"hosted-tsx"`、`"markdown"`、`"static"`、`"service"` | 拡張子 `.tsx`、`.md`、`.html` から | ページの表示方法。`"service"` はパネルだけで使えます |
| `context` | 文字列 | `id` の値 | どの `@ui.context` プロバイダーがページにデータを渡すか |
| `permissions` | 文字列のリスト | パネルは `state:read`、`config:read`、`action:call`。ほかは `state:read` | ページにできること。[`[permissions]`](#permissions) とは別のものです |

`permissions` を書くと、既定のリストは使われず、書いたリストだけになります。`file:download` と `document:parse` が既定で有効になることはありません。`config:write`、`logs:read`、`runs:read` と、`open_in`、`url`、`ui_path`、`available` というキーは、書けますが効きません。例は [Hosted UI](./hosted-ui) にあります。

## データと設定 {#data-and-settings}

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `[plugin.store].enabled` | 真偽値 | `false` | [`self.store`](./storage#key-value-store) を有効にします |
| `[plugin.database].enabled` | 真偽値 | `false` | [`self.db`](./storage#sqlite-database) を有効にします |
| `[plugin.database].name` | 文字列 | `"plugin.db"` | データベースのファイル名。フォルダーは含めません |
| `[plugin.shared].reads` | 文字列のリスト | 空 | [共有ファイル](./storage#shared-files)を読む相手のプラグインの ID |
| `[plugin.config_profiles].files` | テーブル | なし | 設定プロファイルの名前と、その TOML ファイル。プロファイルは[設定](./storage#settings)を上書きします。`[plugin]` を含めてはいけません |
| `[plugin.config_profiles].active` | 文字列 | なし | 使用中のプロファイル |
| `[plugin_state].backend` | `"file"`、`"memory"`、`"off"` | `"off"` | [残す属性](./storage#state-kept-across-a-freeze)の保存先 |
| `[plugin_state].persist_mode` | `"auto"`、`"manual"`、`"off"` | クラス属性 `__persist_mode__`。なければ `"off"` | 順に、エントリーの呼び出しのたびに保存する、`persist=True` のエントリーのあとだけ保存する、呼び出しのあとには保存しない |

`backend` にこれ以外の値を書くと、プラグインは起動に失敗します。`persist_mode` にこれ以外の値を書くと、実行時には無視されます。`neko-plugin check` は、`plugin.toml` に書いてあればエラーにしますが、`config.example.toml` では報告しません。

## `[plugin.models.<usage>]` {#plugin-models-usage}

プラグインが AI モデルを呼ぶ目的ごとに、テーブルを一つ書きます。ユーザーは、目的ごとにモデルを選べます。`<usage>` は自分で決める用途の名前です。先頭は英小文字、残りは `a-z`、`0-9`、`_` で、64 文字までです。

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `label` | 文字列 | 必須 | ユーザーに表示される名前。256 文字まで |
| `description` | 文字列 | 空 | ユーザー向けの説明。2048 文字まで |
| `required` | 真偽値 | `true` | プラグインが動くのに必要かどうか |
| `capabilities` | 文字列のリスト | `["text"]` | モデルに必要な機能。`text`、`image_input`、`tool_calling`、`streaming` |

これ以外のキーを書くとエラーになります。権限 `plugin_sdk.models:invoke` も宣言してください。モデルの呼び出し方は [AI モデルを呼ぶ](./models)にあります。

## `[plugin.service]` {#plugin-service}

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `enabled` | 真偽値 | `false` | プラグインが自分のプロセスで HTTP サービスを動かします |
| `websocket` | 真偽値 | `false` | WebSocket での接続も許可します |

権限 `system.network:listen` も `require` に宣言してください。詳しくは[ローカル HTTP サービス](./static-ui#local-http-service)にあります。

## `[plugin.safety]` {#plugin-safety}

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `sync_call_in_handler` | `"warn"`、`"reject"` | `"warn"` | イベントループ上で SDK のブロッキング呼び出しをしたとき、ログに警告を出すか、`RuntimeError` を送出するか |

## `[plugin_runtime]` {#plugin-runtime}

このテーブルは `config.example.toml` に書いてください。

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `enabled` | 真偽値 | `true` | `false` にすると、ユーザーが起動するまでプラグインは無効です |
| `auto_start` | 真偽値 | `false` | N.E.K.O と一緒に起動します。下の説明を参照 |
| `timeout` | 0 より大きく 300 以下の数値 | `10` | プラグインが[起動](./runtime-model#timeouts)にかけてよい秒数 |
| `startup_failure` | `"warn"`、`"fail"`、`"ignore"` | `"warn"` | `startup` ハンドラーが例外を送出したときの扱い。順に、動かし続けて「起動に問題あり」の印を付ける、止める、ログに書くだけ |
| `activation` | `"always"`、`"on_demand"` | `"always"` | `"on_demand"` にすると、エントリーが呼ばれたときにだけ起動します。TSX パネルやチャットツールを持つものなど、多くのプラグインでは無視されます。[オンデマンド起動](./runtime-model#start-on-demand)を参照 |
| `idle_freeze_seconds` | 10 から 86400 の整数 | なし | `"on_demand"` のときだけ使えます。この秒数だけ使われなければ、また止まります。書かなければ動き続けます |
| `isolation` | `"auto"`、`"dedicated"` | `"auto"` | [`[plugin]`](#plugin) の同じキーと同じ意味です。どちらかが `"dedicated"` なら、そちらが優先されます |

`enabled` と `auto_start` は提案にすぎず、ユーザーの選択が優先されます。ここに何を書いても、インストールしただけでプラグインが自動で起動することはありません。自動で起動するのは、ユーザーが**このプラグインを使う**か、**その他 > N.E.K.O と一緒に起動**をオンにしたときです。この選択は更新しても残り、プラグインをアンインストールすると消えます。

## `[permissions]` {#permissions}

```toml
[permissions.require]
"system.network:connect" = { reason = "天気を調べます", hosts = ["api.example.com"] }

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "お住まいの街の予報を出すために使います" }
```

| 一つの権限に書くキー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `reason` | 文字列、または言語ごとのテキストのテーブル | 必須 | ユーザーに表示されます |
| `hosts` | 文字列のリスト | なし | `system.network:connect` だけで使えます。ユーザーに表示されます |
| `background` | 真偽値 | `false` | `ask` だけで使えます。ユーザーがプラグインを使っていない間にも、この権限を使うことを示します |
| `background_reason` | `reason` と同じ | `background = true` のとき必須 | その理由 |

すべての権限 ID と、ユーザーに見えるものは、[権限](./permissions)にあります。

## `[adapter]` {#adapter}

`type = "adapter"` のときだけ使います。

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `mode` | `"gateway"` | なし | 参考のための情報です。省略できます |
| `priority` | 整数 | `0` | アダプターはほかのプラグインより先に、数の小さいものから起動します |

## 自分のテーブル {#your-own-tables}

上にないテーブルはすべて、自分の設定のために使えます。既定値は `config.example.toml` に書いてください。

```toml
[notes]
max_per_page = 20
```

```python
max_per_page = await self.config.get_int("notes.max_per_page", default=20)
```

この設定に、項目名や範囲を付けたフォームを用意するには、[設定フォーム](./storage#settings-form)を参照してください。
