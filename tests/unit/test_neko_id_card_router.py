from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main_routers.neko_id_card_router as id_card_router
from main_routers.cookies_login_router import verify_local_access


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(id_card_router.router)
    app.dependency_overrides[verify_local_access] = lambda: None
    return TestClient(app)


def test_front_returns_png(client):
    response = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "15"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(response.content) > 10_000


def test_back_returns_png(client):
    response = client.get(
        "/api/neko-id-card/image", params={"name": "YUI", "age": "15", "side": "back"}
    )
    assert response.status_code == 200
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_missing_name_is_rejected(client):
    response = client.get("/api/neko-id-card/image", params={"age": "15"})
    assert response.status_code == 422


def test_bad_age_is_rejected(client):
    response = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "abc"})
    assert response.status_code == 400
    assert response.json()["ok"] is False


def test_unknown_side_is_rejected(client):
    response = client.get(
        "/api/neko-id-card/image", params={"name": "YUI", "age": "15", "side": "left"}
    )
    assert response.status_code == 422


def test_renders_are_unique(client):
    first = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "15"}).content
    second = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "15"}).content
    assert first != second
