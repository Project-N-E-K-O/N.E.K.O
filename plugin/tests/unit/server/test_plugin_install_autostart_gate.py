"""Every install path withholds autostart until explicit auto-start approval.

A package may declare ``plugin_runtime.auto_start = true``. A fresh local
install still persists the auto-start preference as off and withholds launch
until the user turns that switch on. An omitted ``auto_start`` is already off.

The guard here is on ``install()`` rather than on any one source-recording
helper. Hanging it off ``_record_requested_install_source`` looked equivalent
and was not: ``upload_and_install`` records its source separately and never
calls that helper, so uploaded plugins — the ones most worth gating — skipped
the check entirely.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugin import settings as plugin_settings
from plugin.neko_plugin_cli.core.metadata_probe import write_packaged_metadata
from plugin.neko_plugin_cli.public import build_bundle, build_plugin
from plugin.server.application.plugin_cli import service as cli_service
from plugin.server.infrastructure import packaged_metadata

pytestmark = pytest.mark.plugin_unit


@pytest.fixture(autouse=True)
def _isolate_host_state_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from plugin.server.infrastructure import autostart_approvals

    state_dir = tmp_path_factory.mktemp("autostart_gate_state")
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(state_dir / "plugin_host_state.json"))
    autostart_approvals._reset_cache_for_testing()
    yield
    autostart_approvals._reset_cache_for_testing()


def _write_test_plugin(parent: Path, plugin_id: str, *, version: str = "1.0.0", auto_start: bool = True) -> Path:
    plugin_dir = parent / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\n'
        f'version = "{version}"\ntype = "plugin"\n'
        f'entry = "plugin.plugins.{plugin_id}:Plugin"\n'
        f"[plugin_runtime]\nauto_start = {'true' if auto_start else 'false'}\n",
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("class Plugin:\n    pass\n", encoding="utf-8")
    return plugin_dir


def _setup_real_cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from plugin.server.application.plugins.installation_transactions import transaction as tx_mod
    from plugin.server.infrastructure import authoring_project_store, autostart_approvals, host_state_store, runtime_overrides

    user_root = tmp_path / "user"
    builtin_root = tmp_path / "builtin"
    packages_root = tmp_path / "packages"
    profiles_root = tmp_path / "profiles"
    state_root = tmp_path / "state"
    for d in (user_root, builtin_root, packages_root, profiles_root, state_root):
        d.mkdir(parents=True, exist_ok=True)
    for key, val in (
        ("USER_PLUGIN_CONFIG_ROOT", user_root),
        ("BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root),
        ("USER_PLUGIN_PACKAGES_ROOT", packages_root),
        ("USER_PACKAGE_PROFILES_ROOT", profiles_root),
        ("PLUGIN_STATE_ROOT", state_root),
    ):
        monkeypatch.setattr(plugin_settings, key, val)
    monkeypatch.setattr(plugin_settings, "get_user_plugin_exec_root", lambda **_k: user_root)
    monkeypatch.setattr(plugin_settings, "get_plugin_state_root", lambda: state_root)
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    monkeypatch.setattr(authoring_project_store, "list_records", lambda: [])
    host_state_store.reset_host_state_store_for_testing()
    autostart_approvals._reset_cache_for_testing()
    runtime_overrides.reset_cache_for_testing()
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: None)

    async def _not_running(_pid: str) -> bool:
        return False

    async def _noop(*_a, **_k) -> None:
        return None

    monkeypatch.setattr(tx_mod, "plugin_is_running", _not_running)
    monkeypatch.setattr(tx_mod, "evict_replaced_plugin_modules", lambda _pid: None)
    monkeypatch.setattr(tx_mod, "revoke_hot_reload_recovery", lambda _pid: None)
    monkeypatch.setattr(cli_service, "notify_install_committed_async", _noop)
    return SimpleNamespace(
        root=tmp_path,
        user=user_root,
        builtin=builtin_root,
        packages=packages_root,
        profiles=profiles_root,
        state=state_root,
        service=cli_service.PluginCliService(),
    )


@pytest.mark.asyncio
async def test_a_plain_install_marks_the_plugin_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single-plugin fresh ``install()`` atomically records pending autostart and off preference."""
    from plugin.server.infrastructure import autostart_approvals, host_state_store, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    pkg = env.packages / "brand_new.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "brand_new", auto_start=True), pkg)

    await env.service.install(package=str(pkg))

    assert not autostart_approvals.is_autostart_approved("brand_new"), (
        "全新安装没有登记待批准，插件会在下一次开机自己跑起来"
    )
    assert runtime_overrides.get_runtime_auto_start_override("brand_new") is False
    rec = host_state_store.get_host_state_store().get_install_record("brand_new")
    assert rec is not None and rec["removed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("install", ["generation", "registered", "custom"])
@pytest.mark.parametrize("initial", ["new", "sibling", "legacy", "scoped"])
async def test_first_install_disables_only_the_installed_source(tmp_path, monkeypatch, install, initial):
    from plugin.server.application.plugins import registry_service
    from plugin.server.infrastructure import autostart_approvals, host_state_store, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    root = env.user / "custom" if install == "custom" else env.user
    root.mkdir(exist_ok=True)
    other_root = tmp_path / "other"
    monkeypatch.setattr(registry_service, "PLUGIN_CONFIG_ROOTS", (root, other_root))
    monkeypatch.setattr(registry_service.state, "plugins", {})
    monkeypatch.setattr(registry_service.state, "_snapshot_cache", {})
    plugin_id = "demo_x"
    key = runtime_overrides.runtime_override_key
    source = key(plugin_id, root / plugin_id / "plugin.toml", conflicting=True)
    if initial in ("sibling", "legacy"):
        original = _write_test_plugin(other_root, plugin_id).rename(other_root / "demo-x")
        sibling = key(plugin_id, original / "plugin.toml", conflicting=True)
        if initial == "legacy":
            runtime_overrides.set_runtime_override(plugin_id, False)
            assert (await registry_service.PluginRegistryService().refresh_registry())["failed"] == []
            with registry_service.state.acquire_plugins_read_lock():
                assert registry_service.state.plugins[plugin_id]["runtime_override_key"] == plugin_id
        else:
            runtime_overrides.set_runtime_override(plugin_id, False, auto_start=True, preference_source=sibling)
    elif initial == "scoped":
        runtime_overrides.set_runtime_override(source, False, auto_start=True)

    package = env.packages / "demo_x.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", plugin_id), package)
    result = await env.service.install(
        package=str(package), plugins_root=str(root), use_staging=install == "generation",
    )
    target = Path(result["installed_plugins"][0]["target_dir"])
    assert key(plugin_id, target / "plugin.toml", conflicting=True) == source
    assert not autostart_approvals.is_autostart_approved(plugin_id)
    assert autostart_approvals.is_autostart_approved(source)

    if initial == "legacy" and install == "custom":
        # A restart before the next registry refresh must not lose the owner.
        with registry_service.state.acquire_plugins_write_lock():
            registry_service.state.plugins.clear()
    runtime_overrides.reset_cache_for_testing()
    assert (await registry_service.PluginRegistryService().refresh_registry())["failed"] == []
    with registry_service.state.acquire_plugins_read_lock():
        preferences = {
            Path(meta["config_path"]).parent: (meta["runtime_enabled"], meta["runtime_auto_start"])
            for meta in registry_service.state.plugins.values()
        }
    expected = {target: (initial != "scoped", False)}
    if initial in ("sibling", "legacy"):
        expected[original] = (False, True)
    assert preferences == expected
    if initial == "new":
        runtime = host_state_store.get_host_state_store().get_runtime_record(plugin_id)
        assert runtime.get("preference_source") == source


@pytest.mark.asyncio
async def test_the_mark_lands_before_any_source_recording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local ``upload_and_install`` routes through CommitFlip and gates autostart atomically."""
    from plugin.server.infrastructure import autostart_approvals, host_state_store, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    pkg = tmp_path / "uploaded_one.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "uploaded_one", auto_start=True), pkg)

    await env.service.upload_and_install(filename=pkg.name, package_path=str(pkg))

    assert not autostart_approvals.is_autostart_approved("uploaded_one")
    assert runtime_overrides.get_runtime_auto_start_override("uploaded_one") is False
    rec = host_state_store.get_host_state_store().get_install_record("uploaded_one")
    assert rec is not None and rec["channel"] == "imported"


def _installed(tmp_path: Path, directory_name: str, manifest_id: str) -> dict:
    """One ``installed_plugins`` row, with a real manifest on disk behind it."""
    target = tmp_path / directory_name
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.toml").write_text(
        "\n".join(["[plugin]", f"id = '{manifest_id}'", ""]), encoding="utf-8"
    )
    # Install results have no plugin_id field: InstalledPlugin carries target_plugin_id,
    # whose value is the directory name.
    return {"target_plugin_id": directory_name, "target_dir": str(target)}


def test_the_gate_does_not_consult_the_registry_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"Is this plugin new?" is the install plan's answer, not the registry's.

    A refresh that overlaps the install can register the freshly written
    directory before the gate runs; if the gate asked ``state.plugins`` it would
    see the plugin as pre-existing and skip it, so a race would silently grant
    autostart to a plugin the user never started (greptile). A stale registry
    produces the mirror error (codex). Upgrades are excluded at the call site
    instead — the replace exit does not call this at all.

    Mutation: re-add an ``already_known`` check against ``state.plugins``.
    """
    calls: list[str] = []
    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.mark_autostart_pending",
        calls.append,
    )
    from plugin.core.state import state

    # Concurrent refresh already registered it; that must not bypass approval.
    monkeypatch.setattr(
        state, "plugins", {"already_seen": {"id": "already_seen"}}, raising=False
    )
    monkeypatch.setattr(
        state, "acquire_plugins_read_lock",
        lambda: pytest.fail("A fresh ID without legacy toggles must not wait for registry access"),
    )

    cli_service._mark_new_install_awaiting_autostart(
        {"installed_plugins": [_installed(tmp_path, "already_seen", "already_seen")]}
    )

    assert calls == ["already_seen"], (
        f"并发刷新抢先登记之后，这个插件就绕过了批准闸：{calls}"
    )


