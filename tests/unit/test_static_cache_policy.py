import asyncio
import hashlib
import mimetypes
import re
from email.parser import BytesParser
from email.policy import default

import pytest
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.main_server.web_app import AvatarToolStaticFiles, CustomStaticFiles, StaticRootFiles, _has_generated_asset_version


async def _render_response(response, scope):
    messages = []
    request_sent = False
    never_disconnect = asyncio.Event()

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        # Starlette >= 1.10 polls receive() concurrently while streaming a
        # FileResponse to watch for client disconnects. Block here like a live
        # ASGI server so the streaming task is not starved.
        await never_disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    await response(scope, receive, send)
    return messages


@pytest.mark.asyncio
async def test_render_response_receive_blocks_for_disconnect_polling():
    """Verify _render_response does not starve Starlette >= 1.10 disconnect listeners."""
    polls = 0
    streamed = False

    async def response(scope, receive, send):
        nonlocal polls, streamed

        async def listen_for_disconnect():
            nonlocal polls
            while True:
                polls += 1
                if polls > 5:
                    raise AssertionError("receive() must block after initial http.request")
                message = await receive()
                if message["type"] == "http.disconnect":
                    return

        async def stream_file():
            nonlocal streamed
            await asyncio.sleep(0)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})
            streamed = True

        listener = asyncio.create_task(listen_for_disconnect())
        try:
            await stream_file()
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)

    messages = await _render_response(response, {"type": "http", "method": "GET"})
    assert streamed is True
    assert polls == 2
    assert messages[-1]["body"] == b"ok"


@pytest.mark.parametrize(
    ("query_string", "expected"),
    (
        (b"v=0.8.3-1760000000", True),
        (b"v=1760000000", True),
        (b"v=1.0.0", False),
        (b"v=2026-07-27-merged-main-i18n", False),
        (b"v=20260717-hd", False),
        (b"v=%D9%A1%D9%A1%D9%A1%D9%A1%D9%A1%D9%A1%D9%A1%D9%A1%D9%A1", False),
        (b"v=1", False),
        (b"cache=1", False),
    ),
)
def test_only_generated_asset_versions_enable_immutable_cache(query_string, expected):
    assert _has_generated_asset_version(query_string) is expected


def test_static_asset_urls_bypass_cached_mime_types_with_unchanged_mtime(monkeypatch):
    from config import APP_VERSION
    from main_routers import pages_router

    mtime = 1793411200
    monkeypatch.setattr(pages_router, "_latest_asset_mtime", lambda paths: mtime)
    for cache_name in (
        "_static_asset_version_cache",
        "_react_chat_asset_version_cache",
        "_air_basketball_asset_version_cache",
    ):
        monkeypatch.setattr(pages_router, cache_name, (float("-inf"), "0"))

    for previous_version, version in (
        (f"{APP_VERSION}-{mtime}", pages_router._static_assets_ctx()["static_asset_version"]),
        (str(mtime), pages_router._react_chat_assets_ctx()["react_chat_asset_version"]),
        (str(mtime), pages_router._air_basketball_assets_ctx()["air_basketball_asset_version"]),
    ):
        assert version != previous_version
        assert version.endswith(f"-{mtime}")
        assert _has_generated_asset_version(f"v={version}".encode("ascii"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query_string", "expected_cache_control"),
    (
        (b"v=1760000000", "public, max-age=31536000, immutable"),
        (b"v=1.0.0", None),
        (b"", None),
    ),
)
async def test_custom_static_files_applies_cache_policy_at_response_level(
    tmp_path, query_string, expected_cache_control
):
    asset = tmp_path / "asset.js"
    asset.write_text("window.asset = true;", encoding="utf-8")
    static_files = CustomStaticFiles(directory=tmp_path)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/asset.js",
        "root_path": "",
        "query_string": query_string,
        "headers": [],
    }

    response = await static_files.get_response("asset.js", scope)

    assert response.headers.get("cache-control") == expected_cache_control


