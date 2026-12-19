# Plugin hot reload on source change

**Historical snapshot, October 2026.** This note records why the feature was added. For how it works now, read [Hot reload while developing](/plugins/runtime-model#hot-reload-while-developing).

- **Change:** the plugin server can watch the source of running plugins and reload a plugin when its `*.py` files or its `plugin.toml` change. It is off by default. `NEKO_PLUGIN_HOT_RELOAD=true` turns it on.
- **Affected API:** none. Plugins do not have to change, and the **Reload** button works as before.
- **Choices made:** the watcher compares file times and sizes instead of using system file events, so it needs no extra library and behaves the same on every system. It reloads only running plugins. A broken edit keeps the old version running. An automatic reload does not change whether a plugin starts with N.E.K.O.
- **Tests:** [test_plugin_hot_reload_service.py](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/tests/unit/server/test_plugin_hot_reload_service.py).
