"""Workbench projects as external plugin sources of the runtime."""

from __future__ import annotations

from pathlib import Path

import pytest

from plugin import settings
from plugin.core.state import state
from plugin.neko_plugin_cli.core import project as creator
from plugin.server.application import plugin_projects
from plugin.server.application.plugin_cli.paths import PluginCliPathPolicy
from plugin.server.application.plugin_cli.source_resolver import PluginSourceResolver
from plugin.server.application.plugins import lifecycle_service, project_sources, registry_service
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import autostart_approvals
from plugin.server.infrastructure import authoring_project_store as store


def scaffold(parent: Path, plugin_id: str) -> Path:
    from plugin.neko_plugin_cli.templates.generator import PluginSpec

    target = parent / plugin_id
    creator.create_project(PluginSpec(plugin_id, quick_start=True), target, repo_root=None)
    return target.resolve()


def project_meta(source: Path, project_id: str = "p1") -> dict:
    return {
        "id": source.name,
        "source": "project",
        "project_id": project_id,
        "source_dir": str(source),
        "config_path": str(source / "plugin.toml"),
    }


def test_cli_and_reload_scan_the_same_plugin_python_files(tmp_path, monkeypatch):
    from plugin.neko_plugin_cli.commands.validate_cmd import _plugin_python_files
    from plugin.utils.source_paths import PYTHON_SOURCE_EXCLUDED_DIR_NAMES

    source = scaffold(tmp_path, "scan_demo")
    original = set(_plugin_python_files(source))
    for name in (*PYTHON_SOURCE_EXCLUDED_DIR_NAMES, ".vendor.backup-0123abcd"):
        folder = source / name
        folder.mkdir(exist_ok=True)
        (folder / "dependency.py").write_text("broken syntax !\n", encoding="utf-8")
    owned = source / ".vendor.backup-notes"
    owned.mkdir()
    (owned / "owned.py").write_text("VALUE = 1\n", encoding="utf-8")
    upper = source / "extra.PY"
    upper.write_text("VALUE = 1\n", encoding="utf-8")
    expected = original | {owned / "owned.py", upper}
    assert set(_plugin_python_files(source)) == expected
    monkeypatch.setattr(registry_service, "_build_discovery_payload", lambda *_a, **_kw: {})
    project_sources.preflight_source(source, "scan_demo")
    from plugin.server.application.plugins.hot_reload_service import _signature_sync

    assert set(_signature_sync(source)) == {
        path.relative_to(source).as_posix() for path in expected
    } | {"plugin.toml"}
    upper.write_text("broken syntax !\n", encoding="utf-8")
    with pytest.raises(ValueError):
        project_sources.preflight_source(source, "scan_demo")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        reset_host_state_store_for_testing,
    )

    installed = tmp_path / "installed"
    installed.mkdir()
    host_store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    reset_host_state_store_for_testing()
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    monkeypatch.setattr(autostart_approvals, "_store", lambda: host_store)
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: tmp_path / "state" / "plugins")
    monkeypatch.setattr(settings, "PLUGIN_CONFIG_ROOTS", (installed,))
    monkeypatch.setattr(registry_service, "PLUGIN_CONFIG_ROOTS", (installed,))
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    monkeypatch.setattr(state, "plugins", {})
    return installed


def test_the_first_project_owns_a_plugin_id(tmp_path):
    first = scaffold(tmp_path / "a", "demo")
    second = scaffold(tmp_path / "b", "demo")
    store.add_record(first)
    store.add_record(second)
    sources, failures = project_sources.list_project_sources_sync()
    assert [item.source_dir for item in sources] == [first]
    assert [item.source_dir for item in failures] == [second]
    assert "already provided" in failures[0].error


def test_build_source_enumeration_reports_a_broken_project_store(monkeypatch):
    from plugin.server.application.plugin_cli.source_resolver import _registered_project_sources

    def broken():
        raise ServerDomainError(code="PROJECT_STORE_INVALID", message="broken store", status_code=500)

    monkeypatch.setattr(store, "list_records", broken)
    with pytest.raises(ServerDomainError) as caught:
        _registered_project_sources()
    assert caught.value.code == "PROJECT_STORE_INVALID"