@pytest.mark.asyncio
async def test_avatar_tool_static_files_accepts_windows_normalized_resource_paths(tmp_path):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    asset = tmp_path / tool_id / "default.png"
    asset.parent.mkdir()
    asset.write_bytes(b"png")
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(b'png').hexdigest()}".encode("ascii"),
        "headers": [],
    }

    response = await static_files.get_response(f"{tool_id}\\default.png", scope)

    assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("version", "expected_cache_control"),
    (
        ("digest", "public, max-age=31536000, immutable"),
        ("uppercase", None),
        ("extra", None),
        ("123456789", None),
        ("build-123456789", None),
    ),
)
async def test_avatar_tool_static_files_recognizes_exact_sha256_versions(
    tmp_path, version, expected_cache_control
):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    asset = tmp_path / tool_id / "default.png"
    asset.parent.mkdir()
    asset.write_bytes(b"png")
    digest = hashlib.sha256(b"png").hexdigest()
    query_string = {
        "digest": f"v={digest}",
        "uppercase": f"v={digest.upper()}",
        "extra": f"v={digest}&cache=1",
        "123456789": "v=123456789",
        "build-123456789": "v=build-123456789",
    }[version].encode("ascii")
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": query_string,
        "headers": [],
    }

    if expected_cache_control is None:
        # Generated URLs contain exactly one lowercase 64-character digest. Reject other forms (uppercase, extra parameters,
        # nondigest strings) as requests this app never generates, rather than allowing an unverified path
        # outside managed size limits.
        with pytest.raises(StarletteHTTPException) as raised:
            await static_files.get_response(f"{tool_id}/default.png", scope)
        assert raised.value.status_code == 404
        return

    response = await static_files.get_response(f"{tool_id}/default.png", scope)

    assert response.headers.get("cache-control") == expected_cache_control


@pytest.mark.asyncio
async def test_avatar_tool_static_files_rejects_a_stale_digest(tmp_path):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    asset = tmp_path / tool_id / "default.png"
    asset.parent.mkdir()
    asset.write_bytes(b"current")
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(b'stale').hexdigest()}".encode("ascii"),
        "headers": [],
    }

    with pytest.raises(StarletteHTTPException) as raised:
        await static_files.get_response(f"{tool_id}/default.png", scope)
    assert raised.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("pathsend", [False, True])
async def test_avatar_tool_static_files_serves_the_exact_verified_file_bytes(tmp_path, method, pathsend):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    verified_content = b"verified-content"
    asset = tmp_path / tool_id / "default.png"
    asset.parent.mkdir()
    asset.write_bytes(verified_content)
    scope = {
        "type": "http",
        "method": method,
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(verified_content).hexdigest()}".encode("ascii"),
        "headers": [],
        "extensions": {"http.response.pathsend": {}} if pathsend else {},
    }

    response = await static_files.get_response(f"{tool_id}/default.png", scope)
    asset.write_bytes(b"replacement-after-verification")
    messages = await _render_response(response, scope)

    assert messages[0]["status"] == 200
    assert all(message["type"] != "http.response.pathsend" for message in messages)
    expected_body = b"" if method == "HEAD" else verified_content
    assert b"".join(message.get("body", b"") for message in messages[1:]) == expected_body


@pytest.mark.asyncio
async def test_avatar_tool_verified_response_preserves_byte_ranges(tmp_path):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    content = b"0123456789"
    asset = tmp_path / tool_id / "normal.mp3"
    asset.parent.mkdir()
    asset.write_bytes(content)
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/normal.mp3",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(content).hexdigest()}".encode("ascii"),
        "headers": [(b"range", b"bytes=2-5")],
    }

    response = await static_files.get_response(f"{tool_id}/normal.mp3", scope)
    messages = await _render_response(response, scope)

    assert messages[0]["status"] == 206
    assert b"".join(message.get("body", b"") for message in messages[1:]) == b"2345"


