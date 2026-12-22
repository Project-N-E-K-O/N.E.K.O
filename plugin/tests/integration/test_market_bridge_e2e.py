"""End-to-end download-link smoke test for the Market bridge install path.

Builds a real ``.neko-plugin`` ZIP, serves it from a localhost
``http.server``, drives ``POST /market/install`` through the bridge ASGI
app, polls the resulting task to completion, then verifies:

1. the on-disk lock file is v2 with all 4 new ``SourceDetailMarket``
   fields populated by the actual bytes that landed on disk;
2. ``GET /market/installed`` projects ``latest_install_source`` from
   that lock entry.

This proves the download path actually works. It exercises the
full chain — HTTP download → sha256 check → unpack → ISM record →
lock atomic write → ``/market/installed`` projection — without any
network mocks except a Market catalogue populated from the served packages.
"""

from __future__ import annotations

from plugin.utils.http_imports import load_httpx

import asyncio
import contextlib
import hashlib
import http.server
import io
import json
import re
import shutil
import threading
import time
import tomllib
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from plugin.server.application.install_source import (
    InstallSourceManager,
    set_global_manager,
)
from plugin.server.application.install_source.scanner import (
    PluginDirectoryScanner,
)
from plugin.server.application.install_source.models import SourceDetailMarket
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    transaction as replacement_transaction,
)
from plugin.neko_plugin_cli.public import build_plugin


FIXTURE_PLUGINS_ROOT = (
    Path(__file__).resolve().parents[1] / "fixtures" / "neko_plugin_cli" / "plugins"
)

# Published release facts supplied by the test Market, independently of the
# install request. The lifecycle tests retain their existing local ID aliases.
_catalog_releases: list[dict[str, Any]] = []


class _FakeDownloadResponse:
    """A streamed package response; ``body`` may raise to simulate a broken stream."""

    def __init__(self, url: str, body: Any, length: int) -> None:
        self.url = url
        self.status_code = 200
        self.headers = {"content-length": str(length)}
        self._body = body

    def raise_for_status(self) -> None:
        return None

    async def aiter_bytes(self, chunk_size: int) -> Any:
        async for chunk in self._body():
            yield chunk

    async def aclose(self) -> None:
        return None


def _fake_download_client(
    monkeypatch: pytest.MonkeyPatch, respond: Any, attempts: list[str] | None = None,
) -> None:
    """Install a package client whose ``respond(url)`` returns a fake response."""
    from plugin.server.infrastructure import package_download

    class Client:
        is_closed = False

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def build_request(self, method: str, url: str, **_kwargs: Any) -> str:
            assert method == "GET"
            return url

        async def send(self, url: str, *, stream: bool) -> _FakeDownloadResponse:
            if attempts is not None:
                attempts.append(url)
            return respond(url)

    monkeypatch.setattr(load_httpx(), "AsyncClient", Client)
    monkeypatch.setattr(package_download, "_shared_client", None)


def _body(*chunks: bytes, error: BaseException | None = None) -> Any:
    async def stream() -> Any:
        for chunk in chunks:
            yield chunk
        if error is not None:
            raise error

    return stream


_RELEASE_URL = "https://github.com/example/plugin/releases/download/v1.0.0/plugin.neko-plugin"
_MIRROR_URL = f"https://cdn.gh-proxy.org/{_RELEASE_URL}"


def _mirror_task(*, direct_fallback: bool) -> dict[str, Any]:
    """An install task routed through ``_MIRROR_URL``, as a saved preference would route it."""
    from plugin.server.routes import market_bridge

    return {"_download_route": market_bridge._DownloadRoute(
        candidates=(("cdn-gh-proxy-org", _MIRROR_URL),),
        direct_fallback=direct_fallback,
        deadline=time.monotonic() + 60,
    )}


# ─── Fixture: build a minimal valid .neko-plugin package ──────────────


def _build_neko_plugin_zip(
    *,
    plugin_id: str,
    version: str,
    include_profile: bool = False,
) -> tuple[bytes, str]:
    """Build a minimal ``.neko-plugin`` archive in memory.

    Layout matches what :mod:`plugin.neko_plugin_cli.public.archive_utils`
    expects:

    * ``manifest.toml`` — top-level ``package_type`` + ``id``;
    * ``payload/plugins/<plugin_id>/plugin.toml`` — required by
      ``validate_plugin_layout``;
    * ``metadata.toml`` — optional but lets us assert payload_hash flows
      through to lock entry.

    Returns ``(zip_bytes, payload_hash_hex)``. The payload hash is
    computed by mirroring ``compute_archive_payload_hash`` on the same
    byte content.
    """

    plugin_toml_content = (
        f'[plugin]\nid = "{plugin_id}"\nversion = "{version}"\n'
        'name = "e2e test plugin"\n'
    ).encode("utf-8")

    # Compute payload hash before writing, then bake it into metadata.toml
    # so unpack's verify_payload_hash step succeeds. We emulate
    # ``compute_archive_payload_hash``: sort by relative posix path,
    # write ``relpath\0content\0`` to a digest.
    payload_files = [
        (f"plugins/{plugin_id}/plugin.toml", plugin_toml_content),
    ]
    if include_profile:
        payload_files.append(
            (
                "profiles/default.toml",
                f'[{plugin_id}]\nvalue = "from-profile"\n'.encode("utf-8"),
            )
        )
    digest = hashlib.sha256()
    for rel, content in sorted(payload_files, key=lambda x: x[0]):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")
    payload_hash = digest.hexdigest()

    metadata_toml = (
        "[payload]\n"
        f'hash = "{payload_hash}"\n'
        'hash_algorithm = "sha256"\n'
    ).encode("utf-8")

    manifest_toml = (
        f'package_type = "plugin"\nid = "{plugin_id}"\n'
        f'version = "{version}"\n'
    ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.toml", manifest_toml)
        zf.writestr("metadata.toml", metadata_toml)
        for rel, content in payload_files:
            zf.writestr(f"payload/{rel}", content)

    return buf.getvalue(), payload_hash


# ─── Fixture: run http.server in a background thread to host the zip ──


@contextlib.contextmanager
def _serve_bytes(
    *, filename: str, content: bytes, extra_release: dict[str, Any] | None = None,
    catalog_sha256: str | None = None,
    market_id: str | None = None,
    published_at: str | None = None,
    catalog: bool = True,
) -> Iterator[str]:
    """Start a localhost HTTP server that serves a single file.

    Yields the absolute URL of the served file; tears the server down
    on exit. Bound to an OS-assigned port so concurrent test runs don't
    collide. With ``catalog`` (the default) the package, which must then
    be a real ``.neko-plugin`` archive, is also published to the test
    Market catalogue for the duration of the block.
    """

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server convention
            if self.path != f"/{filename}":
                self.send_error(404, "not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Quiet the test logs; default impl prints to stderr per request.
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/{filename}"
    published = (
        _package_releases(
            content, url,
            extra_release=extra_release,
            catalog_sha256=catalog_sha256,
            market_id=market_id,
            published_at=published_at,
        )
        if catalog
        else []
    )
    _catalog_releases.extend(published)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url
    finally:
        for release in published:
            _catalog_releases.remove(release)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _package_releases(
    content: bytes,
    url: str,
    *,
    extra_release: dict[str, Any] | None,
    catalog_sha256: str | None,
    market_id: str | None,
    published_at: str | None,
) -> list[dict[str, Any]]:
    """Catalogue rows (stable and beta) describing a served package."""

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        manifest = tomllib.loads(archive.read("manifest.toml").decode("utf-8"))
        try:
            metadata = tomllib.loads(archive.read("metadata.toml").decode("utf-8"))
        except KeyError:
            metadata = {}
    catalog_id = market_id if market_id is not None else str(manifest["id"])
    payload_table = metadata.get("payload")
    rows = [
        {"plugin_id": catalog_id, "version": manifest["version"], "channel": channel,
         "package_url": url,
         "package_sha256": catalog_sha256 or hashlib.sha256(content).hexdigest(),
         "payload_hash": payload_table.get("hash") if isinstance(payload_table, dict) else None,
         "created_at": published_at,
         "yanked_at": None}
        for channel in ("stable", "beta")
    ]
    if extra_release is not None:
        rows.append({**extra_release, "plugin_id": catalog_id})
    return rows


def _catalog_response(request: httpx.Request) -> httpx.Response:
    """Answer ``/api/v1/plugins/{id}/versions`` like the Market does."""

    parts = request.url.path.strip("/").split("/")
    if len(parts) != 5 or parts[:3] != ["api", "v1", "plugins"] or parts[4] != "versions":
        return httpx.Response(404, json={"detail": "Not Found"})
    rows = [r for r in _catalog_releases if r["plugin_id"] == parts[3]]
    if not rows:
        return httpx.Response(404, json={"detail": "插件不存在"})
    channel = request.url.params.get("channel")
    return httpx.Response(
        200, json=[r for r in rows if channel is None or r["channel"] == channel],
    )


# ─── Fixture: a fully wired bridge ASGI app pointed at tmp_path roots ──


@pytest.fixture
def bridge_e2e_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict[str, Any]]:
    """Build an ASGI bridge app + ISM all rooted under ``tmp_path``.

    Redirects the plugin root settings on :mod:`plugin.settings` so saved
    packages and unpacked plugins land in ``tmp_path``. Both the plugin_cli
    service and the market bridge resolve their roots through
    ``PluginCliPathPolicy.from_settings()``, so patching the settings module
    is enough — neither freezes the roots at import time anymore.

    Yields a dict with ``client`` (httpx AsyncClient), ``token``,
    ``user_root``, ``builtin_root``, ``packages_root``, ``lock_path``.
    """

    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "user"
    packages_root = tmp_path / "packages"
    profiles_root = tmp_path / "profiles"
    lock_path = tmp_path / "plugins.lock.json"
    for d in (builtin_root, user_root, packages_root, profiles_root):
        d.mkdir(parents=True, exist_ok=True)

    from plugin.server.application import plugin_cli as plugin_cli_pkg
    import plugin.settings as plugin_settings
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", user_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    # market_bridge no longer freezes USER_PLUGIN_CONFIG_ROOT at import time; it
    # resolves plugin roots through PluginCliPathPolicy.from_settings(), so the
    # plugin.settings patches above are picked up without patching the module
    # attribute (which no longer exists).
    monkeypatch.setattr(
        market_bridge_module,
        "_OAUTH_TOKEN_FILE",
        tmp_path / "market_auth.json",
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_OAUTH_PENDING_FILE",
        tmp_path / "market_oauth_pending.json",
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_OAUTH_CALLBACK_FILE",
        tmp_path / "oauth_callback.json",
    )

    # Seed an ISM rooted in tmp_path and publish it as the global singleton
    # so PluginCliService.upload_and_install can pick it up.
    scanner = PluginDirectoryScanner(builtin_root, user_root)
    mgr = InstallSourceManager(
        lock_path=lock_path,
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=scanner,
    )
    mgr.load()  # First_Startup seed
    set_global_manager(mgr)

    # Only the bridge's catalogue client talks to the test Market; package
    # downloads and other HTTP traffic stay real.
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        market_bridge_module,
        "_market_catalog_client",
        lambda: real_async_client(
            transport=httpx.MockTransport(_catalog_response),
            base_url=market_bridge_module.MARKET_API_URL,
            follow_redirects=False,
        ),
    )

    # Mount only the bridge router on a fresh FastAPI app.
    app = FastAPI(title="market-bridge-e2e")
    app.include_router(market_bridge_module.router)

    # Pull the live token from the module (bridge generates one per import).
    token = market_bridge_module.get_bridge_token()

    transport = ASGITransport(app=app)

    async def _build() -> AsyncClient:
        return AsyncClient(transport=transport, base_url="http://testserver")

    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    client = loop.run_until_complete(_build())

    try:
        yield {
            "client": client,
            "token": token,
            "user_root": user_root,
            "builtin_root": builtin_root,
            "packages_root": packages_root,
            "lock_path": lock_path,
            "oauth_token_file": tmp_path / "market_auth.json",
            "oauth_pending_file": tmp_path / "market_oauth_pending.json",
            "oauth_callback_file": tmp_path / "oauth_callback.json",
            "profiles_root": profiles_root,
            "manager": mgr,
            "service": plugin_cli_pkg,
        }
    finally:
        market_bridge_module._clear_account_summary_cache()
        loop.run_until_complete(client.aclose())
        set_global_manager(None)


def _code_catalog(bridge_e2e_env: dict[str, Any]) -> PluginCodeCatalog:
    return PluginCodeCatalog(
        user_exec_root=bridge_e2e_env["user_root"],
        builtin_root=bridge_e2e_env["builtin_root"],
        host_state_store=bridge_e2e_env["manager"].host_state_store,
    )


def _active_plugin_dir(bridge_e2e_env: dict[str, Any], plugin_id: str) -> Path:
    active = _code_catalog(bridge_e2e_env).resolve_active_dir(
        plugin_id, include_projects=False,
    )
    assert active is not None, f"active plugin dir missing for {plugin_id}"
    return active


def _assert_generation_dir(user_root: Path, active_dir: Path, plugin_id: str) -> None:
    rel = active_dir.resolve().relative_to(user_root.resolve()).as_posix()
    assert re.fullmatch(rf"\.g/[0-9a-f]{{8}}/{re.escape(plugin_id)}", rel), (
        f"expected .g/<8hex>/{plugin_id} layout, got {rel!r}"
    )


# ─── Tests ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("requested_market_id", ["401", "403"])
async def test_install_rejects_another_plugins_release(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    requested_market_id: str,
) -> None:
    """An existing or unknown Market ID cannot authorize another plugin's hash."""
    from plugin.server.routes import market_bridge as market_bridge_module

    version = "1.0.0"
    package_a, _ = _build_neko_plugin_zip(plugin_id="catalog_a", version=version)
    package_b, _ = _build_neko_plugin_zip(plugin_id="catalog_b", version=version)
    hash_a = hashlib.sha256(package_a).hexdigest()
    hash_b = hashlib.sha256(package_b).hexdigest()
    assert hash_a != hash_b

    async def forbidden_download(*args: Any, **kwargs: Any) -> Path:
        pytest.fail("another plugin's release reached download")

    monkeypatch.setattr(market_bridge_module, "_download_package_once", forbidden_download)
    client = bridge_e2e_env["client"]
    token = bridge_e2e_env["token"]
    lock_path = bridge_e2e_env["lock_path"]
    before = lock_path.read_bytes() if lock_path.exists() else None

    with (
        _serve_bytes(filename="a.neko-plugin", content=package_a, market_id="401"),
        _serve_bytes(filename="b.neko-plugin", content=package_b, market_id="402") as url_b,
    ):
        for market_id, expected_hash in (("401", hash_a), ("402", hash_b)):
            async with market_bridge_module._market_catalog_client() as catalog_client:
                response = await catalog_client.get(
                    f"{market_bridge_module.MARKET_API_URL.rstrip('/')}/api/v1/plugins/{market_id}/versions",
                    params={"channel": "stable"},
                )
            assert response.status_code == 200
            rows = response.json()
            assert len(rows) == 1
            assert rows[0]["plugin_id"] == market_id
            assert rows[0]["package_sha256"] == expected_hash

        response = await client.post(
            "/market/install", params={"token": token},
            json={"plugin_id": requested_market_id, "version": version, "channel": "stable",
                  "package_url": url_b, "package_sha256": hash_b},
        )
        assert response.status_code == 200
        task_id = response.json()["task_id"]
        try:
            await market_bridge_module._task_workers[task_id]
            response = await client.get(f"/market/tasks/{task_id}", params={"token": token})
            task = response.json()
            assert task["status"] == "failed", task
            assert task["error_code"] == "market_release_mismatch", task
        finally:
            market_bridge_module._task_workers.pop(task_id, None)
            market_bridge_module._tasks.pop(task_id, None)

    assert not (bridge_e2e_env["user_root"] / "catalog_a").exists()
    assert not (bridge_e2e_env["user_root"] / "catalog_b").exists()
    after = lock_path.read_bytes() if lock_path.exists() else None
    assert after == before


