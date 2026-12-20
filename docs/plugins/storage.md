# Settings, data and files

Where a plugin keeps what the user sets, what it remembers, and the files it writes. Read this before you save anything: the plugin's code folder is replaced on every update.

A plugin that remembers one value across restarts:

```toml
# plugin.toml
[plugin.store]
enabled = true
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, unwrap


@neko_plugin
class FavoriteCityPlugin(NekoPluginBase):
    @plugin_entry(id="remember_city", description="Remember the user's favorite city.")
    async def remember_city(self, city: str, **_):
        unwrap(await self.store.set("favorite_city", city))
        return Ok({"saved": True})

    @plugin_entry(
        id="favorite_city",
        description="Tell the user's favorite city.",
        llm_result_fields=["city"],
    )
    async def favorite_city(self, **_):
        city = unwrap(await self.store.get("favorite_city", default="not set yet"))
        return Ok({"city": city})
```

`unwrap()` takes the value out of the result, or raises the error. `llm_result_fields` names what the AI may read, see [Controlling what the AI sees](./entries#controlling-what-the-ai-sees).

## Which one to use

| You want to keep | Use | Switch it on with |
| --- | --- | --- |
| Values the user sets | [`self.config`](#settings) | A table of your own in `config.example.toml` |
| A few values the plugin changes itself | [`self.store`](#key-value-store) | `[plugin.store]` |
| Many records that you search or sort | [`self.db`](#sqlite-database) | `[plugin.database]` |
| Your own files | [`self.data_path()`](#files) | Nothing |
| Files you can create again | [`self.cache_path()`](#files) | Nothing |
| Files another plugin reads | [`self.shared_path()`](#shared-files) | Nothing. The reader declares `[plugin.shared]` |
| A few attributes, when the plugin is stopped to save memory | [`__freezable__`](#state-kept-across-a-freeze) | `[plugin_state]` |

Only one of these needs a [permission](./permissions): reading another plugin's shared files needs `system.fs:read`.

## Settings

Settings are values the user may change. Put them in a table of your own, with any name except `plugin`, `plugin_runtime`, `plugin_state`, `adapter` and `permissions`. The defaults go into `config.example.toml` beside `plugin.toml`:

```toml
# config.example.toml
[plugin_runtime]
enabled = true
auto_start = false

[notes]
max_per_page = 20
auto_classify = true
```

Read them by path:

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
        description="Tell how many notes fit on one page.",
        llm_result_fields=["max_per_page"],
    )
    async def page_size(self, **_):
        return Ok({"max_per_page": self.max_per_page})
```

The user changes settings on the plugin's own page, under **Settings**. After **Save**, a running plugin still has the old values. They arrive in one of two ways:

- **Save and reload**, or **Reload now**, restarts the plugin.
- **Hot Update** sends the new values to the running plugin and calls your [`config_change`](./decorators#when-settings-change) handler. Without that handler, the page still asks the user to reload.

### Where a value comes from

Three layers are merged. A later one wins:

1. `plugin.toml`
2. The user's copy, `config/plugin.toml` in the plugin's [data folder](#files)
3. The active profile, a second file with only the changed values. **Save** on the plugin's page writes here

The user's copy is made once, before the first start, from `config.example.toml`. Without that file it is made from `plugin.toml`. Afterwards N.E.K.O never overwrites it. So:

- A new default in `config.example.toml` does not reach people who already have the plugin. Always pass a `default` in code too.
- While you develop, an edited `config.example.toml` seems to do nothing. Delete the `config` folder in your plugin's [data folder](#files) and reload the plugin. This also removes what you saved on the plugin's page.
- `[plugin]` and `[permissions]` always come from `plugin.toml`. `[permissions]` is not part of what `self.config` returns.

### Methods of `self.config`

All are `async`. They return the plain value, not a `Result`. When something goes wrong they raise `SdkError`. Each takes `timeout=` (5 seconds by default, 10 for changes to profiles).

| Call | What it does |
| --- | --- |
| `get(path, default=None)` | The value at a dotted path such as `"notes.max_per_page"`. The default if the path does not exist |
| `get_bool`, `get_int`, `get_str` (same arguments) | The same, and raise if the value has another type. `get_int` refuses `1.5` |
| `require(path)` | The value. Raises if the path does not exist |
| `dump()` | Everything, as a dict |
| `update({"notes": {"max_per_page": 50}})` | Merges a change into the user's copy |
| `set("notes.max_per_page", 50)` | Writes one value. A dict replaces the whole table |
| `base_dump()`, `base_get(path, default=None)` | The user's copy, without the profile |
| `profile_list()`, `profile_active()`, `profile_get(name)`, `profile_effective(name)`, `profile_state()` | Read profiles |
| `profile_create(name, initial=None, make_active=False)`, `profile_update(name, patch)`, `profile_delete(name)`, `profile_activate(name)`, `profile_ensure_active(name, initial=None)` | Change profiles |

`update()` and `set()` do not call `config_change`. They also lose against the profile: if the user has saved the same setting on the plugin's page, your new value has no effect. Keep a value that the plugin changes itself in the [store](#key-value-store).

The values are written to a TOML file. TOML has no empty value, so `None` raises an error.

Settings are stored as plain text, passwords and API keys included.

`PluginSettings` and `SettingsField` are only a Pydantic base class for your own use. N.E.K.O never fills them in and builds no form from them.

## Settings form

The **Settings** section shows a form for every plugin. Without help from you it shows the raw key names and guesses the controls from the current values. Put a `config.schema.json` beside `plugin.toml` to give fields a name, a help text, limits and translations:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
    "notes": {
      "type": "object",
      "title": "Notes",
      "properties": {
        "max_per_page": {
          "type": "integer",
          "title": "Notes per page",
          "x-title-i18n": { "en": "Notes per page", "zh-CN": "每页笔记数量" },
          "description": "How many notes fit on one page.",
          "minimum": 1,
          "maximum": 100,
          "default": 20
        },
        "sort_order": {
          "type": "string",
          "title": "Sort order",
          "enum": ["newest", "oldest"]
        },
        "api_key": {
          "type": "string",
          "title": "API key",
          "writeOnly": true
        }
      }
    }
  }
}
```

| Keyword | Effect on the form |
| --- | --- |
| `type` | One of `string`, `number`, `integer`, `boolean`, `object`, `array`. Chooses the control |
| `title`, `description` | Label and help text. The raw key stays visible beside the label |
| `x-title-i18n`, `x-description-i18n` | The same per language. Order: the user's language, its base language, `en-US`, `en`, the first text in the map, then `title` or `description` |
| `properties` | The fields of an object. A field that has no value yet is shown and is written only when the user edits it |
| `additionalProperties` | A schema for the values of keys you cannot know in advance |
| `items` | One schema for all elements of an array |
| `enum` | A dropdown. Strings, numbers or booleans, at least one |
| `minimum`, `maximum` | Limits of a number field |
| `maxLength` | Limit of a text field |
| `readOnly` | The user cannot edit the field or anything inside it |
| `writeOnly` | Only with `type: "string"`. A password field. It hides the value on screen; the file still holds plain text |
| `default` | The first value when the user adds a field or an array element. It is not the default of the setting |

The form is for display. It does not check what you read: `required`, `pattern`, `$ref`, `oneOf` and the like have no effect, and a user can edit the file by hand. Check the values in your code.

The file must be UTF-8 JSON with `"type": "object"` at the top, at most 256 KiB and 32 levels deep. If it is broken, the page shows a warning and the plain form. If your package has an [`include` list](./cli-reference#what-goes-into-a-package), add the file to it.

## Key-value store

```toml
[plugin.store]
enabled = true
```

```python
unwrap(await self.store.set("last_run", {"at": "2026-01-31", "count": 3}))
last_run = unwrap(await self.store.get("last_run", default={}))
```

All methods are `async` and return a [`Result`](./sdk-reference#which-calls-raise).

| Method | `Ok` value |
| --- | --- |
| `get(key, default=None)` | The value, or the default |
| `set(key, value)` | `None` |
| `delete(key)` | `True` if the key existed |
| `exists(key)` | `True` or `False` |
| `keys(prefix="")` | Sorted list of keys. The prefix ignores the case of `a` to `z` |
| `count()` | Number of keys |
| `dump()` | All values as a dict |
| `clear()` | Number of deleted keys |

- A key is a non-empty string.
- A value is what JSON can hold: `None`, `str`, `int`, `float`, `bool`, `list`, and `dict` with string keys. A `tuple`, `set` or `datetime` gives `Err`.
- **Without `[plugin.store]` nothing is saved and nothing fails.** `set()` still returns `Ok`, and `get()` returns the default. If your values vanish, check this first.

## SQLite database

```toml
[plugin.database]
enabled = true
name = "plugin.db"   # optional; with a folder in it the plugin does not start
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

    @plugin_entry(id="add_note", description="Save a note with the given title.")
    async def add_note(self, title: str, **_):
        async with unwrap(await self.db.session()) as session:
            await session.execute("INSERT INTO notes (title) VALUES (?)", (title,))
            await session.commit()
        return Ok({"saved": True})

    @plugin_entry(
        id="find_notes",
        description="Find saved notes by a word in the title.",
        llm_result_fields=["titles"],
    )
    async def find_notes(self, word: str, **_):
        async with unwrap(await self.db.session()) as session:
            cursor = await session.execute(
                "SELECT title FROM notes WHERE title LIKE ? ORDER BY id DESC LIMIT 20",
                (f"%{word}%",),
            )
            rows = cursor.fetchall()
        return Ok({"titles": "; ".join(row["title"] for row in rows) or "No notes found."})
```

- `session()` returns a `Result`. It is `Err` when the database is not enabled.
- `execute()` runs one statement and returns a normal `sqlite3` cursor. `commit()` and `rollback()` are `async` too. They raise `sqlite3.Error` when SQL fails.
- **Call `commit()`.** Leaving the `async with` block closes the connection, and changes you did not commit are lost.
- Always pass values as parameters (`?`), never with string formatting.
- `self.db.kv` has the methods of the [store](#key-value-store) except `dump()`, and keeps its values in this database file. Like the store, it saves nothing and reports nothing when the database is not enabled.

## Files

| Call or attribute | Folder | For |
| --- | --- | --- |
| `self.data_path("a", "b.json")` | `<data root>/plugins/<plugin id>/data/` | Files you must not lose |
| `self.cache_path("preview.png")` | `<data root>/plugins/<plugin id>/cache/` | Files you can create again |
| `self.plugin_dir` | The plugin's code folder | Reading files you ship. Never write here |
| `self.storage_dir` | `<data root>/plugins/<plugin id>/` | The folder that holds `config/`, `data/` and `cache/` |
| `self.runtime_config_path` | `config/plugin.toml` in that folder | The user's copy of the settings |

The methods only build a path. Create the folder yourself. Reading and writing files blocks the event loop, so do it in a thread:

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

`data_path()` and `cache_path()` do not stop `..` in a name. Never pass text from the user or from a model as a file name without checking it.

Put plain files and folders there, no links. A symbolic link or junction (a virtual environment, `node_modules`) makes it impossible for the user to move the data folder.

Unless the user moved it, the data root is:

| System | Folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\N.E.K.O` |
| macOS | `~/Library/Application Support/N.E.K.O` |
| Linux | `~/.local/share/N.E.K.O` |

Settings, data and cache survive an update, a downgrade, and uninstalling the plugin. They belong to the plugin `id`: with a new `id` the plugin starts empty.

## Shared files

Every plugin can publish files for other plugins to read. The plugin that owns them writes:

```python
cities = self.shared_path("cities.json")
cities.parent.mkdir(parents=True, exist_ok=True)
cities.write_text('["Kyoto"]', encoding="utf-8")
```

The plugin that reads names the owner in its `plugin.toml`:

```toml
[plugin.shared]
reads = ["weather"]
```

```python
cities = self.shared_path_of("weather", "cities.json")
```

The folder is `<data root>/plugin_shared/<plugin id>/`. Some characters of the id are written differently there, so always take the path from these methods.

Both raise `SdkError`. Read its `code`:

| `code` | Meaning |
| --- | --- |
| `shared_not_declared` | The other plugin's id is missing in `[plugin.shared] reads` |
| `shared_bad_path` | The path leads out of the shared folder, for example with `..` |

- This is an agreement, not protection. Any plugin can read and change these files. Never put secrets here, and treat another plugin's files as read-only.
- The files stay when the plugin that wrote them is uninstalled.
- The file may not exist yet. Check before you read.
- As in your own folders: no symbolic links and no junctions.

## State kept across a freeze

A plugin that [starts on demand](./runtime-model#start-on-demand) can be stopped while nobody uses it. That is called a freeze. Everything in memory is lost, except the attributes you list in `__freezable__`:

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
        description="Count one further and tell the number.",
        llm_result_fields=["count"],
    )
    async def count_up(self, **_):
        self.count += 1
        return Ok({"count": self.count})
```

N.E.K.O writes the saved values back after `__init__` and before your `startup` handler. Do not reset them in `startup`.

| Key | Value | Effect |
| --- | --- | --- |
| `backend` | `"file"` | Saved in the plugin's data folder |
| | `"memory"` | Kept only while the process runs, so it does not survive a freeze or a restart |
| | `"off"` (default) | Nothing is saved, whatever else you set |
| `persist_mode` | `"auto"` | Saved after every call of an entry or a chat tool that returns, also when it returns `Err` |
| | `"manual"` | Saved only after entries with `@plugin_entry(persist=True)` |
| | `"off"` (default) | Not saved after calls |

- With any `persist_mode` the state is also saved at a freeze. `"auto"` helps after a crash or a restart too.
- The saved state is deleted as soon as it has been restored. It is written again at the next save. If the plugin stops before that, the values are gone.
- `@plugin_entry(persist=False)` skips the save for one entry in `"auto"` mode. `persist` has no effect when the mode is `"off"`.
- A call that raises or times out saves nothing. Neither does a timer.
- The class attribute `__persist_mode__` sets the mode when `persist_mode` is missing in the configuration.
- Any other value of `backend` stops the plugin from starting.
- You can list attributes whose values JSON can hold, and also `datetime`, `date`, `timedelta`, `set`, `frozenset`, `Path` and `Enum`. A `tuple` comes back as a `list`. One value that cannot be saved makes the whole save fail, with a warning in the plugin log.

This is for small working state. Use the [store](#key-value-store) for anything the user would miss.
