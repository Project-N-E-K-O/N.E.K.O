from __future__ import annotations

from pathlib import Path

import pytest

from plugin.core import host as host_module
from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.server.application.plugins.installation_transactions import (
    ReplacePluginError,
    replace_plugin,
)
from plugin.server.application.plugins.installation_transactions import (
    replace as replace_transaction,
)
from plugin.server.application.plugins.installation_transactions.replace import (
    _plugin_is_running as plugin_is_running,
)
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionRequest,
    PluginInstallationTransaction,
)
from plugin.server.infrastructure.config_profiles import load_profiles_cfg_from_file

pytestmark = pytest.mark.plugin_unit
OLD_PLUGIN_MANIFEST = '[plugin]\nid = "demo"\nversion = 1\n'
NEW_PLUGIN_MANIFEST = '[plugin]\nid = "demo"\nversion = 2\n'


@pytest.fixture(autouse=True)
def _default_replacement_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def not_running(_plugin_id: str) -> bool:
        return False

    async def no_op(_plugin_id: str) -> None:
        return None

    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(tmp_path / "plugins"))
    monkeypatch.setattr(replace_transaction, "_plugin_is_running", not_running)
    monkeypatch.setattr(replace_transaction, "_stop_plugin", no_op)
    monkeypatch.setattr(replace_transaction, "_start_plugin", no_op)


async def _async_none() -> None:
    return None


async def _async_false() -> bool:
    return False


async def _async_true() -> bool:
    return True


async def _record(events: list[str], value: str) -> None:
    events.append(value)


@pytest.mark.asyncio
async def test_replace_plugin_replaces_only_payload_and_preserves_external_user_state(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "vendor").mkdir()
    (target / "vendor" / "dependency.txt").write_text("old", encoding="utf-8")

    storage_root = tmp_path / "state"
    state_root = storage_root / "plugins" / "demo"
    expected_state = {
        state_root / "config" / "plugin.toml": "user_config = true\n",
        state_root / "data" / "database.txt": "user data\n",
        state_root / "cache" / "cached.txt": "cache data\n",
    }
    for path, content in expected_state.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (target / "vendor").mkdir()
        (target / "vendor" / "dependency.txt").write_text("new", encoding="utf-8")
        return {"installed": True}

    result = await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=storage_root),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert (target / "plugin.toml").read_text(encoding="utf-8") == NEW_PLUGIN_MANIFEST
    assert (target / "vendor" / "dependency.txt").read_text(encoding="utf-8") == "new"
    for path, content in expected_state.items():
        assert path.read_text(encoding="utf-8") == content


@pytest.mark.asyncio
async def test_replace_plugin_invalidates_module_cache_before_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    events: list[str] = []

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    def evict(plugin_id: str) -> None:
        events.append(f"evict:{plugin_id}")

    monkeypatch.setattr(host_module, "evict_cached_plugin_modules", evict)
    monkeypatch.setattr(
        replace_transaction,
        "_plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replace_transaction,
        "_stop_plugin",
        lambda plugin_id: _record(events, f"stop:{plugin_id}"),
    )
    monkeypatch.setattr(
        replace_transaction,
        "_start_plugin",
        lambda plugin_id: _record(events, f"start:{plugin_id}"),
    )

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert events == ["stop:demo", "evict:demo", "start:demo"]


