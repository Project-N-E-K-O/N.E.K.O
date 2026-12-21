# Images after a reply

With `ctx.reply_tail` your plugin puts an image, such as a sticker, right after one of the character's text replies. The image is only for the user. She does not see it, and it starts no new reply.

The smallest complete example. After about one reply in five, it adds a random GIF from the plugin's `stickers` folder:

```python
import asyncio
import random

from plugin.sdk.plugin import NekoPluginBase, lifecycle, neko_plugin, plugin_entry


@neko_plugin
class StickerPlugin(NekoPluginBase):
    @lifecycle(id="startup")
    async def startup(self, **_):
        try:
            result = await self.ctx.reply_tail.subscribe("after_reply")
        except Exception as error:
            self.logger.warning("stickers are off: %s", type(error).__name__)
        else:
            if not result["ok"]:
                self.logger.warning("stickers are off: %s", result["reason"])

    @plugin_entry(
        id="after_reply",
        description="Called by N.E.K.O after each text reply.",
        metadata={"agent_hidden": True},
    )
    async def after_reply(self, text: str, user_text: str, has_attachments: bool, _ctx: dict | None = None):
        original = (_ctx or {}).get("host_reply")
        if original is None or has_attachments:
            return
        image = await self.select_image(user_text, text)
        if image is None:
            return
        await self.ctx.reply_tail.register(
            original,
            registration_id="sticker",
            parts=[{"type": "image", "data": image, "mime": "image/gif"}],
        )

    async def select_image(self, user_text: str, text: str) -> bytes | None:
        # Put your own choice here. Never log the two texts.
        if random.random() > 0.2:
            return None
        stickers = sorted((self.plugin_dir / "stickers").glob("*.gif"))
        if not stickers:
            return None
        return await asyncio.to_thread(random.choice(stickers).read_bytes)
```

It works only for replies to a message that the user **typed in the chat**. Realtime voice, voice input, messages she starts herself, replies to a push, and messages from the Agent never get such images. To show an image at any other time, use [`push_message()`](./push-message).