@pytest.mark.asyncio
async def test_an_upgrade_never_reaches_the_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replacing an already-approved plugin preserves its autostart approval and switch state."""
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    store = host_state_store.get_host_state_store()
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=env.builtin,
        user_root=env.user,
        scanner=PluginDirectoryScanner(env.builtin, env.user),
        host_state_store=store,
    )
    manager.load()
    set_global_manager(manager)
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: manager)

    v1 = env.packages / "demo-1.0.0.neko-plugin"
    v2 = env.packages / "demo-2.0.0.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src1", "demo", version="1.0.0"), v1)
    build_plugin(_write_test_plugin(tmp_path / "src2", "demo", version="2.0.0"), v2)

    try:
        await env.service.install(package=str(v1), install_source="imported")
        assert autostart_approvals.clear_autostart_pending("demo") is True
        runtime_overrides.set_runtime_auto_start_override("demo", True)

        plan = await env.service.plan_install(package=str(v2))
        assert plan["action"] == "upgrade"
        await env.service.install(
            package=str(v2),
            install_source="imported",
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )

        assert autostart_approvals.is_autostart_approved("demo") is True
        assert runtime_overrides.get_runtime_auto_start_override("demo") is True
    finally:
        set_global_manager(None)


@pytest.mark.asyncio
async def test_a_builtin_override_install_is_gated_too(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Overriding an approved builtin gates autostart atomically in CommitFlip."""
    from plugin.core.state import state
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.application.plugins import lifecycle_service
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure import autostart_approvals, host_state_store

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    builtin_dir = _write_test_plugin(env.builtin, "demo_builtin", version="0.5.0")
    pkg = env.packages / "demo_builtin-1.0.0.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "demo_builtin", version="1.0.0"), pkg)
    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()

    store = host_state_store.get_host_state_store()
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=env.builtin,
        user_root=env.user,
        scanner=PluginDirectoryScanner(env.builtin, env.user),
        host_state_store=store,
    )
    manager.load()
    set_global_manager(manager)
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: manager)

    async def _refresh_registry() -> dict[str, object]:
        active = PluginCodeCatalog(
            user_exec_root=env.user,
            builtin_root=env.builtin,
            host_state_store=store,
        ).resolve_active_dir("demo_builtin", include_projects=False)
        with state.acquire_plugins_write_lock():
            state.plugins["demo_builtin"] = {
                "config_path": str((active or builtin_dir) / "plugin.toml"),
                "status": "stopped",
            }
        return {"ok": True}

    async def _validate_ok(**_kwargs: object) -> None:
        return None

    monkeypatch.setattr(lifecycle_service.plugin_registry_service, "refresh_registry", _refresh_registry)
    monkeypatch.setattr(lifecycle_service.plugin_registry_service, "validate_plugin_runtime_source", _validate_ok)

    assert autostart_approvals.is_autostart_approved("demo_builtin") is True
    try:
        await env.service.install_builtin_override(
            package=str(pkg),
            market_override={
                "channel": "market",
                "mode": "override_builtin",
                "override_confirmation": {
                    "builtin_manifest_sha256": hashlib.sha256(
                        (builtin_dir / "plugin.toml").read_bytes()
                    ).hexdigest(),
                },
                "market_detail": {
                    "plugin_market_id": "demo_builtin",
                    "version": "1.0.0",
                    "package_url": "https://example.invalid/demo_builtin.neko-plugin",
                    "package_sha256": pkg_sha,
                    "expected_plugin_toml_id": "demo_builtin",
                },
            },
        )
        assert autostart_approvals.is_autostart_approved("demo_builtin") is False
    finally:
        set_global_manager(None)
        with state.acquire_plugins_write_lock():
            state.plugins.pop("demo_builtin", None)


def test_the_gate_records_the_manifest_id_not_the_directory_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry keys plugins by their manifest id, so the gate must too.

    ``InstalledPlugin`` only carries ``target_plugin_id``, which is the
    directory name; this repo supports a directory whose name differs from
    ``[plugin].id``. Recording the directory name means the autostart filter
    looks up an id that was never registered and the gate silently does nothing
    (coderabbit).

    Mutation: drop ``_installed_manifest_plugin_id`` and fall back to the
    directory name.
    """
    calls: list[str] = []
    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.mark_autostart_pending",
        calls.append,
    )
    from plugin.core.state import state

    monkeypatch.setattr(state, "plugins", {}, raising=False)

    cli_service._mark_new_install_awaiting_autostart(
        {"installed_plugins": [_installed(tmp_path, "some_folder_2", "real_plugin_id")]}
    )

    assert calls == ["real_plugin_id"], (
        f"登记的是目录名而不是 manifest 里的 id，这道闸对该插件完全不生效：{calls}"
    )


def test_a_fresh_install_persists_auto_start_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch must be off the first time a plugin lands on disk.

    Mutation: stop calling ``_persist_first_install_autostart_off`` from
    ``_mark_new_install_awaiting_autostart``. A package that declares
    ``auto_start = true`` would then show the switch on.
    """
    target = tmp_path / "shipped_on"
    target.mkdir()
    (target / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                "id = 'shipped_on'",
                "",
                "[plugin_runtime]",
                "auto_start = true",
            ]
        ),
        encoding="utf-8",
    )
    from plugin.server.infrastructure.runtime_overrides import (
        get_runtime_auto_start_override,
        load_runtime_overrides,
    )

    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.mark_autostart_pending",
        lambda _plugin_id: True,
    )
    unrecorded = cli_service._mark_new_install_awaiting_autostart(
        {"installed_plugins": [{"target_plugin_id": "shipped_on", "target_dir": str(target)}]}
    )

    assert unrecorded == []
    assert get_runtime_auto_start_override("shipped_on") is False
    assert load_runtime_overrides()["shipped_on"]["auto_start"] is False


