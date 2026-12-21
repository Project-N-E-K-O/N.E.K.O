# plugin.toml reference

Look up any table or key of `plugin.toml` here. Each key has one line. A link leads to the page that explains it.

## A complete example

A plugin has two configuration files. `plugin.toml` says what the plugin is. The user never edits it:

```toml
[plugin]
id = "smart_notes"
name = "Smart Notes"
version = "1.2.0"
entry = "plugin.plugins.smart_notes:SmartNotesPlugin"
description = "Manage the user's notes: search, create, sort into folders."
short_description = "Search, create and sort the user's notes."
keywords = ['\bnotes?\b', "memo", "笔记", "メモ"]

[plugin.author]
name = "Alice"

[plugin.sdk]
recommended = ">=0.1.0,<0.2.0"
supported = ">=0.1.0,<0.3.0"

[plugin.store]
enabled = true

[plugin.models.sorting]
label = "Sort notes into folders"

[[plugin.ui.panel]]
id = "main"
title = "Smart Notes"
entry = "ui/panel.tsx"

[permissions.ask]
"plugin_sdk.models:invoke" = { reason = "Sort new notes into folders" }
```

`config.example.toml`, next to it, holds the defaults the user can change:

```toml
[plugin_runtime]
enabled = true
auto_start = false

[notes]
max_per_page = 20
```