@pytest.mark.asyncio
async def test_replace_plugin_rejects_shared_identity_mismatch_before_channel_validation(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    channel_validation_called = False

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(
            '[plugin]\nid = "other"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        return {"installed": True}

    async def validate_channel_specific() -> None:
        nonlocal channel_validation_called
        channel_validation_called = True

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=validate_channel_specific,
        )

    assert exc_info.value.stage == "validate"
    assert exc_info.value.rollback_status == "completed"
    assert channel_validation_called is False
    assert 'id = "demo"' in (target / "plugin.toml").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_replace_plugin_rolls_back_new_payload_missing_plugin_table(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    channel_validation_called = False

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    async def validate_channel_specific() -> None:
        nonlocal channel_validation_called
        channel_validation_called = True

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=validate_channel_specific,
        )

    assert exc_info.value.stage == "validate"
    assert exc_info.value.rollback_status == "completed"
    assert channel_validation_called is False
    assert (target / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_replace_plugin_invalidates_new_cache_before_rollback_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    events: list[str] = []
    start_attempts = 0

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    async def start(plugin_id: str) -> None:
        nonlocal start_attempts
        start_attempts += 1
        events.append(f"start:{plugin_id}")
        if start_attempts == 1:
            raise RuntimeError("replacement failed to start")

    def evict(plugin_id: str) -> None:
        events.append(f"evict:{plugin_id}")

    monkeypatch.setattr(host_module, "evict_cached_plugin_modules", evict)
    monkeypatch.setattr(
        replace_transaction,
        "_plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replace_transaction,
        "_stop_plugin",
        lambda plugin_id: _record(events, f"stop:{plugin_id}"),
    )
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)

    with pytest.raises(ReplacePluginError, match="restart"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    assert events == [
        "stop:demo",
        "evict:demo",
        "start:demo",
        "evict:demo",
        "start:demo",
    ]
    assert (target / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_replace_plugin_migrates_manifest_adjacent_user_profiles_to_state_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage_root = tmp_path / "state"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "profiles.toml").write_text(
        "[config_profiles]\nactive = 'dev'\n[config_profiles.files]\ndev = 'profiles/dev.toml'\n",
        encoding="utf-8",
    )
    (target / "profiles").mkdir()
    (target / "profiles" / "dev.toml").write_text(
        "[feature]\nenabled = true\n",
        encoding="utf-8",
    )

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    layout = resolve_plugin_layout("demo", target, storage_root=storage_root)
    await replace_plugin(
        layout=layout,
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert (target / "plugin.toml").read_text(encoding="utf-8") == NEW_PLUGIN_MANIFEST
    assert not (target / "profiles.toml").exists()
    assert not (target / "profiles").exists()
    assert load_profiles_cfg_from_file("demo", layout.config_path) == {
        "active": "dev",
        "files": {"dev": "profiles/dev.toml"},
    }


@pytest.mark.asyncio
async def test_replace_plugin_initializes_runtime_config_from_old_payload_before_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage_root = tmp_path / "state"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    old_manifest = (
        "[plugin]\n"
        'id = "demo"\n'
        'version = "1.0.0"\n'
        'entry = "plugins.demo:Demo"\n'
        "\n[demo]\n"
        'message = "user value"\n'
    )
    (target / "plugin.toml").write_text(old_manifest, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(
            "[plugin]\n"
            'id = "demo"\n'
            'version = "2.0.0"\n'
            'entry = "plugins.demo:Demo"\n',
            encoding="utf-8",
        )
        return {"installed": True}

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=storage_root),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    runtime_config = storage_root / "plugins" / "demo" / "config" / "plugin.toml"
    runtime_text = runtime_config.read_text(encoding="utf-8")
    assert "[demo]" in runtime_text
    assert 'message = "user value"' in runtime_text
    assert "[plugin]" not in runtime_text


@pytest.mark.asyncio
async def test_replace_plugin_rejects_invalid_preserve_target_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    storage_root = tmp_path / "state"
    events: list[str] = []

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return True

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)

    with pytest.raises(ValueError, match="preserve targets"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=storage_root),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            preserve_targets=(tmp_path / "not-a-replacement-target",),
        )

    assert events == []
    assert not storage_root.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("target_kind", ["duplicate", "nested"])
async def test_replace_plugin_rejects_overlapping_targets_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_kind: str,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    additional_target = target if target_kind == "duplicate" else target / "profiles"
    events: list[str] = []

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return False

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)

    with pytest.raises(ValueError, match="distinct and non-overlapping"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            additional_targets=(additional_target,),
        )

    assert events == []
    assert (target / "plugin.toml").is_file()


@pytest.mark.asyncio
async def test_replace_plugin_rejects_persistent_state_target_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "plugins"
    target = state_root / "demo"
    target.mkdir(parents=True)
    state_db = target / "data" / "study.db"
    state_db.parent.mkdir()
    state_db.write_bytes(b"state")
    events: list[str] = []
    monkeypatch.setattr(replace_transaction, "get_plugin_state_root", lambda: state_root)

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return False

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)

    with pytest.raises(ValueError, match="persistent state paths"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
        )

    assert events == []
    assert state_db.read_bytes() == b"state"


@pytest.mark.asyncio
async def test_replace_plugin_uses_layout_state_root_for_custom_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "installed" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    storage_root = tmp_path / "custom-state"
    plugin_state = storage_root / "plugins" / "demo"
    state_db = plugin_state / "data" / "study.db"
    state_db.parent.mkdir(parents=True)
    state_db.write_bytes(b"state")
    events: list[str] = []
    monkeypatch.setattr(
        replace_transaction,
        "get_plugin_state_root",
        lambda: tmp_path / "unrelated-global-state",
    )

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return False

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)

    with pytest.raises(ValueError, match="persistent state paths"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=storage_root),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            additional_targets=(plugin_state,),
        )

    assert events == []
    assert state_db.read_bytes() == b"state"
    assert target.is_dir()


