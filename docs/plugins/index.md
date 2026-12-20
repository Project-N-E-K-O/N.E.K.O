# Plugin overview

A plugin teaches N.E.K.O something new: a tool the character uses in chat, a reminder she speaks, a panel in the app. This page says what a plugin is made of and which page to read next.

## Pick your path

| You | Start here |
| --- | --- |
| Do not write code, or want an AI agent to write it | [Build plugins with coding agents](./coding-agents) |
| Write Python yourself | [Quick start](./quick-start), from a source checkout |
| Know the basics and need one topic | [The table below](#i-want-to) |
| Have a plugin written for an older N.E.K.O | [Migrating older plugins](./migration-v0.9) |
| Wrote a plugin before mid-November 2026 | [Plugin host changes since 2026-11-15](/changelog/plugin-host-changes): what changed and whether you have to change your plugin |

::: tip Plugin written before mid-November 2026?
The host changed a lot since then: pushes, lifecycle hooks, permissions, shared processes and more. [Plugin host changes since 2026-11-15](/changelog/plugin-host-changes) starts with a checklist of what must change.
:::

Read the [best practices](./best-practices) before you publish. They hold the hard rules and a checklist.

If you are a coding agent, read `AGENTS.md` in the plugin folder first. N.E.K.O writes it into every new plugin.

## What a plugin is

A plugin is a small Python project. Two files matter at first:

```text
hello_world/
├── plugin.toml   # what the plugin is: ID, name, version, Python class
└── __init__.py   # what the plugin does
```

This `plugin.toml` and this `__init__.py` are a complete plugin:

```toml
[plugin]
id = "hello_world"
name = "Hello World"
description = "Say hello to someone by name."
version = "0.1.0"
type = "plugin"
entry = "plugin.plugins.hello_world:HelloWorldPlugin"

[plugin.sdk]
supported = ">=0.1.0,<0.3.0"
```

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class HelloWorldPlugin(NekoPluginBase):
    @plugin_entry(id="hello", name="Hello", description="Say hello")
    async def hello(self, name: str = "World", **_):
        return Ok({"message": f"Hello, {name}!"})
```

You do not need to write these files by hand. `neko-plugin init` and the **New plugin** button of the Plugin forge create them, together with tests, a guide for coding agents and a Git repository.

N.E.K.O reads `plugin.toml` and shows the plugin in its list. When the user turns the plugin on, N.E.K.O loads the class. The plugin then waits for calls. Each call runs one `async` function and returns `Ok(...)` or `Err(...)`.

The Agent is the part of N.E.K.O that carries out tasks for the character. It calls a plugin directly, or hands the task to a familiar (N.E.K.O's task agent). NekoPower is the app window for all this, with a main switch. While NekoPower is off, no plugin runs.

The word "entry" has two meanings:

- `[plugin].entry` in `plugin.toml` names the Python class that N.E.K.O loads.
- `@plugin_entry(id="hello")` declares one feature that others can call. The user, the Agent, a panel and other plugins all call it by this ID.

A plugin runs outside the main program, in its own process or in one it shares with other plugins. See [How a plugin runs](./runtime-model).

### Plugin or adapter

`type` in `plugin.toml` has two values:

| `type` | Use it for | Import from |
| --- | --- | --- |
| `plugin` | Almost everything | `plugin.sdk.plugin` |
| `adapter` | Accepting calls from an outside protocol and passing them on to plugins | also `plugin.sdk.adapter`, see [Adapters](./advanced) |

## I want to...

### Build a feature

| I want to... | Read |
| --- | --- |
| Let the user, the Agent or another plugin call my code | [Entries and parameters](./entries) |
| Give her a tool she calls herself during a chat | [Tools the character can call](./tool-calling) |
| Choose between an entry and a tool | [Choosing an entry type](./tool-calling#choosing-an-entry-type) |
| Make her say something, or send her a message | [Message delivery](./push-message) |
| Write text she will say, with the right names | [Writing for the character](./character-dialogue) |
| Run code on a timer, at startup or at shutdown | [Decorators](./decorators) |
| Save settings, data or files | [Settings, data and files](./storage) |
| Call an AI model | [Call an AI model](./models) |
| Read chat messages or memory, or call another plugin | [SDK reference](./sdk-reference) |
| Declare what my plugin may do | [Permissions](./permissions) |
| Use a Python library | [Use Python packages in a plugin](./project-python-packages) |
| Know how long my code may run, and when it is stopped | [How a plugin runs](./runtime-model) |

### Show something

| I want to... | Read |
| --- | --- |
| Add a panel or a guide page to the app | [Hosted UI](./hosted-ui) |
| Put a card with buttons into the chat, or a view into the task window | [Chat cards and views](./chat-cards) |
| Use my own HTML page, or run a local web service | [Static pages and local service](./static-ui) |
| Send an image after one of her replies | [Images after a reply](./reply-tail) |

### Check and publish

| I want to... | Read |
| --- | --- |
| Run checks and tests, or find out why something fails | [CLI reference](./cli-reference) |
| Publish a plugin or a new version | [Publish and update a plugin](./cli) |

### Look something up

| I want to... | Read |
| --- | --- |
| Find a key of `plugin.toml` | [plugin.toml](./plugin-toml) |
| Find a method of the SDK | [SDK reference](./sdk-reference) |
| Split a large plugin into several files | [Router](./router) |
| Copy a working example | [Examples](./examples) |

[Theme packages](./theme-packages) change how the chat looks. They are not plugins and need no code.
