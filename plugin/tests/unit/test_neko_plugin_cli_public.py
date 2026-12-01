from __future__ import annotations

from pathlib import Path
import inspect
import json
import shutil
import zipfile

import pytest

from plugin.neko_plugin_cli.core import archive_utils
from plugin.neko_plugin_cli.public import (
    build_bundle,
    build_plugin,
    inspect_package,
    install_package,
    unpack_package,
)
from plugin.neko_plugin_cli.public.build import PluginBuilder
from plugin.neko_plugin_cli.public.build_rules import BuildRuleSet, should_skip_path
from plugin.server.infrastructure import packaged_metadata
from plugin.neko_plugin_cli.public.pack_rules import (
    PackRuleSet,
    should_skip_path as should_skip_pack_path,
)

pytestmark = pytest.mark.plugin_unit


def _make_plugin_dir(tmp_path: Path, plugin_id: str = "demo_plugin") -> Path:
    plugin_dir = tmp_path / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)

    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f'id = "{plugin_id}"',
                'name = "Demo Plugin"',
                'description = "A plugin used by unit tests."',
                'version = "1.2.3"',
                'type = "plugin"',
                "",
                "[plugin_runtime]",
                "enabled = true",
                "auto_start = true",
                "",
                f"[{plugin_id}]",
                'token = "secret-token"',
                "retry = 3",
                "",
                "[extra_table]",
                'ignored = "yes"',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    (plugin_dir / "pyproject.toml").write_text(
        "\n".join(
            [
                "[project]",
                'name = "demo-plugin"',
                'version = "1.2.3"',
                'dependencies = ["httpx>=0.27", "pydantic>=2.0"]',
                "",
                "[tool.neko.build]",
                'exclude = ["*.tmp"]',
                'exclude_dirs = ["cache_dir"]',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _write_vendor_dist(plugin_dir, "httpx", "0.27.0")
    _write_vendor_dist(plugin_dir, "pydantic", "2.0.0")

    (plugin_dir / "__init__.py").write_text('PLUGIN_NAME = "demo"\n', encoding="utf-8")
    (plugin_dir / "runtime.txt").write_text("runtime\n", encoding="utf-8")
    (plugin_dir / "debug.tmp").write_text("skip me\n", encoding="utf-8")
    (plugin_dir / "cache_dir").mkdir()
    (plugin_dir / "cache_dir" / "cache.txt").write_text("skip dir\n", encoding="utf-8")
    (plugin_dir / "__pycache__").mkdir()
    (plugin_dir / "__pycache__" / "module.pyc").write_bytes(b"pyc")
    return plugin_dir


def _make_importable_plugin_dir(tmp_path: Path, plugin_id: str = "probe_plugin") -> Path:
    """A plugin the metadata probe can really import: package, submodule and vendored dep."""
    plugin_dir = tmp_path / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "Probe"\nversion = "1.0.0"\n'
        f'entry = "plugins.{plugin_id}:Demo"\n',
        encoding="utf-8",
    )
    (plugin_dir / "pyproject.toml").write_text(
        f'[project]\nname = "{plugin_id}"\nversion = "1.0.0"\ndependencies = ["probedep>=1.0"]\n',
        encoding="utf-8",
    )
    _write_vendor_dist(plugin_dir, "probedep", "1.0.0")
    (plugin_dir / "vendor" / "probedep").mkdir()
    (plugin_dir / "vendor" / "probedep" / "__init__.py").write_text(
        'LABEL = "from vendor"\n', encoding="utf-8",
    )
    (plugin_dir / "child.py").write_text('VALUE = "from child"\n', encoding="utf-8")
    (plugin_dir / "__init__.py").write_text(
        "import probedep\n"
        "from .child import VALUE\n"
        "from plugin.sdk.plugin.decorators import plugin_entry\n"
        "class Demo:\n"
        "    @plugin_entry(id='hello', name=VALUE + ' ' + probedep.LABEL)\n"
        "    def hello(self): return VALUE\n",
        encoding="utf-8",
    )
    return plugin_dir


@pytest.mark.parametrize("probe_succeeds", [False, True])
def test_root_local_metadata_named_plugin_data_survives_packaging(tmp_path, monkeypatch, probe_succeeds):
    from plugin.neko_plugin_cli.core import metadata_probe

    source = _make_importable_plugin_dir(tmp_path / "source")
    summary = packaged_metadata.source_stat_summary(source)
    sidecar = source / "plugin.meta.local.json"
    sidecar.write_text(json.dumps({
        "schema_version": packaged_metadata.PACKAGED_METADATA_SCHEMA_VERSION,
        "sdk_version": packaged_metadata.SDK_VERSION,
        "source_sha256": packaged_metadata.compute_source_sha256(source),
        "source_files": summary.names,
        "source_bytes": summary.total_bytes,
        "build_env": packaged_metadata.build_environment(),
        "entries_config_sha256": "",
        "entries": [{"id": "stale"}],
        "handlers": {"probe_plugin.stale": {"event_type": "plugin_entry", "id": "stale"}},
        "entry_methods": {"stale": "stale"},
    }), encoding="utf-8")
    source_bytes = sidecar.read_bytes()
    if not probe_succeeds:
        def failed_probe(*_args, **_kwargs):
            raise metadata_probe.MetadataProbeError("optional dependency missing")

        monkeypatch.setattr(metadata_probe, "derive_plugin_metadata", failed_probe)
    result = build_plugin(source, out_file=tmp_path / "built.neko-plugin")
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(result.package_path) as archive:
        member = "payload/plugins/probe_plugin/" + sidecar.name
        assert archive.read(member) == source_bytes
        archive.extractall(extracted)
    loaded = packaged_metadata.read_packaged_metadata(extracted / "payload/plugins/probe_plugin")
    if probe_succeeds:
        assert loaded is not None
        assert "probe_plugin.hello" in loaded.handlers
        assert "probe_plugin.stale" not in loaded.handlers
    else:
        assert loaded is None
    assert sidecar.read_bytes() == source_bytes


def test_local_metadata_named_plugin_data_is_preserved_at_every_depth():
    name = "plugin.meta.local.json"
    rules = BuildRuleSet(include=["*"])
    assert not should_skip_path(Path(name), is_dir=False, rules=rules)
    assert not should_skip_path(Path("data") / name, is_dir=False, rules=rules)


def test_build_rules_skip_scaffolded_agent_kit() -> None:
    rules = BuildRuleSet()

    for path, is_dir in (
        (Path(".agents"), True),
        (Path(".agents/skills/neko-plugin/SKILL.md"), False),
        (Path(".claude"), True),
        (Path(".claude/skills/neko-plugin/SKILL.md"), False),
        (Path("AGENTS.md"), False),
        (Path("CLAUDE.md"), False),
    ):
        assert should_skip_path(path, is_dir=is_dir, rules=rules) is True
    # Like .DS_Store, the guide names are excluded at every depth.
    assert should_skip_path(Path("docs/AGENTS.md"), is_dir=False, rules=rules) is True
    # A dangling or file-target symlink is walked as a file, not a directory.
    assert should_skip_path(Path(".claude"), is_dir=False, rules=rules) is True
    assert should_skip_path(Path(".agents"), is_dir=False, rules=rules) is True


def _assert_probed_without_bytecode(package_path: Path, plugin_ids: list[str]) -> None:
    with zipfile.ZipFile(package_path) as archive:
        names = archive.namelist()
        leaked = [name for name in names if "__pycache__" in name or name.endswith((".pyc", ".pyo"))]
        assert leaked == []
        for plugin_id in plugin_ids:
            # Confirm the probe actually ran: packages without metadata also lack .pyc files, making this assertion vacuous otherwise.
            meta = archive.read(f"payload/plugins/{plugin_id}/plugin.meta.json").decode("utf-8")
            assert "from child from vendor" in meta
            assert f"payload/plugins/{plugin_id}/vendor/probedep/__init__.py" in names


def _write_vendor_dist(plugin_dir: Path, name: str, version: str) -> None:
    dist_dir = plugin_dir / "vendor" / f"{name.replace('-', '_')}-{version}.dist-info"
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        encoding="utf-8",
    )


def _tamper_package(package_path: Path, target_name: str) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as src:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == target_name:
                data += b"\n# tampered\n"
            entries.append((info, data))

    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            dst.writestr(info, data)


def _rewrite_package_without_member(package_path: Path, member_name: str) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as src:
        for info in src.infolist():
            if info.filename == member_name:
                continue
            entries.append((info, src.read(info.filename)))

    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            dst.writestr(info, data)


def _rewrite_package_without_prefixes(package_path: Path, prefixes: list[str]) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as src:
        for info in src.infolist():
            if any(info.filename.startswith(prefix) for prefix in prefixes):
                continue
            entries.append((info, src.read(info.filename)))

    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            dst.writestr(info, data)


def _rewrite_package_member(package_path: Path, member_name: str, content: str) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as src:
        for info in src.infolist():
            data = content.encode("utf-8") if info.filename == member_name else src.read(info.filename)
            entries.append((info, data))

    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            dst.writestr(info, data)


def _append_package_members(
    package_path: Path,
    members: list[tuple[str, bytes]],
) -> None:
    with zipfile.ZipFile(package_path, "a", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in members:
            archive.writestr(name, content)


def _wrap_package_in_parent_folder(package_path: Path) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as source:
        for info in source.infolist():
            wrapped = zipfile.ZipInfo(f"extra-parent/{info.filename}")
            wrapped.external_attr = info.external_attr
            entries.append((wrapped, source.read(info.filename)))
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for info, content in entries:
            target.writestr(info, content)


def test_public_root_exports_legacy_result_aliases() -> None:
    from plugin.neko_plugin_cli import public
    from plugin.neko_plugin_cli.public.models import PackResult, UnpackResult, UnpackedPlugin

    assert public.PackResult is PackResult
    assert public.UnpackResult is UnpackResult
    assert public.UnpackedPlugin is UnpackedPlugin


def test_build_rules_apply_include_and_exclude() -> None:
    rules = BuildRuleSet(
        include=["src/*.py", "plugin.toml"],
        exclude=["*.tmp"],
        exclude_dirs=["cache_dir"],
        exclude_files=["secret.txt"],
    )

    assert should_skip_path(Path("src/main.py"), is_dir=False, rules=rules) is False
    assert should_skip_path(Path("plugin.toml"), is_dir=False, rules=rules) is False
    assert should_skip_path(Path("notes.tmp"), is_dir=False, rules=rules) is True
    assert should_skip_path(Path("cache_dir"), is_dir=True, rules=rules) is True
    assert should_skip_path(Path("secret.txt"), is_dir=False, rules=rules) is True
    assert should_skip_path(Path("README.md"), is_dir=False, rules=rules) is True

    dir_rules = BuildRuleSet(exclude_dirs=["cache_dir"])
    assert should_skip_path(Path("cache_dir"), is_dir=True, rules=dir_rules) is True
    assert should_skip_path(Path("nested/cache_dir/data.txt"), is_dir=False, rules=dir_rules) is True
    assert should_skip_path(Path("cache_dir"), is_dir=False, rules=dir_rules) is False


def test_build_rules_keep_vendored_packages_named_build_or_dist() -> None:
    rules = BuildRuleSet()

    assert should_skip_path(Path("build"), is_dir=True, rules=rules) is True
    assert should_skip_path(Path("dist/artifact.zip"), is_dir=False, rules=rules) is True
    assert should_skip_path(Path("vendor/build"), is_dir=True, rules=rules) is False
    assert should_skip_path(Path("vendor/build/__init__.py"), is_dir=False, rules=rules) is False
    assert should_skip_path(Path("vendor/dist"), is_dir=True, rules=rules) is False
    assert should_skip_path(Path("vendor/dist/__init__.py"), is_dir=False, rules=rules) is False


def test_build_and_pack_rules_skip_dependency_sync_work_dirs() -> None:
    build_rules = BuildRuleSet()
    pack_rules = PackRuleSet()

    for name in (".vendor.staging-0a1b2c3d", ".vendor.backup-0a1b2c3d"):
        for path, is_dir in ((Path(name), True), (Path(name, "old.py"), False)):
            assert should_skip_path(path, is_dir=is_dir, rules=build_rules) is True
            assert should_skip_pack_path(path, is_dir=is_dir, rules=pack_rules) is True
    marker = Path(".vendor.backup-0a1b2c3d.pending")
    assert should_skip_path(marker, is_dir=False, rules=build_rules) is True
    assert should_skip_pack_path(marker, is_dir=False, rules=pack_rules) is True
    # An in-place --clean of a linked or mounted vendor/ stages inside it.
    for path, is_dir in (
        (Path("vendor", ".vendor.staging-0a1b2c3d"), True),
        (Path("vendor", ".vendor.staging-0a1b2c3d", "half.py"), False),
    ):
        assert should_skip_path(path, is_dir=is_dir, rules=build_rules) is True
        assert should_skip_pack_path(path, is_dir=is_dir, rules=pack_rules) is True
    # Only exact generated names at the plugin root: a plugin's own
    # look-alike directory, or one nested deeper, is plugin source.
    for kept in (
        # Only a backup has a pending marker; this name is never generated.
        Path(".vendor.staging-0a1b2c3d.pending"),
        Path(".vendor.backup-notes", "data.txt"),
        Path(".vendor.staging-assets", "data.txt"),
        Path("assets", ".vendor.backup-0a1b2c3d", "data.txt"),
        # Only staging is ever created inside vendor/.
        Path("vendor", ".vendor.backup-0a1b2c3d", "data.txt"),
        # A plugin may ship its own files in vendor/bin, as on main.
        Path("vendor", "bin", "tool"),
        Path("vendor", "pkg", ".vendor.staging-0a1b2c3d", "data.txt"),
    ):
        assert should_skip_path(kept, is_dir=False, rules=build_rules) is False
        assert should_skip_pack_path(kept, is_dir=False, rules=pack_rules) is False


def test_build_plugin_writes_expected_profile_and_skips_runtime_artifacts(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    vendored_build = plugin_dir / "vendor" / "build"
    vendored_build.mkdir(parents=True)
    (vendored_build / "__init__.py").write_text("VALUE = 'vendored build package'\n", encoding="utf-8")
    package_path = tmp_path / "demo_plugin.neko-plugin"

    result = build_plugin(plugin_dir, package_path)

    assert result.plugin_id == "demo_plugin"
    assert result.package_path == package_path.resolve()
    assert result.staging_dir is None
    assert result.staged_file_count == 0
    assert result.profile_file_count == 0

    with zipfile.ZipFile(package_path) as archive:
        names = set(archive.namelist())
        assert "payload/plugins/demo_plugin/plugin.toml" in names
        assert "payload/plugins/demo_plugin/runtime.txt" in names
        assert "payload/plugins/demo_plugin/vendor/build/__init__.py" in names
        assert "payload/plugins/demo_plugin/vendor/httpx-0.27.0.dist-info/METADATA" in names
        assert "payload/dependencies.toml" in names
        assert "payload/plugins/demo_plugin/debug.tmp" not in names
        assert "payload/plugins/demo_plugin/cache_dir/cache.txt" not in names
        assert "payload/plugins/demo_plugin/__pycache__/module.pyc" not in names

        profile_text = archive.read("payload/profiles/default.toml").decode("utf-8")
        assert 'enabled_plugins = ["demo_plugin"]' in profile_text
        assert "auto_start = true" in profile_text
        assert 'token = "secret-token"' in profile_text
        assert "retry = 3" in profile_text
        assert "extra_table" not in profile_text

        dependency_text = archive.read("payload/dependencies.toml").decode("utf-8")
        assert 'python_requirements = ["httpx>=0.27", "pydantic>=2.0"]' in dependency_text
        assert 'vendor_path = "plugins/demo_plugin/vendor"' in dependency_text


def test_build_plugin_metadata_probe_leaves_no_bytecode_in_package(tmp_path: Path) -> None:
    plugin_dir = _make_importable_plugin_dir(tmp_path)
    package_path = tmp_path / "probe_plugin.neko-plugin"

    build_plugin(plugin_dir, package_path)

    _assert_probed_without_bytecode(package_path, ["probe_plugin"])
    assert inspect_package(package_path).payload_hash_verified is True


def test_build_plugin_excludes_scaffolded_agent_kit(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "AGENTS.md").write_text("agent guide\n", encoding="utf-8")
    (plugin_dir / "CLAUDE.md").write_text("read AGENTS.md\n", encoding="utf-8")
    skill_file = plugin_dir / ".agents" / "skills" / "neko-plugin" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("skill\n", encoding="utf-8")
    claude_link = plugin_dir / ".claude" / "skills"
    claude_link.parent.mkdir(parents=True)
    try:
        claude_link.symlink_to(Path("..") / ".agents" / "skills", target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")
    package_path = tmp_path / "demo_plugin.neko-plugin"

    build_plugin(plugin_dir, package_path)

    with zipfile.ZipFile(package_path) as archive:
        names = set(archive.namelist())
    assert "payload/plugins/demo_plugin/plugin.toml" in names
    assert not any(
        name.startswith(("payload/plugins/demo_plugin/.agents/", "payload/plugins/demo_plugin/.claude/"))
        or name in ("payload/plugins/demo_plugin/AGENTS.md", "payload/plugins/demo_plugin/CLAUDE.md")
        for name in names
    )


def test_build_bundle_metadata_probe_leaves_no_bytecode_in_package(tmp_path: Path) -> None:
    first = _make_importable_plugin_dir(tmp_path, "probe_one")
    second = _make_importable_plugin_dir(tmp_path, "probe_two")
    package_path = tmp_path / "probe.neko-bundle"

    build_bundle([first, second], package_path, bundle_id="probe_bundle")

    _assert_probed_without_bytecode(package_path, ["probe_one", "probe_two"])
    assert inspect_package(package_path).payload_hash_verified is True


def test_plugin_builder_default_import_mode_leaves_no_bytecode_in_package(tmp_path: Path) -> None:
    # Direct PluginBuilder() callers use normal imports, so probing writes __pycache__ into staging;
    # these bytecode files must also stay out of the package.
    plugin_dir = _make_importable_plugin_dir(tmp_path)
    package_path = tmp_path / "probe_plugin.neko-plugin"

    PluginBuilder().build_plugin(plugin_dir, package_path)

    _assert_probed_without_bytecode(package_path, ["probe_plugin"])
    assert inspect_package(package_path).payload_hash_verified is True


def test_build_plugin_rejects_pyproject_dependencies_without_vendor(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    shutil.rmtree(plugin_dir / "vendor")

    with pytest.raises(ValueError, match="vendor/ is missing"):
        build_plugin(plugin_dir, tmp_path / "demo_plugin.neko-plugin")


def test_build_plugin_rejects_requirements_txt(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "requirements.txt").write_text("httpx>=0.27\n", encoding="utf-8")

    with pytest.raises(ValueError, match="requirements.txt is not supported"):
        build_plugin(plugin_dir, tmp_path / "demo_plugin.neko-plugin")


def test_build_plugin_rejects_include_rules_that_drop_vendor(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "pyproject.toml").write_text(
        "\n".join(
            [
                "[project]",
                'name = "demo-plugin"',
                'version = "1.2.3"',
                'dependencies = ["httpx>=0.27", "pydantic>=2.0"]',
                "",
                "[tool.neko.build]",
                'include = ["plugin.toml", "pyproject.toml", "runtime.txt"]',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="package payload declares Python runtime dependencies"):
        build_plugin(plugin_dir, tmp_path / "demo_plugin.neko-plugin")


def test_inspect_package_reports_metadata_and_profiles(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)

    result = inspect_package(package_path)

    assert result.package_type == "plugin"
    assert result.package_id == "demo_plugin"
    assert result.package_name == "Demo Plugin"
    assert result.version == "1.2.3"
    assert result.metadata_found is True
    assert result.payload_hash_verified is True
    assert result.plugin_count == 1
    assert result.profile_names == ["default.toml"]
    assert result.plugins[0].plugin_id == "demo_plugin"
    assert result.dependencies is not None
    assert result.dependencies.plugins[0].python_requirements == ["httpx>=0.27", "pydantic>=2.0"]


def test_inspect_package_uses_dependency_manifest_when_pyproject_is_missing(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_prefixes(
        package_path,
        [
            "payload/plugins/demo_plugin/pyproject.toml",
            "payload/plugins/demo_plugin/vendor/",
        ],
    )

    with pytest.raises(ValueError, match="vendor/"):
        inspect_package(package_path)


def test_install_package_never_renames_existing_plugin_directory(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    build_plugin(plugin_dir, package_path)

    first = install_package(
        package_path,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
        on_conflict="rename",
    )

    assert first.installed_plugins[0].target_plugin_id == "demo_plugin"
    assert first.installed_plugins[0].renamed is False

    with pytest.raises(FileExistsError, match="demo_plugin"):
        install_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
            on_conflict="rename",
        )

    assert not (plugins_root / "demo_plugin_1").exists()


def test_executable_install_entry_points_default_to_fail_closed() -> None:
    assert inspect.signature(install_package).parameters["on_conflict"].default == "fail"
    assert inspect.signature(unpack_package).parameters["on_conflict"].default == "fail"


def test_unpack_package_never_renames_existing_plugin_directory(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    build_plugin(plugin_dir, package_path)
    (plugins_root / "demo_plugin").mkdir(parents=True)

    with pytest.raises(FileExistsError, match="demo_plugin"):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
            on_conflict="rename",
        )

    assert not (plugins_root / "demo_plugin_1").exists()


def test_unpack_package_preflights_profile_conflict_before_extracting_plugin(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    build_plugin(plugin_dir, package_path)
    profile_dir = profiles_root / "demo_plugin"
    profile_dir.mkdir(parents=True)
    (profile_dir / "default.toml").write_text("existing = true\n", encoding="utf-8")

    with pytest.raises(FileExistsError, match="demo_plugin"):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
        )

    assert not (plugins_root / "demo_plugin").exists()
    assert (profile_dir / "default.toml").read_text(encoding="utf-8") == "existing = true\n"


def test_install_package_rejects_payload_hash_mismatch(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _tamper_package(package_path, "payload/profiles/default.toml")

    with pytest.raises(ValueError, match="payload hash mismatch"):
        install_package(
            package_path,
            plugins_root=tmp_path / "plugins",
            profiles_root=tmp_path / "profiles",
            on_conflict="rename",
        )


def test_install_package_rejects_vendor_missing_required_dist_metadata(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_member(
        package_path,
        "payload/plugins/demo_plugin/vendor/httpx-0.27.0.dist-info/METADATA",
    )

    with pytest.raises(ValueError, match="httpx>=0.27"):
        install_package(
            package_path,
            plugins_root=tmp_path / "plugins",
            profiles_root=tmp_path / "profiles",
            on_conflict="rename",
        )


def test_install_package_rejects_unsafe_profile_package_id(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_member(
        package_path,
        "manifest.toml",
        "\n".join([
            'schema_version = "1.0"',
            'package_type = "plugin"',
            'id = "../outside"',
            'package_name = "Bad Package"',
            'version = "1.0.0"',
        ]) + "\n",
    )

    with pytest.raises(ValueError, match="manifest.toml field 'id'"):
        install_package(
            package_path,
            plugins_root=tmp_path / "plugins",
            profiles_root=tmp_path / "profiles",
            on_conflict="rename",
        )

    assert not (tmp_path / "outside").exists()


def test_build_plugin_keep_staging_preserves_artifact_paths(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"

    result = build_plugin(plugin_dir, package_path, keep_staging=True)

    assert result.staging_dir is not None
    assert result.staging_dir.exists()
    assert result.staged_file_count >= 3
    assert result.profile_file_count == 1
    assert any(path.name == "plugin.toml" for path in result.staged_files)
    assert result.profile_files[0].name == "default.toml"


def test_inspect_package_fails_when_manifest_is_missing(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_member(package_path, "manifest.toml")

    with pytest.raises(FileNotFoundError, match="manifest.toml"):
        inspect_package(package_path)


def test_inspect_package_explains_extra_parent_folder(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "nested.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _wrap_package_in_parent_folder(package_path)

    with pytest.raises(FileNotFoundError, match="extra parent folder"):
        inspect_package(package_path)


def test_inspect_package_rejects_case_equivalent_paths(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "case-collision.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _append_package_members(
        package_path,
        [("payload/plugins/demo_plugin/RUNTIME.txt", b"shadow")],
    )

    with pytest.raises(ValueError, match="equivalent on common filesystems"):
        inspect_package(package_path)


def test_inspect_package_rejects_case_equivalent_implicit_directories(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "implicit-directory-collision.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _append_package_members(
        package_path,
        [
            ("payload/plugins/demo_plugin/Config/a.py", b"a"),
            ("payload/plugins/demo_plugin/config/b.py", b"b"),
        ],
    )

    with pytest.raises(ValueError, match="directory paths that are equivalent"):
        inspect_package(package_path)


def test_inspect_package_rejects_file_directory_prefix_collision(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "prefix-collision.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _append_package_members(
        package_path,
        [
            ("payload/plugins/demo_plugin/collision", b"file"),
            ("payload/plugins/demo_plugin/collision/child.txt", b"child"),
        ],
    )

    with pytest.raises(ValueError, match="file/directory path conflict"):
        inspect_package(package_path)


def test_inspect_package_rejects_file_explicit_directory_prefix_collision(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "explicit-directory-prefix-collision.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _append_package_members(
        package_path,
        [
            ("payload/plugins/demo_plugin/collision", b"file"),
            ("payload/plugins/demo_plugin/collision/empty/", b""),
        ],
    )

    with pytest.raises(ValueError, match="file/directory path conflict"):
        inspect_package(package_path)


def test_inspect_package_enforces_global_entry_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_path = tmp_path / "too-many.neko-plugin"
    with zipfile.ZipFile(package_path, "w") as archive:
        archive.writestr("manifest.toml", b"x")
        archive.writestr("other.txt", b"y")
    monkeypatch.setattr(archive_utils, "MAX_ARCHIVE_ENTRIES", 1)

    with pytest.raises(ValueError, match="too many entries"):
        inspect_package(package_path)


def test_inspect_package_enforces_global_uncompressed_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_path = tmp_path / "too-large.neko-plugin"
    with zipfile.ZipFile(package_path, "w") as archive:
        archive.writestr("manifest.toml", b"xx")
    monkeypatch.setattr(archive_utils, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 1)

    with pytest.raises(ValueError, match="expands to"):
        inspect_package(package_path)


@pytest.mark.parametrize(
    ("attack", "expected_detail"),
    [
        ("compression_ratio", "compression ratio"),
        ("oversized_member", "single-member limit"),
    ],
)
def test_public_unpack_rejects_archive_bombs_before_reading_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attack: str,
    expected_detail: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / f"{attack}.neko-plugin"
    build_plugin(plugin_dir, package_path)
    bomb_member = "payload/plugins/demo_plugin/bomb.bin"
    if attack == "compression_ratio":
        content = b"\0" * (256 * 1024)
        compression = zipfile.ZIP_DEFLATED
    else:
        content = b"x" * 2048
        compression = zipfile.ZIP_STORED
    with zipfile.ZipFile(package_path, "a") as archive:
        archive.writestr(bomb_member, content, compress_type=compression)

    if attack == "oversized_member":
        monkeypatch.setattr(archive_utils, "MAX_ARCHIVE_MEMBER_BYTES", 1024)
        monkeypatch.setattr(
            archive_utils,
            "MAX_ARCHIVE_COMPRESSION_RATIO",
            1_000_000,
        )
    original_open = zipfile.ZipFile.open

    def guarded_open(archive, member, *args, **kwargs):  # type: ignore[no-untyped-def]
        member_name = member.filename if isinstance(member, zipfile.ZipInfo) else member
        if member_name == bomb_member:
            raise AssertionError("archive bomb payload must not be opened")
        return original_open(archive, member, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", guarded_open)

    with pytest.raises(ValueError, match=expected_detail):
        unpack_package(
            package_path,
            plugins_root=tmp_path / "plugins",
            profiles_root=tmp_path / "profiles",
        )


def test_extract_member_enforces_max_archive_member_bytes_and_stream_overflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.neko_plugin_cli.public.unpack import PackageUnpacker

    unpacker = PackageUnpacker()
    member_name = "payload/plugins/demo_plugin/payload.bin"
    monkeypatch.setattr(archive_utils, "MAX_ARCHIVE_MEMBER_BYTES", 1024)

    oversized_pkg = tmp_path / "oversized-member.neko-plugin"
    with zipfile.ZipFile(oversized_pkg, "w") as archive:
        archive.writestr(member_name, b"a" * 2048)

    oversized_target = tmp_path / "out_oversized" / "payload.bin"
    with zipfile.ZipFile(oversized_pkg, "r") as archive:
        with pytest.raises(ValueError, match="1024-byte read limit"):
            unpacker.extract_member(archive, member_name, oversized_target)
    assert not oversized_target.exists()

    crafted_pkg = tmp_path / "crafted-stream.neko-plugin"
    with zipfile.ZipFile(crafted_pkg, "w") as archive:
        archive.writestr(member_name, b"b" * 64)

    class _OverflowStream:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload
            self._offset = 0

        def __enter__(self) -> "_OverflowStream":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            if self._offset >= len(self._payload):
                return b""
            if size is None or size < 0:
                chunk = self._payload[self._offset :]
            else:
                chunk = self._payload[self._offset : self._offset + size]
            self._offset += len(chunk)
            return chunk

    crafted_target = tmp_path / "out_crafted" / "payload.bin"
    with zipfile.ZipFile(crafted_pkg, "r") as archive:
        monkeypatch.setattr(archive, "open", lambda *_a, **_kw: _OverflowStream(b"z" * 2048))
        with pytest.raises(ValueError, match="1024-byte read limit"):
            unpacker.extract_member(archive, member_name, crafted_target)
    assert not crafted_target.exists()


def test_inspection_streams_members_without_zipfile_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "streamed.neko-plugin"
    build_plugin(plugin_dir, package_path)

    def forbidden_read(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("package members must use bounded streaming reads")

    monkeypatch.setattr(zipfile.ZipFile, "read", forbidden_read)

    assert inspect_package(package_path).package_id == "demo_plugin"


@pytest.mark.parametrize(
    "limit_name",
    [
        "MAX_ARCHIVE_TOML_BYTES",
        "MAX_ARCHIVE_DISTRIBUTION_METADATA_BYTES",
    ],
)
def test_inspection_bounds_small_metadata_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit_name: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "bounded-metadata.neko-plugin"
    build_plugin(plugin_dir, package_path)
    monkeypatch.setattr(archive_utils, limit_name, 16)

    with pytest.raises(ValueError, match="16-byte read limit"):
        inspect_package(package_path)


def test_inspect_package_rejects_folder_manifest_id_mismatch(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "identity-mismatch.neko-plugin"
    build_plugin(plugin_dir, package_path)
    plugin_toml = (plugin_dir / "plugin.toml").read_text(encoding="utf-8").replace(
        'id = "demo_plugin"',
        'id = "different_plugin"',
    )
    _rewrite_package_member(
        package_path,
        "payload/plugins/demo_plugin/plugin.toml",
        plugin_toml,
    )

    with pytest.raises(ValueError, match="does not match plugin.toml id"):
        inspect_package(package_path)


def test_inspect_package_fails_when_plugin_toml_is_missing(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_member(package_path, "payload/plugins/demo_plugin/plugin.toml")

    with pytest.raises(ValueError, match="plugin.toml"):
        inspect_package(package_path)


def test_inspect_package_rejects_removed_script_plugin_type(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    plugin_toml = (plugin_dir / "plugin.toml").read_text(encoding="utf-8").replace(
        'type = "plugin"',
        'type = "script"',
    )
    _rewrite_package_member(
        package_path,
        "payload/plugins/demo_plugin/plugin.toml",
        plugin_toml,
    )

    with pytest.raises(ValueError, match="plugin.type"):
        inspect_package(package_path)


def test_install_package_rejects_removed_script_type_before_extraction(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    plugin_toml = (plugin_dir / "plugin.toml").read_text(encoding="utf-8").replace(
        'type = "plugin"',
        'type = "script"',
    )
    _rewrite_package_member(
        package_path,
        "payload/plugins/demo_plugin/plugin.toml",
        plugin_toml,
    )
    plugins_root = tmp_path / "installed-plugins"

    with pytest.raises(ValueError, match="plugin.type"):
        install_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=tmp_path / "installed-profiles",
        )

    assert not plugins_root.exists() or not any(plugins_root.iterdir())


def test_unpack_package_rejects_removed_script_type_before_extraction(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    plugin_toml = (plugin_dir / "plugin.toml").read_text(encoding="utf-8").replace(
        'type = "plugin"',
        'type = "script"',
    )
    _rewrite_package_member(
        package_path,
        "payload/plugins/demo_plugin/plugin.toml",
        plugin_toml,
    )
    plugins_root = tmp_path / "unpacked-plugins"

    with pytest.raises(ValueError, match="plugin.type"):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=tmp_path / "unpacked-profiles",
        )

    assert not plugins_root.exists() or not any(plugins_root.iterdir())


def test_inspect_package_without_metadata_reports_unverified_hash(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_member(package_path, "metadata.toml")

    result = inspect_package(package_path)

    assert result.metadata_found is False
    assert result.payload_hash
    assert result.payload_hash_verified is None


def test_build_bundle_writes_multi_plugin_archive_and_installs(tmp_path: Path) -> None:
    first_plugin = _make_plugin_dir(tmp_path, plugin_id="bundle_one")
    second_plugin = _make_plugin_dir(tmp_path, plugin_id="bundle_two")
    package_path = tmp_path / "demo_bundle.neko-bundle"

    result = build_bundle(
        [first_plugin, second_plugin],
        package_path,
        bundle_id="demo_bundle",
        package_name="Demo Bundle",
        version="0.2.0",
    )

    assert result.package_type == "bundle"
    assert result.plugin_id == "demo_bundle"
    assert result.plugin_ids == ["bundle_one", "bundle_two"]
    assert result.package_path == package_path.resolve()

    inspect_result = inspect_package(package_path)
    assert inspect_result.package_type == "bundle"
    assert inspect_result.package_id == "demo_bundle"
    assert inspect_result.package_name == "Demo Bundle"
    assert inspect_result.plugin_count == 2
    assert [item.plugin_id for item in inspect_result.plugins] == ["bundle_one", "bundle_two"]

    install_result = install_package(
        package_path,
        plugins_root=tmp_path / "plugins",
        profiles_root=tmp_path / "profiles",
        on_conflict="rename",
    )
    assert install_result.package_type == "bundle"
    assert install_result.package_id == "demo_bundle"
    assert install_result.package_type == inspect_result.package_type
    assert install_result.package_id == inspect_result.package_id
    assert install_result.metadata_found == inspect_result.metadata_found
    assert install_result.payload_hash == inspect_result.payload_hash
    assert install_result.payload_hash_verified == inspect_result.payload_hash_verified
    assert install_result.installed_plugin_count == 2
    assert (tmp_path / "plugins" / "bundle_one" / "plugin.toml").is_file()
    assert (tmp_path / "plugins" / "bundle_two" / "plugin.toml").is_file()


def test_install_bundle_rejects_existing_plugin_without_partial_promotion(tmp_path: Path) -> None:
    first_plugin = _make_plugin_dir(tmp_path, plugin_id="foo")
    second_plugin = _make_plugin_dir(tmp_path, plugin_id="bar")
    package_path = tmp_path / "bundle.neko-bundle"
    build_bundle(
        [first_plugin, second_plugin],
        package_path,
        bundle_id="bundle",
        package_name="Bundle",
        version="1.0.0",
    )
    plugins_root = tmp_path / "plugins"
    (plugins_root / "foo").mkdir(parents=True)

    with pytest.raises(FileExistsError, match="foo"):
        install_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=tmp_path / "profiles",
        )

    assert not (plugins_root / "bar").exists()


def test_build_bundle_rejects_unsafe_bundle_id(tmp_path: Path) -> None:
    first_plugin = _make_plugin_dir(tmp_path, plugin_id="bundle_one")
    second_plugin = _make_plugin_dir(tmp_path, plugin_id="bundle_two")

    with pytest.raises(ValueError, match="bundle_id"):
        build_bundle(
            [first_plugin, second_plugin],
            tmp_path / "bad.neko-bundle",
            bundle_id="../bad",
        )


def test_build_metadata_does_not_store_absolute_source_paths(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, plugin_id="metadata_demo")
    package_path = tmp_path / "metadata_demo.neko-plugin"

    build_plugin(plugin_dir, package_path)

    with zipfile.ZipFile(package_path) as archive:
        metadata = archive.read("metadata.toml").decode("utf-8")

    assert str(plugin_dir.resolve()) not in metadata
    assert 'paths = ["metadata_demo"]' in metadata


def test_plugin_tree_walk_does_not_descend_into_sync_work_dirs(tmp_path, monkeypatch):
    # A backup is retained when it holds a mount; build/pack must not walk it.
    from plugin.neko_plugin_cli.core import build_rules

    (tmp_path / ".vendor.backup-0a1b2c3d" / "deep").mkdir(parents=True)
    (tmp_path / ".vendor.backup-0a1b2c3d.pending").touch()
    (tmp_path / "vendor" / ".vendor.staging-1111abcd" / "deep").mkdir(parents=True)
    (tmp_path / ".vendor.backup-notes").mkdir()
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("x = 1", encoding="utf-8")
    visited = []
    real_walk = build_rules.os.walk

    def walk(top, *args, **kwargs):
        for entry in real_walk(top, *args, **kwargs):
            visited.append(Path(entry[0]).relative_to(tmp_path))
            yield entry

    monkeypatch.setattr(build_rules.os, "walk", walk)
    paths = build_rules.walk_plugin_tree(tmp_path)

    pruned = {
        Path(".vendor.backup-0a1b2c3d"),
        Path("vendor", ".vendor.staging-1111abcd"),
    }
    assert not any(
        path == root or root in path.parents for path in visited for root in pruned
    )
    assert paths == sorted(
        path
        for path in tmp_path.rglob("*")
        if not any(
            rel == root or root in rel.parents
            for rel in [path.relative_to(tmp_path)]
            for root in pruned
        )
    )


@pytest.mark.parametrize("error", [OSError(5, "I/O error"), PermissionError(13, "denied")])
def test_plugin_tree_walk_raises_like_rglob(tmp_path, monkeypatch, error):
    # rglob skipped only denied directories; any other error must fail the
    # build instead of silently dropping the subtree.
    import os

    from plugin.neko_plugin_cli.core import build_rules

    (tmp_path / "broken").mkdir()
    (tmp_path / "ok.py").write_text("x = 1", encoding="utf-8")
    real_scandir = os.scandir

    def scandir(path="."):
        if Path(path) == tmp_path / "broken":
            raise error
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    if isinstance(error, PermissionError):
        assert tmp_path / "ok.py" in build_rules.walk_plugin_tree(tmp_path)
    else:
        with pytest.raises(OSError):
            build_rules.walk_plugin_tree(tmp_path)


def test_pack_plugin_and_bundle_normalize_nfd_filenames_to_nfc(tmp_path: Path) -> None:
    import unicodedata
    import zipfile

    from plugin.neko_plugin_cli.core.install import install_package
    from plugin.neko_plugin_cli.public import inspect_package, pack_bundle, pack_plugin

    def _make_plugin(root: Path, plugin_id: str, nfd_filename: str) -> Path:
        pdir = root / plugin_id
        pdir.mkdir(parents=True)
        (pdir / "plugin.toml").write_text(
            f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "0.1.0"\n'
            f'entry = "plugins.{plugin_id}:Plugin"\n',
            encoding="utf-8",
        )
        (pdir / "__init__.py").write_text("class Plugin:\n    pass\n", encoding="utf-8")
        (pdir / nfd_filename).write_text("hello", encoding="utf-8")
        return pdir

    nfd_name = unicodedata.normalize("NFD", "café.txt")
    nfc_name = unicodedata.normalize("NFC", "café.txt")

    single_dir = _make_plugin(tmp_path / "src_single", "nfd_single", nfd_name)
    single_pkg = tmp_path / "out" / "nfd_single.neko-plugin"
    pack_plugin(single_dir, single_pkg)

    inspected = inspect_package(single_pkg)
    assert inspected.payload_hash_verified is True
    with zipfile.ZipFile(single_pkg) as zf:
        assert f"payload/plugins/nfd_single/{nfc_name}" in zf.namelist()
    installed = install_package(
        single_pkg,
        plugins_root=tmp_path / "inst_single",
        profiles_root=tmp_path / "prof_single",
    )
    assert installed.payload_hash_verified is True
    assert installed.installed_plugin_count == 1
    assert (tmp_path / "inst_single" / "nfd_single" / nfc_name).is_file()

    plug_a = _make_plugin(tmp_path / "src_bundle", "nfd_a", nfd_name)
    plug_b = _make_plugin(tmp_path / "src_bundle", "nfd_b", "plain.txt")
    bundle_pkg = tmp_path / "out" / "nfd_bundle.neko-bundle"
    pack_bundle([plug_a, plug_b], bundle_pkg, bundle_id="nfd_bundle")

    inspected_bundle = inspect_package(bundle_pkg)
    assert inspected_bundle.payload_hash_verified is True
    with zipfile.ZipFile(bundle_pkg) as zf:
        assert f"payload/plugins/nfd_a/{nfc_name}" in zf.namelist()
    installed_bundle = install_package(
        bundle_pkg,
        plugins_root=tmp_path / "inst_bundle",
        profiles_root=tmp_path / "prof_bundle",
    )
    assert installed_bundle.payload_hash_verified is True
    assert installed_bundle.installed_plugin_count == 2
    assert (tmp_path / "inst_bundle" / "nfd_a" / nfc_name).is_file()
    assert (tmp_path / "inst_bundle" / "nfd_b" / "plain.txt").is_file()


def _rehash_package(package_path: Path) -> None:
    """Rewrite metadata.toml's payload hash after editing the payload."""
    with zipfile.ZipFile(package_path) as archive:
        new_hash = archive_utils.compute_archive_payload_hash(archive)
        old_hash = (archive_utils.read_metadata(archive) or {})["payload"]["hash"]
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            if info.filename == "metadata.toml":
                data = data.replace(old_hash.encode(), new_hash.encode())
            dst.writestr(info, data)


def _lock_only_package(tmp_path: Path, *, with_lock: bool) -> Path:
    """A package that declares dependencies, ships no vendor/, with or without uv.lock."""
    plugin_dir = _make_plugin_dir(tmp_path)
    if with_lock:
        (plugin_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_prefixes(package_path, ["payload/plugins/demo_plugin/vendor/"])
    _rehash_package(package_path)
    return package_path


def test_inspect_package_accepts_dependencies_locked_instead_of_vendored(tmp_path: Path) -> None:
    package_path = _lock_only_package(tmp_path, with_lock=True)

    result = inspect_package(package_path)

    assert result.payload_hash_verified is True
    assert result.dependencies.plugins[0].python_requirements == ["httpx>=0.27", "pydantic>=2.0"]


def test_inspect_package_still_rejects_dependencies_without_vendor_or_lock(tmp_path: Path) -> None:
    package_path = _lock_only_package(tmp_path, with_lock=False)

    with pytest.raises(ValueError, match="nor a uv.lock"):
        inspect_package(package_path)


def test_install_package_keeps_uv_lock_of_a_locked_package(tmp_path: Path) -> None:
    package_path = _lock_only_package(tmp_path, with_lock=True)
    plugins_root = tmp_path / "plugins"

    install_package(package_path, plugins_root=plugins_root, profiles_root=tmp_path / "profiles")

    installed = plugins_root / "demo_plugin"
    assert (installed / "uv.lock").read_text(encoding="utf-8") == "version = 1\n"
    assert (installed / "pyproject.toml").is_file()
    assert not (installed / "vendor").exists()


def test_install_package_rejects_dependencies_without_vendor_or_lock(tmp_path: Path) -> None:
    package_path = _lock_only_package(tmp_path, with_lock=False)

    with pytest.raises(ValueError, match="nor a uv.lock"):
        install_package(package_path, plugins_root=tmp_path / "plugins", profiles_root=tmp_path / "profiles")
    assert not (tmp_path / "plugins" / "demo_plugin").exists()


def test_locked_package_with_vendor_still_checks_the_vendor(tmp_path: Path) -> None:
    # A package shipping both keeps today's rule: its vendor/ must satisfy pyproject.
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_prefixes(
        package_path, ["payload/plugins/demo_plugin/vendor/pydantic-2.0.0.dist-info/"],
    )
    _rehash_package(package_path)

    with pytest.raises(ValueError, match="does not satisfy"):
        inspect_package(package_path)


@pytest.mark.parametrize(
    "unsafe_id",
    ["../escape", "/tmp/escape", "a/b", "a\\b", "..", ".", "bad."],
)
@pytest.mark.parametrize("on_conflict", ["fail", "rename"])
def test_unpack_package_rejects_traversal_package_id(
    tmp_path: Path,
    unsafe_id: str,
    on_conflict: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "demo_plugin.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_member(
        package_path,
        "manifest.toml",
        "\n".join([
            'schema_version = "1.0"',
            'package_type = "plugin"',
            f'id = {json.dumps(unsafe_id)}',
            'package_name = "Bad Package"',
            'version = "1.0.0"',
        ]) + "\n",
    )

    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    with pytest.raises(ValueError, match="manifest.toml field 'id'"):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
            on_conflict=on_conflict,
        )
    assert not (tmp_path / "escape").exists()
    assert not (plugins_root / "demo_plugin").exists()


def test_unpack_package_rejects_symlink_archive_member(tmp_path: Path) -> None:
    import stat

    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "symlink.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_member(package_path, "metadata.toml")

    info = zipfile.ZipInfo("payload/plugins/demo_plugin/escape_link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(package_path, "a") as archive:
        archive.writestr(info, b"/etc/passwd")

    with pytest.raises(ValueError, match="symlink"):
        unpack_package(
            package_path,
            plugins_root=tmp_path / "plugins",
            profiles_root=tmp_path / "profiles",
        )


def test_unpack_package_rejects_symlink_before_writing_earlier_plugin_files(tmp_path: Path) -> None:
    import stat

    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "symlink-after-toml.neko-plugin"
    build_plugin(plugin_dir, package_path)
    _rewrite_package_without_member(package_path, "metadata.toml")

    # Ensure payload/plugins/demo_plugin/plugin.toml precedes the symlink entry.
    info = zipfile.ZipInfo("payload/plugins/demo_plugin/zzz_escape_link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(package_path, "a") as archive:
        archive.writestr(info, b"/etc/passwd")

    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    with pytest.raises(ValueError, match="symlink"):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
        )
    assert not (plugins_root / "demo_plugin").exists()
    assert not (profiles_root / "demo_plugin").exists()


def test_unpack_package_rolls_back_created_plugin_dir_on_mid_extract_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "extra.txt").write_text("second file", encoding="utf-8")
    package_path = tmp_path / "mid-fail.neko-plugin"
    build_plugin(plugin_dir, package_path)

    from plugin.neko_plugin_cli.public.unpack import PackageUnpacker

    real_extract_member = PackageUnpacker.extract_member

    def _fail_on_extra(self, archive, member_name, target_path, *, root=None):
        if member_name.endswith("extra.txt"):
            raise RuntimeError("simulated mid-extraction failure")
        return real_extract_member(self, archive, member_name, target_path, root=root)

    monkeypatch.setattr(PackageUnpacker, "extract_member", _fail_on_extra)
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"

    with pytest.raises(RuntimeError, match="simulated mid-extraction failure"):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
        )
    assert not (plugins_root / "demo_plugin").exists()
    assert not (profiles_root / "demo_plugin").exists()


def test_unpack_package_rollback_never_deletes_concurrently_created_target_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.neko_plugin_cli.public.unpack import PackageUnpacker

    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "race.neko-plugin"
    build_plugin(plugin_dir, package_path)

    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    real_plan = PackageUnpacker.plan_plugin_targets
    sentinel = plugins_root / "demo_plugin" / "concurrent_owner.txt"

    def _plan_with_concurrent_race(self, plugin_folders, root, *, on_conflict):
        mapping = real_plan(self, plugin_folders, root, on_conflict=on_conflict)
        # Simulate another installer creating the directory after preflight and before mkdir claim.
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text("do not delete", encoding="utf-8")
        return mapping

    monkeypatch.setattr(PackageUnpacker, "plan_plugin_targets", _plan_with_concurrent_race)

    with pytest.raises(FileExistsError):
        unpack_package(
            package_path,
            plugins_root=plugins_root,
            profiles_root=profiles_root,
        )
    assert sentinel.exists()
    assert sentinel.read_text(encoding="utf-8") == "do not delete"