def test_packaging_probes_the_tree_it_ships(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Import and fingerprint must land on the staged copy, not the source.

    Build rules can exclude a file that decides which entries get registered.
    Importing the author's tree while fingerprinting the staged one produces a
    package carrying handlers derived from a file it does not contain — and the
    host's verification passes, because the hash was taken on what shipped
    (codex). So the probe reads the staged tree too.

    Mutation: probe ``source_dir`` and fingerprint ``target_dir``, the split
    this replaces.
    """
    from plugin.neko_plugin_cli.core import metadata_probe

    source_dir = tmp_path / "src"
    staged_dir = tmp_path / "staged"
    source_dir.mkdir()
    staged_dir.mkdir()
    for directory in (source_dir, staged_dir):
        (directory / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
        (directory / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    # File exists only in source and is excluded from the package by build rules.
    (source_dir / "dev_only.py").write_text("SECRET = 2\n", encoding="utf-8")
    assert packaged_metadata.compute_source_sha256(
        source_dir
    ) != packaged_metadata.compute_source_sha256(staged_dir), (
        "前提没成立：两棵树内容一样，这条守卫证明不了任何事"
    )

    probed: list[Path] = []

    class _Ctx:
        pid = "demo"
        entry = "demo.main:Plugin"
        conf: dict = {}
        pdata: dict = {}
        python_requirement_paths: list = []

    class _Isolated:
        entries_preview: list = []
        handlers: dict = {}
        entry_methods: dict = {}

    def _record_ctx(config_path, processed, logger, *, apply_user_overlays=True):
        probed.append(Path(config_path).parent)
        # Packages must exclude user overrides, or the author's machine profile gets exported.
        assert apply_user_overlays is False, (
            "打包期解析带上了用户覆盖：作者的 profile 会被写进发出去的元数据"
        )
        return _Ctx()

    monkeypatch.setattr(
        "plugin.core.registry._parse_single_plugin_config", _record_ctx
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.metadata_scanner"
        ".scan_plugin_metadata_isolated",
        lambda **_kwargs: _Isolated(),
    )

    written = write_packaged_metadata(source_dir=source_dir, target_dir=staged_dir)
    assert written is not None
    payload = json.loads(written.read_text(encoding="utf-8"))

    assert probed == [staged_dir.resolve()], (
        f"import 的是作者的源目录：包里可能带上一个自己都没装的文件推出来的 "
        f"handler，而哈希算的是装出来的那份，宿主校验还会通过：{probed}"
    )
    assert payload["source_sha256"] == packaged_metadata.compute_source_sha256(
        staged_dir
    ), "摘要算的是作者的源目录，用户机器上哈希的却是装出来的那份，两边永远对不上"
    assert "dev_only.py" not in payload["source_files"], (
        f"文件清单里有一个根本没进包的文件：{payload['source_files']}"
    )


def test_a_stale_metadata_file_that_cannot_be_removed_fails_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Better no package than a package that lies about its own contents.

    The exporter archives whatever is in the staging directory. If the probe
    failed and the stale copy survives, the package ships an earlier build's
    handlers while the warning claims it shipped none (codex).

    Mutation: warn and return ``None`` instead of raising.
    """
    from plugin.neko_plugin_cli.core import metadata_probe

    source = tmp_path / "src"
    source.mkdir()
    (source / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
    target = tmp_path / "staged"
    target.mkdir()
    stale = target / packaged_metadata.PACKAGED_METADATA_FILENAME
    stale.write_text('{"schema_version": 1}', encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise metadata_probe.MetadataProbeError("optional dependency missing")

    monkeypatch.setattr(metadata_probe, "derive_plugin_metadata", _boom)

    def _refuse_unlink(_self):
        raise PermissionError("read-only attribute")

    monkeypatch.setattr(Path, "unlink", _refuse_unlink)

    with pytest.raises(metadata_probe.MetadataProbeError) as excinfo:
        write_packaged_metadata(source_dir=source, target_dir=target)
    assert "stale" in str(excinfo.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_reload_counts_as_the_user_starting_a_plugin(
    monkeypatch: pytest.MonkeyPatch,
    automatic: bool,
) -> None:
    """Manual reload records runtime intent; automatic reload does not.

    Neither path grants auto-start approval.
    """
    from plugin.server.application.plugins import lifecycle_service
    calls = []

    async def start(self, plugin_id, **kwargs):
        calls.append(kwargs)
        return {"success": True}

    async def stop(self, plugin_id, **kwargs):
        return {"success": True}

    monkeypatch.setattr(lifecycle_service, "_plugin_is_running_sync", lambda pid: automatic)
    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "start_plugin", start)
    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "stop_plugin", stop)
    await lifecycle_service.PluginLifecycleService().reload_plugin("intent-probe", only_if_running=automatic)
    assert calls == [{"persist_user_intent": not automatic}]


@pytest.mark.parametrize("sync_auto_start", [False, True])
@pytest.mark.parametrize("previous_ids", [(), ("demo",)])
def test_manual_start_keeps_autostart_approval_pending(
    monkeypatch: pytest.MonkeyPatch,
    sync_auto_start: bool,
    previous_ids: tuple[str, ...],
) -> None:
    """Start/reload must not approve either runtime or previous plugin IDs."""
    from plugin.server.application.plugins import lifecycle_service

    cleared: list[str] = []
    monkeypatch.setattr(lifecycle_service, "PLUGIN_SYNC_AUTO_START_ON_TOGGLE", sync_auto_start)
    monkeypatch.setattr(
        lifecycle_service, "clear_autostart_pending", lambda pid: cleared.append(pid) or False
    )
    monkeypatch.setattr(lifecycle_service, "migrate_runtime_override", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle_service, "set_runtime_override", lambda *a, **k: None)

    assert lifecycle_service._persist_user_runtime_intent(
        "demo_1", True, previous_plugin_ids=previous_ids
    ) is True
    assert cleared == []


def test_metadata_is_obtained_before_the_host_process_starts(tmp_path: Path) -> None:
    """The metadata import must not run concurrently with the plugin's own.

    ``start_plugin`` starts the real process, which imports the plugin. Doing
    the metadata import after that means two concurrent imports of the same
    module: a plugin that takes a file lock, binds a port or starts a singleton
    at import time fails the second one, lifecycle cleanup kills the healthy
    host, and the start is reported as failed (codex). Before this PR the scan
    happened inside ``refresh_plugin``, ahead of the host; refresh no longer
    scans, so the ordering has to be restored here.

    Mutation: move the metadata block back below ``_start_host_with_timeout``.
    """
    import inspect

    from plugin.server.application.plugins import lifecycle_service

    # The function body now lives in _start_plugin_under_lock; start_plugin is a thin locking wrapper,
    # allowing each autostart wave to run concurrently while locked (see start_plugins_batch).
    # Assert metadata retrieval relative to host startup: the ordering is unchanged, only relocated.
    source = inspect.getsource(lifecycle_service.PluginLifecycleService._start_plugin_under_lock)
    metadata_at = source.find("_read_packaged_isolated_metadata")
    host_start_at = source.find("_start_host_with_timeout(")
    clamp_at = source.find("startup_timeout_value = _clamp_step_timeout(")
    assert -1 not in (metadata_at, host_start_at, clamp_at), "前提没成立：三个点都要在"
    assert metadata_at < host_start_at, (
        "元数据 import 排在 host 启动之后，会和插件进程自己的 import 并发"
    )
    # Metadata retrieval itself takes up to scan_timeout, so calculate the startup limit afterward;
    # calculating before retrieval yields an expired snapshot at actual startup and extends reload startup
    # by one metadata scan per plugin beyond the intended limit.
    assert metadata_at < clamp_at < host_start_at, (
        "启动超时的钳位没有夹在取元数据和启动之间，算出来的是过期预算"
    )


def test_the_packaged_metadata_file_is_staged_only_once(tmp_path: Path) -> None:
    """Repo plugins already ship the file, so copying then writing double-counts.

    ``PayloadBuildResult`` sorts its file list but does not de-duplicate, so a
    path recorded twice inflates ``staged_file_count`` and makes
    ``--keep-staging`` list the same file twice (coderabbit).

    Mutation: append unconditionally instead of going through
    ``_record_staged_file``.
    """
    from plugin.neko_plugin_cli.core import build as build_module

    already = tmp_path / "plugin.meta.json"
    already.write_text("{}", encoding="utf-8")
    staged = [already]

    build_module._record_staged_file(staged, already)
    assert staged == [already], f"同一个文件被记了两次：{staged}"

    another = tmp_path / "main.py"
    another.write_text("", encoding="utf-8")
    build_module._record_staged_file(staged, another)
    assert staged == [already, another], "新文件反而没被记上"


def test_approval_is_not_granted_when_the_preference_fails_to_persist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed runtime preference write leaves auto-start approval pending."""
    from plugin.server.application.plugins import lifecycle_service
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure.runtime_overrides import (
        RuntimeOverridePersistenceError,
    )

    cleared: list[str] = []

    def _clear(plugin_id: str) -> bool:
        cleared.append(plugin_id)
        return True

    monkeypatch.setattr(lifecycle_service, "clear_autostart_pending", _clear)

    def _boom(*_args, **_kwargs):
        raise RuntimeOverridePersistenceError("disk said no")

    monkeypatch.setattr(lifecycle_service, "set_runtime_override", _boom)
    monkeypatch.setattr(lifecycle_service, "migrate_runtime_override", _boom)

    with pytest.raises(ServerDomainError):
        lifecycle_service._persist_user_runtime_intent("brand_new", True)

    assert cleared == [], (
        "偏好没写成却已经把批准位清了，重启后这个插件会凭 manifest 默认值自启"
    )


@pytest.mark.asyncio
async def test_the_override_gate_is_written_before_the_source_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CommitFlip sets pending gate before post-commit validation and RollbackFlip restores approval."""
    from plugin.core.state import state
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.application.plugins import lifecycle_service
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.source_switch import SourceSwitchError
    from plugin.server.infrastructure import autostart_approvals, host_state_store

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    builtin_dir = _write_test_plugin(env.builtin, "demo_builtin", version="0.5.0")
    pkg = env.packages / "demo_builtin-1.0.0.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "demo_builtin", version="1.0.0"), pkg)
    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()

    store = host_state_store.get_host_state_store()
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=env.builtin,
        user_root=env.user,
        scanner=PluginDirectoryScanner(env.builtin, env.user),
        host_state_store=store,
    )
    manager.load()
    set_global_manager(manager)
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: manager)

    observed_during_validate: list[bool] = []

    async def _refresh_registry() -> dict[str, object]:
        active = PluginCodeCatalog(
            user_exec_root=env.user,
            builtin_root=env.builtin,
            host_state_store=store,
        ).resolve_active_dir("demo_builtin", include_projects=False)
        with state.acquire_plugins_write_lock():
            state.plugins["demo_builtin"] = {
                "config_path": str((active or builtin_dir) / "plugin.toml"),
                "status": "stopped",
            }
        return {"ok": True}

    async def _validate_fails(**_kwargs: object) -> None:
        observed_during_validate.append(autostart_approvals.is_autostart_approved("demo_builtin"))
        raise RuntimeError("injected post-commit validation failure")

    monkeypatch.setattr(lifecycle_service.plugin_registry_service, "refresh_registry", _refresh_registry)
    monkeypatch.setattr(lifecycle_service.plugin_registry_service, "validate_plugin_runtime_source", _validate_fails)

    try:
        with pytest.raises(SourceSwitchError) as exc_info:
            await env.service.install_builtin_override(
                package=str(pkg),
                market_override={
                    "channel": "market",
                    "mode": "override_builtin",
                    "override_confirmation": {
                        "builtin_manifest_sha256": hashlib.sha256(
                            (builtin_dir / "plugin.toml").read_bytes()
                        ).hexdigest(),
                    },
                    "market_detail": {
                        "plugin_market_id": "demo_builtin",
                        "version": "1.0.0",
                        "package_url": "https://example.invalid/demo_builtin.neko-plugin",
                        "package_sha256": pkg_sha,
                        "expected_plugin_toml_id": "demo_builtin",
                    },
                },
            )
        assert exc_info.value.rollback_code == "override_rollback_completed"
        assert observed_during_validate == [False]
        assert autostart_approvals.is_autostart_approved("demo_builtin") is True
    finally:
        set_global_manager(None)
        with state.acquire_plugins_write_lock():
            state.plugins.pop("demo_builtin", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_builtin", [True, False], ids=["restore-builtin", "remove-only"])
async def test_uninstalling_clears_the_pending_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_builtin: bool
) -> None:
    """The record belongs to the code that was just removed.

    Uninstalling an override restores the builtin — which the user had
    autostarting before — so the atomic ``HostStateStore`` commit flip must
    clear the pending gate (setting ``autostart_approved=True`` when restoring
    a builtin, or dropping the plugin entry when removing outright) so neither
    the restored builtin nor a later reinstall inherits a stale pending record.
    """
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        PluginInstallationTransaction,
    )
    from plugin.server.infrastructure import autostart_approvals
    from plugin.server.infrastructure.host_state_store import (
        get_host_state_store,
        make_install_key,
    )

    user_exec = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    state_root = tmp_path / "state" / "plugins"
    user_exec.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    state_root.mkdir(parents=True)

    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    autostart_approvals._reset_cache_for_testing()

    rel_code_path = ".g/11223344/demo"
    gen_dir = user_exec / rel_code_path
    gen_dir.mkdir(parents=True)
    (gen_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    if has_builtin:
        builtin_dir = builtin_root / "demo"
        builtin_dir.mkdir(parents=True)
        (builtin_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    store = get_host_state_store()

    def _seed(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "plugin_id": "demo",
            "channel": "imported",
            "reason": "user_requested",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "source_detail": {
                "package_filename": "demo.neko-plugin",
                "package_sha256": "a" * 64,
                "package_id": "demo",
            },
            "removed": False,
        }

    store.mutate(_seed)
    assert autostart_approvals.mark_autostart_pending("demo")
    assert not autostart_approvals.is_autostart_approved("demo")

    async def _not_running(_pid: str) -> bool:
        return False

    async def _noop_async(*_args, **_kwargs) -> None:
        return None

    catalog = PluginCodeCatalog(
        user_exec_root=user_exec,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=lambda: [],
    )
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_not_running,
        refresh_registry=_noop_async,
        remove_runtime_metadata=lambda _pid: None,
        clear_llm_tools=lambda _pid: None,
        evict_modules=lambda _pid: None,
        forget_consent=lambda _pid: None,
        forget_capability_analysis=lambda _pid: None,
        schedule_capability_analysis=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
        runtime_data_root=tmp_path / "runtime",
    )
    try:
        result = await tx.uninstall("demo", verify_ownership=True)
        assert result.restored_builtin is has_builtin
        assert autostart_approvals.is_autostart_approved("demo"), (
            "卸载没有清掉待批准记录：恢复出来的内置插件或后续重装会被属于已删除代码的记录拦住"
        )
        snapshot = store.snapshot()
        if has_builtin:
            assert snapshot["plugins"]["demo"]["runtime"]["autostart_gate"] == "approved"
        else:
            assert "demo" not in snapshot["plugins"]
    finally:
        autostart_approvals._reset_cache_for_testing()


@pytest.mark.asyncio
async def test_a_failed_rollback_keeps_the_override_gated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When RollbackFlip cannot revert HostStateStore after commit, the override remains gated."""
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        InstallTransactionError,
        InstallTransactionRequest,
        PluginInstallationTransaction,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    _write_test_plugin(env.builtin, "demo_builtin", version="0.5.0")
    store = hss.get_host_state_store()
    catalog = PluginCodeCatalog(
        user_exec_root=env.user,
        builtin_root=env.builtin,
        host_state_store=store,
        project_records_provider=lambda: [],
    )
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: __import__("asyncio").sleep(0, result=False),
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    writes = {"count": 0}
    orig_write = hss.atomic_write_json

    def _fail_second_write(*args, **kwargs):
        writes["count"] += 1
        if writes["count"] >= 2:
            raise OSError("disk failed during RollbackFlip")
        return orig_write(*args, **kwargs)

    monkeypatch.setattr(hss, "atomic_write_json", _fail_second_write)

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text('[plugin]\nid = "demo_builtin"\n', encoding="utf-8")
        return {}

    async def _fail_validate(_new_dir: Path) -> None:
        raise RuntimeError("post-commit validation failed")

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo_builtin",
                channel="market",
                autostart_approved=False,
            ),
            prepare_payload=_prepare,
            post_commit_validate=_fail_validate,
        )

    assert exc_info.value.rollback_status == "incomplete"
    assert not autostart_approvals.is_autostart_approved("demo_builtin")


@pytest.mark.asyncio
async def test_the_override_refuses_to_promote_without_a_durable_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When HostStateStore commit fails, override does not promote and rolls back cleanly."""
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.application.plugins.source_switch import SourceSwitchError
    from plugin.server.infrastructure import host_state_store as hss

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    builtin_dir = _write_test_plugin(env.builtin, "demo_builtin", version="0.5.0")
    pkg = env.packages / "demo_builtin-1.0.0.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "demo_builtin", version="1.0.0"), pkg)
    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()

    store = hss.get_host_state_store()
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=env.builtin,
        user_root=env.user,
        scanner=PluginDirectoryScanner(env.builtin, env.user),
        host_state_store=store,
    )
    manager.load()
    set_global_manager(manager)
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: manager)

    def _fail_write(*_args, **_kwargs) -> None:
        raise OSError("simulated host_state write failure")

    monkeypatch.setattr(hss, "atomic_write_json", _fail_write)

    try:
        with pytest.raises(SourceSwitchError) as exc_info:
            await env.service.install_builtin_override(
                package=str(pkg),
                market_override={
                    "channel": "market",
                    "mode": "override_builtin",
                    "override_confirmation": {
                        "builtin_manifest_sha256": hashlib.sha256(
                            (builtin_dir / "plugin.toml").read_bytes()
                        ).hexdigest(),
                    },
                    "market_detail": {
                        "plugin_market_id": "demo_builtin",
                        "version": "1.0.0",
                        "package_url": "https://example.invalid/demo_builtin.neko-plugin",
                        "package_sha256": pkg_sha,
                        "expected_plugin_toml_id": "demo_builtin",
                    },
                },
            )
        assert exc_info.value.stage == "commit_flip"
        assert exc_info.value.rollback_code == "override_rollback_completed"
        assert not list((env.user / ".g").glob("*/demo_builtin"))
    finally:
        set_global_manager(None)


