from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from plugin.server.application.install_source.models import LockEntry
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions.ownership import (
    UninstallOwnershipError,
    can_neko_uninstall,
    require_uninstall_ownership_for_host_state,
)
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_install_key,
)


def _entry(
    *,
    plugin_id: str = "demo",
    directory_name: str = "demo",
    root_id: str = "user",
    channel: str = "imported",
    removed: bool = False,
) -> LockEntry:
    return LockEntry(
        root_id=root_id,  # type: ignore[arg-type]
        directory_name=directory_name,
        plugin_id=plugin_id,
        channel=channel,  # type: ignore[arg-type]
        reason="user_requested",
        installed_at="2026-08-29T00:00:00.000000Z",
        updated_at="2026-08-29T00:00:00.000000Z",
        last_seen_at="2026-08-29T00:00:00.000000Z",
        removed=removed,
    )


def _install_record(
    *,
    plugin_id: str = "demo",
    rel_code_path: str = "demo",
    root_id: str = "user",
    channel: str = "imported",
    removed: bool = False,
) -> dict[str, Any]:
    return {
        "root_id": root_id,
        "rel_code_path": rel_code_path,
        "channel": channel,
        "reason": "user_requested",
        "source_detail": None,
        "vendor_key": None,
        "installed_at": "2026-08-29T00:00:00.000000Z",
        "updated_at": "2026-08-29T00:00:00.000000Z",
        "last_seen_at": "2026-08-29T00:00:00.000000Z",
        "plugin_id": plugin_id,
        "removed": removed,
    }


def _config_path(
    base_dir: Path,
    *,
    declared_plugin_id: str = "demo",
    directory_name: str = "demo",
    top_level_id: bool = False,
) -> Path:
    config_path = base_dir / directory_name / "plugin.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = (
        f"id = '{declared_plugin_id}'\n"
        if top_level_id
        else f"[plugin]\nid = '{declared_plugin_id}'\n"
    )
    config_path.write_text(
        manifest,
        encoding="utf-8",
    )
    return config_path


def _make_env(tmp_path: Path) -> tuple[Path, Path, HostStateStore, PluginCodeCatalog]:
    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True, exist_ok=True)
    builtin_root.mkdir(parents=True, exist_ok=True)
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=list,
    )
    return exec_root, builtin_root, store, catalog


def _seed_install(
    store: HostStateStore,
    *,
    key: str = "demo",
    record: dict[str, Any],
) -> None:
    def _seed(draft: dict[str, Any]) -> None:
        install_key = make_install_key(
            str(record.get("root_id") or "user"),
            str(record.get("rel_code_path") or key),
        )
        draft.setdefault("installs", {})[install_key] = record

    store.mutate(_seed)


@pytest.mark.plugin_unit
@pytest.mark.parametrize("channel", ["imported", "market"])
def test_can_neko_uninstall_only_installer_owned_user_entries(channel: str) -> None:
    assert can_neko_uninstall(_entry(channel=channel)) is True
    assert can_neko_uninstall(_install_record(channel=channel)) is True


@pytest.mark.plugin_unit
@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (_entry(root_id="builtin", channel="builtin"), False),
        (_entry(channel="manual"), False),
        (_entry(channel="unknown"), False),
        (_entry(root_id="builtin", channel="market"), False),
        (_entry(removed=True), False),
        (_install_record(root_id="builtin", channel="builtin"), False),
        (_install_record(channel="manual"), False),
        (_install_record(channel="unknown"), False),
        (_install_record(root_id="builtin", channel="market"), False),
        (_install_record(removed=True), False),
    ],
)
def test_can_neko_uninstall_rejects_unproven_ownership(
    entry: LockEntry | dict[str, Any],
    expected: bool,
) -> None:
    assert can_neko_uninstall(entry) is expected


