from __future__ import annotations

import multiprocessing
import os
from pathlib import Path

import pytest

from plugin.server.infrastructure import config_profiles_write as module
from plugin.server.infrastructure import config_locking, config_paths


def _resolve_profile_in_other_process(manifest: str, runtime: str, connection) -> None:
    lock_path = Path(runtime).with_name("plugin.toml.lock")
    with lock_path.open("a+b") as stream:
        try:
            if config_locking._msvcrt is not None:
                config_locking._msvcrt.locking(stream.fileno(), config_locking._msvcrt.LK_NBLCK, 1)
            else:
                config_locking._fcntl.flock(stream.fileno(), config_locking._fcntl.LOCK_EX | config_locking._fcntl.LOCK_NB)
        except OSError:
            connection.send("blocked")
        else:
            if config_locking._msvcrt is not None:
                stream.seek(0, os.SEEK_SET)
                config_locking._msvcrt.locking(stream.fileno(), config_locking._msvcrt.LK_UNLCK, 1)
            else:
                config_locking._fcntl.flock(stream.fileno(), config_locking._fcntl.LOCK_UN)
            connection.send("unprotected")
    from plugin.server.infrastructure.config_resolver import resolve_plugin_config_from_path

    result = resolve_plugin_config_from_path("demo", config_path=Path(manifest))
    connection.send((result["profiles_state"]["config_profiles"]["active"], result["effective_config"]["feature"]["value"]))
    connection.close()


@pytest.mark.plugin_unit
@pytest.mark.parametrize("operation", ["upsert", "activate", "delete"])
def test_profile_writes_exclude_child_snapshot_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    if config_locking._msvcrt is None and config_locking._fcntl is None:
        pytest.skip("OS file locking unavailable")
    installed = tmp_path / "installed" / "demo"
    installed.mkdir(parents=True)
    manifest = installed / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n[feature]\nvalue=0\n", encoding="utf-8")
    (installed / "profiles.toml").write_text(
        "[config_profiles]\nactive='old'\n[config_profiles.files]\nold='old.toml'\nnew='new.toml'\n", encoding="utf-8",
    )
    (installed / "old.toml").write_text("[feature]\nvalue=1\n", encoding="utf-8")
    (installed / "new.toml").write_text("[feature]\nvalue=2\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _plugin_id: manifest)
    runtime = config_paths.ensure_plugin_runtime_config("demo", manifest_path=manifest)
    spawn = multiprocessing.get_context("spawn")
    parent, child = spawn.Pipe()
    process = spawn.Process(target=_resolve_profile_in_other_process, args=(str(manifest), str(runtime), child))
    real_commit = module._atomic_commit_batch
    started = False

    def _commit_and_start_reader(**kwargs):
        nonlocal started
        real_commit(**kwargs)
        if not started:
            started = True
            process.start()
            child.close()
            assert parent.poll(15), "child did not attempt snapshot lock"
            assert parent.recv() == "blocked"
            assert not parent.poll(0.1), "reader escaped the writer's transaction"

    monkeypatch.setattr(module, "_atomic_commit_batch", _commit_and_start_reader)
    try:
        if operation == "upsert":
            module.upsert_profile_config(plugin_id="demo", profile_name="new", config={"feature": {"value": 3}}, make_active=True)
            expected = ("new", 3)
        elif operation == "activate":
            module.set_active_profile(plugin_id="demo", profile_name="new")
            expected = ("new", 2)
        else:
            module.delete_profile_config(plugin_id="demo", profile_name="old")
            expected = (None, 0)
        assert parent.poll(15), "child did not complete snapshot after writer released lock"
        assert parent.recv() == expected
        process.join(timeout=5)
        assert process.exitcode == 0
        # Profiles must now live in state_dir/config/, never mutated in installed_dir.
        assert (runtime.parent / "profiles.toml").is_file()
        assert (installed / "profiles.toml").read_text(encoding="utf-8") == (
            "[config_profiles]\nactive='old'\n[config_profiles.files]\nold='old.toml'\nnew='new.toml'\n"
        )
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        parent.close()
        child.close()


@pytest.mark.plugin_unit
def test_delete_profile_config_removes_active_key_in_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True, exist_ok=True)

    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")

    profiles_path = plugin_dir / "profiles.toml"
    profiles_path.write_text(
        "[config_profiles]\nactive='dev'\n[config_profiles.files]\ndev='profiles/dev.toml'\n",
        encoding="utf-8",
    )

    captured_payloads: list[dict[str, object]] = []

    def _fake_atomic_commit_batch(*, byte_writes, toml_writes, commit_guard) -> None:
        del byte_writes, commit_guard
        for target_path, payload, _prefix in toml_writes:
            if target_path.name == "profiles.toml":
                captured_payloads.append(payload)

    monkeypatch.setattr(module, "get_plugin_config_path", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "_atomic_commit_batch", _fake_atomic_commit_batch)

    result = module.delete_profile_config(plugin_id="demo", profile_name="dev")

    assert result["removed"] is True
    assert captured_payloads, "profiles payload was not persisted"
    persisted_cfg = captured_payloads[-1]["config_profiles"]
    assert isinstance(persisted_cfg, dict)
    assert "active" not in persisted_cfg