@pytest.mark.asyncio
async def test_replace_plugin_rejects_target_containing_persistent_state_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "exec" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    profile_ancestor = tmp_path / "managed"
    state_root = profile_ancestor / "plugins"
    state_db = state_root / "study_companion" / "data" / "study.db"
    state_db.parent.mkdir(parents=True)
    state_db.write_bytes(b"state")
    events: list[str] = []
    monkeypatch.setattr(replace_transaction, "get_plugin_state_root", lambda: state_root)

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return False

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)

    with pytest.raises(ValueError, match="persistent state paths"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            additional_targets=(profile_ancestor,),
        )

    assert events == []
    assert state_db.read_bytes() == b"state"
    assert target.is_dir()


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", ["root", "child", "ancestor"])
async def test_replace_plugin_rejects_builtin_root_overlap_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overlap: str,
) -> None:
    target = tmp_path / "user-plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    builtin_root = tmp_path / "runtime" / "plugin" / "plugins"
    builtin_plugin = builtin_root / "demo"
    builtin_plugin.mkdir(parents=True)
    builtin_file = builtin_plugin / "plugin.toml"
    builtin_file.write_text("version = builtin\n", encoding="utf-8")
    forbidden_target = {
        "root": builtin_root,
        "child": builtin_plugin,
        "ancestor": builtin_root.parent,
    }[overlap]
    events: list[str] = []
    monkeypatch.setattr(
        replace_transaction.settings,
        "BUILTIN_PLUGIN_CONFIG_ROOT",
        builtin_root,
    )

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return False

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)

    with pytest.raises(ValueError, match="immutable builtin plugin paths"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            additional_targets=(forbidden_target,),
        )

    assert events == []
    assert builtin_file.read_text(encoding="utf-8") == "version = builtin\n"
    assert target.is_dir()


@pytest.mark.asyncio
async def test_stage_previous_failure_restarts_running_plugin_without_installing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    events: list[str] = []

    async def is_running(plugin_id: str) -> bool:
        return True

    async def stop(plugin_id: str) -> None:
        events.append(f"stop:{plugin_id}")

    async def start(plugin_id: str) -> None:
        events.append(f"start:{plugin_id}")

    async def install_new() -> dict[str, object]:
        events.append("install")
        return {}

    async def validate_new() -> None:
        events.append("validate")

    def fail_replace(source: Path, destination: Path) -> None:
        raise PermissionError(destination)

    monkeypatch.setattr(replace_transaction, "replace_long", fail_replace)
    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)
    monkeypatch.setattr(replace_transaction, "_stop_plugin", stop)
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=validate_new,
        )

    assert exc_info.value.stage == "stage_previous"
    assert exc_info.value.rollback_status == "completed"
    assert events == ["stop:demo", "start:demo"]


@pytest.mark.asyncio
async def test_stage_previous_failure_rolls_back_when_rollback_observer_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text("old", encoding="utf-8")

    def fail_replace(source: Path, destination: Path) -> None:
        raise PermissionError("staging denied")

    monkeypatch.setattr(replace_transaction, "replace_long", fail_replace)

    def fail_observer() -> None:
        raise RuntimeError("observer failed")

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            on_rollback_start=fail_observer,
        )

    assert exc_info.value.stage == "stage_previous"
    assert isinstance(exc_info.value.cause, PermissionError)
    assert (target / "plugin.toml").read_text(encoding="utf-8") == "old"


@pytest.mark.asyncio
async def test_install_failure_rolls_back_when_rollback_observer_fails(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text("old", encoding="utf-8")

    async def fail_install() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text("new", encoding="utf-8")
        raise RuntimeError("install failed")

    def fail_observer() -> None:
        raise RuntimeError("observer failed")

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=fail_install,
            validate_channel_specific=_async_none,
            on_rollback_start=fail_observer,
        )

    assert exc_info.value.stage == "install"
    assert str(exc_info.value.cause) == "install failed"
    assert (target / "plugin.toml").read_text(encoding="utf-8") == "old"


@pytest.mark.asyncio
async def test_plugin_is_running_propagates_registry_probe_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    def fail_probe(plugin_id: str) -> bool:
        raise RuntimeError(f"registry unavailable for {plugin_id}")

    monkeypatch.setattr(lifecycle_service, "_plugin_is_running_sync", fail_probe)

    with pytest.raises(RuntimeError, match="registry unavailable"):
        await plugin_is_running("demo")


