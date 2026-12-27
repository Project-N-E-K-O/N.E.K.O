# Writing for the character

Text from your plugin reaches the character in three places: the description of a tool, the result of a call, and a push. She reads it as a note and then speaks in her own words. This page shows how to write such notes.

A good note says what happened, in one or two plain sentences:

```python
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME}'s screen recording is finished. It has 2 clips."}],
    metadata={"speech_only": True},
    target_lanlan=self.character,
)
```

`self.character` is her name, saved from an earlier call. See [Who receives it](./push-message#who-receives-it).

- Write facts, a scene, a feeling, or a line she could say. She may use your line as it is or change it; when a turn holds only pushes marked `speech_only` and no task result (outside live voice, and outside pushes delivered along with the user's next message), the prompt asks her to say it in her own voice.
- Keep it short. Leave out IDs, logs, JSON and instructions about your plugin.
- Do not send private data that she does not need.
- Use the names from [Names in your text](#names-in-your-text).

## Before a tool call

The user may be waiting while your tool runs. Then you can ask for a short sign in the tool's `@llm_tool(description=...)`:

> Start a focus timer for the requested number of minutes. When the user is waiting, briefly acknowledge the request before calling the tool. After the call, reply based on the actual result.

The model decides when and how she says it. For a lookup or a silent action, describe only what the tool does and when to use it.

## After a tool call

Return what really happened. If a job was only accepted, say "accepted", not "done". If it failed, return an error with a short explanation she can use:

```python
return {
    "output": {"message": "The timer did not start."},
    "is_error": True,
    "error": "timer_start_failed",
}
```

This form is only for `@llm_tool`. A `@plugin_entry` returns `Err(SdkError("The timer did not start."))` instead, see [Returning success and failure](./entries#returning-success-and-failure).

More about tool results: [What to return](./tool-calling#what-to-return).

## Sharing a scene or a line

Use `push_message()`:

- `ai_behavior="read"` gives her background. She does not start talking.
- `ai_behavior="respond"` makes her say something about it.

A scene can be: "You have been working all afternoon and feel a little tired. If it fits, say 'I could use a short break.'"

With `"respond"`, a scene or a line usually needs no tool. Then add `metadata={"speech_only": True}`, see [Speech only](./push-message#speech-only-speech-only). Always add it when you pass on words that other people wrote.

## What the user should see

Do not make her read out a table, a link or a long text. Show it to the user yourself, and tell her the main point:

```python
# For the user: all details
self.push_message(
    visibility=["chat"],
    ai_behavior="blind",
    parts=[{"type": "text", "text": report}],
    target_lanlan=self.character,
)
# For her: one sentence
self.push_message(
    parts=[{"type": "text", "text": "The weekly report is in the chat. 3 of 5 goals were reached."}],
    metadata={"speech_only": True},
    target_lanlan=self.character,
)
```

For buttons or your own layout use a [card](./chat-cards).

## Links, paths and code

If her replies are spoken (voice chat, or text chat with her voice on), N.E.K.O makes the text of a push or an entry result easier to say before she reads it:

- A web address with a path and more than 48 characters becomes just the host name.
- A file path with two or more folders in it becomes just the file name.
- A code block with more than 4 lines or 240 characters is cut to a short preview.
- A code block with log output is removed if the text also has normal sentences.
- The marks for `**bold**` and inline code are removed.

So she cannot repeat a long link. Put links, paths and code in a chat bubble. There they are not shortened.

## Names in your text

Do not write "the user", "master" or a fixed name in texts for her. Use these two placeholders. N.E.K.O fills them in for the character who gets the text.

| Placeholder | Becomes |
|---|---|
| `{MASTER_NAME}` | The name the user chose for themselves |
| `{LANLAN_NAME}` | The name of the character |

- Write them exactly like this: capital letters, one pair of braces.
- In an f-string write two pairs of braces: `f"{{MASTER_NAME}} has {count} new messages."`
- Do not fill in the names yourself. Your plugin does not know which character gets the text.
- Other braces in the text are safe. JSON or code with `{` does not cause an error.
- If a name is not set yet, the placeholder stays in the text as it is. There is no way to show a placeholder literally while its name is set.

| Where | Filled in |
|---|---|
| `push_message()` text that she reads | Yes |
| `push_message()` text that the user sees (`visibility`) | Yes |
| The result of an entry that the Agent called directly, when she reads it | Yes |
| The same result in the NekoPower task window, or when a familiar (N.E.K.O's task agent) reads it | No |
| The result of an `@llm_tool` | No |
| Cards and views (`create_card()`, `create_view()`) | No |
| Names and descriptions in `plugin.toml` and in decorators | No |

Where it says "No", write "the user" instead.