def test_market_task_cleanup_prunes_overflow_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Capacity pruning releases completed task states and their worker handles."""
    from plugin.server.routes import market_bridge as market_bridge_module

    class _DoneWorker:
        def done(self) -> bool:
            return True

    now = time.time()
    monkeypatch.setattr(market_bridge_module, "_TASK_MAX_ENTRIES", 1)
    monkeypatch.setattr(
        market_bridge_module,
        "_tasks",
        {
            "old": {"created_at": now - 20.0, "completed_at": now - 10.0},
            "new": {"created_at": now - 15.0, "completed_at": now - 5.0},
        },
    )
    workers = {"old": _DoneWorker(), "new": _DoneWorker()}
    monkeypatch.setattr(market_bridge_module, "_task_workers", workers)

    market_bridge_module._cleanup_tasks()

    assert "old" not in market_bridge_module._tasks
    assert "old" not in workers
    assert "new" in market_bridge_module._tasks
    assert "new" in workers


def test_market_task_cleanup_never_evicts_inflight_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F0317: in-flight tasks and active workers are never evicted on overflow or TTL."""
    from plugin.server.routes import market_bridge as market_bridge_module

    class _Worker:
        def __init__(self, is_done: bool) -> None:
            self._done = is_done

        def done(self) -> bool:
            return self._done

    monkeypatch.setattr(market_bridge_module, "_TASK_MAX_ENTRIES", 1)
    monkeypatch.setattr(
        market_bridge_module,
        "_tasks",
        {
            "inflight_old": {"created_at": 1.0, "completed_at": None},
            "done_mid": {"created_at": 2.0, "completed_at": 2.5},
            "active_worker_done_ts": {"created_at": 3.0, "completed_at": 3.5},
            "inflight_new": {"created_at": 4.0, "completed_at": None},
        },
    )
    workers = {
        "inflight_old": _Worker(False),
        "done_mid": _Worker(True),
        "active_worker_done_ts": _Worker(False),
        "inflight_new": _Worker(False),
    }
    monkeypatch.setattr(market_bridge_module, "_task_workers", workers)

    market_bridge_module._cleanup_tasks()

    assert "done_mid" not in market_bridge_module._tasks
    assert "done_mid" not in workers
    assert "inflight_old" in market_bridge_module._tasks
    assert "inflight_old" in workers
    assert "active_worker_done_ts" in market_bridge_module._tasks
    assert "active_worker_done_ts" in workers
    assert "inflight_new" in market_bridge_module._tasks
    assert "inflight_new" in workers


def test_market_task_cleanup_evicts_cancelled_done_worker_without_completed_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled/done worker missing completed_at must still expire by TTL and evict on overflow."""
    from plugin.server.routes import market_bridge as market_bridge_module

    class _Worker:
        def __init__(self, is_done: bool) -> None:
            self._done = is_done

        def done(self) -> bool:
            return self._done

    now = time.time()
    monkeypatch.setattr(market_bridge_module, "_TASK_MAX_ENTRIES", 2)
    monkeypatch.setattr(
        market_bridge_module,
        "_tasks",
        {
            "cancelled_expired": {"created_at": now - (market_bridge_module._TASK_TTL_SECONDS + 30.0), "completed_at": None},
            "cancelled_recent": {"created_at": now - 10.0, "completed_at": None},
            "active_worker": {"created_at": now - 5.0, "completed_at": None},
            "pending_without_worker": {"created_at": now - 2.0, "completed_at": None},
        },
    )
    workers = {
        "cancelled_expired": _Worker(True),
        "cancelled_recent": _Worker(True),
        "active_worker": _Worker(False),
    }
    monkeypatch.setattr(market_bridge_module, "_task_workers", workers)

    market_bridge_module._cleanup_tasks()

    assert "cancelled_expired" not in market_bridge_module._tasks
    assert "cancelled_expired" not in workers
    assert "cancelled_recent" not in market_bridge_module._tasks
    assert "cancelled_recent" not in workers
    assert "active_worker" in market_bridge_module._tasks
    assert "active_worker" in workers
    assert "pending_without_worker" in market_bridge_module._tasks


@pytest.mark.asyncio
async def test_market_install_task_can_be_cancelled_before_work_starts(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """The cancel endpoint stops a queued task before it can touch the package."""
    from plugin.server.routes import market_bridge as market_bridge_module

    task_id = "cancel-before-work"
    market_bridge_module._tasks[task_id] = {
        "task_id": task_id,
        "status": "pending",
        "stage": "pending",
        "progress": 0.0,
        "message": "任务已创建",
        "downloaded_bytes": 0,
        "total_bytes": None,
        "result": None,
        "error": None,
        "error_code": None,
        "created_at": time.time(),
        "completed_at": None,
        "rollback": None,
        "cancel_requested": False,
    }
    try:
        client: AsyncClient = bridge_e2e_env["client"]
        token = bridge_e2e_env["token"]
        response = await client.post(f"/market/tasks/{task_id}/cancel?token={token}")

        assert response.status_code == 200, response.text
        assert response.json()["cancel_requested"] is True

        payload = market_bridge_module.MarketInstallRequest(
            package_url="https://example.invalid/plugin.neko-plugin",
            package_sha256="a" * 64,
            plugin_id="cancel_test",
        )
        await market_bridge_module._execute_install(task_id, payload)

        task = market_bridge_module._tasks[task_id]
        assert task["status"] == "canceled"
        assert task["message"] == "安装已取消"
    finally:
        market_bridge_module._tasks.pop(task_id, None)
        market_bridge_module._task_workers.pop(task_id, None)


@pytest.mark.asyncio
async def test_market_catalog_plugins_use_same_origin_bridge(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    seen_urls: list[str] = []
    payload = {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "total_pages": 0,
    }

    class CatalogResponse:
        status_code = 200
        content = json.dumps(payload).encode("utf-8")
        headers = {
            "content-type": "application/json",
            "cache-control": "public, max-age=30",
            "x-request-id": "req-catalog-1",
        }

    class CatalogClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "CatalogClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> CatalogResponse:
            seen_urls.append(url)
            return CatalogResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", CatalogClient)
    monkeypatch.setattr(
        market_bridge_module,
        "MARKET_API_URL",
        "https://market.test",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    response = await client.get(
        "/market/catalog/api/v1/plugins?page=1&page_size=20&channel=stable"
    )

    assert response.status_code == 200
    assert response.json() == payload
    assert response.headers["x-request-id"] == "req-catalog-1"
    assert seen_urls == [
        "https://market.test/api/v1/plugins?page=1&page_size=20&channel=stable"
    ]


@pytest.mark.asyncio
async def test_market_catalog_latest_versions_use_same_origin_bridge(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The compact update-check endpoint stays on the fixed catalog proxy."""
    from plugin.server.routes import market_bridge as market_bridge_module

    seen_urls: list[str] = []
    payload = {
        "items": [
            {"plugin_id": 15, "channel": "stable", "version": "1.2.3", "published_at": "2026-01-01T00:00:00"},
        ]
    }

    class CatalogResponse:
        status_code = 200
        content = json.dumps(payload).encode("utf-8")
        headers = {"content-type": "application/json"}

    class CatalogClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "CatalogClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> CatalogResponse:
            seen_urls.append(url)
            return CatalogResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", CatalogClient)
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    response = await bridge_e2e_env["client"].get(
        "/market/catalog/api/v1/plugins/latest-versions?ids=15,18&channel=stable"
    )

    assert response.status_code == 200
    assert response.json() == payload
    assert seen_urls == [
        "https://market.test/api/v1/plugins/latest-versions?ids=15,18&channel=stable"
    ]