@pytest.mark.asyncio
async def test_uninstall_fails_when_the_approval_record_cannot_be_cleared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Uninstall must fail atomically when ``HostStateStore`` cannot persist the clear.

    Under ``PluginInstallationTransaction``, clearing the autostart pending flag
    happens inside the single atomic ``HostStateStore.mutate`` flip. If disk
    persistence fails, uninstall must raise ``UninstallTransactionError`` at
    ``commit_flip``, leave the plugin code intact, and preserve the pending gate
    instead of reporting success with stale state on disk.
    """
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        PluginInstallationTransaction,
        UninstallTransactionError,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss
    from plugin.server.infrastructure.host_state_store import (
        HOST_STATE_WRITE_FAILED,
        get_host_state_store,
        make_install_key,
    )

    user_exec = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    user_exec.mkdir(parents=True)
    builtin_root.mkdir(parents=True)

    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    autostart_approvals._reset_cache_for_testing()

    rel_code_path = ".g/aabbccdd/demo"
    gen_dir = user_exec / rel_code_path
    gen_dir.mkdir(parents=True)
    (gen_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    store = get_host_state_store()

    def _seed(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "plugin_id": "demo",
            "channel": "imported",
            "reason": "user_requested",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "source_detail": {
                "package_filename": "demo.neko-plugin",
                "package_sha256": "a" * 64,
                "package_id": "demo",
            },
            "removed": False,
        }

    store.mutate(_seed)
    assert autostart_approvals.mark_autostart_pending("demo")
    assert not autostart_approvals.is_autostart_approved("demo")

    def _persist_fails(*_args, **_kwargs) -> None:
        raise OSError("simulated host state write failure")

    monkeypatch.setattr(hss, "atomic_write_json", _persist_fails)

    async def _not_running(_pid: str) -> bool:
        return False

    catalog = PluginCodeCatalog(
        user_exec_root=user_exec,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=lambda: [],
    )
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_not_running,
        check_root_separation=False,
        runtime_data_root=tmp_path / "runtime",
    )
    try:
        with pytest.raises(UninstallTransactionError) as excinfo:
            await tx.uninstall("demo", verify_ownership=True)
        assert excinfo.value.code == HOST_STATE_WRITE_FAILED
        assert excinfo.value.stage == "commit_flip"
        assert (gen_dir / "plugin.toml").is_file()
        assert not autostart_approvals.is_autostart_approved("demo"), (
            "持久化失败后内存态未回滚，批准位被误清"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


@pytest.mark.asyncio
async def test_a_lost_install_gate_is_reported_in_the_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed HostStateStore commit refuses the install and leaves zero code on disk."""
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import host_state_store as hss

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    pkg = env.packages / "stuck.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "stuck"), pkg)

    monkeypatch.setattr(
        hss,
        "atomic_write_json",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")),
    )

    with pytest.raises(ServerDomainError) as excinfo:
        await env.service.install(package=str(pkg))

    assert excinfo.value.code == hss.HOST_STATE_WRITE_FAILED
    assert not list((env.user / ".g").glob("*/stuck"))


@pytest.mark.asyncio
async def test_a_plain_install_is_refused_when_the_gate_cannot_persist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Corrupt HostStateStore refuses single-plugin install before promoting any generation."""
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import host_state_store as hss

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    pkg = env.packages / "newcomer.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "newcomer"), pkg)

    store = hss.get_host_state_store()
    store.path.write_text("{corrupt json", encoding="utf-8")
    store.refresh_if_changed(force=True)
    assert store.corrupt_locked is True

    with pytest.raises(ServerDomainError) as excinfo:
        await env.service.install(package=str(pkg))

    assert excinfo.value.code == hss.HOST_STATE_CORRUPT
    assert not list((env.user / ".g").glob("*/newcomer"))


@pytest.mark.asyncio
async def test_a_failed_install_restores_the_previous_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed pre-commit install leaves HostStateStore approval untouched and cleans up .g/."""
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import autostart_approvals

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    pkg = env.packages / "doomed.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "doomed"), pkg)

    assert autostart_approvals.is_autostart_approved("doomed") is True
    monkeypatch.setattr(
        env.service,
        "_extract_single_plugin_into_dir_sync",
        lambda **_k: (_ for _ in ()).throw(RuntimeError("install blew up")),
    )

    with pytest.raises(ServerDomainError):
        await env.service.install(package=str(pkg))

    assert autostart_approvals.is_autostart_approved("doomed") is True
    assert not list((env.user / ".g").glob("*/doomed"))


def test_every_approval_write_checks_whether_it_persisted() -> None:
    """No production call site may discard the durability result.

    ``mark_autostart_pending`` and ``clear_autostart_pending`` return whether
    the change reached disk. Ignoring that is how the gate silently stops
    working: a lost mark lets unapproved code autostart, a lost clear strands a
    record that blocks a plugin forever. Both directions have been shipped
    broken in this PR at different call sites, each time found by a reviewer
    rather than by the point tests — this checks all of them at once.

    Mutation: drop the result check from any single call site.
    """
    import ast
    from pathlib import Path as _Path

    import plugin as plugin_pkg

    root = _Path(plugin_pkg.__file__).parent
    watched = {"mark_autostart_pending", "clear_autostart_pending"}
    offenders: list[str] = []

    for path in root.rglob("*.py"):
        parts = path.parts
        if "tests" in parts or path.name == "autostart_approvals.py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            # Bare expression statement: called but return value discarded.
            if not isinstance(node, ast.Expr):
                continue
            for inner in ast.walk(node):
                name = None
                if isinstance(inner, ast.Name):
                    name = inner.id
                elif isinstance(inner, ast.Attribute):
                    name = inner.attr
                if name in watched:
                    offenders.append(f"{path.name}:{node.lineno}")
                    break

    assert not offenders, (
        "这些调用点把批准写入的成败扔掉了，闸门会在磁盘出问题时静默失效："
        f"{offenders}"
    )


