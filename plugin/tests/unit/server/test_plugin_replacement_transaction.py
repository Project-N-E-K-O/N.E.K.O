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
    remove_directory,
    run_rollback,
)
from plugin.server.infrastructure.config_profiles import load_profiles_cfg_from_file

pytestmark = pytest.mark.plugin_unit
OLD_PLUGIN_MANIFEST = '[plugin]\nid = "demo"\nversion = 1\n'
NEW_PLUGIN_MANIFEST = '[plugin]\nid = "demo"\nversion = 2\n'


@pytest.fixture(autouse=True)
def _default_replacement_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    async def not_running(_plugin_id: str) -> bool:
        return False

    async def no_op(_plugin_id: str) -> None:
        return None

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


def test_legacy_profile_case_variants_cannot_share_one_canonical_target() -> None:
    with pytest.raises(OSError, match="multiple legacy profile paths map to profiles.toml"):
        replace_transaction._canonical_profile_sources(
            [Path("profiles.toml"), Path("Profiles.toml")]
        )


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
async def test_replace_plugin_preserves_manifest_adjacent_user_profiles(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "profiles.toml").write_text(
        "[config_profiles]\nactive = 'dev'\n",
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

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert (target / "plugin.toml").read_text(encoding="utf-8") == NEW_PLUGIN_MANIFEST
    assert (target / "profiles.toml").read_text(encoding="utf-8") == (
        "[config_profiles]\nactive = 'dev'\n"
    )
    assert (target / "profiles" / "dev.toml").read_text(encoding="utf-8") == (
        "[feature]\nenabled = true\n"
    )


@pytest.mark.asyncio
async def test_replace_plugin_canonicalizes_legacy_profile_path_case_for_reader(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "Profiles.toml").write_text(
        "[config_profiles]\nactive = 'dev'\n[config_profiles.files]\ndev = 'profiles/dev.toml'\n",
        encoding="utf-8",
    )
    (target / "Profiles").mkdir()
    (target / "Profiles" / "dev.toml").write_text(
        "[feature]\nenabled = true\n",
        encoding="utf-8",
    )

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    restored_names = {path.name for path in target.iterdir()}
    assert "profiles.toml" in restored_names
    assert "profiles" in restored_names
    assert load_profiles_cfg_from_file("demo", target / "plugin.toml") == {
        "active": "dev",
        "files": {"dev": "profiles/dev.toml"},
    }


@pytest.mark.asyncio
async def test_replace_plugin_rejects_duplicate_casefolded_profile_paths(
    tmp_path: Path,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "profiles.toml").write_text("canonical\n", encoding="utf-8")
    (target / "Profiles.toml").write_text("variant\n", encoding="utf-8")
    variants = [
        path
        for path in target.iterdir()
        if path.name.casefold() == "profiles.toml"
    ]
    if len(variants) < 2:
        pytest.skip("filesystem does not support case-distinct profile paths")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    assert exc_info.value.stage == "preserve"
    assert exc_info.value.rollback_status == "completed"
    assert (target / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("relative_path", "link_target_exists"),
    (("profiles.toml", True), ("profiles", True), ("profiles.toml", False)),
)
async def test_replace_plugin_rejects_manifest_adjacent_profile_symlinks(
    tmp_path: Path,
    relative_path: str,
    link_target_exists: bool,
) -> None:
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    link_target = tmp_path / f"external-{relative_path.replace('.', '-')}"
    if link_target_exists:
        if relative_path == "profiles":
            link_target.mkdir()
            (link_target / "dev.toml").write_text("external\n", encoding="utf-8")
        else:
            link_target.write_text("external\n", encoding="utf-8")
    profile_path = target / relative_path
    try:
        profile_path.symlink_to(link_target, target_is_directory=relative_path == "profiles")
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"symbolic links are unavailable: {exc}")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    assert exc_info.value.stage == "preserve"
    assert exc_info.value.rollback_status == "completed"
    assert (target / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST
    assert profile_path.is_symlink()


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
async def test_run_rollback_removes_new_directory_restores_backup_and_restarts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "demo"
    backup = tmp_path / "demo.bak"
    target.mkdir()
    (target / "new.txt").write_text("new", encoding="utf-8")
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    restarted: list[str] = []

    async def start(plugin_id: str) -> None:
        restarted.append(plugin_id)

    monkeypatch.setattr(replace_transaction, "_start_plugin", start)

    restored = await run_rollback(
        plugin_id="demo",
        target_dir=target,
        backup_dir=backup,
        restart=True,
    )

    assert restored is True
    assert (target / "old.txt").read_text(encoding="utf-8") == "old"
    assert restarted == ["demo"]


@pytest.mark.asyncio
async def test_backup_failure_restarts_running_plugin_without_installing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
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

    async def cleanup_backup(path: Path) -> None:
        events.append(f"cleanup:{path.name}")

    def fail_rename(self: Path, destination: Path) -> Path:
        raise PermissionError(destination)

    monkeypatch.setattr(Path, "rename", fail_rename)
    monkeypatch.setattr(replace_transaction, "_plugin_is_running", is_running)
    monkeypatch.setattr(replace_transaction, "_stop_plugin", stop)
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)
    monkeypatch.setattr(replace_transaction, "remove_directory", cleanup_backup)

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=install_new,
            validate_channel_specific=validate_new,
        )

    assert exc_info.value.stage == "backup"
    assert exc_info.value.rollback_status == "completed"
    assert events == ["stop:demo", "start:demo"]


