# Dependencies and Market

How third-party Python packages reach a plugin, what a Market release must look
like, and why a green local `check` does not mean the Market accepts it.

Full pages: [Python packages](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/project-python-packages.md),
[Publish a plugin](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/cli.md).

## Python Packages

- Declare every package in `pyproject.toml` `[project].dependencies`, pinned
  with `==`. `check` rejects `requirements.txt`. `[plugin].dependencies` in
  `plugin.toml` is for other N.E.K.O plugins.
- A package that merely happens to import from N.E.K.O's own environment does
  not count. Undeclared, it is not shipped and can disappear with any update.
- Starting a plugin installs nothing. If a declared package is missing, the
  start fails with `MissingPythonDependencies`.

| | `vendor/` (default) | `uv.lock` |
|---|---|---|
| What ships | the packages themselves | `pyproject.toml` and `uv.lock` |
| On the user's machine | works at once | the app lists the packages and installs them after the user agrees; until then the start is refused with `PLUGIN_PYTHON_DEPENDENCIES_PENDING` |
| Compiled wheels | break: the release is built on Linux, so Windows and macOS users get Linux binaries | work: each machine gets its own wheel |
| Choose it when | all packages are pure Python | a package has compiled wheels |

`vendor/`:

- `neko-plugin sync <plugin> --clean` rebuilds it. In the app, the button
  **Install / update** on the project's **Dependencies** tab does the same, while
  the plugin is stopped. Sync after every change of a dependency, then start or
  reload the plugin.
- Never commit it. To drop the last package, keep an empty `dependencies = []`:
  without the field, `sync` leaves the old `vendor/` as it is.

`uv.lock`:

- Name the Python of N.E.K.O in `pyproject.toml`: `requires-python = ">=3.11"`.
- Run `uv lock` in the plugin folder after every change, and commit the file.
  The Dependencies tab does not update it. `build` fails if it is out of date.
- `build` fails for a package from git, a path, a URL, or an index other than
  PyPI and its mirrors, and for one without any wheel. A wheel that is missing
  for one platform is a warning.
- `check`, and a start from the checkout's built-in plugin folder, still need a
  filled `vendor/` on your machine: run `sync` first. The package is built
  without it, unless you pass `build --include-vendor`.
- Any `uv.lock` in the folder counts. `uv run` inside the plugin folder creates
  one; delete it if you did not mean to ship it.

Prefer a pure-Python library, or call a service over HTTP. Both `vendor/` and
`uv.lock` give the plugin its own process (`runtime-model.md`).

## Market Identity

| Item | Rule | Checked by |
|---|---|---|
| Plugin id | `^[a-z][a-z0-9_]*$`, at most 100 characters | `check -r` (error) |
| Version | starts with `x.y.z` | `check` (error) |
| | at most 50 characters | `check -r --market-release` (error) |
| | used only once, also after a withdrawal | the Market |
| Release tag | `v<version>`, equal to `[plugin].version` | the release workflow fails otherwise |
| GitHub repository | public; by convention `n.e.k.o_plugin_<id>` | `check -r --market-release` (warning) |
| Release workflow | `.github/workflows/release.yml` at the repository root | `check -r --market-release` (error) |

The id is permanent. Pick it once (Identity Lock in `core-plugin-contract.md`).

## Size and File Limits

The Market does not enforce these limits today, but it can do so again at any
time. Stay within them.

| Limit | Value |
|---|---|
| One file | 2 MiB (common image, audio, video, font, and model files are exempt) |
| Package (`.neko-plugin`) | 32 MiB, 128 MiB unpacked |
| Files and folders | 5000 |
| Compiled modules, executables, archives, wheels | none |

Download large assets at run time into `self.cache_path(...)`.

A local `build` does not read `.gitignore`: a `.env` file, test data, or a
database in the plugin folder goes into the package. Keep such files elsewhere,
or list them under `exclude_files` or `exclude_dirs` of `[tool.neko.build]` in
`pyproject.toml`.

## A Green `check` Is Not a Market Pass

- `check` looks at the manifest and the source. `precheck` runs what Market CI
  runs: `lint`, `sync --clean`, then `check -r` (tests, package build, hash).
- The limits above are checked locally only with
  `NEKO_PLUGIN_MARKET_SECURITY_CHECKS=1`.
- The Market reviews the published release itself. Report "local checks
  passed", never "the Market will accept it".
