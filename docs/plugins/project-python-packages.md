# Use Python packages in a plugin

Use this page when your plugin needs a library from [PyPI](https://pypi.org), for example `httpx`. Plugins that use only the standard library and `plugin.sdk.plugin` need nothing from here.

Declare the package in the plugin's `pyproject.toml`:

```toml
[project]
name = "hello_world"
version = "0.1.0"
dependencies = ["httpx==0.28.1"]
```

Install it into the plugin's `vendor/` folder:

```bash
uv run neko-plugin sync hello_world --clean
```

Reload the plugin, then import the package as usual. If other people will install your plugin, also read [Packages with compiled code](#packages-with-compiled-code).

A package that goes online, starts programs or reads files needs the same [permissions](./permissions#declare-what-you-use) as your own code.

## Add, update and remove a package

**In the app:** open **Plugin forge**, choose your project, then **Dependencies**. Stop the plugin first. The tab installs only while it is stopped.

1. Click **Add package**. Enter the name, for example `httpx`. Under **Version**, choose **Use a specific version** and enter the number.
2. Click **Add and install**. **Save only** writes `pyproject.toml` and installs nothing.
3. Start the plugin again.

To change or remove a package, click **Edit** or **Remove** in its line, then **Save and install**.

**Install / update** installs all declared packages again. **Check dependencies** finds missing packages and versions that do not fit together. It does not import them, so try your plugin after every change.

In the installed app, the first install also downloads `uv` and Python. An install stops after 20 minutes.

**On the command line:** edit `dependencies` in `pyproject.toml`, then run `sync <plugin> --clean`.

| Rule | Why |
| --- | --- |
| Declare every package you import | N.E.K.O contains many packages, and importing one of them works without declaring it. It can be gone after any N.E.K.O update. |
| Sync after every change, then reload | Starting a plugin installs nothing from `pyproject.toml`. It only compares the list with `vendor/`. A missing package stops the start with `MissingPythonDependencies`, even if N.E.K.O has the same package. |
| Pin exact versions with `==` | A range can give another version at the next sync, and on GitHub |
| Do not use `requirements.txt` | `check` and `build` refuse it |
| Do not commit `vendor/` | The generated `.gitignore` leaves it out. GitHub builds it again for each release. |

If a sync fails, the old `vendor/` stays as it was.

To remove the last package, keep an empty list, `dependencies = []`, and run `sync --clean` or **Install / update**. If the line is missing, `vendor/` counts as made by hand and stays as it is. `precheck` and `publish` never empty `vendor/`.

The **Dependencies** tab keeps packages from a URL, from Git or from a local folder, but cannot add them. Write those into `pyproject.toml` with an editor. The same is true if the tab says that it cannot edit the layout of the file.

A plugin with `vendor/` or `uv.lock` always runs in [its own process](./runtime-model#where-your-plugin-runs).

## Packages with compiled code

Some packages contain compiled code, and a separate wheel for each system, for example `aiohttp` or `numpy`. This matters as soon as other people install your plugin:

- Without a `uv.lock`, GitHub builds `vendor/` on Linux. Everybody gets the Linux files, and the package may not load on Windows or macOS.
- `build` on your own computer packs the files for your system only.

To see what a package needs, open **Download files** on its PyPI page. A wheel whose name ends in `none-any.whl` works everywhere. The packages it depends on count too. To check all of them at once, look into `vendor/` after a sync: files that end in `.pyd`, `.so` or `.dylib` are compiled code.

You have two choices: use a package in pure Python (`httpx` instead of `aiohttp`), or ship a `uv.lock`.

## `vendor/` or `uv.lock`

| | `vendor/` (default) | `uv.lock` |
| --- | --- | --- |
| The package contains | The installed libraries | Only the list of exact versions |
| Users download the libraries | No | Yes, once, before the first start. They see the list with sizes and click **Install and start**. |
| Compiled packages | Only for one system | Each user gets the files for their system |
| Packages may come from | Anywhere | PyPI only, and only as wheels |

To use a lock, name the Python versions in `pyproject.toml`. N.E.K.O runs on Python 3.11:

```toml
[project]
name = "hello_world"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["aiohttp==3.14.4"]
```

Then create the lock, install from it, and commit `pyproject.toml` and `uv.lock`:

```bash
uv lock --directory plugin/plugins/hello_world
uv run neko-plugin sync hello_world
```

With a lock, `sync` installs exactly what the lock names, and `build` leaves `vendor/` out. `build --include-vendor` packs both.

- Run `uv lock` again after every change of `dependencies`. The **Dependencies** tab does not do it. It also installs from `pyproject.toml` and not from the lock, so use the command line to test a plugin with a lock.
- `check` still needs a filled `vendor/` on your computer. A plugin in `plugin/plugins/` also starts from `vendor/` and never installs from the lock. Run `sync` in both cases.
- Running `uv run` inside the plugin folder creates a `uv.lock`. If you do not want one, delete it. Otherwise the next build leaves `vendor/` out.

`sync`, `build`, `precheck` and `publish` refuse a bad lock:

| Problem | What to do |
| --- | --- |
| `uv.lock is out of date` | Run `uv lock` in the plugin folder |
| The plugin requires another Python than N.E.K.O | Set `requires-python = ">=3.11"`, then run `uv lock` |
| A package has only a source archive | Choose a version with wheels, or another package |
| A package comes from Git, a URL, a local folder or another index | Use the release on PyPI, or delete `uv.lock` and ship `vendor/` |
| `uv is needed` | [Install uv](https://docs.astral.sh/uv/) |

A warning about a missing wheel for one system does not stop the build. The plugin cannot be installed on that system.

## Use a PyPI mirror

Set the environment variable `UV_DEFAULT_INDEX` to the address of the mirror before you run the command or start N.E.K.O. If the mirror needs a login, put it into the address.

The address of the index is written into `uv.lock`. `build` accepts PyPI and its Tsinghua, Aliyun, USTC and Tencent mirrors there, and no other index.
