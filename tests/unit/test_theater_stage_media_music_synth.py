# -*- coding: utf-8 -*-
"""Unit tests for find_music_synth resolution via plugin_host_state.json and legacy fallback."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from services.theater.stage_media import service as stage_service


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
                'updated_at': '2026-01-01T00:00:00Z',
            },
            'user:.g/22222222/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/22222222/music_synth',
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
                'removed': True,
                'updated_at': '2026-01-05T00:00:00Z',
            },
            'user:.g/bbbbbbbb/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/bbbbbbbb/music_synth',
                'updated_at': '2026-01-04T00:00:00Z',
            },
            'builtin:music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'builtin',
                'rel_code_path': 'music_synth',
                'updated_at': '2026-01-06T00:00:00Z',
            },
            'user:.g/cccccccc/music_synth': {
                'plugin_id': 'music_synth',
                'root_id': 'user',
                'rel_code_path': '.g/cccccccc/music_synth',
                'updated_at': '2026-01-01T00:00:00Z',
            },
        },
        pending_gc=[{'rel_path': '.g/bbbbbbbb/music_synth'}],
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
        '../outside/music_synth',
        '.g/nothex00/music_synth',
        '.g/a1b2c3d4/.hidden',
        '/abs/music_synth',
        'C:/abs/music_synth',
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
                'updated_at': '2026-01-02T00:00:00Z',
            }
        },
    )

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
def test_find_music_synth_falls_back_to_flat_when_host_state_corrupt_or_unsupported(tmp_path, bad_content):
    compute, py = _setup_compute_env(tmp_path)
    flat_dir = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    _setup_plugin_dir(flat_dir, compute)
    (tmp_path / 'plugin_host_state.json').write_text(bad_content, encoding='utf-8')

    result = stage_service.find_music_synth(str(tmp_path))

    assert result['plugin_dir'] == str(flat_dir)
    assert result['python'] == str(py)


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
    _write_host_state(tmp_path, {}, pending_gc=[{'rel_path': 'music_synth'}])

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
            }
        },
    )

    assert stage_service.find_music_synth(str(tmp_path)) == {}
