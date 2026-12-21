# CLI reference, checks and debugging

`neko-plugin` creates, checks, tests, builds and publishes plugins. This page lists every command, what each check covers, and what to do when something fails.

The command line needs a N.E.K.O source checkout ([Quick start](./quick-start)). The installed app has no command line. There, use the buttons of the **Plugin forge** ([Coding agents](./coding-agents)).

Run the commands from the N.E.K.O root:

```bash
uv run neko-plugin check hello_world
```

For a plugin folder outside `plugin/plugins/`, give its path. From inside such a folder, name the N.E.K.O checkout:

```bash
uv run --project "<path to N.E.K.O>" neko-plugin check .
```

While you work, run `check`. Before you push, run `precheck`. It does the same as GitHub: `lint`, `sync --clean`, the tests and a package build.

```bash
uv run neko-plugin check hello_world
uv run neko-plugin precheck hello_world
```

## Commands

`<plugin>` is a folder name under `plugin/plugins/` or a path. Add `--help` to any command for the full list of options.

| Command | What it does | Options worth knowing |
| --- | --- | --- |
| `init <id>` | Creates a plugin in `plugin/plugins/<id>/` with its own Git repository (branch `main`, no commit yet). The ID must match `^[a-z][a-z0-9_]*$`. Stops if the folder exists. | `--name`, `--type plugin` (default) or `adapter`, `--output <folder>`, `--remote <GitHub URL>` |
| `setup-repo <plugin>` | Adds missing support files to an existing plugin: `README.md`, `tests/test_smoke.py`, `.gitignore`, `.vscode/`, the guides for coding agents. Existing files stay as they are. | `--github-actions` adds the workflows and `ruff.toml`. `--git` creates the plugin's own repository, without a commit. `--upgrade-github-actions` updates the standard workflows; add `--dry-run` to preview. `--overwrite` replaces existing support files, your edits included. |
| `create-repo <plugin>` | Creates the public GitHub repository `n.e.k.o_plugin_<id>` with `gh` and sets it as `origin`. Prints the commit and push commands, and never pushes. | `--owner <name>`, `--private` (the Market needs a public repository) |
| `check <plugin>` | Checks `plugin.toml`, the code and the files. Does not run your plugin. | `-s` strict, `-r` release check, `--skip-tests` with `-r` |
| `lint <plugin>` | Runs the same `ruff` check as GitHub: errors, unused names, import order. `# noqa` is ignored. | |
| `sync <plugin>` | Installs the packages declared in `pyproject.toml` into `vendor/`. See [Python packages](./project-python-packages). | `--clean` removes packages you no longer declare |
| `precheck <plugin>` | Runs `lint`, `sync --clean` and `check -r`, as GitHub does. Stops at the first one that fails. | `--skip-tests`, `--json` |
| `build <plugin>` | Builds `plugin/neko_plugin_cli/target/<folder name>.neko-plugin`. | `-o <file>`, `-t <folder>`, `--all`, `--bundle` (two or more plugins in one `.neko-bundle`), `--include-vendor` (only for a plugin with a [`uv.lock`](./project-python-packages#vendor-or-uv-lock)) |
| `analyze <plugin> <plugin>` | Compares plugins you want to put into one bundle: which SDK versions they share, and which packages. | |
| `publish <plugin>` | Tags the version, waits for the GitHub Release, tells the Market. See [Publish and update a plugin](./cli). | `--timeout`, `--market-wait` |
| `install <package>` | Installs nothing. It prints that packages are imported in the app: **Installed > More > Import**. | |

`check`, `lint`, `precheck`, `setup-repo` and `create-repo` also take `--plugins-root <folder>` if your plugins are not in `plugin/plugins/`.

Exit codes:

| Code | Meaning |
| --- | --- |
| `0` | Success. Warnings do not change it. |
| `1` | The command failed. Read the `[FAIL]` and `[ERROR]` lines. |
| `2` | Wrong options. `install` always ends with `2`. |
| `3` | Only `create-repo`: `gh` is missing or not signed in. Follow the printed steps by hand. |

`lint` returns the exit code of `ruff`.

## Check levels

Verify is the GitHub workflow that runs after each push of your plugin ([Publish](./cli#_2-pass-the-checks)).

| What is checked | `check` | `check -s` | `check -r` | `precheck` | Verify on GitHub |
| --- | --- | --- | --- | --- | --- |
| `plugin.toml`, `config.example.toml`, entry class, decorators, permissions, `vendor/` | yes | yes | yes | yes | yes |
| A support file is missing (list below) | warning | error | error | error | error |
| Uncommitted files | warning | warning | error | error | checks the pushed commit |
| Advisory and runtime hints | yes | yes | no | no | no |
| `lint` | no | no | no | yes | yes |
| `sync --clean` | no | no | no | yes | yes |
| Tests in `tests/` | no | no | yes | yes | yes |
| Package build and hash | no | no | yes | yes | yes |

- A green `check` does not mean a green Verify. Run `precheck` before you push.
- No level notices an error in a TSX panel, or a custom event handler that is a normal `def`. Run the plugin once in N.E.K.O.
- The support files are `README.md`, `tests/test_smoke.py`, `.gitignore`, `.vscode/settings.json`, `.vscode/tasks.json` and `.github/workflows/verify.yml`. Do not delete them. `setup-repo <plugin> --github-actions` brings missing ones back.
- For a plugin in `plugin/plugins/`, the commands skip the Git checks and print one warning that says so. They do not notice uncommitted files. `publish` makes the Git checks itself.
- `check -r --market-release` is the check that `publish` runs. You do not need it by hand.
- `market_check_mode=legacy` in the output is normal. It means the [size and file limits](./cli#limits) were not checked.

What the labels mean:

| Label | Meaning |
| --- | --- |
| `[ERROR]` | Must be fixed. Only errors make the command fail. A `fix:` line below it often gives the command to run. |
| `[WARNING]` | Read it. Something is missing, deprecated or ignored, for example a setting that has no effect. |
| `[INFO]` | What the scan found about [permissions](./permissions#declare-what-you-use). |
| `[ADVISORY]`, `[RUNTIME-HINT]` | See [below](#advisory-and-runtime-hints). |

## What goes into a package

`build` packs the plugin folder without these: `.git`, `.github`, `.vscode`, `.idea`, `.venv`, `.agents`, `.claude`, `AGENTS.md`, `CLAUDE.md`, `.DS_Store`, caches, `*.pyc`, and `build/` and `dist/` at the top level. Everything else is packed, also `tests/`.

::: warning A local build does not read `.gitignore`
A `.env` file with a key, test data or a local database in the plugin folder goes into the package that you build on your computer. Keep such files outside the plugin folder, or leave them out with the rules below. A package built by GitHub contains only what you committed, and `vendor/`.
:::

To leave out more, add rules to the plugin's `pyproject.toml`:

```toml
[tool.neko.build]
exclude_dirs = ["tests", "design"]
exclude_files = [".env", "*.psd"]
```

| Key | Effect |
| --- | --- |
| `exclude_dirs` | Leaves out these folders with everything in them |
| `exclude_files` | Leaves out files by name or path |
| `exclude` | Leaves out every path that matches. A folder name alone does not remove the files in it: use `exclude_dirs`. |
| `include` | Turns the rules into an allow-list: a file that matches no pattern is left out. You must then list everything, `plugin.toml` and your `.py` files too. |

Each value is a list of patterns. `*` also matches `/`. A pattern without `/` also matches the bare file name. Any other key makes the build fail.

## Run the tests

`check -r` and `precheck` run every test in the plugin's `tests/` folder with `pytest`. While you work on a plugin in `plugin/plugins/`, run only the tests:

```bash
uv run python -m pytest plugin/plugins/hello_world/tests
```

For a plugin folder outside N.E.K.O, use `check -r <path>`. Plain `pytest` does not find the SDK there. `check -r` stops at uncommitted files, so commit first.

A plugin object gets its `ctx` from a running N.E.K.O, and the SDK has no ready-made stand-in for it. Put the logic into plain functions and test those:

```python
# plugin/plugins/hello_world/greeting.py
def make_greeting(name: str) -> str:
    return f"Hello, {name.strip() or 'World'}!"
```

```python
# plugin/plugins/hello_world/tests/test_greeting.py
from plugin.plugins.hello_world.greeting import make_greeting


def test_empty_name_falls_back() -> None:
    assert make_greeting("  ") == "Hello, World!"
```

- An `async def test_...` function runs without a marker.
- Tests run in shuffled order and stop after 300 seconds each. Do not let one test depend on another.
- Use made-up data, and write files only to the `tmp_path` of pytest. Never use real conversations, real API keys or live services.
- A test that writes to your real N.E.K.O data fails. To test code that saves plugin data, first call `monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))`. Keep your plugin outside the N.E.K.O data folder: if it is inside, that folder is not protected, and a test that writes there passes.
- To test what your plugin does when a permission is refused, see [FakePermissions](./permissions#test-with-fakepermissions).

With `check -r`, with `precheck` and on GitHub, the tests can import the packages in your plugin's `vendor/`, as the running plugin does. Plain `pytest` does not find them, so use `check -r` if a tested module needs one.

## Advisory and runtime hints

Only `check` without `-r` prints these. They never make it fail. A runtime hint looks like this: `[RUNTIME-HINT] runtime[DEV_CANDIDATE_ON_DEMAND]: ...`.

**Advisory** lines name code that breaks one of the [hard rules](./best-practices). Fix them. `vendor/` and `tests/` are not scanned.

| Code | Found in your code | Do |
| --- | --- | --- |
| `host-import` | An import of N.E.K.O internals such as `utils`, `config` or `plugin.core` | Import from `plugin.sdk.plugin` ([rule 2](./best-practices#_2-import-only-the-public-sdk)) |
| `print` | `print(...)` | Use `self.logger` |
| `async-blocking` | `time.sleep`, `requests.*`, `subprocess.run`, `.call` or `.check_output` directly in an `async def` | Use an async library or `asyncio.to_thread` ([rule 7](./best-practices#_7-do-not-block-the-event-loop)) |
| `eval-exec` | `eval()` or `exec()` | Parse the input, for example with `json.loads` |
| `pickle` | `pickle.load`, `pickle.loads`, `pickle.Unpickler` | Store JSON |
| `shell-true` | `shell=True` | Pass the arguments as a list |
| `verify-false` | `verify=False` | Remove it. For a private CA, pass the path of its certificate. |

**Runtime hints** say how N.E.K.O will run the plugin. They are information, not faults.

| Code | Meaning | Do |
| --- | --- | --- |
| `DEV_CANDIDATE_ON_DEMAND` | The plugin only answers calls, so it does not need to run all the time | Consider [start on demand](./runtime-model#start-on-demand) |
| `DEV_IDLE_WAKEUP_HINT` | The plugin has a timer or a background loop, so N.E.K.O cannot tell when it may sleep | Consider a [`can_freeze` handler](./decorators#sleep-and-wake-up) |
| `DEV_BLOCKED_FROM_SHARED_VENDOR`, `_NATIVE`, `_SERVICE` | The plugin gets [its own process](./runtime-model#where-your-plugin-runs), because it ships packages, native code or a local service | Nothing |
| `DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION`, `_DYNAMIC_EXEC` | The same, because it changes process-wide state (`os.environ`, `sys.path`, `os.chdir`) or runs dynamic code | Remove that code if you can |
| `DEV_BLOCKED_FROM_SHARED_ASYNC_SUBPROCESS` | The same, because it starts programs with `asyncio.create_subprocess_exec` or `_shell` | Use `asyncio.to_thread(subprocess.run, ...)` if you can |

If the plugin runs in a [shared worker](./runtime-model#where-your-plugin-runs), **Developer center > Runtime & tenants** shows two more: blocking calls in async code, and threads left behind after a stop. A Plugin forge project has its own process, so it never gets these two.

## When something does not work

1. Look at the plugin's card in **Plugins > Installed**. After an error it says **Stopped** and has a **Diagnose** link. The project in the Plugin forge says more: **Crashed**, **Load failed** or **Dependencies not installed**.
2. Read its log: **More > Logs** on the card, or **View logs** in the Plugin forge. Both open **Plugin diagnosis**. The first `ERROR` line is usually the cause.
3. Run `check`. Read the warnings too.
4. Find the message in this table.
5. Reproduce it with the smallest input, then fix it inside your plugin folder.

| What you see | Cause | Do |
| --- | --- | --- |
| `MissingPythonDependencies`, `PLUGIN_PYTHON_DEPENDENCIES_MISSING`, or `vendor/ is missing` from `check` | A declared package is not in `vendor/` | Stop the plugin and run `sync --clean`, or click **Install / update** on the **Dependencies** tab. Then start it. |
| `PLUGIN_PYTHON_DEPENDENCIES_PENDING`, or the state **Needs its dependencies** or **Dependencies not installed** | The plugin ships a `uv.lock`, and its packages are not installed on this computer yet | Start the plugin in the app, then click **Install and start** |
| `ModuleNotFoundError` for a library | The package is not declared | Add it to `pyproject.toml` and sync. See [Python packages](./project-python-packages). |
| `ImportError` for `utils` or `plugin.sdk.shared` | You import N.E.K.O internals, and they change without notice | Use `plugin.sdk.plugin` |
| `the code uses ... but plugin.toml does not declare it` | A permission is missing in `[permissions]` | [Declare it with a reason](./permissions#declare-what-you-use), or remove the code |
| `Entry must be 'async def'` | The entry is a normal function | Make it `async def` |
| `Plugin event-loop stall` in the log | A blocking call in async code | See [Event loops and blocking calls](./runtime-model#event-loops-and-blocking-calls) |
| `execution timed out after 30s` | The entry ran longer than its limit | See [Timeouts](./runtime-model#timeouts) |
| The plugin does not start, or the start times out | An error or slow work in `startup` | Read the log. Keep `startup` short. See [Starting, stopping and crashes](./runtime-model#starting-stopping-and-crashes). |
| A new default in `config.example.toml` has no effect | Your own copy of the settings keeps the old value | Change it in the app. See [Settings](./storage#settings). |
| Values in `self.store` are gone | The store is off by default | See [Key-value store](./storage#key-value-store) |
| The character never uses the entry or the chat tool | Its description does not say when to use it, or the tool is not registered | See [How the Agent calls an entry](./entries#how-the-agent-calls-an-entry) or [Why the tool does not show up](./tool-calling#why-the-tool-does-not-show-up) |
| A chat tool fails, and the plugin log shows only `error_type=...` | The plugin log never has the message of a chat tool | Read it in **Developer center > Server logs**, after `llm_tool_callback exception` |
| `check` is green, Verify on GitHub is red | `check` runs no lint, tests or build | Run `precheck` |
| `ruff` reports `I001` or `F401` | Imports are not sorted, or not used | Run `uvx ruff==0.12.4 check --fix .` in the plugin folder. It sorts imports everywhere, but does not remove unused ones from `__init__.py`. Delete those by hand. |