@pytest.mark.asyncio
async def test_bad_project_payload_does_not_interrupt_other_discovery(isolated, tmp_path):
    scaffold(isolated, "managed")
    good = scaffold(tmp_path / "projects", "good")
    bad = scaffold(tmp_path / "projects", "bad")
    text = (bad / "plugin.toml").read_text(encoding="utf-8")
    text = text.replace('name = "bad"', 'name = "bad"\ndescription = ["invalid"]')
    (bad / "plugin.toml").write_text(text, encoding="utf-8")
    store.add_record(good)
    store.add_record(bad)
    result = await registry_service.PluginRegistryService().refresh_registry()
    assert {"managed", "good"}.issubset(state.plugins)
    assert any(x["config_path"] == str(bad / "plugin.toml") for x in result["failed"])


@pytest.mark.asyncio
async def test_config_write_and_project_removal_share_the_operation_lock(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from plugin.server.routes import config as config_routes
    from plugin.server.infrastructure.config_access import ConfigAccessSnapshot
    from plugin.server.application import plugin_projects

    source = scaffold(tmp_path, "config_demo")
    record = store.add_record(source)
    state.plugins["config_demo"] = project_meta(source, record.project_id)
    entered, release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(config_routes, "_config_snapshot_sync", lambda pid: ConfigAccessSnapshot(pid, source / "plugin.toml", None))

    async def write(**kwargs):
        entered.set()
        await release.wait()
        return {"ok": True}

    writing = asyncio.create_task(config_routes._dispatch_config(SimpleNamespace(method="PUT"), write, plugin_id="config_demo"))
    await entered.wait()
    removing = asyncio.create_task(plugin_projects.remove_project(record.project_id))
    await asyncio.sleep(0.01)
    assert not removing.done()
    release.set()
    await writing
    await removing
    assert store.list_records() == []


def test_projects_cannot_live_inside_managed_plugin_roots(isolated):
    inside = scaffold(isolated, "inside")
    with pytest.raises(ValueError, match="overlaps a managed plugin directory"):
        project_sources.inspect_source_directory(inside)


def test_a_cloned_kebab_directory_loads_its_snake_package(tmp_path):
    """`git clone` keeps `my-cool-plugin/`; the id and entry stay snake_case. (#3724)"""
    source = scaffold(tmp_path, "cloned_plugin")
    kebab = source.with_name("cloned-plugin")
    source.rename(kebab)

    metadata = project_sources.inspect_source_directory(kebab.resolve())

    assert metadata.plugin_id == "cloned_plugin"
    assert metadata.entry.startswith("plugins.cloned_plugin:")


def test_a_kebab_case_plugin_id_is_rejected(tmp_path):
    """The id is also the package/cache key, so it may not carry a dash. (#3724)"""
    source = scaffold(tmp_path, "foo_bar")
    kebab = source.with_name("foo-bar")
    source.rename(kebab)
    manifest = kebab / "plugin.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('id = "foo_bar"', 'id = "foo-bar"'),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="snake_case Python identifier"):
        project_sources.inspect_source_directory(kebab.resolve())


def test_entry_package_must_equal_the_plugin_id(tmp_path):
    """A dash may name the directory, never the package named by plugin.entry. (#3724)"""
    source = scaffold(tmp_path, "bar_baz")
    kebab = source.with_name("bar-baz")
    source.rename(kebab)
    manifest = kebab / "plugin.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "plugin.plugins.bar_baz", "plugin.plugins.bar-baz"
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="identical to plugin.id"):
        project_sources.inspect_source_directory(kebab.resolve())


def test_the_same_id_cannot_be_registered_from_kebab_and_snake_directories(
    isolated, tmp_path
):
    """One id has one owner: `foo-bar/` and `foo_bar/` are the same plugin. (#3724)"""
    first = scaffold(tmp_path / "projects", "dup_plugin")
    kebab = first.with_name("dup-plugin")
    first.rename(kebab)
    second = scaffold(tmp_path / "projects", "dup_plugin")

    plugin_projects._add_sync(str(kebab.resolve()))

    with pytest.raises(ServerDomainError) as caught:
        plugin_projects._add_sync(str(second.resolve()))
    assert caught.value.code == "PROJECT_PLUGIN_ID_CONFLICT"
    assert caught.value.status_code == 409


