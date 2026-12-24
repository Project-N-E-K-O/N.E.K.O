import base64
import importlib.util
import io
import json
import os
import threading
import time
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.response import addinfourl

import pytest

from services.pngtuber import downloads

from tests.support.loop_waits import WaitBudget


def test_installed_probe_does_not_decode_or_walk_animation_frames(tmp_path, monkeypatch):
    manager, row, _, _ = make_manager(tmp_path)
    manager.start("test")
    assert wait(manager)["installed"]
    def unexpected(*args, **kwargs):
        pytest.fail("status probe must not validate/decode the full package")
    from services.pngtuber import packages as pngtuber_packages
    monkeypatch.setattr(pngtuber_packages, "_validate_image", unexpected)
    monkeypatch.setattr(Path, "rglob", unexpected)
    assert manager.has_valid_user_installation(row)
    assert manager.status("test")["installed"]


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_repair_retries_windows_marker_handle_collision(tmp_path, monkeypatch, winerror):
    manager, row, _, _ = make_manager(tmp_path)
    manager.start("test")
    assert wait(manager)["installed"]
    target = manager.output_root / manager.installation_folder(row)
    original_image = (target / "idle.png").read_bytes()
    (target / "idle.png").write_bytes(b"")
    rename = Path.rename
    attempts = []
    injected = 0
    succeeded = 0

    def occupied_marker(path, destination):
        nonlocal injected, succeeded
        if path == target:
            attempts.append(path)
            if injected < 2:
                injected += 1
                error = PermissionError("status reader still holds the marker")
                error.winerror = winerror
                raise error
            renamed = rename(path, destination)
            succeeded += 1
            return renamed
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", occupied_marker)
    manager.start("test")
    result = wait(manager)
    assert result["installed"], result
    assert result["state"] == "complete"
    assert injected == 2
    assert succeeded == 1
    assert len(attempts) >= 3
    assert (target / "idle.png").read_bytes() == original_image


def test_cache_accepts_symlinked_ancestor_but_rejects_cache_redirect(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError:
        import sys
        if sys.platform != "win32":
            raise
        import _winapi
        _winapi.CreateJunction(str(real), str(alias))
    manager, _, _, _ = make_manager(tmp_path)
    manager.output_root = alias / "models"
    assert manager._cache_root() == real / ".pngtuber-downloads"
    manager._cache_root().rmdir()
    cache = real / ".pngtuber-downloads"
    try:
        cache.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(tmp_path), str(cache))
    with pytest.raises(ValueError, match="Unsafe"):
        manager._cache_root()


def test_install_lock_is_outside_distributed_model_directory(tmp_path):
    manager, _, _, _ = make_manager(tmp_path)
    manager.start("test")
    assert wait(manager)["installed"]
    assert not (manager.output_root / ".neko-pngtuber-locks").exists()
    assert list((manager.output_root.parent / ".neko-pngtuber-locks").glob("*.lock"))


@pytest.mark.asyncio
async def test_optional_manager_creation_and_cancel_run_off_loop(monkeypatch):
    from main_routers import pngtuber_router as router
    from types import SimpleNamespace
    main_thread = threading.get_ident()
    calls = []
    def checked(result):
        def call(*args):
            calls.append(threading.get_ident())
            return result
        return call
    manager = SimpleNamespace(entries=checked([]), status=checked({}),
                              start=checked(True), cancel=checked(True))
    monkeypatch.setattr(router, "_optional_manager", checked(manager))
    monkeypatch.setattr(router, "_validate_local_mutation_request", lambda *a, **kw: None)
    await router.optional_pngtuber_models()
    await router.optional_pngtuber_status("test")
    await router.download_optional_pngtuber("test", None)
    assert (await router.cancel_optional_pngtuber("test", None))["success"]
    assert len(calls) == 9 and all(identity != main_thread for identity in calls)


def test_concurrent_optional_routes_share_one_manager(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from main_routers import pngtuber_router as router
    barrier = threading.Barrier(4)
    config = SimpleNamespace(project_root=tmp_path, pngtuber_dir=tmp_path / "models",
                             ensure_pngtuber_directory=lambda: barrier.wait(timeout=5))
    created = []
    def create(*args, **kwargs):
        time.sleep(0.01)
        manager = object()
        created.append(manager)
        return manager
    monkeypatch.setattr(router, "get_config_manager", lambda: config)
    monkeypatch.setattr(router, "PNGTuberDownloads", create)
    monkeypatch.setattr(router, "_optional_downloads", {})
    with ThreadPoolExecutor(max_workers=4) as workers:
        managers = list(workers.map(lambda _: router._optional_manager(), range(4)))
    assert len(created) == 1 and all(manager is created[0] for manager in managers)

spec = importlib.util.spec_from_file_location(
    "download_pack_fixture", Path(__file__).with_name("test_unpack_builtin_pngtuber.py")
)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def write_valid_config(directory):
    directory.mkdir(parents=True, exist_ok=True)
    data = {"model_type": "pngtuber", "name": "Test", "pngtuber": {"idle_image": "idle.png", "layered_metadata": "meta.json"}}
    (directory / "idle.png").write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
    (directory / "meta.json").write_text(json.dumps({"layers": [{"image": "idle.png"}]}))
    (directory / "model.json").write_text(json.dumps(data))
    return data


def owned_cache(manager):
    job = "a" * 32
    path = manager._cache_root() / ("job-" + job)
    path.mkdir()
    (path / "owner.json").write_text(json.dumps({"owner": "neko-pngtuber-download", "version": 1, "job": job}))
    return path


def make_manager(tmp_path, *, published=True):
    packs = tmp_path / "packs"
    package = fixture._multipart(packs)
    row = {
        "id": "test",
        "name": "Test",
        "version": "v1",
        "published": published,
        "release_url": "https://github.com/UnityMer/N.E.K.O/releases/download/test-v1",
        "package": package,
    }
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "models": [row]}))
    calls = []

    def open_url(request, **kwargs):
        name = request.full_url.rsplit("/", 1)[-1]
        calls.append(name)
        return io.BytesIO((packs / name).read_bytes())

    return (
        downloads.PNGTuberDownloads(catalog, tmp_path / "installed", open_url=open_url),
        row,
        calls,
        open_url,
    )


