# `push_message`: from v1 to v2

This page is for authors of older plugins. It maps every old parameter of `push_message()` to the current form. How `push_message()` works today is described in [Message delivery](/plugins/push-message).

The old parameters still work. `neko-plugin check` lists every call that uses one. At run time they also cause a `DeprecationWarning`, which Python hides by default. The old parameters will be removed in a later release.

## Before and after

```python
# Old
self.push_message(
    message_type="proactive_notification",
    description="Download",
    content="The download is finished.",
    delivery="passive",
)

# New
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "The download is finished."}],
    metadata={"description": "Download"},
)
```

## Old to new

| Old | New |
|---|---|
| `message_type="proactive_notification"` | Remove it |
| `content="X"` | `parts=[{"type": "text", "text": "X"}]` |
| `delivery="proactive"`, `reply=True` | Remove it. This is the default |
| `delivery="passive"` | `ai_behavior="read"` |
| `delivery="silent"`, `reply=False` | `visibility=["chat"], ai_behavior="blind"` if the user should see the text for good. `visibility=["hud"], ai_behavior="blind"` shows it as one line in the task HUD for a few seconds, which the old form does not: its text only reaches the status line of the NekoPower panel |
| `binary_data=data, mime="image/png"` | `parts=[{"type": "image", "data": data, "mime": "image/png"}]` |
| `binary_url="https://..."` with an image | Download the image, then use `data` as above, or `await self.ctx.images.upload(data)` for a large one. Website addresses are ignored |
| `binary_data` or `binary_url` with audio or video | No replacement as a part: `audio` and `video` parts are accepted but never delivered. Play audio with the action `media_play_url` |
| `message_type="music_play_url"` | `parts=[{"type": "ui_action", "action": "media_play_url", "url": "...", "name": "...", "artist": "..."}], ai_behavior="blind"`. These values were keys of `metadata` before |
| `message_type="music_allowlist_add"` | `parts=[{"type": "ui_action", "action": "media_allowlist_add", "domains": [...], "http_urls": [...]}], ai_behavior="blind"`. These values were keys of `metadata` before |
| `self.register_music_domains(...)` | Removed, calling it fails. Use `media_allowlist_add` as above |
| `description="X"` | Remove it, or keep it as `metadata={"description": "X"}`. It is only a label in logs and message records |
| `unsafe=True` | Remove it |
| `fast_mode=True` | Remove it. Messages are then sent one by one. If your plugin sends very many, use [`coalesce_key`](/plugins/push-message#keep-waiting-pushes-fresh) |

If one call mixes old and new parameters, the new ones win: `visibility` or `ai_behavior` hides `delivery` and `reply`, and `parts` hides `content`, `binary_data` and `binary_url`.

## Things to check after the change

- `visibility` and `ai_behavior` are two separate settings. The old `delivery="silent"` did two things at once: it hid the message from her and wrote it into the status line of the NekoPower panel, where it is easy to miss. With `visibility=["hud"]` it also pops up in the task HUD, see [The two axes](/plugins/push-message#the-two-axes).
- One push can now carry text and images together. Merge calls that only belonged together.
- `push_message()` returns a dict. Look at `submitted` if you must know whether the push was sent. See [Submission result](/plugins/push-message#submission-result).
