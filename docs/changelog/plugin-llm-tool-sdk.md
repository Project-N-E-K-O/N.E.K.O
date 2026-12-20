# Plugin SDK: `@llm_tool` decorator

**Historical snapshot.** This page records when plugin tools were added and what stopped working later. It is not a guide. To write a tool, read [Tools the character can call](/plugins/tool-calling).

| Date | Change |
|---|---|
| 2026-04-30 | The SDK got `@llm_tool`, `register_llm_tool`, `unregister_llm_tool` and `list_llm_tools`. The plugin server registers the tool, passes on the calls and removes the tool when the plugin stops |
| 2026-12-01 | `POST /api/tools/register`, `/unregister`, `/clear` and `/release-host` accept only the plugin server. Every other caller gets HTTP `403` with `tool_registration_forbidden` |

## What to change in an old plugin

A plugin that sends its own requests to `/api/tools/register` and runs its own HTTP server for the calls no longer works. Replace all of it:

1. Put `@llm_tool` on an `async def` method of the plugin class, or call `self.register_llm_tool(...)` if the parameters are known only at run time.
2. Delete the registration requests, the retry loop, the callback server and the cleanup on shutdown.
3. Return the value itself instead of `{"output": ...}`. Keep `{"output": ..., "is_error": True}` for failures.

Do not poll `GET /api/tools` to find out whether a tool is registered. Use `register_llm_tool_async`, which returns the answer, see [Register at run time](/plugins/tool-calling#register-at-run-time).