@pytest.mark.asyncio
async def test_backup_failure_rolls_back_when_rollback_observer_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
    (target / "plugin.toml").write_text("old", encoding="utf-8")
    additional_target = tmp_path / "profile"
    additional_target.mkdir()
    (additional_target / "default.toml").write_text("old profile", encoding="utf-8")
    original_rename = Path.rename

    def fail_second_backup(source: Path, destination: Path) -> Path:
        if source == additional_target:
            raise PermissionError("profile backup denied")
        return original_rename(source, destination)

    monkeypatch.setattr(Path, "rename", fail_second_backup)

    def fail_observer() -> None:
        raise RuntimeError("observer failed")

    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target),
            install_new=lambda: _async_none(),  # type: ignore[arg-type]
            validate_channel_specific=_async_none,
            additional_targets=(additional_target,),
            on_rollback_start=fail_observer,
        )

    assert exc_info.value.stage == "backup"
    assert isinstance(exc_info.value.cause, PermissionError)
    assert (target / "plugin.toml").read_text(encoding="utf-8") == "old"
    assert (additional_target / "default.toml").read_text(encoding="utf-8") == "old profile"


@pytest.mark.asyncio
async def test_install_failure_rolls_back_when_rollback_observer_fails(
    tmp_path: Path,
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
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
async def test_remove_directory_propagates_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
    ignore_values: list[bool] = []

    def fail_unless_errors_are_suppressed(path: Path, ignore_errors: bool = False) -> None:
        assert path == target
        ignore_values.append(ignore_errors)
        if not ignore_errors:
            raise PermissionError("cleanup denied")

    monkeypatch.setattr(
        replace_transaction.shutil,
        "rmtree",
        fail_unless_errors_are_suppressed,
    )

    with pytest.raises(PermissionError, match="cleanup denied"):
        await remove_directory(target)

    assert ignore_values == [False]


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

    async def rollback_fails(**kwargs) -> bool:
        kwargs["failed_targets"].add(target)
        return False

    monkeypatch.setattr(replace_transaction, "_rollback_targets", rollback_fails)
    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=install_new,
            validate_channel_specific=_async_none,
        )

    # The failed new payload may still be on disk; it must not inherit the retry.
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
async def test_replace_plugin_profile_target_failure_keeps_hot_reload_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the plugin's own code tree decides: an additional (profile) target
    that fails to come back does not change which code is on disk."""
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    extra = tmp_path / "profiles" / "demo"
    extra.mkdir(parents=True)
    (extra / "settings.toml").write_text("value = 1\n", encoding="utf-8")

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    original_restore = replace_transaction.restore_directory

    async def restore_fails_for_extra(backup: Path, restore_target: Path) -> None:
        if restore_target == extra:
            raise PermissionError("profile is in use")
        await original_restore(backup, restore_target)

    monkeypatch.setattr(replace_transaction, "restore_directory", restore_fails_for_extra)
    with pytest.raises(ReplacePluginError) as exc_info:
        await replace_plugin(
            layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
            install_new=install_new,
            additional_targets=(extra,),
            validate_channel_specific=_async_none,
        )

    assert exc_info.value.rollback_status == "incomplete"
    assert (target / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST
    assert lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_replace_plugin_missing_backup_revokes_hot_reload_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backup that vanished before rollback means the old code never came back;
    the rollback must not count the code tree as restored."""
    import shutil

    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")

    async def install_new() -> dict[str, object]:
        shutil.rmtree(target.parent / ".upgrade-backups")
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


