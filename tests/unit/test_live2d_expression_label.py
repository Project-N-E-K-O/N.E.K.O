"""POST /api/live2d/label_expressions: request validation (no model call)."""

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


def test_labels_are_truncated():
    content = live2d_router._expression_label_content(
        [{"data_url": JPEG, "label": "x" * 500}, {"data_url": JPEG}]
    )
    assert len(content[1]["text"]) < 80
