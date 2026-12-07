# -*- coding: utf-8 -*-
"""Unit tests for find_music_synth resolution via plugin_host_state.json and legacy fallback."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from services.theater.stage_media import service as stage_service
from utils import plugin_host_state


def _setup_compute_env(base: Path) -> tuple[Path, Path]:
    compute = base / 'compute'
    (compute / 'acestep').mkdir(parents=True, exist_ok=True)
    rel = ('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')
    py = compute / 'envs' / 'ddsp' / rel[0] / rel[1]
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text('', encoding='utf-8')
    return compute, py


def _setup_plugin_dir(plugin_dir: Path, compute_root: Path, *, python_path: Path | None = None) -> None:
    (plugin_dir / 'workers').mkdir(parents=True, exist_ok=True)
    (plugin_dir / 'workers' / 'ace_worker.py').write_text('# worker\n', encoding='utf-8')
    (plugin_dir / 'data').mkdir(parents=True, exist_ok=True)
    cfg = {'compute_root': compute_root.as_posix()}
    if python_path is not None:
        cfg['synth_python'] = python_path.as_posix()
    (plugin_dir / 'data' / 'config.json').write_text(json.dumps(cfg), encoding='utf-8')


def _write_host_state(
    root: Path,
    installs: dict,
    *,
    pending_gc: list | None = None,
    schema_version: object = 1,
) -> None:
    doc = {
        'schema_version': schema_version,
        'state_rev': 1,
        'exec_root_scope': 'default',
        'permission_switch': {'checks_disabled': False, 'updated_at': None},
        'installs': installs,
        'plugins': {},
        'vendor_refs': {},
        'pending_gc': pending_gc or [],
        'legacy_layout_migrated_ids': [],
    }
    (root / 'plugin_host_state.json').write_text(json.dumps(doc), encoding='utf-8')


@pytest.mark.unit
def test_find_music_synth_resolves_active_generation_from_host_state(tmp_path):
    compute, py = _setup_compute_env(tmp_path)
    gen_rel = '.g/a1b2c3d4/music_synth'
    gen_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / '.g' / 'a1b2c3d4' / 'music_synth'
    _setup_plugin_dir(gen_dir, compute)
    _write_host_state(
        tmp_path,
        {
            f'user:{gen_rel}': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': gen_rel,
                'channel': 'market',
                'updated_at': '2026-01-02T00:00:00Z',
            }
        },
    )

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(gen_dir)
    assert result['worker'] == str(gen_dir / 'workers' / 'ace_worker.py')
    assert result['python'] == str(py)
    assert result['root'] == (compute / 'acestep').as_posix()


@pytest.mark.unit
def test_find_music_synth_prefers_newest_active_generation_over_older_and_flat(tmp_path):
    compute_old, _ = _setup_compute_env(tmp_path / 'old_env')
    compute_new, py_new = _setup_compute_env(tmp_path / 'new_env')

    exec_root = tmp_path / '.neko-plugin-installations' / 'plugins'
    flat_dir = exec_root / 'music_synth'
    old_gen_dir = exec_root / '.g' / '11111111' / 'music_synth'
    new_gen_dir = exec_root / '.g' / '22222222' / 'music_synth'
    _setup_plugin_dir(flat_dir, compute_old)
    _setup_plugin_dir(old_gen_dir, compute_old)
    _setup_plugin_dir(new_gen_dir, compute_new)

    _write_host_state(
        tmp_path,
        {
            'user:.g/11111111/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/11111111/music_synth',
                'channel': 'market',
                'updated_at': '2026-01-01T00:00:00Z',
            },
            'user:.g/22222222/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/22222222/music_synth',
                'channel': 'market',
                'updated_at': '2026-01-03T00:00:00Z',
            },
        },
    )

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(new_gen_dir)
    assert result['python'] == str(py_new)


@pytest.mark.unit
def test_find_music_synth_ignores_removed_pending_gc_and_non_user_records(tmp_path):
    compute, py = _setup_compute_env(tmp_path)
    exec_root = tmp_path / '.neko-plugin-installations' / 'plugins'
    removed_dir = exec_root / '.g' / 'aaaaaaaa' / 'music_synth'
    gc_dir = exec_root / '.g' / 'bbbbbbbb' / 'music_synth'
    active_dir = exec_root / '.g' / 'cccccccc' / 'music_synth'
    _setup_plugin_dir(removed_dir, compute)
    _setup_plugin_dir(gc_dir, compute)
    _setup_plugin_dir(active_dir, compute)

    _write_host_state(
        tmp_path,
        {
            'user:.g/aaaaaaaa/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/aaaaaaaa/music_synth',
                'channel': 'market',
                'removed': True,
                'updated_at': '2026-01-05T00:00:00Z',
            },
            'user:.g/bbbbbbbb/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/bbbbbbbb/music_synth',
                'channel': 'market',
                'updated_at': '2026-01-04T00:00:00Z',
            },
            'builtin:music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'builtin',
                'rel_code_path': 'music_synth',
                'channel': 'builtin',
                'updated_at': '2026-01-06T00:00:00Z',
            },
            'user:.g/cccccccc/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/cccccccc/music_synth',
                'channel': 'market',
                'updated_at': '2026-01-01T00:00:00Z',
            },
        },
        pending_gc=[
            {
                'kind': 'release',
                'rel_path': '.g/bbbbbbbb/music_synth',
                'enqueued_at': '2026-01-04T00:00:00Z',
            }
        ],
    )

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(active_dir)
    assert result['python'] == str(py)


@pytest.mark.unit
@pytest.mark.parametrize(
    'unsafe_rel_path',
    [
        '.v/vendor_key',
        '.v/vendor_key/music_synth',
        '.g/nothex00/music_synth',
        '.g/a1b2c3d4/.hidden',
        'nested/extra/music_synth',
    ],
)
def test_find_music_synth_rejects_unsafe_rel_code_paths_and_falls_back_to_flat(tmp_path, unsafe_rel_path):
    compute, py = _setup_compute_env(tmp_path)
    exec_root = tmp_path / '.neko-plugin-installations' / 'plugins'
    # Create a matching directory under .v/ as a decoy to ensure it is never loaded.
    _setup_plugin_dir(exec_root / '.v' / 'vendor_key', compute)
    _setup_plugin_dir(exec_root / '.v' / 'vendor_key' / 'music_synth', compute)
    flat_dir = exec_root / 'music_synth'
    _setup_plugin_dir(flat_dir, compute)

    _write_host_state(
        tmp_path,
        {
            f'user:{unsafe_rel_path}': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': unsafe_rel_path,
                'channel': 'market',
                'updated_at': '2026-01-02T00:00:00Z',
            }
        },
    )

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(flat_dir)
    assert result['python'] == str(py)


@pytest.mark.unit
@pytest.mark.parametrize(
    'invalid_rel_path',
    [
        '../outside/music_synth',
        '/abs/music_synth',
        'C:/abs/music_synth',
    ],
)
def test_find_music_synth_fails_closed_when_host_state_has_traversal_or_absolute_paths(
    tmp_path, invalid_rel_path
):
    compute, _ = _setup_compute_env(tmp_path)
    flat_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(flat_dir, compute)

    _write_host_state(
        tmp_path,
        {
            f'user:{invalid_rel_path}': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': invalid_rel_path,
                'channel': 'market',
                'updated_at': '2026-01-02T00:00:00Z',
            }
        },
    )

    assert stage_service.find_music_synth(str(tmp_path)) == {}


@pytest.mark.unit
def test_find_music_synth_falls_back_to_flat_when_host_state_missing(tmp_path):
    compute, py = _setup_compute_env(tmp_path)
    flat_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(flat_dir, compute)

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(flat_dir)
    assert result['python'] == str(py)


@pytest.mark.unit
@pytest.mark.parametrize(
    'bad_content',
    [
        '{corrupt json',
        '[]',
        json.dumps({'schema_version': 2, 'installs': {}}),
        json.dumps({'schema_version': True, 'installs': {}}),
    ],
)
def test_find_music_synth_fails_closed_when_host_state_corrupt_or_unsupported(tmp_path, bad_content):
    compute, _ = _setup_compute_env(tmp_path)
    flat_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(flat_dir, compute)
    (tmp_path / 'plugin_host_state.json').write_text(bad_content, encoding='utf-8')

    assert stage_service.find_music_synth(str(tmp_path)) == {}


@pytest.mark.unit
def test_find_music_synth_uses_user_data_config_override_for_generation_install(tmp_path):
    compute_gen, _ = _setup_compute_env(tmp_path / 'gen_env')
    compute_override, py_override = _setup_compute_env(tmp_path / 'override_env')
    gen_rel = '.g/deadbeef/music_synth'
    gen_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / '.g' / 'deadbeef' / 'music_synth'
    _setup_plugin_dir(gen_dir, compute_gen)
    _write_host_state(
        tmp_path,
        {
            f'user:{gen_rel}': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': gen_rel,
                'channel': 'market',
            }
        },
    )
    override_cfg = tmp_path / 'plugins' / 'music_synth' / 'data' / 'config.json'
    override_cfg.parent.mkdir(parents=True, exist_ok=True)
    override_cfg.write_text(json.dumps({'compute_root': compute_override.as_posix()}), encoding='utf-8')

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(gen_dir)
    assert result['python'] == str(py_override)


@pytest.mark.unit
def test_find_music_synth_skips_pending_gc_legacy_flat_when_no_other_install(tmp_path):
    compute, _ = _setup_compute_env(tmp_path)
    flat_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(flat_dir, compute)
    _write_host_state(
        tmp_path,
        {},
        pending_gc=[
            {
                'kind': 'code',
                'rel_path': 'music_synth',
                'enqueued_at': '2026-01-01T00:00:00Z',
            }
        ],
    )

    assert stage_service.find_music_synth(str(tmp_path)) == {}


@pytest.mark.unit
def test_find_music_synth_ignores_symlinked_generation_dir(tmp_path):
    compute, _ = _setup_compute_env(tmp_path)
    outside = tmp_path / 'outside_music_synth'
    _setup_plugin_dir(outside, compute)
    gen_parent = tmp_path / '.neko-plugin-installations' / 'plugins' / '.g' / 'cafe1234'
    gen_parent.mkdir(parents=True, exist_ok=True)
    link_dir = gen_parent / 'music_synth'
    try:
        link_dir.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('Symlink creation requires elevated privileges on this host')

    _write_host_state(
        tmp_path,
        {
            'user:.g/cafe1234/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/cafe1234/music_synth',
                'channel': 'market',
            }
        },
    )

    assert stage_service.find_music_synth(str(tmp_path)) == {}


@pytest.mark.unit
def test_is_symlink_or_reparse_point_allows_onedrive_cloud_and_blocks_links(
    tmp_path, monkeypatch
):
    import stat as stat_mod
    from types import SimpleNamespace

    sample = tmp_path / 'cloud_file.py'
    sample.write_text('# cloud\n', encoding='utf-8')

    monkeypatch.setattr(os.path, 'islink', lambda _p: False)
    if hasattr(os.path, 'isjunction'):
        monkeypatch.setattr(os.path, 'isjunction', lambda _p: False)
    monkeypatch.setattr(stat_mod, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400, raising=False)
    monkeypatch.setattr(stat_mod, 'IO_REPARSE_TAG_SYMLINK', 0xA000000C, raising=False)
    monkeypatch.setattr(stat_mod, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003, raising=False)

    fake_cloud_stat = lambda _self_or_p: SimpleNamespace(
        st_mode=0o100644, st_file_attributes=0x0400, st_reparse_tag=0x9000001A
    )
    monkeypatch.setattr(os, 'lstat', fake_cloud_stat)
    monkeypatch.setattr(Path, 'lstat', fake_cloud_stat)
    assert plugin_host_state.is_symlink_or_reparse_point(sample) is False

    for bad_tag in (0xA000000C, 0xA0000003, 0xA000001D):
        fake_bad_stat = lambda _self_or_p, tag=bad_tag: SimpleNamespace(
            st_mode=0o100644, st_file_attributes=0x0400, st_reparse_tag=tag
        )
        monkeypatch.setattr(os, 'lstat', fake_bad_stat)
        monkeypatch.setattr(Path, 'lstat', fake_bad_stat)
        assert plugin_host_state.is_symlink_or_reparse_point(sample) is True


@pytest.mark.unit
def test_find_music_synth_rejects_symlinked_workers_subdir(tmp_path):
    compute, _ = _setup_compute_env(tmp_path)
    outside_workers = tmp_path / 'outside_workers'
    outside_workers.mkdir()
    (outside_workers / 'ace_worker.py').write_text('# outside\n', encoding='utf-8')

    gen_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / '.g' / 'beef1234' / 'music_synth'
    (gen_dir / 'data').mkdir(parents=True, exist_ok=True)
    (gen_dir / 'data' / 'config.json').write_text(
        json.dumps({'compute_root': compute.as_posix()}), encoding='utf-8'
    )
    try:
        (gen_dir / 'workers').symlink_to(outside_workers, target_is_directory=True)
    except OSError:
        pytest.skip('Symlink creation requires elevated privileges on this host')

    _write_host_state(
        tmp_path,
        {
            'user:.g/beef1234/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/beef1234/music_synth',
                'channel': 'market',
            }
        },
    )

    assert stage_service.find_music_synth(str(tmp_path)) == {}


@pytest.mark.unit
def test_find_music_synth_rejects_workers_reparse_point_and_resolved_escape(tmp_path, monkeypatch):
    compute, _ = _setup_compute_env(tmp_path)
    gen_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / '.g' / 'beef5678' / 'music_synth'
    _setup_plugin_dir(gen_dir, compute)
    _write_host_state(
        tmp_path,
        {
            'user:.g/beef5678/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/beef5678/music_synth',
                'channel': 'market',
            }
        },
    )

    real_check = plugin_host_state.is_symlink_or_reparse_point
    workers_dir = gen_dir / 'workers'
    monkeypatch.setattr(
        plugin_host_state,
        'is_symlink_or_reparse_point',
        lambda p: True if Path(p) == workers_dir else real_check(p),
    )
    assert stage_service.find_music_synth(str(tmp_path)) == {}

    monkeypatch.setattr(plugin_host_state, 'is_symlink_or_reparse_point', real_check)
    worker_file = workers_dir / 'ace_worker.py'
    outside_target = tmp_path / 'outside' / 'ace_worker.py'
    real_resolve = Path.resolve

    def _fake_resolve(self, strict=False):
        if self == worker_file:
            return outside_target
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, 'resolve', _fake_resolve)
    assert stage_service.find_music_synth(str(tmp_path)) == {}


@pytest.mark.unit
def test_find_music_synth_honors_env_overrides_only_for_active_runtime_root(tmp_path, monkeypatch):
    from plugin.server.infrastructure.host_state_store import compute_exec_root_scope

    active_root = tmp_path / 'active_data'
    active_root.mkdir()
    custom_exec = tmp_path / 'custom_exec_root'
    custom_state = tmp_path / 'custom_state' / 'host_state.json'
    custom_state.parent.mkdir(parents=True)

    compute_override, py_override = _setup_compute_env(tmp_path / 'override_env')
    gen_rel = '.g/0123abcd/music_synth'
    override_plugin = custom_exec / '.g' / '0123abcd' / 'music_synth'
    _setup_plugin_dir(override_plugin, compute_override)
    state_doc = {
        'schema_version': 1,
        'state_rev': 1,
        'exec_root_scope': compute_exec_root_scope(custom_exec),
        'permission_switch': {'checks_disabled': False, 'updated_at': None},
        'installs': {
            f'user:{gen_rel}': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': gen_rel,
                'channel': 'market',
                'updated_at': '2026-01-02T00:00:00Z',
            }
        },
        'plugins': {},
        'vendor_refs': {},
        'pending_gc': [],
        'legacy_layout_migrated_ids': [],
    }
    custom_state.write_text(json.dumps(state_doc), encoding='utf-8')

    # Another standalone root must remain isolated from global overrides.
    other_root = tmp_path / 'other_data'
    compute_other, py_other = _setup_compute_env(tmp_path / 'other_env')
    other_flat = other_root / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(other_flat, compute_other)

    monkeypatch.setenv('NEKO_STORAGE_SELECTED_ROOT', str(active_root))
    monkeypatch.setenv('PLUGIN_CONFIG_ROOT', str(custom_exec))
    monkeypatch.setenv('NEKO_PLUGIN_HOST_STATE_PATH', str(custom_state))

    active_result = stage_service.find_music_synth(str(active_root))
    assert active_result['plugin_dir'] == str(override_plugin.resolve())
    assert active_result['python'] == str(py_override)

    # Without NEKO_PLUGIN_HOST_STATE_PATH, PLUGIN_CONFIG_ROOT resolves scoped host state under active_root.
    monkeypatch.delenv('NEKO_PLUGIN_HOST_STATE_PATH', raising=False)
    scoped_state = active_root / f'plugin_host_state.{compute_exec_root_scope(custom_exec)}.json'
    scoped_state.write_text(json.dumps(state_doc), encoding='utf-8')
    scoped_result = stage_service.find_music_synth(str(active_root))
    assert scoped_result['plugin_dir'] == str(override_plugin.resolve())
    assert scoped_result['python'] == str(py_override)

    other_result = stage_service.find_music_synth(str(other_root))
    assert other_result['plugin_dir'] == str(other_flat)
    assert other_result['python'] == str(py_other)


def test_ace_settings_honors_env_overrides_without_selected_root_env(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from plugin.server.infrastructure.host_state_store import compute_exec_root_scope

    docs_root = tmp_path / 'Documents' / 'N.E.K.O'
    docs_root.mkdir(parents=True)
    custom_exec = tmp_path / 'custom_exec_root'
    compute_override, py_override = _setup_compute_env(tmp_path / 'override_env')
    gen_rel = '.g/0123abcd/music_synth'
    override_plugin = custom_exec / '.g' / '0123abcd' / 'music_synth'
    _setup_plugin_dir(override_plugin, compute_override)
    state_doc = {
        'schema_version': 1,
        'state_rev': 1,
        'exec_root_scope': compute_exec_root_scope(custom_exec),
        'permission_switch': {'checks_disabled': False, 'updated_at': None},
        'installs': {
            f'user:{gen_rel}': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': gen_rel,
                'channel': 'market',
                'updated_at': '2026-01-02T00:00:00Z',
            }
        },
        'plugins': {},
        'vendor_refs': {},
        'pending_gc': [],
        'legacy_layout_migrated_ids': [],
    }
    scoped_state = docs_root / f'plugin_host_state.{compute_exec_root_scope(custom_exec)}.json'
    scoped_state.write_text(json.dumps(state_doc), encoding='utf-8')

    other_root = tmp_path / 'other_data'
    compute_other, py_other = _setup_compute_env(tmp_path / 'other_env')
    other_flat = other_root / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(other_flat, compute_other)

    monkeypatch.delenv('NEKO_STORAGE_SELECTED_ROOT', raising=False)
    monkeypatch.delenv('NEKO_STORAGE_ANCHOR_ROOT', raising=False)
    monkeypatch.delenv('NEKO_PLUGIN_HOST_STATE_PATH', raising=False)
    monkeypatch.delenv('NEKO_PLUGIN_INSTALL_LOCK_PATH', raising=False)
    monkeypatch.setenv('PLUGIN_CONFIG_ROOT', str(custom_exec))

    cfg = SimpleNamespace(app_docs_dir=docs_root)
    svc = stage_service.StageMediaService(lambda: cfg)
    ace_result = svc.ace_settings()
    assert ace_result['plugin_dir'] == str(override_plugin.resolve())
    assert ace_result['python'] == str(py_override)

    other_result = stage_service.find_music_synth(str(other_root))
    assert other_result['plugin_dir'] == str(other_flat)
    assert other_result['python'] == str(py_other)