def wait(manager):
    budget = WaitBudget(5)
    while not budget.spent():
        status = manager.status("test")
        if status["state"] not in downloads._ACTIVE:
            return status
        time.sleep(0.005)
    raise AssertionError("download worker did not settle")


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["idle", "complete", "failed", "cancelled"])
async def test_optional_review_cancelling_inactive_download_is_idempotent(tmp_path, monkeypatch, state):
    from main_routers import pngtuber_router as router
    manager, _, _, _ = make_manager(tmp_path)
    if state != "idle":
        manager._jobs["test"] = {"state": state, "error": None}
    before = dict(manager._jobs.get("test", {}))
    monkeypatch.setattr(router, "_optional_manager", lambda: manager)
    monkeypatch.setattr(router, "_validate_local_mutation_request", lambda *a, **kw: None)
    assert await router.cancel_optional_pngtuber("test", None) == {"success": True}
    assert manager._jobs.get("test", {}) == before
    assert not manager._cancel


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id,state,expected", [("test", "installing", 409), ("unknown", "idle", 400)])
async def test_optional_review_cancel_keeps_install_and_unknown_guards(tmp_path, monkeypatch, model_id, state, expected):
    from main_routers import pngtuber_router as router
    manager, _, _, _ = make_manager(tmp_path)
    manager._jobs["test"] = {"state": state}
    monkeypatch.setattr(router, "_optional_manager", lambda: manager)
    monkeypatch.setattr(router, "_validate_local_mutation_request", lambda *a, **kw: None)
    assert (await router.cancel_optional_pngtuber(model_id, None)).status_code == expected
    assert manager._jobs["test"]["state"] == state


@pytest.mark.asyncio
async def test_optional_review_retains_builtin_paths_after_user_install(tmp_path, monkeypatch):
    from main_routers import pngtuber_router as router
    from types import SimpleNamespace
    manager, row, _, _ = make_manager(tmp_path)
    project = tmp_path / "project"
    folder = row["package"]["folder"]
    builtin = project / "static/pngtuber" / folder
    user = manager.output_root / manager.installation_folder(row)
    for directory in [builtin, user]:
        write_valid_config(directory)
        (directory / ".builtin-pack-sha256").write_text(row["package"]["archive_sha256"])
    monkeypatch.setattr(router, "_optional_manager", lambda: manager)
    monkeypatch.setattr(router, "get_config_manager", lambda: SimpleNamespace(
        project_root=project, pngtuber_dir=manager.output_root, ensure_pngtuber_directory=lambda: None))
    models = json.loads((await router.get_pngtuber_models()).body)["models"]
    assert {model["location"] for model in models} == {"builtin", "user"}
    assert any(model["url"] == f"/static/pngtuber/{folder}/model.json" for model in models)
    assert any(model["url"].startswith("/user_pngtuber/") for model in models)


def test_locked_stale_cache_does_not_block_new_download(tmp_path, monkeypatch, caplog):
    manager, _, calls, _ = make_manager(tmp_path)
    stale = owned_cache(manager)
    original = downloads.shutil.rmtree

    def remove(path, *args, **kwargs):
        if Path(path) == stale:
            raise PermissionError("file is in use")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(downloads.shutil, "rmtree", remove)
    manager.start("test")
    assert wait(manager)["state"] == "complete"
    assert calls and stale.is_dir()
    assert "Unable to remove stale" in caplog.text


def test_second_model_reports_busy_then_can_retry(tmp_path):
    manager, row, _, healthy = make_manager(tmp_path)
    second = dict(row, id="second")
    manager.catalog.write_text(json.dumps({"version": 1, "models": [row, second]}))
    started, release = threading.Event(), threading.Event()

    def blocked(request, **kwargs):
        started.set()
        assert release.wait(5)
        return healthy(request, **kwargs)

    manager._open_url = blocked
    manager.start("test")
    try:
        assert started.wait(3)
        with pytest.raises(downloads.DownloadBusy, match="retry"):
            manager.start("second")
        assert manager.status("second")["state"] == "idle"
        assert manager.start("test") is False
    finally:
        release.set()
    assert wait(manager)["state"] == "complete"
    assert manager.start("second") is True
    budget = WaitBudget(5)
    while manager.status("second")["state"] in downloads._ACTIVE:
        assert not budget.spent()
        time.sleep(.005)
    assert manager.status("second")["state"] == "complete"