@pytest.mark.asyncio
async def test_replace_plugin_revokes_hot_reload_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    # The new package is a different source; a later edit must not start it.
    assert not lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_replace_plugin_rollback_keeps_hot_reload_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    # The old source is back, so its pending recovery stays valid.
    assert exc_info.value.rollback_status == "completed"
    assert lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_replace_plugin_incomplete_rollback_revokes_hot_reload_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    real_replace = replace_transaction.replace_long
    calls = 0

    def fail_on_restore(src: Path, dst: Path) -> None:
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise PermissionError("restore denied")
        real_replace(src, dst)

    monkeypatch.setattr(replace_transaction, "replace_long", fail_on_restore)
    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    # The failed new payload could not be replaced by old code; revoke recovery.
    assert exc_info.value.rollback_status == "incomplete"
    assert not lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_replace_plugin_restored_files_keep_recovery_despite_cache_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the on-disk source decides: a cache eviction failure after the files
    were restored still leaves the original source in place."""
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    def eviction_fails(_plugin_id: str) -> None:
        raise RuntimeError("module cache")

    monkeypatch.setattr(replace_transaction, "_evict_replaced_plugin_modules", eviction_fails)
    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    assert exc_info.value.rollback_status == "incomplete"
    assert (target / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST
    assert lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_replace_plugin_missing_staged_generation_revokes_hot_reload_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A displaced generation that vanished before rollback means the old code never came back."""
    import shutil

    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        shutil.rmtree(target.parent / ".g")
        target.mkdir()
        (target / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    assert exc_info.value.rollback_status == "incomplete"
    assert not lifecycle_service.plugin_needs_hot_reload_recovery("demo")


def _permission_sources(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Route permission source lookups to a value the test controls."""
    from plugin.server.application.plugins import permission_service

    holder: dict[str, object] = {"source": None}
    monkeypatch.setattr(
        permission_service, "current_source", lambda _plugin_id: holder["source"]
    )
    return holder


@pytest.mark.asyncio
async def test_committed_installs_persist_each_source_so_old_grants_stay_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import PluginSource

    source_a = PluginSource("market", "a")
    source_b = PluginSource("imported", "b" * 64)
    holder = _permission_sources(monkeypatch)
    store = permission_service.permission_store
    store.decide("demo", "plugin_sdk.main_agent.memory:read", "granted", source=source_a)
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    def installer(source: PluginSource, manifest: str):
        async def install_new() -> dict[str, object]:
            target.mkdir()
            (target / "plugin.toml").write_text(manifest, encoding="utf-8")
            holder["source"] = source
            return {"installed": True}

        return install_new

    from plugin.server.application.plugins.capability_analysis_service import (
        notify_install_committed_async,
    )
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock

    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))

    # The plugin stays stopped through A -> B -> A. As in the real callers,
    # the owner replaces and notifies the committed install under the plugin
    # operation lock: the capability analysis queued by the first notify reads
    # the plugin tree in the background and must not overlap the next rename.
    for source, manifest in ((source_b, NEW_PLUGIN_MANIFEST), (source_a, OLD_PLUGIN_MANIFEST)):
        async with plugin_operation_lock.hold():
            await replace_plugin(
                layout=resolve_plugin_layout("demo", target),
                install_new=installer(source, manifest),
                validate_channel_specific=_async_none,
            )
            await notify_install_committed_async(
                {"installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(target)}]}
            )
        assert store.read("demo")["source"] == source.to_dict()

    assert store.read("demo")["permissions"] == {}


@pytest.mark.asyncio
async def test_replace_rollback_after_a_failed_restart_restores_permission_grants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import PluginSource

    source_a = PluginSource("market", "a")
    holder = _permission_sources(monkeypatch)
    holder["source"] = source_a
    store = permission_service.permission_store
    store.decide("demo", "plugin_sdk.main_agent.memory:read", "granted", source=source_a)
    before = store.read("demo")
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    attempts = 0

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        holder["source"] = PluginSource("imported", "b" * 64)
        return {"installed": True}

    async def start(plugin_id: str) -> None:
        # Like the real start: reconcile first, then fail the first attempt.
        nonlocal attempts
        attempts += 1
        permission_service.reconcile_permission_source(plugin_id)
        if attempts == 1:
            holder["source"] = source_a  # rollback brings the old code back
            raise RuntimeError("replacement failed to start")

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", lambda _pid: _async_true())
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)

    with pytest.raises(ReplacePluginError, match="restart"):
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    assert store.read("demo") == before



@pytest.mark.asyncio
async def test_committed_install_reconciles_by_manifest_id_not_directory_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.server.application.plugins import permission_service
    from plugin.server.application.plugins.capability_analysis_service import (
        notify_install_committed_async,
    )
    seen: list[str] = []
    monkeypatch.setattr(
        permission_service, "current_source", lambda plugin_id: seen.append(plugin_id)
    )
    target = tmp_path / "plugins" / "renamed_folder"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    broken = tmp_path / "plugins" / "broken"
    broken.mkdir()
    (broken / "plugin.toml").write_text("not toml [", encoding="utf-8")

    await notify_install_committed_async(
        {
            "installed_plugins": [
                {"target_plugin_id": "renamed_folder", "target_dir": str(target)},
                {"target_plugin_id": "broken", "target_dir": str(broken)},
            ]
        }
    )

    # Grants are keyed by the manifest id; an unreadable manifest is skipped.
    assert seen == ["demo"]


_LOCK_TEXT = "version = 1\n"
_PYPROJECT_TEXT = '[project]\nname = "demo"\nversion = "1"\ndependencies = ["demo-lib==1"]\n'


def _populate_external_vendor(exec_root: Path, lock_text: str) -> str:
    """Seed an external ``.v/<vendor_key>/`` dir satisfying ``_PYPROJECT_TEXT``."""
    import hashlib
    from plugin.neko_plugin_cli.core import uv_lock_install as lock_install
    from plugin.server.application.plugin_lock_dependencies import make_vendor_key

    digest = hashlib.sha256(lock_text.encode("utf-8")).hexdigest()
    vendor_key = make_vendor_key(digest)
    vendor_dir = exec_root / ".v" / vendor_key
    dist = vendor_dir / "demo_lib-1.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo-lib\nVersion: 1\n",
        encoding="utf-8",
    )
    lock_install.write_lock_marker(vendor_dir, digest)
    return vendor_key


@pytest.mark.asyncio
async def test_generation_upgrade_with_unchanged_lock_reuses_external_vendor_and_restarts(
    tmp_path: Path,
) -> None:
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import HostStateStore

    exec_root = tmp_path / "plugins"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    expected_vendor_key = _populate_external_vendor(exec_root, _LOCK_TEXT)
    started: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(_pid: str) -> None:
        return None

    async def _start(pid: str) -> None:
        started.append(pid)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    async def prepare_new(gen_dir: Path) -> dict[str, object]:
        (gen_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (gen_dir / "pyproject.toml").write_text(_PYPROJECT_TEXT, encoding="utf-8")
        (gen_dir / "uv.lock").write_bytes(_LOCK_TEXT.encode("utf-8"))
        return {"installed": True}

    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_new,
    )

    assert result.rollback_status == "not_needed"
    assert result.vendor_key == expected_vendor_key
    assert result.restarted is True
    assert started == ["demo"]
    assert not (result.plugin_dir / "vendor").exists()
    assert store.get_install_record("demo")["vendor_key"] == expected_vendor_key


@pytest.mark.asyncio
async def test_generation_upgrade_with_changed_lock_stays_installed_and_stopped(
    tmp_path: Path,
) -> None:
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import HostStateStore

    exec_root = tmp_path / "plugins"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    _populate_external_vendor(exec_root, _LOCK_TEXT)
    started: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(_pid: str) -> None:
        return None

    async def _start(pid: str) -> None:
        started.append(pid)
        raise AssertionError("should not restart when new uv.lock deps are pending")

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    async def prepare_new(gen_dir: Path) -> dict[str, object]:
        (gen_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (gen_dir / "pyproject.toml").write_text(_PYPROJECT_TEXT, encoding="utf-8")
        (gen_dir / "uv.lock").write_text(_LOCK_TEXT + "# new\n", encoding="utf-8")
        return {"installed": True}

    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_new,
    )

    assert result.rollback_status == "not_needed"
    assert result.vendor_key is None
    assert result.restarted is False
    assert started == []
    assert (result.plugin_dir / "plugin.toml").read_text(encoding="utf-8") == NEW_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_upgrade_to_package_with_bundled_vendor_keeps_shipped_vendor(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
        (target / "vendor").mkdir()
        (target / "vendor" / "dependency.txt").write_text("shipped", encoding="utf-8")
        return {"installed": True}

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert (target / "vendor" / "dependency.txt").read_text(encoding="utf-8") == "shipped"
    assert not (target / "vendor" / ".neko-uv-lock.json").exists()
