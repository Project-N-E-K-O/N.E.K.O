# -*- coding: utf-8 -*-
"""Old address-only GPT-SoVITS configs get an explicit provider once, in the backend.

The settings page used to guess "GPT-SoVITS is on" from a local TTS address
(``looksLikeLegacyGptSovitsConfig``). That guess is gone from the page; the
backend migration writes ``ttsModelProvider = "gptsovits"`` for exactly the
configs the page would have shown as on. The page's old rule is kept below,
verbatim, and run under Node against the Python port over a grid of inputs.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import shutil
import subprocess

import pytest

from utils.config_manager.gptsovits_migration import (
    MIGRATION_VERSION,
    PROVIDER_FIELD,
    VERSION_FIELD,
    looks_like_legacy_gptsovits,
    migrate_legacy_gptsovits_provider,
)

pytestmark = pytest.mark.unit

# static/js/api_key_settings.js before this change: the guess, and the gate of
# loadGptSovitsConfig that decided when it applied (only the parts that read
# saved fields; the DOM work is left out).
_OLD_PAGE_RULE_JS = r"""
function looksLikeLegacyGptSovitsConfig(ttsModelUrl, ttsModelId = '', ttsModelApiKey = '') {
    const normalizedUrl = (ttsModelUrl || '').trim();
    if (!/^https?:\/\//i.test(normalizedUrl)) return false;
    if ((ttsModelId || '').trim() || (ttsModelApiKey || '').trim()) return false;

    const lowerUrl = normalizedUrl.replace(/\/+$/, '').toLowerCase();
    return lowerUrl === 'http://127.0.0.1:9881'
        || lowerUrl === 'http://localhost:9881'
        || lowerUrl.startsWith('http://127.0.0.1:')
        || lowerUrl.startsWith('http://localhost:')
        || lowerUrl.startsWith('https://127.0.0.1:')
        || lowerUrl.startsWith('https://localhost:');
}

function legacyGuessEnabled(ttsModelUrl, ttsVoiceId, ttsModelId = '', ttsModelApiKey = '', gptsovitsEnabled = null, ttsModelProvider = '') {
    let isDisabledWithConfig = false;
    if (ttsVoiceId && ttsVoiceId.startsWith('__gptsovits_disabled__|')) {
        isDisabledWithConfig = true;
    }
    const provider = (ttsModelProvider || '').trim();
    const isFollowOrUnset = (provider === '' || provider === 'follow_assist' || provider === 'follow_core');
    const hasExplicitEnabledFlag = typeof gptsovitsEnabled === 'boolean';
    const isLegacyEnabled = !hasExplicitEnabledFlag
        && !isDisabledWithConfig
        && looksLikeLegacyGptSovitsConfig(ttsModelUrl, ttsModelId, ttsModelApiKey);
    return isFollowOrUnset && isLegacyEnabled;
}

const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
// The page read these fields off the /core_api response (absent -> undefined).
const out = cases.map(c => {
    try {
        return legacyGuessEnabled(c.ttsModelUrl, c.ttsVoiceId, c.ttsModelId, c.ttsModelApiKey,
                                  c.gptsovitsEnabled, c.ttsModelProvider);
    } catch (e) {
        return null;  // the page threw: nothing was shown as on
    }
});
process.stdout.write(JSON.stringify(out));
"""

_MISSING = object()
_GRID = {
    "ttsModelProvider": [_MISSING, "", "  ", "follow_assist", " follow_core ", "custom", "gptsovits", "qwen"],
    "gptsovitsEnabled": [_MISSING, None, True, False, "true"],
    "ttsVoiceId": [_MISSING, "", "v1", "__gptsovits_disabled__|http://127.0.0.1:9881|v"],
    "ttsModelUrl": [
        _MISSING, "", "http://127.0.0.1:9881", "http://127.0.0.1:9881/", " HTTP://LOCALHOST:9881 ",
        "https://localhost:1/", "https://127.0.0.1:9443", "http://127.0.0.1", "http://192.168.1.2:9881", "ws://127.0.0.1:9881",
        "http://localhost.evil.example:80", "\u00a0http://127.0.0.1:9881\ufeff", "\ufeffhttp://localhost:9881",
        "http://127.0.0.1:9881///",
    ],
    "ttsModelId": [_MISSING, "", " ", "gsv-v3"],
    "ttsModelApiKey": [_MISSING, "", "k"],
}


def _grid_cases() -> list[dict]:
    keys = list(_GRID)
    return [
        {k: v for k, v in zip(keys, values) if v is not _MISSING}
        for values in itertools.product(*(_GRID[k] for k in keys))
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_migration_matches_the_old_page_rule_exactly(tmp_path):
    cases = _grid_cases()
    script = tmp_path / "old_rule.js"
    script.write_text(_OLD_PAGE_RULE_JS, encoding="utf-8")
    run = subprocess.run(["node", str(script)], input=json.dumps(cases), capture_output=True, text=True,
                         timeout=120, check=True)
    old = json.loads(run.stdout)
    assert len(old) == len(cases)
    mismatches = [(c, o) for c, o in zip(cases, old) if looks_like_legacy_gptsovits(c) is not bool(o)]
    assert not mismatches, mismatches[:5]
    assert sum(bool(o) for o in old) > 20  # the grid really covers the guessed shape


def test_a_guessed_config_gets_the_provider_and_nothing_else():
    cfg = {"ttsModelUrl": "http://127.0.0.1:9881", "ttsVoiceId": "my_voice", "ttsModelProvider": "follow_assist",
           "coreApi": "qwen"}
    before = dict(cfg)
    assert migrate_legacy_gptsovits_provider(cfg) is True
    assert cfg == {**before, PROVIDER_FIELD: "gptsovits", VERSION_FIELD: MIGRATION_VERSION}


@pytest.mark.parametrize("cfg", [
    {},
    {"ttsModelUrl": "https://api.example.com/v1", "ttsModelProvider": "custom"},
    {"ttsModelUrl": "http://127.0.0.1:9881", "gptsovitsEnabled": False},
    {"ttsModelUrl": "http://127.0.0.1:9881", "ttsModelId": "tts-1"},
    {"ttsModelUrl": "http://127.0.0.1:9881", "ttsModelProvider": "custom"},
])
def test_other_configs_only_record_the_run(cfg):
    before = dict(cfg)
    assert migrate_legacy_gptsovits_provider(cfg) is True
    assert cfg == {**before, VERSION_FIELD: MIGRATION_VERSION}


def test_runs_once_and_a_later_choice_is_kept():
    cfg = {"ttsModelUrl": "http://localhost:9881"}
    assert migrate_legacy_gptsovits_provider(cfg) is True
    assert migrate_legacy_gptsovits_provider(cfg) is False
    # The user later leaves the provider unchosen again: never guessed again.
    cfg[PROVIDER_FIELD] = ""
    assert migrate_legacy_gptsovits_provider(cfg) is False
    assert cfg[PROVIDER_FIELD] == ""


@pytest.mark.parametrize("value", [None, "x", [], 1])
def test_non_dict_input_is_left_alone(value):
    assert migrate_legacy_gptsovits_provider(value) is False


# --- readers and startup persistence ---------------------------------------------


@pytest.fixture()
def config_manager(clean_user_data_dir):
    from utils.config_manager import get_config_manager, read_cache

    cm = get_config_manager("N.E.K.O")
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    path = cm.config_dir / "core_config.json"
    saved = path.read_bytes() if path.exists() else None
    try:
        yield cm
    finally:
        if saved is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(saved)
        cm._core_config_cache = None
        read_cache.invalidate()


_LEGACY_GSV = {"coreApi": "qwen", "assistApi": "qwen", "coreApiKey": "sk-core", "enableCustomApi": True,
               "ttsModelUrl": "http://127.0.0.1:9881", "ttsVoiceId": "my_voice"}


def _write(cm, data):
    cm.save_json_config("core_config.json", data)
    cm._core_config_cache = None


def test_the_runtime_sees_gptsovits_before_and_after_persisting(config_manager):
    _write(config_manager, dict(_LEGACY_GSV))
    assert config_manager.get_core_config()["GPTSOVITS_ENABLED"] is True
    assert PROVIDER_FIELD not in config_manager.load_json_config("core_config.json", {})

    assert config_manager.migrate_renamed_tiers() is True
    saved = config_manager.load_json_config("core_config.json", {})
    assert saved[PROVIDER_FIELD] == "gptsovits" and saved[VERSION_FIELD] == MIGRATION_VERSION
    assert config_manager.migrate_renamed_tiers() is False
    config_manager._core_config_cache = None
    assert config_manager.get_core_config()["GPTSOVITS_ENABLED"] is True


def test_the_settings_page_receives_the_explicit_provider(config_manager, monkeypatch):
    from main_routers.config_router import core_config as router

    _write(config_manager, dict(_LEGACY_GSV))
    shown = asyncio.run(router.get_core_config_api())
    assert shown["ttsModelProvider"] == "gptsovits"
    assert shown["ttsModelUrl"] == "http://127.0.0.1:9881"


@pytest.fixture()
def core_config_router(monkeypatch):
    import httpx

    from main_routers.config_router import core_config

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(core_config, "get_session_manager", lambda: {})
    monkeypatch.setattr(core_config, "get_initialize_character_data", lambda: _noop)
    monkeypatch.setattr(core_config, "ensure_default_yui_voice_for_free_api", _noop)
    monkeypatch.setattr(core_config, "_auto_resolve_provider_urls_for_save", _noop)

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return None

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return core_config


class _FakeRequest:
    def __init__(self, payload):
        from types import SimpleNamespace

        from starlette.datastructures import Headers

        from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

        self._payload = payload
        self.method = "POST"
        self.base_url = "http://testserver/"
        self.url = SimpleNamespace(path="/api/config/core_api")
        self.headers = Headers({"content-type": "application/json", "origin": "http://testserver",
                                "x-csrf-token": AUTOSTART_CSRF_TOKEN})

    async def json(self):
        return self._payload


@pytest.mark.parametrize("switch,enabled", [(False, False), (True, True)])
def test_a_save_that_sets_the_old_switch_wins_over_the_migration(config_manager, core_config_router, switch, enabled):
    # The file was never migrated; the request names no provider but sets the old
    # switch. An explicit off must turn GPT-SoVITS off, as it did before the migration.
    _write(config_manager, dict(_LEGACY_GSV))
    payload = {**_LEGACY_GSV, "gptsovitsEnabled": switch}
    assert asyncio.run(core_config_router.update_core_config(_FakeRequest(payload)))["success"] is True
    saved = config_manager.load_json_config("core_config.json", {})
    assert saved[VERSION_FIELD] == MIGRATION_VERSION
    assert (saved.get(PROVIDER_FIELD) == "gptsovits") is enabled
    config_manager._core_config_cache = None
    assert config_manager.get_core_config()["GPTSOVITS_ENABLED"] is enabled