@pytest.mark.asyncio
async def test_run_rollback_reports_missing_backup_as_not_restored(tmp_path: Path) -> None:
    target = tmp_path / "demo"
    target.mkdir()
    (target / "new.txt").write_text("new", encoding="utf-8")

    restored = await run_rollback(
        plugin_id="demo",
        target_dir=target,
        backup_dir=tmp_path / "demo.bak",
        restart=False,
    )

    assert restored is False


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


async def _upgrade_with_lock(
    tmp_path: Path, *, old_vendor: str, new_lock: str, new_vendor: bool = False,
) -> Path:
    """Upgrade an install whose vendor/ is ``old_vendor`` ("locked" or "hand") to a lock-only package."""
    from plugin.neko_plugin_cli.core import uv_lock_install as lock_install

    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
    (target / "vendor").mkdir()
    (target / "vendor" / "dependency.txt").write_text("old", encoding="utf-8")
    if old_vendor == "locked":
        lock_install.write_lock_marker(target / "vendor", lock_install.lock_sha256(target))

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (target / "uv.lock").write_text(new_lock, encoding="utf-8")
        if new_vendor:
            (target / "vendor").mkdir()
            (target / "vendor" / "dependency.txt").write_text("shipped", encoding="utf-8")
        return {"installed": True}

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )
    return target


@pytest.mark.asyncio
async def test_upgrade_with_an_unchanged_lock_keeps_the_lock_installed_vendor(tmp_path: Path) -> None:
    target = await _upgrade_with_lock(tmp_path, old_vendor="locked", new_lock=_LOCK_TEXT)

    assert (target / "plugin.toml").read_text(encoding="utf-8") == NEW_PLUGIN_MANIFEST
    assert (target / "vendor" / "dependency.txt").read_text(encoding="utf-8") == "old"
    assert (target / "vendor" / ".neko-uv-lock.json").is_file()


@pytest.mark.asyncio
async def test_upgrade_with_a_changed_lock_drops_the_old_vendor(tmp_path: Path) -> None:
    target = await _upgrade_with_lock(tmp_path, old_vendor="locked", new_lock=_LOCK_TEXT + "# new\n")

    assert not (target / "vendor").exists()


@pytest.mark.asyncio
async def test_upgrade_never_carries_a_hand_copied_vendor_even_with_the_same_lock(tmp_path: Path) -> None:
    target = await _upgrade_with_lock(tmp_path, old_vendor="hand", new_lock=_LOCK_TEXT)

    assert not (target / "vendor").exists()


@pytest.mark.asyncio
async def test_upgrade_to_a_package_with_its_own_vendor_keeps_the_shipped_one(tmp_path: Path) -> None:
    target = await _upgrade_with_lock(tmp_path, old_vendor="locked", new_lock=_LOCK_TEXT, new_vendor=True)

    assert (target / "vendor" / "dependency.txt").read_text(encoding="utf-8") == "shipped"
    assert not (target / "vendor" / ".neko-uv-lock.json").exists()