@pytest.mark.asyncio
async def test_every_plugin_in_a_bundle_is_gated_before_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every plugin in a bundle is atomically registered as pending with auto_start=False."""
    from plugin.server.infrastructure import autostart_approvals, host_state_store, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    bundle_path = env.packages / "pair.neko-bundle"
    build_bundle(
        [
            _write_test_plugin(tmp_path / "src", "alpha", auto_start=True),
            _write_test_plugin(tmp_path / "src", "beta", auto_start=True),
        ],
        bundle_path,
        bundle_id="some_bundle_package",
    )

    await env.service.install(package=str(bundle_path), install_source="imported")

    assert not autostart_approvals.is_autostart_approved("alpha")
    assert not autostart_approvals.is_autostart_approved("beta")
    assert autostart_approvals.is_autostart_approved("some_bundle_package")
    assert runtime_overrides.get_runtime_auto_start_override("alpha") is False
    assert runtime_overrides.get_runtime_auto_start_override("beta") is False
    store = host_state_store.get_host_state_store()
    assert store.get_install_record("alpha") is not None
    assert store.get_install_record("beta") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "previous",
    [{"enabled": False, "auto_start": True}, None, True, False],
    ids=["explicit-preference", "no-preference", "legacy-enabled", "legacy-disabled"],
)
async def test_bundle_gate_failure_restores_exact_runtime_preferences(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    previous: object,
) -> None:
    """Atomic bundle registration failure rolls back .g/ dirs and preserves exact preferences."""
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    initial: dict[str, object] = {"beta": {"auto_start": True}}
    if previous is not None:
        initial["alpha"] = previous
    for pid, value in initial.items():
        assert runtime_overrides.restore_runtime_override(pid, value, expected_current=None)

    bundle_path = env.packages / "bundle.neko-bundle"
    build_bundle(
        [
            _write_test_plugin(tmp_path / "src", "alpha"),
            _write_test_plugin(tmp_path / "src", "beta"),
            _write_test_plugin(tmp_path / "src", "gamma"),
        ],
        bundle_path,
        bundle_id="bundle",
    )

    monkeypatch.setattr(
        hss,
        "atomic_write_json",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("simulated write fence")),
    )

    with pytest.raises(ServerDomainError) as excinfo:
        await env.service.install(package=str(bundle_path))

    assert excinfo.value.code == hss.HOST_STATE_WRITE_FAILED
    generations_root = env.user / ".g"
    if generations_root.exists():
        assert not any(generations_root.iterdir())
    assert runtime_overrides.load_runtime_overrides() == initial
    runtime_overrides.reset_cache_for_testing()
    assert runtime_overrides.load_runtime_overrides() == initial
    assert autostart_approvals.is_autostart_approved("alpha") is True
    assert autostart_approvals.is_autostart_approved("beta") is True
    assert autostart_approvals.is_autostart_approved("gamma") is True


@pytest.mark.asyncio
async def test_bundle_preference_restore_failure_preserves_install_error_and_continues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single atomic HostStateStore mutation prevents partial bundle state on failure."""
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import host_state_store as hss, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    initial = {"alpha": {"enabled": True, "auto_start": True}, "beta": False}
    for pid, value in initial.items():
        assert runtime_overrides.restore_runtime_override(pid, value, expected_current=None)

    bundle_path = env.packages / "bundle.neko-bundle"
    build_bundle(
        [
            _write_test_plugin(tmp_path / "src", "alpha"),
            _write_test_plugin(tmp_path / "src", "beta"),
            _write_test_plugin(tmp_path / "src", "gamma"),
        ],
        bundle_path,
        bundle_id="bundle",
    )

    monkeypatch.setattr(
        hss,
        "atomic_write_json",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")),
    )

    with pytest.raises(ServerDomainError) as excinfo:
        await env.service.install(package=str(bundle_path))

    assert excinfo.value.code == hss.HOST_STATE_WRITE_FAILED
    assert runtime_overrides.load_runtime_overrides() == initial
    generations_root = env.user / ".g"
    if generations_root.exists():
        assert not any(generations_root.iterdir())


def test_a_leftover_install_directory_is_found_by_its_manifest_id(
    tmp_path: Path,
) -> None:
    """The rollback probe answers "is this plugin's code still here".

    Staging cleanup runs with ``ignore_errors=True``, so a failed install can
    leave a runnable copy behind — and the directory name is not the answer,
    because a conflict rename gives the same plugin a different one.

    Mutation: compare directory names instead of manifest ids.
    """
    root = tmp_path / "plugins"
    root.mkdir()
    assert not cli_service._plugin_directory_exists(root, "demo")

    leftover = root / "demo_2"
    leftover.mkdir()
    (leftover / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\n', encoding="utf-8"
    )
    assert cli_service._plugin_directory_exists(root, "demo"), (
        "改名过的残骸没被认出来，安装失败之后它会拿回批准位并在下次开机自己跑起来"
    )


def test_the_remnant_probe_fails_closed(tmp_path: Path) -> None:
    """Every uncertainty keeps the id gated.

    A false positive costs one manual start. A false negative hands third-party
    code its autostart approval back.

    Mutation: return ``False`` from the unreadable-manifest branch.
    """
    root = tmp_path / "plugins"
    root.mkdir()
    nameless = root / "demo"
    nameless.mkdir()
    assert cli_service._plugin_directory_exists(root, "demo"), (
        "manifest 读不出来的同名目录被当成不存在"
    )
    assert not cli_service._plugin_directory_exists(root / "gone", "demo"), (
        "根目录不存在时反而报有残骸，等于任何一次失败安装都永久拦住这个 id"
    )
    staging = root / ".neko_staging_x"
    staging.mkdir()
    (staging / "plugin.toml").write_text(
        '[plugin]\nid = "other"\n', encoding="utf-8"
    )
    assert not cli_service._plugin_directory_exists(root, "other"), (
        "暂存目录被当成安装产物：注册表根本不扫它们"
    )


