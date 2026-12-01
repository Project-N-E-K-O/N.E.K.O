from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
import threading
from types import SimpleNamespace

import httpx
import pytest

from plugin.plugins._shared.rapidocr import ocr_rapidocr_backend, rapidocr_support
from plugin.plugins._shared.rapidocr.ocr_rapidocr_backend import RapidOcrBackend
from plugin.plugins._shared.rapidocr.ocr_runtime_types import (
    _RAPIDOCR_RUNTIME_CACHE,
    _rapidocr_runtime_cache_key,
)


pytestmark = pytest.mark.plugin_unit


class _RapidOcrWithKwargs:
    captured_kwargs: dict[str, object] | None = None

    def __init__(self, config_path=None, **kwargs) -> None:
        del config_path
        type(self).captured_kwargs = dict(kwargs)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


def test_rapidocr_kwargs_resolve_configured_model_paths(tmp_path: Path) -> None:
    model_cache_dir = tmp_path / "RapidOCR" / "models"
    package_models_dir = tmp_path / "package" / "models"
    det_path = _touch(package_models_dir / "ch_PP-OCRv4_det_infer.onnx")
    cls_path = _touch(package_models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    rec_path = _touch(package_models_dir / "ch_PP-OCRv4_rec_infer.onnx")

    kwargs = rapidocr_support._build_runtime_constructor_kwargs(
        _RapidOcrWithKwargs,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv4",
        model_cache_dir=model_cache_dir,
        package_models_dir=package_models_dir,
    )

    assert kwargs == {
        "det_model_path": str(det_path),
        "cls_model_path": str(cls_path),
        "rec_model_path": str(rec_path),
        "engine_type": "onnxruntime",
    }


def test_shared_rapidocr_runtime_cache_key_includes_plugin_id() -> None:
    study_key = _rapidocr_runtime_cache_key(
        install_target_dir_raw=" C:/RapidOCR ",
        engine_type="ONNXRUNTIME",
        lang_type="CH",
        model_type="Mobile",
        ocr_version=" PP-OCRv5 ",
        plugin_id="study_companion",
    )
    other_key = _rapidocr_runtime_cache_key(
        install_target_dir_raw=" C:/RapidOCR ",
        engine_type="ONNXRUNTIME",
        lang_type="CH",
        model_type="Mobile",
        ocr_version=" PP-OCRv5 ",
        plugin_id="other_plugin",
    )

    assert study_key == (
        "study_companion",
        "C:/RapidOCR",
        "onnxruntime",
        "ch",
        "mobile",
        "PP-OCRv5",
    )
    assert other_key != study_key


def test_shared_rapidocr_backend_close_releases_plugin_scoped_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = object()
    install_target_dir = str(tmp_path / "RapidOCR")
    monkeypatch.setattr(
        "plugin.plugins._shared.rapidocr.ocr_rapidocr_backend.load_rapidocr_runtime",
        lambda **_kwargs: (runtime, {}),
    )
    backend = RapidOcrBackend(
        install_target_dir_raw=install_target_dir,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        plugin_id="study_companion",
    )
    second = RapidOcrBackend(
        install_target_dir_raw=install_target_dir,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        plugin_id="study_companion",
    )
    key = _rapidocr_runtime_cache_key(
        install_target_dir_raw=install_target_dir,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        plugin_id="study_companion",
    )

    assert backend._ensure_runtime() is runtime
    assert second._ensure_runtime() is runtime
    assert _RAPIDOCR_RUNTIME_CACHE[key][0] is runtime

    backend.close()

    assert _RAPIDOCR_RUNTIME_CACHE[key][0] is runtime

    second.close()

    assert key not in _RAPIDOCR_RUNTIME_CACHE


def test_shared_rapidocr_cache_acquire_is_atomic_with_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = object()
    install_target_dir = str(tmp_path / "RapidOCR")
    monkeypatch.setattr(
        ocr_rapidocr_backend,
        "load_rapidocr_runtime",
        lambda **_kwargs: (runtime, {}),
    )
    first = RapidOcrBackend(
        install_target_dir_raw=install_target_dir,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        plugin_id="study_companion",
    )
    second = RapidOcrBackend(
        install_target_dir_raw=install_target_dir,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        plugin_id="study_companion",
    )
    key = _rapidocr_runtime_cache_key(
        install_target_dir_raw=install_target_dir,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        plugin_id="study_companion",
    )
    assert first._ensure_runtime() is runtime

    acquire_started = threading.Event()
    release_acquire = threading.Event()
    close_completed = threading.Event()
    result: list[object] = []
    real_acquire = ocr_rapidocr_backend._acquire_rapidocr_runtime_cache

    def _blocking_acquire(cache_key) -> None:
        acquire_started.set()
        assert release_acquire.wait(timeout=2.0)
        real_acquire(cache_key)

    monkeypatch.setattr(
        ocr_rapidocr_backend,
        "_acquire_rapidocr_runtime_cache",
        _blocking_acquire,
    )
    ensure_thread = threading.Thread(target=lambda: result.append(second._ensure_runtime()))

    def _close_first() -> None:
        first.close()
        close_completed.set()

    close_thread = threading.Thread(target=_close_first)
    try:
        ensure_thread.start()
        assert acquire_started.wait(timeout=2.0)
        close_thread.start()
        assert not close_completed.wait(timeout=0.2)
        release_acquire.set()
        ensure_thread.join(timeout=2.0)
        close_thread.join(timeout=2.0)

        assert result == [runtime]
        assert close_completed.is_set()
        assert _RAPIDOCR_RUNTIME_CACHE[key][0] is runtime
    finally:
        release_acquire.set()
        ensure_thread.join(timeout=2.0)
        close_thread.join(timeout=2.0)
        second.close()


def test_default_rapidocr_install_target_rejects_path_traversal_plugin_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rapidocr_support, "is_windows_platform", lambda: True)
    monkeypatch.setattr(
        rapidocr_support,
        "get_config_manager",
        lambda: SimpleNamespace(app_docs_dir=tmp_path),
    )

    with pytest.raises(ValueError):
        rapidocr_support.default_rapidocr_install_target_raw("../study_companion")