`config.example.toml` is copied only once, before the first start. Later changes to it reach neither your users nor your own copy. See [Where a value comes from](./storage#where-a-value-comes-from).

`config.example.toml` must not contain `[plugin]`. Its tables also work in `plugin.toml`, but then `neko-plugin check` warns about `[plugin_runtime]` and about a table named like the plugin id.

## All tables

| Table | What it is for | Explained in |
|---|---|---|
| [`[plugin]`](#plugin) | Id, name, version, entry class, texts for the Agent | this page |
| [`[plugin.author]`](#plugin-author) | Who wrote it | this page |
| [`[plugin.sdk]`](#plugin-sdk) | SDK versions it works with | this page |
| [`[plugin.i18n]`](#plugin-i18n) | Translations | this page |
| [`[[plugin.dependency]]`](#plugin-dependency) | Other plugins it needs | this page |
| [`[[plugin.entries]]`](#plugin-entries) | Override what an entry publishes | this page |
| [`[plugin.toolbar]`](#plugin-toolbar) | What a click on its chat toolbar button does | this page |
| [`[plugin.ui]`](#plugin-ui) | Panels and guides | [Hosted UI](./hosted-ui) |
| [`[plugin.store]`, `[plugin.database]`, `[plugin.shared]`, `[plugin.config_profiles]`](#data-and-settings) | Data and settings | [Storage](./storage) |
| [`[plugin_state]`](#data-and-settings) | Attributes kept across a freeze | [Storage](./storage#state-kept-across-a-freeze) |
| [`[plugin.models.<usage>]`](#plugin-models-usage) | AI models it calls | [Models](./models) |
| [`[plugin.service]`](#plugin-service) | A local web server in the plugin | [Local HTTP service](./static-ui#local-http-service) |
| [`[plugin.safety]`](#plugin-safety) | Blocking calls on the event loop | [Event loops and blocking calls](./runtime-model#event-loops-and-blocking-calls) |
| [`[plugin_runtime]`](#plugin-runtime) | Start, timeout, isolation | [How a plugin runs](./runtime-model) |
| [`[permissions]`](#permissions) | What it asks from the user | [Permissions](./permissions) |
| [`[adapter]`](#adapter) | Only for adapters | [Adapters](./advanced) |
| [Any other table](#your-own-tables) | Your own settings | [Storage](./storage#settings) |

`neko-plugin check` reports an unknown key in these tables of `plugin.toml`, except in `[adapter]`. It does not report a misspelled top-level table such as `[plugin_runtme]`: that counts as a table of your own.

Two things are set in `pyproject.toml` and not here: [Python packages](./project-python-packages), and [what goes into a package](./cli-reference#what-goes-into-a-package).

## `[plugin]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Unique id. Letters, digits, `_` and `-`. For the Market: a lowercase letter first, then `a-z`, `0-9`, `_`, at most 100 characters |
| `name` | string | required | Name shown to the user |
| `version` | string | required | `X.Y.Z`. More text may follow. On the Market at most 50 characters |
| `entry` | string | required | `module.path:ClassName` of your plugin class, normally `plugin.plugins.<id>:ClassName` |
| `type` | `"plugin"`, `"adapter"` | `"plugin"` | Use `"adapter"` only for an [adapter](./advanced) |
| `description` | string | empty | What the plugin does. Read by the user and by the Agent |
| `short_description` | string | made from `description` | One sentence for the Agent. At most 150 tokens are used |
| `keywords` | list of strings | empty | Patterns that make the Agent consider the plugin |
| `passive` | bool | `false` | `true`: the Agent never picks this plugin |
| `dependencies` | list of strings | empty | Ids of [plugins it needs](#plugin-dependency). Not Python packages |
| `previous_ids` | list of strings | empty | Former ids of this plugin |
| `isolation` | `"auto"`, `"dedicated"` | `"auto"` | `"dedicated"`: always a process of its own. See [Where your plugin runs](./runtime-model#where-your-plugin-runs) |

- **Never change `id` after the first release.** The user's settings and data belong to the id. A new id is a new plugin with no data. `previous_ids` does not move anything. It only refuses the installation while a plugin with an old id is installed.
- `entry` names the class that N.E.K.O loads. The class inherits from `NekoPluginBase` and has `@neko_plugin`. Do not mix it up with the ids you give to [`@plugin_entry`](./entries).

### How `description`, `short_description` and `keywords` are used

The Agent reads these texts when the character hands it a task.

- **`description`** is read when the Agent chooses a plugin and an entry. Say what the plugin does and when to use it.
- **`short_description`** is read when so many plugins are installed that the Agent makes a first selection. Put the most important words first: with some model settings only the first 24 tokens are read. If you leave it out and `description` is longer than 150 tokens, N.E.K.O has a small model write one. That costs the user a model request.
- **`keywords`** are regular expressions. They match anywhere in the text, and upper or lower case does not matter. So `"air"` also matches "repair". Write `'\bair\b'` in single quotes to match the whole word. Do not use `\b` for Chinese or Japanese words: there are no spaces between words, so it rarely matches. A match puts the plugin on the list. It does not force a call.

How the Agent chooses and calls an entry: [Entries](./entries#how-the-agent-calls-an-entry).

## `[plugin.author]`

| Key | Type | Meaning |
|---|---|---|
| `name` | string | Shown on the plugin's page |
| `email` | string | Shown when the user points at the name, or in its place if there is no name |

`url` is accepted but not shown anywhere.

## `[plugin.sdk]`

| Key | Type | Meaning |
|---|---|---|
| `supported` | string | Versions the plugin works with |
| `untested` | string | More versions it may run on. N.E.K.O writes a warning to the log |
| `recommended` | string | Best tested versions. Outside of them only a warning is logged |
| `conflicts` | list of strings | Versions it must not run on, even if another key allows them |

The current SDK version is `0.1.0`. Write ranges like `">=0.1.0,<0.2.0"`.

If `supported` is set and the version is in neither `supported` nor `untested`, the plugin is not loaded. A range in `supported`, `untested` or `conflicts` that cannot be read has the same effect. `neko-plugin check` warns when the table is missing.

## `[plugin.i18n]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `default_locale` | string | `"en"` | Language to use when the user's language is missing |
| `locales_dir` | string | `"i18n"` | Folder with one JSON file per language. Relative, inside the plugin folder |

Leave the table out if the defaults fit. The files are called `en.json`, `zh-CN.json` and so on. Three keys translate your plugin's name and texts in the plugin manager. Write each key in full, as here; nested objects are not read:

```json
{
  "plugin.name": "Smart Notes",
  "plugin.description": "Manage your notes: search, create, sort into folders.",
  "plugin.short_description": "Search, create and sort your notes."
}
```

The Agent reads the translated texts too, in the language N.E.K.O is set to. Write them as carefully as the ones in `plugin.toml`.

A text is looked up in this order: the user's language (`pt-BR`), its base language (`pt`), `zh-CN` for any other kind of Chinese, `default_locale`, `en`. The texts in `plugin.toml` are used only when none of these files has the key. For your own keys, see [Text in several languages](./sdk-reference#text-in-several-languages).

## `[[plugin.dependency]]`

If your plugin needs another one, a list of ids is usually enough:

```toml
[plugin]
dependencies = ["weather"]
```

To ask for a certain version, write one `[[plugin.dependency]]` block per plugin:

```toml
[[plugin.dependency]]
id = "weather"
untested = ">=1.0.0,<3.0.0"
recommended = ">=1.2.0,<2.0.0"
```

| Key | Type | Meaning |
|---|---|---|
| `id` | string | This plugin must be installed and enabled. It does not have to run |
| `providers` | list of strings | Like `id`, but any one of these plugins is enough |
| `entry` | string | A running plugin must have this entry: `"entry_id"` or `"plugin_id:entry_id"` |
| `custom_event` | string | A running plugin must have this custom event: `"type:id"` or `"plugin_id:type:id"`. Not together with `entry` |
| `untested` | string | **Required**, except with `conflicts = true`. Versions you accept |
| `supported` | string | More versions you accept |
| `recommended` | string | Outside of it only a warning is logged |
| `conflicts` | list of strings, or `true` | Versions you do not accept. `true`, together with `id`: your plugin does not start while that plugin is installed and enabled |

Every block needs one of `id`, `providers`, `entry` or `custom_event`. For `entry`, a plugin that has it and is on [standby](./runtime-model#start-on-demand) is started first. If something is missing, your plugin does not start, with the error `PLUGIN_DEPENDENCY_CHECK_FAILED` and the reason. To use the other plugin, see [Call another plugin](./sdk-reference#call-another-plugin).

## `[[plugin.entries]]`

Rarely needed. A block changes what N.E.K.O publishes about one entry, without a change in the code:

```toml
[[plugin.entries]]
id = "search"
description = "Search the user's notes by keyword."
timeout = 60
```

- `id` is the id of an existing entry, or the name of a plain method of the plugin class. Other plugins cannot call such a plain method. Give it [`@plugin_entry`](./entries) instead.
- You can set `name`, `description`, `input_schema`, `timeout`, `metadata`, `llm_result_fields`, `llm_result_schema`, `quick_action` and `quick_action_config`. They mean the same as in [`@plugin_entry`](./entries#options-of-plugin-entry). Keys you leave out keep the value from the decorator.
- If the decorator sets a `timeout` too, the shorter one applies.
- `output_schema`, `strict_output`, `permissions` and `persist` have no effect here. Set them on the decorator.
- The form `[plugin.entries.search]` has no effect. At most 1024 blocks are allowed.

## `[plugin.toolbar]`

The user can pin your plugin to the chat toolbar. This table recommends what a click on its button does:

```toml
[plugin.toolbar]
default_action = "entry"
entry_id = "new_note"
motif = "envelope-heart"
```

| Key | Type | Meaning |
|---|---|---|
| `default_action` | string | One of the values below. Default `"auto"` |
| `entry_id` | string | Only with `"entry"`, and required then. The entry must not have a required parameter. It does not need `@quick_action` |
| `motif` | string | Picture on the button |

| `default_action` | A click |
|---|---|
| `"auto"` | Does the first of the next three that the plugin has |
| `"quick_actions"` | Shows the plugin's [`@quick_action`](./decorators#quick-action) entries |
| `"panel"` | Opens its panel |
| `"toggle"` | Turns the plugin on or off |
| `"entry"` | Runs one entry |

The user's own choice always wins. If the plugin cannot do what you recommend, for example `"panel"` without a panel, the button behaves like `"auto"`. If one key or value is wrong, the whole table is ignored.

Motifs: `daimao`, `cat-bell`, `fish-cookie`, `yarn-ball`, `sleepy-cat`, `cat-teacup`, `cat-alarm`, `orbit-bridge`, `ears-hoops`, `heart-wings`, `crystal-wand`, `cloud-moon`, `crescent-lantern`, `sakura-blossom`, `ribbon`, `envelope-heart`, `paper-plane`, `four-leaf-clover`, `strawberry-cake`, `sunny-umbrella`, `music-note`, `retro-gamepad`, `cat-headphones`, `pocket-camera`, `star-loupe`, `magic-potion`, `paw`, `open-grimoire`, `hairpin`, `tail-star`.

## `[plugin.ui]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | bool | `true` | `false` hides every panel and guide declared below |
| `expose_legacy_static_panel` | bool | `true` | `false` hides the automatic panel of your [static page](./static-ui#register-a-static-page) |

Each `[[plugin.ui.panel]]`, `[[plugin.ui.guide]]` or `[[plugin.ui.docs]]` block adds one page:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `entry` | string | required | File inside the plugin folder. An HTML page must be in `static/`. With `mode = "service"`: a path of your service, default `"/"` |
| `id` | string | from the file name, else `"main"` | Id of the page |
| `title` | string, or `{ "$i18n" = "key", default = "..." }` | the `id` | Title shown to the user |
| `mode` | `"hosted-tsx"`, `"markdown"`, `"static"`, `"service"` | from the file extension: `.tsx`, `.md`, `.html` | How the page is shown. `"service"` only for a panel |
| `context` | string | the `id` | Which `@ui.context` provider gives the page its data |
| `permissions` | list of strings | panel: `state:read`, `config:read`, `action:call`. Others: `state:read` | What the page may do. Not the same as [`[permissions]`](#permissions) |

If you write `permissions`, your list replaces the default. `file:download` and `document:parse` are never on by default. `config:write`, `logs:read` and `runs:read`, and the keys `open_in`, `url`, `ui_path` and `available`, are accepted but have no effect. Examples: [Hosted UI](./hosted-ui).

## Data and settings

| Key | Type | Default | Meaning |
|---|---|---|---|
| `[plugin.store].enabled` | bool | `false` | Turns on [`self.store`](./storage#key-value-store) |
| `[plugin.database].enabled` | bool | `false` | Turns on [`self.db`](./storage#sqlite-database) |
| `[plugin.database].name` | string | `"plugin.db"` | File name of the database, without a folder |
| `[plugin.shared].reads` | list of strings | empty | Ids of the plugins whose [shared files](./storage#shared-files) you read |
| `[plugin.config_profiles].files` | table | none | Names of setting profiles and their TOML files. A profile overrides [settings](./storage#settings). It must not contain `[plugin]` |
| `[plugin.config_profiles].active` | string | none | The profile in use |
| `[plugin_state].backend` | `"file"`, `"memory"`, `"off"` | `"off"` | Where the [saved attributes](./storage#state-kept-across-a-freeze) are kept |
| `[plugin_state].persist_mode` | `"auto"`, `"manual"`, `"off"` | class attribute `__persist_mode__`, else `"off"` | Save after every entry call, only after entries with `persist=True`, or not after calls |

Any other `backend` makes the plugin fail to start. Any other `persist_mode` is ignored at run time. `neko-plugin check` reports it as an error in `plugin.toml`, but not in `config.example.toml`.

## `[plugin.models.<usage>]`

One table for each purpose your plugin calls an AI model for. The user can pick a model for each. `<usage>` is a name you choose: a lowercase letter, then `a-z`, `0-9`, `_`, at most 64 characters.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `label` | string | required | Name shown to the user, at most 256 characters |
| `description` | string | empty | Explanation for the user, at most 2048 characters |
| `required` | bool | `true` | Whether the plugin needs it to work |
| `capabilities` | list of strings | `["text"]` | What the model must be able to do: `text`, `image_input`, `tool_calling`, `streaming` |

Any other key is an error. Declare the permission `plugin_sdk.models:invoke` too. How to call the model: [Models](./models).

## `[plugin.service]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | bool | `false` | The plugin serves HTTP from its own process |
| `websocket` | bool | `false` | Allow WebSocket connections too |

Declare the permission `system.network:listen` under `require` too. See [Local HTTP service](./static-ui#local-http-service).

## `[plugin.safety]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `sync_call_in_handler` | `"warn"`, `"reject"` | `"warn"` | A blocking SDK call on the event loop logs a warning, or raises `RuntimeError` |

## `[plugin_runtime]`

Put this table in `config.example.toml`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | bool | `true` | `false`: the plugin is disabled until the user starts it |
| `auto_start` | bool | `false` | Start together with N.E.K.O. See below |
| `timeout` | number above 0, at most 300 | `10` | Seconds the plugin may take to [start](./runtime-model#timeouts) |
| `startup_failure` | `"warn"`, `"fail"`, `"ignore"` | `"warn"` | When the `startup` handler raises: keep running and mark the start as degraded, stop, or only log it |
| `activation` | `"always"`, `"on_demand"` | `"always"` | `"on_demand"`: start only when an entry is called. Ignored for many plugins, for example with a TSX panel or a chat tool. See [Start on demand](./runtime-model#start-on-demand) |
| `idle_freeze_seconds` | integer, 10 to 86400 | none | Only with `"on_demand"`: stop again after this many idle seconds. Without it the plugin keeps running |
| `isolation` | `"auto"`, `"dedicated"` | `"auto"` | Same as in [`[plugin]`](#plugin). `"dedicated"` in one of the two wins |

`enabled` and `auto_start` are only suggestions: what the user chose wins. After an installation the plugin does not start by itself, whatever you write here. The user switches that on with **Use this plugin** or **More > Start with N.E.K.O**. The choice survives updates and is forgotten when the plugin is uninstalled.

## `[permissions]`

```toml
[permissions.require]
"system.network:connect" = { reason = "Look up the weather", hosts = ["api.example.com"] }

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = { reason = "Use your home city for the forecast" }
```

| Key of one permission | Type | Default | Meaning |
|---|---|---|---|
| `reason` | string, or a table of language to text | required | Shown to the user |
| `hosts` | list of strings | none | Only for `system.network:connect`. Shown to the user |
| `background` | bool | `false` | Only under `ask`: also used while the user is not using the plugin |
| `background_reason` | like `reason` | required with `background = true` | Why |

All permission ids, and what the user sees: [Permissions](./permissions).

## `[adapter]`

Only for `type = "adapter"`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `mode` | `"gateway"` | none | For information only. You can leave it out |
| `priority` | integer | `0` | Adapters start before other plugins, the smallest number first |

## Your own tables

Every table that is not listed above is yours, for your own settings. Put the defaults in `config.example.toml`:

```toml
[notes]
max_per_page = 20
```

```python
max_per_page = await self.config.get_int("notes.max_per_page", default=20)
```

To give the user a form with labels and limits for these settings, see [Settings form](./storage#settings-form).