@pytest.mark.asyncio
async def test_avatar_tool_verified_response_preserves_multiple_ranges(tmp_path):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    content = b"0123456789"
    asset = tmp_path / tool_id / "normal.mp3"
    asset.parent.mkdir()
    asset.write_bytes(content)
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/normal.mp3",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(content).hexdigest()}".encode("ascii"),
        "headers": [(b"range", b"bytes=0-1,4-5")],
    }

    response = await static_files.get_response(f"{tool_id}/normal.mp3", scope)
    messages = await _render_response(response, scope)
    headers = dict(messages[0]["headers"])
    body = b"".join(message.get("body", b"") for message in messages[1:])

    assert messages[0]["status"] == 206
    assert b"01" in body
    assert b"45" in body
    assert len(body) == int(headers[b"content-length"])
    assert headers[b"content-type"].startswith(b"multipart/byteranges; boundary=")
    assert b"content-range" not in headers
    assert re.search(rb"(?<!\r)\n", body) is None
    assert body.endswith(b"--")
    envelope = b"Content-Type: " + headers[b"content-type"] + b"\r\n\r\n" + body
    parsed = BytesParser(policy=default).parsebytes(envelope)
    assert parsed.is_multipart()
    parts = list(parsed.iter_parts())
    assert [part.get_payload(decode=True) for part in parts] == [b"01", b"45"]
    assert [part["Content-Range"] for part in parts] == ["bytes 0-1/10", "bytes 4-5/10"]


@pytest.mark.asyncio
async def test_avatar_tool_verified_response_rejects_excessive_range_specs(tmp_path):
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    content = bytes(range(64))
    asset = tmp_path / tool_id / "normal.mp3"
    asset.parent.mkdir()
    asset.write_bytes(content)
    ranges = ",".join(f"{index * 2}-{index * 2}" for index in range(17))
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/normal.mp3",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(content).hexdigest()}".encode("ascii"),
        "headers": [(b"range", f"bytes={ranges}".encode("ascii"))],
    }

    response = await static_files.get_response(f"{tool_id}/normal.mp3", scope)
    messages = await _render_response(response, scope)

    assert messages[0]["status"] == 416
    assert b"".join(message.get("body", b"") for message in messages[1:]) == b""


@pytest.mark.asyncio
async def test_avatar_tool_rejects_an_unversioned_request_outright(tmp_path):
    """No generated URL lacks a digest, so an unversioned request is never ours."""
    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    content = bytes(range(64))
    asset = tmp_path / tool_id / "normal.mp3"
    asset.parent.mkdir()
    asset.write_bytes(content)
    ranges = ",".join(f"{index * 2}-{index * 2}" for index in range(17))
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/normal.mp3",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"range", f"bytes={ranges}".encode("ascii"))],
    }

    # Rejection precedes any range parsing, so this path cannot reach StaticFiles.get_response().
    # This handler never calls super().get_response(); unversioned requests either return 404 or
    # nothing. Reject requests without version parameters directly instead of falling back to native responses and bypassing
    # this module's 16-range limit, managed size limit, and content verification.
    # test_avatar_tool_verified_response_rejects_excessive_range_specs pins the verified path's 416 response
    # using the same 17 ranges.
    with pytest.raises(StarletteHTTPException) as raised:
        await static_files.get_response(f"{tool_id}/normal.mp3", scope)
    assert raised.value.status_code == 404


