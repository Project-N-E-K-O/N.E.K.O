from __future__ import annotations

from pathlib import Path

import pytest

import plugin.settings as settings
from plugin.server.application.install_source.manager import resolve_lock_path
from plugin.server.application.plugin_cli.paths import PluginCliPathPolicy
from plugin.server.infrastructure import host_state_store as host_state_module
from utils import plugin_host_state as plugin_host_state_module

pytestmark = pytest.mark.plugin_unit


def test_execution_root_scope_folds_case_only_on_case_insensitive_filesystems(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upper = "C:/Users/Neko/Plugins"
    lower = "C:/Users/Neko/plugins"

    monkeypatch.setattr(
        plugin_host_state_module,
        "filesystem_is_case_insensitive",
        lambda _path: True,
    )
    assert host_state_module.compute_exec_root_scope(upper) == host_state_module.compute_exec_root_scope(
        lower
    )

    monkeypatch.setattr(
        plugin_host_state_module,
        "filesystem_is_case_insensitive",
        lambda _path: False,
    )
    assert host_state_module.compute_exec_root_scope(upper) != host_state_module.compute_exec_root_scope(
        lower
    )


def test_execution_root_scope_preserves_unicode_distinctions_on_sensitive_filesystems(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    composed = tmp_path / "caf\N{LATIN SMALL LETTER E WITH ACUTE}"
    decomposed = tmp_path / "cafe\N{COMBINING ACUTE ACCENT}"
    monkeypatch.setattr(
        plugin_host_state_module,
        "filesystem_is_case_insensitive",
        lambda _path: False,
    )

    assert host_state_module.compute_exec_root_scope(str(composed)) != host_state_module.compute_exec_root_scope(
        str(decomposed)
    )


def test_default_layout_separates_exec_from_state_and_keeps_metadata_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "N.E.K.O" / "plugins"
    monkeypatch.delenv("PLUGIN_CONFIG_ROOT", raising=False)
    monkeypatch.delenv("PACKAGE_PROFILES_ROOT", raising=False)
    monkeypatch.delenv("PLUGIN_PACKAGES_ROOT", raising=False)
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)
    monkeypatch.setattr(settings, "get_plugins_directory", lambda: state_root)

    expected_exec = tmp_path / "N.E.K.O" / ".neko-plugin-installations" / "plugins"
    assert settings.get_plugin_state_root() == state_root.resolve()
    assert settings.get_user_plugin_exec_root() == expected_exec.resolve()
    assert settings.get_user_plugin_config_root() == expected_exec.resolve()
    assert settings.get_user_package_profiles_root() == (
        tmp_path / "N.E.K.O" / ".neko-package-profiles"
    ).resolve()
    assert settings.get_user_plugin_packages_root() == (
        tmp_path / "N.E.K.O" / ".neko-plugin-packages"
    ).resolve()
    assert resolve_lock_path() == (tmp_path / "N.E.K.O" / "plugins.lock.json").resolve()


def test_explicit_legacy_config_root_remains_the_execution_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_exec = tmp_path / "custom-code"
    state_root = tmp_path / "user" / "plugins"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(custom_exec))
    monkeypatch.delenv("PACKAGE_PROFILES_ROOT", raising=False)
    monkeypatch.delenv("PLUGIN_PACKAGES_ROOT", raising=False)
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)
    monkeypatch.setattr(settings, "get_plugins_directory", lambda: state_root)

    assert settings.get_user_plugin_exec_root() == custom_exec.resolve()
    assert settings.get_user_package_profiles_root() == (
        custom_exec.parent / ".neko-package-profiles"
    ).resolve()
    assert settings.get_user_plugin_packages_root() == (
        custom_exec.parent / ".neko-plugin-packages"
    ).resolve()
    assert settings.get_plugin_state_root() == state_root.resolve()
    lock_path = resolve_lock_path()
    assert lock_path.parent == state_root.parent.resolve()
    assert lock_path.name.startswith("plugins.")
    assert lock_path.name.endswith(".lock.json")


def test_explicit_execution_roots_get_distinct_install_source_locks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state" / "plugins"
    monkeypatch.setattr(settings, "get_plugins_directory", lambda: state_root)
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)

    first_root = tmp_path / "exec-a" / "plugins"
    second_root = tmp_path / "exec-b" / "plugins"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(first_root))
    first_lock = resolve_lock_path()
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(second_root))
    second_lock = resolve_lock_path()

    assert first_lock.parent == state_root.parent.resolve()
    assert second_lock.parent == state_root.parent.resolve()
    assert first_lock != second_lock


