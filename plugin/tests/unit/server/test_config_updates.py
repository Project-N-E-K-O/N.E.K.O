from __future__ import annotations

from contextlib import contextmanager
import threading
from pathlib import Path
from typing import BinaryIO, Iterator

import pytest
from fastapi import HTTPException

from plugin.server.infrastructure import config_updates as module
from plugin.server.infrastructure.config_protected import strip_manifest_only_sections


@pytest.mark.plugin_unit
def test_strip_manifest_only_sections_drops_plugin_and_permissions_but_keeps_plugin_runtime() -> None:
    raw = {
        "plugin": {"id": "demo", "entry": "plugin.main:Main"},
        "permissions": {"ask": {}},
        "plugin_runtime": {"timeout": 30, "priority": 1},
        "runtime": {"enabled": True},
    }

    purified = strip_manifest_only_sections(raw)

    assert "plugin" not in purified
    assert "permissions" not in purified
    assert purified["plugin_runtime"] == {"timeout": 30, "priority": 1}
    assert purified["runtime"] == {"enabled": True}


@pytest.mark.plugin_unit
def test_update_plugin_config_validates_protected_fields_against_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path = tmp_path / "installed" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("[plugin]\nid='demo'\nentry='plugin.main:Main'\n", encoding="utf-8")
    config_path = tmp_path / "runtime" / "plugin.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("[runtime]\nenabled=true\n", encoding="utf-8")

    manifest_config = {"plugin": {"id": "demo", "entry": "plugin.main:Main"}}
    current_config = {"runtime": {"enabled": True}}
    merged_config = {"runtime": {"enabled": False}}

    captured: dict[str, object] = {}

    monkeypatch.setattr(module, "get_plugin_update_lock", lambda plugin_id: threading.Lock())
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest_path)
    monkeypatch.setattr(module, "load_toml_from_file", lambda path: manifest_config)
    monkeypatch.setattr(module, "ensure_plugin_runtime_config", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "load_toml_from_stream", lambda stream, context: current_config)
    monkeypatch.setattr(module, "deep_merge", lambda base, updates: merged_config)

    def _capture_validate(*, manifest_config: dict[str, object], new_config: dict[str, object]) -> None:
        captured["manifest"] = manifest_config
        captured["new"] = new_config

    monkeypatch.setattr(module, "validate_protected_fields_unchanged", _capture_validate)
    monkeypatch.setattr(module, "dump_toml_bytes", lambda payload: b"ok")
    monkeypatch.setattr(module, "atomic_write_bytes", lambda **kwargs: None)
    monkeypatch.setattr(module, "load_plugin_config", lambda plugin_id: {"config": merged_config})

    result = module.update_plugin_config("demo", {"runtime": {"enabled": False}})

    assert result["success"] is True
    assert captured["manifest"] == manifest_config
    assert captured["new"] == {"runtime": {"enabled": False}}


@pytest.mark.plugin_unit
def test_update_plugin_config_strips_plugin_and_permissions_but_keeps_plugin_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path = tmp_path / "installed" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("[plugin]\nid='demo'\nentry='plugin.main:Main'\n", encoding="utf-8")
    config_path = tmp_path / "runtime" / "plugin.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        "[plugin]\nid='demo'\nentry='plugin.main:Main'\n[runtime]\nenabled=true\n",
        encoding="utf-8",
    )
    written: dict[str, object] = {}

    monkeypatch.setattr(module, "get_plugin_update_lock", lambda plugin_id: threading.Lock())
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest_path)
    monkeypatch.setattr(module, "ensure_plugin_runtime_config", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "dump_toml_bytes", lambda payload: written.setdefault("payload", payload) and b"ok")
    monkeypatch.setattr(module, "atomic_write_bytes", lambda **kwargs: None)
    monkeypatch.setattr(module, "load_plugin_config", lambda plugin_id: {"config": {}})

    module.update_plugin_config(
        "demo",
        {
            "plugin": {"name": "ignored"},
            "plugin_runtime": {"timeout": 42},
            "runtime": {"enabled": False},
            "permissions": {"ask": {}},
        },
    )

    assert written["payload"] == {
        "plugin_runtime": {"timeout": 42},
        "runtime": {"enabled": False},
    }


