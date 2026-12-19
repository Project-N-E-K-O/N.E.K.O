# N.E.K.O plugin package format

For maintainers of the packager, the installer, and the Market. Plugin authors
need [Publish a plugin](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/cli.md)
and the [CLI reference](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/cli-reference.md)
instead.

There are two package types. Both are ordinary ZIP archives with the same
layout:

| File | `package_type` in `manifest.toml` | Contains |
| --- | --- | --- |
| `.neko-plugin` | `plugin` | exactly one plugin |
| `.neko-bundle` | `bundle` | several plugins |

```bash
uv run neko-plugin build web_search
uv run neko-plugin build web_search memo_reminder --bundle
```

The archive layout and the identity rules are compatibility-sensitive: installed
copies of N.E.K.O read packages that newer ones wrote.

## Archive layout

```text
hello_world.neko-plugin
├── manifest.toml
├── metadata.toml
└── payload/
    ├── dependencies.toml      # generated
    ├── plugins/
    │   └── hello_world/
    │       ├── plugin.toml
    │       ├── pyproject.toml
    │       ├── plugin.meta.json   # generated
    │       ├── vendor/            # or uv.lock
    │       └── ...
    └── profiles/
        └── default.toml       # generated
```

### `manifest.toml` (required)

```toml
schema_version = "1.0"
package_type = "plugin"

id = "hello_world"
package_name = "Hello World"
version = "0.1.0"
package_description = "Says hello."
```

`package_type` and `id` must be there. `package_name`, `version`, and
`package_description` describe the package; they do not replace the plugin's own
`plugin.toml`. A bundle has the same fields. Its plugins are the folders under
`payload/plugins/`; the manifest does not list them.

### `metadata.toml`

```toml
[payload]
hash_algorithm = "sha256"
hash = "4d0e..."

[source]
kind = "local"
paths = ["hello_world"]
```

- `hash` is computed over the files in `payload/`, sorted by path, not over the
  ZIP file. The installer compares it when the file is present.
- `kind` is `local` for a plugin and `local_bundle` for a bundle. `paths` holds
  folder names, never absolute paths.

### `payload/plugins/<plugin_id>/`

The plugin as it runs, with its `plugin.toml`. Left out are Git data, caches,
virtual environments, editor and agent files, top-level `build/` and `dist/`,
and what `[tool.neko.build]` in the plugin's `pyproject.toml` excludes
([rules](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/neko_plugin_cli/core/build_rules.py)).

`plugin.meta.json` holds the entry metadata. The build imports the plugin once to
compute it; the host only reads it, so it never runs a plugin to list its
entries. If the import fails, the build warns and the package has no such file.

### `payload/profiles/default.toml`

Generated: the enabled plugins, `auto_start` from `[plugin_runtime]`, and the
default settings, taken from the table named after the plugin id in
`config.example.toml` (or in `plugin.toml` when there is no such file).
Installing a package does not read it. It is only exported by the lower-level
`unpack` function.

### `payload/dependencies.toml`

Generated from each plugin's `plugin.toml` and `pyproject.toml`, and part of the
payload hash. The installer reads it to check the packages in `vendor/` without
parsing every plugin. It lists Python requirements, those the host provides,
dependencies on other plugins, and whether the plugin ships `vendor/`.

## Python dependencies

- Declared in `pyproject.toml` `[project].dependencies`. `[plugin].dependencies`
  in `plugin.toml` names other plugins. `requirements.txt` makes the build fail.
- Never installed into N.E.K.O's own interpreter.
- Either the package ships `vendor/`, or it ships `pyproject.toml` and
  `uv.lock`. In the second case N.E.K.O installs the locked wheels on the user's
  machine after the user agreed, into a shared folder outside the plugin. Until
  then the start is refused with `PLUGIN_PYTHON_DEPENDENCIES_PENDING`.

A plugin with a `uv.lock` and at least one dependency N.E.K.O does not provide:

- `sync` installs exactly what the lock pins, with the same arguments the host
  uses: hashes required, wheels only, no resolution, the plugin's own uv
  configuration ignored. The index is `UV_DEFAULT_INDEX` or `UV_INDEX_URL`, else
  PyPI. uv is required. A failed install leaves `vendor/` as it was.
- `build` packs `pyproject.toml` and `uv.lock`, whatever the build rules say, and
  leaves `vendor/` out. `--include-vendor` packs it too, and the host then uses
  it as it is.
- Unless the package ships `vendor/`, `build` fails when the lock is out of date (`uv lock --check`), when a package
  has no wheel at all, when one comes from git, a path, a URL, or an index other
  than PyPI and its mirrors (Tsinghua, Aliyun, USTC, Tencent), and when
  `requires-python` excludes N.E.K.O's Python.
- `build` only warns when a package has no wheel for that Python on one of
  Windows, macOS, or Linux (x64 and ARM64). On Linux a `manylinux` wheel is
  needed; `musllinux` does not count.

Without such a dependency, the lock is packed and nothing is checked.

## Validation

The reader refuses a package unless:

1. `manifest.toml` exists and names a known `package_type`;
2. `payload/plugins/` has exactly one folder for `plugin`, at least one for
   `bundle` (`build --bundle` itself needs two or more);
3. every plugin folder has a `plugin.toml` of a supported type;
4. the payload hash matches, when `metadata.toml` is present.

Packages are not signed. Nothing writes or reads a signature file.

## Installing

Packages are imported in the app: Plugins > Installed > More > Import.
`neko-plugin install` refuses on purpose, so that the command line cannot bypass
the confirmation, rollback, locking, and source tracking of the app.

A plugin folder is installed under its declared id. An occupied or mismatching
target fails; nothing is installed as a copy with a suffix.

| Endpoint | Returns |
| --- | --- |
| `POST /plugin-cli/build` | `built`, `built_count`, `failed`, `failed_count`, `ok`. Each result has `package_path`, `package_type`, `plugin_ids`, `package_size_bytes`, `payload_hash`, and counts. `staged_files` and `profile_files` are filled only with `keep_staging = true`. |
| `POST /plugin-cli/install-plan` | `action`: `install`, `upgrade`, `reinstall`, `downgrade`, `override_builtin`, or `blocked`; identity, versions, reason, and a `confirmation_token`. |
| `POST /plugin-cli/install` | `installed_plugins`, `installed_plugin_count`, and the state of the rollback. |
| `POST /plugin-cli/upload-and-install` | `upload` and `install`, the latter as above. |

- `upgrade`, `reinstall`, and `downgrade` need the current plan token and an
  explicit confirmation. The server builds the plan again before it changes
  files.
- `override_builtin` is refused here. Only an installation from the Market can
  replace a built-in plugin.
- The write routes, the legacy aliases `unpack` and `upload-and-unpack`
  included, need a trusted `Origin` and `X-CSRF-Token` from a browser. A native
  caller on the same machine may leave both out. See
  [local mutation auth](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/security/local-mutation-auth.md).
