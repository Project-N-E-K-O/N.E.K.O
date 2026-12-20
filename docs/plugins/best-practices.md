# Best practices

Ten hard rules for every plugin, and a checklist for the day you publish. A plugin that breaks a rule may work on your computer and then fail, leak private data, or be refused for others.

`neko-plugin init` writes the same rules into the plugin's `AGENTS.md`, so your coding agent knows them too.

## The ten hard rules

### 1. Do not change N.E.K.O itself

Edit only files in your plugin folder. Changes to N.E.K.O are not part of your package, so users never get them.

### 2. Import only the public SDK

Use `plugin.sdk.plugin`, and `plugin.sdk.adapter` for adapters. Other modules such as `utils`, `config`, `main_logic`, `memory`, `plugin.core` or `plugin.sdk.shared` can be imported too, but they change without notice. They also hide from the user what your plugin reads.

### 3. Do not call N.E.K.O's local servers from Python

Ports differ between computers, the addresses change without notice, and the call goes around the [permissions](./permissions). Use `self.plugins`, `self.bus` and `self.push_message` instead. They are listed in the [SDK reference](./sdk-reference). A web page that your plugin ships is different: see [Your own HTML pages](./static-ui).

### 4. Do not use `print`

The output of `print` never reaches the plugin's log. Use `self.logger`.

### 5. Do not log conversations, secrets or tokens

Log files are shared in bug reports. Log lengths, IDs and error types:

```python
self.logger.info(f"Reply ready: {len(text)} characters")
self.logger.warning(f"Request failed: {type(error).__name__}")
```

If you need real text to find a bug, use made-up text.

### 6. Do not hard-code paths

The folders differ on every computer. Write to `self.data_path()` or `self.cache_path()`. Read files you ship from `self.plugin_dir`, and never write there: an update replaces that folder. See [Files](./storage#files).

### 7. Do not block the event loop

One slow call in an `async def` stops all entries of your plugin, and often other plugins too, because they can share one process. Use an async library, or `await asyncio.to_thread(...)`. See [Event loops and blocking calls](./runtime-model#event-loops-and-blocking-calls).

### 8. Do not use `requirements.txt`

Declare packages in `pyproject.toml`. `check` and `build` refuse a `requirements.txt`. See [Python packages](./project-python-packages).

### 9. Do not commit `vendor/`, programs or very large files

`vendor/` is generated again for each release. Compiled programs and libraries work on one system only. The Market has [size and file limits](./cli#limits).

### 10. Do not use `eval`, `exec`, `pickle`, `shell=True` or `verify=False`

Your plugin has the same rights as the user. The first four can run code that came in with the data. `verify=False` lets others read and change the connection. Use `json`, pass command arguments as a list, and keep the TLS check on.

### What `check` finds

| Rule | `neko-plugin check` |
| --- | --- |
| 2, 4, 7, 10 | Prints an [advisory line](./cli-reference#advisory-and-runtime-hints), but does not fail. It finds only the plain spelling, for example `time.sleep(1)` directly in an `async def`. |
| 8 | Fails |
| 1, 3, 5, 6, 9 | Finds nothing. Look for these yourself. |

## Before you publish

- [ ] `neko-plugin precheck` passes, and you have read every warning of `check`. See [Check levels](./cli-reference#check-levels).
- [ ] `description` and `short_description` in `plugin.toml` say what the plugin does and when to use it. The Agent, the part of N.E.K.O that carries out tasks, chooses plugins by them. See [plugin.toml](./plugin-toml).
- [ ] Every entry has a `description`, and returns `Ok(...)`, `Err(...)` or its declared model. See [Entries](./entries#output-contract).
- [ ] Entries set `llm_result_fields`. Without it, the character usually learns only that the call is done. See [Controlling what the AI sees](./entries#controlling-what-the-ai-sees).
- [ ] Entries that need valid input use a Pydantic model in `params=`. An `input_schema` is only shown to callers and not checked. See [Use a Pydantic model](./entries#many-parameters-use-a-pydantic-model).
- [ ] Every permission is [declared with a reason](./permissions#declare-what-you-use), and the plugin [copes with a refusal](./permissions#handle-a-refusal).
- [ ] Slow entries set `timeout=`. See [Timeouts](./runtime-model#timeouts).
- [ ] `startup` returns fast, and no important data is saved only in `shutdown`. See [Starting, stopping and crashes](./runtime-model#starting-stopping-and-crashes).
- [ ] Data the user would miss is in the store, the database or `self.data_path()`. Attributes of `self` are lost at every reload. See [Storage](./storage).
- [ ] Calls to other plugins handle `Err`. See [Call another plugin](./sdk-reference#call-another-plugin).
- [ ] Packages are pure Python, or the plugin ships a `uv.lock`. See [Packages with compiled code](./project-python-packages#packages-with-compiled-code).
- [ ] The Git repository contains no keys, tokens or personal data. A package you build on your own computer also packs files that Git ignores: see [What goes into a package](./cli-reference#what-goes-into-a-package).

Then go on with [Publish and update a plugin](./cli).
