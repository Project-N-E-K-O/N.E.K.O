# Writing for the character

Use the tool description for guidance before a call, the return value for the actual outcome, and a push to share a scene or line with the character.

## Before a tool call

For a foreground action the user is waiting for, you can add a short instruction to that tool's `@llm_tool(description=...)`.

> Start a focus timer for the requested number of minutes. When the user is waiting, briefly acknowledge the request before calling the tool. After the call, reply based on the actual result.

The model may send that acknowledgment as ordinary dialogue in the same turn. Timing and wording depend on the model. For lookups and private actions that need no acknowledgment, describe what the tool does and when to use it.

## After a tool call

Return the state you observed. An accepted job can be reported as accepted. A completion line belongs with a successful result. If the timer never started, use the existing error envelope and give the model a short explanation it can use.

```python
return {
    "output": {"message": "The timer did not start."},
    "is_error": True,
    "error": "timer_start_failed",
}
```

## Sharing a scene or a line

Use `push_message(ai_behavior="read", ...)` to add context without asking the character to interrupt. Use `ai_behavior="respond"` when the update calls for a response. Give the character the relevant scene, feelings or a line. She can use a suitable line as written or deliver it in her own voice.

A scene can say “You've been working all afternoon and feel a little tired. If it fits, say ‘I could use a short break.’” Keep backstage notes short and keep private data in the plugin. For details the user should see directly, use the plugin's chat, HUD or card. You can send a separate, shorter scene to the character.

[Register an LLM tool](./tool-calling.md) · [Choose how to deliver a push](./push-message.md)