@pytest.mark.parametrize("size", ["valid", None, 0, -1, True, "100"])
def test_single_archive_preserves_size_and_rejects_missing_or_invalid_size(tmp_path, size):
    manager, row, calls, _ = make_manager(tmp_path)
    package = fixture._write_valid_pack(tmp_path / "packs")
    package["archive_size"] = (tmp_path / "packs" / package["archive"]).stat().st_size if size == "valid" else size
    row["package"] = package
    manager.catalog.write_text(json.dumps({"version": 1, "models": [row]}))
    if size == "valid":
        assert manager.status("test")["download_size"] == package["archive_size"]
        manager.start("test")
        assert wait(manager)["state"] == "complete"
    else:
        for method in (manager.status, manager.start):
            with pytest.raises(ValueError, match="archive_size"):
                method("test")
        assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["optional_pngtuber_models", "optional_pngtuber_status", "download_optional_pngtuber", "cancel_optional_pngtuber"])
@pytest.mark.parametrize("failure", ["manager", "catalog", "marker"])
async def test_optional_storage_errors_are_structured(monkeypatch, tmp_path, endpoint, failure):
    from main_routers import pngtuber_router as router

    manager, _, _, _ = make_manager(tmp_path)
    def broken(*args, **kwargs):
        raise PermissionError("unreadable storage")
    monkeypatch.setattr(router, "_optional_manager", broken if failure == "manager" else lambda: manager)
    if failure == "catalog":
        monkeypatch.setattr(manager, "entries", broken)
    elif failure == "marker":
        monkeypatch.setattr(manager, "status", broken)
        monkeypatch.setattr(manager, "start", broken)
        monkeypatch.setattr(manager, "cancel", broken)
    monkeypatch.setattr(router, "_validate_local_mutation_request", lambda *a, **kw: None)
    args = [] if endpoint == "optional_pngtuber_models" else ["test"]
    if endpoint in {"download_optional_pngtuber", "cancel_optional_pngtuber"}:
        args.append(None)
    response = await getattr(router, endpoint)(*args)
    assert response.status_code == 503
    assert json.loads(response.body)["error_code"] == "optional_storage_unavailable"


@pytest.mark.asyncio
async def test_download_busy_is_a_retryable_conflict(monkeypatch):
    from main_routers import pngtuber_router as router
    from types import SimpleNamespace

    def busy(model_id):
        raise downloads.DownloadBusy("retry later")
    monkeypatch.setattr(router, "_optional_manager", lambda: SimpleNamespace(start=busy))
    monkeypatch.setattr(router, "_validate_local_mutation_request", lambda *a, **kw: None)
    response = await router.download_optional_pngtuber("second", None)
    assert response.status_code == 409
    assert json.loads(response.body)["error_code"] == "download_busy"


def test_download_installs_exact_bytes_and_removes_download_cache(tmp_path):
    manager, row, calls, _ = make_manager(tmp_path)
    assert manager.start("test")
    status = wait(manager)
    assert status["state"] == "complete", status
    assert status["installed"] and "update_available" not in status
    assert (
        manager.output_root / manager.installation_folder(row) / "layers/layer.png"
    ).read_bytes() == base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    assert calls == [p["archive"] for p in row["package"]["archives"]]
    assert not list(tmp_path.glob(".pngtuber-downloads/job-*"))
    assert manager.start("test")
    assert wait(manager)["state"] == "complete"


@pytest.mark.parametrize("failure", ["checksum", "oversize", "truncated", "network"])
def test_failure_keeps_old_install_and_retry_succeeds(tmp_path, failure):
    manager, row, _, healthy = make_manager(tmp_path)
    target = manager.output_root / manager.installation_folder(row)
    target.mkdir(parents=True)
    (target / "old.txt").write_text("old")

    def broken(request, **kwargs):
        data = healthy(request, **kwargs).read()
        if failure == "network":
            raise OSError("offline")
        return io.BytesIO(
            data + b"extra"
            if failure == "oversize"
            else data[:-1]
            if failure == "truncated"
            else b"x" * len(data)
        )

    manager._open_url = broken
    manager.start("test")
    assert wait(manager)["state"] == "failed"
    assert (target / "old.txt").read_text() == "old"
    assert not list(tmp_path.glob(".pngtuber-downloads/job-*"))
    manager._open_url = healthy
    manager.start("test")
    assert wait(manager)["state"] == "complete"


def test_cancel_settles_without_install_and_deduplicates_start(tmp_path):
    manager, _, calls, healthy = make_manager(tmp_path)
    started, release = threading.Event(), threading.Event()

    def blocked(request, **kwargs):
        started.set()
        assert release.wait(3)
        return healthy(request, **kwargs)

    manager._open_url = blocked
    manager.start("test")
    assert started.wait(3)
    assert manager.start("test") is False
    assert manager.cancel("test") is True
    release.set()
    assert wait(manager)["state"] == "cancelled"
    assert not list(manager.output_root.iterdir())
    assert not list(tmp_path.glob(".pngtuber-downloads/job-*"))


