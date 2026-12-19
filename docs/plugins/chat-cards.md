# Chat cards and views

Show a small HTML card with buttons, either as a message in the chat (a card) or as a tab in the NekoPower task window (a view). You need no TSX, no JavaScript and no panel.

| | Card | View |
|---|------|------|
| Where | In the chat, between the messages | In the NekoPower task window, next to **Tasks** |
| Create | `await self.ctx.create_card(...)` | `await self.ctx.create_view(...)` |
| How many | As many as you send | One per plugin and character. A new one replaces the old one |
| Good for | An offer, a result, a choice | Progress, something that stays visible |

## A card with a button

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class TeaTimerPlugin(NekoPluginBase):
    @plugin_entry(id="offer_tea", description="Show a card that offers a tea timer.")
    async def offer_tea(self, **_):
        card = await self.ctx.create_card(
            html='<p>Tea for 3 minutes?</p><button data-neko-action="start">Start</button>',
            css="button { padding: 8px 16px; }",
            actions={"start": {"entry": "start_tea", "args": {"minutes": 3}}},
            summary="Start a tea timer?",
        )
        return Ok({"card_id": card.id})

    @ui.action()
    @plugin_entry(
        id="start_tea",
        description="Start the tea timer.",
        metadata={"agent_hidden": True},
    )
    async def start_tea(self, minutes: int, _ctx: dict | None = None, **_):
        # Start your own timer here.
        card_id = (_ctx or {}).get("card_id")
        if card_id:
            card = self.ctx.get_card(card_id)
            await card.update(
                html=f"<p>{minutes} minutes, starting now.</p>",
                summary="Tea timer started",
                actions={},
            )
        return Ok({"message": "Timer started"})
```

Declare the permission in `plugin.toml`. `neko-plugin check` asks for it:

```toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "Show a card with buttons in the chat" }
```

How a button works:

1. `data-neko-action="start"` names a key in `actions`. Only a real `<button>` works.
2. `entry` names an entry of the same plugin. The entry must have `@ui.action`, or the click fails.
3. `args` are the arguments, fixed when you create the card. A card cannot read input fields.
4. While the entry runs, the button is off and the line under the card says "Working…".
5. When the entry ends, that line shows the `message` text from your `Ok({...})`, or "Done".

What to know about the line under the card:

- An `update()` removes it if it takes away the pressed button, or if it comes after the entry has ended. So when you update the card, put the result into `html`, as the example does.
- After an exception, it shows the text of the exception. After `Err(...)`, the text starts with a technical prefix: `Plugin '...' entry '...' execution failed:`. For a problem you expect, return a clear `message` in `Ok({...})`.
- A click does not start the plugin. If the plugin is off or on [standby](./runtime-model#start-on-demand), the line says that it is not running. Do not use `activation = "on_demand"` in a plugin with buttons on cards.

## The calls

| Call | Parameters |
|------|------------|
| `create_card` | `html` and `summary` are required. `css`, `actions` and `target_lanlan` are optional |
| `create_view` | `title` and `html` are required. `css`, `actions`, `summary` (the title by default) and `target_lanlan` are optional |
| `card.update`, `view.update` | Any of `html`, `css`, `summary`, `actions`; a view also takes `title` |
| `view.close()` | Removes the view. There is no such call for a card |
| `get_card(id)`, `get_view(id)` | Gives you the card or view again from its id. `target_lanlan` is optional. It does not check whether the card still exists |

- `update()` changes only what you pass. `actions={}` disconnects the buttons, so change `html` too. `css=""` removes your styles.
- `summary` is the plain text version. It is used when the chat is copied or exported, and as the name for screen readers.
- `target_lanlan` is the character the card belongs to. Without it, the card goes to the character of the current call. All later updates go to the same character.
- A timer or a thread has no current call. Pass `target_lanlan` there. Without it, the card is shown only if exactly one character is open. Otherwise it is dropped.
- `await` returns when the card has been handed over, not when the user sees it. If that fails, you get `CardSubmissionError` (import it from `plugin.sdk.plugin`). Its text ends with one of these [reasons](./push-message#submission-result).

## What the button entry receives

Add `_ctx: dict | None = None` to the entry if you need it:

| Key in `_ctx` | Present when |
|---------------|--------------|
| `card_id` | The call came from a card or a view |
| `view_id` | The call came from a view |
| `lanlan_name` | The call came from a card, a view or the Agent |

The Agent, other plugins and your panel can call the same entry. Use `.get()`, as in the example, so that it works without a card too. The other keys are listed under [What your entry receives](./entries#what-your-entry-receives).

A button can be clicked again in another window. Make the entry safe to run twice if that matters.

`run_update()` and `export_push()` raise an error in an entry that a button called: [only some calls are runs](./sdk-reference#run-update). Show progress with `update()` instead.

## Work that takes minutes

A button stays busy until the entry ends, for about 5 minutes at most. Then the running `async` entry is cancelled, even if it has a longer `timeout`. Do not let the user wait that long. Start a background task, return at once, and update the view from the task:

```python
import asyncio
from html import escape

