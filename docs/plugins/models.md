# Call an AI model

Your plugin can ask an AI model for text: to summarize, translate, classify or describe an image. You write no address and no API key. You name what you need the model for, and the user decides which model does it.

## Declare a usage

A usage is one purpose, with a name of your choice. Declare it in `plugin.toml`, together with the permission:

```toml
[plugin.models.summary]
label = "Summarize articles"
description = "Turns a long article into three sentences."

[permissions.require]
"plugin_sdk.models:invoke" = { reason = "Summarize the articles you give me" }
```

| Key | Default | Meaning |
| --- | --- | --- |
| The usage name (`summary`) | | Lower-case letters, digits and `_`, starting with a letter, up to 64 characters. Keep it stable: the user's choice is stored under this name |
| `label` | required | What the user reads when choosing a model. Up to 256 characters, no spaces at either end |
| `description` | `""` | One more line for the user, up to 2048 characters |
| `required` | `true` | `false` when the plugin also works without this usage. It only changes what the user is shown |
| `capabilities` | `["text"]` | What the model must be able to do: `text`, `image_input`, `tool_calling`, `streaming`. List all you use |

Any other key is an error.

Declare one usage per purpose. The user can then give a small model the simple work and a strong one the hard work.

## Call the model

```python
from openai import APIError
from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class SummaryPlugin(NekoPluginBase):
    @plugin_entry(
        id="summarize",
        description="Summarize a text in three sentences.",
        timeout=90,
        llm_result_fields=["summary"],
    )
    async def summarize(self, text: str, **_):
        try:
            client = await self.ctx.models.get_client()
            response = await client.chat.completions.create(
                model="summary",
                messages=[
                    {"role": "system", "content": "Summarize the text in three sentences."},
                    {"role": "user", "content": text},
                ],
                max_completion_tokens=400,
            )
        except (APIError, SdkError) as error:
            self.logger.warning("Summary failed: %s", error.code)
            if error.code == "model_usage_not_bound":
                return Err(SdkError("Choose a model under Models on the plugin's page first"))
            return Err(SdkError("The model did not answer. Try again later"))
        return Ok({"summary": response.choices[0].message.content or ""})
```