@pytest.mark.parametrize("directory_name", ["foo_bar_baz", "foo-bar_baz", "foo_bar-baz"])
def test_an_installed_directory_owning_the_id_blocks_it(
    isolated, tmp_path, directory_name
):
    """Mixed '-'/'_' spellings are found by scanning the install root, not by guessing. (#3724)"""
    installed_dir = isolated / directory_name
    installed_dir.mkdir()
    (installed_dir / "plugin.toml").write_text(
        "[plugin]\nid = 'foo_bar_baz'\n", encoding="utf-8"
    )
    project = scaffold(tmp_path / "projects", "foo_bar_baz")

    with pytest.raises(ServerDomainError) as caught:
        plugin_projects._add_sync(str(project.resolve()))
    assert caught.value.code == "PROJECT_PLUGIN_ID_CONFLICT"
    assert caught.value.status_code == 409


def test_an_installed_directory_for_another_id_does_not_block(isolated, tmp_path):
    """The manifest decides: a directory that declares another id reserves nothing. (#3724)"""
    installed_dir = isolated / "foo-bar_baz"
    installed_dir.mkdir()
    (installed_dir / "plugin.toml").write_text(
        "[plugin]\nid = 'another_plugin'\n", encoding="utf-8"
    )
    project = scaffold(tmp_path / "projects", "foo_bar_baz")

    record, plugin_id = plugin_projects._add_sync(str(project.resolve()))

    assert plugin_id == "foo_bar_baz"
    assert record.source_dir == project.resolve()


def test_a_project_directory_still_must_name_its_entry_package(tmp_path):
    source = scaffold(tmp_path, "cloned_plugin")
    renamed = source.with_name("something_else")
    source.rename(renamed)
    manifest = renamed / "plugin.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            'id = "cloned_plugin"', 'id = "something_else"'
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="targets package"):
        project_sources.inspect_source_directory(renamed.resolve())


@pytest.mark.asyncio
async def test_discovery_publishes_projects_and_installed_ids_win(isolated, tmp_path):
    scaffold(isolated, "taken")
    store.add_record(scaffold(tmp_path / "projects", "taken"))
    mine = scaffold(tmp_path / "projects", "mine")
    record = store.add_record(mine)

    result = await registry_service.PluginRegistryService().refresh_registry()

    assert state.plugins["mine"]["source"] == "project"
    assert state.plugins["mine"]["project_id"] == record.project_id
    assert state.plugins["mine"]["runtime_auto_start"] is False
    assert state.plugins["taken"].get("source") != "project"
    assert any("conflicts with an installed plugin" in item["error"] for item in result["failed"])


@pytest.mark.asyncio
async def test_uninstall_never_deletes_a_project_source(tmp_path):
    source = scaffold(tmp_path, "mine")
    state.plugins["mine"] = project_meta(source)
    with pytest.raises(ServerDomainError) as caught:
        await lifecycle_service.PluginLifecycleService().delete_plugin("mine")
    assert caught.value.code == "PLUGIN_PROJECT_REMOVE_REQUIRED"
    assert (source / "plugin.toml").is_file()


@pytest.mark.asyncio
async def test_reload_keeps_a_running_project_when_its_source_breaks(tmp_path, monkeypatch):
    source = scaffold(tmp_path, "mine")
    (source / "__init__.py").write_text("def broken(:\n", encoding="utf-8")
    state.plugins["mine"] = project_meta(source)
    stopped = []

    async def stop(self, plugin_id, **_kwargs):
        stopped.append(plugin_id)
        return {"success": True}

    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "stop_plugin", stop)
    with pytest.raises(ServerDomainError) as caught:
        await lifecycle_service.PluginLifecycleService().reload_plugin("mine")
    assert caught.value.code == "PLUGIN_SOURCE_INVALID"
    assert stopped == []