def test_install_stage_cannot_be_cancelled(tmp_path, monkeypatch):
    manager, _, _, _ = make_manager(tmp_path)
    actual = downloads.unpack_private_model

    def install(*args):
        assert manager.status("test")["state"] == "installing"
        assert manager.cancel("test") is False
        return actual(*args)

    monkeypatch.setattr(downloads, "unpack_private_model", install)
    manager.start("test")
    assert wait(manager)["state"] == "complete"


def test_only_published_catalog_ids_and_pinned_release_urls_are_accepted(tmp_path):
    manager, row, calls, _ = make_manager(tmp_path, published=False)
    with pytest.raises(ValueError, match="published"):
        manager.start("test")
    with pytest.raises(ValueError, match="Unknown"):
        manager.start("https://evil.test/file.zip")
    for url in [
        "http://github.com/u/r/releases/download/v1",
        "https://evil.test/u/r/releases/download/v1",
        "https://github.com/u/r/releases/download/latest",
    ]:
        with pytest.raises(ValueError, match="pinned"):
            manager._release_url({**row, "release_url": url})
    assert calls == []


def test_untrusted_redirect_is_rejected():
    handler = downloads._SafeRedirect()
    for url in ["http://github.com/file", "https://evil.test/file"]:
        with pytest.raises(ValueError, match="Untrusted"):
            handler.redirect_request(None, None, 302, "redirect", {}, url)


@pytest.fixture
def release_proxy_routes(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    for source in ("registry", "macosx_sysconf"):
        monkeypatch.delattr(urllib.request, f"getproxies_{source}", raising=False)
        monkeypatch.delattr(urllib.request, f"proxy_bypass_{source}", raising=False)
    routes = []

    def respond(self, request):
        routes.append((request.host, request.has_header("Proxy-authorization")))
        headers = Message()
        if len(routes) == 1:
            headers["Location"] = "https://release-assets.githubusercontent.com/part.zip"
        status = 302 if len(routes) == 1 else 200
        response = addinfourl(io.BytesIO(), headers, request.full_url, status)
        response.msg = "Found" if status == 302 else "OK"
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", respond)
    manager = downloads.PNGTuberDownloads(tmp_path / "catalog.json", tmp_path / "models")

    def fetch(*, expected_proxy_auth=(False, False)):
        routes.clear()
        with manager._open_url(urllib.request.Request("https://github.com/part.zip"), timeout=20):
            assert tuple(auth for _, auth in routes) == expected_proxy_auth
            return [host for host, _ in routes]

    return fetch


def test_release_proxy_auth_is_scoped_to_each_hop(release_proxy_routes, monkeypatch):
    system = {"https": "http://test:dummy@system.test:8080"}
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: system, raising=False)
    monkeypatch.setattr(urllib.request, "proxy_bypass_registry", lambda host: False, raising=False)
    monkeypatch.setenv("NO_PROXY", "release-assets.githubusercontent.com")
    assert release_proxy_routes(expected_proxy_auth=(True, False)) == [
        "system.test:8080", "release-assets.githubusercontent.com",
    ]
    monkeypatch.setenv("NO_PROXY", "localhost")
    assert release_proxy_routes(expected_proxy_auth=(True, True)) == ["system.test:8080"] * 2


@pytest.mark.parametrize("source", ["registry", "macosx_sysconf"])
def test_release_proxy_with_launcher_no_proxy_and_redirects(release_proxy_routes, monkeypatch, source):
    fetch = release_proxy_routes
    system = {"https": "http://system.test:8080"}
    bypass = set()
    monkeypatch.setattr(urllib.request, f"getproxies_{source}", lambda: system, raising=False)
    monkeypatch.setattr(urllib.request, f"proxy_bypass_{source}", bypass.__contains__, raising=False)
    assert fetch() == ["system.test:8080", "system.test:8080"]

    bypass.add("github.com")
    assert fetch() == ["github.com", "system.test:8080"]
    monkeypatch.setenv("NO_PROXY", "localhost,githubusercontent.com")
    assert fetch() == ["github.com", "release-assets.githubusercontent.com"]
    system.clear()
    bypass.clear()
    assert fetch() == ["github.com", "release-assets.githubusercontent.com"]