@pytest.mark.asyncio
async def test_install_rollback_keeps_remnants_gated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When post-commit RollbackFlip fails to revert HostStateStore, code remains gated."""
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        InstallTransactionError,
        InstallTransactionRequest,
        PluginInstallationTransaction,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    store = hss.get_host_state_store()
    catalog = PluginCodeCatalog(
        user_exec_root=env.user,
        builtin_root=env.builtin,
        host_state_store=store,
        project_records_provider=lambda: [],
    )
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: __import__("asyncio").sleep(0, result=False),
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    writes = {"count": 0}
    orig_write = hss.atomic_write_json

    def _fail_rollback_write(*args, **kwargs):
        writes["count"] += 1
        if writes["count"] >= 2:
            raise OSError("disk full on rollback")
        return orig_write(*args, **kwargs)

    monkeypatch.setattr(hss, "atomic_write_json", _fail_rollback_write)

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
        return {}

    async def _fail_post_commit(_new_dir: Path) -> None:
        raise RuntimeError("post-commit validation failed")

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                autostart_approved=False,
                disable_autostart_on_install=True,
            ),
            prepare_payload=_prepare,
            post_commit_validate=_fail_post_commit,
        )

    assert exc_info.value.rollback_status == "incomplete"
    assert not autostart_approvals.is_autostart_approved("demo")


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", ["new", "sibling", "legacy", "scoped"])
async def test_install_rollback_releases_an_id_it_left_clean(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, initial: str
) -> None:
    """When post-commit RollbackFlip completes cleanly, previous approval state is restored."""
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        InstallTransactionError,
        InstallTransactionRequest,
        PluginInstallationTransaction,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    store = hss.get_host_state_store()
    key = runtime_overrides.runtime_override_key
    source = key("demo", env.user / "demo" / "plugin.toml", conflicting=True)
    if initial == "scoped":
        runtime_overrides.set_runtime_override(source, False, auto_start=True)
    elif initial in ("sibling", "legacy"):
        from plugin.core.state import state

        manifest = tmp_path / "other" / "plugin.toml"
        sibling = key("demo", manifest, conflicting=True)
        monkeypatch.setattr(state, "plugins", {
            "demo": {"runtime_override_key": "demo", "config_path": str(manifest)},
        })
        runtime_overrides.set_runtime_override(
            "demo", False, auto_start=True, preference_source=sibling if initial == "sibling" else None,
        )
    before = store.snapshot()["plugins"]
    catalog = PluginCodeCatalog(
        user_exec_root=env.user,
        builtin_root=env.builtin,
        host_state_store=store,
        project_records_provider=lambda: [],
    )
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: __import__("asyncio").sleep(0, result=False),
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
        return {}

    autostart_at_commit = []

    async def _fail_post_commit(new_dir: Path) -> None:
        if initial in ("sibling", "legacy"):
            runtime_overrides.separate_conflicting_preferences("demo", {sibling}, registered_source=None)
            assert runtime_overrides.get_runtime_override_entry(sibling) == {"enabled": False, "auto_start": True}
        effective_key = key("demo", new_dir / "plugin.toml", conflicting=False)
        autostart_at_commit.append(runtime_overrides.get_runtime_auto_start_override(effective_key))
        raise RuntimeError("post-commit validation failed")

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                autostart_approved=False,
                disable_autostart_on_install=True,
            ),
            prepare_payload=_prepare,
            post_commit_validate=_fail_post_commit,
        )

    assert exc_info.value.rollback_status == "completed"
    assert autostart_at_commit == [False]
    assert store.snapshot()["plugins"] == before
    assert autostart_approvals.is_autostart_approved("demo")
    assert not list((env.user / ".g").glob("*/demo"))


@pytest.mark.asyncio
@pytest.mark.parametrize("alias_state", ["absent", "pending", "approved", "new_toggle"])
async def test_rollback_restores_only_the_new_generations_renamed_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias_state: str,
) -> None:
    from plugin.server.application.plugins import registry_service
    from plugin.server.application.plugins.installation_transactions.transaction import (
        InstallTransactionError,
        InstallTransactionRequest,
        PluginInstallationTransaction,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    store = host_state_store.get_host_state_store()
    other = tmp_path / "other"
    _write_test_plugin(other, "demo")
    _write_test_plugin(other, "demo_2")
    monkeypatch.setattr(registry_service, "PLUGIN_CONFIG_ROOTS", (env.user, other))
    monkeypatch.setattr(registry_service.state, "plugins", {})
    monkeypatch.setattr(registry_service.state, "_snapshot_cache", {})
    registry = registry_service.PluginRegistryService()
    assert (await registry.refresh_registry())["failed"] == []
    assert autostart_approvals.mark_autostart_pending("demo")
    assert autostart_approvals.clear_autostart_pending("demo")
    if alias_state in ("pending", "approved"):
        assert autostart_approvals.mark_autostart_pending("demo_1")
        if alias_state == "approved":
            assert autostart_approvals.clear_autostart_pending("demo_1")
    before = store.snapshot()["plugins"]

    async def prepare(new_dir: Path) -> dict:
        _write_test_plugin(new_dir.parent, "demo")
        return {}

    async def reject(new_dir: Path) -> None:
        registered = registry_service.state.get_plugins_snapshot()
        assert Path(registered["demo_1"]["config_path"]) == new_dir / "plugin.toml"
        assert not autostart_approvals.is_autostart_approved("demo_1")
        assert autostart_approvals.mark_autostart_pending("demo_2")
        if alias_state == "new_toggle":
            runtime_overrides.set_runtime_override("demo_1", False)
        raise RuntimeError("validation rejected the new generation")

    with pytest.raises(InstallTransactionError, match="validation rejected") as error:
        await PluginInstallationTransaction().install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo", channel="imported", autostart_approved=False,
                disable_autostart_on_install=True,
            ),
            prepare_payload=prepare,
            post_commit_validate=reject,
        )

    assert error.value.rollback_status == "completed"
    assert not autostart_approvals.is_autostart_approved("demo_2")
    after = store.snapshot()["plugins"]
    del after["demo_2"]
    if alias_state == "new_toggle":
        assert after.pop("demo_1")["runtime"] == {
            "enabled": False, "auto_start": None, "autostart_gate": "none",
        }
    assert after == before


def test_a_failed_probe_removes_metadata_copied_from_the_source_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that could not derive metadata must not ship the old file.

    Plugin trees can already contain ``plugin.meta.json`` — every builtin one in
    this repo does — and the build pipelines copy the source tree into the
    staging directory before this runs. Leaving that copy in place when the
    probe fails ships the previous build's handlers and schemas as if they were
    this build's, with a source hash that can still match, so the host trusts
    them instead of falling back to the manifest (codex).

    Mutation: return without unlinking the staged copy.
    """
    from plugin.neko_plugin_cli.core import metadata_probe

    source = tmp_path / "src"
    source.mkdir()
    (source / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
    target = tmp_path / "staged"
    target.mkdir()
    stale = target / packaged_metadata.PACKAGED_METADATA_FILENAME
    stale.write_text('{"schema_version": 1}', encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise metadata_probe.MetadataProbeError("optional dependency missing")

    monkeypatch.setattr(metadata_probe, "derive_plugin_metadata", _boom)

    assert write_packaged_metadata(source_dir=source, target_dir=target) is None
    assert not stale.exists(), (
        "探测失败却把源树里那份旧 plugin.meta.json 留在包里，宿主会当成这次打包的结果"
    )


@pytest.mark.asyncio
async def test_an_unresolvable_root_keeps_the_ids_gated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Broken path policy stops install before promotion without altering approval state."""
    from plugin.server.infrastructure import autostart_approvals

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    assert autostart_approvals.mark_autostart_pending("demo") is True
    monkeypatch.setattr(
        env.service,
        "_path_policy",
        lambda: (_ for _ in ()).throw(RuntimeError("settings are unreadable")),
    )

    with pytest.raises(Exception):
        await env.service.install(package="whatever.neko-plugin")
    assert not autostart_approvals.is_autostart_approved("demo")


def test_the_gate_root_helper_swallows_a_broken_path_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every lookup in that helper is inside the try, including the policy.

    Mutation: move ``self._path_policy()`` back above the try.
    """
    service = cli_service.PluginCliService()

    def _broken():
        raise RuntimeError("settings are unreadable")

    monkeypatch.setattr(service, "_path_policy", _broken)

    assert service._autostart_gate_root(None) is None, (
        "路径策略的异常从 except 分支里逃了出去：安装失败的真实原因会被它顶掉，"
        "而且这一轮的批准位一个都不会还原"
    )


@pytest.mark.asyncio
async def test_a_lost_pending_restore_shows_up_in_the_uninstall_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Atomic ``HostStateStore`` flip eliminates split-brain gate rollback and surfaces recovery failures.

    In ``PluginInstallationTransaction.uninstall``, the autostart pending flag is
    never cleared in a separate pre-commit step — it is updated inside the single
    atomic ``HostStateStore.mutate`` commit flip. When that atomic commit fails
    after stopping a running plugin, the pending record stays intact without
    needing a second write, and any failure to restart the stopped plugin is
    explicitly reported via ``UninstallTransactionError.runtime_restart == "failed"``
    and ``details["runtime_restart"]``.
    """
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        PluginInstallationTransaction,
        UninstallTransactionError,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss
    from plugin.server.infrastructure.host_state_store import (
        HOST_STATE_WRITE_FAILED,
        get_host_state_store,
        make_install_key,
    )

    user_exec = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    user_exec.mkdir(parents=True)
    builtin_root.mkdir(parents=True)

    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    autostart_approvals._reset_cache_for_testing()

    rel_code_path = ".g/55667788/demo"
    gen_dir = user_exec / rel_code_path
    gen_dir.mkdir(parents=True)
    (gen_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    store = get_host_state_store()

    def _seed(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "plugin_id": "demo",
            "channel": "imported",
            "reason": "user_requested",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "source_detail": {
                "package_filename": "demo.neko-plugin",
                "package_sha256": "a" * 64,
                "package_id": "demo",
            },
            "removed": False,
        }

    store.mutate(_seed)
    assert autostart_approvals.mark_autostart_pending("demo")

    def _persist_fails(*_args, **_kwargs) -> None:
        raise OSError("disk full during atomic commit_flip")

    monkeypatch.setattr(hss, "atomic_write_json", _persist_fails)

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop_ok(_pid: str) -> None:
        return None

    async def _start_fails(_pid: str) -> None:
        raise RuntimeError("restart failed during rollback")

    catalog = PluginCodeCatalog(
        user_exec_root=user_exec,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=lambda: [],
    )
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop_ok,
        start_plugin=_start_fails,
        check_root_separation=False,
        runtime_data_root=tmp_path / "runtime",
    )
    try:
        with pytest.raises(UninstallTransactionError) as excinfo:
            await tx.uninstall("demo", verify_ownership=True)
        err = excinfo.value
        assert err.stage == "commit_flip"
        assert err.runtime_restart == "failed"
        assert err.details["stage"] == "commit_flip"
        assert err.details["runtime_restart"] == "failed"
        assert not autostart_approvals.is_autostart_approved("demo")
    finally:
        autostart_approvals._reset_cache_for_testing()


async def _drive_failed_uninstall(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    plugin_id: str,
    *,
    seed_pending: bool,
    code_survives_the_failure: bool = True,
) -> tuple[Path, Exception | None]:
    """Run ``PluginInstallationTransaction.uninstall`` through failure or post-commit cleanup.

    - When ``code_survives_the_failure=True``, the atomic ``HostStateStore`` commit
      fails before any code is deleted: ``UninstallTransactionError`` is raised, the
      generation directory remains on disk, and the autostart gate state is unchanged.
    - When ``code_survives_the_failure=False``, the atomic commit succeeds and GC
      deletes the generation directory even if a post-commit hook raises: the code
      is gone from disk and no stale pending gate remains.
    """
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        PluginInstallationTransaction,
        UninstallTransactionError,
    )
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss
    from plugin.server.infrastructure.host_state_store import (
        HOST_STATE_WRITE_FAILED,
        get_host_state_store,
        make_install_key,
    )

    user_exec = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    user_exec.mkdir(parents=True, exist_ok=True)
    builtin_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv(
        "NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json")
    )
    autostart_approvals._reset_cache_for_testing()

    rel_code_path = f".g/12345678/{plugin_id}"
    plugin_dir = user_exec / rel_code_path
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        f'[plugin]\nid = "{plugin_id}"\n', encoding="utf-8"
    )

    store = get_host_state_store()

    def _seed(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "plugin_id": plugin_id,
            "channel": "imported",
            "reason": "user_requested",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "source_detail": {
                "package_filename": f"{plugin_id}.neko-plugin",
                "package_sha256": "a" * 64,
                "package_id": plugin_id,
            },
            "removed": False,
        }

    store.mutate(_seed)
    if seed_pending:
        # The user had never started this plugin before uninstall.
        assert autostart_approvals.mark_autostart_pending(plugin_id)
    else:
        assert autostart_approvals.clear_autostart_pending(plugin_id)

    async def _not_running(_pid: str) -> bool:
        return False

    async def _refresh_fails() -> None:
        raise RuntimeError("post-commit registry refresh failed")

    async def _refresh_noop() -> None:
        return None

    catalog = PluginCodeCatalog(
        user_exec_root=user_exec,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=lambda: [],
    )

    if code_survives_the_failure:
        def _commit_fails(*_args, **_kwargs) -> None:
            raise OSError("commit_flip write failed")

        monkeypatch.setattr(hss, "atomic_write_json", _commit_fails)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_not_running,
        refresh_registry=_refresh_noop if code_survives_the_failure else _refresh_fails,
        remove_runtime_metadata=lambda _pid: None,
        clear_llm_tools=lambda _pid: None,
        evict_modules=lambda _pid: None,
        forget_consent=lambda _pid: None,
        forget_capability_analysis=lambda _pid: None,
        schedule_capability_analysis=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
        runtime_data_root=tmp_path / "runtime",
    )

    if code_survives_the_failure:
        with pytest.raises(UninstallTransactionError) as excinfo:
            await tx.uninstall(plugin_id, verify_ownership=True)
        return plugin_dir, excinfo.value

    await tx.uninstall(plugin_id, verify_ownership=True)
    return plugin_dir, None


@pytest.mark.asyncio
async def test_a_rolled_back_uninstall_puts_the_pending_record_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Behavioural: the plugin stays installed on failed commit, so its pending gate stays too."""
    from plugin.server.infrastructure import autostart_approvals

    try:
        plugin_dir, exc = await _drive_failed_uninstall(
            monkeypatch, tmp_path, "demo", seed_pending=True
        )
        assert exc is not None
        assert (plugin_dir / "plugin.toml").is_file()
        assert not autostart_approvals.is_autostart_approved("demo"), (
            "卸载原子翻转失败后插件仍在盘上，批准位却丢了：一个用户从没启动过的插件"
            "在一次失败的卸载之后变成了已批准"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


@pytest.mark.asyncio
async def test_a_rolled_back_uninstall_leaves_a_started_plugin_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A plugin the user already approved remains approved after a failed uninstall."""
    from plugin.server.infrastructure import autostart_approvals

    try:
        plugin_dir, exc = await _drive_failed_uninstall(
            monkeypatch, tmp_path, "demo", seed_pending=False
        )
        assert exc is not None
        assert (plugin_dir / "plugin.toml").is_file()
        assert autostart_approvals.is_autostart_approved("demo"), (
            "用户早就启动过的插件在一次失败的卸载之后被拦下来了"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


@pytest.mark.asyncio
async def test_a_rollback_that_lost_the_code_writes_no_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When the code is gone after commit, no stale pending gate remains behind."""
    from plugin.server.infrastructure import autostart_approvals

    try:
        plugin_dir, _exc = await _drive_failed_uninstall(
            monkeypatch,
            tmp_path,
            "demo",
            seed_pending=True,
            code_survives_the_failure=False,
        )
        assert not plugin_dir.exists(), "前提没成立：这个用例要的是代码真的没了"
        assert autostart_approvals.is_autostart_approved("demo"), (
            "代码已经不在盘上了还留着一条待批准记录：将来占用这个 id 的插件"
            "会被它误伤，第一次得手动启动"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


def test_a_deleted_stale_metadata_leaves_the_staged_list(tmp_path: Path) -> None:
    """The staged-file list must describe the staging tree as it ends up.

    ``copy_plugin_runtime_files`` lists the ``plugin.meta.json`` it copied in
    from the source tree; when the probe fails that copy is deleted. A listed
    path that no longer exists makes ``BuildResult._validate_layout`` raise
    ``FileNotFoundError`` under ``keep_staging=True`` — after the archive has
    already been written (codex).

    Mutation: keep using ``_record_staged_file`` on the failure path.
    """
    from plugin.neko_plugin_cli.core.build import _settle_staged_metadata

    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    copied = staged_dir / packaged_metadata.PACKAGED_METADATA_FILENAME
    other = staged_dir / "main.py"
    other.write_text("VALUE = 1", encoding="utf-8")
    staged_files = [other, copied]

    _settle_staged_metadata(staged_files, staged_dir, None)
    assert staged_files == [other], (
        f"删掉的 plugin.meta.json 还留在清单里，--keep-staging 的布局校验会炸：{staged_files}"
    )

    written = copied
    written.write_text("{}", encoding="utf-8")
    _settle_staged_metadata(staged_files, staged_dir, written)
    assert staged_files == [other, written], (
        f"成功写出的元数据没有被记进清单：{staged_files}"
    )


@pytest.mark.asyncio
async def test_a_manifestless_state_replacement_is_gated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replacing a manifestless runtime-state directory gates autostart and disables auto_start."""
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss, runtime_overrides

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    (env.user / "demo" / "data").mkdir(parents=True)
    (env.user / "demo" / "data" / "user.txt").write_text("keep", encoding="utf-8")
    runtime_overrides.set_runtime_override("demo", False, auto_start=True)

    pkg = env.packages / "demo-2.0.0.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "demo", version="2.0.0"), pkg)
    plan = await env.service.plan_install(package=str(pkg))
    assert plan["manifestless_state"] is True

    # 1. Refused write leaves original auto_start & approved gate untouched and .g/ clean.
    orig_write = hss.atomic_write_json
    monkeypatch.setattr(
        hss,
        "atomic_write_json",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("write refused")),
    )
    with pytest.raises(ServerDomainError) as exc_info:
        await env.service.install(
            package=str(pkg),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )
    assert exc_info.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert autostart_approvals.is_autostart_approved("demo") is True
    assert runtime_overrides.get_runtime_auto_start_override("demo") is True
    assert not list((env.user / ".g").glob("*/demo"))

    # 2. Successful replacement atomically sets autostart_gate="pending" and auto_start=False.
    monkeypatch.setattr(hss, "atomic_write_json", orig_write)
    await env.service.install(
        package=str(pkg),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )
    assert autostart_approvals.is_autostart_approved("demo") is False
    assert runtime_overrides.get_runtime_auto_start_override("demo") is False


def test_a_renamed_plugin_keeps_its_pending_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate follows the plugin when the registry renames it.

    Install can only write the id the manifest declares. When a second plugin
    declares an id that is already taken, the registry runs it as ``demo_1`` —
    and the autostart check asks about *that* id, so the record written at
    install time missed it and the new code was free to start itself (codex).

    Mutation: skip the move and leave the record under the declared id.
    """
    from plugin.server.application.plugins import registry_service
    from plugin.server.infrastructure import autostart_approvals

    store: dict[str, object] = {}

    class _FakeConfigManager:
        def load_json_config(self, name):
            if name not in store:
                raise FileNotFoundError(name)
            return store[name]

        def save_json_config(self, name, payload):
            store[name] = payload

    import utils.config_manager as config_manager_module

    monkeypatch.setattr(
        config_manager_module, "get_config_manager", _FakeConfigManager
    )
    autostart_approvals._reset_cache_for_testing()
    try:
        assert autostart_approvals.mark_autostart_pending("demo")

        registry_service._move_autostart_gate_to_runtime_id("demo", "demo_1")

        assert not autostart_approvals.is_autostart_approved("demo_1"), (
            "改名之后新装的插件不再被拦：自启动检查问的是运行时 id，"
            "而记录还留在声明 id 上"
        )
        assert autostart_approvals.is_autostart_approved("demo"), (
            "记录是搬走不是复制：留一份在声明 id 上会拦住本来就拥有这个 id 的"
            "那个插件，而清掉它又会顺手批准这一个"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


def test_the_gate_move_leaves_an_approved_plugin_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No pending record means nothing to move.

    Mutation: mark the runtime id unconditionally.
    """
    from plugin.server.application.plugins import registry_service
    from plugin.server.infrastructure import autostart_approvals

    store: dict[str, object] = {}

    class _FakeConfigManager:
        def load_json_config(self, name):
            if name not in store:
                raise FileNotFoundError(name)
            return store[name]

        def save_json_config(self, name, payload):
            store[name] = payload

    import utils.config_manager as config_manager_module

    monkeypatch.setattr(
        config_manager_module, "get_config_manager", _FakeConfigManager
    )
    autostart_approvals._reset_cache_for_testing()
    try:
        registry_service._move_autostart_gate_to_runtime_id("demo", "demo_1")
        assert autostart_approvals.is_autostart_approved("demo_1"), (
            "声明 id 上根本没有待批准记录，却给运行时 id 记了一条：一次改名就能"
            "把用户早就在用的插件拦下来"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


def test_the_gate_move_runs_before_registration() -> None:
    """It has to happen where the runtime id is decided.

    Mutation: move the call after ``state.plugins`` is written.
    """
    import inspect

    from plugin.server.application.plugins import registry_service

    source = inspect.getsource(registry_service._apply_discovery_record_sync)
    resolve_at = source.find("_resolve_plugin_id_conflict(")
    move_at = source.find("_move_autostart_gate_to_runtime_id(")
    meta_at = source.find("plugin_meta = _build_plugin_meta(")
    assert -1 not in (resolve_at, move_at, meta_at), "注册路径上没有搬迁批准位"
    assert resolve_at < move_at < meta_at, (
        "搬迁必须在运行时 id 定下来之后、登记进注册表之前"
    )
    import ast
    tree = ast.parse(source)
    move = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_move_autostart_gate_to_runtime_id")
    assert any(keyword.arg == "declared_id_is_taken"
               and isinstance(keyword.value, ast.Call)
               and isinstance(keyword.value.func, ast.Name)
               and keyword.value.func.id == "_declared_id_taken_by_another_plugin"
               for keyword in move.keywords)



def test_packaging_parses_the_manifest_without_local_overlays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The author's own profile must not travel inside the package.

    ``_parse_single_plugin_config`` resolves the machine's runtime config and
    activated profile for that plugin id. Producing distributable metadata
    through it would export entry ids, schemas and handlers derived from the
    author's private configuration, and consumers would trust them because the
    source fingerprint still matches (codex).

    Mutation: ignore ``apply_user_overlays`` and apply the overlay anyway.
    """
    from plugin.core import registry

    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                'id = "demo"',
                'entry = "main:Plugin"',
                'name = "Demo"',
                "",
            ]
        ),
        encoding="utf-8",
    )

    consulted: list[str] = []

    def _resolver(*_args, **_kwargs):
        consulted.append("profile")
        return {"effective_config": {"plugin": {"id": "demo", "entry": "main:Plugin"}}}

    monkeypatch.setattr(registry, "resolve_plugin_config_from_path", _resolver)
    monkeypatch.setattr(
        registry, "get_runtime_override", lambda _pid: consulted.append("enabled")
    )
    monkeypatch.setattr(
        registry,
        "get_runtime_auto_start_override",
        lambda _pid: consulted.append("auto_start"),
    )

    from plugin.logging_config import get_logger

    registry._parse_single_plugin_config(
        plugin_dir / "plugin.toml",
        set(),
        get_logger("test"),
        apply_user_overlays=False,
    )
    assert consulted == [], (
        f"打包期解析读了这台机器上的用户覆盖：{consulted}——作者的 profile 会被"
        "写进发出去的元数据，而源码指纹还是对得上的"
    )

    registry._parse_single_plugin_config(
        plugin_dir / "plugin.toml", set(), get_logger("test")
    )
    assert consulted, "前提没成立：默认路径本来就该读用户覆盖"


def test_a_failed_gate_move_refuses_to_register_the_rename(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gate that could not be written must stop the plugin being published.

    Leaving the record under the declared id and registering anyway is the same
    as no gate at all: registration and the autostart filter both use the
    runtime id, and no record there means approved (coderabbit). The refresh
    loop catches ``ServerDomainError`` per record, so refusing costs this one
    plugin a failed registration, not the whole refresh.

    Mutation: log and return instead of raising.
    """
    from plugin.server.application.plugins import registry_service
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss

    sealed = {"value": False}
    orig_write = hss.atomic_write_json

    def _sealed_write(*args, **kwargs):
        if sealed["value"]:
            raise OSError("disk full")
        return orig_write(*args, **kwargs)

    monkeypatch.setattr(hss, "atomic_write_json", _sealed_write)
    autostart_approvals._reset_cache_for_testing()
    try:
        assert autostart_approvals.mark_autostart_pending("demo")
        sealed["value"] = True

        with pytest.raises(ServerDomainError) as excinfo:
            registry_service._move_autostart_gate_to_runtime_id("demo", "demo_1")
        assert excinfo.value.code == "PLUGIN_AUTOSTART_GATE_UNAVAILABLE"
        assert not autostart_approvals.is_autostart_approved("demo"), (
            "搬迁失败之后声明 id 上那条记录也丢了"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


def test_the_scan_budget_is_computed_after_the_packaged_read() -> None:
    """The worker's allowance must reflect time the metadata read consumed.

    Reading packaged metadata can hash a whole changed tree before falling back,
    so a budget captured before it is a stale snapshot and the worker still gets
    a near-full ``scan_timeout`` — the reload then overruns its advertised wall
    clock by the validation time plus the obsolete allowance (codex). Same
    judgement already applied to ``startup_timeout_value`` one block below.

    Driving this behaviourally would need the whole reload-all stack; the
    ordering is what broke, so the ordering is what is pinned.

    Mutation: compute ``scan_timeout`` before ``_read_packaged_isolated_metadata``,
    or drop the clamp entirely.
    """
    import inspect

    from plugin.server.application.plugins.lifecycle_service import (
        PluginLifecycleService,
    )

    # As above, the body moved to _start_plugin_under_lock without changing clamp order.
    source = inspect.getsource(PluginLifecycleService._start_plugin_under_lock)
    read_at = source.find("_read_packaged_isolated_metadata,")
    clamp_at = source.find("scan_timeout = _clamp_step_timeout(")
    use_at = source.find("timeout=scan_timeout,")
    assert -1 not in (read_at, clamp_at, use_at), (
        "扫描预算没有钳位，或者钳位调用点不见了"
    )
    assert read_at < clamp_at < use_at, (
        "扫描预算算在读包内元数据之前：读那一步可能哈希整棵树，算出来的上限"
        "到真正调 worker 时已经是过期快照"
    )


def test_the_gate_move_does_not_steal_an_incumbent_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A record under a live runtime id may belong to the plugin already there.

    If the plugin holding ``demo`` is itself pending, moving that record to the
    newcomer's ``demo_1`` makes the never-started incumbent autostart-eligible
    (codex). The store is keyed by declared id and cannot say whose record it
    is, so when the declared id is already someone's runtime id the record is
    copied, not moved: both plugins stay gated, and starting either clears only
    its own.

    Mutation: move unconditionally, ignoring ``declared_id_is_taken``.
    """
    from plugin.server.application.plugins import registry_service
    from plugin.server.infrastructure import autostart_approvals

    store: dict[str, object] = {}

    class _FakeConfigManager:
        def load_json_config(self, name):
            if name not in store:
                raise FileNotFoundError(name)
            return store[name]

        def save_json_config(self, name, payload):
            store[name] = payload

    import utils.config_manager as config_manager_module

    monkeypatch.setattr(
        config_manager_module, "get_config_manager", _FakeConfigManager
    )
    autostart_approvals._reset_cache_for_testing()
    try:
        assert autostart_approvals.mark_autostart_pending("demo")

        registry_service._move_autostart_gate_to_runtime_id(
            "demo", "demo_1", declared_id_is_taken=True
        )

        assert not autostart_approvals.is_autostart_approved("demo"), (
            "把已经在跑的那个插件的待批准记录搬走了：它从没被启动过，现在却"
            "可以自启了"
        )
        assert not autostart_approvals.is_autostart_approved("demo_1"), (
            "新来的那个没被拦住"
        )
    finally:
        autostart_approvals._reset_cache_for_testing()


def test_the_gate_move_reads_the_live_registry_not_the_round_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two same-id plugins first seen in one refresh must not share a verdict.

    ``existing_snapshot`` is taken once at the start of a refresh and never
    updated, so both plugins looked unclaimed and the second one's gate move
    took the first one's pending record (coderabbit). The question is about now,
    so it is asked of the registry.

    Mutation: answer from a snapshot dict instead of ``state.plugins``.
    """
    from plugin.core.state import state
    from plugin.server.application.plugins import registry_service

    mine = tmp_path / "a" / "plugin.toml"
    theirs = tmp_path / "b" / "plugin.toml"
    for path in (mine, theirs):
        path.parent.mkdir(parents=True)
        path.write_text("id = 'demo'" + chr(10), encoding="utf-8")

    monkeypatch.setattr(state, "plugins", {}, raising=False)
    assert not registry_service._declared_id_taken_by_another_plugin("demo", mine), (
        "注册表里根本没有 demo，却说这个 id 被占了"
    )

    # Registered earlier in this round: absent from the snapshot, present in the registry.
    monkeypatch.setattr(
        state, "plugins", {"demo": {"config_path": str(theirs)}}, raising=False
    )
    assert registry_service._declared_id_taken_by_another_plugin("demo", mine), (
        "同一轮里先注册的同 id 插件没被看见：搬迁会把它的待批准记录抢走"
    )

    monkeypatch.setattr(
        state, "plugins", {"demo": {"config_path": str(mine)}}, raising=False
    )
    assert not registry_service._declared_id_taken_by_another_plugin("demo", mine), (
        "插件自己重新注册被当成和自己抢 id"
    )


def test_a_failed_load_refuses_to_persist(monkeypatch: pytest.MonkeyPatch) -> None:
    """A write must never use the empty set a failed read cached.

    Saving replaces the whole file. Basing it on the empty set left by a
    transient read failure drops every id already on disk, and those plugins —
    installed, never started — silently become autostart-eligible at the next
    boot (codex). Reads stay fail-open; writes do not.

    Mutation: drop the ``_reload_after_failure_locked`` guard from ``_save_locked``.
    """
    from plugin.server.infrastructure import autostart_approvals, host_state_store as hss

    autostart_approvals._reset_cache_for_testing()
    assert autostart_approvals.mark_autostart_pending("old")
    state_path = hss.get_host_state_store().path
    original_bytes = state_path.read_bytes()

    readable = {"value": False}
    orig_read = hss.read_json_tolerating_replace

    def _flaky_read(path, *args, **kwargs):
        if not readable["value"]:
            raise OSError("transient read failure")
        return orig_read(path, *args, **kwargs)

    monkeypatch.setattr(hss, "read_json_tolerating_replace", _flaky_read)
    autostart_approvals._reset_cache_for_testing()
    try:
        # Uniform fail-closed: unreadable host state blocks autostart AND refuses overwrites.
        assert not autostart_approvals.is_autostart_approved("anything")
        assert not autostart_approvals.mark_autostart_pending("brand_new"), (
            "读盘失败之后仍然写了盘：那次写是整文件替换，会把盘上已有的记录全抹掉"
        )
        assert state_path.read_bytes() == original_bytes, "盘上的记录被覆盖了"

        readable["value"] = True
        hss.get_host_state_store().refresh_if_changed(force=True)
        assert autostart_approvals.mark_autostart_pending("brand_new"), (
            "读盘恢复之后应该能正常写入"
        )
        assert autostart_approvals.get_autostart_pending_snapshot() == {
            "old",
            "brand_new",
        }
    finally:
        autostart_approvals._reset_cache_for_testing()


@pytest.mark.asyncio
async def test_a_refused_override_gate_cleans_its_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When override CommitFlip fails, staging unpack/staging dirs and .g/ dirs are all cleaned up."""
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.application.plugins.source_switch import SourceSwitchError
    from plugin.server.infrastructure import host_state_store as hss

    env = _setup_real_cli_env(tmp_path, monkeypatch)
    builtin_dir = _write_test_plugin(env.builtin, "demo_builtin", version="0.5.0")
    pkg = env.packages / "demo_builtin-1.0.0.neko-plugin"
    build_plugin(_write_test_plugin(tmp_path / "src", "demo_builtin", version="1.0.0"), pkg)
    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()

    store = hss.get_host_state_store()
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=env.builtin,
        user_root=env.user,
        scanner=PluginDirectoryScanner(env.builtin, env.user),
        host_state_store=store,
    )
    manager.load()
    set_global_manager(manager)
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        hss,
        "atomic_write_json",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("write refused")),
    )

    try:
        with pytest.raises(SourceSwitchError):
            await env.service.install_builtin_override(
                package=str(pkg),
                market_override={
                    "channel": "market",
                    "mode": "override_builtin",
                    "override_confirmation": {
                        "builtin_manifest_sha256": hashlib.sha256(
                            (builtin_dir / "plugin.toml").read_bytes()
                        ).hexdigest(),
                    },
                    "market_detail": {
                        "plugin_market_id": "demo_builtin",
                        "version": "1.0.0",
                        "package_url": "https://example.invalid/demo_builtin.neko-plugin",
                        "package_sha256": pkg_sha,
                        "expected_plugin_toml_id": "demo_builtin",
                    },
                },
            )
        assert not list(env.user.glob(".neko_override_*"))
        assert not list((env.user / ".g").glob("*/demo_builtin"))
    finally:
        set_global_manager(None)