@pytest.mark.plugin_unit
def test_update_plugin_config_atomic_write_after_file_lock_released(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "installed" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("[plugin]\nid='demo'\nentry='plugin.main:Main'\n", encoding="utf-8")
    config_path = tmp_path / "plugin.toml"
    config_path.write_text("[runtime]\nenabled=true\n", encoding="utf-8")

    current_config = {"runtime": {"enabled": True}}
    merged_config = {"runtime": {"enabled": False}}
    write_lock_path = config_path.with_name(f"{config_path.name}.lock")
    state: dict[str, object] = {
        "target_locked": False,
        "write_locked": False,
        "target_stream": None,
    }

    @contextmanager
    def _file_lock(stream: BinaryIO) -> Iterator[None]:
        stream_path = Path(stream.name)
        if stream_path == write_lock_path:
            state["write_locked"] = True
            try:
                yield
            finally:
                state["write_locked"] = False
            return
        assert stream_path == config_path
        state["target_locked"] = True
        state["target_stream"] = stream
        try:
            yield
        finally:
            state["target_locked"] = False

    def _atomic_write_bytes(**kwargs: object) -> None:
        stream = state["target_stream"]
        assert state["target_locked"] is False
        assert state["write_locked"] is True
        assert stream is not None
        assert getattr(stream, "closed") is True

    monkeypatch.setattr(module, "get_plugin_update_lock", lambda plugin_id: threading.Lock())
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest_path)
    monkeypatch.setattr(module, "ensure_plugin_runtime_config", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "file_lock", _file_lock)
    monkeypatch.setattr("plugin.server.infrastructure.config_locking.file_lock", _file_lock)
    monkeypatch.setattr(module, "load_toml_from_stream", lambda stream, context: current_config)
    monkeypatch.setattr(module, "deep_merge", lambda base, updates: merged_config)
    monkeypatch.setattr(module, "dump_toml_bytes", lambda payload: b"ok")
    monkeypatch.setattr(module, "atomic_write_bytes", _atomic_write_bytes)
    monkeypatch.setattr(module, "load_plugin_config", lambda plugin_id: {"config": merged_config})

    result = module.update_plugin_config("demo", {"runtime": {"enabled": False}})

    assert result["success"] is True


@pytest.mark.plugin_unit
def test_replace_plugin_config_atomic_write_after_file_lock_released(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "installed" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("[plugin]\nid='demo'\nentry='plugin.main:Main'\n", encoding="utf-8")
    config_path = tmp_path / "plugin.toml"
    config_path.write_text("[runtime]\nenabled=true\n", encoding="utf-8")

    replacement = {
        "plugin": {"id": "demo", "entry": "plugin.main:Main"},
        "plugin_runtime": {"timeout": 15},
        "permissions": {"ask": {}},
        "runtime": {"enabled": False},
    }
    write_lock_path = config_path.with_name(f"{config_path.name}.lock")
    state: dict[str, object] = {
        "target_locked": False,
        "write_locked": False,
        "target_stream": None,
        "serialized": None,
    }

    @contextmanager
    def _file_lock(stream: BinaryIO) -> Iterator[None]:
        stream_path = Path(stream.name)
        if stream_path == write_lock_path:
            state["write_locked"] = True
            try:
                yield
            finally:
                state["write_locked"] = False
            return
        assert stream_path == config_path
        state["target_locked"] = True
        state["target_stream"] = stream
        try:
            yield
        finally:
            state["target_locked"] = False

    def _atomic_write_bytes(**kwargs: object) -> None:
        stream = state["target_stream"]
        assert state["target_locked"] is False
        assert state["write_locked"] is True
        assert stream is not None
        assert getattr(stream, "closed") is True

    monkeypatch.setattr(module, "get_plugin_update_lock", lambda plugin_id: threading.Lock())
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest_path)
    monkeypatch.setattr(module, "ensure_plugin_runtime_config", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "file_lock", _file_lock)
    monkeypatch.setattr("plugin.server.infrastructure.config_locking.file_lock", _file_lock)
    monkeypatch.setattr(
        module,
        "dump_toml_bytes",
        lambda payload: state.__setitem__("serialized", payload) or b"ok",
    )
    monkeypatch.setattr(module, "atomic_write_bytes", _atomic_write_bytes)
    monkeypatch.setattr(module, "load_plugin_config", lambda plugin_id: {"config": replacement})

    result = module.replace_plugin_config("demo", replacement)

    assert result["success"] is True
    assert state["serialized"] == {
        "plugin_runtime": {"timeout": 15},
        "runtime": {"enabled": False},
    }