from plugin.sdk.plugin import CardSubmissionError, NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class DownloaderPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._jobs = set()

    @plugin_entry(id="offer_file", description="Show a file that is ready to download.")
    async def offer_file(self, name: str, **_):
        await self.ctx.create_view(
            title="Download",
            html=f'<p>{escape(name)}</p><button data-neko-action="get">Download</button>',
            actions={"get": {"entry": "download_file", "args": {"name": name}}},
        )
        return Ok({"shown": True})

    @ui.action()
    @plugin_entry(
        id="download_file",
        description="Download one file.",
        metadata={"agent_hidden": True},
    )
    async def download_file(self, name: str, _ctx: dict | None = None, **_):
        view_id = (_ctx or {}).get("view_id")
        view = self.ctx.get_view(view_id) if view_id else None
        job = asyncio.create_task(self._download(name, view))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return Ok({"message": "Download started"})

    async def _download(self, name, view):
        await self._show(view, f"<p>Downloading {escape(name)}...</p>")
        try:
            await asyncio.sleep(40)  # Your real work goes here.
            result = "is ready"
        except Exception as error:
            self.logger.warning("download failed: %s", type(error).__name__)
            result = "could not be downloaded"
        await self._show(view, f"<p>{escape(name)} {result}.</p>")

    async def _show(self, view, html):
        if view is None:
            return
        try:
            await view.update(html=html, actions={})
        except CardSubmissionError as error:
            self.logger.warning("view not updated: %s", error)
```

See [Background work](./runtime-model#background-work). Closing the view does not stop your task.

## HTML and styles

- Scripts and `onclick` do not run. Forms and frames are blocked.
- Links open in the user's browser.
- Images need an `https://` or a `data:` address.
- One call may carry [512 KiB](./push-message#the-whole-push) in all. A larger card, for example with a big `data:` image, raises `CardSubmissionError`.
- Put text from outside through `html.escape()`.
- `html`, `css`, `summary` and `title` must be plain strings, or you get a `TypeError`. `tr(...)` is not accepted, and texts are not translated for you.
- A card takes the font, the text colour and the light or dark scheme of the chat. The background is transparent, with 12 px of padding. If you set a `background`, set `color` too, or the text can become unreadable in the other theme.
- A card grows up to 640 px high. After that it scrolls.

## What cards and views do not do

- The character does not know about them. A card causes no reply, and its content is not given to her. To make her speak, use [`push_message`](./push-message).
- They are not saved. After a restart, or when the card has left the chat, they are gone. If nobody has the chat open, the card is lost.
- An update never brings back a card or view that is gone. Create a new one.

A view also follows these rules:

- The first view opens the task window. Later ones only get a dot on their tab, so the user keeps what they are looking at. An update never changes the tab.
- The user can close a view at any time. Updates to a closed or replaced view are ignored.
