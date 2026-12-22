"""``/api/config/tts_mute``: the mute of her voice, saved without the reset of ``/core_api``.

``POST /api/config/core_api`` with ``{"disableTts": bool}`` (the desktop
shell's toggle) tells every page to reload, ends the sessions and reloads the
config; that stays as it is. ``/tts_mute`` saves the same field and only asks
each session manager to follow it (``schedule_tts_switch_follow``).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.desktop_contract import desktop_fields

ORIGIN = {"Origin": "http://testserver"}


def _csrf_token() -> str:
    from main_routers.system_router import _shared as system_shared

    return system_shared.AUTOSTART_CSRF_TOKEN


class _FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send_text(self, text):
        self.sent.append(text)


class _FakeSessionManager:
    def __init__(self):
        self.is_active = True
        self.websocket = _FakeWebSocket()
        self.session = object()
        self.ended = []
        self.follows = 0

    async def end_session(self, **kwargs):
        self.ended.append(kwargs)

    def schedule_tts_switch_follow(self):
        self.follows += 1


class _FakeAsyncClient:
    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, *_args, **_kwargs):
        return None


@pytest.fixture
def env(monkeypatch, tmp_path):
    from main_routers import config_router
    from main_routers.config_router import core_config
    from utils import config_manager as config_manager_module
    from utils.config_manager.storage_roots import StorageRootsMixin

    storage = StorageRootsMixin.__new__(StorageRootsMixin)
    storage.docs_dir = tmp_path
    storage.app_docs_dir = tmp_path
    storage.load_root_state = lambda: {"mode": "normal"}
    storage.config_dir = tmp_path / "config"
    storage.project_config_dir = tmp_path / "project-config"
    storage.config_dir.mkdir()
    storage.project_config_dir.mkdir()
    storage.save_json_config(
        "core_config.json",
        {"coreApi": "qwen", "coreApiKey": "sk-paid-key", "enableCustomApi": False, "disableTts": False},
    )
    storage._core_config_cache = None

    def saved():
        return json.loads((storage.config_dir / "core_config.json").read_text(encoding="utf-8"))

    def get_core_config(*, strict=False):
        # As ConfigManager.get_core_config: a damaged file raises only when strict.
        try:
            disabled = saved().get("disableTts") is True
        except ValueError:
            if strict:
                raise
            disabled = False
        return {"DISABLE_TTS": disabled}

    storage.get_core_config = get_core_config

    async def _noop(*_args, **_kwargs):
        return None

    reloads = []

    async def _reload_config():
        reloads.append(True)

    mgr = _FakeSessionManager()
    monkeypatch.setattr(config_manager_module, "get_config_manager", lambda *_a, **_k: storage)
    monkeypatch.setattr(core_config, "get_session_manager", lambda: {"Test": mgr})
    monkeypatch.setattr(core_config, "get_initialize_character_data", lambda: _reload_config)
    monkeypatch.setattr(core_config, "ensure_default_yui_voice_for_free_api", _noop)
    monkeypatch.setattr(core_config, "_auto_resolve_provider_urls_for_save", _noop)
    monkeypatch.setattr(core_config, "_core_api_save_lock", asyncio.Lock())
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    app = FastAPI()
    app.include_router(config_router.router)
    return SimpleNamespace(app=app, mgr=mgr, reloads=reloads, saved=saved)


def _headers(**extra):
    return {**ORIGIN, "X-CSRF-Token": _csrf_token(), **extra}


def test_mute_is_saved_and_followed_without_any_reset(env):
    with TestClient(env.app) as client:
        muted = client.post("/api/config/tts_mute", json={"muted": True}, headers=_headers())
        assert muted.status_code == 200
        assert muted.json() == {"success": True, "muted": True}
        assert env.saved()["disableTts"] is True
        assert env.mgr.follows == 1

        # Saved again as it is: the cooldown under way is not started over.
        again = client.post("/api/config/tts_mute", json={"muted": True}, headers=_headers())
        assert again.json() == {"success": True, "muted": True}
        assert env.mgr.follows == 1

        unmuted = client.post("/api/config/tts_mute", json={"muted": False}, headers=_headers())
        assert unmuted.json() == {"success": True, "muted": False}
        assert env.saved()["disableTts"] is False
        assert env.mgr.follows == 2

    # No page reload, no session ended, no config reload.
    assert env.mgr.websocket.sent == []
    assert env.mgr.ended == []
    assert env.reloads == []
    # Only the switch changed.
    assert env.saved()["coreApiKey"] == "sk-paid-key"
    assert env.saved()["coreApi"] == "qwen"


def test_csrf_token_may_come_in_the_body(env):
    with TestClient(env.app) as client:
        r = client.post("/api/config/tts_mute", json={"muted": True, "_csrf_token": _csrf_token()}, headers=ORIGIN)
    assert r.status_code == 200
    assert r.json()["muted"] is True


def test_bad_requests_save_nothing(env):
    with TestClient(env.app) as client:
        for body, headers, status in (
            ({"muted": True}, ORIGIN, 403),  # no CSRF token
            ({"muted": True}, {**ORIGIN, "X-CSRF-Token": "wrong-token"}, 403),
            ({"muted": True}, {"Origin": "https://evil.example", "X-CSRF-Token": _csrf_token()}, 403),
            ({"muted": True}, {**ORIGIN, "Sec-Fetch-Site": "cross-site"}, 403),
            ({"muted": "true"}, _headers(), 400),
            ({"muted": 1}, _headers(), 400),
            ({"muted": True, "disableTts": True}, _headers(), 400),
            ({}, _headers(), 400),
            ([True], _headers(), 400),
        ):
            r = client.post("/api/config/tts_mute", json=body, headers=headers)
            assert r.status_code == status, (body, headers)
            assert r.json()["success"] is False
            if status == 400:
                assert r.json()["error_code"] == "invalid_body"
        r_plain = client.post(
            "/api/config/tts_mute",
            content='{"muted": true}',
            headers=_headers(**{"Content-Type": "text/plain"}),
        )
        assert r_plain.status_code == 415
        assert r_plain.json()["error_code"] == "unsupported_content_type"
        r_broken = client.post(
            "/api/config/tts_mute",
            content='{"muted": tr',
            headers=_headers(**{"Content-Type": "application/json"}),
        )
        assert r_broken.status_code == 400
        assert r_broken.json()["error_code"] == "invalid_json"
    assert env.saved()["disableTts"] is False
    assert env.mgr.follows == 0


def test_get_reads_the_saved_switch(env):
    with TestClient(env.app) as client:
        assert client.get("/api/config/tts_mute").json() == {"success": True, "muted": False}
        client.post("/api/config/tts_mute", json={"muted": True}, headers=_headers())
        assert client.get("/api/config/tts_mute").json() == {"success": True, "muted": True}


def test_get_reports_a_damaged_file_instead_of_unmuted(env, tmp_path):
    (tmp_path / "config" / "core_config.json").write_bytes(b'{"disableTts": tr')
    with TestClient(env.app) as client:
        r = client.get("/api/config/tts_mute")
    assert r.json()["success"] is False
    assert r.json()["error_code"] == "read_failed"


@pytest.mark.parametrize("save_route", ["tts_mute", "core_api"])
def test_mute_saved_during_final_character_read_suppresses_ambient_clip(env, monkeypatch, save_route):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from main_logic import ambient_voice
    from main_routers import music_router, shared_state
    from utils.config_manager import get_config_manager
    from utils.config_manager.core_config import CoreConfigMixin

    picked = threading.Event()
    reading = threading.Event()
    resume = threading.Event()

    def load_characters():
        # Only pause the clip's first read after pick. Once reading is set,
        # /core_api must be free to load characters for its voice check.
        if picked.is_set() and not reading.is_set():
            reading.set()
            assert resume.wait(5)
        return {"当前猫娘": "Test"}

    async def pick(*args):
        picked.set()
        return b"RIFFaudio", "hello"

    config = get_config_manager()
    config.load_characters = load_characters
    config.aget_core_config = CoreConfigMixin.aget_core_config.__get__(config)
    monkeypatch.setattr(shared_state, "get_config_manager", lambda: config)
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"Test": env.mgr})
    monkeypatch.setattr(ambient_voice, "pick", pick)
    env.app.include_router(music_router.router)
    payload = dict(character="Test", language="zh-CN", scene="game", group="impact")
    with TestClient(env.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        clip = pool.submit(client.post, "/api/music/groove/voice", json=payload, headers=_headers())
        try:
            assert reading.wait(5)
            body = {"muted": True} if save_route == "tts_mute" else {"disableTts": True}
            saved = client.post(f"/api/config/{save_route}", json=body, headers=_headers())
            assert saved.json()["success"] and env.saved()["disableTts"] is True
        finally:
            resume.set()
        response = clip.result(timeout=5)
    assert response.status_code == 204 and "X-Ambient-Receipt" not in response.headers
    assert not getattr(env.mgr, "_ambient_clip_receipts", None)


def test_legacy_core_api_toggle_still_resets_everything(env):
    """The desktop shell's ``{disableTts: bool}`` keeps its full reset (no CSRF header)."""
    path = "/api/config/core_api"
    toggle = {"disableTts": True}
    assert desktop_fields(path, "request") == toggle.keys()
    with TestClient(env.app) as client:
        r = client.post(path, json=toggle, headers=ORIGIN)
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert env.saved()["disableTts"] is True
    assert [json.loads(text)["type"] for text in env.mgr.websocket.sent] == ["reload_page"]
    assert len(env.mgr.ended) == 1
    assert env.reloads == [True]
    # Not the follower: that path restarts the sessions instead.
    assert env.mgr.follows == 0
