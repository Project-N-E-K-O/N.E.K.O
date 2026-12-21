# Execution Boundary

What a plugin may touch, and why. `SKILL.md` and the plugin's `AGENTS.md` carry
the one-line version of each rule. Advisory lines of `neko-plugin check` point
here by number.

Same rules for human authors:
[Best practices](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/best-practices.md).

## Write Workspace

Write only inside the plugin directory, the folder holding `plugin.toml`.
Reading anything else for context is fine and encouraged. Output of the CLI
itself is expected: packages in the CLI's `target/` folder, and `vendor/` from
`sync`.

## Hard Constraints

### 1. Do not edit N.E.K.O itself

A plugin ships as its own package. Changes to the host do not travel with it:
users never get them, and the next update overwrites them. If the plugin cannot
work without a host change, stop and escalate (below).

### 2. Do not import host internals

Import only:

```python
import asyncio  # standard library
from pathlib import Path

import httpx  # declared in pyproject.toml, synced into vendor/
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, neko_plugin, plugin_entry, ui

from .client import ApiClient  # this plugin's own modules
```

Adapter packages also import from `plugin.sdk.adapter`. Do not import `utils.*`,
`main_logic.*`, `memory.*`, `config.*`, `nekopower.*`, `plugin.sdk.shared.*`,
`plugin.core.*`, or `plugin.server.*`:

- **The user is not told.** N.E.K.O scans the source to show the user what a
  plugin reads, sends, and runs. Data reached through a host module is not seen
  by that scan, so what the user agreed to would be wrong.
- **No compatibility promise.** Host modules are renamed without notice. Only
  the two facades are kept stable.
- **"It imports" is not "it is allowed".** The plugin process has the N.E.K.O
  root on `sys.path`, so almost any host module imports.

Some built-in plugins still import `utils`. They are updated together with the
host; a third-party plugin is not.

If the SDK lacks something, write it inside the plugin, use a declared
dependency, or escalate.

### 3. Do not call N.E.K.O's local services directly

Do not send HTTP or WebSocket requests to N.E.K.O's own servers on localhost.
Ports differ per installation, the endpoints change without notice, and they
bypass the permission checks. Use the SDK: `self.bus` to read,
`self.push_message(...)` to speak, `self.plugins` to call other plugins. A
static page that the plugin ships is different: in the browser, it may call the
entries of its own plugin ([Static pages](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/static-ui.md)).

### 4. Do not use `print`

`print` goes to a console the user never sees. `self.logger` writes the
plugin's log: Developer center > Plugin diagnosis > Log.

### 5. Do not log conversation text, secrets, or tokens

Logs are files that users paste into issues. Never log user messages, model
replies, memory contents, API keys, or tokens. Log lengths, IDs, counts, and
error types:

```python
self.logger.info("reply ready: chars=%d", len(text))
self.logger.warning("upstream failed: %s", type(exc).__name__)
```

### 6. Do not hard-code paths

The plugin's folder and the user's data folder differ per installation.

| Need | Use | Writable |
|---|---|---|
| Files to keep | `self.data_path("name.json")` | yes |
| Cache that may be deleted | `self.cache_path(...)` | yes |
| Settings | `await self.config.get/set/update(...)` | yes |
| Files shipped with the plugin | `self.plugin_dir / "assets" / ...` | **no** |

An upgrade replaces `plugin_dir`, and in a project it is the Git working tree.
Never write there.

### 7. Do not block the event loop

All entries share one event loop, often with other plugins too. A blocking call
stalls every entry, every panel, and the stop request. Use an async library or
`await asyncio.to_thread(...)`. Details: `runtime-model.md`.

### 8. Do not use `requirements.txt`

`check` rejects it. Declare packages in `pyproject.toml`
`[project].dependencies`. They are loaded from the plugin's own `vendor/`, which
`sync --clean` fills, or installed from a `uv.lock`
(`dependencies-and-market.md`).

### 9. Do not commit `vendor/`, binaries, or files over 2 MiB

`vendor/` is generated and ignored by Git; the release workflow rebuilds it.
The Market's limits forbid compiled modules, executables, archives, and wheels,
and files over 2 MiB (common image, audio, video, font, and model files are
exempt from the size limit).

### 10. Do not use `eval`/`exec`/`pickle`/`shell=True`/`verify=False`

Plugins run with the user's rights on their machine. `eval`, `exec`, and
unpickling run code from data, `shell=True` allows shell injection, and
`verify=False` turns off TLS certificate checks. Use `json`,
`ast.literal_eval`, argument lists for `subprocess`, and default TLS
verification.

## Permissions

Declare what the plugin uses in `plugin.toml` under `[permissions.require]` or
`[permissions.ask]`, each with a `reason` the user can read
(`core-plugin-contract.md`, Permissions). Before a manual start, the app shows
the items the user has not decided yet. Reach data only through the SDK, so
that the list is true.

## Escalation

If the goal cannot be reached inside the plugin directory, stop before editing
anything else and report:

1. The plugin-level goal.
2. Why the public SDK cannot do it.
3. The smallest host change that would make it possible.
4. Compatibility and test impact.

When the user is not a developer, say plainly what cannot be done, why, and
what they can choose instead: a smaller version of the feature, waiting for an
update, or asking the maintainers on GitHub. Do not ask them whether N.E.K.O
should be changed.
