"""Persisted opt-out for the screen-sharing suggestion dialogs."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main_routers.config_router import preferences as routes
from utils import preferences, token_tracker

KEY = 'activityContextPromptEnabled'

@pytest.fixture
def client(monkeypatch, tmp_path):
    path = tmp_path / 'preferences.json'
    monkeypatch.setattr(preferences, '_config_manager', SimpleNamespace(
        get_config_path=lambda _: path,
        get_runtime_config_path=lambda _: path,
        ensure_config_directory=lambda: None,
    ))
    monkeypatch.setattr(preferences, 'assert_cloudsave_writable', lambda *a, **k: None)
    monkeypatch.setattr(token_tracker, 'get_telemetry_branch', lambda: 'main')
    app = FastAPI()
    app.add_api_route('/settings', routes.get_conversation_settings, methods=['GET'])
    app.add_api_route('/settings', routes.save_conversation_settings, methods=['POST'])
    with TestClient(app) as client:
        yield client


def test_api_roundtrip_partial_save_and_stale_write(client):
    initial = client.get('/settings')
    saved = client.post('/settings', json={KEY: False, 'proactiveVisionChatEnabled': True},
                        headers={'If-Match': initial.headers['etag']})
    assert saved.status_code == 200 and saved.json()['success']
    assert client.get('/settings').json()['settings'][KEY] is False
    assert preferences.load_global_conversation_settings()[KEY] is False
    stale = client.post('/settings', json={KEY: True}, headers={'If-Match': initial.headers['etag']})
    assert stale.status_code == 412
    client.post('/settings', json={'proactiveChatInterval': 30})
    settings = client.get('/settings').json()['settings']
    assert settings[KEY] is False and settings['proactiveVisionChatEnabled'] is True
    client.post('/settings', json={KEY: True})
    assert client.get('/settings').json()['settings'][KEY] is True


@pytest.mark.parametrize('value', ['false', 0, 1, None, {}, []])
def test_non_boolean_values_cannot_replace_preference(client, value):
    client.post('/settings', json={KEY: False})
    client.post('/settings', json={KEY: value})
    assert client.get('/settings').json()['settings'][KEY] is False