def test_build_sources_include_projects(tmp_path):
    source = scaffold(tmp_path / "projects", "mine")
    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin",
        user_plugins_root=tmp_path / "user",
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=tmp_path / "profiles",
    )
    resolver = PluginSourceResolver(policy, project_sources=lambda: ([source], []))

    listed = resolver.list_plugins()
    assert [(item.root_id, item.plugin_id, item.plugin_dir) for item in listed] == [
        ("project", "mine", source)
    ]
    by_ref = resolver.resolve_plugin_ref({"root_id": "project", "directory_name": "mine"})
    assert by_ref.plugin_dir == source
    assert resolver.resolve_string("mine").plugin_dir == source
    assert resolver.resolve_absolute_path(source).root_id == "project"
    with pytest.raises(FileNotFoundError):
        resolver.resolve_plugin_ref({"root_id": "project", "directory_name": "other"})


def test_a_project_builds_from_its_own_directory(tmp_path):
    from plugin.neko_plugin_cli.core.build import PluginBuilder

    source = scaffold(tmp_path / "projects", "mine")
    output = tmp_path / "packages" / "mine.neko-plugin"
    result = PluginBuilder(source_only_roots=(source,)).build_plugin(source, output)
    assert result.plugin_id == "mine"
    assert output.is_file()


def test_plugin_config_access_follows_the_project_source(tmp_path):
    from plugin.server.routes import config as config_routes

    source = scaffold(tmp_path / "projects", "mine")
    state.plugins["mine"] = project_meta(source)
    snapshot = config_routes._config_snapshot_sync("mine")
    assert snapshot is not None
    assert snapshot.manifest_path == source / "plugin.toml"

    # An unknown external path is never treated as a plugin source.
    state.plugins["mine"] = {"id": "mine", "config_path": str(source / "plugin.toml")}
    assert config_routes._config_snapshot_sync("mine") is None


@pytest.mark.asyncio
async def test_config_write_wait_budget_expires_without_a_later_mutation(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from plugin.server.routes import config as config_routes
    from plugin.server.application.plugins.operation_lock import serialized_plugin_operation

    entered, release = asyncio.Event(), asyncio.Event()
    writes = []

    @serialized_plugin_operation
    async def hold_lock():
        entered.set()
        await release.wait()

    async def write(**kwargs):
        writes.append(kwargs)

    monkeypatch.setattr(config_routes, "_OPERATION_WAIT_BUDGET_SECONDS", 0.01)
    holding = asyncio.create_task(hold_lock())
    await entered.wait()
    try:
        with pytest.raises(ServerDomainError) as caught:
            await config_routes._dispatch_config(SimpleNamespace(method="PUT"), write, plugin_id="demo")
        assert caught.value.code == "PLUGIN_OPERATION_BUSY"
        assert caught.value.status_code == 409
    finally:
        release.set()
        await holding
    await asyncio.sleep(0)
    assert writes == []


@pytest.mark.asyncio
async def test_invalid_project_refresh_does_not_replace_it_with_an_installed_plugin(isolated, tmp_path):
    source = scaffold(tmp_path / "projects", "same_id")
    record = store.add_record(source)
    meta = project_meta(source, record.project_id)
    state.plugins["same_id"] = meta
    (source / "plugin.toml").write_text("invalid TOML [", encoding="utf-8")
    scaffold(isolated, "same_id")

    with pytest.raises(ServerDomainError) as caught:
        await registry_service.PluginRegistryService().refresh_plugin("same_id")
    assert caught.value.code == "PLUGIN_CONFIG_NOT_FOUND"
    assert state.plugins["same_id"] is meta
    assert store.list_records()[0].project_id == record.project_id


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_sources", [False, True])
async def test_build_all_reports_invalid_projects_and_builds_valid_sources(tmp_path, monkeypatch, valid_sources):
    from plugin.server.application.plugin_cli.service import PluginCliService

    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin",
        user_plugins_root=tmp_path / "user",
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=tmp_path / "profiles",
    )
    missing = tmp_path / "projects" / "missing"
    broken = scaffold(tmp_path / "projects", "broken")
    (broken / "plugin.toml").write_text("invalid TOML [", encoding="utf-8")
    store.add_record(missing)
    store.add_record(broken)
    if valid_sources:
        scaffold(policy.builtin_plugins_root, "builtin_demo")
        scaffold(policy.user_plugins_root, "user_demo")
        store.add_record(scaffold(tmp_path / "projects", "good"))
    monkeypatch.setattr(PluginCliService, "_path_policy", lambda self: policy)

    result = await PluginCliService().build(mode="all")

    assert result["ok"] is False
    assert result["failed_count"] == 2
    assert {failure["plugin"] for failure in result["failed"]} == {"project/missing", "project/broken"}
    assert all(failure["error"] for failure in result["failed"])
    expected = ["builtin_demo", "user_demo", "good"] if valid_sources else []
    assert [built["plugin_id"] for built in result["built"]] == expected
    assert result["built_count"] == len(expected)
    assert all(Path(built["package_path"]).is_file() for built in result["built"])
    assert len(store.list_records()) == (3 if valid_sources else 2)
    if valid_sources:
        single = await PluginCliService().build(mode="single", plugin_ref={"root_id": "builtin", "directory_name": "builtin_demo"})
        selected = await PluginCliService().build(mode="selected", plugin_refs=[{"root_id": "project", "directory_name": "good"}])
        assert single["ok"] is True and single["failed"] == []
        assert selected["ok"] is True and selected["failed"] == []


