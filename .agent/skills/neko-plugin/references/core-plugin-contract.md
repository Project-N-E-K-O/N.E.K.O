# Core Plugin Contract

Identity, `plugin.toml`, entries, routers, i18n, and UI modes. `<plugin_dir>`
is the folder holding the plugin's `plugin.toml`.

Full pages: [plugin.toml](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/plugin-toml.md),
[Entries](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/entries.md),
[Routers](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/router.md),
[Permissions](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/permissions.md).

## Identity Lock

Settle `plugin_id` before you implement. Five things name the plugin and must
agree. For the id `city_weather`:

| What | Value |
|---|---|
| folder name | `city_weather` |
| `[plugin].id` | `city_weather` |
| `[plugin].name`, shown to the user | `City Weather` |
| main class | `CityWeatherPlugin`: the id in PascalCase plus `Plugin` |
| `[plugin].entry` | `plugin.plugins.city_weather:CityWeatherPlugin` |

- The id matches `^[a-z][a-z0-9_]*$`. Do not end it with `_plugin`: the class
  would become `...PluginPlugin`.
- Keep the entry `neko-plugin init` writes, also for a plugin outside a checkout.

The id is permanent once published: the user's data, settings, and the Market
listing hang off it. If several ids are plausible, ask; otherwise derive one and
show the Identity Lock before you implement.

## Plugin Directory

`neko-plugin init` creates:

```text
<plugin_dir>/
├── plugin.toml           # identity, UI, permissions
├── config.example.toml   # [plugin_runtime]; add the default settings here
├── __init__.py
├── pyproject.toml        # Python packages
├── README.md
├── ruff.toml
├── tests/test_smoke.py
├── .gitignore
├── .vscode/
├── .github/workflows/    # verify.yml, release.yml (Market CI)
├── AGENTS.md, CLAUDE.md  # agent guides
└── .agents/skills/neko-plugin/
```

Do not delete `README.md`, `tests/test_smoke.py`, `.vscode/`, `.gitignore`, or
`.github/workflows/`: the release check requires them.

Add only what the plugin needs: `DESIGN.md`, `i18n/`, `ui/`, `docs/`, `static/`,
Python modules. `vendor/` is generated and never committed. Nothing outside
`<plugin_dir>` ships with the plugin.

## Manifest

`plugin.toml` needs `[plugin]` with `id`, `name`, `version` (`x.y.z`), and
`entry`.

- `type` is `plugin` (default) or `adapter`. `type = "extension"` was removed;
  see the [migration guide](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/migration-v0.9.md).
- Write `description` and a one-line `short_description` in the words users say.
  The Agent chooses plugins by them.
- `passive = true` hides the plugin from the Agent. It does not stop it.
- Booleans are TOML booleans, not strings. `keywords` is a list of strings.
- `[plugin].dependencies` lists other N.E.K.O plugins, not Python packages.

Default settings live in `config.example.toml`: `[plugin_runtime]` and tables of
your own, with any name except `plugin`, `plugin_runtime`, `plugin_state`, and
`permissions`. The file must not contain `[plugin]`.

- It is copied to the user's settings once, before the first start. A default you
  change later does not reach existing users. Always pass a default in code too.
- On your own machine the old copy stays as well. Change the value in the app, or
  delete the copy: `config/plugin.toml` in the plugin's data folder.
