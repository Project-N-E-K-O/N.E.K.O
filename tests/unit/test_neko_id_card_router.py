from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main_routers.neko_id_card_router as id_card_router
import utils.neko_id_card_render as render
from main_routers.cookies_login_router import verify_local_access


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(id_card_router.router)
    app.dependency_overrides[verify_local_access] = lambda: None
    return TestClient(app)


def test_front_returns_png_with_identity(client):
    response = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "15"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(response.content) > 10_000
    assert len(response.headers["x-neko-card-no"]) == 18
    assert response.headers["x-neko-issue-date"]


def test_back_returns_png(client):
    response = client.get(
        "/api/neko-id-card/image", params={"name": "YUI", "age": "15", "side": "back"}
    )
    assert response.status_code == 200
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_both_sides_share_identity(client):
    front = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "20"})
    card_no = front.headers["x-neko-card-no"]
    issue_date = front.headers["x-neko-issue-date"]

    back = client.get(
        "/api/neko-id-card/image",
        params={
            "name": "YUI",
            "age": "20",
            "side": "back",
            "card_no": card_no,
            "issue_date": issue_date,
        },
    )
    assert back.status_code == 200
    assert back.headers["x-neko-card-no"] == card_no
    assert back.headers["x-neko-issue-date"] == issue_date


def test_age_padding_uses_canonical_value(client):
    padded = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "015"})
    plain = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": "15"})
    assert padded.status_code == 200 and plain.status_code == 200
    assert padded.headers["x-neko-card-no"][6:14] == plain.headers["x-neko-card-no"][6:14]


def test_control_characters_are_stripped(client):
    response = client.get(
        "/api/neko-id-card/image", params={"name": "YU\x00I\x07", "age": "15"}
    )
    assert response.status_code == 200
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_missing_name_is_rejected(client):
    response = client.get("/api/neko-id-card/image", params={"age": "15"})
    assert response.status_code == 422


@pytest.mark.parametrize("age", ["abc", "²", "", "0", "9999"])
def test_bad_age_is_rejected(client, age):
    response = client.get("/api/neko-id-card/image", params={"name": "YUI", "age": age})
    assert response.status_code == 400
    assert response.json()["ok"] is False


def test_unknown_side_is_rejected(client):
    response = client.get(
        "/api/neko-id-card/image", params={"name": "YUI", "age": "15", "side": "left"}
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "card_no",
    [
        "123",
        "abcdefghijklmnopqr",
        "99010120110101814Y",
        "\uff19\uff19\uff10\uff11\uff10\uff11\uff12\uff10\uff11\uff11\uff10\uff11\uff10\uff11\uff18\uff11\uff14\uff19",
    ],
)
def test_bad_card_no_is_rejected(client, card_no):
    response = client.get(
        "/api/neko-id-card/image",
        params={"name": "YUI", "age": "15", "card_no": card_no, "issue_date": "2026.12.10"},
    )
    assert response.status_code == 400


def test_card_no_without_issue_date_is_rejected(client):
    response = client.get(
        "/api/neko-id-card/image",
        params={"name": "YUI", "age": "15", "card_no": "990101201101018149"},
    )
    assert response.status_code == 400


def test_bad_issue_date_is_rejected(client):
    response = client.get(
        "/api/neko-id-card/image",
        params={
            "name": "YUI",
            "age": "15",
            "card_no": "990101201101018149",
            "issue_date": "2026-13-40",
        },
    )
    assert response.status_code == 400


def test_card_no_format_and_checksum():
    card_no, issue_date = render.generate_card_no("YUI", "15", "2026.12.10")
    assert len(card_no) == 18
    assert card_no[:17].isdigit()
    assert card_no[17] in "0123456789X"
    assert issue_date == "2026.12.10"
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    expected = "10X98765432"[sum(int(c) * w for c, w in zip(card_no[:17], weights)) % 11]
    assert card_no[17] == expected


def test_controlled_nonce_changes_sequence():
    first = render._id_number("YUI", "15", "2026.12.10", nonce="a")
    second = render._id_number("YUI", "15", "2026.12.10", nonce="b")
    assert first != second
    assert first[:6] == second[:6]
    assert first[6:14] == second[6:14]


def test_font_falls_back_or_fails_loudly(monkeypatch):
    monkeypatch.setattr(render, "_BUNDLED_FONTS", [])
    monkeypatch.setattr(render, "_CROSS_PLATFORM_FONTS", [])
    monkeypatch.setattr(render, "FONT_CANDIDATES", {"bold": [], "medium": [], "regular": []})
    monkeypatch.setattr(render, "_FONT_CACHE", {})
    with pytest.raises(RuntimeError):
        render._font("regular", 16)
