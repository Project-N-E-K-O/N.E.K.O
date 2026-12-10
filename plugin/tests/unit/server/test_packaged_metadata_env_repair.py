"""Foreign-environment metadata is cached outside installed plugin files.

The host cache is isolated by installation, package contents and environment.
Root plugin.meta.local.json remains plugin-owned data, including during builds.
Cache failures and unfingerprintable trees must be rejected before source
hashing. Existing schema upgrades and all metadata validation remain intact.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import sys
from pathlib import Path

import pytest

from plugin.server.infrastructure import packaged_metadata

pytestmark = pytest.mark.plugin_unit

_META = packaged_metadata.PACKAGED_METADATA_FILENAME
_LOCAL = "plugin.meta.local.json"
_SCHEMA = packaged_metadata.PACKAGED_METADATA_SCHEMA_VERSION


def _write_plugin(
    tmp_path: Path,
    *,
    name: str = "demo",
    build_env: dict | None = None,
    schema: int | None = None,
    with_meta: bool = True,
) -> Path:
    """A minimal plugin directory with valid plugin.meta.json.

    Compute actual current-tree fingerprints so all reader checks pass except the tested dimension.
    """
    plugin_dir = tmp_path / name
    plugin_dir.mkdir(parents=True)
    # Require a [plugin] section: _refresh_scanned_packaged_metadata checks manifest ID
    # against runtime ID, embedded in handler keys; wrong ownership prevents matching.
    (plugin_dir / "plugin.toml").write_text(f"[plugin]\nid = '{name}'\n", encoding="utf-8")
    (plugin_dir / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    if not with_meta:
        return plugin_dir
    payload = {
        "schema_version": _SCHEMA if schema is None else schema,
        "sdk_version": packaged_metadata.SDK_VERSION,
        "source_sha256": packaged_metadata.compute_source_sha256(plugin_dir),
        "source_files": packaged_metadata.source_file_names(plugin_dir)[0],
        "source_bytes": packaged_metadata.source_stat_summary(plugin_dir).total_bytes,
        "build_env": (
            packaged_metadata.build_environment() if build_env is None else build_env
        ),
        "entries": [{"id": "go", "name": "Go"}],
        "handlers": {"demo.go": {"event_type": "plugin_entry", "id": "go", "name": "Old"}},
        "entry_methods": {"go": "go"},
        "entries_config_sha256": packaged_metadata.entries_config_digest({}, {}),
    }
    (plugin_dir / _META).write_text(json.dumps(payload), encoding="utf-8")
    return plugin_dir


def _foreign_env(**overrides) -> dict:
    env = dict(packaged_metadata.build_environment())
    env.update(overrides)
    return env


@pytest.mark.parametrize("relative_path", [
    ".vendor.staging-deadbeef", ".vendor.backup-deadbeef",
    ".vendor.backup-deadbeef.pending", "vendor/.vendor.staging-deadbeef",
])
def test_sync_work_paths_do_not_enter_metadata_fingerprint(tmp_path, monkeypatch, relative_path):
    from plugin.neko_plugin_cli.core.build_rules import BuildRuleSet, should_skip_path

    plugin_dir = _write_plugin(tmp_path)
    (plugin_dir / "vendor").mkdir()
    (plugin_dir / "vendor/dependency.py").write_text("VALUE = 1\n", encoding="utf-8")
    before = packaged_metadata.compute_source_sha256(plugin_dir)
    names = packaged_metadata.source_file_names(plugin_dir)[0]
    work_path = plugin_dir / relative_path
    if relative_path.endswith(".pending"):
        work_path.write_text("pending\n", encoding="utf-8")
    else:
        work_path.mkdir()
        (work_path / "large_dependency.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert should_skip_path(Path(relative_path), is_dir=work_path.is_dir(), rules=BuildRuleSet())

    scandir = packaged_metadata.os.scandir

    def guarded_scandir(path):
        assert Path(path) != work_path, "fingerprint descended into a dependency work tree"
        return scandir(path)

    monkeypatch.setattr(packaged_metadata.os, "scandir", guarded_scandir)
    assert packaged_metadata.source_file_names(plugin_dir)[0] == names
    assert packaged_metadata.compute_source_sha256(plugin_dir) == before


@pytest.mark.parametrize("relative_path", [
    ".vendor.backup-notes", ".vendor.staging-deadbeef.pending",
    "data/.vendor.staging-deadbeef",
])
def test_similar_plugin_owned_paths_remain_fingerprinted(tmp_path, relative_path):
    plugin_dir = _write_plugin(tmp_path)
    before = packaged_metadata.compute_source_sha256(plugin_dir)
    source = plugin_dir / relative_path / "owned.py"
    source.parent.mkdir(parents=True)
    source.write_text("VALUE = 2\n", encoding="utf-8")
    assert f"{relative_path}/owned.py" in packaged_metadata.source_file_names(plugin_dir)[0]
    assert packaged_metadata.compute_source_sha256(plugin_dir) != before


_SCAN_KWARGS = dict(
    entries=[{"id": "go", "name": "Go"}],
    handlers={"demo.go": {"event_type": "plugin_entry", "id": "go", "name": "Scanned", "timeout": 7}},
    entry_methods={"go": "go"},
    conf={},
    pdata={},
)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_bytes().decode("utf-8"))


def _cache_path(plugin_dir: Path) -> Path:
    path = packaged_metadata.local_packaged_metadata_path(plugin_dir)
    assert path is not None
    return path


def test_package_updates_bound_the_host_cache_and_preserve_current_metadata(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(packaged_metadata, "_LOCAL_METADATA_CACHE_MAX_FILES", 2)
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    paths = []
    for release in range(5):
        package = _read_json(plugin_dir / _META)
        package["release"] = release
        packaged_bytes = json.dumps(package).encode("utf-8")
        (plugin_dir / _META).write_bytes(packaged_bytes)
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir,
            before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **_SCAN_KWARGS,
        )
        paths.append(_cache_path(plugin_dir))
        timestamp = (release + 1) * 1_000_000_000
        os.utime(paths[-1], ns=(timestamp, timestamp))
        assert (plugin_dir / _META).read_bytes() == packaged_bytes

    assert set(paths[-1].parent.glob("*.json")) == set(paths[-2:])
    assert packaged_metadata.read_packaged_metadata(
        plugin_dir
    ).built_in_this_environment


def test_cache_retention_preserves_business_files_and_directories(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(packaged_metadata, "_LOCAL_METADATA_CACHE_MAX_FILES", 1)
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    current = _cache_path(plugin_dir)
    current.parent.mkdir(parents=True)
    business = current.parent / "notes.json"
    business.write_text("business data", encoding="utf-8")
    directory = current.parent / ("a" * 64 + ".json")
    directory.mkdir()
    (directory / "keep.txt").write_text("nested data", encoding="utf-8")
    obsolete = current.parent / ("b" * 64 + ".json")
    obsolete.write_text("old generated cache", encoding="utf-8")

    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    assert current.is_file()
    assert not obsolete.exists()
    assert business.read_text(encoding="utf-8") == "business data"
    assert (directory / "keep.txt").read_text(encoding="utf-8") == "nested data"


def test_cache_prune_failure_does_not_fail_a_successful_write(tmp_path, monkeypatch):
    monkeypatch.setattr(packaged_metadata, "_LOCAL_METADATA_CACHE_MAX_FILES", 1)
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    current = _cache_path(plugin_dir)
    current.parent.mkdir(parents=True)
    obsolete = current.parent / ("c" * 64 + ".json")
    obsolete.write_text("old generated cache", encoding="utf-8")
    original_unlink = Path.unlink
    attempted = []

    def deny_obsolete(path, *args, **kwargs):
        if path == obsolete:
            attempted.append(path)
            raise PermissionError("cache is temporarily held open")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_obsolete)
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    assert attempted == [obsolete]
    assert obsolete.exists()
    assert packaged_metadata.read_packaged_metadata(
        plugin_dir
    ).built_in_this_environment


def test_cache_retention_does_not_delete_a_concurrently_refreshed_file(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(packaged_metadata, "_LOCAL_METADATA_CACHE_MAX_FILES", 1)
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    current = _cache_path(plugin_dir)
    current.parent.mkdir(parents=True)
    obsolete = current.parent / ("d" * 64 + ".json")
    obsolete.write_text("old", encoding="utf-8")
    os.utime(obsolete, ns=(1, 1))
    original_stat = Path.stat

    def refresh_before_recheck(path, *args, **kwargs):
        if path == obsolete:
            path.write_text("refreshed by another writer", encoding="utf-8")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", refresh_before_recheck)
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    assert obsolete.read_text(encoding="utf-8") == "refreshed by another writer"


def test_more_than_128_installations_keep_their_current_caches(tmp_path):
    caches = []
    for installation in range(129):
        plugin_id = f"demo_{installation}"
        plugin_dir = _write_plugin(
            tmp_path / str(installation),
            name=plugin_id,
            build_env=_foreign_env(python="3.9"),
        )
        scan_kwargs = {
            **_SCAN_KWARGS,
            "handlers": {
                f"{plugin_id}.go": {
                    "event_type": "plugin_entry",
                    "id": "go",
                    "name": "Scanned",
                    "timeout": 7,
                }
            },
        }
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir,
            before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **scan_kwargs,
        )
        caches.append((plugin_dir, _cache_path(plugin_dir)))
    assert len({path.parent for _plugin, path in caches}) == 129
    for plugin_dir, path in caches:
        assert path.is_file()
        assert "plugin-runtime" in path.parts and "meta-cache" in path.parts
        assert packaged_metadata.read_packaged_metadata(
            plugin_dir
        ).built_in_this_environment


def test_host_cache_lives_under_plugin_runtime_meta_cache_by_plugin_id(tmp_path):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    current = _cache_path(plugin_dir)
    assert current.parent.name == "demo"
    assert current.parent.parent.name == "meta-cache"
    assert current.parent.parent.parent.name == "plugin-runtime"
    result = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert result.built_in_this_environment
    assert result.handlers["demo.go"]["name"] == "Scanned"


@pytest.mark.parametrize("layout", ["scoped", "legacy"])
def test_replacement_digest_invalidates_cache_even_with_preserved_source_stats(
    tmp_path,
    monkeypatch,
    layout,
):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    original_path = _cache_path(plugin_dir)
    cached = original_path
    if layout == "legacy":
        cached = original_path.parent.parent / original_path.name
        original_path.replace(cached)
    cached_mtime = cached.stat().st_mtime_ns

    # A correctly rebuilt package updates its digest even when extraction
    # preserves source names, byte counts and timestamps at the same path.
    package = _read_json(plugin_dir / _META)
    old_digest = package["source_sha256"]
    (plugin_dir / "main.py").write_text("VALUE = 2\n", encoding="utf-8")
    package["source_sha256"] = packaged_metadata.compute_source_sha256(plugin_dir)
    assert package["source_sha256"] != old_digest
    (plugin_dir / _META).write_text(json.dumps(package), encoding="utf-8")
    preserved = cached_mtime - 10_000_000_000
    for path in plugin_dir.iterdir():
        os.utime(path, ns=(preserved, preserved))
    os.utime(plugin_dir, ns=(preserved, preserved))
    summary = packaged_metadata.source_stat_summary(plugin_dir)
    assert summary.names == package["source_files"]
    assert summary.total_bytes == package["source_bytes"]
    assert summary.newest_mtime_ns <= cached_mtime
    assert _cache_path(plugin_dir) != original_path

    def unexpected_source_hash(_path):
        pytest.fail("A replacement with a new package identity must miss the old cache")

    monkeypatch.setattr(
        packaged_metadata, "compute_source_sha256", unexpected_source_hash
    )
    result = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert result is not None
    assert not result.built_in_this_environment
    assert result.handlers["demo.go"]["name"] == "Old"
    assert result.source_sha256 == package["source_sha256"]


@pytest.mark.parametrize("cache_case", ["same_env", "missing", "valid", "invalid"])
def test_each_read_parses_shipped_metadata_once(tmp_path, monkeypatch, cache_case):
    plugin_dir = _write_plugin(
        tmp_path,
        build_env=None if cache_case == "same_env" else _foreign_env(python="3.9"),
    )
    if cache_case in {"valid", "invalid"}:
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir,
            before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **_SCAN_KWARGS,
        )
        if cache_case == "invalid":
            _cache_path(plugin_dir).write_bytes(b"not JSON")

    original = packaged_metadata._read_metadata_json
    reads = []

    def record(path, **kwargs):
        reads.append(path)
        return original(path, **kwargs)

    monkeypatch.setattr(packaged_metadata, "_read_metadata_json", record)
    result = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert result is not None
    assert reads.count(plugin_dir / _META) == 1
    assert len(reads) == {"same_env": 1, "valid": 2, "missing": 2, "invalid": 2}[cache_case]
    assert result.built_in_this_environment == (cache_case in {"same_env", "valid"})


@pytest.mark.parametrize("cache_case", ["same_env", "missing", "scoped", "legacy"])
def test_concurrent_directory_replacement_rejects_the_old_metadata_snapshot(
    tmp_path,
    monkeypatch,
    cache_case,
):
    environment = None if cache_case == "same_env" else _foreign_env(python="3.9")
    plugin_dir = _write_plugin(tmp_path, build_env=environment)
    if cache_case in {"scoped", "legacy"}:
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir,
            before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **_SCAN_KWARGS,
        )
        if cache_case == "legacy":
            current = _cache_path(plugin_dir)
            current.replace(current.parent.parent / current.name)
    replacement = _write_plugin(tmp_path / "stage", build_env=environment)
    package = _read_json(replacement / _META)
    package["handlers"]["demo.go"]["name"] = "Replacement"
    (replacement / _META).write_text(json.dumps(package), encoding="utf-8")
    backup = tmp_path / "previous"
    for path in (plugin_dir, replacement, backup):
        assert path.resolve().is_relative_to(tmp_path.resolve())

    original = packaged_metadata._validate_packaged_metadata
    replaced = []

    def replace_after_validation(meta_path, source_dir, raw, meta_stat):
        result = original(meta_path, source_dir, raw, meta_stat)
        assert result is not None
        if not replaced:
            plugin_dir.rename(backup)
            replacement.rename(plugin_dir)
            replaced.append(True)
        return result

    monkeypatch.setattr(
        packaged_metadata, "_validate_packaged_metadata", replace_after_validation
    )
    assert packaged_metadata.read_packaged_metadata(plugin_dir) is None
    assert replaced == [True]


def test_shipped_metadata_removed_during_cache_validation_rejects_snapshot(
    tmp_path,
    monkeypatch,
):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    original = packaged_metadata._validate_packaged_metadata

    def remove_after_validation(meta_path, source_dir, raw, meta_stat):
        result = original(meta_path, source_dir, raw, meta_stat)
        (plugin_dir / _META).unlink()
        return result

    monkeypatch.setattr(
        packaged_metadata, "_validate_packaged_metadata", remove_after_validation
    )
    assert packaged_metadata.read_packaged_metadata(plugin_dir) is None


@pytest.mark.parametrize("cache_case", ["same_env", "missing", "scoped", "legacy"])
def test_inplace_shipped_metadata_rewrite_rejects_the_old_snapshot(
    tmp_path,
    monkeypatch,
    cache_case,
):
    environment = None if cache_case == "same_env" else _foreign_env(python="3.9")
    plugin_dir = _write_plugin(tmp_path, build_env=environment)
    if cache_case in {"scoped", "legacy"}:
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir,
            before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **_SCAN_KWARGS,
        )
        if cache_case == "legacy":
            current = _cache_path(plugin_dir)
            current.replace(current.parent.parent / current.name)
    shipped = plugin_dir / _META
    before = shipped.stat()
    original = packaged_metadata._validate_packaged_metadata
    rewrites = []

    def rewrite_after_validation(meta_path, source_dir, raw, meta_stat):
        result = original(meta_path, source_dir, raw, meta_stat)
        if not rewrites:
            updated = _read_json(shipped)
            updated["handlers"]["demo.go"]["name"] = "New"
            encoded = json.dumps(updated).encode("utf-8")
            assert len(encoded) == before.st_size
            shipped.write_bytes(encoded)
            os.utime(
                shipped, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000)
            )
            rewrites.append(True)
        return result

    monkeypatch.setattr(
        packaged_metadata, "_validate_packaged_metadata", rewrite_after_validation
    )
    assert packaged_metadata.read_packaged_metadata(plugin_dir) is None
    after = shipped.stat()
    assert (after.st_dev, after.st_ino, after.st_size) == (
        before.st_dev,
        before.st_ino,
        before.st_size,
    )


@pytest.mark.parametrize("layout", ["scoped", "legacy"])
def test_inplace_host_cache_rewrite_falls_back_to_the_package(
    tmp_path, monkeypatch, layout
):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    cached = _cache_path(plugin_dir)
    if layout == "legacy":
        old = cached
        cached = old.parent.parent / old.name
        old.replace(cached)
    before = cached.stat()
    original = packaged_metadata._validate_packaged_metadata

    def rewrite_after_validation(meta_path, source_dir, raw, meta_stat):
        result = original(meta_path, source_dir, raw, meta_stat)
        if meta_path == cached:
            changed = _read_json(cached)
            changed["handlers"]["demo.go"]["name"] = "Changed"
            encoded = json.dumps(changed, ensure_ascii=False, indent=2).encode("utf-8")
            assert len(encoded) == before.st_size
            cached.write_bytes(encoded)
            os.utime(
                cached, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000)
            )
        return result

    monkeypatch.setattr(
        packaged_metadata, "_validate_packaged_metadata", rewrite_after_validation
    )
    result = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert not result.built_in_this_environment
    assert result.handlers["demo.go"]["name"] == "Old"


@pytest.mark.parametrize("cache_case", ["same_env", "scoped"])
def test_verified_timestamp_update_keeps_the_snapshot_and_avoids_rehashing(
    tmp_path,
    monkeypatch,
    cache_case,
):
    plugin_dir = _write_plugin(
        tmp_path,
        build_env=None if cache_case == "same_env" else _foreign_env(python="3.9"),
    )
    target = plugin_dir / _META
    if cache_case != "same_env":
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir,
            before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **_SCAN_KWARGS,
        )
        target = _cache_path(plugin_dir)
    older = target.stat().st_mtime_ns - 10_000_000_000
    os.utime(target, ns=(older, older))
    original = packaged_metadata.compute_source_sha256
    hashed = []

    def record(path):
        hashed.append(path)
        return original(path)

    monkeypatch.setattr(packaged_metadata, "compute_source_sha256", record)
    assert packaged_metadata.read_packaged_metadata(
        plugin_dir
    ).built_in_this_environment
    assert hashed == [plugin_dir]
    if cache_case == "same_env":
        # Shipped plugin.meta.json is NEVER utime'd in place.
        assert target.stat().st_mtime_ns == older
    else:
        # Host-side meta-cache file may be stamped to avoid rehashing.
        assert packaged_metadata.read_packaged_metadata(
            plugin_dir
        ).built_in_this_environment
        assert hashed == [plugin_dir]


# -- 1. Core behavior: write sidecars without changing distribution artifacts --


def test_an_env_mismatched_package_gets_a_sidecar_and_the_package_is_untouched(tmp_path) -> None:
    """Mutation: make write_local_packaged_metadata rewrite plugin.meta.json itself."""
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    shipped_before = (plugin_dir / _META).read_bytes()

    # Precondition: this is not the schema-refresh path.
    assert packaged_metadata.stale_packaged_schema_version(plugin_dir) is None
    assert packaged_metadata.packaged_metadata_env_mismatched(plugin_dir) is True
    assert packaged_metadata.packaged_metadata_needs_rebuild(plugin_dir) is True

    packaged = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert packaged is not None and packaged.built_in_this_environment is False, (
        "前提没成立：读取方应该拒绝这份异环境元数据（但只打标记，不报错）"
    )
    assert not (plugin_dir / _LOCAL).exists()

    before_scan = packaged_metadata.snapshot_source_tree(plugin_dir)
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir, before_scan=before_scan, **_SCAN_KWARGS
    ) is True

    # 1) Distribution artifact bytes remain unchanged.
    assert (plugin_dir / _META).read_bytes() == shipped_before, (
        "发行产物被改写了——sidecar 方案的全部意义就在于不动它"
    )
    # 2) Cache lives in host runtime storage and describes this environment.
    assert _cache_path(plugin_dir).exists()
    assert not (plugin_dir / _LOCAL).exists()
    assert not _cache_path(plugin_dir).is_relative_to(plugin_dir)
    local = _read_json(_cache_path(plugin_dir))
    assert local["build_env"] == packaged_metadata.build_environment()
    assert local["schema_version"] == _SCHEMA
    assert local["handlers"]["demo.go"]["name"] == "Scanned", "写进去的不是这次扫描的结果"
    assert local["handlers"]["demo.go"]["timeout"] == 7
    assert local["source_sha256"] == packaged_metadata.compute_source_sha256(plugin_dir)
    # 3) Readers now prefer the sidecar, taking the fast path next startup.
    after = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert after is not None
    assert after.built_in_this_environment is True, "sidecar 写好了读取方却仍拒绝它"
    assert after.handlers["demo.go"]["name"] == "Scanned"


def test_host_cache_does_not_change_the_installed_source_fingerprint(tmp_path) -> None:
    """Cache writes leave both the original metadata and source tree intact."""
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    sha_before = packaged_metadata.compute_source_sha256(plugin_dir)
    names_before = packaged_metadata.source_file_names(plugin_dir)[0]
    assert _META not in names_before, "前提没成立：包内那份本来就该被排除"

    packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    assert _cache_path(plugin_dir).exists(), "前提没成立：本机缓存没写出来"
    assert not (plugin_dir / _LOCAL).exists()

    assert _LOCAL not in packaged_metadata.source_file_names(plugin_dir)[0], (
        "sidecar 进了源文件清单 —— 它会让包内那份 plugin.meta.json 判定失配而失效"
    )
    assert packaged_metadata.compute_source_sha256(plugin_dir) == sha_before, (
        "写出 sidecar 改变了源树摘要 —— 同上，会自我失效"
    )
    assert packaged_metadata.source_stat_summary(plugin_dir).names == names_before

    # Packaged metadata remains valid, only its build_env differs; the sidecar overrides it.
    shipped = packaged_metadata._read_packaged_metadata_from(plugin_dir / _META, plugin_dir)
    assert shipped is not None, "包内那份被 sidecar 的存在弄失效了"
    assert shipped.built_in_this_environment is False


def test_an_unusable_sidecar_falls_back_to_the_package_file(tmp_path) -> None:
    """Invalid sidecars must silently fall back to packaged metadata, neither erroring nor returning None.

    Handcraft an invalid sidecar instead of modifying source to make it stale; the latter relies on mtime,
    quantized on Windows, allowing writes/timestamps within one tick through fast paths.
    _read_packaged_metadata_from itself documents inventories as deterministic and timestamps
    as vulnerable to local-pass/CI-fail behavior. Test fallback logic without gambling on timing.
    """
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    shipped = _read_json(plugin_dir / _META)

    # Sidecar with mismatched inventory simulates stale leftovers after plugin upgrades.
    #
    # Invalidate through file-inventory mismatch, not digest mismatch: inventory checks are deterministic
    # and precede mtime fast paths. Digests recompute only if newest_source_ns > meta.mtime;
    # newly written sidecars are newer than source and pass fast paths without checking arbitrary
    # digest contents (64 zeros in source_sha256 were accepted in practice). Test fallback
    # independently of timestamp-specific criteria.
    stale = dict(shipped)
    stale["build_env"] = packaged_metadata.build_environment()
    stale["source_files"] = list(shipped["source_files"]) + ["no_longer_here.py"]
    stale["handlers"] = {"demo.go": {"event_type": "plugin_entry", "id": "go", "name": "StaleSidecar"}}
    cache_path = _cache_path(plugin_dir)
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(stale), encoding="utf-8")

    got = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert got is not None, "sidecar 失效后返回了 None —— 应该回落到包内那份"
    assert got.built_in_this_environment is False, "回落到的不是包内那份（异环境）"
    assert got.handlers["demo.go"]["name"] == "Old", f"用到的还是坏 sidecar：{got.handlers}"


def test_a_sidecar_from_another_environment_is_not_used(tmp_path) -> None:
    """Mutation: remove local.built_in_this_environment from read_packaged_metadata.

    Sidecars matter because they describe this environment. Upgrading Python after installation makes
    the sidecar a foreign-environment answer like packaged metadata; reject it, rescan, and
    self-heal with a new sidecar. Without this check, stale sidecars become
    authoritative and expose entries the plugin would not register locally.
    """
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    )
    local_path = _cache_path(plugin_dir)
    assert packaged_metadata.read_packaged_metadata(plugin_dir).built_in_this_environment is True

    # Simulate Python changing after sidecar creation by marking its build_env foreign too.
    raw = _read_json(local_path)
    raw["build_env"] = _foreign_env(python="3.8")
    local_path.write_text(json.dumps(raw), encoding="utf-8")

    got = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert got is not None
    assert got.built_in_this_environment is False, "用了异环境的 sidecar —— 它和包内那份一样不可信"
    assert got.handlers["demo.go"]["name"] == "Old", "拿到的是 sidecar 的表，不是包内那份"
    # It again needs repair; next startup scans and rewrites the sidecar, self-healing.
    assert packaged_metadata.packaged_metadata_needs_rebuild(plugin_dir) is True


# -- 2. Stay within authority --


def test_a_matching_environment_never_writes_a_sidecar(tmp_path) -> None:
    """Locally built packages need no sidecar or redundant fingerprints every startup."""
    plugin_dir = _write_plugin(tmp_path)

    assert packaged_metadata.packaged_metadata_env_mismatched(plugin_dir) is False
    assert packaged_metadata.packaged_metadata_needs_rebuild(plugin_dir) is False
    assert not (plugin_dir / _LOCAL).exists()

    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    ) is False, "本机包被写了 sidecar"
    assert not (plugin_dir / _LOCAL).exists()


def test_a_plugin_without_packaged_metadata_never_grows_one(tmp_path) -> None:
    """Manually installed/development plugins lacking plugin.meta.json must not gain one merely by starting.

    This repeats test_a_scan_does_not_write_metadata_it_has_no_business_writing[no_file]'s
    invariant from the sidecar side.
    """
    plugin_dir = _write_plugin(tmp_path, with_meta=False)

    assert packaged_metadata.packaged_metadata_env_mismatched(plugin_dir) is False, (
        "缺文件被当成了 env 不匹配"
    )
    assert packaged_metadata.packaged_metadata_needs_rebuild(plugin_dir) is False
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    ) is False
    assert not (plugin_dir / _LOCAL).exists()
    assert not (plugin_dir / _META).exists()


def test_a_newer_schema_is_never_downgraded_into_a_sidecar(tmp_path) -> None:
    """Mutation: remove schema equality from packaged_metadata_env_mismatched.

    Packages newer than local N.E.K.O after downgrades may contain unreadable fields. Writing sidecars
    with local schema numbers gives them reader priority, downgrading metadata permanently
    because sidecars keep overriding newer packaged files.
    """
    newer = _SCHEMA + 1
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"), schema=newer)

    assert packaged_metadata.packaged_metadata_env_mismatched(plugin_dir) is False
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        **_SCAN_KWARGS,
    ) is False
    assert not (plugin_dir / _LOCAL).exists()
    assert _read_json(plugin_dir / _META)["schema_version"] == newer


def test_no_sidecar_without_a_fresh_scan(tmp_path, monkeypatch) -> None:
    """Mutation: write even when before_scan is None.

    Without scan results there is no local-import knowledge; output could only reuse the old
    foreign-environment table, exactly what the safety property forbids.

    Two independent gates enforce this: early return for before_scan=None and later
    after_scan != before_scan. Return values cannot distinguish them, so assert
    the first truly returns early, without any later whole-tree stat/hash work.
    """
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    touched: list[str] = []

    def _tripwire(name):
        def _wrapped(*args, **kwargs):
            touched.append(name)
            raise AssertionError(f"{name} 在 before_scan is None 时仍被执行——早退门失效")

        return _wrapped

    monkeypatch.setattr(packaged_metadata, "source_stat_summary", _tripwire("source_stat_summary"))
    monkeypatch.setattr(packaged_metadata, "snapshot_source_tree", _tripwire("snapshot_source_tree"))

    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir, before_scan=None, **_SCAN_KWARGS
    ) is False
    assert not (plugin_dir / _LOCAL).exists()
    assert touched == []


def test_python_minor_is_part_of_the_environment_identity() -> None:
    """Mutation: build_environment records only Python's major version.

    Its docstring explains plugins may register entries based on sys.version_info, while C-extension
    ABIs also differ across minor versions. Major-only matching treats Python 3.11 imports
    as authoritative for 3.13, exposing entries the plugin cannot
    register locally and making models call nonexistent entries. Sidecars fix permanent
    unrepairability, not strict validation.
    """
    env = packaged_metadata.build_environment()
    assert set(env) == {"os", "python", "arch"}, f"build_env 的维度变了：{sorted(env)}"
    assert env["python"] == f"{sys.version_info.major}.{sys.version_info.minor}", (
        f"python 不再是 major.minor 精度：{env['python']}"
    )
    for key in ("os", "python", "arch"):
        foreign = dict(env)
        foreign[key] = "definitely-not-this-machine"
        assert packaged_metadata._environment_matches(foreign) is False, f"{key} 不同却判成匹配"
    assert packaged_metadata._environment_matches(env) is True
    assert packaged_metadata._environment_matches(None) is False
    assert packaged_metadata._environment_matches("not-a-mapping") is False


# -- 3. Wiring --


def test_the_start_path_snapshots_the_tree_for_an_env_mismatched_package(tmp_path) -> None:
    """Mutation: revert _snapshot_package_tree_for_rebuild to schema-only criteria.

    Foreign-environment packages then lack before_scan, and both writers return False
    immediately for before_scan=None, silently disabling repair while tests stay green.
    """
    from plugin.server.application.plugins import lifecycle_service

    mismatched = _write_plugin(tmp_path / "a", name="demo", build_env=_foreign_env(python="3.9"))
    matching = _write_plugin(tmp_path / "b", name="demo")
    no_meta = _write_plugin(tmp_path / "c", name="demo", with_meta=False)

    assert lifecycle_service._snapshot_package_tree_for_rebuild(mismatched / "plugin.toml") is not None, (
        "env 不匹配的包没有拍指纹 → 扫描结果无处可写 → 永久走慢路径"
    )
    assert lifecycle_service._snapshot_package_tree_for_rebuild(matching / "plugin.toml") is None, (
        "本机包不该付这次全树哈希"
    )
    assert lifecycle_service._snapshot_package_tree_for_rebuild(no_meta / "plugin.toml") is None, (
        "没有 plugin.meta.json 的插件不该拍指纹（也不该长出一份来）"
    )

    source = inspect.getsource(lifecycle_service._snapshot_package_tree_for_rebuild)
    assert "packaged_metadata_needs_rebuild" in source
    assert "stale_packaged_schema_version" not in source, (
        "又只看 schema 过期了 —— env 不匹配那条路会静默失效"
    )


def test_the_dispatch_keeps_the_existing_schema_path_and_only_adds_the_sidecar(tmp_path) -> None:
    """Mutation: dispatch by environment before schema, or retain only one criterion.

    Stale schemas must still rewrite packaged files in place, preserving existing tested behavior.
    Only current-schema/foreign-environment cases write sidecars; when both conditions apply, choose
    schema refresh so this change alters no existing behavior.
    """
    from plugin.server.application.plugins import lifecycle_service

    source = inspect.getsource(lifecycle_service._refresh_scanned_packaged_metadata)
    schema_at = source.index("refresh_stale_packaged_metadata(")
    local_at = source.index("write_local_packaged_metadata(")
    gate_at = source.index("stale_packaged_schema_version(plugin_dir) is not None")
    assert gate_at < schema_at < local_at, (
        "分派顺序变了：schema 过期这条路必须仍然优先走就地改写，否则会改变既有行为"
    )

    # Stale schema -> write upgraded host cache; NEVER rewrite shipped plugin.meta.json in place.
    stale_dir = _write_plugin(tmp_path / "stale", name="demo", schema=_SCHEMA - 1)
    stale_before = (stale_dir / _META).read_bytes()
    scanned = _fake_scanned()
    _upgrade(stale_dir, scanned)
    assert (stale_dir / _META).read_bytes() == stale_before, "schema 过期改写了发行产物"
    assert _cache_path(stale_dir).exists(), "schema 过期没有写入宿主缓存"
    assert _read_json(_cache_path(stale_dir))["schema_version"] == _SCHEMA
    reloaded = packaged_metadata.read_packaged_metadata(stale_dir)
    assert reloaded is not None and reloaded.built_in_this_environment
    assert not (stale_dir / _LOCAL).exists(), "schema 路径不该在插件目录内写 sidecar"

    # Current schema plus foreign environment -> sidecar only.
    env_dir = _write_plugin(tmp_path / "env", name="demo", build_env=_foreign_env(python="3.9"))
    shipped_before = (env_dir / _META).read_bytes()
    _upgrade(env_dir, scanned)
    assert (env_dir / _META).read_bytes() == shipped_before, "env 路径改写了发行产物"
    assert _cache_path(env_dir).exists(), "env 路径没有写宿主缓存"
    assert not (env_dir / _LOCAL).exists()


def _upgrade(plugin_dir: Path, scanned) -> None:
    """Exercise real dispatch with the unchanged manifest as effective configuration.

    Passing the manifest satisfies _refresh_scanned_packaged_metadata's two prerequisites:
    matching manifest/runtime IDs and effective entries matching manifest entries by digest.
    This tests write destinations, not those guards, already covered by
    test_plugins_lifecycle_service.
    """
    import tomllib

    from plugin.server.application.plugins import lifecycle_service

    config_path = plugin_dir / "plugin.toml"
    manifest = tomllib.loads(config_path.read_text(encoding="utf-8"))
    pdata = manifest.get("plugin") if isinstance(manifest.get("plugin"), dict) else {}
    lifecycle_service._refresh_scanned_packaged_metadata(
        config_path,
        "demo",
        scanned,
        before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
        conf=manifest,
        pdata=pdata,
    )


def _fake_scanned():
    from plugin.server.application.plugins.metadata_scanner import IsolatedPluginMetadata

    return IsolatedPluginMetadata(
        entries_preview=_SCAN_KWARGS["entries"],
        handlers=_SCAN_KWARGS["handlers"],
        entry_methods=_SCAN_KWARGS["entry_methods"],
    )


def test_existing_root_local_json_is_preserved_and_remains_source_data(tmp_path):
    from plugin.server.application.plugins.metadata_scanner import scan_plugin_metadata_isolated

    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    business_file = plugin_dir / _LOCAL
    business_file.write_text('{"business_data":"Original entry"}', encoding="utf-8")
    (plugin_dir / "__init__.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "from plugin.sdk.plugin.decorators import plugin_entry\n"
        "LABEL = json.loads((Path(__file__).parent / 'plugin.meta.local.json').read_text())['business_data']\n"
        "class Plugin:\n"
        "    @plugin_entry(id='go', name=LABEL)\n"
        "    def go(self): return LABEL\n", encoding="utf-8",
    )
    # Model an existing package produced before the host cache was introduced.
    payload = _read_json(plugin_dir / _META)
    payload["source_sha256"] = packaged_metadata.compute_source_sha256(plugin_dir)
    summary = packaged_metadata.source_stat_summary(plugin_dir)
    payload["source_files"] = summary.names
    payload["source_bytes"] = summary.total_bytes
    (plugin_dir / _META).write_text(json.dumps(payload), encoding="utf-8")
    saved_business = business_file.read_bytes()
    saved_sources = packaged_metadata.snapshot_source_tree(plugin_dir)
    from plugin.server.application.plugins.installation_transactions.manual_takeover import _replaceable_content_sha256
    saved_content = _replaceable_content_sha256(plugin_dir)
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    scan_kwargs = dict(
        plugin_id="demo", module_path="plugins.demo", class_name="Plugin",
        config_path=plugin_dir / "plugin.toml", conf={}, pdata={}, source_only=True,
    )
    scanned = scan_plugin_metadata_isolated(**scan_kwargs)
    assert packaged_metadata.write_local_packaged_metadata(
        plugin_dir, before_scan=before, entries=scanned.entries_preview,
        handlers=scanned.handlers, entry_methods=scanned.entry_methods, conf={}, pdata={},
    )
    assert business_file.read_bytes() == saved_business
    assert packaged_metadata.snapshot_source_tree(plugin_dir) == saved_sources
    assert _replaceable_content_sha256(plugin_dir) == saved_content
    assert _LOCAL in packaged_metadata.source_file_names(plugin_dir)[0]
    assert scan_plugin_metadata_isolated(**scan_kwargs).handlers["demo.go"]["name"] == "Original entry"
    assert packaged_metadata.read_packaged_metadata(plugin_dir).built_in_this_environment


def test_unwritable_cache_skips_hashing_and_recovers_after_write_access_returns(tmp_path, monkeypatch):
    from plugin.server.application.plugins import lifecycle_service

    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    real_mkstemp = packaged_metadata.tempfile.mkstemp
    real_hash = packaged_metadata.compute_source_sha256
    hashes = []

    def count_hash(path):
        hashes.append(path)
        return real_hash(path)

    def unavailable_cache(*args, **kwargs):
        raise PermissionError("runtime cache is read-only")

    monkeypatch.setattr(packaged_metadata, "compute_source_sha256", count_hash)
    monkeypatch.setattr(packaged_metadata.tempfile, "mkstemp", unavailable_cache)
    for _ in range(2):
        assert lifecycle_service._snapshot_package_tree_for_rebuild(plugin_dir / "plugin.toml") is None
    assert hashes == []
    monkeypatch.setattr(packaged_metadata.tempfile, "mkstemp", real_mkstemp)
    before = lifecycle_service._snapshot_package_tree_for_rebuild(plugin_dir / "plugin.toml")
    assert before is not None
    assert packaged_metadata.write_local_packaged_metadata(plugin_dir, before_scan=before, **_SCAN_KWARGS)


def test_read_only_installed_code_uses_writable_runtime_cache(tmp_path, monkeypatch):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    real_mkstemp = packaged_metadata.tempfile.mkstemp
    attempts = []

    def reject_installed_writes(*args, **kwargs):
        destination = Path(kwargs["dir"])
        attempts.append(destination)
        if destination.is_relative_to(plugin_dir):
            raise PermissionError("installed code is read-only")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(packaged_metadata.tempfile, "mkstemp", reject_installed_writes)
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    assert before is not None
    assert packaged_metadata.write_local_packaged_metadata(plugin_dir, before_scan=before, **_SCAN_KWARGS)
    assert attempts and all(not path.is_relative_to(plugin_dir) for path in attempts)
    assert packaged_metadata.read_packaged_metadata(plugin_dir).built_in_this_environment
    assert not (plugin_dir / _LOCAL).exists()


@pytest.mark.parametrize("refusal", ["untrustworthy", "empty", "unicode"])
def test_uncacheable_tree_is_rejected_before_hashing(tmp_path, monkeypatch, refusal):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    if refusal == "untrustworthy":
        monkeypatch.setattr(packaged_metadata, "source_stat_summary", lambda _: packaged_metadata.SourceStatSummary(untrustworthy=True))
    elif refusal == "empty":
        monkeypatch.setattr(packaged_metadata, "empty_source_directories", lambda _: ["empty"])
    else:
        monkeypatch.setattr(packaged_metadata, "unicode_renamed_source_files", lambda _: ["renamed"])
    monkeypatch.setattr(packaged_metadata, "compute_source_sha256", lambda _: pytest.fail("Rejected tree must not be hashed"))
    assert packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir) is None


def test_final_write_failure_does_not_repeat_hashes_and_new_cache_root_recovers(tmp_path, monkeypatch):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    real_hash = packaged_metadata.compute_source_sha256
    real_write = packaged_metadata.atomic_write_bytes
    hashes = []

    def count_hash(path):
        hashes.append(path)
        return real_hash(path)

    def fail_write(*args, **kwargs):
        raise PermissionError("cache target cannot be replaced")

    monkeypatch.setattr(packaged_metadata, "compute_source_sha256", count_hash)
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    monkeypatch.setattr(packaged_metadata, "atomic_write_bytes", fail_write)
    assert not packaged_metadata.write_local_packaged_metadata(plugin_dir, before_scan=before, **_SCAN_KWARGS)
    assert len(hashes) == 2
    assert packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir) is None
    assert len(hashes) == 2
    monkeypatch.setattr(packaged_metadata, "atomic_write_bytes", real_write)
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "other_runtime"))
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    assert before is not None
    assert packaged_metadata.write_local_packaged_metadata(plugin_dir, before_scan=before, **_SCAN_KWARGS)


def _fail_in_place_write(target, *_args, **_kwargs):
    # Like a replace refused on Windows: the temporary file beside the target
    # is created and removed, which moves the plugin root mtime once more.
    leftover = target.parent / ".plugin.meta.json.tmp"
    leftover.write_bytes(b"{}")
    leftover.unlink()
    raise PermissionError("plugin.meta.json is locked")


def test_stale_schema_write_failure_backs_off_despite_root_writes(tmp_path, monkeypatch):
    # The in-place target lives in the plugin root, so the probe and the failed
    # write change the root directory mtime that the source summary counts.
    plugin_dir = _write_plugin(tmp_path, schema=_SCHEMA - 1)
    real_hash = packaged_metadata.compute_source_sha256
    hashes = []

    def count_hash(path):
        hashes.append(path)
        return real_hash(path)

    monkeypatch.setattr(packaged_metadata, "compute_source_sha256", count_hash)
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    assert before is not None
    monkeypatch.setattr(packaged_metadata, "atomic_write_bytes", _fail_in_place_write)
    assert not packaged_metadata.refresh_stale_packaged_metadata(
        plugin_dir, before_scan=before, **_SCAN_KWARGS
    )
    assert len(hashes) == 2
    assert packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir) is None
    assert len(hashes) == 2
    # A real source change still ends the backoff.
    (plugin_dir / "main.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir) is not None


def test_source_change_during_failed_write_is_not_backed_off(tmp_path, monkeypatch):
    plugin_dir = _write_plugin(tmp_path, schema=_SCHEMA - 1)
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    assert before is not None

    def edit_then_fail(target, *args, **kwargs):
        (plugin_dir / "main.py").write_text("VALUE = 22\n", encoding="utf-8")
        _fail_in_place_write(target, *args, **kwargs)

    monkeypatch.setattr(packaged_metadata, "atomic_write_bytes", edit_then_fail)
    assert not packaged_metadata.refresh_stale_packaged_metadata(
        plugin_dir, before_scan=before, **_SCAN_KWARGS
    )
    # The failure belongs to the tree that was hashed, not to the edited one.
    assert packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir) is not None


def test_cache_identity_changes_with_installation_environment_and_package(tmp_path, monkeypatch):
    first = _write_plugin(tmp_path / "a", build_env=_foreign_env(python="3.9"))
    second = _write_plugin(tmp_path / "b", build_env=_foreign_env(python="3.9"))
    original = _cache_path(first)
    assert _cache_path(second) != original
    real_environment = packaged_metadata.build_environment
    monkeypatch.setattr(packaged_metadata, "build_environment", lambda: {**real_environment(), "python": "other"})
    assert _cache_path(first) != original
    monkeypatch.setattr(packaged_metadata, "build_environment", real_environment)
    payload = _read_json(first / _META)
    payload["handlers"]["demo.go"]["name"] = "New package"
    (first / _META).write_text(json.dumps(payload), encoding="utf-8")
    assert _cache_path(first) != original


def test_long_runtime_cache_path_can_be_written(tmp_path, monkeypatch):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / ("runtime_" + "r" * 100)))
    before = packaged_metadata.snapshot_packaged_metadata_rebuild_tree(plugin_dir)
    assert before is not None
    assert packaged_metadata.write_local_packaged_metadata(plugin_dir, before_scan=before, **_SCAN_KWARGS)
    assert packaged_metadata.read_packaged_metadata(plugin_dir).built_in_this_environment


def test_the_two_write_paths_share_one_set_of_refusals() -> None:
    """Mutation: copy the shared implementation into write_local_packaged_metadata, then change only one copy.

    Readers validate both files identically; writing unreadable data accomplishes nothing.
    Share rejection criteria through one function rather than duplicated logic.
    """
    shared = inspect.getsource(packaged_metadata._write_scanned_packaged_metadata)
    for guard in ("untrustworthy", "empty_source_directories", "unicode_renamed_source_files",
                  "after_scan != before_scan", "MAX_PACKAGED_METADATA_BYTES"):
        assert guard in shared, f"共用体里少了 {guard}"

    for fn in (packaged_metadata.refresh_stale_packaged_metadata,
               packaged_metadata.write_local_packaged_metadata):
        src = inspect.getsource(fn)
        assert "_write_scanned_packaged_metadata(" in src, (
            f"{fn.__name__} 没有走共用体——两条写路径的拒绝理由会各自漂移"
        )
        tree = ast.parse(src)
        called = {
            n.func.id for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        for duplicated in ("source_stat_summary", "snapshot_source_tree", "atomic_write_bytes"):
            assert duplicated not in called, (
                f"{fn.__name__} 自己又做了一遍 {duplicated}——应该只在共用体里做一次"
            )


@pytest.mark.parametrize("invalid", ["oversized", "deep_json", "invalid_utf8", "directory"])
def test_every_metadata_read_path_rejects_unsafe_input(tmp_path, monkeypatch, invalid):
    meta_path = tmp_path / _META
    if invalid == "directory":
        meta_path.mkdir()
    elif invalid == "oversized":
        meta_path.write_bytes(b" " * (packaged_metadata.MAX_PACKAGED_METADATA_BYTES + 1))
    elif invalid == "deep_json":
        meta_path.write_bytes(b'{"schema_version":4,"nested":' + b"[" * 1500 + b"0" + b"]" * 1500 + b"}")
    else:
        meta_path.write_bytes(b"\xff")
    if invalid in {"directory", "oversized"}:
        original_open = Path.open

        def unexpected_open(path, *args, **kwargs):
            if path == meta_path:
                pytest.fail("Rejected metadata must not be opened")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", unexpected_open)
    assert packaged_metadata.read_packaged_metadata(tmp_path) is None
    assert packaged_metadata.stale_packaged_schema_version(tmp_path) is None
    assert packaged_metadata.packaged_metadata_env_mismatched(tmp_path) is False
    assert packaged_metadata.packaged_metadata_needs_rebuild(tmp_path) is False


def test_metadata_size_is_checked_after_open_as_well(tmp_path, monkeypatch):
    meta_path = tmp_path / _META
    meta_path.write_text('{"schema_version":4}', encoding="utf-8")
    original_open = packaged_metadata.os.open

    def grow_before_open(path, flags, *args, **kwargs):
        meta_path.write_bytes(b" " * (packaged_metadata.MAX_PACKAGED_METADATA_BYTES + 1))
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(packaged_metadata.os, "open", grow_before_open)
    assert packaged_metadata._read_metadata_json(meta_path) is None


def test_metadata_read_is_bounded_even_if_stat_reports_a_smaller_file(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import stat

    meta_path = tmp_path / _META
    meta_path.write_bytes(b" " * (packaged_metadata.MAX_PACKAGED_METADATA_BYTES + 100))
    original_stat = Path.stat
    original_fdopen = packaged_metadata.os.fdopen
    small_stat = SimpleNamespace(st_mode=stat.S_IFREG, st_size=1)
    monkeypatch.setattr(Path, "stat", lambda path, **kw: small_stat if path == meta_path else original_stat(path, **kw))
    monkeypatch.setattr(packaged_metadata.os, "fstat", lambda _fd: small_stat)
    read_limits = []

    class BoundedFile:
        def __init__(self, fd, mode):
            self.handle = original_fdopen(fd, mode)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def fileno(self):
            return self.handle.fileno()

        def read(self, limit):
            read_limits.append(limit)
            assert limit == packaged_metadata.MAX_PACKAGED_METADATA_BYTES + 1
            return self.handle.read(limit)

    monkeypatch.setattr(packaged_metadata.os, "fdopen", BoundedFile)
    assert packaged_metadata._read_metadata_json(meta_path) is None
    assert read_limits == [packaged_metadata.MAX_PACKAGED_METADATA_BYTES + 1]


@pytest.mark.parametrize("ineligible", ["runtime_id", "entries_override"])
@pytest.mark.parametrize("propagate", [False, True])
def test_ineligible_rebuilds_do_not_hash_the_source_tree(tmp_path, monkeypatch, ineligible, propagate):
    import tomllib
    from plugin.server.application.plugins import lifecycle_service

    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    manifest = tomllib.loads((plugin_dir / "plugin.toml").read_text(encoding="utf-8"))
    conf = dict(manifest)
    if ineligible == "entries_override":
        conf["entries"] = [{"id": "profile-only"}]

    def unexpected_snapshot(*_args):
        pytest.fail("An ineligible rebuild must not hash the source tree")

    monkeypatch.setattr(lifecycle_service, "snapshot_packaged_metadata_rebuild_tree", unexpected_snapshot)
    import io
    import logging

    target = lifecycle_service.logger._resolve_logger()
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    previous_level = target.level
    monkeypatch.setattr(target, "propagate", propagate)
    target.setLevel(logging.INFO)
    target.addHandler(handler)
    try:
        assert lifecycle_service._snapshot_package_tree_for_rebuild(
            plugin_dir / "plugin.toml",
            plugin_id="renamed" if ineligible == "runtime_id" else "demo",
            conf=conf,
            pdata=manifest["plugin"],
        ) is None
        reason = "runtime id differs" if ineligible == "runtime_id" else "overrides entries"
        assert reason in output.getvalue()
        assert "will be rescanned" not in output.getvalue()
    finally:
        target.removeHandler(handler)
        target.setLevel(previous_level)



@pytest.mark.parametrize("probe_succeeds", [False, True])
def test_direct_probe_preserves_local_metadata_named_business_data(tmp_path, monkeypatch, probe_succeeds):
    from plugin.neko_plugin_cli.core import metadata_probe

    plugin_dir = _write_plugin(tmp_path)
    local = plugin_dir / _LOCAL
    local.write_bytes((plugin_dir / _META).read_bytes())
    saved_data = local.read_bytes()
    payload = _read_json(plugin_dir / _META)

    def probe(*_args, **_kwargs):
        if not probe_succeeds:
            raise metadata_probe.MetadataProbeError("optional dependency missing")
        return payload

    monkeypatch.setattr(metadata_probe, "derive_plugin_metadata", probe)
    written = metadata_probe.write_packaged_metadata(source_dir=tmp_path, target_dir=plugin_dir)
    assert local.read_bytes() == saved_data
    assert (written is not None) == probe_succeeds
    assert (plugin_dir / _META).exists() == probe_succeeds


@pytest.mark.parametrize("layout", ["same_env", "scoped"])
def test_concurrent_verification_accepts_timestamp_only_changes(tmp_path, monkeypatch, layout):
    import threading

    plugin_dir = _write_plugin(
        tmp_path, build_env=None if layout == "same_env" else _foreign_env(python="3.9")
    )
    target = plugin_dir / _META
    if layout != "same_env":
        assert packaged_metadata.write_local_packaged_metadata(
            plugin_dir, before_scan=packaged_metadata.snapshot_source_tree(plugin_dir),
            **_SCAN_KWARGS,
        )
        target = _cache_path(plugin_dir)
        if layout == "legacy":
            target = target.replace(target.parent.parent / target.name)
    older = target.stat().st_mtime_ns - 10_000_000_000
    os.utime(target, ns=(older, older))
    barrier = threading.Barrier(2)
    stamped = threading.Event()
    original = packaged_metadata._validate_packaged_metadata
    results = {}
    errors = []

    def synchronized(*args):
        result = original(*args)
        barrier.wait(timeout=5)
        if threading.current_thread().name == "reader_b":
            assert stamped.wait(5)
        return result

    def read():
        try:
            results[threading.current_thread().name] = packaged_metadata.read_packaged_metadata(plugin_dir)
        except BaseException as exc:
            errors.append(exc)
        finally:
            if threading.current_thread().name == "reader_a":
                stamped.set()

    monkeypatch.setattr(packaged_metadata, "_validate_packaged_metadata", synchronized)
    threads = [threading.Thread(target=read, name=name) for name in ("reader_a", "reader_b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert all(results[name].built_in_this_environment for name in ("reader_a", "reader_b"))


def test_inaccessible_legacy_cache_falls_back_to_shipped_metadata(tmp_path, monkeypatch):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    target = _cache_path(plugin_dir)
    legacy = target.parent.parent / target.name
    original = Path.stat

    def inaccessible(path, *args, **kwargs):
        if path == legacy:
            raise PermissionError("cache access denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", inaccessible)
    result = packaged_metadata.read_packaged_metadata(plugin_dir)
    assert result.handlers["demo.go"]["name"] == "Old"
    assert not result.built_in_this_environment


@pytest.mark.parametrize("name", [".metadata_probe_abcdefgh", ".metadata_probe_abcdefgh.ready"])
def test_crashed_metadata_probe_does_not_invalidate_or_enter_package(tmp_path, name):
    from plugin.neko_plugin_cli.core.build_rules import BuildRuleSet, should_skip_path

    plugin_dir = _write_plugin(tmp_path)
    digest = packaged_metadata.compute_source_sha256(plugin_dir)
    (plugin_dir / name).write_bytes(b"probe")
    assert packaged_metadata.compute_source_sha256(plugin_dir) == digest
    assert packaged_metadata.read_packaged_metadata(plugin_dir) is not None
    assert should_skip_path(Path(name), is_dir=False, rules=BuildRuleSet())
    assert not should_skip_path(Path("data") / name, is_dir=False, rules=BuildRuleSet())
    assert not should_skip_path(Path(".metadata_probe_notes"), is_dir=False, rules=BuildRuleSet())



def test_local_cache_write_parses_shipped_metadata_once(tmp_path, monkeypatch):
    plugin_dir = _write_plugin(tmp_path, build_env=_foreign_env(python="3.9"))
    before = packaged_metadata.snapshot_source_tree(plugin_dir)
    original = packaged_metadata._read_metadata_json
    reads = []

    def record(path, **kwargs):
        reads.append(path)
        return original(path, **kwargs)

    monkeypatch.setattr(packaged_metadata, "_read_metadata_json", record)
    assert packaged_metadata.write_local_packaged_metadata(plugin_dir, before_scan=before, **_SCAN_KWARGS)
    assert reads == [plugin_dir / _META]


def test_probe_check_does_not_run_for_vendor_or_regular_source(tmp_path, monkeypatch):
    from plugin.core import packaged_metadata as core

    plugin_dir = _write_plugin(tmp_path)
    vendor = plugin_dir / "vendor"
    vendor.mkdir()
    (vendor / ".metadata_probe_abcdefgh").write_bytes(b"vendor business data")
    (plugin_dir / ".metadata_probe_abcdefgh").write_bytes(b"generated")
    original = core.is_metadata_probe_path
    probes = []

    def record(path):
        probes.append(path)
        return original(path)

    monkeypatch.setattr(core, "is_metadata_probe_path", record)
    names, _ = core.source_file_names(plugin_dir)
    assert "vendor/.metadata_probe_abcdefgh" in names
    assert ".metadata_probe_abcdefgh" not in names
    assert probes == [Path(".metadata_probe_abcdefgh")]
