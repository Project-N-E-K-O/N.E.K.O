from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from plugin.server.infrastructure import config_profiles
from plugin.server.infrastructure import config_profiles_write


@pytest.mark.plugin_unit
def test_config_profiles_reparse_check_ignores_cloud_placeholders_and_detects_links(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "profile.toml"
    target.write_text("[feature]\nx=1\n", encoding="utf-8")

    # Cloud Files placeholder (FILE_ATTRIBUTE_REPARSE_POINT=0x0400 with cloud tag) is NOT a symlink/junction.
    cloud_stat = SimpleNamespace(
        st_mode=0o100644,
        st_file_attributes=0x0400,
        st_reparse_tag=0x9000001A,
    )
    monkeypatch.setattr("plugin.utils.long_path.os.path.islink", lambda _p: False)
    monkeypatch.setattr("plugin.utils.long_path.os.path.isjunction", lambda _p: False, raising=False)
    monkeypatch.setattr(Path, "lstat", lambda _self: cloud_stat)
    monkeypatch.setattr("plugin.utils.long_path.os.lstat", lambda _p: cloud_stat)
    assert config_profiles.is_symlink_or_reparse_point(target) is False

    # Windows mount point (junction) reparse tag MUST return True.
    junction_stat = SimpleNamespace(
        st_mode=0o040755,
        st_file_attributes=0x0400,
        st_reparse_tag=0xA0000003,
    )
    monkeypatch.setattr(Path, "lstat", lambda _self: junction_stat)
    monkeypatch.setattr("plugin.utils.long_path.os.lstat", lambda _p: junction_stat)
    assert config_profiles.is_symlink_or_reparse_point(target) is True


@pytest.mark.plugin_unit
def test_copy_forward_sanitizes_unsafe_and_non_toml_profile_names_inside_profiles_dir(
    tmp_path: Path,
) -> None:
    installed_dir = tmp_path / "installed" / "demo"
    installed_dir.mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")

    # Non-.toml legacy files paired with traversal/separator profile names.
    (installed_dir / "legacy_a.cfg").write_text("[feature]\na=1\n", encoding="utf-8")
    (installed_dir / "legacy_b.json").write_text("[feature]\nb=2\n", encoding="utf-8")
    (installed_dir / "legacy_c.ini").write_text("[feature]\nc=3\n", encoding="utf-8")
    (installed_dir / "profiles.toml").write_text(
        "[config_profiles]\n"
        "active='../evil'\n"
        "[config_profiles.files]\n"
        "'../evil'='legacy_a.cfg'\n"
        "'nested/name'='legacy_b.json'\n"
        "'..'='legacy_c.ini'\n",
        encoding="utf-8",
    )

    state_config_dir = tmp_path / "state" / "config"
    profiles_root = (state_config_dir / "profiles").resolve(strict=False)
    data, dst_to_src = config_profiles_write._plan_copy_forward_from_installed(
        plugin_id="demo",
        manifest_path=manifest,
        state_config_dir=state_config_dir,
        op="migrate",
    )

    files_map = data["config_profiles"]["files"]  # type: ignore[index]
    assert len(dst_to_src) == 3
    for name, rel_path in files_map.items():
        assert isinstance(rel_path, str)
        assert rel_path.startswith("profiles/"), (name, rel_path)
        assert ".." not in Path(rel_path).parts, (name, rel_path)
    for dst_path in dst_to_src:
        rel_inside = dst_path.resolve(strict=False).relative_to(profiles_root)
        assert rel_inside.parts


@pytest.mark.plugin_unit
@pytest.mark.parametrize(
    "bad_rel",
    [
        "../plugin.toml",
        "profiles/../plugin.toml",
        "custom.toml",
        "profiles",
        "/etc/passwd",
        "profiles\\win.toml",
        "profiles/bad\x00.toml",
    ],
)
def test_resolve_contained_profile_dest_rejects_outside_profiles_dir(
    tmp_path: Path,
    bad_rel: str,
) -> None:
    state_config_dir = tmp_path / "state" / "config"
    state_config_dir.mkdir(parents=True)

    with pytest.raises(HTTPException) as exc_info:
        config_profiles_write._resolve_contained_profile_dest(
            bad_rel,
            state_config_dir,
            name="evil",
        )
    assert exc_info.value.status_code == 400


@pytest.mark.plugin_unit
def test_profile_write_helpers_reject_tampered_non_contained_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    installed_dir = tmp_path / "installed" / "demo"
    installed_dir.mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")

    state_config_dir = storage_root / "plugins" / "demo" / "config"
    state_config_dir.mkdir(parents=True)
    (state_config_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive='bad'\n[config_profiles.files]\nbad='../plugin.toml'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_profiles_write, "get_plugin_config_path", lambda _pid: manifest)

    with pytest.raises(HTTPException) as exc_update:
        config_profiles_write.update_profile_config(
            plugin_id="demo",
            profile_name="bad",
            updates={"feature": {"x": 1}},
        )
    assert exc_update.value.status_code == 400

    with pytest.raises(HTTPException) as exc_upsert:
        config_profiles_write.upsert_profile_config(
            plugin_id="demo",
            profile_name="bad",
            config={"feature": {"x": 1}},
            make_active=False,
        )
    assert exc_upsert.value.status_code == 400


@pytest.mark.plugin_unit
def test_profile_name_allows_internal_double_dots_and_rejects_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    installed_dir = tmp_path / "installed" / "demo"
    installed_dir.mkdir(parents=True)
    manifest = installed_dir / "plugin.toml"
    manifest.write_text("[plugin]\nid='demo'\nentry='demo:Plugin'\n", encoding="utf-8")
    monkeypatch.setattr(config_profiles_write, "get_plugin_config_path", lambda _pid: manifest)

    upserted = config_profiles_write.upsert_profile_config(
        plugin_id="demo",
        profile_name="v1..beta",
        config={"feature": {"x": 1}},
        make_active=True,
    )
    assert upserted["active_profile"] == "v1..beta"
    profile_file = storage_root / "plugins" / "demo" / "config" / "profiles" / "v1..beta.toml"
    assert profile_file.is_file()

    updated = config_profiles_write.update_profile_config(
        plugin_id="demo",
        profile_name="v1..beta",
        updates={"feature": {"y": 2}},
    )
    assert updated["config"] == {"feature": {"x": 1, "y": 2}}

    activated = config_profiles_write.set_active_profile(
        plugin_id="demo",
        profile_name="v1..beta",
    )
    assert activated["config_profiles"]["active"] == "v1..beta"

    deleted = config_profiles_write.delete_profile_config(
        plugin_id="demo",
        profile_name="v1..beta",
    )
    assert deleted["removed"] is True

    for bad_name in ("../outside", "..\\outside", "..", "."):
        with pytest.raises(HTTPException) as exc_up:
            config_profiles_write.upsert_profile_config(
                plugin_id="demo",
                profile_name=bad_name,
                config={"feature": {"x": 1}},
                make_active=False,
            )
        assert exc_up.value.status_code == 400
        with pytest.raises(HTTPException) as exc_upd:
            config_profiles_write.update_profile_config(
                plugin_id="demo",
                profile_name=bad_name,
                updates={"feature": {"x": 1}},
            )
        assert exc_upd.value.status_code == 400
        with pytest.raises(HTTPException) as exc_act:
            config_profiles_write.set_active_profile(
                plugin_id="demo",
                profile_name=bad_name,
            )
        assert exc_act.value.status_code == 400
        with pytest.raises(HTTPException) as exc_del:
            config_profiles_write.delete_profile_config(
                plugin_id="demo",
                profile_name=bad_name,
            )
        assert exc_del.value.status_code == 400
