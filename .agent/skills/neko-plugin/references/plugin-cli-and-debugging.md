# Plugin CLI and Debugging

Commands and the debugging order. What each check covers is in
`plugin-checks-and-tests.md`; creating a plugin is in
`plugin-creation-workflow.md`.

Full page: [CLI reference](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/cli-reference.md).

## Running the CLI

The CLI needs a N.E.K.O source checkout (Route A):
`uv run neko-plugin <command> <plugin>` from the checkout root. `<plugin>` is a
folder name in the checkout's built-in plugin folder, or a path. For a plugin
elsewhere, use the command lines in the Verify block of its `AGENTS.md` as they
are. Confirm arguments with `--help`. Log lines before the output are not a
failure; a non-zero exit code or `[FAIL]` is.

| Command | What it does |
|---|---|
| `init <id> --name "<Name>"` | create a plugin (`--type adapter`, `--output <folder>`) |
| `setup-repo <plugin>` | add missing support files; `--github-actions` adds the workflows |
| `create-repo <plugin>` | create the public GitHub repository with `gh` and set `origin` |
| `check <plugin>` | fast check; `-s` is strict, `-r` is the release check |
| `lint <plugin>` | the pinned ruff check of Market CI; `# noqa` has no effect |
| `sync <plugin> --clean` | rebuild `vendor/` |
| `precheck <plugin>` | `lint`, `sync --clean`, `check -r`: the gates of Market CI |
| `build <plugin>` | write a `.neko-plugin` package |
| `analyze <plugin> <plugin>` | compare plugins for a bundle |
| `publish <plugin>` | push the release tag, wait for the GitHub Release, tell the Market |
| `install <package>` | does nothing; packages are imported in the app |

Order before you report done: `check`, `lint`, `sync --clean`, `precheck`.
Outside the checkout's built-in plugin folder, `check -r` and `precheck` fail on
uncommitted changes. Do not commit unasked; report the result.

## Without a Checkout

On the desktop app alone (Route B) you cannot run `neko-plugin`. Say so instead
of guessing. The app has its own buttons; ask the user to press them and to tell
you what they see:

| Where | What |
|---|---|
| Developer center > Plugin forge > the project | Open folder, View logs; on the Overview tab, Build package and the "In development" switch |
| the project > Dependencies | Install / update: installs what `pyproject.toml` declares. Stop the plugin first |
| the project > Publish | step 0, Prepare tools: Prepare plugin tools, once. Step 2, Verification workflow: Run check (lint, dependency sync, release check). It fails on uncommitted changes |
| Plugins > the plugin | the switch "Use this plugin"; More > Reload |
| Developer center > Plugin diagnosis > the plugin | Log; Entry points > Trigger runs an entry; Start, Stop, Reload |
| Developer center > Runs | the result or the error of each call |

No plugin runs while NekoPower is off: the star in the title bar of that window
is the switch. On Route B, saving a file does not reload the plugin.

While "In development" is on, the character does not use the plugin by herself:
its `@llm_tool` tools are not registered and tasks from the chat do not pick it.
It is off for a project the user creates and on for one a familiar creates.

## Setting Up Route A

Ask the user first and do nothing until they agree: it installs tools and
downloads N.E.K.O's source. A first time takes a non-developer about half an
hour to an hour.

- Tools: [git](https://git-scm.com/downloads) and
  [uv](https://docs.astral.sh/uv/). To run N.E.K.O from source, also Node.js
  `^22.12.0 || >=24.0.0`.

```bash
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

Then run the Verify lines of the plugin's `AGENTS.md` from that folder, with the
plugin's path in place of `<path-to-this-directory>`.

To try the plugin in the source version:

1. Quit the desktop app completely. While it runs, the launcher ends at once.
2. In the checkout, once: `./build_frontend.sh` (Windows:
   `.\build_frontend.bat`).
3. Set the environment variable `NEKO_PLUGIN_HOT_RELOAD=true` and run
   `uv run python launcher.py`. A running plugin is then reloaded whenever one of
   its `.py` files or its `plugin.toml` is saved, unless it is marked
   "In development".
4. Open the address the launcher prints. If the plugin is not in the Plugin forge
   there, use "Add existing project" and choose `<plugin_dir>`.

The source version mostly uses the same user data as the desktop app. To run
both, or to keep the user's data out of it, follow "Two backends on one machine"
in the [developer notes](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/contributing/developer-notes.md).

## Debugging Order

1. Read the plugin's log first; the first `ERROR` line is usually the cause. Is
   the plugin running, stopped, on standby, crashed, or failed to load?
2. Read `plugin.toml` and compare the Identity Lock (`core-plugin-contract.md`).
3. Read the entry class and its decorators.
4. Run `check`.
5. Match the symptom: the table in `AGENTS.md`; start, loops, timers, and reload
   in `runtime-model.md`; packages in `dependencies-and-market.md`.
6. Reproduce it with the smallest command or test.
7. Fix it inside `<plugin_dir>`. If the cause is in N.E.K.O itself, stop and
   escalate (`execution-boundary.md`).

A changed default that has no effect: the user's copy of the settings already
holds the old value (`core-plugin-contract.md`, Manifest).