Adding images needs the permission `plugin_sdk.main_agent.messages:push`. `subscribe()` also needs `plugin_sdk.main_agent.conversations:read`, because your entry receives the conversation text. Declare them in `plugin.toml`, see [Permissions](./permissions#declare-what-you-use):

```toml
[permissions.require]
"plugin_sdk.main_agent.conversations:read" = { reason = "Choose a sticker that fits the chat" }
"plugin_sdk.main_agent.messages:push" = { reason = "Show stickers after her replies" }
```

## Two ways

| | Who decides | Use it when |
|---|---|---|
| [After a tool call](#fixed-follow-up-after-a-tool-call) | She calls your `@llm_tool` | The image belongs to what she just did with your tool |
| [After any reply](#decide-after-any-reply) | Your plugin, after each reply | Your own rule decides, and she need not know about the image |

In both cases you receive a context named `host_reply` and pass it to `ctx.reply_tail.register()`. It belongs to this one call and this one reply. Pass it on unchanged, do not keep it for later, and do not log it.

## Fixed follow-up after a tool call

Add `reply_tail=True` to the tool. The handler must accept `_ctx` or `**kwargs`:

```python
@llm_tool(
    name="draw_card",
    description="Draw a card from the deck and tell the user which one it is.",
    reply_tail=True,
)
async def draw_card(self, _ctx: dict | None = None, **_):
    card = self.deck.draw()
    original = (_ctx or {}).get("host_reply")
    if original is not None:
        try:
            await self.ctx.reply_tail.register(
                original,
                registration_id="card",
                parts=[{"type": "image", "data": card.image, "mime": "image/png"}],
            )
        except Exception as error:
            self.logger.warning("card image not added: %s", type(error).__name__)
    return {"card": card.name}
```

The image appears when the reply is complete, after its last sentence. Do not wait for the reply inside the tool: she continues only after your tool has returned.

`host_reply` is missing when the reply cannot carry images, for example in realtime voice. The tool must give a useful result without it. Images that she should look at herself are a different thing, see [Pictures](./tool-calling#pictures).

## Decide after any reply

`await self.ctx.reply_tail.subscribe("after_reply")` makes N.E.K.O call your entry `after_reply` after each finished reply. The entry receives:

| Argument | Value |
|---|---|
| `text` | Her reply, as shown in the chat |
| `user_text` | The user's message |
| `has_attachments` | `True` if your plugin already added an image to this reply, for example from a tool |
| `_ctx["host_reply"]` | The context for `register()` |
| `_ctx["lanlan_name"]` | The name of the character |

- Call `register()` before the entry returns. Later calls are refused.
- The return value is ignored. The chat does not wait for your entry.
- A failed, interrupted or empty reply does not call it.
- `metadata={"agent_hidden": True}` keeps the Agent from calling the entry as a task.

Options of `subscribe()`:

| Argument | Default | Meaning |
|---|---|---|
| `role` | none | Name of one character. Without it, replies of all characters count |
| `handler_timeout` | `15.0` | Seconds your entry may take. More than 15 raises an error |

A second `subscribe()` for the same entry replaces the first one and cancels a call that is still running. `await self.ctx.reply_tail.unsubscribe("after_reply")` ends it. Stopping the plugin ends it too.

The entry ID must not start with `_`, and N.E.K.O must know the entry. These work:

- a `@plugin_entry` method of your plugin class;
- a `[[plugin.entries]]` row in `plugin.toml` that names a method of the plugin class;
- an entry added with `register_dynamic_entry()`;
- an entry of a router in `__routers__`: a router class without `prefix`, or a router instance, with its prefix as part of the ID.

An entry of a router that you pass only to `include_router()` does not work, see [PluginRouter](./router). `subscribe()` does not check this. It answers `ok`, but your entry is never called.

N.E.K.O keeps subscriptions in memory. If its main service restarts while your plugin runs, or was not reachable when your plugin started, the subscription is missing. Reload the plugin, or call `subscribe()` again.

## Limits and errors

| Limit | Value |
|---|---|
| Images in one `register()` call | 1 or 2, only parts of type `image` |
| Size of one `register()` call | 2 MiB after encoding, so about 1.5 MiB of image files |
| Image source | `data` with a `mime` that starts with `image/`, or a part from [`ctx.images.upload()`](./push-message#image-upload-ctx-images-upload). Website addresses do not work |
| Format of `data` | PNG, JPEG, GIF, WebP or BMP |
| Pixels of `data` | Frames × width × height at most 16777216, and at most 300 frames. A still image counts as one frame |
| Animation | Kept if you send `data`. An uploaded image keeps only its first frame |
| Life of a `host_reply` | 120 seconds from the start of the call. A reply that takes longer loses the image |
| Chat is collapsed | The image waits until her reply is visible, at most 120 seconds. Then it is dropped |
| Subscriptions | 2 per plugin, 8 for all plugins together |
| Entry calls at the same time | 8 for all plugins together. More are skipped |
| Length of `text` and of `user_text` | 65,536 characters. Above that your entry is not called |

If several plugins add images to one reply, their order is not fixed.

`register()`, `status()` and `cancel()` return a dict. `status` tells what happened. `accepted` is `True` for `registered` and `submitted`.

| `status` | Meaning |
|---|---|
| `registered` | Accepted. It is sent when the reply is complete |
| `submitted` | Sent to the chat page. This is no proof that it was shown |
| `cancelled` | Will not be sent, see `reason` |
| `failed` | Refused or lost, see `reason` |
| `uncertain` | Being sent, or the sending was cut off. Do not send it again |

`await self.ctx.reply_tail.status(original, registration_id="card")` asks for the state again. `await self.ctx.reply_tail.cancel(original, registration_id="card")` takes back an image that is not sent yet. A second `register()` with the same ID and the same context sends nothing new: it returns the current state with `duplicate` set to `True`.

| `reason` | What to do |
|---|---|
| `invalid_context` | Pass `host_reply` unchanged, and within 120 seconds |
| `invalid_attachment` | Pass 1 or 2 parts of type `image`, each with `data` or `url` but not both, and an ID of 1 to 128 characters |
| `attachment_too_large` | Make the image smaller |
| `invalid_image` | The file is not a readable image of these formats, has too many pixels or frames, has no image `mime`, or is a website address |
| `reply_closed` | The reply is already closed. Call `register()` before your tool or entry returns |
| `registration_not_found` | There is no image with this ID |
| `capacity` | Too much is going on for all plugins together. Skip this image. For `subscribe()`, try again later |
| `plugin_capacity` | Only from `subscribe()`: your plugin already has 2 subscriptions. End one first |

Every other reason is a normal loss, for example `reply_interrupted`, `expired`, `connection_changed` or `hook_failed`. The user stopped the reply, the page was reloaded, or your entry failed. Let it go. Nothing is sent again by itself.

All calls can also raise an exception when N.E.K.O does not answer: an `httpx` error after `timeout` seconds (default 5, at most 30). In a tool and in `startup`, catch it as in the examples above, so that a missing image does not break the rest. Do not send the same image again with `push_message()`: the first call may have worked.
