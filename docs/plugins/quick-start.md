# Create your first plugin

This page takes you from an empty machine to a Hello World plugin that runs in N.E.K.O. It is for people who write Python and work from a N.E.K.O source checkout.

Do you use the installed app, or do you want an AI agent to write the code? Read [Build plugins with coding agents](./coding-agents) instead.

## 1. Check the tools

Open a terminal and run:

```bash
git --version
uv --version
node --version
```

Each command must print a version. Install what is missing:

| Tool | Needed for | Install |
| --- | --- | --- |
| Git | Getting N.E.K.O; every plugin is its own Git repository | [Git downloads](https://git-scm.com/downloads) |
| uv | Python and all Python packages; you do not install Python yourself | [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/) |
| Node.js 22 (22.12 or newer), or 24 and newer | Building the web pages of N.E.K.O in step 8 | [Node.js downloads](https://nodejs.org/) |

## 2. Get the N.E.K.O source

The plugin CLI is part of the N.E.K.O source. It cannot be installed on its own.

```bash
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
```

`--filter=blob:none` makes the download smaller. If you already have a checkout, go into it instead of cloning again. If `git clone` says that the directory exists, look at what is in it before you delete anything.

## 3. Install the Python environment

Run these in the N.E.K.O repository root:

```bash
uv sync
uv run neko-plugin --help
```

The first `uv sync` downloads Python and many packages. It takes a while.

The help lists commands such as `init`, `check`, `sync`, `build` and `publish`. [CLI reference](./cli-reference) explains all of them.

Run every `uv run ...` command on this page from the N.E.K.O repository root.

## 4. Create the plugin

```bash
uv run neko-plugin init hello_world --name "Hello World"
```

`hello_world` is the plugin ID. It starts with a lowercase letter and holds lowercase letters, digits and underscores. `--name` is the name users see. If you leave it out, the ID is used.

The command creates the project in `plugin/plugins/hello_world/`:

```text
plugin/plugins/hello_world/
├── plugin.toml             # what the plugin is
├── __init__.py             # what the plugin does
├── config.example.toml     # settings a new user starts with
├── pyproject.toml          # Python libraries
├── tests/test_smoke.py
├── README.md
├── AGENTS.md, CLAUDE.md    # guide for AI coding agents
├── .agents/skills/neko-plugin/
├── .github/workflows/      # verify.yml and release.yml for GitHub
├── ruff.toml, .gitignore, .vscode/
└── .git/                   # the plugin's own Git repository
```

N.E.K.O runs the plugin from this folder. Do not copy it anywhere else. If the folder already exists, `init` stops and changes nothing.

Data that the plugin writes while it runs goes to the user's data folder, not here. See [Settings, data and files](./storage).

## 5. Run the first check

```bash
uv run neko-plugin check hello_world
```

A new project reports:

```text
[OK] hello_world: check found 0 error(s), 1 warning(s)
```

The one warning says that Git checks are skipped for plugins in `plugin/plugins`. It is expected. It also means that `check` does not remind you to commit here.

`[FAIL]` means there is an error. Many messages have a `fix:` line under them that says what to do. Read new warnings too: a warning can mean that a setting is ignored. `[ADVISORY]` and `[RUNTIME-HINT]` lines are advice and are not counted. [CLI reference](./cli-reference#advisory-and-runtime-hints) explains them.

## 6. Look at the plugin configuration

Open `plugin/plugins/hello_world/plugin.toml`:

```toml
[plugin]
id = "hello_world"
name = "Hello World"
version = "0.1.0"
type = "plugin"
entry = "plugin.plugins.hello_world:HelloWorldPlugin"

[plugin.sdk]
recommended = ">=0.1.0,<0.2.0"
supported = ">=0.1.0,<0.3.0"
```

- `id` identifies the plugin. It must be the same as the folder name. Do not change it later.
- `entry` names the Python class, as `module.path:ClassName`.

Add a `description` and a one-line `short_description` under `[plugin]` before others use the plugin. The Agent, the part of N.E.K.O that carries out tasks, picks a plugin by these texts. [plugin.toml](./plugin-toml) lists every key.

`config.example.toml` holds the settings a new user starts with:

```toml
[plugin_runtime]
enabled = true
auto_start = false
```

- `auto_start = false` means that the plugin does not start together with N.E.K.O until the user turns it on.
- N.E.K.O copies this file once, before the first start. If you edit it later, your own copy keeps the old values. See [Settings](./storage#settings).

## 7. Write the first feature

Open `plugin/plugins/hello_world/__init__.py`. It already holds one entry:

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloWorldPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="Hello", description="Say hello")
    async def hello(self, name: str = "World", **_):
        return Ok({"message": f"Hello, {name}!"})
```

| Code | Meaning |
| --- | --- |
| `@neko_plugin` | Marks the plugin class |
| `NekoPluginBase` | Gives the class logging, settings, storage and more |
| `@plugin_entry(...)` | Makes the function callable under the ID `hello` |
| `async def` | Required for every entry |
| `name: str = "World"` | An optional text parameter |
| `**_` | Takes every argument the function does not name. Without it, an argument that an AI made up makes the call fail |
| `Ok({...})` | A successful result |

Change the last line:

```python
return Ok({"message": f"Hey {name}, welcome to N.E.K.O!"})
```

Save the file and run `uv run neko-plugin check hello_world` again.

An entry is not the same as a tool the character calls by herself during a chat. See [Choosing an entry type](./tool-calling#choosing-an-entry-type).

## 8. Run it in N.E.K.O

Build the web pages of N.E.K.O once:

::: code-group

```powershell [Windows]
.\build_frontend.bat
```

```bash [macOS / Linux]
./build_frontend.sh
```

:::

After you update the checkout with `git pull`, run `uv sync` and this script again.

Quit the installed N.E.K.O app completely if you have one. While it runs, the launcher ends at once with "Another N.E.K.O runtime already holds the single-instance lock". The source version mostly uses the same user data as the app. To run both at the same time, give one of them its own folders and ports: see "Two backends on one machine" in the [developer notes](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/contributing/developer-notes.md).

Start N.E.K.O:

```bash
uv run python launcher.py
```

This terminal now belongs to N.E.K.O. Leave it open, and use a second one for the other commands. Ctrl+C stops N.E.K.O.

Open the address it prints, normally `http://127.0.0.1:48911`, and try the plugin:

1. Open the NekoPower window and check that NekoPower is on. [How to open the plugin manager](./coding-agents#how-to-open-plugin-manager) shows where to click. No plugin runs while it is off.
2. Go to **Plugins > Installed**. If **Hello World** is not there, click **More > Refresh**. **More** is the button with three dots at the top right of the page.
3. Click the **More** button on the **Hello World** card and choose **Logs**. The **Plugin diagnosis** page opens.
4. Click **Start** at the top.
5. Open the **Entry points** tab and click **Trigger** next to **Hello**.
6. Fill in `name` and click **Trigger**. "Trigger successful" only means that the call was sent.
7. Go to **Developer center > Runs** and select the newest run. Its **Output** holds your message. If the run says **Failed**, the reason is there too.

The switch on the card also starts the plugin. It does one thing more: the plugin then starts together with N.E.K.O every time.

## 9. Change it and reload

Stay on the **Plugin diagnosis** page while you work:

1. Save your change.
2. Run `uv run neko-plugin check hello_world`.
3. Click **Reload** on the page.
4. Click **Trigger** again. If it fails, read the **Log** tab.

To reload on every save, start N.E.K.O with `NEKO_PLUGIN_HOT_RELOAD=true`. See [Hot reload while developing](./runtime-model#hot-reload-while-developing).

To use a Python library, add it to `dependencies` in `pyproject.toml`, run `uv run neko-plugin sync hello_world --clean` and reload. See [Use Python packages in a plugin](./project-python-packages).

## 10. Test and package it

```bash
uv run neko-plugin check -r hello_world
```

This runs the tests in `tests/` as well and builds a package to see that it works. Before you publish, run `precheck`, which [checks more](./cli-reference#check-levels).

Build a file to give to someone else:

```bash
uv run neko-plugin build hello_world --out hello_world.neko-plugin
```

They import it with **Plugins > Installed > More > Import** and turn on the switch on its card. You do not need a package for your own development.

## Next steps

| I want to... | Read |
| --- | --- |
| Know the rules before I write more | [Best practices](./best-practices) |
| Add parameters, validation and results | [Entries and parameters](./entries) |
| Make her speak, or give her a tool | [Message delivery](./push-message), [Tools the character can call](./tool-calling) |
| Build a panel | [Hosted UI](./hosted-ui) |
| Copy a larger example | [Examples](./examples) |
| Put the plugin on the Market | [Publish and update a plugin](./cli) |
| Find any other topic | [Plugin overview](./#i-want-to) |