def test_collision_has_stable_error_code(tmp_path: Path) -> None:
    root = tmp_path / "plugins"
    with pytest.raises(settings.PluginExecStateRootCollisionError) as exc_info:
        settings.ensure_plugin_exec_state_roots_separated(
            exec_root=root,
            state_root=root,
        )

    assert exc_info.value.code == settings.PLUGIN_EXEC_STATE_ROOT_COLLISION


@pytest.mark.parametrize("exec_is_child", [True, False])
def test_nested_exec_and_state_roots_are_rejected(
    tmp_path: Path,
    exec_is_child: bool,
) -> None:
    parent = tmp_path / "plugins"
    child = parent / "managed"
    exec_root, state_root = (child, parent) if exec_is_child else (parent, child)

    with pytest.raises(settings.PluginExecStateRootCollisionError):
        settings.ensure_plugin_exec_state_roots_separated(
            exec_root=exec_root,
            state_root=state_root,
        )


def test_path_policy_keeps_config_root_compatibility_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compat_exec = tmp_path / "compat-exec"
    state_root = tmp_path / "state"
    monkeypatch.setattr(settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(settings, "USER_PLUGIN_EXEC_ROOT", tmp_path / "unused-new-name")
    monkeypatch.setattr(settings, "USER_PLUGIN_CONFIG_ROOT", compat_exec)
    monkeypatch.setattr(settings, "PLUGIN_STATE_ROOT", state_root)
    monkeypatch.setattr(settings, "USER_PLUGIN_PACKAGES_ROOT", tmp_path / "packages")
    monkeypatch.setattr(settings, "USER_PACKAGE_PROFILES_ROOT", tmp_path / "profiles")

    policy = PluginCliPathPolicy.from_settings()

    assert policy.user_plugins_root == compat_exec.resolve()
    policy.ensure_writable_layout()


def test_path_policy_rejects_state_collision(tmp_path: Path) -> None:
    shared = tmp_path / "plugins"
    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin",
        user_plugins_root=shared,
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=tmp_path / "profiles",
        plugin_state_root=shared,
    )

    with pytest.raises(settings.PluginExecStateRootCollisionError) as exc_info:
        policy.ensure_writable_layout()

    assert exc_info.value.code == settings.PLUGIN_EXEC_STATE_ROOT_COLLISION


def test_path_policy_ignores_unused_profile_root_nested_in_state(tmp_path: Path) -> None:
    state_root = tmp_path / "plugins"
    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin",
        user_plugins_root=tmp_path / "exec",
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=state_root / "profiles",
        plugin_state_root=state_root,
    )

    policy.ensure_writable_layout()
    assert not state_root.exists()
    assert not policy.user_plugins_root.exists()


@pytest.mark.parametrize("relation", ["equal", "profile_child", "exec_child"])
def test_path_policy_ignores_unused_package_profile_root_overlap(
    tmp_path: Path,
    relation: str,
) -> None:
    shared = tmp_path / "managed"
    if relation == "equal":
        exec_root = profile_root = shared
    elif relation == "profile_child":
        exec_root, profile_root = shared, shared / "profiles"
    else:
        exec_root, profile_root = shared / "plugins", shared
    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin",
        user_plugins_root=exec_root,
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=profile_root,
        plugin_state_root=tmp_path / "state",
    )

    policy.ensure_writable_layout()
    assert not shared.exists()


@pytest.mark.parametrize("writable_kind", ["exec", "profiles"])
@pytest.mark.parametrize("relation", ["equal", "writable_child", "builtin_child"])
def test_path_policy_protects_builtin_code_and_ignores_unused_profiles(
    tmp_path: Path,
    writable_kind: str,
    relation: str,
) -> None:
    shared = tmp_path / "managed"
    if relation == "equal":
        writable_root = builtin_root = shared
    elif relation == "writable_child":
        builtin_root, writable_root = shared, shared / "writable"
    else:
        writable_root, builtin_root = shared, shared / "builtin"
    exec_root = writable_root if writable_kind == "exec" else tmp_path / "exec"
    profiles_root = writable_root if writable_kind == "profiles" else tmp_path / "profiles"
    policy = PluginCliPathPolicy(
        builtin_plugins_root=builtin_root,
        user_plugins_root=exec_root,
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=profiles_root,
        plugin_state_root=tmp_path / "state",
    )

    if writable_kind == "profiles":
        policy.ensure_writable_layout()
    else:
        with pytest.raises(settings.PluginExecStateRootCollisionError) as exc_info:
            policy.ensure_writable_layout()
        assert exc_info.value.code == settings.PLUGIN_EXEC_STATE_ROOT_COLLISION
    assert not shared.exists()


