# Examples

Five small, complete plugins. Each one does a common job. Copy the one that is closest to yours and change it.

## How to run an example

1. Create a plugin with the id given at the example, here `water_reminder`. From a source checkout, run `uv run neko-plugin init water_reminder`. In the installed app, use **Developer center** > **Plugin forge** > **New plugin**.
2. Replace the content of `__init__.py` with the Python code.
3. Add the tables marked `# plugin.toml` to the end of `plugin.toml`. Keep the rest of the file.
4. Start the plugin and try it. From a source checkout, run `uv run neko-plugin check water_reminder` first, with the id of your plugin.

If you choose another id, rename the class so that it still matches `entry` in `plugin.toml`. New to all this? Start with the [Quick start](./quick-start).

## A reminder she speaks

Id: `water_reminder`. A timer runs every hour and asks the character to say something.

```python
from plugin.sdk.plugin import NekoPluginBase, neko_plugin, timer_interval


@neko_plugin
class WaterReminderPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._first_run = True

    @timer_interval(id="drink_water", seconds=3600)
    async def drink_water(self, **_):
        if self._first_run:  # a timer also runs right after the start
            self._first_run = False
            return
        result = self.push_message(
            parts=[{"type": "text", "text": "An hour has passed. Remind {MASTER_NAME} to drink some water."}],
            metadata={"speech_only": True},
        )
        if not result["submitted"]:
            self.logger.warning("reminder not sent: %s", result.get("reason"))
```

```toml
# plugin.toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "Remind you to drink water every hour" }
```