def _publish_avatar_tool(root, tool_id, *, default_bytes, recorded_default_bytes=None):
    """Lay down a store directory whose record may or may not match the bytes."""
    import json

    directory = root / tool_id
    directory.mkdir(parents=True)
    change_bytes = b"change-payload"
    (directory / "default.png").write_bytes(default_bytes)
    (directory / "change-000.png").write_bytes(change_bytes)
    (directory / "record.json").write_text(json.dumps({
        "recordVersion": 2,
        "id": tool_id,
        "name": "T",
        "defaultImage": "default.png",
        "imageChange": {"mode": "press-swap", "items": [{"image": "change-000.png", "meaning": "m"}]},
        "interaction": {},
        "resourceDigests": {
            "default.png": hashlib.sha256(
                default_bytes if recorded_default_bytes is None else recorded_default_bytes
            ).hexdigest(),
            "change-000.png": hashlib.sha256(change_bytes).hexdigest(),
        },
    }), encoding="utf-8")


class _AvatarToolConfigManager:
    def __init__(self, root):
        self.avatar_tools_dir = root

    def ensure_avatar_tools_directory(self):
        self.avatar_tools_dir.mkdir(parents=True, exist_ok=True)
        return True


@pytest.mark.asyncio
async def test_stale_asset_url_returns_404_without_quarantining_a_healthy_tool(tmp_path, monkeypatch):
    """The ?v= digest is client input; a stale tab must not hide a valid tool."""
    import utils.avatar_tool_store as avatar_tool_store

    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    content = b"the-current-bytes"
    _publish_avatar_tool(tmp_path, tool_id, default_bytes=content)
    monkeypatch.setattr(
        "app.main_server.web_app._config_manager", _AvatarToolConfigManager(tmp_path)
    )
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    root_key = avatar_tool_store.AvatarToolStore(
        _AvatarToolConfigManager(tmp_path)
    )._root_key()

    stale = hashlib.sha256(b"what the old page still remembers").hexdigest()
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={stale}".encode("ascii"),
        "headers": [],
    }
    try:
        with pytest.raises(StarletteHTTPException) as raised:
            await static_files.get_response(f"{tool_id}/default.png", scope)
        assert raised.value.status_code == 404
        assert tool_id not in avatar_tool_store._QUARANTINED_TOOL_IDS.get(root_key, set())
    finally:
        avatar_tool_store._QUARANTINED_TOOL_IDS.pop(root_key, None)


@pytest.mark.asyncio
async def test_static_layer_never_quarantines_even_when_bytes_diverge(tmp_path, monkeypatch):
    """Integrity is the store's call; this layer only serves or 404s."""
    import utils.avatar_tool_store as avatar_tool_store

    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    recorded = b"what the record was written against"
    _publish_avatar_tool(
        tmp_path, tool_id, default_bytes=b"tampered", recorded_default_bytes=recorded
    )
    config_manager = _AvatarToolConfigManager(tmp_path)
    monkeypatch.setattr("app.main_server.web_app._config_manager", config_manager)
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    store = avatar_tool_store.AvatarToolStore(config_manager)
    root_key = store._root_key()

    # The client uses the authoritative record's digest, namely the correct URL.
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(recorded).hexdigest()}".encode("ascii"),
        "headers": [],
    }
    try:
        with pytest.raises(StarletteHTTPException) as raised:
            await static_files.get_response(f"{tool_id}/default.png", scope)
        assert raised.value.status_code == 404
        # Bytes and record here come from two independent reads, with a possible atomic PUT between them,
        # so do not judge here; isolate verification at the consumption point with one locked check.
        assert tool_id not in avatar_tool_store._QUARANTINED_TOOL_IDS.get(root_key, set())

        with pytest.raises(avatar_tool_store.AvatarToolStoreError) as store_error:
            store.get_detail(tool_id)
        assert store_error.value.integrity_mismatch is True
        assert tool_id in avatar_tool_store._QUARANTINED_TOOL_IDS[root_key]
    finally:
        avatar_tool_store._QUARANTINED_TOOL_IDS.pop(root_key, None)


