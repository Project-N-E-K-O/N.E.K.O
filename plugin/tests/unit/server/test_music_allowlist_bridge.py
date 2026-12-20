from __future__ import annotations

from plugin.server.messaging.proactive_bridge import ProactiveBridge


class _PushSocket:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def send_json(self, event: dict, _flags: int) -> None:
        self.events.append(event)


def test_music_allowlist_bridge_preserves_exact_http_urls() -> None:
    url = "http://127.0.0.1:48916/plugin/music_pusher/ui/uploads/song.mp3"
    socket = _PushSocket()

    ProactiveBridge()._dispatch(
        {
            "plugin_id": "music_pusher",
            "schema": "push_message.v2",
            "visibility": [],
            "ai_behavior": "blind",
            "parts": [
                {
                    "type": "ui_action",
                    "action": "media_allowlist_add",
                    "domains": ["127.0.0.1", "localhost", "::1"],
                    "http_urls": [url],
                }
            ],
        },
        socket,
    )

    assert socket.events == [
        {
            "event_type": "music_allowlist_add",
            "lanlan_name": None,
            "domains": ["127.0.0.1", "localhost", "::1"],
            "http_urls": [url],
            "source": "music_pusher",
            "timestamp": "",
        }
    ]


class _NamedPlugins:
    def get_plugin_display_name_nowait(self, plugin_id: str) -> str | None:
        return {"weather": "天气查询"}.get(plugin_id)


def test_a_hud_text_goes_with_the_name_the_user_knows_the_plugin_by(monkeypatch) -> None:
    from plugin.core import read_facade

    def push(plugin_id: str, visibility: list[str]) -> dict:
        socket = _PushSocket()
        ProactiveBridge()._dispatch(
            {
                "plugin_id": plugin_id,
                "schema": "push_message.v2",
                "visibility": visibility,
                "ai_behavior": "blind",
                "parts": [{"type": "text", "text": "Windy tonight"}],
            },
            socket,
        )
        return socket.events[0]

    monkeypatch.setattr(read_facade, "get_plugin_host_read_facade", _NamedPlugins)
    assert push("weather", ["hud"])["source_label"] == "天气查询"
    # Unknown right now, or not for the HUD: nothing is made up, main_server falls back to the id.
    assert "source_label" not in push("unheard_of", ["hud"])
    assert "source_label" not in push("weather", ["chat"])

    def broken() -> None:
        raise RuntimeError("registry is busy")

    monkeypatch.setattr(read_facade, "get_plugin_host_read_facade", broken)
    event = push("weather", ["hud"])
    assert (event["text"], "source_label" in event) == ("Windy tonight", False)


def test_a_hud_text_from_the_old_silent_switch_says_so_to_main_server(monkeypatch) -> None:
    from plugin.core import read_facade

    def push(**extra) -> dict:
        socket = _PushSocket()
        ProactiveBridge()._dispatch(
            {
                "plugin_id": "weather",
                "schema": "push_message.v2",
                "visibility": ["hud"],
                "ai_behavior": "blind",
                "parts": [{"type": "text", "text": "Windy tonight"}],
                **extra,
            },
            socket,
        )
        return socket.events[0]

    monkeypatch.setattr(read_facade, "get_plugin_host_read_facade", _NamedPlugins)
    assert push(legacy_silent=True)["legacy_silent"] is True
    # Only a real True from the SDK counts.
    assert "legacy_silent" not in push()
    assert "legacy_silent" not in push(legacy_silent="yes")


def test_proactive_bridge_forwards_plugin_event_ttl() -> None:
    socket = _PushSocket()

    ProactiveBridge()._dispatch(
        {
            "plugin_id": "demo_plugin",
            "schema": "push_message.v2",
            "visibility": [],
            "ai_behavior": "respond",
            "parts": [{"type": "text", "text": "urgent cue"}],
            "metadata": {"expires_in_s": 12.5},
        },
        socket,
    )

    assert socket.events[0]["expires_in_s"] == 12.5


def test_proactive_bridge_ignores_an_oversized_expiry() -> None:
    socket = _PushSocket()

    ProactiveBridge()._dispatch(
        {
            "plugin_id": "demo_plugin",
            "schema": "push_message.v2",
            "visibility": [],
            "ai_behavior": "respond",
            "parts": [{"type": "text", "text": "urgent cue"}],
            "metadata": {"expires_in_s": 10 ** 400},
        },
        socket,
    )

    assert len(socket.events) == 1
    assert "expires_in_s" not in socket.events[0]
    assert "expires_in_s" not in socket.events[0]["metadata"]