- The same tables in `plugin.toml` still work, but `check` warns.
- `config.schema.json` beside `plugin.toml` gives the settings form in the app
  its labels, help texts, and limits
  ([Settings form](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/storage.md#settings-form)).

| `[plugin_runtime]` key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false`: switched off until the user starts it |
| `auto_start` | `false` | `true`: starts together with N.E.K.O |
| `timeout` | `10` | seconds for the whole start, above 0, at most 300 |
| `startup_failure` | `warn` | when `startup` raises: `warn` and `ignore` keep the plugin running, `fail` stops it |
| `isolation` | `auto` | `dedicated`: always an own process |
| `activation`, `idle_freeze_seconds` | `always`, none | start on demand (`runtime-model.md`) |

`enabled` and `auto_start` are only suggestions: the user's choice wins. After an
installation no plugin starts by itself until the user switches it on.

## Permissions

Declare what the code uses. `check` scans the source and compares:

```toml
[permissions.require]
"system.network:connect" = { reason = "Calls the weather service", hosts = ["api.example.com"] }

[permissions.ask."plugin_sdk.main_agent.messages:push"]
reason = "Tells you when it will rain"
background = true
background_reason = "Rain comes while you do other things"
```

- `require`: the plugin cannot work without it. `ask`: one feature needs it. Put
  `system.env:read` and `system.network:listen` under `require`.
- `reason` is mandatory and shown to the user. Write it for a non-developer.
- Under `ask`, a use in a timer, at startup, in an event callback, or on a thread
  also needs `background = true` and a `background_reason`.
- Ids: `plugin_sdk.main_agent.memory:read`,
  `plugin_sdk.main_agent.conversations:read`,
  `plugin_sdk.main_agent.messages:push`, `plugin_sdk.models:invoke`,
  `system.network:connect`, `system.network:listen`, `system.fs:read`,
  `system.fs:write`, `system.process:spawn`, `system.env:read`.
- With a `[permissions]` table, a clear use that is not declared, such as
  `subprocess.run`, is an error in `check`. Without the table it is a warning
  today. `init` does not write the table: add it when the plugin starts to use
  something.
- Calls through `self` (`push_message`, `ctx.models`) and file access give only a
  warning, and code in `vendor/` is not read. A clean `check` does not prove that
  the list is complete.
- The plugin's own data, cache, store, and settings need no permission.
- Uses are recorded today; almost none are refused yet. Handle a refusal
  anyway. SDK calls give a `PermissionDeniedError` (code
  `PLUGIN_PERMISSION_DENIED`); network, files, and programs raise
  `SystemPermissionDeniedError`, which is a `PermissionError`. Skip a feature
  only when `self.ctx.permissions.get("<id>").status` is `"denied"`; on
  `"undecided"`, go ahead.

## I18n

Ship at least `zh-CN` and `en`. N.E.K.O shows each string in the user's
language; text written in one language stays in that language for everyone.

```toml
[plugin.i18n]
default_locale = "en"
locales_dir = "i18n"
```

`i18n/en.json` and `i18n/zh-CN.json` are flat maps with the same keys.
`plugin.name`, `plugin.description`, and `plugin.short_description` translate
the plugin's card.

- Registered strings (entry names, descriptions, schema labels, UI action
  labels and questions): `tr("key", default="...")`.
- Strings built at run time: `self.i18n.t("key", default="...", **params)`. It
  does **not** follow the user's language: without `locale=` it uses
  `default_locale`.
- TSX: `props.t("key", { defaultValue: "..." })`, same files.

## Entries

```python
import httpx
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry, tr
from pydantic import BaseModel, Field


class SearchParams(BaseModel):
    query: str = Field(..., min_length=1, description="Words to search for")
    limit: int = Field(default=5, ge=1, le=20, description="How many results")


class SearchReply(BaseModel):
    summary: str
    count: int
    items: list[dict]


@neko_plugin
class SearchPlugin(NekoPluginBase):
    @plugin_entry(
        id="search",
        name=tr("entries.search.name", default="Search"),
        description=tr("entries.search.description", default="Search the catalog."),
        params=SearchParams,  # checked before the call
        llm_result_fields=["summary"],  # all the AI reads
        timeout=30,
    )
    async def search(self, params: SearchParams) -> SearchReply:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    "https://api.example.com/search", params={"q": params.query, "n": params.limit}
                )
                response.raise_for_status()
                items = response.json()["items"]
        except httpx.HTTPError as exc:
            self.logger.warning("search failed: %s", type(exc).__name__)
            return Err(SdkError("the catalog did not answer"))
        titles = "; ".join(str(item.get("title", "")) for item in items[:5])
        return Ok(SearchReply(summary=f"{len(items)} results: {titles}", count=len(items), items=items))
```

It needs `httpx` in `pyproject.toml` and `system.network:connect` in
`[permissions]`.

- **`async def`** always. A sync handler fails when it is called.
- **Declare every callable method** with `@plugin_entry`. Calling an undeclared
  public method by name still works with a log warning and will be refused in a
  later version. Names starting with `_` are never entries.
- **`params=Model`** validates the input and passes the instance. Invalid input
  fails before your code runs. A bare `input_schema` is published, not checked,
  and cannot be combined with `params`. Without a model, an argument the handler
  does not declare raises `TypeError`; models do invent arguments, so take
  `**_` there.
- **Plain parameters** are described with `Annotated[str, "what it is"]`.
  `Annotated[str, Field(...)]` is ignored in a signature.
- **`_ctx`** (`lanlan_name`, `run_id`, `conversation_id`, ...): declare
  `_ctx: dict | None = None` to get it. Otherwise it is dropped, or lands in
  `**_`. It can be missing. Never log it.
- **`Ok` / `Err`**: an `Err` and an uncaught exception both reach the caller as
  a failed call with that message. The `code` of your `SdkError` is lost. Keep
  the message short and free of secrets.
- **Data** is a dict of text, numbers, booleans, `None`, lists, dicts, and
  Pydantic models. A `tuple` or a `set` inside makes the call fail.
- **What the AI reads**: only the top-level keys in `llm_result_fields`. Text,
  numbers, and booleans are shown; a list becomes a count; a dict is dropped;
  the whole text is cut at 200 tokens. So put one finished sentence into a text
  field and list that field. Without `llm_result_fields`, a Pydantic return
  annotation shows the model's required fields, and a plain dict shows only
  `reply` if it has that key. Otherwise the AI learns nothing but "done".
- **Output contract**: with `-> Model`, the value in `Ok` is checked. A mismatch
  logs a warning, or fails the call with `PLUGIN_OUTPUT_SCHEMA_VIOLATION` when
  `strict_output=True`. Return the model instance, not a dumped dict. An
  explicit `output_schema` is published only.
- **Entry ids** are unique in the plugin. A duplicate silently replaces the other
  entry; `check` warns.

How the Agent finds an entry:

- It sees plugins that are running or on standby, except `passive` ones and
  forge projects marked "In development".
- Per entry it sees the id, the `description`, and the first eight arguments
  with type, up to 12 `enum` values, `required`, and the argument's description
  cut at 80 tokens. Describe every argument.
- When all plugins together are too long, a keyword search and a small model
  shorten the list first, from `short_description`, descriptions, and
  `keywords`.
- `metadata={"agent_hidden": True}` hides an entry from it.

An entry is for work the user asks for. A tool the character calls herself in
the middle of a conversation is an `@llm_tool`
(`plugin-system-surface-map.md`).

## Routers

A `PluginRouter` splits one plugin's code into files; it is the same plugin with
the same permissions. Use it from about five entries on.

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, PluginRouter, neko_plugin, plugin_entry


class SearchRouter(PluginRouter):
    @plugin_entry(id="search", description="Search the catalog.")
    async def search(self, query: str, **_):
        self.logger.info("query length: %d", len(query))
        return Ok({"reply": "nothing found"})


@neko_plugin
class MyPlugin(NekoPluginBase):
    __routers__ = [SearchRouter]

    def __init__(self, ctx):
        super().__init__(ctx)
        for router_class in self.__routers__:
            self.include_router(router_class())
```

- Do both: list the class in `__routers__` **and** call `include_router`.
  Without the list, the entries run, but the app, the Agent, and panels do not
  see them.
- Do not use `prefix` with `__routers__`. Write the namespace into the ids.
- Inside a router, use `self.ctx` or `self.main_plugin` for `push_message`,
  `finish`, `run_update`, and paths. They are not available in the router's
  `__init__`.
- `@llm_tool` and `@ui.context` on a router method are ignored without a
  message: put them on the main class. Keep `@lifecycle` hooks there too.
  `@ui.action` and `@timer_interval` work on a router.
- One id twice in a router, also for an entry and a timer, is an
  `EntryConflictError`: no router entry of the plugin works, and the log says
  `Failed to collect entries`. Across the main class and routers, the main class
  wins.
- `on_mount` and `on_unmount` are never called. `add_entry` does not show up in
  the app; use `self.main_plugin.register_dynamic_entry(...)`.
- `[[plugin.entries]]` in `plugin.toml` can shorten an entry's timeout, not
  raise it.

## Accepted but Never Called

`@message`, `@hook`, `before_entry`, `after_entry`, `around_entry`,
`replace_entry`, and `@lifecycle(id="reload")` load without an error, and
nothing ever runs them. To react to what people say, watch
`self.bus.conversations_v2` (`plugin-system-surface-map.md`).

## Package Type

- `plugin`: the default. Entries, background work, timers, UI, state, external
  APIs and devices.
- `adapter`: only to bridge an external protocol or request stream into plugin
  calls (`plugin.sdk.adapter`). Calling an external service does not make an
  adapter.

## UI Surfaces

Kind is placement: `[[plugin.ui.panel]]` (dashboard, settings),
`[[plugin.ui.guide]]` (quickstart), `[[plugin.ui.docs]]`. Mode is rendering and
follows the entry file's suffix:

| Mode | Entry | Use |
|---|---|---|
| `hosted-tsx` | `ui/panel.tsx` | default for new interactive UI |
| `markdown` | `docs/quickstart.md` | read-only text |
| `static` | `static/index.html` | an own HTML page |
| `service` (write it out) | a route such as `/` | a page served by your own `[plugin.service]` web app; panels only |

Permissions of a surface (not the `[permissions]` table above): `state:read`,
`config:read`, `action:call`, `document:parse`, and `file:download` (static and
service panels) have an effect; `config:write`, `logs:read`, and `runs:read` are
accepted and do nothing. Authoring: `hosted-ui-authoring.md`; components:
`hosted-ui-api.md`.