@pytest.mark.plugin_unit
def test_update_plugin_config_toml_rejects_none() -> None:
    with pytest.raises(HTTPException) as exc_info:
        module.update_plugin_config_toml("demo", None)  # type: ignore[arg-type]

    assert exc_info.value.status_code == 400


@pytest.mark.plugin_unit
def test_update_plugin_config_toml_strips_manifest_sections_and_validates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import tomllib

    manifest_path = tmp_path / "installed" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("[plugin]\nid='demo'\nentry='plugin.main:Main'\n", encoding="utf-8")
    config_path = tmp_path / "plugin.toml"
    config_path.write_text("[runtime]\nenabled=true\n", encoding="utf-8")

    toml_text = (
        "[plugin]\nid='demo'\nentry='plugin.main:Main'\n"
        "[permissions]\nask=true\n"
        "[plugin_runtime]\ntimeout=25\n"
        "[runtime]\nenabled=false\n"
    )
    updated_config = {"plugin": {"id": "demo", "entry": "plugin.main:Main"}, "runtime": {"enabled": False}}
    write_lock_path = config_path.with_name(f"{config_path.name}.lock")
    state: dict[str, object] = {
        "target_locked": False,
        "write_locked": False,
        "target_stream": None,
        "written_bytes": None,
    }

    @contextmanager
    def _file_lock(stream: BinaryIO) -> Iterator[None]:
        stream_path = Path(stream.name)
        if stream_path == write_lock_path:
            state["write_locked"] = True
            try:
                yield
            finally:
                state["write_locked"] = False
            return
        assert stream_path == config_path
        state["target_locked"] = True
        state["target_stream"] = stream
        try:
            yield
        finally:
            state["target_locked"] = False

    def _atomic_write_bytes(**kwargs: object) -> None:
        stream = state["target_stream"]
        assert state["target_locked"] is False
        assert state["write_locked"] is True
        assert stream is not None
        assert getattr(stream, "closed") is True
        state["written_bytes"] = kwargs["payload"]

    monkeypatch.setattr(module, "get_plugin_update_lock", lambda plugin_id: threading.Lock())
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest_path)
    monkeypatch.setattr(module, "ensure_plugin_runtime_config", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "file_lock", _file_lock)
    monkeypatch.setattr("plugin.server.infrastructure.config_locking.file_lock", _file_lock)
    monkeypatch.setattr(module, "atomic_write_bytes", _atomic_write_bytes)
    monkeypatch.setattr(module, "load_plugin_config", lambda plugin_id: {"config": updated_config})

    result = module.update_plugin_config_toml("demo", toml_text)

    assert result["success"] is True
    assert isinstance(state["written_bytes"], bytes)
    persisted = tomllib.loads(state["written_bytes"].decode("utf-8"))
    assert persisted == {"plugin_runtime": {"timeout": 25}, "runtime": {"enabled": False}}

    # Also verify validate_config_updates runs on raw TOML writes (e.g., invalid author email).
    with pytest.raises(HTTPException) as bad_email_exc:
        module.update_plugin_config_toml(
            "demo",
            "[plugin]\n[plugin.author]\nemail='not-an-email'\n[runtime]\nenabled=true\n",
        )
    assert bad_email_exc.value.status_code == 400


@pytest.mark.plugin_unit
def test_update_plugin_config_open_failure_reports_path_and_stage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "installed" / "plugin.toml"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text("[plugin]\nid='demo'\nentry='plugin.main:Main'\n", encoding="utf-8")
    config_path = tmp_path / "missing" / "plugin.toml"

    monkeypatch.setattr(module, "get_plugin_update_lock", lambda plugin_id: threading.Lock())
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest_path)
    monkeypatch.setattr(module, "ensure_plugin_runtime_config", lambda plugin_id: config_path)

    with pytest.raises(HTTPException) as exc_info:
        module.update_plugin_config("demo", {"runtime": {"enabled": False}})

    detail = str(exc_info.value.detail)
    assert exc_info.value.status_code == 500
    assert str(config_path) in detail
    assert "while open" in detail
    assert "FileNotFoundError" in detail