def test_a_probe_that_rewrites_the_tree_yields_no_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Handlers are derived before the import's side effects; the hash is taken after.

    A plugin whose module-level code writes a runtime file (initialising state,
    generating a cache) is probed in one shape and fingerprinted in another, so
    the installed tree verifies while importing it registers different entries
    (codex).

    Mutation: skip the before/after digest comparison.
    """
    from plugin.neko_plugin_cli.core import metadata_probe

    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text("id = 'demo'" + chr(10), encoding="utf-8")
    (plugin_dir / "main.py").write_text("VALUE = 1" + chr(10), encoding="utf-8")

    class _Ctx:
        pid = "demo"
        entry = "main:Plugin"
        conf: dict = {}
        pdata: dict = {}
        python_requirement_paths: list = []

    class _Isolated:
        entries_preview: list = []
        handlers: dict = {}
        entry_methods: dict = {}

    monkeypatch.setattr(
        "plugin.core.registry._parse_single_plugin_config",
        lambda *_a, **_k: _Ctx(),
    )

    def _scan_with_side_effect(**_kwargs):
        # Module-level code initialized a state file on import.
        (plugin_dir / "state.json").write_text("{}", encoding="utf-8")
        return _Isolated()

    marker = plugin_dir / "marker"

    def _scan_that_only_moves_a_directory(**_kwargs):
        # Register an entry based on an empty marker directory, then delete that directory; no files change,
        # so before/after content digests are identical.
        marker.rmdir()
        return _Isolated()

    monkeypatch.setattr(
        "plugin.server.application.plugins.metadata_scanner"
        ".scan_plugin_metadata_isolated",
        _scan_with_side_effect,
    )

    with pytest.raises(metadata_probe.MetadataProbeError) as excinfo:
        metadata_probe.derive_plugin_metadata(plugin_dir)
    assert "changed the staged tree" in str(excinfo.value), (
        "import 期改动了暂存树却照常出元数据：装出来的树能过校验，"
        "import 它却会注册出别的入口"
    )

    (plugin_dir / "state.json").unlink()
    marker.mkdir()
    monkeypatch.setattr(
        "plugin.server.application.plugins.metadata_scanner"
        ".scan_plugin_metadata_isolated",
        _scan_that_only_moves_a_directory,
    )
    with pytest.raises(metadata_probe.MetadataProbeError) as dir_exc:
        metadata_probe.derive_plugin_metadata(plugin_dir)
    assert "changed the staged tree" in str(dir_exc.value), (
        "只动目录、不动文件的那种改法躲过了检查：内容摘要覆盖不到目录"
    )


@pytest.mark.parametrize("sync_auto_start", [False, True])
def test_manual_start_keeps_persisted_gate_across_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sync_auto_start: bool
) -> None:
    """A pending plugin stays unapproved after manual start and cache reload."""
    import utils.config_manager as config_manager_module
    from plugin.server.application.plugins import lifecycle_service
    from plugin.server.infrastructure import autostart_approvals

    class ConfigManager:
        def load_json_config(self, filename):
            return json.loads((tmp_path / filename).read_text(encoding="utf-8"))

        def save_json_config(self, filename, payload):
            (tmp_path / filename).write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setattr(config_manager_module, "get_config_manager", ConfigManager)
    monkeypatch.setattr(lifecycle_service, "PLUGIN_SYNC_AUTO_START_ON_TOGGLE", sync_auto_start)
    monkeypatch.setattr(lifecycle_service, "set_runtime_override", lambda *a, **k: None)
    autostart_approvals._reset_cache_for_testing()
    try:
        assert autostart_approvals.mark_autostart_pending("pending_plugin")
        assert lifecycle_service._persist_user_runtime_intent("pending_plugin", True)
        autostart_approvals._reset_cache_for_testing()
        assert not autostart_approvals.is_autostart_approved("pending_plugin", strict=True)
    finally:
        autostart_approvals._reset_cache_for_testing()
