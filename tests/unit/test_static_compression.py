"""Contract tests for the gzip middleware that fronts the main server."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from app.main_server import compression
from app.main_server.compression import (
    StaticCompressionMiddleware,
    _accepts_encoding,
    _accepts_gzip,
)

LARGE_TEXT = "console.log('a pressure test');\n" * 400


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(StaticCompressionMiddleware)

    @app.get("/static/app.js")
    async def asset():
        return PlainTextResponse(LARGE_TEXT, media_type="application/javascript")

    @app.get("/static/small.js")
    async def small_asset():
        return PlainTextResponse("var a = 1;", media_type="application/javascript")

    @app.get("/static/picture.png")
    async def picture():
        return PlainTextResponse(LARGE_TEXT, media_type="image/png")

    @app.get("/api/stream")
    async def stream():
        async def generate():
            for _ in range(5):
                yield b"data: tick\n\n"

        return StreamingResponse(generate(), media_type="text/event-stream")

    @app.get("/static/model.moc3")
    async def moc3():
        return Response(
            LARGE_TEXT.encode(),
            media_type="application/octet-stream",
            headers={"etag": '"abc123"', "accept-ranges": "bytes"},
        )

    @app.get("/static/blob.bin")
    async def blob():
        return Response(LARGE_TEXT.encode(), media_type="application/octet-stream")

    @app.get("/api/plain")
    async def plain():
        return PlainTextResponse(LARGE_TEXT, media_type="text/plain")

    return TestClient(app)


def test_gzip_covers_script_assets():
    client = _client()
    response = client.get("/static/app.js", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert "accept-encoding" in response.headers["vary"].lower()
    # httpx transparently decodes the gzip body it asked for.
    assert response.text == LARGE_TEXT
    assert int(response.headers["content-length"]) > 0


def test_identity_when_the_client_does_not_accept_gzip():
    client = _client()
    response = client.get("/static/app.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in response.headers
    assert response.text == LARGE_TEXT


def test_q_zero_disables_gzip():
    client = _client()
    response = client.get("/static/app.js", headers={"Accept-Encoding": "gzip;q=0"})
    assert "content-encoding" not in response.headers


def test_small_bodies_and_binary_types_stay_uncompressed():
    client = _client()
    small = client.get("/static/small.js", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in small.headers
    picture = client.get("/static/picture.png", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in picture.headers


def test_streaming_text_is_not_buffered():
    client = _client()
    response = client.get("/api/stream", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in response.headers
    assert response.text.count("data: tick") == 5


def test_api_json_answers_are_compressed_too():
    client = _client()
    response = client.get("/api/plain", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert response.text == LARGE_TEXT


def test_brotli_is_preferred_when_the_client_and_the_runtime_offer_it():
    if compression._brotli is None:  # pragma: no cover - desktop runtime has it
        import pytest

        pytest.skip("brotli is not installed in this environment")
    client = _client()
    response = client.get("/static/app.js", headers={"Accept-Encoding": "gzip, deflate, br"})
    assert response.headers["content-encoding"] == "br"
    assert "accept-encoding" in response.headers["vary"].lower()
    assert response.content == LARGE_TEXT.encode()


def test_a_gzip_only_client_never_receives_brotli():
    client = _client()
    response = client.get("/static/app.js", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"


def test_brotli_can_be_switched_off_with_q_zero():
    client = _client()
    response = client.get("/static/app.js", headers={"Accept-Encoding": "gzip, br;q=0"})
    assert response.headers["content-encoding"] == "gzip"


def test_repeat_requests_reuse_the_cached_payload():
    client = _client()
    first = client.get("/static/app.js", headers={"Accept-Encoding": "gzip"}).content
    second = client.get("/static/app.js", headers={"Accept-Encoding": "gzip"}).content
    assert first == second


def _generated_document_client() -> tuple[TestClient, dict]:
    app = FastAPI()
    app.add_middleware(StaticCompressionMiddleware)
    state = {"stamp": "stamp-a"}

    def body() -> str:
        # Same byte count, different content: the page shell embeds ?v= stamps,
        # and an edit usually keeps the document the same length.
        return "<html><body>" + state["stamp"] + "x" * 2000 + "</body></html>"

    @app.get("/")
    async def document():
        return HTMLResponse(body())

    @app.get("/bump/{stamp}")
    async def bump(stamp: str):
        state["stamp"] = stamp
        return {"ok": True}

    return TestClient(app), state


def test_a_generated_document_is_never_served_stale():
    # Without ETag/Last-Modified the compression cache has no validator to key
    # on, so a cached copy would pin the first document forever and every
    # browser would keep requesting the previous ?v= asset versions.
    client, state = _generated_document_client()
    first = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert first.status_code == 200
    assert "stamp-a" in first.text and "stamp-b" not in first.text

    assert client.get("/bump/stamp-b").status_code == 200
    second = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert "stamp-b" in second.text, "a generated document must not be cached without a validator"
    assert len(first.content) == len(second.content)


def test_cubism_payloads_are_compressed_and_lose_their_strong_validator():
    client = _client()
    response = client.get("/static/model.moc3", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["etag"].startswith("W/")
    assert "accept-ranges" not in response.headers
    assert response.content == LARGE_TEXT.encode()


def test_opaque_binaries_without_a_known_suffix_stay_uncompressed():
    client = _client()
    response = client.get("/static/blob.bin", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in response.headers


@pytest.mark.parametrize(
    "header, expected",
    [
        ("", False),
        ("identity", False),
        ("gzip", True),
        ("deflate, gzip", True),
        ("gzip;q=0.0", False),
        ("br", False),
        ("*", True),
    ],
)
def test_accept_encoding_parser(header, expected):
    assert _accepts_gzip(header) is expected


@pytest.mark.parametrize(
    "header, expected",
    [
        ("", False),
        ("br", True),
        ("gzip, deflate, br", True),
        ("br;q=0", False),
        ("gzip;q=0, br", True),
        ("*", True),
    ],
)
def test_accept_encoding_parser_knows_brotli(header, expected):
    assert _accepts_encoding(header, "br") is expected


def _cache_policy_client() -> TestClient:
    from app.main_server.compression import StaticCachePolicyMiddleware

    app = FastAPI()
    app.add_middleware(StaticCachePolicyMiddleware)

    @app.get("/static/app.js")
    async def asset():
        return PlainTextResponse("var a = 1;", media_type="application/javascript")

    @app.get("/api/config/page_config")
    async def api_route():
        return PlainTextResponse("{}", media_type="application/json")

    @app.get("/static/owned.png")
    async def owned():
        return PlainTextResponse(
            "binary",
            media_type="image/png",
            headers={"cache-control": "no-store"},
        )

    @app.get("/static/missing.js")
    async def missing():
        return PlainTextResponse("nope", media_type="text/plain", status_code=404)

    @app.get("/")
    async def document():
        return HTMLResponse("<html><body>app</body></html>")

    @app.get("/owned_page")
    async def owned_page():
        return HTMLResponse(
            "<html><body>owned</body></html>",
            headers={"cache-control": "no-store"},
        )

    return TestClient(app)


@pytest.mark.parametrize("version", ["1", "20260618b", "0.9.1-1760000000"])
def test_document_cache_policy_leaves_static_asset_versions_to_static_handler(version):
    response = _cache_policy_client().get(f"/static/app.js?v={version}")
    assert "cache-control" not in response.headers


def test_unversioned_static_asset_keeps_server_policy():
    response = _cache_policy_client().get("/static/app.js")
    assert "cache-control" not in response.headers


def test_empty_version_token_does_not_mark_immutable():
    response = _cache_policy_client().get("/static/app.js?v=")
    assert "cache-control" not in response.headers


def test_non_static_routes_are_left_alone():
    response = _cache_policy_client().get("/api/config/page_config?v=20261203-abc")
    assert "cache-control" not in response.headers


def test_existing_cache_control_wins():
    response = _cache_policy_client().get("/static/owned.png?v=20261203-abc")
    assert response.headers["cache-control"] == "no-store"


def test_error_responses_are_not_marked_immutable():
    response = _cache_policy_client().get("/static/missing.js?v=20261203-abc")
    assert "cache-control" not in response.headers


def test_documents_are_revalidated_so_asset_versions_travel():
    response = _cache_policy_client().get("/")
    assert response.headers["cache-control"] == "no-cache"


def test_a_document_can_keep_its_own_freshness_policy():
    response = _cache_policy_client().get("/owned_page")
    assert response.headers["cache-control"] == "no-store"
