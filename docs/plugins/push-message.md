# Message delivery

`push_message()` sends something from your plugin into the conversation at any time: news for the character to talk about, background she should know, a chat bubble, or a song. This page also explains how the result of an entry reaches her.

The smallest complete example. She suggests a stretch right after the plugin starts, and then every hour:

```python
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, timer_interval


@neko_plugin
class StretchPlugin(NekoPluginBase):
    @timer_interval(id="stretch", seconds=3600, description="Suggest a short stretch.")
    async def stretch(self, **_):
        self.push_message(
            parts=[{"type": "text", "text": "It would do {MASTER_NAME} good to stand up and stretch for a minute."}],
            metadata={"speech_only": True},
        )
```

She does not read the text out. She gets it as a message from your plugin and answers in her own words. [`speech_only`](#speech-only-speech-only) says that she only has to speak, not to use a tool. How to write such texts: [Writing for the character](./character-dialogue).

Declare the permission in `plugin.toml`, with a reason for the user. See [Permissions](./permissions#declare-what-you-use).

```toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "Let her suggest a short stretch" }
```

## Which call do I need

| You want to | Use |
|---|---|
| Tell her something, show text or an image, play a song | `self.push_message(...)`, this page |
| Report the result of an entry she was asked to run | The entry's return value, see [`finish()` delivery modes](#finish-delivery-modes) |
| Answer a tool she called | The tool's return value, see [What to return](./tool-calling#what-to-return) |
| Show buttons or your own layout in the chat or in the task window | `create_card()` / `create_view()`, see [Cards](./chat-cards) |
| Put an image right after one of her replies | `ctx.reply_tail`, see [Images after a reply](./reply-tail) |

Use one way for one event. An entry that pushes with `ai_behavior="respond"` and also returns a normal result gives her the same news twice.

## Parameters

`self.push_message(...)` is a normal function. Do not `await` it. Pass every argument by name.

| Parameter | Default | Meaning |
|---|---|---|
| `parts` | none | The content: a list of dicts, see [`parts` types](#parts-types) |
| `visibility` | `[]` | Where the user sees the parts: `"chat"`, `"hud"`, both, or nowhere |
| `ai_behavior` | `"respond"` | What she does with the parts: `"respond"`, `"read"` or `"blind"` |
| `target_lanlan` | none | Name of the character who gets it, see [Who receives it](#who-receives-it) |
| `priority` | `0` | Order among waiting `respond` pushes. The higher number goes first |
| `coalesce_key` | none | A newer push replaces a waiting one with the same key, see [below](#keep-waiting-pushes-fresh) |
| `metadata` | none | Two keys have a meaning: [`speech_only`](#speech-only-speech-only) and [`expires_in_s`](#keep-waiting-pushes-fresh). Your own keys are stored with the message |
| `source` | `""` | A free tag stored with the message. The user does not see it: chat bubbles carry your plugin ID |

- An unknown value in `visibility` or `ai_behavior` raises `ValueError`.
- A wrong type raises `TypeError`, for example `visibility="chat"` instead of `["chat"]`, a part that is not a dict, or `data` that is not bytes.
- An unknown part `type` or an unknown `action` raises nothing and does nothing.

The older parameters (`message_type`, `content`, `binary_data`, `delivery`, `reply` and others) still work, but `neko-plugin check` warns about them. They will be removed in a later release. See the [old-to-new table](/changelog/plugin-push-message-v2).

### The two axes

`visibility` and `ai_behavior` are independent. The first is about the user, the second about the character.

| `visibility` | What the user sees |
|---|---|
| `[]` (default) | Nothing from your plugin, only her reply if there is one |
| `["chat"]` | Text and images in a chat bubble with your plugin ID on it |
| `["hud"]` | One line in the task HUD, the small floating window that shows running tasks, with your plugin's name on it. It leaves after about 4 seconds, a long text a little later. With no task running, the HUD comes out by itself to say it |

Use `"chat"` for everything the user must see: a line in the HUD is gone after a few seconds. Both need her page, the window that shows her, to be open at that moment. Otherwise the text is lost.

Six things to know about the line in the HUD:

- It is for text the user can see nowhere else. If you also pass `"chat"`, or use `ai_behavior="respond"`, no line appears. The text then only reaches the status line of the small panel behind the **NekoPower** button.
- The old `delivery="silent"` and `reply=False` make no line appear either: the text only reaches that status line, as it always did. Pass `visibility=["hud"], ai_behavior="blind"` for the line.
- Keep it short. While the HUD is folded, at most the first 8 lines show. The user sees the whole text by opening the HUD.
- Only your newest text counts. A push that arrives while your previous line is showing waits for it to end, and replaces any other that waits.
- Your plugin can make the line pop up three times a minute at most. After that, the newest text waits.
- The user can turn the task HUD off. Then nothing shows.

| `ai_behavior` | What she does |
|---|---|
| `"respond"` (default) | Reads the parts and starts a reply as soon as she is free |
| `"read"` | Reads the parts and stays quiet. She may mention them later |
| `"blind"` | Never learns about them |

## Common combinations

```python
# 1. She says something about it
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} won the match 3 to 1."}],
    metadata={"speech_only": True},
)

# 2. She knows it, but does not start talking
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": "{MASTER_NAME} started a new match."}],
)

# 3. A chat bubble for the user. She does not learn about it
self.push_message(
    visibility=["chat"],
    ai_behavior="blind",
    parts=[{"type": "text", "text": "Replay: https://example.com/replays/42"}],
)

# 4. Text and an image, for both of them
self.push_message(
    visibility=["chat"],
    parts=[
        {"type": "text", "text": "The final scoreboard of {MASTER_NAME}'s match."},
        {"type": "image", "data": image_bytes, "mime": "image/png"},
    ],
)
```

To show the user all details and have her say only the main point, send two pushes: one like number 3 with the details, one like number 1 with the short version.

## `parts` types

| `type` | Fields | Effect |
|---|---|---|
| `text` | `text` (a string) | Text |
| `image` | `data` (bytes) and `mime`, or the part that [`ctx.images.upload()`](#image-upload-ctx-images-upload) returns | An image |
| `ui_action` | `action` and its own fields | Plays audio, see [below](#play-audio) |
| `audio`, `video` | | Accepted but never delivered, neither to her nor to the chat |

- **Write sentences, not JSON.** If the whole text of a push is a JSON object, she gets only the value of its `message` or `content` key. If it has neither, or if the text is a JSON array, she gets just "Notification received". The HUD shows the same cut version. The chat bubble shows the original text.
- **Image addresses do not work.** An image part whose `url` points to a website is ignored. Download the image in your plugin and send the bytes. A part with both `data` and `url` is dropped.
- **Image formats.** The chat bubble shows PNG, JPEG, GIF, WebP and BMP, and only if `mime` starts with `image/`. An image may have at most 300 frames, and frames × width × height may be at most 16777216. A still image counts as one frame. Above that, the bubble leaves the image out.
- **Order.** The chat bubble keeps the order of your parts. She gets all images first and then all texts as one block. To say which image is which, write it in one text: "The first image is …, the second is …".
- **Animation.** A GIF, WebP or APNG moves in the chat bubble if you send its bytes in `data`. She sees only the first frame.
- **Formatting.** Chat bubbles render Markdown. If spaces and line breaks must stay exactly as they are, use a [card](./chat-cards) with `<pre><code>`.
- **Links, file paths and code** can be shortened before she reads them, see [Links, paths and code](./character-dialogue#links-paths-and-code). Put them in a chat bubble.

### Role-aware text

Write `{MASTER_NAME}` for the user and `{LANLAN_NAME}` for the character. N.E.K.O fills in the names. In an f-string you need double braces: `{{MASTER_NAME}}`. Details: [Names in your text](./character-dialogue#names-in-your-text).

### Play audio

The chat page plays audio only from a built-in list of music sites. For any other source, add the host. Do it in every push that plays something, because the page forgets added hosts when it reloads.

```python
from urllib.parse import quote

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry

MUSIC_HOST = "music.example.com"


@neko_plugin
class RadioPlugin(NekoPluginBase):
    @plugin_entry(id="play_track", description="Play one track of the radio archive by its ID.")
    async def play_track(self, track_id: str, **_):
        url = f"https://{MUSIC_HOST}/tracks/{quote(track_id, safe='')}.mp3"
        result = self.push_message(
            ai_behavior="blind",
            parts=[
                {"type": "ui_action", "action": "media_allowlist_add", "domains": [MUSIC_HOST]},
                {"type": "ui_action", "action": "media_play_url", "url": url, "name": track_id},
            ],
        )
        if not result["submitted"]:
            return Err(SdkError("the player could not be reached"))
        return Ok({"reply": f"Asked the player to play {track_id}."})
```

| `action` | Fields |
|---|---|
| `media_play_url` | `url` (required), `name`, `artist` |
| `media_allowlist_add` | `domains`: list of host names for `https://` addresses, subdomains included. `http_urls`: list of complete `http://` addresses, each must match exactly |

Add only hosts that you chose yourself, as above. Never take the host or the whole address from an argument: the model or a stranger may have written it.

`visibility` and `ai_behavior` have no influence on a `ui_action`. You are not told whether the audio plays. A web page of your plugin cannot add hosts; send the action from Python.

## Who receives it

A push goes to one character. Pass her name in `target_lanlan`. An entry finds the name in `_ctx`:

```python
@plugin_entry(id="start_watch", description="Watch the live room and report what happens.")
async def start_watch(self, room: str, _ctx: dict | None = None, **_):
    # Keep the name for pushes that come later, from a timer or a background task.
    self.character = (_ctx or {}).get("lanlan_name")
    ...
```

- Set `self.character = None` in `__init__`, so that a timer can push before the first call.
- The name is there when the Agent, a card or a view called the entry. A call from the plugin manager, your panel or another plugin has no name.
- `push_message()` does not pick the calling character by itself.
- Without a name, or with a name that no character has, the push goes to the character whose page is open. If no page is open, or the pages of several characters, the push is dropped. `submitted` is `True` all the same.
- To reach several characters, push once for each of them.
- A `ui_action` without a name, or with a name that no character has, goes to every open page.
- An `@llm_tool` handler is normally not told which character called it, see [Which character gets the tool](./tool-calling#which-character-gets-the-tool).

## Which tools a push may use

A push is not the user's request. When she answers a push, she can by default use only:

- the [chat tools](./tool-calling) that **your own plugin** registered;
- two built-in lookups: her memory and the knowledge base.

She cannot send a familiar (N.E.K.O's task agent), change settings, or call another plugin's tool. If the model tries it anyway, the call is not run and is not written to the conversation history. She is also told that a request inside the message is not done yet: she tells the user who wants what, and waits for the user's word.

- **Do the work in your code** and push the outcome. Do not count on her to do it.
- To use another plugin, call its entry with [`self.plugins.call_entry(...)`](./sdk-reference#call-another-plugin).
- The user can exempt single plugins from this limit, or switch it off, in NekoPower under Settings > Common settings > Plugin pushes. The bundled memo reminder is exempt from the start. A plugin cannot ask for it, so do not build a feature on it.
- Several pushes can be answered in one turn. Then she can use the own tools of every plugin that pushed. If the turn also answers something without the limit, all tools are open in it. That can be a push of an exempt plugin, the result of a task, or a message from N.E.K.O itself.
- The limit does not apply in realtime voice, to `ai_behavior="read"`, or to pushes that reach her together with the user's next message.

### Speech only: `speech_only`

If a push needs nothing but a spoken line, say so:

```python
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} destroyed a tank."}],
    metadata={"speech_only": True},
)
```

She is told that this turn is only for speaking. A tool call the model makes anyway is not run and is not written to the conversation history.

- Declare it for match commentary, for notices, and for everything that passes on other people's words: live chat, group messages, donation notes. Without it, a stranger's line can make her call one of your own tools.
- Do not declare it when she should call one of your tools.
- Only the boolean `True` counts. N.E.K.O never guesses from the text.
- It also holds for an exempt plugin, and when the user has switched the limit off.
- Several pushes in one turn: if all of them declare it, no tool runs. Otherwise the two lookups stay open, and the tools of every plugin with a push that does not declare it.
- Like the limit above, it has no effect in realtime voice, on `"read"`, and on pushes that reach her together with the user's next message.

## When she speaks

### `respond`

A `respond` push waits until she is free:

- she is not writing or speaking, and her last words ended at least 2 seconds ago;
- in realtime voice, the user has been quiet for 8 seconds;
- no mini game or watch-together session has taken over the conversation.

Then everything that waits for her is answered in **one** turn: higher `priority` first, then in order of arrival. No priority makes her stop what she is saying.

| Case | What happens |
|---|---|
| A push waits longer than 90 seconds because she is busy | It is dropped |
| More than 50 pushes wait for one character, or more than 32 MiB of images | Pushes with the lowest priority are dropped, the newest first |
| The user has sent her away (cat mode), or the page of the character you named is closed | Up to 50 pushes wait **without a time limit**. After that the oldest is dropped. She answers them when she is back |

### `read`

- In text chat she gets it together with the user's next message.
- An active GPT-Live connection accepts silent context immediately without asking her to speak. Standby queues it until wake. A single update over 500 tokens including its wrapper waits for renewal or text chat if there is no usable summary. Other voice routes may wait for background renewal. Use `respond` to request speech.
- Up to 50 pushes wait. After that the oldest is dropped. There is no time limit.

### Keep waiting pushes fresh

You are not told when a push is dropped, replaced or spoken. For scores, progress, sensor values and everything else that gets old, set both of these:

```python
self.push_message(
    ai_behavior="read",
    parts=[{"type": "text", "text": f"The score is now {home} to {away}."}],
    coalesce_key=f"{self.plugin_id}:score",
    metadata={"expires_in_s": 60},
    target_lanlan=self.character,
)
```

- `coalesce_key`: a new push replaces a waiting push with the same key. Use one key for each kind of message. All plugins share the keys, so start yours with your plugin ID. Without a key nothing is replaced.
- `metadata["expires_in_s"]`: if the push still waits after this many seconds, it is dropped. It must be a number above 0. Anything else is ignored.

Both apply to `respond` and `read`. An image already sent to a model cannot be withdrawn.

## Size limits

### Text

| Text | Limit |
|---|---|
| What she reads of one push | 1,000 tokens |
| What she reads in one turn, all waiting pushes together | 3,000 tokens |
| The text in the HUD | 200 tokens |

Longer text is cut at the end. `read` pushes that no longer fit into a turn are not cut: they wait for the next one. The chat bubble shows the full text.

### Images

| Images for | Count | Total size |
|---|---|---|
| `respond` | 8 | 8 MiB |
| `read` | 3 | 8 MiB |
| `["chat"]` | 8 | 8 MiB for images in `data`, no limit for uploaded ones |

- `respond`: she gets the first 8 images of a push. The limit also holds for the whole turn. A push whose images do not fit waits for her next turn.
- `read`: N.E.K.O takes the first 8 images of a push, and in text chat keeps the **last** 3 of them. All plugins share these 3 places. Images are dropped when no conversation is running.
- She sees at most 1280 × 720 pixels, whatever you send. The chat bubble keeps the size you sent.
- GPT-Live uses the configured image analysis route to caption `read` images. This may incur charges. Only the latest pending picture event per plugin is kept. Each distinct image gets at most one analysis attempt per voice session. Failed images keep their text and same-source follow-ups in order for text chat. Other plugins can continue. Other voice routes without native vision may still drop `read` images and use descriptions for `respond` where supported.

### The whole push

A push with all its parts and metadata may have at most `MESSAGE_PLANE_PAYLOAD_MAX_BYTES` = 524288 bytes (512 **KiB**). An image in `data` takes 4/3 of its file size, so a single image may have about **383 KiB**. Both numbers are the default: whoever runs N.E.K.O can change the limit with the variable `NEKO_MESSAGE_PLANE_PAYLOAD_MAX_BYTES`.

A push that is too big is not sent at all, and its text is lost with it. The result says `payload_too_large`, and the plugin log names the part that is too big. For a larger image use `ctx.images.upload()`.

## Image upload: `ctx.images.upload()`

It takes an image that is too big for `data` and returns an image part for `push_message()`:

```python
try:
    image_part = await self.ctx.images.upload(image_bytes)
except Exception as error:
    # Too big, not an image, or no answer in time.
    self.logger.warning("image not uploaded: %s", type(error).__name__)
else:
    self.push_message(
        visibility=["chat"],
        parts=[{"type": "text", "text": "The photo {MASTER_NAME} asked for."}, image_part],
    )
```

The upload alone shows nothing and tells her nothing. Push the part soon and do not store it. The image is kept in memory only: it is gone after a restart, or when many newer images arrive.

| Limit | Value | Over the limit |
|---|---|---|
| File size | `MAX_SOURCE_IMAGE_BYTES` = 33554432 (32 MiB) | `ValueError` |
| Width × height | `MAX_SOURCE_IMAGE_PIXELS` = 16777216 | `ValueError` |
| Size after the conversion to JPEG | `MAX_UPLOADED_IMAGE_BYTES` = 8388608 (8 MiB) | `ValueError` |
| Upload requests per rolling 60 seconds | 120 per plugin, 480 per plugin server | `RuntimeError` |
| Concurrent uploads and queue | 1 active per plugin, 4 active per server, 8 waiting up to 1 s | `RuntimeError` |
| Longest edge | `MAX_IMAGE_EDGE` = 2048 | Scaled down, no error |
| `timeout` | 3 seconds, at most 30 | `TimeoutError` |

A file that is not an image raises `OSError`, and a failed upload raises `RuntimeError`.

The result is always a JPEG with one frame. An animation keeps only its first frame, and transparent areas become white. A `mime` argument is accepted and ignored.

You cannot call it from lifecycle handlers (`startup`, `shutdown`, `freeze` and so on). There it raises `RuntimeError`.

## Submission result

`push_message()` returns a dict. `submitted` says whether the push left your plugin. It does not say that she got it, that she answered, or that audio plays.

```python
result = self.push_message(parts=[{"type": "text", "text": "The download is finished."}])
if not result["submitted"]:
    # Log the reason, never the text of the message.
    self.logger.warning("push not sent: %s", result.get("reason"))
```

| `reason` | Meaning | What to do |
|---|---|---|
| `backpressure` | Too many messages at once | Wait a little, then push again |
| `transport_error` | Sending failed | Wait a little, then push again |
| `transport_unavailable` | There is no connection to N.E.K.O | Wait a little, then push again |
| `payload_too_large` | The push is over the [size limit](#the-whole-push) | Make it smaller. The same push fails every time |

N.E.K.O does not send a failed push again.

If `submitted` is `True` and still nothing happens, check these points:

1. Her page is open, and no other character's page is. Or `target_lanlan` is set. See [Who receives it](#who-receives-it).
2. `ai_behavior` is `"respond"`. A `"read"` push waits for the user's next message.
3. She was not busy for more than 90 seconds. See [When she speaks](#when-she-speaks).
4. The text is a sentence and not JSON. See [`parts` types](#parts-types).

## `finish()` delivery modes

When an entry ends, its result reaches her without `push_message()`. This section applies when the Agent calls your entry directly. The result goes to the character who gave the task, so you do not name her.

When somebody else calls the entry, `delivery`, `result_kind` and `expires_in_s` have no effect. The result goes to the caller: a familiar, the plugin manager, your panel or another plugin. See [How the Agent calls an entry](./entries#how-the-agent-calls-an-entry).

```python
@plugin_entry(
    id="sync_notes",
    description="Synchronise the user's notes.",
    llm_result_fields=["summary"],
)
async def sync_notes(self, **_):
    count = await self.sync_all()
    return await self.finish(data={"summary": f"{count} notes are in sync."}, delivery="passive")
```

`finish()` sends nothing. It only builds the return value, so always write `return await self.finish(...)`. Returning `Ok({...})` is the same as `delivery="proactive"`.

She does not see all of `data`. She sees the fields you list in `llm_result_fields`, or `data["reply"]` if you list none. With neither, she is told only "done". The text is cut at 200 tokens. The full rules are in [Controlling what the AI sees](./entries#controlling-what-the-ai-sees).

| `delivery` | What she does |
|---|---|
| `"proactive"` (default) | Reports the result as soon as she is free, as with [`respond`](#respond) |
| `"passive"` | Stays quiet and learns it later, as with [`read`](#read) |
| `"silent"` | Never learns about it |

In all three cases the NekoPower task window lists the finished task for the user, with the first words of the result.

`reply=True` and `reply=False` are the deprecated names for `"proactive"` and `"silent"`.

### Result semantics: task report vs event

By default she is told that a task of your plugin is finished, and that she should report it. For a status query or a "started" receipt this sounds wrong. Declare the result as an event. Then she gets it as a new message to respond to:

```python
@plugin_entry(
    id="service_status",
    description="Check whether the recorder is running.",
    llm_result_fields=["summary"],
    metadata={"result_kind": "event", "expires_in_s": 30},
)
async def service_status(self, **_):
    return Ok({"summary": "The recorder is running."})
```

For a single call, pass `meta={"agent": {"result_kind": "event", "expires_in_s": 10}}` to `finish()`. It wins over the entry's `metadata`.

`expires_in_s` drops the result if it still waits after that many seconds. For entry results it works only together with `"event"`. A failed or blocked result is always a task report.