@pytest.mark.plugin_unit
def test_upsert_profile_config_drops_reserved_permissions_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "storage"))
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")

    written: dict[str, dict[str, object]] = {}

    def _fake_atomic_commit_batch(*, byte_writes, toml_writes, commit_guard) -> None:
        del byte_writes, commit_guard
        for target_path, payload, _prefix in toml_writes:
            written[target_path.name] = payload

    monkeypatch.setattr(module, "get_plugin_config_path", lambda plugin_id: config_path)
    monkeypatch.setattr(module, "_atomic_commit_batch", _fake_atomic_commit_batch)
    monkeypatch.setattr(module, "get_profile_config", lambda **kwargs: {})

    module.upsert_profile_config(
        plugin_id="demo",
        profile_name="dev",
        config={"runtime": {"level": 1}, "permissions": {"ask": {}}},
        make_active=None,
    )

    assert written["dev.toml"] == {"runtime": {"level": 1}}


@pytest.mark.plugin_unit
def test_update_profile_config_merges_updates_and_preserves_active_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib
    from fastapi import HTTPException

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    profiles_dir = plugin_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text(
        "[plugin]\nid='demo'\n[plugin.config_profiles]\nactive='home'\n"
        "[plugin.config_profiles.files]\nhome='profiles/home.toml'\nwork='profiles/work.toml'\n",
        encoding="utf-8",
    )
    (profiles_dir / "home.toml").write_text("[feature]\nhome=true\n", encoding="utf-8")
    (profiles_dir / "work.toml").write_text(
        "[feature]\nkeep=1\nremove_me=2\noverride='old'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    with pytest.raises(HTTPException) as exc_info:
        module.update_profile_config(
            plugin_id="demo",
            profile_name="work",
            updates={"plugin": {"id": "hijack"}},
        )
    assert exc_info.value.status_code == 400

    res = module.update_profile_config(
        plugin_id="demo",
        profile_name="work",
        updates={"feature": {"override": "new", "remove_me": "__DELETE__", "added": 3}},
    )
    assert res["profile"] == "work"
    assert res["active_profile"] == "home"
    assert res["config"] == {"feature": {"keep": 1, "override": "new", "added": 3}}

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    persisted_work = tomllib.loads((state_config_dir / "profiles" / "work.toml").read_text(encoding="utf-8"))
    assert persisted_work == {"feature": {"keep": 1, "override": "new", "added": 3}}
    assert tomllib.loads((state_config_dir / "profiles" / "home.toml").read_text(encoding="utf-8")) == {
        "feature": {"home": True}
    }
    assert (state_config_dir / "profiles.toml").is_file()
    # installed_dir must NEVER be written to.
    assert not (plugin_dir / "profiles.toml").exists()
    assert tomllib.loads((profiles_dir / "work.toml").read_text(encoding="utf-8")) == {
        "feature": {"keep": 1, "remove_me": 2, "override": "old"}
    }


@pytest.mark.plugin_unit
def test_update_profile_config_preserves_manifest_profiles_and_extra_keys_when_table_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    profiles_dir = plugin_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text(
        "[plugin]\nid='demo'\n[plugin.config_profiles]\nactive='home'\n"
        "[plugin.config_profiles.files]\nhome='profiles/home.toml'\nwork='profiles/work.toml'\n",
        encoding="utf-8",
    )
    (plugin_dir / "profiles.toml").write_text("[extra]\nnote='keep'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    res = module.update_profile_config(
        plugin_id="demo",
        profile_name="work",
        updates={"feature": {"x": 1}},
    )
    assert res["active_profile"] == "home"
    state_config_dir = storage_root / "plugins" / "demo" / "config"
    persisted_profiles = tomllib.loads((state_config_dir / "profiles.toml").read_text(encoding="utf-8"))
    assert persisted_profiles["extra"] == {"note": "keep"}
    assert persisted_profiles["config_profiles"]["active"] == "home"
    assert tomllib.loads((state_config_dir / "profiles" / "work.toml").read_text(encoding="utf-8")) == {
        "feature": {"x": 1}
    }
    # Legacy installed_dir/profiles.toml remains untouched.
    assert tomllib.loads((plugin_dir / "profiles.toml").read_text(encoding="utf-8")) == {"extra": {"note": "keep"}}


@pytest.mark.plugin_unit
def test_update_profile_config_migrates_once_then_does_not_rewrite_profiles_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path as _Path

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    profiles_dir = plugin_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text(
        "[plugin]\nid='demo'\n[plugin.config_profiles]\nactive='home'\n"
        "[plugin.config_profiles.files]\nhome='profiles/home.toml'\nwork='profiles/work.toml'\n",
        encoding="utf-8",
    )
    (profiles_dir / "work.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    state_work = state_config_dir / "profiles" / "work.toml"
    state_profiles = state_config_dir / "profiles.toml"

    dump_targets: list[_Path] = []
    real_commit = module._atomic_commit_batch

    def _spied_commit(*, byte_writes, toml_writes, commit_guard) -> None:
        for target_path, _payload, _prefix in toml_writes:
            dump_targets.append(target_path)
        real_commit(byte_writes=byte_writes, toml_writes=toml_writes, commit_guard=commit_guard)

    monkeypatch.setattr(module, "_atomic_commit_batch", _spied_commit)

    # First write migrates profiles.toml into state_dir/config/ (never installed_dir).
    module.update_profile_config(
        plugin_id="demo",
        profile_name="work",
        updates={"feature": {"x": 2}},
    )
    assert dump_targets == [state_work, state_profiles]
    assert not (plugin_dir / "profiles.toml").exists()

    # Subsequent update when state_dir/config/profiles.toml already exists only writes work.toml.
    original_profiles_text = state_profiles.read_text(encoding="utf-8")
    dump_targets.clear()

    module.update_profile_config(
        plugin_id="demo",
        profile_name="work",
        updates={"feature": {"y": 3}},
    )
    assert dump_targets == [state_work]
    assert state_profiles.read_text(encoding="utf-8") == original_profiles_text


@pytest.mark.plugin_unit
def test_profile_writes_respect_cancelled_commit_guard_and_clean_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from plugin.server.infrastructure.config_storage import ConfigCommitCancelled, ConfigCommitGuard

    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    (plugin_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='home'\n[config_profiles.files]\nhome='profiles/home.toml'\n",
        encoding="utf-8",
    )
    (plugin_dir / "profiles").mkdir()
    (plugin_dir / "profiles" / "home.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    for op in ("upsert", "delete", "activate"):
        guard = ConfigCommitGuard(deadline=time.monotonic() + 10.0)
        assert guard.cancel_if_pending() is True
        with pytest.raises(ConfigCommitCancelled):
            if op == "upsert":
                module.upsert_profile_config(
                    plugin_id="demo",
                    profile_name="work",
                    config={"feature": {"x": 2}},
                    make_active=True,
                    commit_guard=guard,
                )
            elif op == "delete":
                module.delete_profile_config(
                    plugin_id="demo",
                    profile_name="home",
                    commit_guard=guard,
                )
            else:
                module.set_active_profile(
                    plugin_id="demo",
                    profile_name="home",
                    commit_guard=guard,
                )
        assert not list(plugin_dir.glob(".profile*"))
        assert not list((plugin_dir / "profiles").glob(".profile*"))
    assert "active='home'" in (plugin_dir / "profiles.toml").read_text(encoding="utf-8")


@pytest.mark.plugin_unit
def test_profile_writes_detect_shared_file_alias_with_active_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin_dir = tmp_path / "demo"
    (plugin_dir / "profiles").mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    (plugin_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='home'\n"
        "[config_profiles.files]\nhome='profiles/shared.toml'\nwork='profiles/shared.toml'\nother='profiles/other.toml'\n",
        encoding="utf-8",
    )
    (plugin_dir / "profiles" / "shared.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
    (plugin_dir / "profiles" / "other.toml").write_text("[feature]\nx=9\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    upd_alias = module.update_profile_config(
        plugin_id="demo",
        profile_name="work",
        updates={"feature": {"x": 2}},
    )
    assert upd_alias["active_profile"] == "home"
    assert upd_alias["affected_active"] is True

    upd_other = module.update_profile_config(
        plugin_id="demo",
        profile_name="other",
        updates={"feature": {"x": 10}},
    )
    assert upd_other["affected_active"] is False

    ups_alias = module.upsert_profile_config(
        plugin_id="demo",
        profile_name="work",
        config={"feature": {"x": 3}},
        make_active=False,
    )
    assert ups_alias["active_profile"] == "home"
    assert ups_alias["affected_active"] is True

    ups_other = module.upsert_profile_config(
        plugin_id="demo",
        profile_name="other",
        config={"feature": {"x": 11}},
        make_active=False,
    )
    assert ups_other["affected_active"] is False


@pytest.mark.plugin_unit
@pytest.mark.parametrize("with_guard", [True, False])
def test_upsert_profile_config_rolls_back_first_file_if_second_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_guard: bool
) -> None:
    import os
    import time
    from fastapi import HTTPException
    from plugin.server.infrastructure.config_storage import ConfigCommitGuard

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    (plugin_dir / "profiles").mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    state_config_dir = storage_root / "plugins" / "demo" / "config"
    (state_config_dir / "profiles").mkdir(parents=True)
    (state_config_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='work'\n[config_profiles.files]\nwork='profiles/work.toml'\n",
        encoding="utf-8",
    )
    work_path = state_config_dir / "profiles" / "work.toml"
    work_path.write_text("[feature]\nx=1\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    real_replace = os.replace

    def _fail_on_profiles(src, dst):
        if Path(dst).name == "profiles.toml":
            raise OSError("simulated disk error")
        return real_replace(src, dst)

    monkeypatch.setattr(module.os, "replace", _fail_on_profiles)
    guard = ConfigCommitGuard(deadline=time.monotonic() + 10.0) if with_guard else None
    with pytest.raises(HTTPException) as exc_info:
        module.upsert_profile_config(
            plugin_id="demo",
            profile_name="work",
            config={"feature": {"x": 999}},
            make_active=True,
            commit_guard=guard,
        )
    assert exc_info.value.status_code == 500
    assert work_path.read_text(encoding="utf-8") == "[feature]\nx=1\n"


@pytest.mark.plugin_unit
@pytest.mark.parametrize("bad_name", ["../plugin", "..\\plugin", "nested/name", ".", "..", "   "])
def test_profile_writes_reject_path_traversal_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_name: str
) -> None:
    from fastapi import HTTPException

    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    manifest_text = "[plugin]\nid='demo'\nentry='demo:Plugin'\n"
    config_path.write_text(manifest_text, encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    with pytest.raises(HTTPException) as upsert_exc:
        module.upsert_profile_config(
            plugin_id="demo",
            profile_name=bad_name,
            config={"feature": {"x": 1}},
            make_active=False,
        )
    assert upsert_exc.value.status_code == 400

    with pytest.raises(HTTPException) as update_exc:
        module.update_profile_config(
            plugin_id="demo",
            profile_name=bad_name,
            updates={"feature": {"x": 1}},
        )
    assert update_exc.value.status_code == 400

    with pytest.raises(HTTPException) as delete_exc:
        module.delete_profile_config(
            plugin_id="demo",
            profile_name=bad_name,
        )
    assert delete_exc.value.status_code == 400

    with pytest.raises(HTTPException) as activate_exc:
        module.set_active_profile(
            plugin_id="demo",
            profile_name=bad_name,
        )
    assert activate_exc.value.status_code == 400
    assert config_path.read_text(encoding="utf-8") == manifest_text


@pytest.mark.plugin_unit
def test_update_profile_config_rejects_unknown_profile_with_404(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    plugin_dir = tmp_path / "demo"
    profiles_dir = plugin_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text(
        "[plugin]\nid='demo'\nentry='demo:Plugin'\n"
        "[plugin.config_profiles]\nactive='prod'\n"
        "[plugin.config_profiles.files]\nprod='profiles/prod.toml'\n",
        encoding="utf-8",
    )
    (profiles_dir / "prod.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    with pytest.raises(HTTPException) as exc_info:
        module.update_profile_config(
            plugin_id="demo",
            profile_name="prd",
            updates={"feature": {"x": 2}},
        )

    assert exc_info.value.status_code == 404
    assert not (profiles_dir / "prd.toml").exists()
    assert not (plugin_dir / "profiles.toml").exists()
    assert (profiles_dir / "prod.toml").read_text(encoding="utf-8") == "[feature]\nx=1\n"


@pytest.mark.plugin_unit
def test_update_profile_config_rejects_deleted_profile_with_leftover_file_and_upsert_recreates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib
    from fastapi import HTTPException

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    module.upsert_profile_config(
        plugin_id="demo",
        profile_name="work",
        config={"feature": {"x": 1}},
        make_active=False,
    )
    deleted = module.delete_profile_config(plugin_id="demo", profile_name="work")
    assert deleted["removed"] is True

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    work_file = state_config_dir / "profiles" / "work.toml"
    profiles_toml = state_config_dir / "profiles.toml"
    assert work_file.exists()
    assert not (plugin_dir / "profiles.toml").exists()
    work_before = work_file.read_bytes()
    profiles_before = profiles_toml.read_bytes()

    with pytest.raises(HTTPException) as exc_info:
        module.update_profile_config(
            plugin_id="demo",
            profile_name="work",
            updates={"feature": {"x": 2}},
        )

    assert exc_info.value.status_code == 404
    assert work_file.read_bytes() == work_before
    assert profiles_toml.read_bytes() == profiles_before
    assert "work" not in tomllib.loads(profiles_toml.read_text(encoding="utf-8"))["config_profiles"]["files"]

    recreated = module.upsert_profile_config(
        plugin_id="demo",
        profile_name="work",
        config={"feature": {"x": 42}},
        make_active=False,
    )
    assert recreated["config"] == {"feature": {"x": 42}}
    assert "work" in tomllib.loads(profiles_toml.read_text(encoding="utf-8"))["config_profiles"]["files"]


@pytest.mark.plugin_unit
def test_profile_writes_numeric_alias_fallback_precedence_and_affected_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    profiles_dir = state_config_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    one_path = profiles_dir / "one.toml"
    one_path.write_text("[feature]\nx=1\n", encoding="utf-8")
    zero_one_path = profiles_dir / "zero_one.toml"
    zero_one_path.write_text("[feature]\nx=100\n", encoding="utf-8")
    profiles_toml = state_config_dir / "profiles.toml"

    # Case 1: env forces active="01" while only "1" is registered -> both update and upsert of "1" affect active.
    profiles_toml.write_text(
        "[config_profiles]\nactive='1'\n[config_profiles.files]\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("NEKO_PLUGIN_DEMO_PROFILE", "01")

    upd_one = module.update_profile_config(
        plugin_id="demo",
        profile_name="1",
        updates={"feature": {"x": 2}},
    )
    assert upd_one["active_profile"] == "01"
    assert upd_one["affected_active"] is True

    ups_one = module.upsert_profile_config(
        plugin_id="demo",
        profile_name="1",
        config={"feature": {"x": 3}},
        make_active=False,
    )
    assert ups_one["active_profile"] == "01"
    assert ups_one["affected_active"] is True

    # Case 2: active="1", update called with "01" -> resolves via "1" without registering extra alias "01".
    monkeypatch.delenv("NEKO_PLUGIN_DEMO_PROFILE", raising=False)
    upd_alias = module.update_profile_config(
        plugin_id="demo",
        profile_name="01",
        updates={"feature": {"x": 4}},
    )
    assert upd_alias["affected_active"] is True
    assert tomllib.loads(one_path.read_text(encoding="utf-8")) == {"feature": {"x": 4}}
    assert set(tomllib.loads(profiles_toml.read_text(encoding="utf-8"))["config_profiles"]["files"]) == {"1"}

    # Case 3: exact key "01" points to a distinct valid file -> updating "1" keeps affected_active=False.
    profiles_toml.write_text(
        "[config_profiles]\nactive='01'\n"
        "[config_profiles.files]\n'01'='profiles/zero_one.toml'\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    upd_other = module.update_profile_config(
        plugin_id="demo",
        profile_name="1",
        updates={"feature": {"x": 5}},
    )
    assert upd_other["affected_active"] is False
    assert tomllib.loads(zero_one_path.read_text(encoding="utf-8")) == {"feature": {"x": 100}}

    upd_exact = module.update_profile_config(
        plugin_id="demo",
        profile_name="01",
        updates={"feature": {"x": 101}},
    )
    assert upd_exact["affected_active"] is True
    assert tomllib.loads(zero_one_path.read_text(encoding="utf-8")) == {"feature": {"x": 101}}

    # Case 4: exact key "01" is whitespace-only/empty -> falls back to "1" cleanly.
    profiles_toml.write_text(
        "[config_profiles]\nactive='01'\n"
        "[config_profiles.files]\n'01'='   '\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    upd_blank = module.update_profile_config(
        plugin_id="demo",
        profile_name="1",
        updates={"feature": {"x": 6}},
    )
    assert upd_blank["affected_active"] is True


@pytest.mark.plugin_unit
def test_get_profile_config_and_delete_profile_config_numeric_alias_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.server.infrastructure.config_profiles import get_profile_config

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid: config_path)

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    profiles_dir = state_config_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    one_path = profiles_dir / "one.toml"
    one_path.write_text("[feature]\nx=1\n", encoding="utf-8")
    zero_one_path = profiles_dir / "zero_one.toml"
    zero_one_path.write_text("[feature]\nx=99\n", encoding="utf-8")
    profiles_toml = state_config_dir / "profiles.toml"

    # 1) get_profile_config("01") falls back to registered "1" without adding alias entry,
    #    and respects exact "01" precedence when present.
    profiles_toml.write_text(
        "[config_profiles]\nactive='1'\n[config_profiles.files]\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    module.update_profile_config(
        plugin_id="demo",
        profile_name="01",
        updates={"feature": {"x": 7}},
    )
    fetched_alias = get_profile_config(
        plugin_id="demo",
        profile_name="01",
        config_path=config_path,
    )
    assert fetched_alias["profile"]["exists"] is True
    assert fetched_alias["profile"]["resolved_name"] == "1"
    assert fetched_alias["config"] == {"feature": {"x": 7}}

    profiles_toml.write_text(
        "[config_profiles]\nactive='01'\n"
        "[config_profiles.files]\n'01'='profiles/zero_one.toml'\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    fetched_exact = get_profile_config(
        plugin_id="demo",
        profile_name="01",
        config_path=config_path,
    )
    assert fetched_exact["profile"]["resolved_name"] == "01"
    assert fetched_exact["config"] == {"feature": {"x": 99}}

    # 2) delete_profile_config("1") with NEKO_PLUGIN_DEMO_PROFILE=01:
    #    affected_active is False when "01" has its own valid registration,
    #    True when only "1" (or "01" whitespace + "1" fallback) served active "01".
    monkeypatch.setenv("NEKO_PLUGIN_DEMO_PROFILE", "01")
    deleted_inactive = module.delete_profile_config(plugin_id="demo", profile_name="1")
    assert deleted_inactive["removed"] is True
    assert deleted_inactive["affected_active"] is False

    profiles_toml.write_text(
        "[config_profiles]\nactive='1'\n[config_profiles.files]\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    deleted_active = module.delete_profile_config(plugin_id="demo", profile_name="1")
    assert deleted_active["removed"] is True
    assert deleted_active["affected_active"] is True

    profiles_toml.write_text(
        "[config_profiles]\nactive='01'\n"
        "[config_profiles.files]\n'01'='   '\n'1'='profiles/one.toml'\n",
        encoding="utf-8",
    )
    deleted_blank_fallback = module.delete_profile_config(plugin_id="demo", profile_name="1")
    assert deleted_blank_fallback["removed"] is True
    assert deleted_blank_fallback["affected_active"] is True


@pytest.mark.plugin_unit
def test_atomic_commit_batch_cleans_rollback_temp_when_rollback_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from fastapi import HTTPException
    from plugin.server.infrastructure.config_storage import ConfigCommitGuard

    plugin_dir = tmp_path / "demo"
    profiles_dir = plugin_dir / "profiles"
    profiles_dir.mkdir(parents=True)
    first_path = profiles_dir / "home.toml"
    second_path = plugin_dir / "profiles.toml"
    first_path.write_text("[feature]\nx=1\n", encoding="utf-8")
    second_path.write_text("[config_profiles]\nactive='home'\n", encoding="utf-8")

    real_replace = module.os.replace
    calls: list[tuple[Path, Path]] = []

    def _failing_replace(src: object, dst: object) -> None:
        src_p = Path(str(src))
        dst_p = Path(str(dst))
        calls.append((src_p, dst_p))
        if len(calls) == 1:
            real_replace(src, dst)
            return
        if len(calls) == 2:
            raise OSError("disk full on second replace")
        raise PermissionError("locked during rollback replace")

    monkeypatch.setattr(module.os, "replace", _failing_replace)
    guard = ConfigCommitGuard(deadline=time.monotonic() + 10.0)
    with pytest.raises(HTTPException) as exc_info:
        module._atomic_commit_batch(
            byte_writes=[],
            toml_writes=[
                (first_path, {"feature": {"x": 2}}, ".profile_"),
                (second_path, {"config_profiles": {"active": "home"}}, ".profiles_"),
            ],
            commit_guard=guard,
        )
    assert exc_info.value.status_code == 500
    assert not list(profiles_dir.glob(".rollback_*"))
    assert not list(profiles_dir.glob(".profile_*"))
    assert not list(plugin_dir.glob(".profiles_*"))


@pytest.mark.plugin_unit
def test_upsert_profile_config_seeds_manifest_registrations_when_profiles_toml_missing_or_lacks_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib
    from plugin.server.infrastructure.config_profiles import get_profile_config

    for with_extra_profiles_toml in (False, True):
        storage_root = tmp_path / f"storage_{with_extra_profiles_toml}"
        monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
        plugin_dir = tmp_path / f"demo_{with_extra_profiles_toml}"
        profiles_dir = plugin_dir / "profiles"
        profiles_dir.mkdir(parents=True)
        config_path = plugin_dir / "plugin.toml"
        config_path.write_text(
            "[plugin]\nid='demo'\n[plugin.config_profiles]\nactive='home'\n"
            "[plugin.config_profiles.files]\nhome='profiles/home.toml'\n",
            encoding="utf-8",
        )
        (profiles_dir / "home.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
        if with_extra_profiles_toml:
            (plugin_dir / "profiles.toml").write_text("[extra]\nnote='keep'\n", encoding="utf-8")
        monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid, p=config_path: p)
        monkeypatch.setenv("NEKO_PLUGIN_DEMO_PROFILE", "home")

        res = module.upsert_profile_config(
            plugin_id="demo",
            profile_name="work",
            config={"feature": {"x": 2}},
            make_active=False,
        )
        assert res["active_profile"] == "home"
        assert res["affected_active"] is False
        state_config_dir = storage_root / "plugins" / "demo" / "config"
        persisted = tomllib.loads((state_config_dir / "profiles.toml").read_text(encoding="utf-8"))
        assert persisted["config_profiles"]["active"] == "home"
        assert set(persisted["config_profiles"]["files"]) == {"home", "work"}
        if with_extra_profiles_toml:
            assert persisted["extra"] == {"note": "keep"}
        home_loaded = get_profile_config(
            plugin_id="demo",
            profile_name="home",
            config_path=config_path,
        )
        assert home_loaded["profile"]["exists"] is True
        assert home_loaded["config"] == {"feature": {"x": 1}}


@pytest.mark.plugin_unit
@pytest.mark.parametrize("with_extra_profiles_toml", [False, True])
def test_set_active_and_delete_seed_manifest_profiles_and_avoid_noop_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_extra_profiles_toml: bool,
) -> None:
    import tomllib
    from fastapi import HTTPException
    from plugin.server.infrastructure.config_profiles import get_profile_config, get_profiles_state

    # 1. set_active_profile on manifest-only declarations: unknown raises 404 without writing; valid activates and seeds to state_dir/config/.
    storage_activate = tmp_path / f"storage_activate_{with_extra_profiles_toml}"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_activate))
    activate_dir = tmp_path / f"activate_{with_extra_profiles_toml}"
    (activate_dir / "profiles").mkdir(parents=True)
    activate_cfg = activate_dir / "plugin.toml"
    activate_cfg.write_text(
        "[plugin]\nid='demo'\n[plugin.config_profiles]\nactive='home'\n"
        "[plugin.config_profiles.files]\nhome='profiles/home.toml'\nwork='profiles/work.toml'\n",
        encoding="utf-8",
    )
    (activate_dir / "profiles" / "home.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
    (activate_dir / "profiles" / "work.toml").write_text("[feature]\nx=2\n", encoding="utf-8")
    activate_profiles = activate_dir / "profiles.toml"
    state_activate_profiles = storage_activate / "plugins" / "demo" / "config" / "profiles.toml"
    if with_extra_profiles_toml:
        activate_profiles.write_text("[extra]\nnote='keep'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid, p=activate_cfg: p)

    with pytest.raises(HTTPException) as exc_unknown:
        module.set_active_profile(plugin_id="demo", profile_name="missing")
    assert exc_unknown.value.status_code == 404
    assert not state_activate_profiles.exists()

    activated = module.set_active_profile(plugin_id="demo", profile_name="work")
    assert activated["config_profiles"]["active"] == "work"
    persisted_activate = tomllib.loads(state_activate_profiles.read_text(encoding="utf-8"))
    assert persisted_activate["config_profiles"]["active"] == "work"
    assert set(persisted_activate["config_profiles"]["files"]) == {"home", "work"}
    if with_extra_profiles_toml:
        assert persisted_activate["extra"] == {"note": "keep"}
    # installed_dir untouched
    assert (not activate_profiles.exists()) or (
        tomllib.loads(activate_profiles.read_text(encoding="utf-8")) == {"extra": {"note": "keep"}}
    )

    # 2. When neither profiles.toml nor manifest [plugin.config_profiles] exists, set_active_profile still raises 404.
    storage_bare = tmp_path / f"storage_bare_{with_extra_profiles_toml}"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_bare))
    bare_dir = tmp_path / f"bare_{with_extra_profiles_toml}"
    bare_dir.mkdir(parents=True)
    bare_cfg = bare_dir / "plugin.toml"
    bare_cfg.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    bare_profiles = bare_dir / "profiles.toml"
    if with_extra_profiles_toml:
        bare_profiles.write_text("[extra]\nnote='keep'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid, p=bare_cfg: p)
    with pytest.raises(HTTPException) as exc_bare:
        module.set_active_profile(plugin_id="demo", profile_name="home")
    assert exc_bare.value.status_code == 404
    assert "profiles.toml not found" in str(exc_bare.value.detail)
    assert not (storage_bare / "plugins" / "demo" / "config" / "profiles.toml").exists()

    # 3. delete_profile_config on manifest-only declarations:
    #    no-op unknown does not write; deleting inactive preserves active & extra; deleting last active does not resurrect.
    storage_delete = tmp_path / f"storage_delete_{with_extra_profiles_toml}"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_delete))
    delete_dir = tmp_path / f"delete_{with_extra_profiles_toml}"
    (delete_dir / "profiles").mkdir(parents=True)
    delete_cfg = delete_dir / "plugin.toml"
    delete_cfg.write_text(
        "[plugin]\nid='demo'\n[plugin.config_profiles]\nactive='home'\n"
        "[plugin.config_profiles.files]\nhome='profiles/home.toml'\nwork='profiles/work.toml'\n",
        encoding="utf-8",
    )
    (delete_dir / "profiles" / "home.toml").write_text("[feature]\nx=1\n", encoding="utf-8")
    (delete_dir / "profiles" / "work.toml").write_text("[feature]\nx=2\n", encoding="utf-8")
    delete_profiles = delete_dir / "profiles.toml"
    state_delete_profiles = storage_delete / "plugins" / "demo" / "config" / "profiles.toml"
    if with_extra_profiles_toml:
        delete_profiles.write_text("[extra]\nnote='keep'\n", encoding="utf-8")
    monkeypatch.setattr(module, "get_plugin_config_path", lambda _pid, p=delete_cfg: p)

    noop_del = module.delete_profile_config(plugin_id="demo", profile_name="missing")
    assert noop_del == {
        "plugin_id": "demo",
        "profile": "missing",
        "removed": False,
        "active_profile": "home",
        "affected_active": False,
    }
    assert not state_delete_profiles.exists()

    del_inactive = module.delete_profile_config(plugin_id="demo", profile_name="work")
    assert del_inactive == {
        "plugin_id": "demo",
        "profile": "work",
        "removed": True,
        "active_profile": "home",
        "affected_active": False,
    }
    persisted_del_1 = tomllib.loads(state_delete_profiles.read_text(encoding="utf-8"))
    assert persisted_del_1["config_profiles"]["active"] == "home"
    assert set(persisted_del_1["config_profiles"]["files"]) == {"home"}
    if with_extra_profiles_toml:
        assert persisted_del_1["extra"] == {"note": "keep"}

    del_active = module.delete_profile_config(plugin_id="demo", profile_name="home")
    assert del_active == {
        "plugin_id": "demo",
        "profile": "home",
        "removed": True,
        "active_profile": None,
        "affected_active": True,
    }
    state_after = get_profiles_state(plugin_id="demo", config_path=delete_cfg)
    assert state_after["config_profiles"]["active"] is None
    assert state_after["config_profiles"]["files"] == {}
    home_after = get_profile_config(plugin_id="demo", profile_name="home", config_path=delete_cfg)
    assert home_after["profile"]["resolved_name"] is None
    with pytest.raises(HTTPException) as exc_deleted:
        module.update_profile_config(
            plugin_id="demo",
            profile_name="home",
            updates={"feature": {"x": 9}},
        )
    assert exc_deleted.value.status_code == 404


@pytest.mark.plugin_unit
def test_migrate_profiles_to_state_dir_copies_all_files_and_rewrites_relative_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    installed_dir = tmp_path / "installed" / "demo"
    installed_dir.mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    (installed_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='dev'\n[config_profiles.files]\ndev='dev.toml'\nprod='profiles/prod.toml'\n",
        encoding="utf-8",
    )
    (installed_dir / "dev.toml").write_text("[feature]\nmode='dev'\n", encoding="utf-8")
    (installed_dir / "profiles").mkdir()
    (installed_dir / "profiles" / "prod.toml").write_text("[feature]\nmode='prod'\n", encoding="utf-8")

    migrated = module.migrate_profiles_to_state_dir("demo", manifest_path=manifest)
    assert migrated is True
    # Second call is a no-op
    assert module.migrate_profiles_to_state_dir("demo", manifest_path=manifest) is False

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    persisted = tomllib.loads((state_config_dir / "profiles.toml").read_text(encoding="utf-8"))
    assert persisted["config_profiles"]["active"] == "dev"
    assert persisted["config_profiles"]["files"] == {
        "dev": "profiles/dev.toml",
        "prod": "profiles/prod.toml",
    }
    assert tomllib.loads((state_config_dir / "profiles" / "dev.toml").read_text(encoding="utf-8")) == {
        "feature": {"mode": "dev"}
    }
    assert tomllib.loads((state_config_dir / "profiles" / "prod.toml").read_text(encoding="utf-8")) == {
        "feature": {"mode": "prod"}
    }


@pytest.mark.plugin_unit
def test_copy_forward_rejects_symlink_or_escaping_legacy_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    installed_dir = tmp_path / "installed" / "demo"
    installed_dir.mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    (installed_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='bad'\n[config_profiles.files]\nbad='../escape.toml'\n",
        encoding="utf-8",
    )

    with pytest.raises(HTTPException) as exc_info:
        module.migrate_profiles_to_state_dir("demo", manifest_path=manifest)
    assert exc_info.value.status_code == 400
    assert not (storage_root / "plugins" / "demo" / "config" / "profiles.toml").exists()


@pytest.mark.plugin_unit
def test_copy_forward_checks_parent_symlink_before_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    installed_dir = tmp_path / "installed_link"
    installed_dir.mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    state_config_dir = tmp_path / "state" / "config"

    seen_targets: list[Path] = []

    def _fake_symlink_check(path: Path) -> bool:
        seen_targets.append(path)
        return path == installed_dir

    monkeypatch.setattr(module, "is_symlink_or_reparse_point", _fake_symlink_check)
    with pytest.raises(HTTPException) as exc_info:
        module._plan_copy_forward_from_installed(
            plugin_id="demo",
            manifest_path=manifest,
            state_config_dir=state_config_dir,
            op="test",
        )
    assert exc_info.value.status_code == 400
    assert seen_targets[0] == manifest.parent


@pytest.mark.plugin_unit
def test_copy_forward_preregisters_profiles_entries_before_non_profiles_collision(
    tmp_path: Path,
) -> None:
    import tomllib

    installed_dir = tmp_path / "installed" / "demo"
    (installed_dir / "profiles").mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    # Put non-profiles entry 'legacy' BEFORE 'profiles/dev.toml' so naive single-pass
    # would assign 'profiles/dev.toml' to 'legacy' and then overwrite dst_to_src.
    (installed_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='prod'\n"
        "[config_profiles.files]\nlegacy='dev.toml'\nprod='profiles/dev.toml'\n",
        encoding="utf-8",
    )
    (installed_dir / "dev.toml").write_text("[feature]\nwhich='legacy'\n", encoding="utf-8")
    (installed_dir / "profiles" / "dev.toml").write_text("[feature]\nwhich='prod'\n", encoding="utf-8")

    state_config_dir = tmp_path / "state" / "config"
    data, dst_to_src = module._plan_copy_forward_from_installed(
        plugin_id="demo",
        manifest_path=manifest,
        state_config_dir=state_config_dir,
        op="test",
    )
    files_map = data["config_profiles"]["files"]  # type: ignore[index]
    assert files_map["prod"] == "profiles/dev.toml"
    assert files_map["legacy"] == "profiles/legacy.toml"
    assert len(dst_to_src) == 2
    assert tomllib.loads(
        dst_to_src[(state_config_dir / "profiles" / "dev.toml").resolve()].read_text(encoding="utf-8")
    ) == {"feature": {"which": "prod"}}
    assert tomllib.loads(
        dst_to_src[(state_config_dir / "profiles" / "legacy.toml").resolve()].read_text(encoding="utf-8")
    ) == {"feature": {"which": "legacy"}}