- `get_client()` returns the official `AsyncOpenAI` client. It comes with N.E.K.O; do not install `openai` yourself.
- `model` is the usage name from `plugin.toml`. The name of a real model does not work here.
- Call `get_client()` inside the function that uses it. Do not keep the client in `self`: it belongs to one [event loop](./runtime-model#do-not-keep-async-objects-for-later), and a call from another one fails with "Connection error". Do not close it.
- Set `timeout=` on the entry. Without it, a call may take 300 seconds. A model gets 60 seconds unless the user allows more, so 90 is a good value. See [Timeouts](./runtime-model#timeouts).
- Only `client.chat.completions.create()` works. Embeddings, files, audio, image generation and the Responses API do not.
- `create()` takes `model`, `messages`, `stream`, `stream_options`, `tools`, `tool_choice`, `parallel_tool_calls`, `max_completion_tokens` or `max_tokens`, `top_p`, `stop` and `response_format`. Any other argument, for example `seed`, fails with `unsupported_parameter`.
- `system` messages come first, before all `user` and `assistant` messages.

### Streaming

Declare `capabilities = ["text", "streaming"]` for the usage. Use `async with`, so that the request ends when you stop early:

```python
stream = await client.chat.completions.create(
    model="summary",
    messages=[{"role": "user", "content": text}],
    stream=True,
)
parts = []
async with stream:
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            parts.append(chunk.choices[0].delta.content)
text = "".join(parts)
```

### Images

Declare `capabilities = ["text", "image_input"]` for the usage, here `[plugin.models.describe]`:

```python
response = await client.chat.completions.create(
    model="describe",
    messages=[{
        "role": "user",
        "content": [
            {"type": "text", "text": "What is in this picture?"},
            {"type": "image_url", "image_url": {"url": image_url}},
        ],
    }],
)
```

`image_url` is an `http(s)` address or a data URL with base64 (`data:image/png;base64,...`; JPEG, PNG, WebP or GIF). Images go to the model as they are: N.E.K.O does not shrink them. With an address, the model service downloads the picture, so it must be public.

A complete plugin with text, image and streaming is in [`docs/examples/model_api_example`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/examples/model_api_example/README.md).

## What the user binds

The user connects each usage to a model slot. A slot is a saved model: address, model name, key, capabilities, timeout. Your plugin never sees any of it.

- **After an installation or an update** each new usage is bound to the slot "Familiar model", the model that N.E.K.O uses for tasks. Most users have to do nothing. If the user removed that slot or a binding, N.E.K.O does not put it back.
- **During development** nothing is bound, because the plugin was never installed. Open the plugin's own page, go to **Models** and pick a slot.
- The user can change it there at any time. The next call uses the new model. Slots themselves are managed in **Developer center > Model slots**, where the user also sees recent calls and token counts.

A plugin starts even when a required usage is not bound. The call then fails with `model_usage_not_bound`. Tell the user to choose a model under **Models** on the plugin's page.

Every call may cost the user money. With the free model, each call counts against the daily limit that the user shares with all plugins and tasks. Do not call a model in a timer without a good reason.

## Limits and errors

| Limit | Value |
| --- | --- |
| Answer length when you give none | 1024 tokens, unless the slot sets another number. Pass `max_completion_tokens` |
| Time for one call | The slot's timeout: 60 seconds by default, at most 300 |
| Calls at the same time | 4 running and 16 waiting, for all plugins together |
| Size | 16 MiB for a request and for a response |
| `temperature` | Accepted and ignored |
| `n` | Only 1 |
| `max_completion_tokens` and `max_tokens` | Only one of the two |
| Automatic retries | The client does not retry. N.E.K.O sometimes sends a request again, see below |

N.E.K.O sends a request again by itself in three cases: a reused connection turned out to be dead, the model service refused the option that counts tokens in a stream, or the slot failed and the user gave it a **Fallback slot**. Each time counts as one more request to that model.

`get_client()` raises `SdkError` with the code `MODEL_GATEWAY_UNAVAILABLE` when N.E.K.O offers no models here, for example in a unit test.

A failed call raises an exception of the `openai` package. `APIError` covers all of them. Read `error.code`:

| `error.code` | HTTP | What to do |
| --- | --- | --- |
| `model_usage_not_declared` | 403 | `model=` does not match a name in `plugin.toml`. Fix the name and reload the plugin |
| `model_usage_not_bound` | 403 | Ask the user to choose a model under **Models** |
| `model_capability_mismatch` | 409 | The chosen model lacks a declared capability. Ask the user to choose another |
| `unsupported_capability` | 400 | You used images, tools or streaming, and the chosen model does not offer it. Declare the capability |
| `host_api_not_configured`, `host_api_unsupported` | 409 | The user has to set up the model in the API settings of N.E.K.O |
| `invalid_request`, `unsupported_parameter`, `unsupported_modality` | 400 | Your request is wrong. `error.param` names the field |
| `request_too_large` | 413 | The request is over 16 MiB. Send less text or smaller images |
| `model_gateway_busy` | 429 | Too many calls at once. Try again later |
| `agent_quota_exceeded` | 429 | The daily limit of the free model is used up. Do not retry |
| `upstream_rate_limited` | 429 | The model service asks for a pause |
| `gateway_timeout`, `upstream_timeout` | 504 | Too slow. Send less text or ask for a shorter answer |
| `upstream_authentication_failed` | 502 | The key in the slot is wrong |
| Other codes with `upstream` | 400, 502 | The model service failed or refused the request |

Any other code means that N.E.K.O could not handle the call, for example because it is closing. A connection that breaks has no code: `error.code` is `None`.

With streaming, an error can also come in the middle, after the first pieces arrived. Keep the loop inside the `try`.

Never log the text you send or receive. It can be private.

The full contract is in [Plugin model slots](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/plugin-model-slots.md).