@pytest.mark.asyncio
async def test_unreadable_project_store_still_fails_all_builds_but_not_explicit_managed_builds(tmp_path, monkeypatch):
    from plugin.server.application.plugin_cli.service import PluginCliService

    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin",
        user_plugins_root=tmp_path / "user",
        package_artifacts_root=tmp_path / "packages",
        package_profiles_root=tmp_path / "profiles",
    )
    scaffold(policy.builtin_plugins_root, "builtin_demo")
    monkeypatch.setattr(PluginCliService, "_path_policy", lambda self: policy)
    def broken():
        raise ServerDomainError(code="PROJECT_STORE_INVALID", message="broken store", status_code=500)
    monkeypatch.setattr(store, "list_records", broken)
    with pytest.raises(ServerDomainError) as caught:
        await PluginCliService().build(mode="all")
    assert caught.value.code == "PROJECT_STORE_INVALID"
    with pytest.raises(ServerDomainError) as caught:
        await PluginCliService().build(mode="selected", plugin_refs=[{"root_id": "project", "directory_name": "demo"}])
    assert caught.value.code == "PROJECT_STORE_INVALID"
    result = await PluginCliService().build(mode="single", plugin_ref={"root_id": "builtin", "directory_name": "builtin_demo"})
    assert result["ok"] is True
    assert result["built_count"] == 1


@pytest.mark.asyncio
async def test_all_build_failures_identify_projects_with_the_same_directory_name(tmp_path, monkeypatch):
    from plugin.server.application.plugin_cli.service import PluginCliService

    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin", user_plugins_root=tmp_path / "user",
        package_artifacts_root=tmp_path / "packages", package_profiles_root=tmp_path / "profiles",
    )
    records = [store.add_record(tmp_path / parent / "missing") for parent in ["first", "second"]]
    monkeypatch.setattr(PluginCliService, "_path_policy", lambda self: policy)
    result = await PluginCliService().build(mode="all")
    assert result["failed_count"] == 2
    for record, failure in zip(records, result["failed"], strict=True):
        assert failure["plugin"] == "project/missing"
        assert record.project_id in failure["error"]
        assert str(record.source_dir) in failure["error"]
        assert "does not exist or is not accessible" in failure["error"]