@pytest.mark.asyncio
async def test_upgrade_carries_the_vendor_over_an_empty_shipped_vendor_dir(tmp_path: Path) -> None:
    from plugin.neko_plugin_cli.core import uv_lock_install as lock_install

    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
    (target / "vendor").mkdir()
    (target / "vendor" / "dependency.txt").write_text("old", encoding="utf-8")
    lock_install.write_lock_marker(target / "vendor", lock_install.lock_sha256(target))

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
        (target / "vendor").mkdir()  # an explicit empty vendor/ entry in the archive
        return {"installed": True}

    await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert (target / "vendor" / "dependency.txt").read_text(encoding="utf-8") == "old"
    assert not any(path.name.startswith(".vendor.") for path in target.iterdir())


@pytest.mark.asyncio
async def test_failed_carry_over_copy_leaves_no_partial_vendor(tmp_path: Path, monkeypatch) -> None:
    def failing_copytree(source, destination, **kwargs):
        Path(destination).mkdir()
        (Path(destination) / "half.txt").write_text("partial", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(replace_transaction.shutil, "copytree", failing_copytree)
    target = await _upgrade_with_lock(tmp_path, old_vendor="locked", new_lock=_LOCK_TEXT)

    # No half-copied vendor/: the plugin asks for its dependencies again instead.
    assert not (target / "vendor").exists()


@pytest.mark.asyncio
async def test_running_plugin_upgraded_to_a_new_lock_stays_installed_and_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.neko_plugin_cli.core import uv_lock_install as lock_install

    started: list[str] = []

    async def running(_plugin_id: str) -> bool:
        return True

    async def start(plugin_id: str) -> None:
        started.append(plugin_id)
        raise AssertionError("a start would refuse with PLUGIN_PYTHON_DEPENDENCIES_PENDING and roll back")

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", running)
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)
    target = tmp_path / "plugins" / "demo"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
    (target / "vendor").mkdir()
    lock_install.write_lock_marker(target / "vendor", lock_install.lock_sha256(target))

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (target / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "2"\ndependencies = ["orjson>=3"]\n', encoding="utf-8",
        )
        (target / "uv.lock").write_text(_LOCK_TEXT + "# new\n", encoding="utf-8")
        return {"installed": True}

    result = await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert result.rollback_status == "not_needed"
    assert result.restarted is False and started == []
    assert (target / "plugin.toml").read_text(encoding="utf-8") == NEW_PLUGIN_MANIFEST
    assert not (target / "vendor").exists()


@pytest.mark.asyncio
async def test_running_plugin_upgraded_with_the_same_lock_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []

    async def running(_plugin_id: str) -> bool:
        return True

    async def start(plugin_id: str) -> None:
        started.append(plugin_id)

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", running)
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)
    target = await _upgrade_with_lock(tmp_path, old_vendor="locked", new_lock=_LOCK_TEXT)

    assert started == ["demo"]
    assert (target / "vendor" / "dependency.txt").is_file()


@pytest.mark.asyncio
async def test_carried_vendor_satisfies_the_restart_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With declared dependencies, the restart is allowed only because the vendor/ was carried over first."""
    from plugin.neko_plugin_cli.core import uv_lock_install as lock_install

    started: list[str] = []

    async def running(_plugin_id: str) -> bool:
        return True

    async def start(plugin_id: str) -> None:
        started.append(plugin_id)

    monkeypatch.setattr(replace_transaction, "_plugin_is_running", running)
    monkeypatch.setattr(replace_transaction, "_start_plugin", start)
    pyproject = '[project]\nname = "demo"\nversion = "1"\ndependencies = ["demo-lib==1"]\n'
    target = tmp_path / "plugins" / "demo"
    dist = target / "vendor" / "demo_lib-1.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: demo-lib\nVersion: 1\n", encoding="utf-8")
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    (target / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
    lock_install.write_lock_marker(target / "vendor", lock_install.lock_sha256(target))

    async def install_new() -> dict[str, object]:
        target.mkdir()
        (target / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (target / "pyproject.toml").write_text(pyproject, encoding="utf-8")
        (target / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
        return {"installed": True}

    result = await replace_plugin(
        layout=resolve_plugin_layout("demo", target, storage_root=tmp_path / "state"),
        install_new=install_new,
        validate_channel_specific=_async_none,
    )

    assert result.restarted is True and started == ["demo"]
    assert (target / "vendor" / "demo_lib-1.dist-info" / "METADATA").is_file()