def test_path_policy_does_not_treat_archive_root_as_plugin_tree(tmp_path: Path) -> None:
    builtin_root = tmp_path / "builtin"
    policy = PluginCliPathPolicy(
        builtin_plugins_root=builtin_root,
        user_plugins_root=tmp_path / "exec",
        package_artifacts_root=builtin_root,
        package_profiles_root=tmp_path / "profiles",
        plugin_state_root=tmp_path / "state",
    )

    policy.ensure_writable_layout()


def test_config_routes_and_config_paths_accept_compact_generation_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.infrastructure import config_paths
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )
    from plugin.server.routes import config as config_routes

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    builtin_root.mkdir()
    gen_dir = exec_root / ".g" / "deadbeef" / "demo"
    gen_dir.mkdir(parents=True)
    manifest_path = gen_dir / "plugin.toml"
    manifest_path.write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")

    def _seed(doc: dict) -> None:
        doc.setdefault("installs", {})[make_install_key("user", ".g/deadbeef/demo")] = {
            "root_id": "user",
            "rel_code_path": ".g/deadbeef/demo",
            "plugin_id": "demo",
            "channel": "market",
            "reason": "user_requested",
            "vendor_key": None,
            "removed": False,
        }

    store.mutate(_seed)
    monkeypatch.setattr(
        "plugin.server.application.plugins.code_catalog.get_host_state_store",
        lambda: store,
    )
    monkeypatch.setattr(settings, "USER_PLUGIN_EXEC_ROOT", exec_root)
    monkeypatch.setattr(settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(settings, "PLUGIN_CONFIG_ROOTS", (exec_root, builtin_root))
    monkeypatch.setattr(config_paths, "PLUGIN_CONFIG_ROOTS", (exec_root, builtin_root))
    monkeypatch.setattr(config_paths.state, "plugins", {})
    monkeypatch.setattr(config_routes.state, "plugins", {})
    monkeypatch.setattr(config_routes.state, "plugin_hosts", {})

    resolved = config_paths.get_plugin_config_path("demo")
    assert resolved == manifest_path.resolve()

    snapshot = config_routes._config_snapshot_sync("demo")
    assert snapshot is not None
    assert snapshot.manifest_path == manifest_path.resolve()


# ---------------------------------------------------------------------------
# Merged from test_plugin_layout.py
# ---------------------------------------------------------------------------

from pathlib import Path

import pytest

from plugin.core.plugin_layout import resolve_plugin_layout


def test_resolve_plugin_layout_separates_payload_from_user_state(tmp_path: Path) -> None:
    installed_dir = tmp_path / "installed-plugins" / "demo"
    storage_root = tmp_path / "runtime-storage"

    layout = resolve_plugin_layout(
        "demo",
        installed_dir,
        storage_root=storage_root,
    )

    assert layout.installed_dir == installed_dir.resolve()
    assert layout.manifest_path == installed_dir.resolve() / "plugin.toml"
    assert layout.vendor_dir == installed_dir.resolve() / "vendor"
    assert layout.config_path == storage_root.resolve() / "plugins" / "demo" / "config" / "plugin.toml"
    assert layout.data_dir == storage_root.resolve() / "plugins" / "demo" / "data"
    assert layout.cache_dir == storage_root.resolve() / "plugins" / "demo" / "cache"
    assert not storage_root.exists()


@pytest.mark.parametrize("plugin_id", ["../other", "nested/plugin", "", "."])
def test_resolve_plugin_layout_rejects_unsafe_plugin_ids(tmp_path: Path, plugin_id: str) -> None:
    with pytest.raises(ValueError, match="plugin_id"):
        resolve_plugin_layout(plugin_id, tmp_path / "installed")