@pytest.mark.parametrize("broken", ["missing", "manifest"])
def test_install_plans_keep_failed_project_ids_reserved(tmp_path, monkeypatch, broken):
    from plugin.neko_plugin_cli.core.build import PluginBuilder
    from plugin.server.application.plugin_cli.service import PluginCliService

    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin", user_plugins_root=tmp_path / "user",
        package_artifacts_root=tmp_path / "packages", package_profiles_root=tmp_path / "profiles",
    )
    package_source = scaffold(tmp_path / "package-source", "demo")
    package = policy.package_artifacts_root / "demo.neko-plugin"
    PluginBuilder(source_only_roots=(package_source,)).build_plugin(package_source, package)
    project = tmp_path / "projects" / "demo"
    if broken == "manifest":
        scaffold(project.parent, "demo")
        (project / "plugin.toml").write_text("invalid TOML [", encoding="utf-8")
    store.add_record(project)
    monkeypatch.setattr(PluginCliService, "_path_policy", lambda self: policy)
    monkeypatch.setattr(PluginCliService, "_apply_installed_package_identity", lambda self, plan, **kwargs: plan)

    service = PluginCliService()
    result = service._plan_install_sync(package=str(package), plugins_root=None, profiles_root=None)
    assert result["action"] == "blocked"
    assert result["reason"] == "project_source_conflict"
    assert result["project_sources"] == [str(project)]
    assert not (policy.user_plugins_root / "demo").exists()
    unrelated = store.add_record(tmp_path / "projects" / "unrelated")
    monkeypatch.setattr(store, "list_records", lambda: [unrelated])
    assert service._plan_install_sync(package=str(package), plugins_root=None, profiles_root=None)["action"] == "install"
    def unreadable():
        raise ServerDomainError(code="PROJECT_STORE_INVALID", message="broken store", status_code=500)
    monkeypatch.setattr(store, "list_records", unreadable)
    assert service._plan_install_sync(package=str(package), plugins_root=None, profiles_root=None)["action"] == "install"


@pytest.mark.parametrize("broken", ["missing", "manifest"])
def test_install_plans_reserve_ids_of_broken_kebab_projects(tmp_path, monkeypatch, broken):
    """A broken `demo-plugin/` project must still reserve `demo_plugin` (#3724).

    The manifest cannot be inspected, so the directory name is the only identity
    left; it has to be matched with the loader's rule instead of an exact string
    compare, otherwise a conflicting package can be installed over it.
    """
    from plugin.neko_plugin_cli.core.build import PluginBuilder
    from plugin.server.application.plugin_cli.service import PluginCliService

    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin", user_plugins_root=tmp_path / "user",
        package_artifacts_root=tmp_path / "packages", package_profiles_root=tmp_path / "profiles",
    )
    package_source = scaffold(tmp_path / "package-source", "demo_plugin")
    package = policy.package_artifacts_root / "demo_plugin.neko-plugin"
    PluginBuilder(source_only_roots=(package_source,)).build_plugin(package_source, package)
    project = tmp_path / "projects" / "demo-plugin"
    if broken == "manifest":
        project.mkdir(parents=True)
        (project / "plugin.toml").write_text("invalid TOML [", encoding="utf-8")
    store.add_record(project)
    monkeypatch.setattr(PluginCliService, "_path_policy", lambda self: policy)
    monkeypatch.setattr(PluginCliService, "_apply_installed_package_identity", lambda self, plan, **kwargs: plan)

    service = PluginCliService()
    result = service._plan_install_sync(package=str(package), plugins_root=None, profiles_root=None)

    assert result["action"] == "blocked"
    assert result["reason"] == "project_source_conflict"
    assert result["project_sources"] == [str(project)]
    assert not (policy.user_plugins_root / "demo_plugin").exists()


