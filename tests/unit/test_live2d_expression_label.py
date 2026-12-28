"""POST /api/live2d/label_expressions: request validation (no model call)."""

import json

import pytest

from main_routers import live2d_router

JPEG = "data:image/jpeg;base64," + "A" * 32


def test_route_is_registered():
    paths = {getattr(r, "path", "") for r in live2d_router.router.routes}
    assert "/api/live2d/label_expressions" in paths


def test_builds_one_text_and_one_image_part_per_picture():
    content = live2d_router._expression_label_content(
        [{"data_url": JPEG, "label": "参照"}, {"data_url": JPEG, "label": "E1"}]
    )
    kinds = [part["type"] for part in content]
    assert kinds == ["text", "text", "image_url", "text", "image_url"]
    assert content[2]["image_url"]["url"] == JPEG


@pytest.mark.parametrize(
    "images",
    [
        None,
        [],
        [{"data_url": JPEG}],                                    # needs a reference + at least one expression
        [{"data_url": JPEG}] * 5,                                # at most four pictures per request
        [{"data_url": JPEG}, {"data_url": "https://example.com/x.png"}],   # data URLs only
        [{"data_url": JPEG}, {"data_url": "data:image/svg+xml;base64,AAAA"}],
        [{"data_url": JPEG}, "not-a-dict"],
        [{"data_url": JPEG}, {"data_url": "data:image/png;base64," + "A" * 2_800_001}],
    ],
)
def test_rejects_bad_requests(images):
    with pytest.raises(ValueError):
        live2d_router._expression_label_content(images)


class _Request:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("known", "image_unsupported"),        # the chat model already refused an image this run
        ("refused", "image_unsupported"),      # the provider refuses this one
        ("timeout", "TimeoutError"),           # says nothing about the model: no notice on the page
    ],
)
@pytest.mark.asyncio
async def test_only_a_chat_model_that_cannot_read_images_gets_the_stable_reason(monkeypatch, failure, reason):
    from utils import legacy_vision

    class Refused(Exception):
        status_code = 400

    errors = {
        "known": legacy_vision.ChatModelImageUnsupported("x"),
        "refused": Refused("this model does not support image input"),
        "timeout": TimeoutError(),
    }

    async def resolve(_manager):
        return legacy_vision.ImageModelChoice(conversation={"model": "m"}, legacy=None)

    async def call(*_args, **_kwargs):
        raise errors[failure]

    monkeypatch.setattr(live2d_router, "_validate_local_mutation_request", lambda *a, **k: None)
    monkeypatch.setattr(live2d_router, "get_config_manager", lambda: None)
    monkeypatch.setattr(legacy_vision, "aresolve_image_model", resolve)
    monkeypatch.setattr(legacy_vision, "run_image_call", call)
    response = await live2d_router.label_expressions(_Request({"images": [{"data_url": JPEG}, {"data_url": JPEG}]}))
    assert json.loads(response.body) == {"ok": False, "reason": reason}


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": "http://testserver"}, 403),                                        # it spends model quota: no token, no call
        ({"Origin": "http://testserver", "X-CSRF-Token": "wrong"}, 403),
        ({"Origin": "https://evil.example", "X-CSRF-Token": "right"}, 403),
        ({"Origin": "http://testserver", "X-CSRF-Token": "right"}, 400),               # let in; then the images are looked at
    ],
)
def test_takes_the_shared_mutation_token(monkeypatch, headers, status):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers.system_router import _shared

    monkeypatch.setattr(_shared, "AUTOSTART_CSRF_TOKEN", "right")
    app = FastAPI()
    app.include_router(live2d_router.router)
    response = TestClient(app).post("/api/live2d/label_expressions", json={"images": []}, headers=headers)
    assert response.status_code == status and response.json()["ok"] is False


def test_labels_are_truncated():
    content = live2d_router._expression_label_content(
        [{"data_url": JPEG, "label": "x" * 500}, {"data_url": JPEG}]
    )
    assert len(content[1]["text"]) < 80
