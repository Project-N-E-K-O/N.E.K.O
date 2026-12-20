# Plugin tests

Tests of the plugin host, the SDK, the CLI, and the built-in plugins. A plugin
of your own is tested in its own `tests/` folder with `neko-plugin check -r`
([CLI reference](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/cli-reference.md#run-the-tests)).

## Run

Run the file you changed something for:

```bash
uv run pytest plugin/tests/unit/core/test_entry_executor.py -q
```

Run everything, as CI does on Linux:

```bash
uv run pytest plugin/tests -n auto --dist loadfile -q
```

CI runs the same suite on Windows with `-n 4`. A test that hangs is ended after
300 seconds.

Without a path, `pytest -c plugin/tests/pytest.ini` collects only the folders in
its `testpaths`, not the whole directory.

## Where things are

| Folder | Tests |
| --- | --- |
| `unit/server/` | the plugin server: lifecycle, config, install, market, permissions, model gateway, routes |
| `unit/core/` | the process side: entry execution, import rules, control requests, shared worker, state |
| `unit/sdk/plugin/`, `unit/sdk/shared/`, `unit/sdk/adapter/` | the public facades and what they are built from |
| `unit/plugins/` | built-in plugins |
| `unit/runs/`, `unit/utils/` | runs and helpers |
| `unit/` (files) | CLI commands, agent guides, message plane, conversations, market workflows |
| `integration/` | in-process HTTP tests (`httpx` with `ASGITransport`) and tests that start real plugin processes |
| `property/` | property-based tests |
| `fixtures/` | plugins and packages the tests use |

Which test belongs to which part of the host: the test map in
`.agent/skills/plugin-host-pitfalls/SKILL.md`.

## Where a new test goes

- The folder follows the module under test: `plugin.server.*` in `unit/server/`,
  `plugin.core.*` in `unit/core/`, the SDK in `unit/sdk/`.
- A unit test starts no server, no process, and no network connection. A test
  that does belongs in `integration/`.
- SDK tests do not use server fixtures.
- A test that crosses several parts goes to the part it enters first. Say so in
  its docstring.

## Good to know

- `conftest.py` points every storage root at a temporary folder before any
  product module is imported. Do not run with `--noconftest`: the tests would
  then write into your real N.E.K.O data.
- The app fixture replaces the admin check, so route tests do not test
  authentication. That is covered by the `*_mutation_auth` tests.
- There are no browser tests here. The marker `plugin_e2e` is skipped unless you
  pass `--run-plugin-e2e`.
- `test_neko_plugin_agent_guides.py` and `test_neko_plugin_agent_error_texts.py`
  check the text of the agent guides. Run them after you edit
  `.agent/skills/neko-plugin/` or the templates in
  `plugin/neko_plugin_cli/templates/agent_guides/`.