def test_release_proxy_mode_changes_on_same_downloader(release_proxy_routes, monkeypatch):
    fetch = release_proxy_routes
    direct = ["github.com", "release-assets.githubusercontent.com"]
    assert fetch() == direct
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: {"https": "http://os.test"}, raising=False)
    monkeypatch.setattr(urllib.request, "proxy_bypass_registry", lambda host: False, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://explicit.test:3128")
    assert fetch() == ["explicit.test:3128", "explicit.test:3128"]
    monkeypatch.setenv("NO_PROXY", "localhost,release-assets.githubusercontent.com")
    assert fetch() == ["explicit.test:3128", "release-assets.githubusercontent.com"]
    monkeypatch.setenv("NO_PROXY", "*,localhost,127.0.0.1")
    assert fetch() == direct
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.setenv("NO_PROXY", "*")
    assert fetch() == direct
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    assert fetch() == ["os.test", "os.test"]


@pytest.mark.asyncio
async def test_optional_endpoints_start_poll_cancel_and_reject_unknown(
    monkeypatch, tmp_path
):
    from main_routers import pngtuber_router as router

    manager, _, _, _ = make_manager(tmp_path, published=False)
    monkeypatch.setattr(router, "_optional_manager", lambda: manager)
    monkeypatch.setattr(
        router, "_validate_local_mutation_request", lambda *args, **kwargs: None
    )
    listed = await router.optional_pngtuber_models()
    assert listed["models"][0]["id"] == "test"
    assert (await router.download_optional_pngtuber("test", None)).status_code == 400
    assert (await router.optional_pngtuber_status("unknown")).status_code == 400
    assert await router.cancel_optional_pngtuber("test", None) == {"success": True}


@pytest.mark.asyncio
async def test_downloaded_optional_model_remains_distinct_from_old_local_builtin(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from main_routers import pngtuber_router as router

    manager, row, _, _ = make_manager(tmp_path)
    folder = row["package"]["folder"]
    root = tmp_path / "project"
    data = {
        "model_type": "pngtuber",
        "name": "Test",
        "pngtuber": {"idle_image": "idle.png"},
    }
    for directory in [
        root / "static/pngtuber" / folder,
        manager.output_root / manager.installation_folder(row),
    ]:
        directory.mkdir(parents=True)
        write_valid_config(directory)
    (
        manager.output_root / manager.installation_folder(row) / ".builtin-pack-sha256"
    ).write_text(row["package"]["archive_sha256"])
    monkeypatch.setattr(router, "_optional_manager", lambda: manager)
    monkeypatch.setattr(
        router,
        "get_config_manager",
        lambda: SimpleNamespace(
            project_root=root,
            pngtuber_dir=manager.output_root,
            ensure_pngtuber_directory=lambda: None,
        ),
    )
    response = await router.get_pngtuber_models()
    models = json.loads(response.body)["models"]
    assert len(models) == 2
    user_model = next(model for model in models if model["location"] == "user")
    assert user_model["pngtuber"]["idle_image"].startswith("/user_pngtuber/")


@pytest.mark.asyncio
@pytest.mark.parametrize("marker,has_config", [("matching", True), ("matching", False), ("wrong", True), ("wrong", False), ("missing", True), ("missing", False), ("uppercase", True)])
async def test_model_list_preserves_builtin_independently_of_optional_status(monkeypatch, tmp_path, marker, has_config):
    from types import SimpleNamespace
    from main_routers import pngtuber_router as router

    manager, row, _, _ = make_manager(tmp_path)
    project = tmp_path / "project"
    manager.builtin_root = project / "static/pngtuber"
    builtin = manager.builtin_root / row["package"]["folder"]
    user = manager.output_root / manager.installation_folder(row)
    data = {"model_type": "pngtuber", "name": "Test", "pngtuber": {"idle_image": "idle.png", "layered_metadata": "meta.json"}}
    for directory in (builtin, user):
        directory.mkdir(parents=True)
        (directory / "idle.png").write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
        (directory / "meta.json").write_text(json.dumps({"layers": [{"image": "idle.png"}]}))
    checksum = row["package"]["archive_sha256"]
    (builtin / "model.json").write_text(json.dumps(data))
    (builtin / ".builtin-pack-sha256").write_text(checksum)
    if marker != "missing":
        (user / ".builtin-pack-sha256").write_text(checksum.upper() if marker == "uppercase" else checksum if marker == "matching" else "0" * 64)
    if has_config:
        (user / "model.json").write_text(json.dumps(data))
    monkeypatch.setattr(router, "_optional_manager", lambda: manager)
    monkeypatch.setattr(router, "get_config_manager", lambda: SimpleNamespace(
        project_root=project, pngtuber_dir=manager.output_root, ensure_pngtuber_directory=lambda: None))
    status = manager.status("test")
    models = json.loads((await router.get_pngtuber_models()).body)["models"]
    valid_user = marker in {"matching", "uppercase"} and has_config
    assert status["installed"] is True
    selected = [model for model in models if model["folder"] == status["installed_folder"]]
    assert len(selected) == 1 and selected[0]["location"] == status["installed_location"]
    assert any(model["location"] == "builtin" for model in models)
    assert user.is_dir(), "listing must not delete or repair user files"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint", ["download_optional_pngtuber", "cancel_optional_pngtuber"]
)
async def test_optional_mutations_reject_unverified_requests_before_touching_jobs(
    monkeypatch, endpoint
):
    from fastapi.responses import JSONResponse
    from main_routers import pngtuber_router as router

    rejected = JSONResponse(
        status_code=403,
        content={"success": False, "error_code": "csrf_validation_failed"},
    )
    monkeypatch.setattr(
        router, "_validate_local_mutation_request", lambda *args, **kwargs: rejected
    )
    monkeypatch.setattr(
        router,
        "_optional_manager",
        lambda: pytest.fail("Rejected request accessed download jobs"),
    )
    assert await getattr(router, endpoint)("test", None) is rejected


def test_resource_versions_use_distinct_paths_and_old_version_remains_readable(
    tmp_path,
):
    import copy

    manager, row, _, _ = make_manager(tmp_path)
    older = copy.deepcopy(row)
    older["package"]["archive_sha256"] = "a" * 64
    old = manager.output_root / manager.installation_folder(older)
    old.mkdir(parents=True)
    (old / "keep.png").write_bytes(b"active renderer still reads these bytes")
    assert manager.installation_folder(older) != manager.installation_folder(row)
    manager.start("test")
    assert wait(manager)["state"] == "complete"
    assert (old / "keep.png").read_bytes() == b"active renderer still reads these bytes"


@pytest.mark.parametrize("delete_during_read", [False, True])
def test_status_uses_one_marker_read_and_treats_concurrent_deletion_as_uninstalled(
    tmp_path, monkeypatch, delete_during_read
):
    manager, row, _, _ = make_manager(tmp_path)
    marker = (
        manager.output_root / manager.installation_folder(row) / ".builtin-pack-sha256"
    )
    marker.parent.mkdir(parents=True)
    marker.write_text(row["package"]["archive_sha256"])
    write_valid_config(marker.parent)
    manager._jobs["test"] = {"state": "complete"}
    original = Path.read_text
    reads = []

    def read(path, *args, **kwargs):
        if path == marker:
            reads.append(path)
            if delete_during_read:
                marker.unlink()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    result = manager.status("test")
    assert len(reads) == 1
    assert result["installed"] is (not delete_during_read)
    assert "update_available" not in result
    assert result["state"] == ("idle" if delete_during_read else "complete")


@pytest.mark.parametrize("marker,has_config,expected", [("matching", True, True), ("old", True, False), ("missing", True, False), ("matching", False, False), ("uppercase", True, True)])
@pytest.mark.parametrize("with_builtin", [False, True])
def test_user_install_requires_matching_marker_and_config(tmp_path, marker, has_config, expected, with_builtin):
    manager, row, _, _ = make_manager(tmp_path)
    user = manager.output_root / manager.installation_folder(row)
    user.mkdir(parents=True)
    if marker != "missing":
        checksum = row["package"]["archive_sha256"]
        (user / ".builtin-pack-sha256").write_text(
            checksum.upper() if marker == "uppercase" else checksum if marker == "matching" else "0" * 64)
    if has_config:
        write_valid_config(user)
    manager._jobs["test"] = {"state": "complete"}
    if with_builtin:
        manager.builtin_root = tmp_path / "builtin"
        builtin = manager.builtin_root / row["package"]["folder"]
        builtin.mkdir(parents=True)
        (builtin / ".builtin-pack-sha256").write_text(row["package"]["archive_sha256"])
        write_valid_config(builtin)
    status = manager.status("test")
    assert status["installed"] is (expected or with_builtin)
    assert status["state"] == ("complete" if expected else "idle")
    assert status["installed_location"] == ("builtin" if with_builtin and not expected else "user")
    if with_builtin and not expected:
        assert status["installed_folder"] == row["package"]["folder"]


@pytest.mark.parametrize("marker,has_config,expected", [("matching", True, True), ("old", True, False), ("missing", True, False), ("matching", False, False)])
def test_verified_legacy_builtin_is_already_installed(tmp_path, marker, has_config, expected):
    manager, row, calls, _ = make_manager(tmp_path)
    manager.builtin_root = tmp_path / "builtin"
    local = manager.builtin_root / row["package"]["folder"]
    local.mkdir(parents=True)
    if marker != "missing":
        (local / ".builtin-pack-sha256").write_text(row["package"]["archive_sha256"] if marker == "matching" else "old")
    if has_config:
        write_valid_config(local)
    status = manager.status("test")
    assert status["installed"] is expected
    if expected:
        assert status["installed_location"] == "builtin"
        assert status["installed_folder"] == row["package"]["folder"]
        manager.start("test")
        assert wait(manager)["installed_location"] == "user"
    else:
        assert not calls


def test_next_download_removes_interrupted_cache_but_keeps_other_user_files(tmp_path):
    manager, _, _, _ = make_manager(tmp_path)
    stale = owned_cache(manager)
    (stale / "partial.zip").write_bytes(b"partial download")
    unrelated = tmp_path / "user-files"
    unrelated.mkdir()
    (unrelated / "keep.zip").write_bytes(b"keep")
    assert manager.start("test")
    assert wait(manager)["state"] == "complete"
    assert not stale.exists()
    assert (unrelated / "keep.zip").read_bytes() == b"keep"


def test_another_manager_cannot_remove_a_live_download_cache(tmp_path):
    manager, _, _, healthy = make_manager(tmp_path)
    started, release = threading.Event(), threading.Event()

    def blocked(request, **kwargs):
        started.set()
        assert release.wait(5)
        return healthy(request, **kwargs)

    manager._open_url = blocked
    assert manager.start("test")
    try:
        assert started.wait(3)
        caches = list(tmp_path.glob(".pngtuber-downloads/job-*"))
        assert len(caches) == 1
        second = downloads.PNGTuberDownloads(manager.catalog, manager.output_root, open_url=healthy)
        assert second.start("test")
        assert wait(second)["state"] == "failed"
        assert caches[0].is_dir()
    finally:
        release.set()
    assert wait(manager)["state"] == "complete"
    assert not list(tmp_path.glob(".pngtuber-downloads/job-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ValueError("bad catalog"), KeyError("id"), TypeError("bad models")])
@pytest.mark.parametrize("endpoint", ["optional_pngtuber_models", "optional_pngtuber_status", "download_optional_pngtuber", "cancel_optional_pngtuber"])
async def test_optional_endpoints_report_catalog_errors_as_client_errors(monkeypatch, error, endpoint):
    from main_routers import pngtuber_router as router

    def broken():
        raise error

    monkeypatch.setattr(router, "_optional_manager", broken)
    monkeypatch.setattr(router, "_validate_local_mutation_request", lambda *a, **kw: None)
    args = [] if endpoint == "optional_pngtuber_models" else ["test"]
    if endpoint in {"download_optional_pngtuber", "cancel_optional_pngtuber"}:
        args.append(None)
    result = await getattr(router, endpoint)(*args)
    assert result.status_code == 400
    assert json.loads(result.body)["success"] is False


def test_optional_status_does_not_advertise_an_unimplemented_update_action(tmp_path):
    manager, row, _, _ = make_manager(tmp_path)
    old = manager.output_root / (row["package"]["folder"] + "-" + "a" * 16)
    old.mkdir(parents=True)
    (old / ".builtin-pack-sha256").write_text("a" * 64)
    (old / "model.json").write_text("{}")
    status = manager.status("test")
    assert status["installed"] is False
    assert "update_available" not in status
    assert manager.start("test")
    assert wait(manager)["installed"] is True
    assert (old / "model.json").is_file()


def test_repeated_private_downloads_do_not_accumulate_random_stage_locks(tmp_path, monkeypatch):
    from services.pngtuber import publish
    import shutil
    monkeypatch.setattr(publish.Path, "home", lambda: tmp_path / "home")
    manager, row, _, _ = make_manager(tmp_path)
    manager.start("test")
    assert wait(manager)["state"] == "complete"
    locks = set(tmp_path.glob("**/.neko-pngtuber-locks/*.lock"))
    assert len(locks) == 2  # shared download lock and stable installation-target lock
    target = (manager.output_root / manager.status("test")["installed_folder"]).resolve()
    target.relative_to(tmp_path.resolve())
    shutil.rmtree(target)
    manager.start("test")
    assert wait(manager)["state"] == "complete"
    assert set(tmp_path.glob("**/.neko-pngtuber-locks/*.lock")) == locks


@pytest.mark.parametrize("cancel", [False, True])
def test_download_read1_handles_short_chunks_and_checks_cancel_after_read(tmp_path, cancel):
    manager, _, _, healthy = make_manager(tmp_path)
    read_calls = []
    class ShortResponse:
        def __init__(self, stream): self.stream = stream
        def __enter__(self): return self
        def __exit__(self, *args): self.stream.close()
        def read(self, amount): raise AssertionError("buffer-filling read must not be used")
        def read1(self, amount):
            read_calls.append(amount)
            data = self.stream.read(min(amount, 17))
            if cancel:
                assert manager.cancel("test") is True
            return data
    manager._open_url = lambda request, **kwargs: ShortResponse(healthy(request, **kwargs))
    manager.start("test")
    status = wait(manager)
    assert read_calls
    assert status["state"] == ("cancelled" if cancel else "complete")
    if cancel:
        assert status["received"] == 0
        assert not any(manager.output_root.glob("*/model.json"))


def test_cache_cleanup_preserves_prefix_lookalikes_and_unowned_job_directories(tmp_path):
    manager, _, _, _ = make_manager(tmp_path)
    notes = tmp_path / ".pngtuber-download-notes";notes.mkdir();(notes / "keep").write_text("notes")
    unowned = manager._cache_root() / ("job-" + "b"*32);unowned.mkdir();(unowned / "keep").write_text("unowned")
    stale = owned_cache(manager);(stale / "partial").write_text("discard")
    manager.start("test");assert wait(manager)["state"] == "complete"
    assert not stale.exists();assert (notes / "keep").read_text() == "notes";assert (unowned / "keep").read_text() == "unowned"


def test_worker_start_failure_releases_busy_state_for_retry(tmp_path, monkeypatch):
    manager, _, _, _ = make_manager(tmp_path)
    real_thread = downloads.threading.Thread
    class BrokenThread:
        def __init__(self, **kwargs): pass
        def start(self): raise RuntimeError("thread unavailable")
    from types import SimpleNamespace
    monkeypatch.setattr(downloads, "threading", SimpleNamespace(Thread=BrokenThread, Event=threading.Event))
    with pytest.raises(OSError, match="start optional"):
        manager.start("test")
    assert manager.status("test")["state"] == "failed";assert "test" not in manager._cancel
    monkeypatch.setattr(downloads, "threading", threading)
    assert manager.start("test");assert wait(manager)["state"] == "complete"


@pytest.mark.parametrize("damage", ["json", "image", "metadata"])
def test_damaged_user_configuration_or_required_resource_falls_back_to_builtin(tmp_path, damage):
    manager, row, _, _ = make_manager(tmp_path)
    user = manager.output_root / manager.installation_folder(row);write_valid_config(user)
    checksum = row["package"]["archive_sha256"];(user / ".builtin-pack-sha256").write_text(checksum)
    manager.builtin_root = tmp_path / "builtin";builtin = manager.builtin_root / row["package"]["folder"]
    write_valid_config(builtin);(builtin / ".builtin-pack-sha256").write_text(checksum)
    if damage == "json": (user / "model.json").write_text("{")
    else: (user / ("idle.png" if damage == "image" else "meta.json")).unlink()
    assert not manager.has_valid_user_installation(row)
    status = manager.status("test");assert status["installed_location"] == "builtin" and status["installed"]


@pytest.mark.asyncio
async def test_optional_status_filesystem_queries_run_outside_event_loop(monkeypatch):
    from main_routers import pngtuber_router as router
    from types import SimpleNamespace
    main_thread = threading.get_ident();calls = []
    def entries(): calls.append(threading.get_ident());return [{"id":"test"}]
    def status(model_id): calls.append(threading.get_ident());return {"id":model_id}
    monkeypatch.setattr(router,"_optional_manager",lambda:SimpleNamespace(entries=entries,status=status))
    assert (await router.optional_pngtuber_models())["models"] == [{"id":"test"}]
    assert (await router.optional_pngtuber_status("test"))["model"] == {"id":"test"}
    assert calls and all(identity != main_thread for identity in calls)


@pytest.mark.asyncio
async def test_model_list_and_download_validation_run_off_event_loop(tmp_path, monkeypatch):
    from main_routers import pngtuber_router as router
    from types import SimpleNamespace
    main_thread = threading.get_ident(); calls = []
    def checked(result):
        def call(*args): calls.append(threading.get_ident()); return result
        return call
    row = {"id":"test", "package":{"folder":"test"}}
    manager = SimpleNamespace(entries=checked([row]),has_valid_user_installation=checked(True),start=checked(True),status=checked({"id":"test"}))
    monkeypatch.setattr(router,"_optional_manager",lambda:manager)
    monkeypatch.setattr(router,"get_config_manager",lambda:SimpleNamespace(ensure_pngtuber_directory=lambda:None,project_root=tmp_path,pngtuber_dir=tmp_path/"user"))
    monkeypatch.setattr(router,"_validate_local_mutation_request",lambda *a,**kw:None)
    await router.get_pngtuber_models()
    assert (await router.download_optional_pngtuber("test",None))["model"] == {"id":"test"}
    assert len(calls) == 2 and all(identity != main_thread for identity in calls)


@pytest.mark.parametrize("value", [None, [], "invalid", 42])
def test_remaining_nonobject_catalog_is_value_error(tmp_path, value):
    manager, _, _, _ = make_manager(tmp_path);manager.catalog.write_text(json.dumps(value))
    with pytest.raises(ValueError,match="catalog"):manager.entries()

@pytest.mark.parametrize("builtin", [False, True])
def test_remaining_corrupt_image_does_not_count_as_installed(tmp_path, builtin):
    manager,row,_,_ = make_manager(tmp_path)
    manager.start("test");result=wait(manager);assert result["installed"], result
    target=manager.output_root/manager.installation_folder(row)
    if builtin:
        import shutil
        manager.builtin_root=tmp_path/"builtin";shutil.copytree(target,manager.builtin_root/row["package"]["folder"])
    (target/"idle.png").write_bytes(b"")
    status=manager.status("test")
    assert status["installed"] is builtin
    if builtin:assert status["installed_location"] == "builtin"
    else:
        manager.start("test");result=wait(manager);assert result["installed"], result
        assert (target/"idle.png").stat().st_size > 0

@pytest.mark.parametrize("cancel",[False,True])
def test_remaining_cancelled_read_exception_keeps_cancellation(tmp_path,cancel):
    manager,_,_,_=make_manager(tmp_path);entered=threading.Event();release=threading.Event()
    class Broken(io.BytesIO):
        def read1(self,n):
            entered.set();assert release.wait(5);raise ConnectionError("broken transport")
    manager._open_url=lambda *a,**kw:Broken()
    manager.start("test");assert entered.wait(5)
    if cancel:assert manager.cancel("test")
    release.set();result=wait(manager)
    assert result["state"] == ("cancelled" if cancel else "failed")
    assert (result["error"] is None) is cancel


@pytest.mark.asyncio
@pytest.mark.parametrize("value",[None,[]])
async def test_remaining_bad_catalog_does_not_hide_local_models(tmp_path,monkeypatch,value):
    from types import SimpleNamespace
    from main_routers import pngtuber_router as router
    manager,_,_,_=make_manager(tmp_path);manager.catalog.write_text(json.dumps(value))
    config=SimpleNamespace(project_root=tmp_path,pngtuber_dir=tmp_path/"user",ensure_pngtuber_directory=lambda:None)
    write_valid_config(config.pngtuber_dir/"local")
    monkeypatch.setattr(router,"_optional_manager",lambda:manager);monkeypatch.setattr(router,"get_config_manager",lambda:config)
    response=await router.get_pngtuber_models();assert response.status_code==200
    assert [row["folder"] for row in json.loads(response.body)["models"]]==["local"]
