# neko_reply — reply policy and persona

`neko_reply` is a built-in plugin that answers QQ messages through a policy table
instead of always-on auto-reply:

- separate probabilities for private chats, group chats, and preference-keyword hits;
- wake words that always answer, and `@bot` as an always-answer trigger in groups;
- persona prompt rendered through the host model gateway;
- `[…]` (configurable) as the model's "stay silent" marker;
- optional bubble splitting and per-character typing delay.

## Why a plugin-owned connection

The plugin keeps its own `ChatConnector` (`utils.connection.qq.factory.create_qq_connection`)
and drains `receive_message()` itself, as documented in
`utils/connection/base.py` ("a plugin that owns its own connection can also attach
its own sink"). That keeps the plugin editable without touching the main app, and it
does not introduce a second copy of the OneBot protocol: the transport, token,
reverse/forward WS and Open Platform handling all stay in the existing connection
layer. When the connection contract is extracted (roadmap item B2), only the
factory import in this plugin changes.

## Configuration

`plugin.toml` carries four sections:

| Section | Keys |
| --- | --- |
| `[connection]` | `onebot_url`, `token`, `mode` (`napcat` / `napcat_forward` / `open_platform`) |
| `[persona]` | `name`, `prompt` |
| `[reply]` | `private_probability`, `group_probability`, `preference_probability`, `preference_keywords`, `wake_words`, `silence_marker`, `bubble_split`, `bubble_separator`, `typing_delay_ms` |
| `[models]` | `name` (declared model usage), `max_tokens` |

The plugin needs the `plugin_sdk.models:invoke` permission so it can call the bound
chat model; no provider credential is stored in the plugin.

## Entries

- `reply_status` — connection/policy/model status.
- `test_policy` — evaluate one sample message and report the decision reason
  without sending anything.
- `restart_connection` — rebuild the QQ connection after a config change.

## Scope

Deliberately out of scope for this first PR: vision input, image generation,
personal/group memory, proactive interjection, Qzone/Bilibili/mail. The submission
guide ranks those as separate items; they should not ride along with the reply
policy.

## Known limitation

The model usage name defaults to `chat`; bind that usage to the persona model in
the plugin settings. If the host exposes named usages only, change `[models].name`
to the bound usage id.
