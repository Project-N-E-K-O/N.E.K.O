# Plugin Checks and Tests

What each check covers, what it misses, and how to test a plugin. Commands and
their order are in `plugin-cli-and-debugging.md`.

Full page: [CLI reference](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/cli-reference.md).

## What `check` Looks At

`check` reads the source and never runs it.

- `plugin.toml`: required fields, types, known keys (an unknown key is a
  warning), UI surfaces and their entry files, permissions, model usages,
  service, store, i18n, dependencies.
- `config.example.toml`: no `[plugin]`, valid `[plugin_runtime]`.
- The entry module and class exist and the class has `@neko_plugin`.
- `@plugin_entry`: ids, duplicate ids, shape of a literal schema, options that
  cannot be combined. `@lifecycle`: a known id. `@timer_interval`: an `id` and a
  literal integer `seconds` above 0.
- Permissions: what the code uses against `[permissions]`
  (`core-plugin-contract.md`).
- Python syntax, symbolic links, old `push_message` arguments.
- `requirements.txt` is an error. Declared packages need a `vendor/` that holds
  them.
- `README.md`, `tests/test_smoke.py`, `.vscode/settings.json`,
  `.vscode/tasks.json`, `.github/workflows/verify.yml`, `.gitignore`: a warning
  when missing, an error with `--strict` and in `check -r`.

`check -r` is strict and adds the tests, the package build, and the hash check.

## Hints That Never Fail the Check

Plain `check` also prints two groups. They do not change the exit code.

- `[ADVISORY]`: code that breaks a hard constraint, with its number: `print`,
  host imports, `eval`/`exec`, `pickle`, `shell=True`, `verify=False`, and
  blocking calls in an `async def`. Fix them.
- `[RUNTIME-HINT]`: how the plugin will be run. Nothing is wrong.

| Hint | Meaning |
|---|---|
| `DEV_CANDIDATE_ON_DEMAND` | it only answers calls, so it could use `activation = "on_demand"` |
| `DEV_IDLE_WAKEUP_HINT` | it has timers or background work and no `can_freeze`; this matters only with `on_demand` |
| `DEV_BLOCKED_FROM_SHARED_*` | why it gets its own process |

Both are explained in `runtime-model.md`.

## Blind Spots

- A sync entry, a sync `@llm_tool`, or a sync `startup` passes `check` and fails
  when it is called.
- Uses of `push_message`, models, and files that are missing in `[permissions]`
  give only a warning.
- `@llm_tool`, UI decorators, adapter decorators, and the bodies of handlers are
  not checked.
- Hosted TSX is not compiled or type-checked. See `hosted-ui-authoring.md`,
  Validation.
- Work at module top level runs on import even with `auto_start = false`.

## Tests

Tests live in `<plugin_dir>/tests/`; the scaffold has `tests/test_smoke.py`.
Run them with `check -r`. It uses pytest from N.E.K.O's own environment and
makes `plugin.plugins.<plugin_id>` importable. `pytest` or `uv run pytest` in a
standalone plugin folder does not work: N.E.K.O is not on the import path.

Write tests that need no running N.E.K.O:

- Keep the logic in plain functions and test those
  (`from plugin.plugins.<plugin_id>.client import parse_reply`).
- For code that reads permissions, use `FakePermissions` from
  `plugin.sdk.plugin`.
- No real user data, API keys, or live services. Write only to the `tmp_path` of
  pytest and use made-up data.
- To test a method of the plugin object, pass a stand-in `ctx`: a class with
  `plugin_id`, `logger = None`, `config_path`, and what else the code uses. First
  set `NEKO_STORAGE_SELECTED_ROOT` to `tmp_path` with `monkeypatch.setenv`. A
  test that writes to the user's real N.E.K.O data fails, unless the plugin is
  kept inside that data folder: then nothing stops the write.
- `check -r`, `precheck`, and GitHub put the plugin's own `vendor/` on the import
  path. Plain `pytest` does not.