@pytest.mark.asyncio
async def test_market_catalog_readme_uses_same_origin_bridge(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The desktop detail dialog reads the reviewed README via this fixed path."""
    from plugin.server.routes import market_bridge as market_bridge_module

    seen_urls: list[str] = []
    payload = {"availability": "available", "content": "# Reviewed README"}

    class CatalogResponse:
        status_code = 200
        content = json.dumps(payload).encode("utf-8")
        headers = {"content-type": "application/json"}

    class CatalogClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "CatalogClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> CatalogResponse:
            seen_urls.append(url)
            return CatalogResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", CatalogClient)
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    response = await bridge_e2e_env["client"].get(
        "/market/catalog/api/v1/plugins/15/readme"
    )

    assert response.status_code == 200
    assert response.json() == payload
    assert seen_urls == ["https://market.test/api/v1/plugins/15/readme"]


@pytest.mark.asyncio
async def test_market_catalog_zones_use_same_origin_bridge(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The submission form reads the Market's zone list via this fixed path."""
    from plugin.server.routes import market_bridge as market_bridge_module

    seen_urls: list[str] = []
    payload = [{"id": "game", "name": "游戏", "pluginCount": 3}]

    class CatalogResponse:
        status_code = 200
        content = json.dumps(payload).encode("utf-8")
        headers = {"content-type": "application/json"}

    class CatalogClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "CatalogClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> CatalogResponse:
            seen_urls.append(url)
            return CatalogResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", CatalogClient)
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    response = await bridge_e2e_env["client"].get("/market/catalog/api/v1/zones")

    assert response.status_code == 200
    assert response.json() == payload
    assert seen_urls == ["https://market.test/api/v1/zones"]


@pytest.mark.asyncio
async def test_market_catalog_comments_use_same_origin_bridge(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The desktop detail dialog reads public comments via this fixed path."""
    from plugin.server.routes import market_bridge as market_bridge_module

    seen_urls: list[str] = []
    payload = {"messages": [], "next_cursor": None}

    class CatalogResponse:
        status_code = 200
        content = json.dumps(payload).encode("utf-8")
        headers = {"content-type": "application/json"}

    class CatalogClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "CatalogClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> CatalogResponse:
            seen_urls.append(url)
            return CatalogResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", CatalogClient)
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    response = await bridge_e2e_env["client"].get(
        "/market/catalog/api/v1/plugins/15/comments?after_id=22"
    )

    assert response.status_code == 200
    assert response.json() == payload
    assert seen_urls == [
        "https://market.test/api/v1/plugins/15/comments?after_id=22"
    ]


@pytest.mark.asyncio
async def test_market_catalog_bridge_rejects_upstream_redirects(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    seen_urls: list[str] = []

    class RedirectResponse:
        status_code = 302
        content = b""
        headers = {"location": "http://127.0.0.1:48911/private"}

    class RedirectClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "RedirectClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> RedirectResponse:
            seen_urls.append(url)
            return RedirectResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", RedirectClient)
    monkeypatch.setattr(
        market_bridge_module,
        "MARKET_API_URL",
        "https://market.test",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    response = await client.get("/market/catalog/api/v1/plugins")

    assert response.status_code == 502
    assert response.json()["code"] == "market_catalog_redirect_rejected"
    assert seen_urls == ["https://market.test/api/v1/plugins"]


@pytest.mark.asyncio
async def test_bridge_token_rejects_trusted_remote_origin(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "_main_server_port", lambda: 48911)

    res = await bridge_e2e_env["client"].get(
        "/market/bridge-token",
        headers={
            "Host": "127.0.0.1:48911",
            "Origin": "https://market.example.com",
        },
    )

    assert res.status_code == 403


@pytest.mark.asyncio
async def test_bridge_token_allows_local_same_origin(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "_main_server_port", lambda: 48911)

    res = await bridge_e2e_env["client"].get(
        "/market/bridge-token",
        headers={
            "Host": "127.0.0.1:48911",
            "Origin": "http://127.0.0.1:48911",
        },
    )

    assert res.status_code == 200
    assert res.json()["bridge_token"] == bridge_e2e_env["token"]


@pytest.mark.asyncio
async def test_market_install_rejects_invalid_bridge_token_before_side_effects(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """The Market bridge keeps its token contract independent from CSRF."""

    response = await bridge_e2e_env["client"].post(
        "/market/install?token=invalid",
        json={
            "package_url": "https://market.example/plugin.neko-plugin",
            "package_sha256": "a" * 64,
            "plugin_id": "demo",
        },
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "无效的 bridge token"}
    assert not response.headers.get("x-error-code")


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_policy", [False, True])
async def test_install_happy_path_writes_v2_lock_entry(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    saved_policy: bool,
) -> None:
    """End-to-end install: HTTP download → unpack → v2 lock entry.

    Validates the full download link:
      1. real HTTP fetch from a localhost server,
      2. sha256 check on downloaded bytes,
      3. unpack into ``USER_PLUGIN_CONFIG_ROOT``,
      4. ``record_market_install`` writes a v2 ``SourceDetailMarket`` row,
      5. ``GET /market/installed`` projects ``latest_install_source`` back.
    """

    plugin_id = "e2e_calendar"
    if saved_policy:
        from plugin.server.infrastructure.package_sources import DownloadPreferences
        from plugin.server.routes import market_bridge

        monkeypatch.setattr(market_bridge, "load_preferences", lambda: (DownloadPreferences(), False))
    version = "1.2.3"
    zip_bytes, expected_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version=version,
    )
    expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    lock_path: Path = bridge_e2e_env["lock_path"]

    with _serve_bytes(
        filename="e2e_calendar-1.2.3.neko-plugin", content=zip_bytes,
        published_at="2026-05-16T08:00:00.000000Z",
    ) as package_url:
        # Trigger the install task.
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": expected_payload_hash,
                "plugin_id": plugin_id,
                "version": version,
                "channel": "stable",
                # Stale client value; the lock must record the catalogue's.
                "published_at": "2026-05-01T00:00:00.000000Z",
                "mode": "install",
                "on_conflict": "fail",
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]

        # Poll until terminal state (≤ 30s; the actual download is local).
        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            assert poll.status_code == 200, poll.text
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)
        assert final_status is not None, "task did not reach terminal state"
        assert final_status["status"] == "completed", final_status

    # ─── Assert: HostStateStore entry written with the bytes we shipped ─
    host_state_path: Path = bridge_e2e_env["manager"].host_state_store.path
    assert host_state_path.exists(), "host state file not written"
    assert not lock_path.exists(), "legacy plugins.lock.json should not be written"
    from plugin.server.infrastructure.host_state_store import get_install_record_in_doc

    state_doc = json.loads(host_state_path.read_bytes())
    assert state_doc["schema_version"] == 1
    install_entry = get_install_record_in_doc(state_doc, plugin_id)
    assert isinstance(install_entry, dict), state_doc["installs"]
    assert install_entry["channel"] == "market"
    assert install_entry["root_id"] == "user"
    assert re.fullmatch(
        rf"\.g/[0-9a-f]{{8}}/{re.escape(plugin_id)}",
        install_entry["rel_code_path"],
    ), install_entry["rel_code_path"]
    detail = install_entry["source_detail"]

    # All four v2 fields must be populated by the bytes that actually
    # landed on disk — sha256 from re-hashing, payload_hash from unpack
    # output, channel + published_at from the Market catalogue row.
    assert detail["plugin_market_id"] == plugin_id
    assert detail["version"] == version
    assert detail["package_url"] == f"http://127.0.0.1:{package_url.split(':')[-1].split('/')[0]}/e2e_calendar-1.2.3.neko-plugin" or detail["package_url"].endswith("e2e_calendar-1.2.3.neko-plugin")
    assert detail["package_sha256"] == expected_sha256
    assert detail["payload_hash"] == expected_payload_hash
    assert detail["channel"] == "stable"
    assert detail["published_at"] == "2026-05-16T08:00:00.000000Z"
    assert detail["previous_version"] is None  # fresh install

    # ─── Assert: directory was actually unpacked into .g/<8hex>/<id> ───
    unpacked_dir = _active_plugin_dir(bridge_e2e_env, plugin_id)
    _assert_generation_dir(user_root, unpacked_dir, plugin_id)
    assert unpacked_dir.resolve() == (user_root / install_entry["rel_code_path"]).resolve()
    assert unpacked_dir.is_dir(), f"unpacked dir missing: {unpacked_dir}"
    plugin_toml = unpacked_dir / "plugin.toml"
    assert plugin_toml.is_file()
    assert version in plugin_toml.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_installed_endpoint_projects_latest_install_source(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """After install, ``/market/installed`` returns the v2 projection."""

    plugin_id = "e2e_companion"
    version = "0.4.0"
    zip_bytes, payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version=version,
    )
    expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]

    with _serve_bytes(
        filename=f"{plugin_id}-{version}.neko-plugin", content=zip_bytes,
        published_at="2026-05-16T09:00:00.000000Z",
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": payload_hash,
                "plugin_id": plugin_id,
                "version": version,
                "channel": "beta",
                "published_at": "2026-05-16T09:00:00.000000Z",
                "mode": "install",
                "on_conflict": "fail",
            },
        )
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            if poll.json()["status"] in ("completed", "failed"):
                assert poll.json()["status"] == "completed", poll.json()
                break
            await asyncio.sleep(0.05)

    # `/market/installed` should now project our v2 source_detail
    # back to the front-end via `latest_install_source`. Note: the
    # endpoint relies on PluginCliService.list_local_plugins() which
    # scans the *built-in* plugin directory by default. In our test
    # roots that scan returns nothing, so we instead read the lock
    # snapshot directly to validate the projection function.
    from plugin.server.routes.market_bridge import _project_market_source_detail

    mgr: InstallSourceManager = bridge_e2e_env["manager"]
    snapshot = mgr.snapshot()
    [entry] = [e for e in snapshot.entries
               if e.plugin_id == plugin_id and not e.removed]

    projected = _project_market_source_detail(entry)
    assert projected is not None
    assert projected["channel"] == "beta"
    assert projected["version"] == version
    assert projected["package_sha256"] == expected_sha256
    assert projected["payload_hash"] == payload_hash
    assert projected["published_at"] == "2026-05-16T09:00:00.000000Z"
    assert projected["package_url"].endswith(f"{plugin_id}-{version}.neko-plugin")


@pytest.mark.asyncio
@pytest.mark.parametrize("retained_profile", [False, True], ids=["clean", "legacy-profile"])
async def test_built_market_package_install_surfaces_in_plugin_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bridge_e2e_env: dict[str, Any],
    retained_profile: bool,
) -> None:
    """Build package → Market download → bridge install → plugin list source."""

    plugin_id = "simple_plugin"
    version = "0.1.0"
    source_dir = tmp_path / "market_source" / plugin_id
    package_path = tmp_path / "market_packages" / f"{plugin_id}.neko-plugin"
    package_path.parent.mkdir(parents=True)
    shutil.copytree(FIXTURE_PLUGINS_ROOT / plugin_id, source_dir)

    build_result = build_plugin(source_dir, package_path)
    package_bytes = package_path.read_bytes()
    expected_sha256 = hashlib.sha256(package_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    profiles_root: Path = bridge_e2e_env["profiles_root"]

    legacy_profile_dir = profiles_root / plugin_id
    legacy_contents = {
        "default.toml": b"legacy default profile\r\n",
        "custom.toml": b"legacy custom profile\n",
    }
    if retained_profile:
        legacy_profile_dir.mkdir()
        for filename, content in legacy_contents.items():
            (legacy_profile_dir / filename).write_bytes(content)

    with _serve_bytes(
        filename=f"{plugin_id}-{version}.neko-plugin", content=package_bytes,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": build_result.payload_hash,
                "plugin_id": plugin_id,
                "version": version,
                "channel": "stable",
                "published_at": "2026-05-21T08:00:00.000000Z",
                "mode": "install",
                "on_conflict": "fail",
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            assert poll.status_code == 200, poll.text
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None, "task did not reach terminal state"
    assert final_status["status"] == "completed", final_status
    installed_dir = _active_plugin_dir(bridge_e2e_env, plugin_id)
    _assert_generation_dir(user_root, installed_dir, plugin_id)
    installed_toml = installed_dir / "plugin.toml"
    assert installed_toml.is_file()
    manager: InstallSourceManager = bridge_e2e_env["manager"]
    [entry] = [entry for entry in manager.snapshot().entries if entry.plugin_id == plugin_id]
    assert entry.profile_dir == ""
    assert entry.profile_installed is False
    if retained_profile:
        assert {
            path.name: path.read_bytes() for path in legacy_profile_dir.iterdir()
        } == legacy_contents
    else:
        assert not legacy_profile_dir.exists()

    from plugin.server.application.plugins import query_service as query_module

    monkeypatch.setattr(
        query_module.state,
        "get_plugins_snapshot_cached",
        lambda timeout=2.0: {
            plugin_id: {
                "id": plugin_id,
                "name": "Simple Plugin",
                "description": "Minimal fixture plugin.",
                "version": version,
                "config_path": str(installed_toml),
            }
        },
    )
    monkeypatch.setattr(
        query_module.state,
        "get_plugin_hosts_snapshot_cached",
        lambda timeout=2.0: {},
    )
    monkeypatch.setattr(
        query_module.state,
        "get_event_handlers_snapshot_cached",
        lambda timeout=2.0: {},
    )

    [plugin_card] = query_module._build_plugin_list_sync("en")
    install_source = plugin_card["install_source"]
    assert install_source["source"] == "market"
    assert install_source["reason"] == "user_requested"
    assert install_source["source_detail"]["plugin_market_id"] == plugin_id
    assert install_source["source_detail"]["version"] == version
    assert install_source["source_detail"]["package_sha256"] == expected_sha256
    assert install_source["source_detail"]["payload_hash"] == build_result.payload_hash


@pytest.mark.asyncio
async def test_authenticated_market_install_reports_usage(
    monkeypatch: pytest.MonkeyPatch,
    bridge_e2e_env: dict[str, Any],
) -> None:
    """Successful install reports Market DB id + local plugin id."""

    from plugin.server.routes import market_bridge as market_bridge_module

    reports: list[dict[str, Any]] = []
    report_received = asyncio.Event()
    real_async_client = load_httpx().AsyncClient

    class _RecordingAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._delegate = real_async_client(*args, **kwargs)

        @property
        def is_closed(self) -> bool:
            return self._delegate.is_closed

        async def __aenter__(self) -> "_RecordingAsyncClient":
            await self._delegate.__aenter__()
            return self

        async def __aexit__(self, *args: Any) -> None:
            await self._delegate.__aexit__(*args)

        def build_request(self, *args: Any, **kwargs: Any) -> httpx.Request:
            return self._delegate.build_request(*args, **kwargs)

        async def send(self, *args: Any, **kwargs: Any) -> httpx.Response:
            return await self._delegate.send(*args, **kwargs)

        async def post(
            self,
            url: str,
            *,
            headers: dict[str, str] | None = None,
            json: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> httpx.Response:
            if url == "https://market.test/api/v1/me/installs":
                reports.append({"headers": headers or {}, "json": json or {}})
                report_received.set()
                return httpx.Response(
                    200,
                    json={"ok": True},
                    request=httpx.Request("POST", url),
                )
            return await self._delegate.post(
                url,
                headers=headers,
                json=json,
                **kwargs,
            )

    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(
        load_httpx(),
        "AsyncClient",
        _RecordingAsyncClient,
    )

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "market-access-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "market_api_url": "https://market.test",
            }
        ),
        encoding="utf-8",
    )

    local_plugin_id = "reported_plugin"
    version = "2.5.0"
    zip_bytes, payload_hash = _build_neko_plugin_zip(
        plugin_id=local_plugin_id,
        version=version,
    )
    expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]

    with _serve_bytes(
        filename=f"{local_plugin_id}-{version}.neko-plugin",
        content=zip_bytes,
        market_id="42",
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": payload_hash,
                "plugin_id": "42",
                "expected_plugin_toml_id": local_plugin_id,
                "version": version,
                "channel": "stable",
                "published_at": "2026-05-21T08:30:00.000000Z",
                "mode": "install",
                "on_conflict": "fail",
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            assert poll.status_code == 200, poll.text
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None, "task did not reach terminal state"
    assert final_status["status"] == "completed", final_status
    await asyncio.wait_for(report_received.wait(), timeout=5)
    assert len(reports) == 1

    report = reports[0]
    assert report["headers"]["Authorization"] == "Bearer market-access-token"
    assert report["json"] == {
        "plugin_id": 42,
        "version": version,
        "channel": "stable",
        "package_sha256": expected_sha256,
        "payload_hash": payload_hash,
        "installed_plugin_id": local_plugin_id,
        "client_id": "neko-desktop",
    }


@pytest.mark.asyncio
async def test_oauth_status_clears_expired_market_token(
    bridge_e2e_env: dict[str, Any],
) -> None:
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    expired_at = time.time() - 10
    token_file.write_text(
        json.dumps(
            {
                "access_token": "expired-token",
                "expires_at": expired_at,
                "user": {"username": "expired-user"},
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["authenticated"] is False
    assert body["expires_at"] is None
    assert not token_file.exists()


def test_oauth_token_provenance_accepts_offline_access_and_legacy_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")

    base_token = {
        "auth_url": "https://auth.test",
        "issuer": "https://auth.test/",
        "subject": "test-subject",
        "client_id": "neko-desktop",
        "refresh_generation": 0,
    }

    assert market_bridge_module._oauth_token_provenance_matches({
        **base_token,
        "scope": "openid email profile offline_access",
    })
    assert market_bridge_module._oauth_token_provenance_matches({
        **base_token,
        "scope": "openid email profile offline",
    })


@pytest.mark.asyncio
async def test_oauth_status_uses_fresh_cached_market_user(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")

    async def fail_fetch_market_user(access_token: Any) -> dict[str, Any] | None:
        raise AssertionError("fresh cached status must not call Market /auth/me")

    monkeypatch.setattr(market_bridge_module, "_fetch_market_user", fail_fetch_market_user)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "cached-access-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "market_api_url": "https://market.test",
                "market_api_url_last_verified": "https://market.test",
                "market_user_verified_at": time.time(),
                "user": {"username": "cached-user", "auth_user_id": "test-subject"},
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["authenticated"] is True
    assert body["user"]["username"] == "cached-user"


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403])
async def test_fetch_auth_userinfo_marks_rejected_tokens(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    class RejectingResponse:
        status_code = 0

    RejectingResponse.status_code = status_code

    class RejectingClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "RejectingClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> RejectingResponse:
            return RejectingResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", RejectingClient)

    with pytest.raises(market_bridge_module._OAuthAccessTokenRejected):
        await market_bridge_module._fetch_auth_userinfo("rejected-access-token")


@pytest.mark.asyncio
async def test_fetch_market_user_logs_safe_http_failure_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    access_token = "secret-access-token-must-not-appear"
    response_secret = "private-response-detail-must-not-appear"
    captured_logs: list[str] = []

    class RejectingResponse:
        status_code = 409
        headers = {"x-request-id": "req-safe-123"}
        text = response_secret

    class RejectingClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "RejectingClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> RejectingResponse:
            return RejectingResponse()

    class CapturingLogger:
        def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
            captured_logs.append(message.format(*args))

    monkeypatch.setattr(load_httpx(), "AsyncClient", RejectingClient)
    monkeypatch.setattr(market_bridge_module, "logger", CapturingLogger())
    monkeypatch.setattr(
        market_bridge_module,
        "MARKET_API_URL",
        "https://user:password@market.test/private?api_key=also-secret",
    )

    assert await market_bridge_module._fetch_market_user(access_token) is None

    assert len(captured_logs) == 1
    log_line = captured_logs[0]
    assert "category=identity_conflict" in log_line
    assert "status=409" in log_line
    assert "request_id=req-safe-123" in log_line
    assert "origin=https://market.test" in log_line
    assert "elapsed_ms=" in log_line
    assert access_token not in log_line
    assert response_secret not in log_line
    assert "password" not in log_line
    assert "api_key" not in log_line


@pytest.mark.asyncio
async def test_fetch_market_user_logs_safe_network_failure_without_exception_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    access_token = "network-secret-token-must-not-appear"
    captured_logs: list[str] = []

    class FailingClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FailingClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> None:
            raise httpx.ConnectError(
                f"proxy password and bearer {access_token} must stay private"
            )

    class CapturingLogger:
        def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
            captured_logs.append(message.format(*args))

    monkeypatch.setattr(load_httpx(), "AsyncClient", FailingClient)
    monkeypatch.setattr(market_bridge_module, "logger", CapturingLogger())
    monkeypatch.setattr(
        market_bridge_module,
        "MARKET_API_URL",
        "https://market.test/api?private=query",
    )

    assert await market_bridge_module._fetch_market_user(access_token) is None

    assert len(captured_logs) == 1
    log_line = captured_logs[0]
    assert "category=connection_error" in log_line
    assert "status=unavailable" in log_line
    assert "request_id=unavailable" in log_line
    assert "origin=https://market.test" in log_line
    assert access_token not in log_line
    assert "proxy password" not in log_line
    assert "private=query" not in log_line


@pytest.mark.asyncio
async def test_auth_token_lifecycle_logs_are_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    response_secret = "private-response-token"
    exception_secret = "proxy-password-and-token"
    captured_logs: list[str] = []

    class TokenClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "TokenClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, *args: Any, **kwargs: Any) -> httpx.Response:
            data = kwargs.get("data") or {}
            if url.endswith("/oauth2/revoke"):
                raise httpx.ConnectError(exception_secret)
            status_code = 400 if data.get("grant_type") == "authorization_code" else 503
            return httpx.Response(
                status_code,
                text=response_secret,
                headers={"x-request-id": "req-token-safe"},
                request=httpx.Request("POST", "https://auth.test/oauth2/token"),
            )

    class CapturingLogger:
        def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
            captured_logs.append(message.format(*args))

        def debug(self, message: str, *args: Any, **kwargs: Any) -> None:
            captured_logs.append(message.format(*args))

    monkeypatch.setattr(load_httpx(), "AsyncClient", TokenClient)
    monkeypatch.setattr(market_bridge_module, "logger", CapturingLogger())
    monkeypatch.setattr(
        market_bridge_module,
        "NEKO_AUTH_URL",
        "https://auth-user:auth-password@auth.test/private?client_secret=query-secret",
    )

    with pytest.raises(market_bridge_module.HTTPException):
        await market_bridge_module._exchange_oauth_code(
            "authorization-code-secret",
            "verifier-secret",
            "http://127.0.0.1/callback",
        )
    with pytest.raises(market_bridge_module.HTTPException):
        await market_bridge_module._refresh_oauth_token(
            {
                "refresh_token": "refresh-token-secret",
                "refresh_generation": 0,
            }
        )
    await market_bridge_module._revoke_oauth_token_best_effort(
        {
            "refresh_token": "revoke-refresh-secret",
            "access_token": "revoke-access-secret",
        }
    )

    assert len(captured_logs) == 4
    joined = "\n".join(captured_logs)
    assert "operation=exchange" in joined
    assert "operation=refresh" in joined
    assert "operation=revoke" in joined
    assert "request_id=req-token-safe" in joined
    assert "origin=https://auth.test" in joined
    for secret in (
        response_secret,
        exception_secret,
        "authorization-code-secret",
        "verifier-secret",
        "refresh-token-secret",
        "revoke-refresh-secret",
        "revoke-access-secret",
        "auth-password",
        "query-secret",
    ):
        assert secret not in joined


@pytest.mark.asyncio
async def test_download_package_logs_safe_network_failure_without_signed_url(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    package_url = (
        "https://download-user:download-password@cdn.test/plugin.neko-plugin"
        "?signature=secret-signature"
    )
    captured_logs: list[str] = []

    def respond(url: str) -> Any:
        raise httpx.ConnectError(f"failed to fetch signed package URL {package_url}")

    class CapturingLogger:
        def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
            captured_logs.append(message.format(*args))

    _fake_download_client(monkeypatch, respond)
    monkeypatch.setattr(market_bridge_module, "logger", CapturingLogger())

    with pytest.raises(ValueError, match=r"^下载网络错误$"):
        await market_bridge_module._download_package(package_url, {})

    assert len(captured_logs) == 1
    log_line = captured_logs[0]
    assert "category=connection_error" in log_line
    assert "status=unavailable" in log_line
    assert "request_id=unavailable" in log_line
    assert "origin=https://cdn.test" in log_line
    assert "elapsed_ms=" in log_line
    assert "download-password" not in log_line
    assert "secret-signature" not in log_line
    assert package_url not in log_line


@pytest.mark.asyncio
async def test_download_package_retries_allowlisted_proxy_via_github_direct(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A stream failure on a specified mirror is retried from GitHub direct."""
    from plugin.server.routes import market_bridge as market_bridge_module

    attempts: list[str] = []

    def respond(url: str) -> _FakeDownloadResponse:
        if url == _MIRROR_URL:
            return _FakeDownloadResponse(url, _body(error=httpx.ReadError("proxy stream closed")), 14)
        return _FakeDownloadResponse(url, _body(b"direct-package"), 14)

    _fake_download_client(monkeypatch, respond, attempts)
    monkeypatch.setattr(
        market_bridge_module.PluginCliPathPolicy,
        "from_settings",
        classmethod(lambda cls: type("Policy", (), {"package_artifacts_root": tmp_path})()),
    )

    result, effective_url = await market_bridge_module._download_package(
        _RELEASE_URL, _mirror_task(direct_fallback=True),
    )

    assert attempts == [_MIRROR_URL, _RELEASE_URL]
    assert effective_url == _RELEASE_URL
    assert result.read_bytes() == b"direct-package"


@pytest.mark.asyncio
async def test_download_package_does_not_retry_oversized_allowlisted_proxy(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A size-policy refusal must not download the same release from another source."""
    from plugin.server.routes import market_bridge as market_bridge_module

    attempts: list[str] = []

    def respond(url: str) -> _FakeDownloadResponse:
        length = market_bridge_module._DOWNLOAD_MAX_BYTES + 1 if url == _MIRROR_URL else 14
        return _FakeDownloadResponse(url, _body(b"direct-package"), length)

    _fake_download_client(monkeypatch, respond, attempts)
    monkeypatch.setattr(
        market_bridge_module.PluginCliPathPolicy,
        "from_settings",
        classmethod(lambda cls: type("Policy", (), {"package_artifacts_root": tmp_path})()),
    )

    task = _mirror_task(direct_fallback=True)
    with pytest.raises(market_bridge_module._DownloadAttemptError) as raised:
        await market_bridge_module._download_package(_RELEASE_URL, task)

    assert attempts == [_MIRROR_URL]
    assert raised.value.code == "package_size_exceeded"
    assert raised.value.retryable is False
    assert task["downloaded_bytes"] == 0
    assert task["total_bytes"] == market_bridge_module._DOWNLOAD_MAX_BYTES + 1
    assert not list((tmp_path / ".downloads").glob("*.neko-plugin"))


@pytest.mark.asyncio
async def test_direct_download_hash_mismatch_does_not_retry_github_again(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A network fallback is verified as direct and never triggers a second retry."""
    from plugin.server.routes import market_bridge as market_bridge_module

    attempts: list[str] = []

    def respond(url: str) -> _FakeDownloadResponse:
        if url == _MIRROR_URL:
            return _FakeDownloadResponse(url, _body(error=httpx.ReadError("proxy stream closed")), 13)
        return _FakeDownloadResponse(url, _body(b"wrong-package"), 13)

    _fake_download_client(monkeypatch, respond, attempts)
    monkeypatch.setattr(
        market_bridge_module.PluginCliPathPolicy,
        "from_settings",
        classmethod(lambda cls: type("Policy", (), {"package_artifacts_root": tmp_path})()),
    )

    task = _mirror_task(direct_fallback=True)
    package_path, effective_url = await market_bridge_module._download_package(_RELEASE_URL, task)
    with pytest.raises(ValueError, match="SHA256 校验失败"):
        await market_bridge_module._verify_downloaded_package_with_fallback(
            effective_url,
            package_path,
            hashlib.sha256(b"valid-package").hexdigest(),
            task,
        )

    assert attempts == [_MIRROR_URL, _RELEASE_URL]


@pytest.mark.asyncio
async def test_invalid_expected_hash_does_not_trigger_proxy_fallback(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Invalid Market metadata is rejected before retrying a proxy download."""
    from plugin.server.routes import market_bridge as market_bridge_module

    direct_url = (
        "https://github.com/example/plugin/releases/download/v1.0.0/"
        "plugin.neko-plugin"
    )
    proxied_url = f"https://cdn.gh-proxy.org/{direct_url}"
    package_path = tmp_path / "proxy.neko-plugin"
    package_path.write_bytes(b"valid-package")
    fallback_attempted = False

    async def unexpected_download(url: str, task: dict[str, Any]) -> Path:
        nonlocal fallback_attempted
        fallback_attempted = True
        raise AssertionError(f"unexpected fallback download: {url}")

    monkeypatch.setattr(market_bridge_module, "_download_package_once", unexpected_download)

    with pytest.raises(ValueError, match="SHA256"):
        await market_bridge_module._verify_downloaded_package_with_fallback(
            proxied_url,
            package_path,
            "a" * 63,
            {},
        )

    assert fallback_attempted is False
    assert package_path.read_bytes() == b"valid-package"


@pytest.mark.asyncio
async def test_download_cancellation_removes_temporary_package(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Cancelling a stream removes the partially created Market package."""
    from plugin.server.routes import market_bridge as market_bridge_module

    _fake_download_client(monkeypatch, lambda url: _FakeDownloadResponse(
        url, _body(b"partial-package", error=asyncio.CancelledError()), 15,
    ))
    monkeypatch.setattr(
        market_bridge_module.PluginCliPathPolicy,
        "from_settings",
        classmethod(lambda cls: type("Policy", (), {"package_artifacts_root": tmp_path})()),
    )

    with pytest.raises(asyncio.CancelledError):
        await market_bridge_module._download_package_once("https://cdn.test/package", {})

    assert not list((tmp_path / ".downloads").glob("*.neko-plugin"))


@pytest.mark.asyncio
async def test_proxy_verification_cancellation_removes_temporary_package(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Cancellation waits for the proxy verifier thread before cleanup."""
    from plugin.server.routes import market_bridge as market_bridge_module

    package_path = tmp_path / "proxy.neko-plugin"
    package_path.write_bytes(b"proxy-package")
    verifier_started = threading.Event()
    release_verifier = threading.Event()
    verifier_finished = threading.Event()
    cancellation_wait_started = asyncio.Event()
    wait_for_verification = market_bridge_module._wait_for_verification_task

    def blocking_verifier(path: Path, expected_hash: str) -> str:
        with path.open("rb"):
            verifier_started.set()
            assert release_verifier.wait(2)
        verifier_finished.set()
        return "passed"

    async def observe_cancellation_wait(verification_task: asyncio.Task[Any]) -> None:
        cancellation_wait_started.set()
        await wait_for_verification(verification_task)

    monkeypatch.setattr(market_bridge_module, "_verify_sha256_file", blocking_verifier)
    monkeypatch.setattr(
        market_bridge_module,
        "_wait_for_verification_task",
        observe_cancellation_wait,
    )

    verification = asyncio.create_task(
        market_bridge_module._verify_downloaded_package_with_fallback(
            _RELEASE_URL,
            package_path,
            "a" * 64,
            _mirror_task(direct_fallback=False),
        )
    )
    assert await asyncio.to_thread(verifier_started.wait, 1)
    verification.cancel()
    await asyncio.wait_for(cancellation_wait_started.wait(), timeout=1)

    assert package_path.exists()
    assert not verification.done()
    release_verifier.set()
    with pytest.raises(asyncio.CancelledError):
        await verification

    assert verifier_finished.is_set()
    assert not package_path.exists()


@pytest.mark.asyncio
async def test_direct_verification_cancellation_removes_temporary_package(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Cancellation waits for the direct verifier thread before cleanup."""
    from plugin.server.routes import market_bridge as market_bridge_module

    proxy_path = tmp_path / "proxy.neko-plugin"
    direct_path = tmp_path / "direct.neko-plugin"
    proxy_path.write_bytes(b"proxy-package")
    direct_path.write_bytes(b"direct-package")
    verifier_started = threading.Event()
    release_verifier = threading.Event()
    verifier_finished = threading.Event()
    cancellation_wait_started = asyncio.Event()
    wait_for_verification = market_bridge_module._wait_for_verification_task

    def verify_or_block(path: Path, expected_hash: str) -> str:
        if path == proxy_path:
            raise ValueError("SHA256 校验失败")
        with path.open("rb"):
            verifier_started.set()
            assert release_verifier.wait(2)
        verifier_finished.set()
        return "passed"

    async def download_direct(url: str, task: dict[str, Any]) -> Path:
        assert url == _RELEASE_URL
        assert task["_download_route"].candidates == ()
        return direct_path

    async def observe_cancellation_wait(verification_task: asyncio.Task[Any]) -> None:
        cancellation_wait_started.set()
        await wait_for_verification(verification_task)

    monkeypatch.setattr(market_bridge_module, "_verify_sha256_file", verify_or_block)
    monkeypatch.setattr(market_bridge_module, "_download_package_once", download_direct)
    monkeypatch.setattr(
        market_bridge_module,
        "_wait_for_verification_task",
        observe_cancellation_wait,
    )

    verification = asyncio.create_task(
        market_bridge_module._verify_downloaded_package_with_fallback(
            _RELEASE_URL,
            proxy_path,
            "a" * 64,
            _mirror_task(direct_fallback=False),
        )
    )
    assert await asyncio.to_thread(verifier_started.wait, 1)
    verification.cancel()
    await asyncio.wait_for(cancellation_wait_started.wait(), timeout=1)

    assert direct_path.exists()
    assert not verification.done()
    release_verifier.set()
    with pytest.raises(asyncio.CancelledError):
        await verification

    assert verifier_finished.is_set()
    assert not proxy_path.exists()
    assert not direct_path.exists()


@pytest.mark.asyncio
async def test_hash_mismatch_retries_allowlisted_proxy_via_github_direct(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A mirror 200 with invalid bytes retries direct before reporting a mismatch."""
    from plugin.server.routes import market_bridge as market_bridge_module

    attempts: list[str] = []

    def respond(url: str) -> _FakeDownloadResponse:
        body = b"proxy-error-page" if url == _MIRROR_URL else b"valid-package"
        return _FakeDownloadResponse(url, _body(body), len(body))

    _fake_download_client(monkeypatch, respond, attempts)
    monkeypatch.setattr(
        market_bridge_module.PluginCliPathPolicy,
        "from_settings",
        classmethod(lambda cls: type("Policy", (), {"package_artifacts_root": tmp_path})()),
    )

    task = _mirror_task(direct_fallback=False)
    proxy_path = await market_bridge_module._download_package_once(_RELEASE_URL, task)
    expected_hash = hashlib.sha256(b"valid-package").hexdigest()

    package_path, sha_check = await market_bridge_module._verify_downloaded_package_with_fallback(
        _RELEASE_URL,
        proxy_path,
        expected_hash,
        task,
    )

    assert attempts == [_MIRROR_URL, _RELEASE_URL]
    assert package_path.read_bytes() == b"valid-package"
    assert sha_check == "passed"
    assert not proxy_path.exists()


@pytest.mark.asyncio
async def test_oauth_account_summary_aggregates_safe_fields_and_caches(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The desktop receives a display projection, never raw OAuth identity data."""

    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    market_bridge_module._clear_account_summary_cache()

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "local-access-token",
                "refresh_token": "must-not-leak",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )
    calls = {"auth": 0, "market": 0}

    async def fetch_auth(_: Any) -> dict[str, Any]:
        calls["auth"] += 1
        return {
            "name": "Neko User",
            "preferred_username": "neko-user",
            "picture": "https://cdn.test/avatar.png",
            "email": "private@example.test",
            "sub": "private-subject",
            "login_method_kind": "google",
        }

    async def fetch_market(_: dict[str, Any]) -> dict[str, Any]:
        calls["market"] += 1
        return {
            "username": "market-name",
            "account_summary": {
                "member_days": 12,
                "published_plugins": 2,
                "installed_plugins": 5,
                "total_downloads": 20,
            },
            "permissions": ["private"],
        }

    monkeypatch.setattr(market_bridge_module, "_fetch_auth_userinfo", fetch_auth)
    monkeypatch.setattr(market_bridge_module, "_fetch_current_market_user", fetch_market)

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    first = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )
    second = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert calls == {"auth": 1, "market": 1}
    body = first.json()
    assert body == {
        "authenticated": True,
        "profile": {
            "display_name": "Neko User",
            "username": "neko-user",
            "avatar_url": "https://cdn.test/avatar.png",
            "login_method": "google",
        },
        "market": {
            "member_days": 12,
            "published_plugins": 2,
            "installed_plugins": 5,
            "total_downloads": 20,
        },
        "sources": {
            "auth": {"status": "ready"},
            "market": {"status": "ready"},
            "community": {"status": "unavailable"},
        },
        "expires_at": pytest.approx(time.time() + 3600, abs=5),
    }
    assert second.json() == body
    serialized = json.dumps(body)
    assert "private@example.test" not in serialized
    assert "private-subject" not in serialized
    assert "must-not-leak" not in serialized


@pytest.mark.asyncio
async def test_oauth_account_summary_refreshes_token_rejected_before_expiry(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "rejected-access-token",
                "refresh_token": "valid-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    async def fetch_auth(access_token: Any) -> dict[str, Any]:
        if access_token == "rejected-access-token":
            raise market_bridge_module._OAuthAccessTokenRejected
        assert access_token == "refreshed-access-token"
        return {"name": "Refreshed User"}

    market_tokens: list[str] = []

    async def fetch_market(token_data: dict[str, Any]) -> dict[str, Any]:
        access_token = str(token_data["access_token"])
        market_tokens.append(access_token)
        if access_token == "refreshed-access-token":
            return {"username": "refreshed-user"}
        return {}

    async def refresh(token_data: dict[str, Any]) -> dict[str, Any]:
        refreshed = dict(token_data)
        refreshed.update(
            {
                "access_token": "refreshed-access-token",
                "expires_at": time.time() + 3600,
                "refresh_generation": 1,
            }
        )
        return refreshed

    monkeypatch.setattr(market_bridge_module, "_fetch_auth_userinfo", fetch_auth)
    monkeypatch.setattr(market_bridge_module, "_fetch_current_market_user", fetch_market)
    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", refresh)

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] is True
    assert body["profile"]["display_name"] == "Refreshed User"
    assert market_tokens[-1] == "refreshed-access-token"
    assert json.loads(token_file.read_text(encoding="utf-8"))["access_token"] == (
        "refreshed-access-token"
    )


@pytest.mark.asyncio
async def test_oauth_account_summary_keeps_auth_token_when_market_rejects_it(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "market-rejected-access-token",
                "refresh_token": "valid-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    async def fetch_auth(_: Any) -> dict[str, Any]:
        return {
            "name": "Market User",
            "preferred_username": "auth-market-user",
        }

    class MarketRejectedResponse:
        status_code = 401
        headers = {"x-request-id": "req-market-rejected"}

    class MarketRejectedClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "MarketRejectedClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> MarketRejectedResponse:
            return MarketRejectedResponse()

    async def fail_refresh(token_data: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("Market 401 must not refresh the Auth token")

    monkeypatch.setattr(market_bridge_module, "_fetch_auth_userinfo", fetch_auth)
    monkeypatch.setattr(
        load_httpx(),
        "AsyncClient",
        MarketRejectedClient,
    )
    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", fail_refresh)

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] is True
    assert body["profile"]["username"] == "auth-market-user"
    assert body["sources"]["market"]["status"] == "unavailable"
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["access_token"] == "market-rejected-access-token"
    assert saved["refresh_generation"] == 0


@pytest.mark.asyncio
async def test_oauth_account_summary_clears_session_when_refresh_is_rejected(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "revoked-access-token",
                "refresh_token": "revoked-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    async def reject_auth(_: Any) -> dict[str, Any]:
        raise market_bridge_module._OAuthAccessTokenRejected

    async def fetch_market(_: dict[str, Any]) -> None:
        return None

    async def reject_refresh(_: dict[str, Any]) -> dict[str, Any]:
        raise market_bridge_module.HTTPException(
            status_code=401,
            detail="Auth refresh token 已失效",
        )

    monkeypatch.setattr(market_bridge_module, "_fetch_auth_userinfo", reject_auth)
    monkeypatch.setattr(market_bridge_module, "_fetch_current_market_user", fetch_market)
    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", reject_refresh)

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is False
    assert not token_file.exists()


@pytest.mark.asyncio
async def test_oauth_account_summary_keeps_session_when_sources_are_unavailable(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "temporarily-unverifiable-token",
                "refresh_token": "refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    async def unavailable_auth(_: Any) -> None:
        return None

    async def unavailable_market(_: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(market_bridge_module, "_fetch_auth_userinfo", unavailable_auth)
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_current_market_user",
        unavailable_market,
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] is True
    assert body["sources"]["auth"]["status"] == "unavailable"
    assert body["sources"]["market"]["status"] == "unavailable"
    assert token_file.exists()


@pytest.mark.asyncio
async def test_oauth_status_refreshes_stale_cached_market_user(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")

    calls: list[Any] = []

    class FreshMarketResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> dict[str, str]:
            return {"username": "fresh-user", "auth_user_id": "test-subject"}

    class FreshMarketClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FreshMarketClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> FreshMarketResponse:
            calls.append(kwargs["headers"]["Authorization"])
            return FreshMarketResponse()

    monkeypatch.setattr(
        load_httpx(),
        "AsyncClient",
        FreshMarketClient,
    )

    stale_verified_at = time.time() - 3600
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "stale-cache-access-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline_access",
                "refresh_generation": 0,
                "market_api_url": "https://market.test",
                "market_api_url_last_verified": "https://market.test",
                "market_user_verified_at": stale_verified_at,
                "user": {"username": "stale-user", "auth_user_id": "test-subject"},
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["authenticated"] is True
    assert body["user"]["username"] == "fresh-user"
    assert calls == ["Bearer stale-cache-access-token"]

    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["user"]["username"] == "fresh-user"
    assert saved["market_user_verified_at"] > stale_verified_at


@pytest.mark.asyncio
async def test_oauth_status_refreshes_a_market_rejected_token_before_expiry(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")

    probed_tokens: list[str] = []

    async def probe_market_user(access_token: Any) -> Any:
        probed_tokens.append(str(access_token))
        if access_token == "market-rejected-token":
            return market_bridge_module._MarketUserProbe(state="token_rejected")
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={"username": "recovered-user", "auth_user_id": "test-subject"},
        )

    async def refresh_oauth_token(token_data: dict[str, Any]) -> dict[str, Any]:
        return {
            **token_data,
            "access_token": "refreshed-market-token",
            "expires_at": time.time() + 3600,
            "refresh_generation": 1,
        }

    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)
    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", refresh_oauth_token)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "market-rejected-token",
                "refresh_token": "valid-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] is True
    assert body["market_state"] == "ready"
    assert body["user"]["username"] == "recovered-user"
    assert probed_tokens == ["market-rejected-token", "refreshed-market-token"]
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["access_token"] == "refreshed-market-token"
    assert saved["refresh_generation"] == 1


@pytest.mark.asyncio
async def test_concurrent_oauth_status_cas_conflict_keeps_session_authenticated(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")
    first_probe_started = asyncio.Event()
    release_first_probe = asyncio.Event()
    probe_calls = 0

    async def probe_market_user(access_token: Any) -> Any:
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls == 1:
            first_probe_started.set()
            await release_first_probe.wait()
            username = "stale-probe-user"
        else:
            username = "current-probe-user"
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={"username": username, "auth_user_id": "test-subject"},
        )

    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "concurrent-status-token",
                "refresh_token": "concurrent-status-refresh",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "state_revision": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    slower_status = asyncio.create_task(
        client.get("/market/oauth/status", headers=headers)
    )
    await asyncio.wait_for(first_probe_started.wait(), timeout=5)

    current_status = await client.get("/market/oauth/status", headers=headers)
    release_first_probe.set()
    stale_status = await asyncio.wait_for(slower_status, timeout=5)

    assert current_status.status_code == 200
    assert current_status.json()["authenticated"] is True
    assert current_status.json()["user"]["username"] == "current-probe-user"
    assert current_status.json()["market_state"] == "ready"
    assert current_status.json()["retryable"] is False
    assert stale_status.status_code == 200
    assert stale_status.json()["authenticated"] is True
    assert stale_status.json()["user"]["username"] == "current-probe-user"
    assert stale_status.json()["auth_state"] == "ready"
    assert stale_status.json()["market_state"] == "ready"
    assert stale_status.json()["retryable"] is False
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["state_revision"] == 1
    assert saved["user"]["username"] == "current-probe-user"
    assert saved["market_state"] == "ready"
    assert saved["access_token"] == "concurrent-status-token"


@pytest.mark.asyncio
async def test_status_revision_race_preserves_rotated_refresh_credentials(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    probed_tokens: list[str] = []
    revoked_tokens: list[str] = []

    async def probe_market_user(access_token: Any) -> Any:
        token = str(access_token)
        probed_tokens.append(token)
        if token == "old-race-access" and len(probed_tokens) == 1:
            return market_bridge_module._MarketUserProbe(state="token_rejected")
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={"username": f"user-for-{token}", "auth_user_id": "test-subject"},
        )

    async def refresh_oauth_token(token_data: dict[str, Any]) -> dict[str, Any]:
        refresh_started.set()
        await release_refresh.wait()
        return {
            **token_data,
            "access_token": "rotated-race-access",
            "refresh_token": "rotated-race-refresh",
            "expires_at": time.time() + 3600,
            "refresh_generation": 1,
        }

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        revoked_tokens.append(str(token_data.get("refresh_token") or ""))

    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)
    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", refresh_oauth_token)
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "old-race-access",
                "refresh_token": "old-race-refresh",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "state_revision": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    refreshing = asyncio.create_task(
        client.get("/market/oauth/status", headers=headers)
    )
    await asyncio.wait_for(refresh_started.wait(), timeout=5)

    concurrent = await asyncio.wait_for(
        client.get("/market/oauth/status", headers=headers), timeout=5
    )
    release_refresh.set()
    recovered = await asyncio.wait_for(refreshing, timeout=5)

    assert concurrent.status_code == 200
    assert concurrent.json()["authenticated"] is True
    assert concurrent.json()["user"]["username"] == "user-for-old-race-access"
    assert recovered.status_code == 200
    assert recovered.json()["authenticated"] is True
    assert recovered.json()["user"]["username"] == "user-for-rotated-race-access"
    assert revoked_tokens == []
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["access_token"] == "rotated-race-access"
    assert saved["refresh_token"] == "rotated-race-refresh"
    assert saved["refresh_generation"] == 1
    assert saved["state_revision"] == 3


@pytest.mark.asyncio
async def test_oauth_status_keeps_unexpired_token_when_refresh_transiently_fails(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")

    async def fail_refresh(token_data: dict[str, Any]) -> dict[str, Any]:
        raise market_bridge_module.HTTPException(
            status_code=502,
            detail="无法连接 Auth OAuth 服务",
        )

    async def fail_fetch_market_user(access_token: Any) -> dict[str, Any] | None:
        raise AssertionError("fresh cached status must not call Market /auth/me")

    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", fail_refresh)
    monkeypatch.setattr(market_bridge_module, "_fetch_market_user", fail_fetch_market_user)

    now = time.time()
    token_data = {
        "access_token": "soon-expiring-access-token",
        "refresh_token": "refresh-token",
        "expires_at": now + 30,
        "auth_url": "https://auth.test",
        "issuer": "https://auth.test/",
        "subject": "test-subject",
        "subject_pending": False,
        "client_id": "neko-desktop",
        "scope": "openid email profile offline",
        "refresh_generation": 0,
        "market_api_url": "https://market.test",
        "market_api_url_last_verified": "https://market.test",
        "market_user_verified_at": now,
        "user": {"username": "cached-user", "auth_user_id": "test-subject"},
    }
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(json.dumps(token_data), encoding="utf-8")

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["authenticated"] is True
    assert body["user"]["username"] == "cached-user"
    assert json.loads(token_file.read_text(encoding="utf-8")) == token_data


@pytest.mark.asyncio
async def test_oauth_status_deletes_token_when_refresh_is_rejected(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")

    async def reject_refresh(token_data: dict[str, Any]) -> dict[str, Any]:
        raise market_bridge_module.HTTPException(
            status_code=401,
            detail="Auth refresh token 已失效",
        )

    monkeypatch.setattr(market_bridge_module, "_refresh_oauth_token", reject_refresh)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "soon-expiring-access-token",
                "refresh_token": "revoked-refresh-token",
                "expires_at": time.time() + 30,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "test-subject",
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "market_api_url": "https://market.test",
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    assert resp.json()["authenticated"] is False
    assert not token_file.exists()


@pytest.mark.asyncio
async def test_oauth_status_keeps_auth_login_for_invalid_market_response(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_WEB_URL", "https://market.test")
    captured_logs: list[str] = []

    class SubjectlessResponse:
        status_code = 200
        headers = {"x-request-id": "req-invalid-market"}

        def json(self) -> dict[str, str]:
            return {"username": "missing-subject"}

    class SubjectlessClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "SubjectlessClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> SubjectlessResponse:
            return SubjectlessResponse()

    class CapturingLogger:
        def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
            captured_logs.append(message.format(*args))

    monkeypatch.setattr(
        load_httpx(),
        "AsyncClient",
        SubjectlessClient,
    )
    monkeypatch.setattr(market_bridge_module, "logger", CapturingLogger())

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    original_token_data = {
        "access_token": "subjectless-access-token",
        "expires_at": time.time() + 3600,
        "auth_url": "https://auth.test",
        "issuer": "https://auth.test/",
        "subject": "test-subject",
        "subject_pending": False,
        "client_id": "neko-desktop",
        "scope": "openid email profile offline",
        "refresh_generation": 0,
        "market_api_url": "https://market.test",
    }
    token_file.write_text(json.dumps(original_token_data), encoding="utf-8")

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    assert resp.json()["authenticated"] is True
    assert resp.json()["market_state"] == "invalid_response"
    assert resp.json()["retryable"] is False
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["access_token"] == original_token_data["access_token"]
    assert saved["market_state"] == "invalid_response"
    assert len(captured_logs) == 1
    assert "category=invalid_response" in captured_logs[0]
    assert "status=200" in captured_logs[0]
    assert "request_id=req-invalid-market" in captured_logs[0]
    assert "elapsed_ms=" in captured_logs[0]
    assert "origin=https://market.test" in captured_logs[0]


@pytest.mark.asyncio
async def test_oauth_status_resolves_a_pending_auth_subject(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    class AuthUserResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> dict[str, str]:
            return {"sub": "resolved-auth-subject"}

    class MarketUnavailableResponse:
        status_code = 503
        headers = {"x-request-id": "req-resolve-subject"}

    class BoundaryClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "BoundaryClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> Any:
            if url == "https://auth.test/userinfo":
                return AuthUserResponse()
            return MarketUnavailableResponse()

    monkeypatch.setattr(load_httpx(), "AsyncClient", BoundaryClient)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "pending-subject-token",
                "refresh_token": "pending-subject-refresh",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": None,
                "subject_pending": True,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "user": {
                    "auth_user_id": "resolved-auth-subject",
                    "username": "cached-user",
                },
                "market_api_url_last_verified": "https://market.test",
                "market_user_verified_at": time.time(),
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["auth_state"] == "ready"
    assert response.json()["market_state"] == "ready"
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["subject"] == "resolved-auth-subject"
    assert saved["subject_pending"] is False


@pytest.mark.asyncio
async def test_oauth_status_keeps_auth_after_concurrent_subject_resolution(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    first_userinfo_started = asyncio.Event()
    release_first_userinfo = asyncio.Event()
    userinfo_calls = 0

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, str]:
        nonlocal userinfo_calls
        userinfo_calls += 1
        if userinfo_calls == 1:
            first_userinfo_started.set()
            await release_first_userinfo.wait()
            return {}
        return {"sub": "resolved-concurrent-subject"}

    async def probe_market_user(access_token: Any) -> Any:
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={
                "auth_user_id": "resolved-concurrent-subject",
                "username": "concurrent-user",
            },
        )

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "concurrent-pending-token",
                "refresh_token": "concurrent-pending-refresh",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": None,
                "subject_pending": True,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    slower_status = asyncio.create_task(
        client.get("/market/oauth/status", headers=headers)
    )
    await asyncio.wait_for(first_userinfo_started.wait(), timeout=5)

    resolved_status = await client.get("/market/oauth/status", headers=headers)
    release_first_userinfo.set()
    stale_status = await asyncio.wait_for(slower_status, timeout=5)

    assert resolved_status.status_code == 200
    assert resolved_status.json()["authenticated"] is True
    assert stale_status.status_code == 200
    assert stale_status.json()["authenticated"] is True
    assert stale_status.json()["auth_state"] == "ready"
    assert stale_status.json()["market_state"] == "ready"
    assert stale_status.json()["user"]["username"] == "concurrent-user"
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["subject"] == "resolved-concurrent-subject"
    assert saved["subject_pending"] is False
    assert saved["state_revision"] == 2


@pytest.mark.asyncio
async def test_oauth_status_reverifies_a_legacy_subject_without_marker(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    userinfo_tokens: list[Any] = []

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, str]:
        userinfo_tokens.append(access_token)
        return {"sub": "canonical-auth-subject"}

    async def probe_market_user(access_token: Any) -> Any:
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={
                "auth_user_id": "canonical-auth-subject",
                "username": "legacy-user",
            },
        )

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "legacy-access-token",
                "refresh_token": "legacy-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "legacy-market-derived-id",
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert userinfo_tokens == ["legacy-access-token"]
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["subject"] == "canonical-auth-subject"
    assert saved["subject_pending"] is False


@pytest.mark.asyncio
async def test_oauth_account_summary_rejects_an_unverified_legacy_subject(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    async def unexpected_remote_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("legacy subject must be verified through status first")

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        unexpected_remote_call,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_current_market_user",
        unexpected_remote_call,
    )

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "legacy-summary-access-token",
                "refresh_token": "legacy-summary-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "legacy-market-derived-id",
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/account-summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is False


@pytest.mark.asyncio
async def test_oauth_status_refreshes_a_rejected_pending_access_token(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "rejected-pending-token",
                "refresh_token": "valid-pending-refresh",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": None,
                "subject_pending": True,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    userinfo_tokens: list[Any] = []

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, str]:
        userinfo_tokens.append(access_token)
        if access_token == "rejected-pending-token":
            raise market_bridge_module._OAuthAccessTokenRejected
        assert access_token == "refreshed-pending-token"
        return {"sub": "resolved-pending-subject"}

    async def refresh_oauth_token(token_data: dict[str, Any]) -> dict[str, Any]:
        refreshed = dict(token_data)
        refreshed.update(
            {
                "access_token": "refreshed-pending-token",
                "expires_at": time.time() + 3600,
                "refresh_generation": 1,
            }
        )
        return refreshed

    async def probe_market_user(access_token: Any) -> Any:
        assert access_token == "refreshed-pending-token"
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={
                "auth_user_id": "resolved-pending-subject",
                "username": "pending-user",
            },
        )

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_refresh_oauth_token",
        refresh_oauth_token,
    )
    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.get(
        "/market/oauth/status",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["auth_state"] == "ready"
    assert response.json()["market_state"] == "ready"
    assert userinfo_tokens == [
        "rejected-pending-token",
        "refreshed-pending-token",
    ]
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["access_token"] == "refreshed-pending-token"
    assert saved["subject"] == "resolved-pending-subject"
    assert saved["subject_pending"] is False


@pytest.mark.parametrize(
    ("accept_language", "expected"),
    [
        ("en-GB,zh-TW;q=0.1", "en"),
        ("fr-FR,ja-JP;q=0.9,zh-CN;q=0.8", "ja"),
        # Traditional subtags get the Traditional page. Selecting on the primary
        # subtag alone (`zh`) served every Chinese reader Simplified.
        ("zh-TW;q=0.7,ja;q=0.7", "zh-TW"),
        ("zh-TW", "zh-TW"),
        ("zh-Hant-TW", "zh-TW"),
        ("zh-HK,zh;q=0.9", "zh-TW"),
        ("zh-MO", "zh-TW"),
        ("zh-TW,zh;q=0.9,en;q=0.8", "zh-TW"),
        # Simplified stays Simplified — including Singapore, which uses it.
        ("zh", "zh-CN"),
        ("zh-CN", "zh-CN"),
        ("zh-Hans-CN", "zh-CN"),
        ("zh-SG", "zh-CN"),
        ("fr-FR,*;q=0.5,ja;q=0.4", "en"),
        ("zh;q=0,ja;q=invalid", "en"),
    ],
)
def test_oauth_callback_locale_prefers_supported_weighted_language(
    accept_language: str,
    expected: str,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    assert (
        market_bridge_module._preferred_oauth_callback_locale(accept_language)
        == expected
    )


def test_oauth_callback_copy_covers_every_locale_the_resolver_can_return() -> None:
    """The handler subscripts the copy table directly, so a locale the resolver
    can return but the table lacks is a 500 on the OAuth callback, not a
    fallback. Derived from ``supported`` rather than an enumerated list so a
    locale added to the resolver later cannot slip past this guard.
    """
    from plugin.server.routes import market_bridge as market_bridge_module

    reachable = {"zh-TW"}  # only produced by the Traditional-subtag branch
    for tag in ("zh", "ja", "en", "fr"):
        reachable.add(market_bridge_module._preferred_oauth_callback_locale(tag))

    missing = reachable - set(market_bridge_module._OAUTH_CALLBACK_COPY)
    assert not missing, f"copy table 缺 {sorted(missing)}，OAuth 回调页会 KeyError 成 500"

    fields = {"title", "heading", "body", "close"}
    for locale, copy in market_bridge_module._OAUTH_CALLBACK_COPY.items():
        assert set(copy) == fields, locale
        assert all(str(v).strip() for v in copy.values()), locale

    zh_cn = market_bridge_module._OAUTH_CALLBACK_COPY["zh-CN"]
    zh_tw = market_bridge_module._OAUTH_CALLBACK_COPY["zh-TW"]
    assert zh_cn != zh_tw, "zh-TW 是 zh-CN 的拷贝，等于没做"
    blob = "".join(zh_tw.values())
    # Simplified-only forms of characters the zh-CN copy actually uses. `回` /
    # `返` / `插` are deliberately absent — identical in both orthographies, so
    # they would flag a correct Traditional string.
    leaked = sorted({ch for ch in "浏览页关闭户确认账这个请状态" if ch in blob})
    assert not leaked, f"zh-TW 文案里混进了简体字：{leaked}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "expected_state", "retryable", "message"),
    [
        (503, "unavailable", True, "auth_login_complete:unavailable"),
        (408, "unavailable", True, "auth_login_complete:unavailable"),
        (409, "identity_conflict", False, "auth_login_complete:identity_conflict"),
        (404, "invalid_response", False, "auth_login_complete:invalid_response"),
    ],
)
async def test_oauth_complete_keeps_auth_login_when_market_is_not_ready(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected_state: str,
    retryable: bool,
    message: str,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    async def exchange_oauth_code(
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        return {
            "access_token": "complete-access-token",
            "refresh_token": "complete-refresh-token",
            "token_type": "bearer",
            "scope": "openid email profile offline",
            "expires_in": 3600,
        }

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, Any] | None:
        return {
            "sub": "auth-user-1",
            "preferred_username": "authenticated-user",
        }

    class MarketResponse:
        headers = {"x-request-id": "req-market-state"}

        def __init__(self) -> None:
            self.status_code = status_code

    class MarketClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "MarketClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> MarketResponse:
            return MarketResponse()

    monkeypatch.setattr(market_bridge_module, "_exchange_oauth_code", exchange_oauth_code)
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(load_httpx(), "AsyncClient", MarketClient)

    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    callback_file: Path = bridge_e2e_env["oauth_callback_file"]
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "state-1",
                "code_verifier": "verifier-1",
                "redirect_uri": "http://127.0.0.1:48916/market/oauth/callback",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    callback_file.write_text(
        json.dumps({"state": "state-1", "code": "code-1"}),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.post(
        "/market/oauth/complete",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "completed": True,
        "authenticated": True,
        "auth_state": "ready",
        "market_state": expected_state,
        "retryable": retryable,
        "user": None,
        "message": message,
    }
    assert not pending_file.exists()
    assert not callback_file.exists()
    assert token_file.exists()
    stored = json.loads(token_file.read_text(encoding="utf-8"))
    assert stored["access_token"] == "complete-access-token"
    assert stored["subject"] == "auth-user-1"
    assert stored["market_state"] == expected_state


@pytest.mark.asyncio
async def test_oauth_complete_keeps_token_when_auth_userinfo_is_unavailable(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    seen_urls: list[str] = []

    async def exchange_oauth_code(
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        return {
            "access_token": "userinfo-pending-access-token",
            "refresh_token": "userinfo-pending-refresh-token",
            "token_type": "bearer",
            "scope": "openid email profile offline",
            "expires_in": 3600,
        }

    class MarketUnavailableResponse:
        status_code = 503
        headers = {"x-request-id": "req-market-unavailable"}

    class BoundaryClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "BoundaryClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, *args: Any, **kwargs: Any) -> Any:
            seen_urls.append(url)
            if url == "https://auth.test/userinfo":
                raise httpx.ConnectError("Auth userinfo temporarily unavailable")
            return MarketUnavailableResponse()

    monkeypatch.setattr(market_bridge_module, "_exchange_oauth_code", exchange_oauth_code)
    monkeypatch.setattr(load_httpx(), "AsyncClient", BoundaryClient)

    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    callback_file: Path = bridge_e2e_env["oauth_callback_file"]
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "state-userinfo-pending",
                "code_verifier": "verifier-userinfo-pending",
                "redirect_uri": "http://127.0.0.1:48916/market/oauth/callback",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    callback_file.write_text(
        json.dumps(
            {"state": "state-userinfo-pending", "code": "code-userinfo-pending"}
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    response = await client.post(
        "/market/oauth/complete",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["authenticated"] is False
    assert response.json()["auth_state"] == "pending"
    assert response.json()["market_state"] is None
    assert response.json()["retryable"] is True
    assert response.json()["message"] == "auth_login_pending"
    assert seen_urls == ["https://auth.test/userinfo"]
    assert token_file.exists()
    stored = json.loads(token_file.read_text(encoding="utf-8"))
    assert stored["access_token"] == "userinfo-pending-access-token"
    assert stored["subject"] is None
    assert stored["subject_pending"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("accept_language", "expected_heading"),
    [
        ("zh-CN,zh;q=0.9", "浏览器授权已返回"),
        ("en-US,en;q=0.9", "Browser authorization returned"),
        ("ja-JP,ja;q=0.9", "ブラウザー認証が戻りました"),
    ],
)
async def test_oauth_callback_only_claims_browser_authorization_returned(
    bridge_e2e_env: dict[str, Any],
    accept_language: str,
    expected_heading: str,
) -> None:
    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "state-callback-copy",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    response = await client.get(
        "/market/oauth/callback",
        params={"code": "code-callback-copy", "state": "state-callback-copy"},
        headers={"Accept-Language": accept_language},
    )

    assert response.status_code == 200
    assert expected_heading in response.text
    assert "Market 授权已完成" not in response.text


@pytest.mark.asyncio
async def test_oauth_complete_keeps_pending_identity_when_auth_subject_is_missing(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")

    async def exchange_oauth_code(
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        return {
            "access_token": "complete-access-token",
            "refresh_token": "complete-refresh-token",
            "token_type": "bearer",
            "scope": "openid email profile offline",
            "expires_in": 3600,
        }

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, Any] | None:
        return {"id": "ordinary-id-is-not-oidc-sub", "username": "missing-subject"}

    class MarketUnavailableResponse:
        status_code = 503
        headers = {"x-request-id": "req-subject-pending"}

    class MarketUnavailableClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "MarketUnavailableClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, *args: Any, **kwargs: Any) -> MarketUnavailableResponse:
            return MarketUnavailableResponse()

    monkeypatch.setattr(market_bridge_module, "_exchange_oauth_code", exchange_oauth_code)
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(
        load_httpx(),
        "AsyncClient",
        MarketUnavailableClient,
    )

    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    callback_file: Path = bridge_e2e_env["oauth_callback_file"]
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "state-1",
                "code_verifier": "verifier-1",
                "redirect_uri": "http://127.0.0.1:48916/market/oauth/callback",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    callback_file.write_text(
        json.dumps({"state": "state-1", "code": "code-1"}),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    resp = await client.post(
        "/market/oauth/complete",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    assert resp.json()["authenticated"] is False
    assert resp.json()["auth_state"] == "pending"
    assert resp.json()["market_state"] is None
    assert resp.json()["retryable"] is True
    assert resp.json()["message"] == "auth_login_pending"
    assert not pending_file.exists()
    assert not callback_file.exists()
    stored = json.loads(token_file.read_text(encoding="utf-8"))
    assert stored["subject"] is None
    assert stored["subject_pending"] is True


@pytest.mark.asyncio
async def test_oauth_logout_cancels_an_in_flight_completion(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    exchange_started = asyncio.Event()
    release_exchange = asyncio.Event()
    revoked_tokens: list[dict[str, Any]] = []

    async def exchange_oauth_code(
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        exchange_started.set()
        await release_exchange.wait()
        return {
            "access_token": "late-access-token",
            "refresh_token": "late-refresh-token",
            "token_type": "bearer",
            "scope": "openid email profile offline",
            "expires_in": 3600,
        }

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, Any]:
        raise AssertionError("cancelled completion must not continue to userinfo")

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        revoked_tokens.append(token_data)

    monkeypatch.setattr(market_bridge_module, "_exchange_oauth_code", exchange_oauth_code)
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )

    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    callback_file: Path = bridge_e2e_env["oauth_callback_file"]
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "state-cancel-race",
                "code_verifier": "verifier-cancel-race",
                "redirect_uri": "http://127.0.0.1:48916/market/oauth/callback",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    callback_file.write_text(
        json.dumps(
            {"state": "state-cancel-race", "code": "code-cancel-race"}
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    completing = asyncio.create_task(
        client.post("/market/oauth/complete", headers=headers)
    )
    await exchange_started.wait()

    logout = await client.post("/market/oauth/logout", headers=headers)
    release_exchange.set()
    completed = await completing

    assert logout.status_code == 200
    assert completed.status_code == 409
    assert completed.json()["detail"] == "oauth_session_cancelled"
    assert not pending_file.exists()
    assert not callback_file.exists()
    assert not token_file.exists()
    assert len(revoked_tokens) == 1
    assert revoked_tokens[0]["access_token"] == "late-access-token"


@pytest.mark.asyncio
async def test_old_completion_rejection_does_not_clear_a_new_oauth_session(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    userinfo_started = asyncio.Event()
    release_userinfo = asyncio.Event()
    revoked_tokens: list[dict[str, Any]] = []

    async def exchange_oauth_code(
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        return {
            "access_token": "old-session-access-token",
            "refresh_token": "old-session-refresh-token",
            "token_type": "bearer",
            "scope": "openid email profile offline",
            "expires_in": 3600,
        }

    async def reject_auth_userinfo(access_token: Any) -> dict[str, Any]:
        userinfo_started.set()
        await release_userinfo.wait()
        raise market_bridge_module._OAuthAccessTokenRejected

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        revoked_tokens.append(token_data)

    monkeypatch.setattr(market_bridge_module, "_exchange_oauth_code", exchange_oauth_code)
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        reject_auth_userinfo,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )

    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    callback_file: Path = bridge_e2e_env["oauth_callback_file"]
    token_file: Path = bridge_e2e_env["oauth_token_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "old-session-state",
                "code_verifier": "old-session-verifier",
                "redirect_uri": "http://127.0.0.1:48916/market/oauth/callback",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    callback_file.write_text(
        json.dumps(
            {"state": "old-session-state", "code": "old-session-code"}
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    completing = asyncio.create_task(
        client.post("/market/oauth/complete", headers=headers)
    )
    await userinfo_started.wait()

    restarted = await client.post("/market/oauth/start", headers=headers)
    new_state = restarted.json()["state"]
    release_userinfo.set()
    completed = await completing

    assert restarted.status_code == 200
    assert completed.status_code == 409
    assert completed.json()["detail"] == "oauth_session_cancelled"
    saved_pending = json.loads(pending_file.read_text(encoding="utf-8"))
    assert saved_pending["state"] == new_state
    assert not callback_file.exists()
    assert not token_file.exists()
    assert len(revoked_tokens) == 1
    assert revoked_tokens[0]["access_token"] == "old-session-access-token"


@pytest.mark.asyncio
async def test_rejection_revoke_does_not_clear_a_session_started_during_revoke(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    revoke_started = asyncio.Event()
    release_revoke = asyncio.Event()

    async def exchange_oauth_code(
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        return {
            "access_token": "rejected-session-access-token",
            "refresh_token": "rejected-session-refresh-token",
            "token_type": "bearer",
            "scope": "openid email profile offline",
            "expires_in": 3600,
        }

    async def reject_auth_userinfo(access_token: Any) -> dict[str, Any]:
        raise market_bridge_module._OAuthAccessTokenRejected

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        revoke_started.set()
        await release_revoke.wait()

    monkeypatch.setattr(market_bridge_module, "_exchange_oauth_code", exchange_oauth_code)
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        reject_auth_userinfo,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )

    pending_file: Path = bridge_e2e_env["oauth_pending_file"]
    callback_file: Path = bridge_e2e_env["oauth_callback_file"]
    pending_file.write_text(
        json.dumps(
            {
                "state": "rejected-session-state",
                "code_verifier": "rejected-session-verifier",
                "redirect_uri": "http://127.0.0.1:48916/market/oauth/callback",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    callback_file.write_text(
        json.dumps(
            {"state": "rejected-session-state", "code": "rejected-session-code"}
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    completing = asyncio.create_task(
        client.post("/market/oauth/complete", headers=headers)
    )
    await revoke_started.wait()

    restarted = await client.post("/market/oauth/start", headers=headers)
    new_state = restarted.json()["state"]
    release_revoke.set()
    completed = await completing

    assert restarted.status_code == 200
    assert completed.status_code == 401
    assert completed.json()["detail"] == "auth_token_rejected"
    saved_pending = json.loads(pending_file.read_text(encoding="utf-8"))
    assert saved_pending["state"] == new_state
    assert not callback_file.exists()


@pytest.mark.asyncio
async def test_oauth_logout_prevents_in_flight_status_from_restoring_token(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    userinfo_started = asyncio.Event()
    release_userinfo = asyncio.Event()

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, Any]:
        userinfo_started.set()
        await release_userinfo.wait()
        return {"sub": "late-status-subject"}

    async def fail_market_probe(access_token: Any) -> Any:
        raise AssertionError("cancelled status must not continue to Market")

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(market_bridge_module, "_probe_market_user", fail_market_probe)
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "status-race-access-token",
                "refresh_token": "status-race-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": None,
                "subject_pending": True,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    checking = asyncio.create_task(client.get("/market/oauth/status", headers=headers))
    await userinfo_started.wait()

    logout = await client.post("/market/oauth/logout", headers=headers)
    release_userinfo.set()
    status = await checking

    assert logout.status_code == 200
    assert status.status_code == 200
    assert status.json()["authenticated"] is False
    assert not token_file.exists()


@pytest.mark.asyncio
async def test_oauth_logout_prevents_in_flight_summary_cache_restore(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    auth_started = asyncio.Event()
    release_auth = asyncio.Event()

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, Any]:
        auth_started.set()
        await release_auth.wait()
        return {"sub": "summary-race-subject", "preferred_username": "late-user"}

    async def fetch_market_user(token_data: dict[str, Any]) -> dict[str, Any]:
        return {"auth_user_id": "summary-race-subject", "username": "late-user"}

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_current_market_user",
        fetch_market_user,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "summary-race-access-token",
                "refresh_token": "summary-race-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "summary-race-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    loading = asyncio.create_task(
        client.get("/market/oauth/account-summary", headers=headers)
    )
    await auth_started.wait()

    logout = await client.post("/market/oauth/logout", headers=headers)
    release_auth.set()
    summary = await loading

    assert logout.status_code == 200
    assert summary.status_code == 200
    assert summary.json()["authenticated"] is False
    assert market_bridge_module._ACCOUNT_SUMMARY_CACHE is None
    assert not token_file.exists()


@pytest.mark.asyncio
async def test_oauth_status_revision_does_not_make_in_flight_summary_log_out(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    summary_started = asyncio.Event()
    release_summary = asyncio.Event()

    async def fetch_auth_userinfo(access_token: Any) -> dict[str, Any]:
        return {"sub": "summary-status-subject", "preferred_username": "status-user"}

    async def fetch_current_market_user(
        token_data: dict[str, Any],
    ) -> dict[str, Any]:
        summary_started.set()
        await release_summary.wait()
        return {"auth_user_id": "summary-status-subject", "username": "status-user"}

    async def probe_market_user(access_token: Any) -> Any:
        return market_bridge_module._MarketUserProbe(
            state="ready",
            user={"auth_user_id": "summary-status-subject", "username": "status-user"},
        )

    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_auth_userinfo",
        fetch_auth_userinfo,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_fetch_current_market_user",
        fetch_current_market_user,
    )
    monkeypatch.setattr(market_bridge_module, "_probe_market_user", probe_market_user)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "summary-status-access-token",
                "refresh_token": "summary-status-refresh-token",
                "expires_at": time.time() + 3600,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "summary-status-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
                "state_revision": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    loading = asyncio.create_task(
        client.get("/market/oauth/account-summary", headers=headers)
    )
    await asyncio.wait_for(summary_started.wait(), timeout=5)

    status = await client.get("/market/oauth/status", headers=headers)
    release_summary.set()
    summary = await asyncio.wait_for(loading, timeout=5)

    assert status.status_code == 200
    assert status.json()["authenticated"] is True
    assert summary.status_code == 200
    body = summary.json()
    assert body["authenticated"] is True
    assert body["sources"]["auth"]["status"] == "unavailable"
    assert body["sources"]["market"]["status"] == "unavailable"
    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["state_revision"] == 1


@pytest.mark.asyncio
async def test_oauth_logout_prevents_in_flight_refresh_from_restoring_token(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.routes import market_bridge as market_bridge_module

    monkeypatch.setattr(market_bridge_module, "NEKO_AUTH_URL", "https://auth.test")
    monkeypatch.setattr(market_bridge_module, "MARKET_API_URL", "https://market.test")
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    revoked_access_tokens: list[str] = []

    async def refresh_oauth_token(token_data: dict[str, Any]) -> dict[str, Any]:
        refresh_started.set()
        await release_refresh.wait()
        return {
            **token_data,
            "access_token": "late-refreshed-access-token",
            "refresh_token": "late-refreshed-refresh-token",
            "expires_at": time.time() + 3600,
            "refresh_generation": 1,
        }

    async def revoke_oauth_token(token_data: dict[str, Any]) -> None:
        revoked_access_tokens.append(str(token_data.get("access_token") or ""))

    async def fail_market_probe(access_token: Any) -> Any:
        raise AssertionError("cancelled refresh must not continue to Market")

    monkeypatch.setattr(
        market_bridge_module,
        "_refresh_oauth_token",
        refresh_oauth_token,
    )
    monkeypatch.setattr(
        market_bridge_module,
        "_revoke_oauth_token_best_effort",
        revoke_oauth_token,
    )
    monkeypatch.setattr(market_bridge_module, "_probe_market_user", fail_market_probe)

    token_file: Path = bridge_e2e_env["oauth_token_file"]
    token_file.write_text(
        json.dumps(
            {
                "access_token": "refresh-race-access-token",
                "refresh_token": "refresh-race-refresh-token",
                "expires_at": time.time() - 1,
                "auth_url": "https://auth.test",
                "issuer": "https://auth.test/",
                "subject": "refresh-race-subject",
                "subject_pending": False,
                "client_id": "neko-desktop",
                "scope": "openid email profile offline",
                "refresh_generation": 0,
            }
        ),
        encoding="utf-8",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    headers = {"Authorization": f"Bearer {token}"}
    checking = asyncio.create_task(client.get("/market/oauth/status", headers=headers))
    await refresh_started.wait()

    logout = await client.post("/market/oauth/logout", headers=headers)
    release_refresh.set()
    status = await checking

    assert logout.status_code == 200
    assert status.status_code == 200
    assert status.json()["authenticated"] is False
    assert not token_file.exists()
    assert "refresh-race-access-token" in revoked_access_tokens
    assert "late-refreshed-access-token" in revoked_access_tokens


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch_stage", ["catalog", "download"])
async def test_install_rejects_sha256_mismatch(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    mismatch_stage: str,
) -> None:
    """Reject both unlisted hashes and altered downloads without installation."""
    from plugin.server.routes import market_bridge as market_bridge_module

    plugin_id = "e2e_bad_hash"
    version = "0.0.1"
    zip_bytes, _ = _build_neko_plugin_zip(plugin_id=plugin_id, version=version)
    published_bytes, _ = _build_neko_plugin_zip(
        plugin_id=plugin_id, version=version, include_profile=True,
    )
    expected_sha = hashlib.sha256(published_bytes).hexdigest()
    assert expected_sha != hashlib.sha256(zip_bytes).hexdigest()

    downloaded_paths: list[Path] = []
    original_download = market_bridge_module._download_package_once

    async def record_download(*args: Any, **kwargs: Any) -> Path:
        path = await original_download(*args, **kwargs)
        downloaded_paths.append(path)
        return path

    monkeypatch.setattr(market_bridge_module, "_download_package_once", record_download)

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    lock_path: Path = bridge_e2e_env["lock_path"]
    user_root: Path = bridge_e2e_env["user_root"]

    with _serve_bytes(
        filename=f"{plugin_id}-{version}.neko-plugin", content=zip_bytes,
        catalog_sha256=expected_sha if mismatch_stage == "download" else None,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha,
                "plugin_id": plugin_id,
                "version": version,
                "channel": "stable",
                "mode": "install",
            },
        )
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)
        assert final_status is not None
        assert final_status["status"] == "failed", final_status
        expected_code = (
            "package_hash_mismatch" if mismatch_stage == "download" else "market_release_mismatch"
        )
        assert final_status["error_code"] == expected_code, final_status
        assert len(downloaded_paths) == (1 if mismatch_stage == "download" else 0)
        assert all(not path.exists() for path in downloaded_paths)
        message_blob = (final_status.get("error") or "") + \
                       (final_status.get("message") or "")
        assert "SHA256" in message_blob, message_blob

    # Critically: lock file must NOT contain the failed plugin.
    if lock_path.exists():
        doc = json.loads(lock_path.read_bytes())
        plugin_ids_in_lock = {
            e["plugin_id"] for e in doc.get("entries", [])
            if not e.get("removed", False)
        }
        assert plugin_id not in plugin_ids_in_lock, \
            f"failed install leaked into lock: {plugin_ids_in_lock}"
    # And the unpacked dir must have been cleaned up.
    assert not (user_root / plugin_id).exists(), \
        "failed install left unpacked directory"


@pytest.mark.asyncio
@pytest.mark.parametrize("package_sha256", [None, "", "0" * 64, "not-a-sha256"])
async def test_install_requires_valid_sha256_before_creating_task(
    bridge_e2e_env: dict[str, Any],
    package_sha256: str | None,
) -> None:
    """Market installs require a real package hash before any download starts."""

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    body: dict[str, Any] = {
        "package_url": "https://example.invalid/plugin.neko-plugin",
        "plugin_id": "missing_hash_plugin",
        "version": "0.0.1",
        "channel": "stable",
        "mode": "install",
    }
    if package_sha256 is not None:
        body["package_sha256"] = package_sha256

    resp = await client.post(f"/market/install?token={token}", json=body)

    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_install_identity_match_no_warning(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """When ``expected_plugin_toml_id`` matches the unpacked id, install
    completes without an identity-mismatch warning (Option C happy path).
    """

    plugin_id = "e2e_identity_ok"
    version = "1.0.0"
    zip_bytes, payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version=version,
    )
    expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]

    with _serve_bytes(
        filename=f"{plugin_id}-{version}.neko-plugin", content=zip_bytes,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": payload_hash,
                "plugin_id": plugin_id,
                "version": version,
                "channel": "stable",
                "mode": "install",
                # Market slug == unpacked plugin.toml id → match
                "expected_plugin_toml_id": plugin_id,
            },
        )
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None
    assert final_status["status"] == "completed", final_status
    assert final_status["result"]["operation"] == "install"
    assert final_status["result"]["rollback_status"] == "not_needed"
    # Match path: no identity warning surfaced. Other warnings (e.g.
    # legacy package_sha256 absence) are still permitted, but ours
    # specifically must not appear.
    warning_blob = final_status.get("install_source_warning") or ""
    assert "plugin identity mismatch" not in warning_blob


@pytest.mark.asyncio
async def test_install_identity_mismatch_warns_but_succeeds(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """When Market's slug disagrees with the unpacked plugin.toml id,
    install still proceeds (soft check) but surfaces an
    ``install_source_warning`` so the user can audit (Option C / R3.5
    intentional non-strictness).
    """

    actual_plugin_id = "e2e_real_plugin"
    declared_slug = "e2e_misnamed_slug"  # what Market thinks this plugin is
    version = "1.0.0"
    zip_bytes, payload_hash = _build_neko_plugin_zip(
        plugin_id=actual_plugin_id, version=version,
    )
    expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    lock_path: Path = bridge_e2e_env["lock_path"]

    with _serve_bytes(
        filename=f"{actual_plugin_id}-{version}.neko-plugin", content=zip_bytes,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": payload_hash,
                "plugin_id": actual_plugin_id,
                "version": version,
                "channel": "stable",
                "mode": "install",
                "expected_plugin_toml_id": declared_slug,  # mismatch
            },
        )
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None
    # Soft check: install succeeds despite the mismatch.
    assert final_status["status"] == "completed", final_status

    # The warning must surface in the task's install_source_warning so
    # the front-end can show it; we also accept it being attached to
    # the task message, but the canonical channel is the dedicated field.
    warning_blob = final_status.get("install_source_warning") or ""
    assert "plugin identity mismatch" in warning_blob, warning_blob
    assert declared_slug in warning_blob
    assert actual_plugin_id in warning_blob

    # The HostStateStore entry records the actual unpacked plugin id, not the
    # declared slug — Option C does not let Market falsify identity.
    host_state_path: Path = bridge_e2e_env["manager"].host_state_store.path
    assert host_state_path.exists(), "host state file not written"
    assert not lock_path.exists(), "legacy plugins.lock.json should not be written"
    from plugin.server.infrastructure.host_state_store import get_install_record_in_doc

    state_doc = json.loads(host_state_path.read_bytes())
    install_entry = get_install_record_in_doc(state_doc, actual_plugin_id)
    assert isinstance(install_entry, dict), state_doc["installs"]
    assert get_install_record_in_doc(state_doc, declared_slug) is None
    assert declared_slug not in state_doc["plugins"]
    assert install_entry["channel"] == "market"
    # ``expected_plugin_toml_id`` is informational and must NOT be persisted
    # into source_detail (would muddy the v2 schema).
    assert "expected_plugin_toml_id" not in install_entry["source_detail"]
    # Directory exists in .g/<8hex>/<actual_plugin_id>, not the declared slug.
    active_dir = _active_plugin_dir(bridge_e2e_env, actual_plugin_id)
    _assert_generation_dir(user_root, active_dir, actual_plugin_id)
    assert active_dir.is_dir()
    assert _code_catalog(bridge_e2e_env).resolve_active_dir(
        declared_slug, include_projects=False,
    ) is None
    assert not (user_root / declared_slug).exists()


@pytest.mark.asyncio
async def test_install_conflict_fails_without_renaming_executable_directory(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """Legacy rename requests are accepted but still fail on directory conflict."""

    plugin_id = "e2e_rename_identity"
    version = "1.0.0"
    zip_bytes, payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version=version,
    )
    expected_sha256 = hashlib.sha256(zip_bytes).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    lock_path: Path = bridge_e2e_env["lock_path"]

    existing = user_root / plugin_id
    existing.mkdir(parents=True)
    original_plugin_toml = f'[plugin]\nid = "{plugin_id}"\nversion = "0.9.0"\n'
    (existing / "plugin.toml").write_text(original_plugin_toml, encoding="utf-8")

    with _serve_bytes(
        filename=f"{plugin_id}-{version}.neko-plugin", content=zip_bytes,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": expected_sha256,
                "payload_hash": payload_hash,
                "plugin_id": plugin_id,
                "version": version,
                "channel": "stable",
                "mode": "install",
                "expected_plugin_toml_id": plugin_id,
                "on_conflict": "rename",
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        task: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            assert poll.status_code == 200, poll.text
            task = poll.json()
            if task["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("legacy rename install task did not finish")
        assert task is not None
        assert task["status"] == "failed"

    assert not (user_root / f"{plugin_id}_1").exists()
    assert existing.is_dir()
    assert (existing / "plugin.toml").read_text(encoding="utf-8") == original_plugin_toml

    active_entries = []
    if lock_path.exists():
        doc = json.loads(lock_path.read_bytes())
        active_entries = [
            e for e in doc["entries"]
            if e["plugin_id"] == plugin_id and not e.get("removed", False)
        ]
    assert active_entries == []


@pytest.mark.asyncio
async def test_upgrade_happy_path_replaces_lock_entry(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """End-to-end upgrade: install v1.0 → upgrade to v2.0.

    Validates the full upgrade chain:
      1. install v1.0 first (seed the lock entry);
      2. POST /market/install mode=upgrade → bridge ``_do_upgrade``;
      3. lifecycle stop / start are best-effort no-ops here (plugin
         was never loaded into the host registry, so the bridge's
         ``_safely_is_running`` returns False and skips both);
      4. backup rename → unpack new bytes → record_market_upgrade;
      5. lock entry now reflects v2.0 with previous_version=v1.0
         and ``installed_at`` preserved from the v1.0 install.
    """

    plugin_id = "e2e_upgrade_target"
    v1_zip, v1_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="1.0.0",
    )
    v2_zip, v2_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="2.0.0",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]

    async def _install(zip_bytes: bytes, payload_hash: str, version: str, mode: str) -> dict[str, Any]:
        sha = hashlib.sha256(zip_bytes).hexdigest()
        with _serve_bytes(
            filename=f"{plugin_id}-{version}.neko-plugin", content=zip_bytes,
        ) as package_url:
            resp = await client.post(
                f"/market/install?token={token}",
                json={
                    "package_url": package_url,
                    "package_sha256": sha,
                    "payload_hash": payload_hash,
                    "plugin_id": plugin_id,
                    "version": version,
                    "channel": "stable",
                    "mode": mode,
                    "on_conflict": "fail",
                },
            )
            assert resp.status_code == 200, resp.text
            task_id = resp.json()["task_id"]

            deadline = time.monotonic() + 30
            final_status: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                poll = await client.get(f"/market/tasks/{task_id}?token={token}")
                body = poll.json()
                if body["status"] in ("completed", "failed"):
                    final_status = body
                    break
                await asyncio.sleep(0.05)
            assert final_status is not None
            return final_status

    # Step 1 — install v1.0.0.
    install_status = await _install(v1_zip, v1_payload_hash, "1.0.0", "install")
    assert install_status["status"] == "completed", install_status

    mgr: InstallSourceManager = bridge_e2e_env["manager"]
    [v1_entry] = [
        e for e in mgr.snapshot().entries
        if e.plugin_id == plugin_id and not e.removed
    ]
    v1_installed_at = v1_entry.installed_at
    assert v1_entry.source_detail.version == "1.0.0"
    assert v1_entry.source_detail.previous_version is None

    # Step 2 — upgrade to v2.0.0.
    upgrade_status = await _install(v2_zip, v2_payload_hash, "2.0.0", "upgrade")
    assert upgrade_status["status"] == "completed", upgrade_status

    # Step 3 — lock now reflects v2.0.0 with v1 captured as previous.
    snapshot = mgr.snapshot()
    market_entries = [
        e for e in snapshot.entries
        if e.plugin_id == plugin_id and not e.removed
    ]
    assert len(market_entries) == 1, f"single-entry invariant violated: {market_entries}"
    [v2_entry] = market_entries

    from plugin.server.application.install_source.models import SourceDetailMarket

    assert isinstance(v2_entry.source_detail, SourceDetailMarket)
    assert v2_entry.source_detail.version == "2.0.0"
    assert v2_entry.source_detail.previous_version == "1.0.0"
    assert v2_entry.installed_at == v1_installed_at, (
        "upgrade must preserve installed_at — see design §3.2.2"
    )
    assert v2_entry.updated_at >= v1_entry.updated_at

    # Step 4 — active generation directory now contains v2 plugin.toml content.
    active_dir = _active_plugin_dir(bridge_e2e_env, plugin_id)
    _assert_generation_dir(user_root, active_dir, plugin_id)
    plugin_toml = active_dir / "plugin.toml"
    assert "2.0.0" in plugin_toml.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_upgrade_lifecycle_uses_installed_plugin_id_not_market_id(
    bridge_e2e_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_id = "e2e_lifecycle_target"
    market_id = "42"
    v1_zip, v1_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="1.0.0",
    )
    v2_zip, v2_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="2.0.0",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    calls: list[tuple[str, str]] = []

    async def _wait_task(task_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                return body
            await asyncio.sleep(0.05)
        raise AssertionError(f"task {task_id} did not finish")

    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=v1_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": hashlib.sha256(v1_zip).hexdigest(),
                "payload_hash": v1_payload_hash,
                "plugin_id": plugin_id,
                "version": "1.0.0",
                "channel": "stable",
                "mode": "install",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        assert (await _wait_task(resp.json()["task_id"]))["status"] == "completed"

    async def fake_is_running(target: str) -> bool:
        calls.append(("is_running", target))
        return True

    async def fake_stop(target: str) -> None:
        calls.append(("stop", target))

    async def fake_start(target: str) -> None:
        calls.append(("start", target))

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", fake_is_running)
    monkeypatch.setattr(replacement_transaction, "stop_plugin", fake_stop)
    monkeypatch.setattr(replacement_transaction, "start_plugin", fake_start)

    with _serve_bytes(
        filename=f"{plugin_id}-2.0.0.neko-plugin", content=v2_zip,
        market_id=market_id,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": hashlib.sha256(v2_zip).hexdigest(),
                "payload_hash": v2_payload_hash,
                "plugin_id": market_id,
                "version": "2.0.0",
                "channel": "stable",
                "mode": "upgrade",
                "on_conflict": "fail",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        upgrade_status = await _wait_task(resp.json()["task_id"])

    assert upgrade_status["status"] == "completed", upgrade_status
    assert ("is_running", plugin_id) in calls
    assert ("stop", plugin_id) in calls
    assert ("start", plugin_id) in calls
    assert all(target != market_id for _op, target in calls)


@pytest.mark.asyncio
async def test_install_conflict_defaults_to_failure_without_lock_entry(
    bridge_e2e_env: dict[str, Any],
) -> None:
    plugin_id = "e2e_install_conflict"
    v1_zip, v1_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="1.0.0",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    mgr: InstallSourceManager = bridge_e2e_env["manager"]

    existing = user_root / plugin_id
    existing.mkdir(parents=True)
    (existing / "plugin.toml").write_text(
        f'[plugin]\nid = "{plugin_id}"\nversion = "0.9.0"\n',
        encoding="utf-8",
    )

    async def _wait_task(task_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                return body
            await asyncio.sleep(0.05)
        raise AssertionError(f"task {task_id} did not finish")

    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=v1_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": hashlib.sha256(v1_zip).hexdigest(),
                "payload_hash": v1_payload_hash,
                "plugin_id": plugin_id,
                "version": "1.0.0",
                "channel": "stable",
                "mode": "install",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        install_status = await _wait_task(resp.json()["task_id"])

    assert install_status["status"] == "failed", install_status
    assert "0.9.0" in (existing / "plugin.toml").read_text(encoding="utf-8")
    assert not (user_root / f"{plugin_id}_1").exists()
    assert [
        e for e in mgr.snapshot().entries
        if e.plugin_id == plugin_id and not e.removed
    ] == []


@pytest.mark.asyncio
async def test_upgrade_rejects_plugin_identity_mismatch_before_replacement(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """Upgrade must reject a package whose plugin.toml id changes identity."""

    plugin_id = "e2e_upgrade_identity"
    intruder_id = "e2e_upgrade_intruder"
    v1_zip, v1_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="1.0.0",
    )
    intruder_zip, intruder_payload_hash = _build_neko_plugin_zip(
        plugin_id=intruder_id, version="2.0.0",
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    mgr: InstallSourceManager = bridge_e2e_env["manager"]

    async def _wait_task(task_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                return body
            await asyncio.sleep(0.05)
        raise AssertionError(f"task {task_id} did not finish")

    v1_sha = hashlib.sha256(v1_zip).hexdigest()
    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=v1_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": v1_sha,
                "payload_hash": v1_payload_hash,
                "plugin_id": plugin_id,
                "version": "1.0.0",
                "channel": "stable",
                "mode": "install",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        assert resp.status_code == 200, resp.text
        install_status = await _wait_task(resp.json()["task_id"])

    assert install_status["status"] == "completed", install_status
    [v1_entry] = [
        e for e in mgr.snapshot().entries
        if e.plugin_id == plugin_id and not e.removed
    ]
    v1_installed_at = v1_entry.installed_at

    intruder_sha = hashlib.sha256(intruder_zip).hexdigest()
    with _serve_bytes(
        filename=f"{intruder_id}-2.0.0.neko-plugin", content=intruder_zip,
        market_id=plugin_id,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": intruder_sha,
                "payload_hash": intruder_payload_hash,
                "plugin_id": plugin_id,
                "version": "2.0.0",
                "channel": "stable",
                "mode": "upgrade",
                "on_conflict": "fail",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        assert resp.status_code == 200, resp.text
        upgrade_status = await _wait_task(resp.json()["task_id"])

    assert upgrade_status["status"] == "failed", upgrade_status
    assert upgrade_status["error_code"] == "package_id_change"
    assert "plugin identity mismatch" in upgrade_status["error"]
    assert plugin_id in upgrade_status["error"]
    assert intruder_id in upgrade_status["error"]

    [restored_entry] = [
        e for e in mgr.snapshot().entries
        if e.plugin_id == plugin_id and not e.removed
    ]
    from plugin.server.application.install_source.models import SourceDetailMarket

    assert isinstance(restored_entry.source_detail, SourceDetailMarket)
    assert restored_entry.source_detail.version == "1.0.0"
    assert restored_entry.installed_at == v1_installed_at
    active_dir = _active_plugin_dir(bridge_e2e_env, plugin_id)
    _assert_generation_dir(user_root, active_dir, plugin_id)
    assert (active_dir / "plugin.toml").is_file()
    assert "1.0.0" in (active_dir / "plugin.toml").read_text(
        encoding="utf-8",
    )
    assert _code_catalog(bridge_e2e_env).resolve_active_dir(
        intruder_id, include_projects=False,
    ) is None
    assert not (user_root / intruder_id).exists()


@pytest.mark.asyncio
async def test_failed_market_install_cleans_promoted_profile_dir(
    bridge_e2e_env: dict[str, Any],
) -> None:
    plugin_id = "e2e_profile_cleanup"
    intruder_id = "e2e_profile_intruder"
    v1_zip, v1_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id,
        version="1.0.0",
    )
    zip_bytes, payload_hash = _build_neko_plugin_zip(
        plugin_id=intruder_id,
        version="2.0.0",
        include_profile=True,
    )

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]
    profiles_root: Path = bridge_e2e_env["profiles_root"]

    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=v1_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": hashlib.sha256(v1_zip).hexdigest(),
                "payload_hash": v1_payload_hash,
                "plugin_id": plugin_id,
                "version": "1.0.0",
                "channel": "stable",
                "mode": "install",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            if poll.json()["status"] in ("completed", "failed"):
                assert poll.json()["status"] == "completed", poll.json()
                break
            await asyncio.sleep(0.05)

    with _serve_bytes(
        filename=f"{intruder_id}-2.0.0.neko-plugin", content=zip_bytes,
        market_id=plugin_id,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": hashlib.sha256(zip_bytes).hexdigest(),
                "payload_hash": payload_hash,
                "plugin_id": plugin_id,
                "version": "2.0.0",
                "channel": "stable",
                "mode": "upgrade",
                "on_conflict": "fail",
                "expected_plugin_toml_id": plugin_id,
            },
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None
    assert final_status["status"] == "failed", final_status
    assert "plugin identity mismatch" in final_status["error"]
    active_dir = _active_plugin_dir(bridge_e2e_env, plugin_id)
    _assert_generation_dir(user_root, active_dir, plugin_id)
    assert (active_dir / "plugin.toml").is_file()
    assert "1.0.0" in (active_dir / "plugin.toml").read_text(encoding="utf-8")
    assert _code_catalog(bridge_e2e_env).resolve_active_dir(
        intruder_id, include_projects=False,
    ) is None
    assert not (user_root / intruder_id).exists()
    assert not (profiles_root / intruder_id).exists()


@pytest.mark.asyncio
async def test_upgrade_rejects_when_not_installed(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """mode=upgrade on a plugin that has no lock entry → HTTP 400 with
    ``plugin_not_installed_for_upgrade`` (R5.5).
    """

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]

    resp = await client.post(
        f"/market/install?token={token}",
        json={
            "package_url": "http://127.0.0.1:1/never_used.neko-plugin",
            "package_sha256": "f" * 64,
            "plugin_id": "e2e_never_installed",
            "version": "1.0.0",
            "channel": "stable",
            "mode": "upgrade",
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["code"] == "plugin_not_installed_for_upgrade"


@pytest.mark.asyncio
async def test_upgrade_accepts_same_and_older_version_replacements(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """Market replacement uses the same version-agnostic transaction as a
    local package, so explicitly selected same and older targets are accepted.
    """

    plugin_id = "e2e_same_version"
    current_zip, current_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="2.0.0",
    )
    target_zip, target_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="1.0.0",
    )
    current_sha = hashlib.sha256(current_zip).hexdigest()
    target_sha = hashlib.sha256(target_zip).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]

    # Seed v2.0.0.
    with _serve_bytes(
        filename=f"{plugin_id}-2.0.0.neko-plugin", content=current_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": current_sha,
                "payload_hash": current_payload_hash,
                "plugin_id": plugin_id,
                "version": "2.0.0",
                "channel": "stable",
                "mode": "install",
            },
        )
        task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            if poll.json()["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

    # Reinstall the current artifact through the same replacement path.
    with _serve_bytes(
        filename=f"{plugin_id}-2.0.0-again.neko-plugin", content=current_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": current_sha,
                "payload_hash": current_payload_hash,
                "plugin_id": plugin_id,
                "version": "2.0.0",
                "channel": "stable",
                "mode": "upgrade",
            },
        )
        same_task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        same_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{same_task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                same_status = body
                break
            await asyncio.sleep(0.05)

    assert same_status is not None
    assert same_status["status"] == "completed", same_status
    assert same_status["result"]["operation"] == "upgrade"
    assert same_status["result"]["rollback_status"] == "not_needed"

    # Explicitly replace with the older v1.0.0 artifact.
    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=target_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": target_sha,
                "payload_hash": target_payload_hash,
                "plugin_id": plugin_id,
                "version": "1.0.0",
                "channel": "stable",
                "mode": "upgrade",
            },
        )
        task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None
    assert final_status["status"] == "completed", final_status
    assert final_status["result"]["operation"] == "upgrade"
    assert final_status["result"]["rollback_status"] == "not_needed"
    manager: InstallSourceManager = bridge_e2e_env["manager"]
    [active_entry] = [
        entry
        for entry in manager.snapshot().entries
        if entry.plugin_id == plugin_id and not entry.removed
    ]
    assert isinstance(active_entry.source_detail, SourceDetailMarket)
    assert active_entry.source_detail.version == "1.0.0"


@pytest.mark.asyncio
async def test_upgrade_rollback_on_download_failure(
    bridge_e2e_env: dict[str, Any],
) -> None:
    """A download error happens before the shared replacement transaction,
    so the live directory and source lock remain untouched.

    Drives the rollback path by pointing ``package_url`` at a 404
    on a real localhost server (the server only serves the install
    artefact, not the upgrade artefact).
    """

    plugin_id = "e2e_rollback"
    v1_zip, v1_payload_hash = _build_neko_plugin_zip(
        plugin_id=plugin_id, version="1.0.0",
    )
    v1_sha = hashlib.sha256(v1_zip).hexdigest()

    client: AsyncClient = bridge_e2e_env["client"]
    token: str = bridge_e2e_env["token"]
    user_root: Path = bridge_e2e_env["user_root"]

    # Seed v1.0.0.
    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=v1_zip,
    ) as package_url:
        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": package_url,
                "package_sha256": v1_sha,
                "payload_hash": v1_payload_hash,
                "plugin_id": plugin_id,
                "version": "1.0.0",
                "channel": "stable",
                "mode": "install",
            },
        )
        task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            if poll.json()["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

    mgr: InstallSourceManager = bridge_e2e_env["manager"]
    [v1_entry] = [
        e for e in mgr.snapshot().entries
        if e.plugin_id == plugin_id and not e.removed
    ]
    v1_installed_at = v1_entry.installed_at

    # Attempt to upgrade to v2.0.0 with a URL that will 404 — the http
    # server only serves the file we name, others get 404. Use a
    # different filename to force the failure.
    with _serve_bytes(
        filename=f"{plugin_id}-1.0.0.neko-plugin", content=v1_zip,
        extra_release={"version": "2.0.0", "channel": "stable",
                       "package_url": "https://example.test/e2e_rollback-2.0.0.neko-plugin",
                       "package_sha256": "f" * 64, "yanked_at": None},
    ) as package_url:
        broken_url = package_url.rsplit("/", 1)[0] + "/does_not_exist.neko-plugin"

        resp = await client.post(
            f"/market/install?token={token}",
            json={
                "package_url": broken_url,
                "package_sha256": "f" * 64,
                "plugin_id": plugin_id,
                "version": "2.0.0",
                "channel": "stable",
                "mode": "upgrade",
                "on_conflict": "fail",
            },
        )
        task_id = resp.json()["task_id"]
        deadline = time.monotonic() + 30
        final_status: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            poll = await client.get(f"/market/tasks/{task_id}?token={token}")
            body = poll.json()
            if body["status"] in ("completed", "failed"):
                final_status = body
                break
            await asyncio.sleep(0.05)

    assert final_status is not None
    assert final_status["status"] == "failed", final_status
    assert final_status["error_code"] == "download_http_error"
    assert final_status["error_details"] == {"http_status": 404}

    # Lock entry must be unchanged (still v1.0.0 with original installed_at).
    snapshot = mgr.snapshot()
    [restored_entry] = [
        e for e in snapshot.entries
        if e.plugin_id == plugin_id and not e.removed
    ]
    from plugin.server.application.install_source.models import SourceDetailMarket
    assert isinstance(restored_entry.source_detail, SourceDetailMarket)
    assert restored_entry.source_detail.version == "1.0.0"
    assert restored_entry.installed_at == v1_installed_at
    # Active generation directory was never switched because replacement starts after download.
    active_dir = _active_plugin_dir(bridge_e2e_env, plugin_id)
    _assert_generation_dir(user_root, active_dir, plugin_id)
    assert (active_dir / "plugin.toml").is_file()
    # The live generation directory must still be the original v1.0.0 release.
    plugin_toml_text = (active_dir / "plugin.toml").read_text(encoding="utf-8")
    assert "1.0.0" in plugin_toml_text