@pytest.mark.plugin_unit
def test_require_uninstall_ownership_for_host_state_fails_closed_on_corrupt_state(
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    store.path.write_text("{corrupt json", encoding="utf-8")
    cfg = _config_path(exec_root)

    with pytest.raises(UninstallOwnershipError) as captured:
        require_uninstall_ownership_for_host_state(
            runtime_plugin_id="demo",
            config_path=cfg,
            store=store,
            catalog=catalog,
        )

    assert captured.value.code == "INSTALL_SOURCE_READ_ONLY"
    assert captured.value.status_code == 503
    assert captured.value.details["reason"] == "host_state_corrupt_locked"


@pytest.mark.plugin_unit
@pytest.mark.parametrize(
    ("scenario", "expected_reason"),
    [
        ("outside_roots", "path_outside_managed_roots"),
        ("missing_entry", "active_entry_missing"),
        ("removed_entry", "active_entry_missing"),
        ("builtin_record_on_user_path", "active_entry_missing"),
        ("identity_mismatch", "entry_identity_mismatch"),
        ("user_root_builtin_channel", "unsupported_ownership"),
        ("missing_manifest_id", "manifest_identity_unavailable"),
    ],
)
def test_require_uninstall_ownership_for_host_state_fails_closed(
    scenario: str,
    expected_reason: str,
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)

    if scenario == "outside_roots":
        cfg = _config_path(tmp_path / "outside")
    elif scenario == "missing_manifest_id":
        rel_code_path, gen_dir = catalog.allocate_generation_dir("demo")
        cfg = gen_dir / "plugin.toml"
        cfg.write_text("[plugin]\nname = 'No ID'\n", encoding="utf-8")
        _seed_install(
            store,
            record=_install_record(rel_code_path=rel_code_path, channel="imported"),
        )
    else:
        rel_code_path, gen_dir = catalog.allocate_generation_dir("demo")
        cfg = _config_path(gen_dir.parent)
        if scenario == "removed_entry":
            _seed_install(
                store,
                record=_install_record(rel_code_path=rel_code_path, removed=True),
            )
        elif scenario == "builtin_record_on_user_path":
            _seed_install(
                store,
                record=_install_record(
                    rel_code_path=rel_code_path,
                    root_id="builtin",
                    channel="builtin",
                ),
            )
        elif scenario == "identity_mismatch":
            _seed_install(
                store,
                record=_install_record(plugin_id="other", rel_code_path=rel_code_path),
            )
        elif scenario == "user_root_builtin_channel":
            _seed_install(
                store,
                record=_install_record(
                    rel_code_path=rel_code_path,
                    root_id="user",
                    channel="builtin",
                ),
            )

    with pytest.raises(UninstallOwnershipError) as captured:
        require_uninstall_ownership_for_host_state(
            runtime_plugin_id="demo",
            config_path=cfg,
            store=store,
            catalog=catalog,
        )

    assert captured.value.code == "PLUGIN_UNINSTALL_OWNERSHIP_UNKNOWN"
    assert captured.value.status_code == 409
    assert captured.value.details["reason"] == expected_reason


@pytest.mark.plugin_unit
@pytest.mark.parametrize(
    ("scenario", "expected_code", "expected_status"),
    [
        ("builtin_path", "PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN", 403),
        ("manual_record", "PLUGIN_MANUAL_NOT_MANAGED", 409),
    ],
)
def test_require_uninstall_ownership_for_host_state_reports_known_refusals(
    scenario: str,
    expected_code: str,
    expected_status: int,
    tmp_path: Path,
) -> None:
    exec_root, builtin_root, store, catalog = _make_env(tmp_path)

    if scenario == "builtin_path":
        cfg = _config_path(builtin_root)
    else:
        cfg = _config_path(exec_root)
        _seed_install(
            store,
            record=_install_record(root_id="user", channel="manual"),
        )

    with pytest.raises(UninstallOwnershipError) as captured:
        require_uninstall_ownership_for_host_state(
            runtime_plugin_id="demo",
            config_path=cfg,
            store=store,
            catalog=catalog,
        )

    assert captured.value.code == expected_code
    assert captured.value.status_code == expected_status


@pytest.mark.plugin_unit
def test_require_uninstall_ownership_for_host_state_fails_without_mutation(
    tmp_path: Path,
) -> None:
    _exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    before_rev = store.state_rev
    before_snap = store.snapshot()
    cfg = _config_path(tmp_path / "elsewhere")

    with pytest.raises(UninstallOwnershipError) as captured:
        require_uninstall_ownership_for_host_state(
            runtime_plugin_id="demo",
            config_path=cfg,
            store=store,
            catalog=catalog,
        )

    assert captured.value.code == "PLUGIN_UNINSTALL_OWNERSHIP_UNKNOWN"
    assert captured.value.details["reason"] == "path_outside_managed_roots"
    assert store.state_rev == before_rev
    assert store.snapshot() == before_snap


@pytest.mark.plugin_unit
@pytest.mark.parametrize("layout", ["user_gen", "user_legacy_flat"])
@pytest.mark.parametrize("channel", ["imported", "market"])
def test_require_uninstall_ownership_for_host_state_returns_exact_managed_entry(
    layout: str,
    channel: str,
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    if layout == "user_gen":
        rel_code_path, gen_dir = catalog.allocate_generation_dir("demo")
        cfg = _config_path(gen_dir.parent)
    else:
        rel_code_path = "demo"
        cfg = _config_path(exec_root)

    expected = _install_record(rel_code_path=rel_code_path, channel=channel)
    _seed_install(store, record=expected)

    actual = require_uninstall_ownership_for_host_state(
        runtime_plugin_id="demo",
        config_path=cfg,
        store=store,
        catalog=catalog,
    )
    assert actual == expected


@pytest.mark.plugin_unit
@pytest.mark.parametrize("channel", ["imported", "market"])
def test_empty_id_placeholder_keeps_exact_managed_entry_uninstallable(
    channel: str,
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    rel_code_path, gen_dir = catalog.allocate_generation_dir("demo")
    cfg = _config_path(gen_dir.parent)
    expected = _install_record(plugin_id="", rel_code_path=rel_code_path, channel=channel)
    _seed_install(store, record=expected)

    actual = require_uninstall_ownership_for_host_state(
        runtime_plugin_id="demo",
        config_path=cfg,
        store=store,
        catalog=catalog,
    )
    assert actual == expected


@pytest.mark.plugin_unit
@pytest.mark.parametrize("channel", ["imported", "market"])
def test_runtime_alias_uses_manifest_id_for_installer_owned_entry(
    channel: str,
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    rel_code_path, gen_dir = catalog.allocate_generation_dir("demo_1")
    cfg = _config_path(
        gen_dir.parent,
        declared_plugin_id="demo",
        directory_name="demo_1",
    )
    expected = _install_record(
        plugin_id="demo",
        rel_code_path=rel_code_path,
        channel=channel,
    )
    _seed_install(store, key="demo", record=expected)

    actual = require_uninstall_ownership_for_host_state(
        runtime_plugin_id="demo_1",
        config_path=cfg,
        store=store,
        catalog=catalog,
    )
    assert actual == expected


@pytest.mark.plugin_unit
@pytest.mark.parametrize("channel", ["imported", "market"])
def test_top_level_manifest_id_keeps_installer_owned_entry_uninstallable(
    channel: str,
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    rel_code_path, gen_dir = catalog.allocate_generation_dir("demo")
    cfg = _config_path(gen_dir.parent, top_level_id=True)
    expected = _install_record(rel_code_path=rel_code_path, channel=channel)
    _seed_install(store, record=expected)

    actual = require_uninstall_ownership_for_host_state(
        runtime_plugin_id="demo",
        config_path=cfg,
        store=store,
        catalog=catalog,
    )
    assert actual == expected


@pytest.mark.plugin_unit
def test_require_uninstall_ownership_for_host_state_finds_aux_entry(
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, store, catalog = _make_env(tmp_path)
    rel_primary, primary_dir = catalog.allocate_generation_dir("demo")
    _config_path(primary_dir.parent, declared_plugin_id="demo", directory_name="demo")
    alias_cfg = _config_path(exec_root, declared_plugin_id="demo", directory_name="demo_1")

    def _seed(draft: dict[str, Any]) -> None:
        installs = draft.setdefault("installs", {})
        installs[make_install_key("user", rel_primary)] = _install_record(
            plugin_id="demo",
            rel_code_path=rel_primary,
            channel="market",
        )
        installs[make_install_key("user", "demo_1")] = _install_record(
            plugin_id="demo",
            rel_code_path="demo_1",
            channel="imported",
        )

    store.mutate(_seed)
    install = require_uninstall_ownership_for_host_state(
        runtime_plugin_id="demo_1",
        config_path=alias_cfg,
        store=store,
        catalog=catalog,
    )
    assert install["rel_code_path"] == "demo_1"
    assert install["channel"] == "imported"