@pytest.mark.asyncio
async def test_refresh_registry_and_remove_project_never_resurrect_removed_project(
    isolated, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import threading

    from plugin.server.application import plugin_projects

    project_dir = scaffold(tmp_path / "projects", "ghost_proj")
    record = store.add_record(project_dir)

    entered_discovery = threading.Event()
    release_discovery = threading.Event()
    real_discover = registry_service._discover_registry_snapshot_sync

    def _paused_discover(roots, *, read_cache=None):
        snap = real_discover(roots, read_cache=read_cache)
        entered_discovery.set()
        release_discovery.wait(timeout=5.0)
        return snap

    monkeypatch.setattr(registry_service, "_discover_registry_snapshot_sync", _paused_discover)

    refresh_task = asyncio.create_task(
        registry_service.PluginRegistryService().refresh_registry()
    )
    await asyncio.to_thread(entered_discovery.wait, 5.0)

    remove_task = asyncio.create_task(plugin_projects.remove_project(record.project_id))
    await asyncio.sleep(0.05)
    # remove_project must wait on plugin_operation_lock while refresh_registry holds it.
    assert not remove_task.done()

    release_discovery.set()
    await refresh_task
    await remove_task

    assert "ghost_proj" not in state.plugins
    # Subsequent refresh must also keep ghost_proj evicted even though plugin.toml stays on disk.
    monkeypatch.setattr(
        registry_service, "_discover_registry_snapshot_sync", real_discover
    )
    await registry_service.PluginRegistryService().refresh_registry()
    assert "ghost_proj" not in state.plugins
    assert (project_dir / "plugin.toml").is_file()


def test_refresh_sync_aborts_ghost_project_apply_and_purges_stale_project_metadata(
    isolated, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = scaffold(tmp_path / "projects", "raced_proj")
    record = store.add_record(project_dir)

    svc = registry_service.PluginRegistryService()
    svc._refresh_registry_sync()
    assert "raced_proj" in state.plugins

    # Case 1: orphan PROJECT_SOURCE already in state.plugins after store removal -> purged on refresh.
    store.remove_record(record.project_id)
    result = svc._refresh_registry_sync()
    assert "raced_proj" not in state.plugins
    assert "raced_proj" in result["removed"]

    # Case 2: concurrent store.remove_record between discovery and _apply_discovery_record_sync.
    record2 = store.add_record(project_dir)
    real_apply = registry_service._apply_discovery_record_sync

    def _remove_then_apply(rec, **kwargs):
        if rec.plugin_id == "raced_proj":
            try:
                store.remove_record(record2.project_id)
            except ServerDomainError:
                pass
        return real_apply(rec, **kwargs)

    monkeypatch.setattr(registry_service, "_apply_discovery_record_sync", _remove_then_apply)
    result2 = svc._refresh_registry_sync()
    assert result2["failed"] == []
    assert "raced_proj" not in state.plugins

    # Case 3: _refresh_plugin_sync raises 404 PLUGIN_CONFIG_NOT_FOUND without resurrecting.
    record3 = store.add_record(project_dir)

    def _remove3_then_apply(rec, **kwargs):
        if rec.plugin_id == "raced_proj":
            try:
                store.remove_record(record3.project_id)
            except ServerDomainError:
                pass
        return real_apply(rec, **kwargs)

    monkeypatch.setattr(registry_service, "_apply_discovery_record_sync", _remove3_then_apply)
    with pytest.raises(ServerDomainError) as err_info:
        svc._refresh_plugin_sync("raced_proj")
    assert err_info.value.code == "PLUGIN_CONFIG_NOT_FOUND"
    assert "raced_proj" not in state.plugins
    assert store.list_records() == []


def test_apply_discovery_record_sync_with_default_none_snapshot_and_concurrent_remove(
    isolated, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = scaffold(tmp_path / "projects", "ghost_none_snap")
    record = store.add_record(project_dir)
    snapshot = registry_service._discover_registry_snapshot_sync((isolated,))
    disc = next(rec for rec in snapshot.records if rec.plugin_id == "ghost_none_snap")

    real_register = registry_service.register_plugin

    def _register_then_remove(*args, **kwargs):
        resolved_id = real_register(*args, **kwargs)
        store.remove_record(record.project_id)
        return resolved_id

    monkeypatch.setattr(registry_service, "register_plugin", _register_then_remove)

    with pytest.raises(ServerDomainError) as err_info:
        registry_service._apply_discovery_record_sync(disc)

    assert err_info.value.code == "PLUGIN_CONFIG_NOT_FOUND"
    assert "ghost_none_snap" not in state.plugins
    assert store.list_records() == []


def test_source_replacement_concurrent_project_removal_restores_non_project_entry(
    isolated, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_dir = tmp_path / "user_plugins" / "shared_id"
    user_dir.mkdir(parents=True)
    user_cfg = user_dir / "plugin.toml"
    user_cfg.write_text(
        '[plugin]\nid = "shared_id"\nname = "User"\nversion = "0.1.0"\n'
        'entry = "plugins.shared_id:Plugin"\n',
        encoding="utf-8",
    )
    with state.acquire_plugins_write_lock():
        state.plugins["shared_id"] = {
            "id": "shared_id",
            "name": "User",
            "source": "user",
            "config_path": str(user_cfg.resolve()),
            "entry_point": "plugins.shared_id:Plugin",
        }
    existing_snapshot = state.get_plugins_snapshot()

    project_dir = scaffold(tmp_path / "projects", "shared_id")
    record = store.add_record(project_dir)
    snapshot = registry_service._discover_registry_snapshot_sync((isolated,))
    disc = next(rec for rec in snapshot.records if rec.plugin_id == "shared_id")
    # Force source_replacement onto the pre-existing non-project ID.
    disc.meta_payload["source"] = registry_service.PROJECT_SOURCE
    disc.meta_payload["project_id"] = record.project_id

    calls = {"count": 0}
    real_list_records = store.list_records

    def _list_records_remove_on_second():
        calls["count"] += 1
        if calls["count"] == 1:
            return real_list_records()
        return []

    monkeypatch.setattr(store, "list_records", _list_records_remove_on_second)
    # Exercise source_replacement restoring a non-project entry left in state.plugins
    # when the project is concurrently removed before the second check.
    existing_snapshot["shared_id"] = {
        **existing_snapshot["shared_id"],
        "source": registry_service.PROJECT_SOURCE,
    }
    with pytest.raises(ServerDomainError) as err_info:
        registry_service._apply_discovery_record_sync(
            disc,
            existing_snapshot=existing_snapshot,
            preferred_runtime_plugin_id="shared_id",
        )

    assert err_info.value.code == "PLUGIN_CONFIG_NOT_FOUND"
    assert state.plugins["shared_id"]["config_path"] == str(user_cfg.resolve())
    assert state.plugins["shared_id"]["source"] == "user"


def test_apply_discovery_record_sync_second_project_read_error_restores_prior_entry(
    isolated, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = scaffold(tmp_path / "projects", "err_restore_proj")
    record = store.add_record(project_dir)
    snapshot = registry_service._discover_registry_snapshot_sync((isolated,))
    disc = next(rec for rec in snapshot.records if rec.plugin_id == "err_restore_proj")

    old_cfg = tmp_path / "old" / "plugin.toml"
    prior_entry = {
        "id": "err_restore_proj",
        "name": "Prior",
        "source": registry_service.PROJECT_SOURCE,
        "project_id": record.project_id,
        "config_path": str(old_cfg.resolve()),
        "entry_point": "plugins.err_restore_proj:Plugin",
    }
    with state.acquire_plugins_write_lock():
        state.plugins["err_restore_proj"] = dict(prior_entry)
    existing_snapshot = state.get_plugins_snapshot()

    # Case 1: Error during second read restores prior_meta.
    real_list = store.list_records
    count = {"n": 0}

    def _raise_on_second():
        count["n"] += 1
        if count["n"] == 1:
            return real_list()
        raise ServerDomainError(code="STORE_UNAVAILABLE", message="io error", status_code=500)

    monkeypatch.setattr(store, "list_records", _raise_on_second)
    with pytest.raises(ServerDomainError, match="io error"):
        registry_service._apply_discovery_record_sync(
            disc,
            existing_snapshot=existing_snapshot,
            preferred_runtime_plugin_id="err_restore_proj",
        )
    assert state.plugins["err_restore_proj"]["config_path"] == prior_entry["config_path"]

    # Case 2: Error during second read with no prior entry removes newly written base entry.
    with state.acquire_plugins_write_lock():
        state.plugins.clear()
    count["n"] = 0
    with pytest.raises(ServerDomainError, match="io error"):
        registry_service._apply_discovery_record_sync(disc)
    assert "err_restore_proj" not in state.plugins
    store.remove_record(record.project_id)
