from __future__ import annotations

from dataclasses import dataclass

import pytest

from app import main_server
from app.main_server import character_runtime


@dataclass
class _WebSocket:
    payloads: list[dict]

    async def send_json(self, payload: dict) -> None:
        self.payloads.append(payload)


@dataclass
class _Manager:
    websocket: _WebSocket


SONG_URL = "http://localhost:48916/plugin/music_pusher/ui/uploads/song.mp3?track=2&part=3"


@pytest.mark.asyncio
@pytest.mark.parametrize(("fields", "domains", "urls"), [
    ({"domains": ["localhost"], "http_urls": [SONG_URL]}, ["localhost"], [SONG_URL]),
    ({"metadata": {"domains": ["localhost"], "http_urls": [SONG_URL]}}, ["localhost"], [SONG_URL]),
    (
        {
            "domains": ["localhost"], "http_urls": [SONG_URL],
            "metadata": {"domains": ["other.example"], "http_urls": ["http://other.example/ignored.mp3"]},
        },
        ["localhost"], [SONG_URL],
    ),
    ({"metadata": None}, [], []),
    ({"domains": ["localhost"], "metadata": None}, ["localhost"], []),
    ({"http_urls": [SONG_URL], "metadata": None}, [], [SONG_URL]),
    ({}, [], []),
])
async def test_music_allowlist_event_sends_exact_http_urls(monkeypatch, fields, domains, urls) -> None:
    websocket = _WebSocket([])
    manager = _Manager(websocket)
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda _character: manager)
    monkeypatch.setattr(main_server, "_get_session_manager", lambda _character: manager)

    await main_server._handle_agent_event(
        {
            "event_type": "music_allowlist_add",
            "lanlan_name": "cat",
            **fields,
        }
    )

    assert websocket.payloads == [
        {
            "type": "music_allowlist_add",
            "domains": domains,
            "http_urls": urls,
        }
    ]