@pytest.mark.asyncio
async def test_stale_asset_url_does_not_rehash_the_whole_tool(tmp_path, monkeypatch):
    """One stale tab must not cost a full-tool rehash per asset request."""
    import utils.avatar_tool_store as avatar_tool_store

    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    _publish_avatar_tool(tmp_path, tool_id, default_bytes=b"the-current-bytes")
    monkeypatch.setattr(
        "app.main_server.web_app._config_manager", _AvatarToolConfigManager(tmp_path)
    )
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)
    root_key = avatar_tool_store.AvatarToolStore(
        _AvatarToolConfigManager(tmp_path)
    )._root_key()

    digests = []
    real_digest = avatar_tool_store.AvatarToolStore._file_digest

    def counting_digest(path):
        digests.append(str(path))
        return real_digest(path)

    monkeypatch.setattr(
        avatar_tool_store.AvatarToolStore, "_file_digest", staticmethod(counting_digest)
    )
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(b'stale').hexdigest()}".encode("ascii"),
        "headers": [],
    }
    try:
        with pytest.raises(StarletteHTTPException):
            await static_files.get_response(f"{tool_id}/default.png", scope)
        # This layer does not judge integrity, so neither recompute other tool resources nor read the record.
        assert digests == [], f"stale URL rehashed the tool: {digests}"
    finally:
        avatar_tool_store._QUARANTINED_TOOL_IDS.pop(root_key, None)


@pytest.mark.asyncio
async def test_public_path_check_runs_off_the_event_loop(tmp_path, monkeypatch):
    """A slow network-backed root must not block the loop during the path check."""
    import utils.avatar_tool_store as avatar_tool_store

    tool_id = "local-12345678-1234-4123-8123-123456789abc"
    _publish_avatar_tool(tmp_path, tool_id, default_bytes=b"payload")
    static_files = AvatarToolStaticFiles(directory=tmp_path, check_dir=False)

    loop_thread = __import__("threading").get_ident()
    seen = {}

    # get_response imports at function scope, so patch the source module.
    real_check = avatar_tool_store.is_public_avatar_tool_resource_path

    def recording_check(root, path):
        seen["thread"] = __import__("threading").get_ident()
        return real_check(root, path)

    monkeypatch.setattr(
        avatar_tool_store, "is_public_avatar_tool_resource_path", recording_check
    )
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/{tool_id}/default.png",
        "root_path": "",
        "query_string": f"v={hashlib.sha256(b'payload').hexdigest()}".encode("ascii"),
        "headers": [],
    }
    await static_files.get_response(f"{tool_id}/default.png", scope)

    assert seen["thread"] != loop_thread, "path check still ran on the event loop"

@pytest.mark.asyncio
@pytest.mark.parametrize('query', [b'', b'v=1760000000'])
@pytest.mark.parametrize('static_type,expected_mime', [
    (CustomStaticFiles, 'text/plain; charset=utf-8'),
    (StaticRootFiles, 'application/javascript'),
])
async def test_game_modules_revalidate_relative_imports(tmp_path, query, monkeypatch, static_type, expected_mime):
    # Make sure mimetypes.types_map is the live table before patching it, but
    # never re-run init() once it is: init() rebuilds the process-wide table
    # from the host's MIME sources and drops types the app registered at import
    # time (utils.static_assets adds .webp, which the Windows registry
    # lacks), breaking later tests in the same worker.
    if not mimetypes.inited:
        mimetypes.init()
    monkeypatch.setitem(mimetypes.types_map, '.mjs', 'text/plain')
    folder = tmp_path / 'game' / 'sdk'
    folder.mkdir(parents=True)
    (folder / 'media-clock.mjs').write_text('export {};', encoding='utf-8')
    scope = {'type':'http', 'method':'GET', 'path':'/game/sdk/media-clock.mjs',
             'root_path':'', 'query_string':query, 'headers':[]}
    response = await static_type(directory=tmp_path).get_response('game/sdk/media-clock.mjs', scope)
    assert response.headers['content-type'] == expected_mime
    assert response.headers['cache-control'] == 'no-cache'