def test_rapidocr_kwargs_prefers_user_model_cache(tmp_path: Path) -> None:
    model_cache_dir = tmp_path / "RapidOCR" / "models"
    package_models_dir = tmp_path / "package" / "models"
    user_det_path = _touch(model_cache_dir / "japan_PP-OCRv4_det_infer.onnx")
    user_rec_path = _touch(model_cache_dir / "japan_PP-OCRv4_rec_infer.onnx")
    package_cls_path = _touch(package_models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    _touch(package_models_dir / "japan_PP-OCRv4_det_infer.onnx")
    _touch(package_models_dir / "japan_PP-OCRv4_rec_infer.onnx")

    kwargs = rapidocr_support._build_runtime_constructor_kwargs(
        _RapidOcrWithKwargs,
        engine_type="onnxruntime",
        lang_type="japan",
        model_type="mobile",
        ocr_version="PP-OCRv4",
        model_cache_dir=model_cache_dir,
        package_models_dir=package_models_dir,
    )

    assert kwargs["det_model_path"] == str(user_det_path)
    assert kwargs["rec_model_path"] == str(user_rec_path)
    assert kwargs["cls_model_path"] == str(package_cls_path)


def test_rapidocr_kwargs_resolves_server_variant_filenames(tmp_path: Path) -> None:
    model_cache_dir = tmp_path / "RapidOCR" / "models"
    package_models_dir = tmp_path / "package" / "models"
    server_det_path = _touch(model_cache_dir / "ch_PP-OCRv4_det_server_infer.onnx")
    server_rec_path = _touch(model_cache_dir / "ch_PP-OCRv4_rec_server_infer.onnx")
    cls_path = _touch(package_models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    # Mobile variants exist alongside server ones to ensure model_type drives selection.
    _touch(package_models_dir / "ch_PP-OCRv4_det_infer.onnx")
    _touch(package_models_dir / "ch_PP-OCRv4_rec_infer.onnx")

    kwargs = rapidocr_support._build_runtime_constructor_kwargs(
        _RapidOcrWithKwargs,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv4",
        model_cache_dir=model_cache_dir,
        package_models_dir=package_models_dir,
    )

    assert kwargs == {
        "det_model_path": str(server_det_path),
        "rec_model_path": str(server_rec_path),
        "cls_model_path": str(cls_path),
        "engine_type": "onnxruntime",
    }


def test_rapidocr_kwargs_sets_ppocrv5_cls_image_shape(tmp_path: Path) -> None:
    model_cache_dir = tmp_path / "RapidOCR" / "models"
    package_models_dir = tmp_path / "package" / "models"
    det_path = _touch(model_cache_dir / "ch_PP-OCRv5_det_mobile.onnx")
    rec_path = _touch(model_cache_dir / "ch_PP-OCRv5_rec_mobile.onnx")
    cls_path = _touch(model_cache_dir / "ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx")

    kwargs = rapidocr_support._build_runtime_constructor_kwargs(
        _RapidOcrWithKwargs,
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv5",
        model_cache_dir=model_cache_dir,
        package_models_dir=package_models_dir,
    )

    assert kwargs == {
        "det_model_path": str(det_path),
        "rec_model_path": str(rec_path),
        "cls_model_path": str(cls_path),
        "cls_image_shape": [3, 80, 160],
        "engine_type": "onnxruntime",
    }


def test_rapidocr_kwargs_fails_when_registered_model_is_missing(tmp_path: Path) -> None:
    model_cache_dir = tmp_path / "RapidOCR" / "models"
    package_models_dir = tmp_path / "package" / "models"
    _touch(package_models_dir / "ch_PP-OCRv4_det_infer.onnx")
    _touch(package_models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    _touch(package_models_dir / "ch_PP-OCRv4_rec_infer.onnx")

    with pytest.raises(RuntimeError, match="PP-OCRv5/ch/mobile"):
        rapidocr_support._build_runtime_constructor_kwargs(
            _RapidOcrWithKwargs,
            engine_type="onnxruntime",
            lang_type="ch",
            model_type="mobile",
            ocr_version="PP-OCRv5",
            model_cache_dir=model_cache_dir,
            package_models_dir=package_models_dir,
        )


def test_required_rapidocr_model_files_defaults_to_bundled_ch(tmp_path: Path) -> None:
    files = rapidocr_support.required_rapidocr_model_files(
        install_target_dir_raw=str(tmp_path / "RapidOCR"),
        lang_type="",
        ocr_version="",
        plugin_id="galgame_plugin",
    )

    assert files == []


def test_inspect_rapidocr_installation_reports_modelscope_download_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        rapidocr_support.importlib.util,
        "find_spec",
        lambda _name: SimpleNamespace(origin=str(tmp_path / "rapidocr_onnxruntime" / "__init__.py")),
    )

    status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(tmp_path / "RapidOCR"),
        lang_type="en",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )

    assert status["detail"] == "missing_model_files"
    assert status["can_download_models"] is True
    assert "modelscope.cn" in status["model_download_source"]
    assert "baidu" not in status["model_download_source"].lower()


def test_load_rapidocr_runtime_uses_imported_package_models_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_target = tmp_path / "RapidOCR"
    bundled_package_dir = tmp_path / "bundled" / "rapidocr_onnxruntime"
    _touch(bundled_package_dir / "__init__.py")
    det_path = _touch(bundled_package_dir / "models" / "ch_PP-OCRv4_det_infer.onnx")
    cls_path = _touch(bundled_package_dir / "models" / "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    rec_path = _touch(bundled_package_dir / "models" / "ch_PP-OCRv4_rec_infer.onnx")
    _RapidOcrWithKwargs.captured_kwargs = None

    monkeypatch.setattr(
        rapidocr_support.importlib,
        "import_module",
        lambda name: SimpleNamespace(
            RapidOCR=_RapidOcrWithKwargs,
            __file__=str(bundled_package_dir / "__init__.py"),
        ),
    )
    monkeypatch.setattr(rapidocr_support, "_onnxruntime_intra_op_thread_cap", lambda _limit: nullcontext())

    runtime, metadata = rapidocr_support.load_rapidocr_runtime(
        install_target_dir_raw=str(install_target),
        engine_type="onnxruntime",
        lang_type="ch",
        model_type="mobile",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
    )

    assert isinstance(runtime, _RapidOcrWithKwargs)
    assert _RapidOcrWithKwargs.captured_kwargs == {
        "det_model_path": str(det_path),
        "cls_model_path": str(cls_path),
        "rec_model_path": str(rec_path),
        "engine_type": "onnxruntime",
    }
    assert metadata["detected_path"] == str(bundled_package_dir.resolve())
    assert metadata["selected_model"] == "PP-OCRv4/ch/mobile"


@pytest.mark.asyncio
async def test_download_rapidocr_models_uses_modelscope_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_target = tmp_path / "RapidOCR"
    expected_files = rapidocr_support.required_rapidocr_model_files(
        install_target_dir_raw=str(install_target),
        lang_type="en",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
    )
    file_bytes = {spec["name"]: spec["name"].encode("utf-8") for spec in expected_files}
    for spec in expected_files:
        spec["sha256"] = ""
    monkeypatch.setattr(
        rapidocr_support,
        "required_rapidocr_model_files",
        lambda **_kwargs: [dict(spec) for spec in expected_files],
    )
    monkeypatch.setattr(rapidocr_support, "_verify_model_sha256", lambda *_args, **_kwargs: None)

    requested_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        name = Path(request.url.path).name
        assert "modelscope.cn" in request.url.host
        return httpx.Response(200, content=file_bytes[name])

    class _PatchedAsyncClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(_handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(rapidocr_support.httpx, "AsyncClient", _PatchedAsyncClient)

    result = await rapidocr_support.download_rapidocr_models(
        logger=SimpleNamespace(warning=lambda *args, **kwargs: None),
        install_target_dir_raw=str(install_target),
        lang_type="en",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
    )

    assert sorted(result["downloaded"]) == sorted(file_bytes)
    assert result["source"] == "modelscope"
    assert set(result["sources"].values()) == {"modelscope"}
    assert "fallback_used" not in result
    assert "baidu_error" not in result
    assert requested_urls == [spec["url"] for spec in expected_files]
    for name, content in file_bytes.items():
        assert (install_target / "models" / name).read_bytes() == content


@pytest.mark.asyncio
async def test_download_rapidocr_models_warns_when_task_id_has_no_state_updater(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_target = tmp_path / "RapidOCR"
    monkeypatch.setattr(
        rapidocr_support,
        "required_rapidocr_model_files",
        lambda **_kwargs: [],
    )
    warnings: list[str] = []

    result = await rapidocr_support.download_rapidocr_models(
        logger=SimpleNamespace(warning=lambda message, *args, **kwargs: warnings.append(str(message))),
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
        task_id="run-without-state-updater",
    )

    assert result["skipped_bundled"] is True
    assert any("no install state updater" in message for message in warnings)


@pytest.mark.asyncio
async def test_download_rapidocr_models_keeps_going_when_state_updater_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_target = tmp_path / "RapidOCR"
    monkeypatch.setattr(
        rapidocr_support,
        "required_rapidocr_model_files",
        lambda **_kwargs: [],
    )
    warnings: list[str] = []

    def _failing_state_updater(*_args, **_kwargs):
        raise RuntimeError("state store unavailable")

    result = await rapidocr_support.download_rapidocr_models(
        logger=SimpleNamespace(warning=lambda message, *args, **kwargs: warnings.append(str(message))),
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
        task_id="run-with-failing-state-updater",
        install_state_updater=_failing_state_updater,
    )

    assert result["skipped_bundled"] is True
    assert any("install state update failed" in message for message in warnings)


@pytest.mark.asyncio
async def test_download_rapidocr_models_reports_modelscope_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_target = tmp_path / "RapidOCR"
    expected_files = rapidocr_support.required_rapidocr_model_files(
        install_target_dir_raw=str(install_target),
        lang_type="en",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
    )
    file_bytes = {spec["name"]: f"modelscope:{spec['name']}".encode("utf-8") for spec in expected_files}
    for spec in expected_files:
        spec["sha256"] = ""
    monkeypatch.setattr(
        rapidocr_support,
        "required_rapidocr_model_files",
        lambda **_kwargs: [dict(spec) for spec in expected_files],
    )
    monkeypatch.setattr(rapidocr_support, "_verify_model_sha256", lambda *_args, **_kwargs: None)

    requested_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        name = Path(request.url.path).name
        assert name in file_bytes
        assert "modelscope.cn" in request.url.host
        return httpx.Response(503, content=b"unavailable")

    class _PatchedAsyncClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(_handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(rapidocr_support.httpx, "AsyncClient", _PatchedAsyncClient)

    with pytest.raises(RuntimeError) as exc_info:
        await rapidocr_support.download_rapidocr_models(
            logger=SimpleNamespace(warning=lambda *args, **kwargs: None),
            install_target_dir_raw=str(install_target),
            lang_type="en",
            ocr_version="PP-OCRv4",
            plugin_id="galgame_plugin",
        )

    assert "ModelScope" in str(exc_info.value)
    assert "Baidu" not in str(exc_info.value)
    assert requested_urls == [expected_files[0]["url"]]


def test_verify_model_sha256_rejects_empty_and_malformed_checksums(tmp_path: Path) -> None:
    from plugin.plugins._shared.rapidocr import _inspect_download

    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"fake-onnx-weights")

    with pytest.raises(RuntimeError, match=r"(?i)expected sha256"):
        _inspect_download._verify_model_sha256(model_path, "")
    assert not model_path.exists()

    model_path.write_bytes(b"fake-onnx-weights")
    with pytest.raises(RuntimeError, match=r"(?i)expected sha256"):
        _inspect_download._verify_model_sha256(model_path, "not-a-valid-sha256")
    assert not model_path.exists()


def test_server_model_download_fails_closed_while_cached_paths_resolve(tmp_path: Path) -> None:
    from plugin.plugins._shared.rapidocr import _model_registry

    with pytest.raises(ValueError, match=r"(?i)sha-?256|checksum|server"):
        _model_registry.required_rapidocr_model_files(
            lang_type="ch",
            model_type="server",
            ocr_version="PP-OCRv5",
            install_target_dir_raw="",
            plugin_id="galgame",
        )

    cache_dir = tmp_path / "models"
    server_det = _touch(cache_dir / "ch_PP-OCRv4_det_server_infer.onnx")
    cls_path = _touch(cache_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")
    server_rec = _touch(cache_dir / "ch_PP-OCRv4_rec_server_infer.onnx")

    resolved = _model_registry._resolve_rapidocr_model_paths(
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv4",
        model_cache_dir=cache_dir,
        package_models_dir=tmp_path / "pkg",
    )
    assert resolved == (str(server_det), str(cls_path), str(server_rec))


def test_inspect_rapidocr_installation_handles_server_model_type_cached_and_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_target = tmp_path / "RapidOCR"
    monkeypatch.setattr(
        rapidocr_support.importlib.util,
        "find_spec",
        lambda _name: SimpleNamespace(origin=str(tmp_path / "rapidocr_onnxruntime" / "__init__.py")),
    )

    missing_status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv5",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert missing_status["detail"] == "missing_model_files"
    assert missing_status["installed"] is False
    assert missing_status["can_download_models"] is False
    assert len(missing_status["missing_model_files"]) == 3

    cache_dir = install_target / "models"
    _touch(cache_dir / "ch_PP-OCRv5_det_server.onnx")
    _touch(cache_dir / "ch_PP-OCRv5_rec_server.onnx")
    _touch(cache_dir / "ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx")

    installed_status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv5",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert installed_status["detail"] == "installed"
    assert installed_status["installed"] is True
    assert installed_status["can_download_models"] is False
    assert installed_status["missing_model_files"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ocr_version", ["PP-OCRv4", "PP-OCRv5"])
async def test_download_rapidocr_models_refuses_server_model_type(
    tmp_path: Path,
    ocr_version: str,
) -> None:
    with pytest.raises(ValueError, match=r"(?i)server|sha-?256"):
        await rapidocr_support.download_rapidocr_models(
            logger=SimpleNamespace(warning=lambda *args, **kwargs: None),
            install_target_dir_raw=str(tmp_path / "RapidOCR"),
            lang_type="ch",
            model_type="server",
            ocr_version=ocr_version,
            plugin_id="galgame_plugin",
        )


def test_inspect_rapidocr_ppocrv4_ch_server_missing_when_only_bundled_mobile_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pkg_dir = tmp_path / "rapidocr_onnxruntime"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    models_dir = pkg_dir / "models"
    _touch(models_dir / "ch_PP-OCRv4_det_infer.onnx")
    _touch(models_dir / "ch_PP-OCRv4_rec_infer.onnx")
    _touch(models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")

    monkeypatch.setattr(
        rapidocr_support.importlib.util,
        "find_spec",
        lambda _name: SimpleNamespace(origin=str(pkg_dir / "__init__.py")),
    )

    status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(tmp_path / "RapidOCR"),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv4",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert status["detail"] == "missing_model_files"
    assert status["installed"] is False
    assert status["can_download_models"] is False
    missing_kinds = {item["kind"] for item in status["missing_model_files"]}
    assert missing_kinds == {"det", "rec"}


def test_resolve_rapidocr_server_ignores_cached_mobile_models(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.plugins._shared.rapidocr import _model_registry

    install_target = tmp_path / "RapidOCR"
    cache_dir = install_target / "models"
    _touch(cache_dir / "ch_PP-OCRv5_det_mobile.onnx")
    _touch(cache_dir / "ch_PP-OCRv5_rec_mobile.onnx")
    cls_path = _touch(cache_dir / "ch_PP-LCNet_x0_25_textline_ori_cls_mobile.onnx")

    monkeypatch.setattr(
        rapidocr_support.importlib.util,
        "find_spec",
        lambda _name: SimpleNamespace(origin=str(tmp_path / "rapidocr_onnxruntime" / "__init__.py")),
    )

    resolved_missing = _model_registry._resolve_rapidocr_model_paths(
        model_cache_dir=cache_dir,
        package_models_dir=None,
        lang_type="ch",
        ocr_version="PP-OCRv5",
        model_type="server",
    )
    assert resolved_missing == (None, str(cls_path), None)

    missing_status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv5",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert missing_status["detail"] == "missing_model_files"
    assert {item["kind"] for item in missing_status["missing_model_files"]} == {"det", "rec"}

    server_det = _touch(cache_dir / "ch_PP-OCRv5_det_server.onnx")
    server_rec = _touch(cache_dir / "ch_PP-OCRv5_rec_server.onnx")
    resolved_server = _model_registry._resolve_rapidocr_model_paths(
        model_cache_dir=cache_dir,
        package_models_dir=None,
        lang_type="ch",
        ocr_version="PP-OCRv5",
        model_type="server",
    )
    assert resolved_server == (str(server_det), str(cls_path), str(server_rec))

    installed_status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv5",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert installed_status["detail"] == "installed"
    assert installed_status["missing_model_files"] == []


def test_build_runtime_kwargs_ppocrv4_ch_server_fails_closed_when_only_mobile_present(
    tmp_path: Path,
) -> None:
    package_models_dir = tmp_path / "package" / "models"
    _touch(package_models_dir / "ch_PP-OCRv4_det_infer.onnx")
    _touch(package_models_dir / "ch_PP-OCRv4_rec_infer.onnx")
    _touch(package_models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx")

    with pytest.raises(RuntimeError, match="PP-OCRv4/ch/server"):
        rapidocr_support._build_runtime_constructor_kwargs(
            _RapidOcrWithKwargs,
            engine_type="onnxruntime",
            lang_type="ch",
            model_type="server",
            ocr_version="PP-OCRv4",
            model_cache_dir=tmp_path / "RapidOCR" / "models",
            package_models_dir=package_models_dir,
        )


def test_inspect_legacy_rapidocr_missing_server_models_reports_missing_model_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.plugins._shared.rapidocr import _runtime as rapidocr_runtime

    install_target = tmp_path / "RapidOCR"
    legacy_pkg = install_target / "runtime" / "site-packages" / "rapidocr_onnxruntime"
    legacy_pkg.mkdir(parents=True, exist_ok=True)
    (legacy_pkg / "__init__.py").write_text("class RapidOCR:\n    def __init__(self, **kwargs): pass\n", encoding="utf-8")

    monkeypatch.setattr(rapidocr_support.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(
        rapidocr_runtime,
        "importlib",
        SimpleNamespace(
            invalidate_caches=lambda: None,
            import_module=lambda _name: SimpleNamespace(
                __file__=str(legacy_pkg / "__init__.py"),
                RapidOCR=_RapidOcrWithKwargs,
            ),
            util=rapidocr_support.importlib.util,
        ),
    )

    status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv5",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert status["detail"] == "missing_model_files"
    assert status["installed"] is False
    assert status["can_download_models"] is False
    assert {item["kind"] for item in status["missing_model_files"]} == {"det", "rec", "cls"}
    assert "mobile" in status["runtime_error"]

    # Real import/runtime errors in legacy mode still classify as broken_runtime.
    def _broken_import(_name: str):
        raise ImportError("missing onnxruntime dll")

    monkeypatch.setattr(
        rapidocr_runtime,
        "importlib",
        SimpleNamespace(
            invalidate_caches=lambda: None,
            import_module=_broken_import,
            util=rapidocr_support.importlib.util,
        ),
    )
    broken_status = rapidocr_support.inspect_rapidocr_installation(
        install_target_dir_raw=str(install_target),
        lang_type="ch",
        model_type="server",
        ocr_version="PP-OCRv5",
        plugin_id="galgame_plugin",
        platform_fn=lambda: True,
    )
    assert broken_status["detail"] == "broken_runtime"
    assert broken_status["installed"] is False
    assert "missing onnxruntime dll" in broken_status["runtime_error"]