- The reminder comes only while the plugin runs. In `config.example.toml`, change `auto_start = false` to `true`. This suggests that the plugin starts together with N.E.K.O. The user decides. A Plugin forge project never starts by itself.
- The text is a note for her, not a fixed line. She says it in her own words. N.E.K.O replaces `{MASTER_NAME}` with the user's name.
- `speech_only` keeps her from using a tool in this answer. She only speaks.
- `seconds` must be a plain number. `neko-plugin check` rejects a variable there.
- A timer does not know any character, so the example sets no `target_lanlan`. The message then goes to the character whose page is open. See [Who receives it](./push-message#who-receives-it).
- `submitted` only means that the message left the plugin, not that she spoke.

More: [Message delivery](./push-message), [timers](./decorators#timer-interval), [Writing for the character](./character-dialogue).

## A tool she can call in chat

Id: `pick_one`. The user says "I can't decide between tea and coffee", and she lets the tool choose.

```python
import random

from plugin.sdk.plugin import NekoPluginBase, llm_tool, neko_plugin


@neko_plugin
class PickOnePlugin(NekoPluginBase):
    @llm_tool(
        name="pick_one",
        description="Pick one option at random. Use it when the user cannot decide and wants you to choose by chance.",
        parameters={
            "type": "object",
            "properties": {
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The options to choose from, at least two",
                },
            },
            "required": ["options"],
        },
    )
    async def pick_one(self, options: list[str] | None = None, **_):
        if not isinstance(options, list) or len(options) < 2:
            return {"output": {"reason": "Give at least two options"}, "is_error": True, "error": "too_few_options"}
        return {"choice": random.choice(options)}
```

No extra tables are needed. The tool exists while the plugin runs.

- Write `parameters` yourself. Unlike `@plugin_entry`, it is not built from the signature.
- The arguments are not checked before your method runs. That is why the example gives `options` a default and tests it.
- Every chat tool is sent to the model with each request. Add few of them. For everything else use an [entry](./entries).
- If the plugin is a Plugin forge project with **In development** switched on, she does not see its tools.

More: [Tools the character can call](./tool-calling).

## Fetch something from the web

Id: `outdoor_temperature`. An entry that asks a public weather service for the temperature.

```python
import httpx
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry
from pydantic import BaseModel, Field


class Place(BaseModel):
    latitude: float = Field(ge=-90, le=90, description="Latitude, for example 35.68")
    longitude: float = Field(ge=-180, le=180, description="Longitude, for example 139.69")


@neko_plugin
class OutdoorTemperaturePlugin(NekoPluginBase):
    @plugin_entry(
        id="current_temperature",
        name="Current temperature",
        description="Get the current outdoor temperature at a place",
        llm_result_fields=["summary"],
    )
    async def current_temperature(self, place: Place):
        query = {"latitude": place.latitude, "longitude": place.longitude, "current": "temperature_2m"}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get("https://api.open-meteo.com/v1/forecast", params=query)
                response.raise_for_status()
                degrees = response.json()["current"]["temperature_2m"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            self.logger.warning("weather request failed: %s", type(exc).__name__)
            return Err(SdkError("The weather service did not answer. Try again later."))
        return Ok({"summary": f"It is {degrees} °C there now.", "degrees_c": degrees})
```

```toml
# plugin.toml
[permissions.require]
"system.network:connect" = { reason = "Ask Open-Meteo for the temperature", hosts = ["api.open-meteo.com"] }
```

`httpx` is a third-party library. In the plugin's `pyproject.toml`, change `dependencies = []` to:

```toml
dependencies = ["httpx==0.28.1"]
```

Then run `uv run neko-plugin sync outdoor_temperature --clean`. In the installed app, add the package in the **Dependencies** tab of the project instead. Reload the plugin afterwards.

- Always set a timeout, shorter than the entry's own. Without one, the user may wait 300 s for a server that does not answer.
- Use an async library, and create the client inside the entry. See [Event loops and blocking calls](./runtime-model#event-loops-and-blocking-calls).
- Return a short `Err` message. Do not put the raw response into it.

More: [Permissions](./permissions), [Use Python packages in a plugin](./project-python-packages).

## Notes that survive a restart

Id: `notes`. Three entries that keep text in the plugin's key-value store.

```python
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class NotesPlugin(NekoPluginBase):
    @plugin_entry(
        id="save_note",
        name="Save note",
        description="Save a note under a title. An existing note with that title is replaced",
        llm_result_fields=["summary"],
    )
    async def save_note(self, title: str, text: str, **_):
        saved = await self.store.set(f"note:{title}", text)
        if isinstance(saved, Err):
            return saved
        return Ok({"summary": f"Saved the note '{title}'."})

    @plugin_entry(
        id="read_note",
        name="Read note",
        description="Read the note with a given title",
        llm_result_fields=["text"],
    )
    async def read_note(self, title: str, **_):
        stored = await self.store.get(f"note:{title}")
        if isinstance(stored, Err):
            return stored
        if stored.value is None:
            return Err(SdkError("There is no note with that title."))
        return Ok({"text": stored.value})

    @plugin_entry(
        id="list_notes",
        name="List notes",
        description="List the titles of all saved notes",
        llm_result_fields=["summary"],
    )
    async def list_notes(self, **_):
        keys = await self.store.keys("note:")
        if isinstance(keys, Err):
            return keys
        titles = [key.removeprefix("note:") for key in keys.value]
        return Ok({"summary": ", ".join(titles) or "There are no notes.", "titles": titles})
```

```toml
# plugin.toml
[plugin.store]
enabled = true
```

- Without `[plugin.store]` nothing is saved and no error appears: `set()` does nothing and `get()` returns `None`.
- The store returns `Ok` or `Err`. Check it as shown.
- `list_notes` puts the titles into one string because the AI reads only the length of a list. See [Controlling what the AI sees](./entries#controlling-what-the-ai-sees).

More: [Settings, data and files](./storage).

## Ask an AI model

Id: `summarizer`. An entry that uses a model the user has set up in N.E.K.O. The plugin holds no key and no address.

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry


@neko_plugin
class SummarizerPlugin(NekoPluginBase):
    @plugin_entry(
        id="summarize",
        name="Summarize",
        description="Summarize a text in one or two sentences",
        llm_result_fields=["summary"],
        timeout=120,
    )
    async def summarize(self, text: str, **_):
        client = await self.ctx.models.get_client()
        response = await client.chat.completions.create(
            model="summary",  # the name from plugin.toml, not a model's name
            messages=[
                {"role": "system", "content": "Summarize the text in one or two sentences."},
                {"role": "user", "content": text},
            ],
            max_completion_tokens=256,
        )
        return Ok({"summary": response.choices[0].message.content or ""})
```

```toml
# plugin.toml
[plugin.models.summary]
label = "Summarize text"

[permissions.require]
"plugin_sdk.models:invoke" = { reason = "Summarize the text you give it" }
```

- For a plugin you are developing, choose the model once under **Models** on the plugin's page. Until then the call fails with `model_usage_not_bound`. After an installation, N.E.K.O chooses one by itself.
- The entry sets `timeout`, so a model that does not answer does not keep the user waiting for the default 300 s.
- If the request fails, the client raises, and the entry fails with that error. [Call the model](./models#call-the-model) shows how to catch it and return a message of your own.

More: [Call an AI model](./models).

## Other starting points

| You want | Read |
|---|---|
| A panel with buttons and forms | [Hosted UI](./hosted-ui) |
| A card in the chat | [Chat cards](./chat-cards) |
| Entries made from settings at run time | [Dynamic entries](./entries#dynamic-entries-register-at-runtime) |
| Several files for many entries | [PluginRouter](./router) |
| Calls to another plugin | [Call another plugin](./sdk-reference#call-another-plugin) |

## Real plugins to read

| Plugin | Look here for |
|---|---|
| [memo_reminder](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/memo_reminder) | Reminders at a chosen time that survive a restart, a push to the right character, a retry when a push is not accepted |
| [web_search](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/web_search) | Web requests with retries, fallbacks and a cache, a settings form, a plugin that starts on demand and sleeps when idle |
| [lifekit](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/lifekit) | Many entries split into routers, a panel with a guide, texts in eight languages, chat toolbar buttons, tests |
| [mcp_adapter](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/plugin/plugins/mcp_adapter) | An adapter for an outside protocol, dynamic entries, a panel with actions, state kept across a restart |
| [model_api_example](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/docs/examples/model_api_example) | Model calls with text, an image and a streamed answer |

The first four are part of N.E.K.O, and some of them import internal modules or call private methods. Do not copy that. In your plugin, import only from `plugin.sdk.plugin`, and in an adapter also from `plugin.sdk.adapter`.
