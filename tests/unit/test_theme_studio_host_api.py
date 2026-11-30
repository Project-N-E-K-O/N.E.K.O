"""Host integration contracts of the built-in Theme Studio.

Covers the dispatch allow-list, the loader's palette document, browser-side
exports, the loopback guard split and schedule thread restart.
"""

import base64
import io
import json
import zipfile

import pytest

import theme_studio
from theme_studio import service as ts_service
from theme_studio.messages import MESSAGES_EN, msg


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(theme_studio, "_service", None)
    monkeypatch.setattr(theme_studio, "_service_started", False)
    monkeypatch.setattr(theme_studio, "_app_exiting", False)
    monkeypatch.setattr(theme_studio, "_data_dir_override", tmp_path / "data")
    service = theme_studio.startup_service()
    yield service
    theme_studio.shutdown_service()


@pytest.mark.unit
@pytest.mark.parametrize(
    "entry_id",
    ["shutdown", "startup", "startup_sync", "enable_file_logging", "studio_context", "_read_unlocked"],
)
def test_run_entry_refuses_unregistered_methods(studio, entry_id):
    result = theme_studio.run_entry_sync(entry_id, {})
    assert not result.ok
    assert str(result.error) == msg("core.unknownEntry", entry_id=entry_id)
    # The schedule thread must still be alive: ``shutdown`` was not reachable.
    assert studio._schedule_thread is not None and studio._schedule_thread.is_alive()


@pytest.mark.unit
def test_backend_messages_emit_structured_code_and_english_fallback(studio):
    result = theme_studio.run_entry_sync("nope", {})
    assert not result.ok
    assert str(result.error) == "Unknown Theme Studio action: nope"
    assert getattr(result.error, "error_code", None) == "core.unknownEntry"
    assert getattr(result.error, "error_params", None) == {"entry_id": "nope"}


@pytest.mark.unit
def test_run_route_emits_structured_error_code_and_params(studio):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers.cookies_login_router import verify_local_access
    from main_routers.theme_studio_router import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[verify_local_access] = lambda: None
    with TestClient(app) as client:
        response = client.post(
            "/api/theme_studio/run/nope",
            json={},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["error"] == "Unknown Theme Studio action: nope"
    assert body["error_code"] == "core.unknownEntry"
    assert body["error_params"] == {"entry_id": "nope"}


@pytest.mark.unit
def test_save_schedule_preserves_nested_localized_value_error_code(studio):
    (studio.data_dir / "schedule.json").write_text("[]", encoding="utf-8")
    result = theme_studio.run_entry_sync(
        "save_schedule",
        {"enabled": True, "zones": {"morning": "amber-dusk"}},
    )
    assert not result.ok
    assert getattr(result.error, "error_code", None) == "library.schedule.saveFailed"
    inner = (getattr(result.error, "error_params", None) or {}).get("error")
    assert isinstance(inner, dict) and inner.get("code") == "theme.schedule.notObject"


@pytest.mark.unit
def test_frontend_locales_cover_all_theme_studio_backend_and_material_keys():
    import re
    from pathlib import Path

    from theme_studio import materials as ts_materials

    root = Path(__file__).resolve().parents[2]
    locales_dir = root / "static" / "locales"
    langs = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
    en_placeholder = re.compile(r"(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)\}(?!\})")
    i18next_placeholder = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
    share_card_draw_keys = {
        "shareCard.accent",
        "shareCard.assistant",
        "shareCard.base",
        "shareCard.counts",
        "shareCard.noMaterial",
        "shareCard.panel",
        "shareCard.rim",
        "shareCard.title",
        "shareCard.user",
    }

    def lookup(tree: dict, dotted: str):
        cur = tree
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    for lang in langs:
        data = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        ts_bundle = data["themeStudio"]
        for msg_id, en_template in MESSAGES_EN.items():
            if msg_id in share_card_draw_keys:
                target = lookup(ts_bundle, msg_id)
            else:
                target = lookup(ts_bundle["backend"], msg_id)
            assert isinstance(target, str) and target.strip(), (lang, msg_id)
            assert sorted(i18next_placeholder.findall(target)) == sorted(en_placeholder.findall(en_template)), (
                lang,
                msg_id,
            )

        mat = ts_bundle["materials"]
        for preset_id in ts_materials.PRESET_LABELS:
            assert isinstance(mat["preset"].get(preset_id), str) and mat["preset"][preset_id].strip(), (lang, preset_id)
        for key in ts_materials.QUALITY_LABELS:
            assert isinstance(mat["quality"].get(key), str) and mat["quality"][key].strip(), (lang, key)
        for key in ts_materials.SECTION_LABELS:
            assert isinstance(mat["section"].get(key), str) and mat["section"][key].strip(), (lang, key)
        for key in ts_materials.COMPONENT_LABELS:
            assert isinstance(mat["component"].get(key), str) and mat["component"][key].strip(), (lang, key)
        for param in ts_materials.PARAMS:
            entry = mat["param"].get(param.key)
            assert isinstance(entry, dict) and isinstance(entry.get("label"), str) and entry["label"].strip(), (
                lang,
                param.key,
            )


@pytest.mark.unit
def test_apply_saved_theme_entry_accepts_panel_id_argument(studio):
    result = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk"})
    assert result.ok, result.error
    assert result.value["applied"] is True


@pytest.mark.unit
def test_theme_document_carries_compiled_material_vars(studio):
    result = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk-material"})
    assert result.ok, result.error
    assert result.value["material_enabled"] is True

    document = theme_studio.get_theme_document()
    assert document["material_vars"]["light"], "loader would never see materials"
    assert document["material_attrs"]


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["zip", "json", "library"])
def test_export_to_file_returns_bytes_without_writing_user_dirs(studio, kind):
    # The default palette is empty; start from a built-in theme so there is something to export.
    seeded = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk"})
    assert seeded.ok, seeded.error
    if kind == "library":
        saved = theme_studio.run_entry_sync("save_theme", {"name": "樱花雾"})
        assert saved.ok, saved.error
    else:
        renamed = theme_studio.run_entry_sync("apply_theme", {"name": "樱花雾"})
        assert renamed.ok, renamed.error

    result = theme_studio.run_entry_sync("export_to_file", {"kind": kind, "target": "desktop"})
    assert result.ok, result.error
    payload = base64.b64decode(result.value["data"])
    assert len(payload) == result.value["bytes"]
    assert result.value["filename"].endswith(".json" if kind == "json" else ".zip")
    assert "path" not in result.value
    if kind != "json":
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            assert archive.namelist()
    assert not (studio.data_dir / "exports").exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw", "suffix"),
    [("a" * 38 + ".json", ".json"), ("樱花雾" * 20 + ".zip", ".zip"), ("plain-name", "")],
)
def test_download_filename_keeps_extension_when_truncating(raw, suffix):
    name = ts_service.ThemeStudioService._download_filename(raw)
    assert name.endswith(suffix)
    assert len(name) <= 40 + len(suffix)


@pytest.mark.unit
def test_read_only_endpoints_are_open_but_run_stays_loopback_only(studio):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers.theme_studio_router import router

    app = FastAPI()
    app.include_router(router)
    # TestClient's peer is "testclient", i.e. not a direct loopback request.
    with TestClient(app) as client:
        palette = client.get("/api/theme_studio/theme.json")
        assert palette.status_code == 200
        assert palette.headers["cache-control"].startswith("no-store")
        assert "material_vars" in palette.json()
        assert client.get("/api/theme_studio/presets/amber-dusk.json").status_code == 200
        assert client.post("/api/theme_studio/run/get_theme", json={}).status_code == 403
        assert client.get("/api/theme_studio/exports/x.zip").status_code == 404


@pytest.mark.unit
def test_run_rejects_cross_site_and_non_json_mutations(studio):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers.cookies_login_router import verify_local_access
    from main_routers.theme_studio_router import router

    app = FastAPI()
    app.include_router(router)
    # Simulate a loopback peer: the CSRF guard must hold even then.
    app.dependency_overrides[verify_local_access] = lambda: None
    with TestClient(app) as client:
        bodyless = client.post("/api/theme_studio/run/reset_theme")
        assert bodyless.status_code == 415
        cross_site = client.post(
            "/api/theme_studio/run/reset_theme",
            json={},
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert cross_site.status_code == 403
        same_origin = client.post(
            "/api/theme_studio/run/get_theme",
            json={},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert same_origin.status_code == 200
        assert same_origin.json()["ok"] is True


@pytest.mark.unit
@pytest.mark.parametrize("animation", [{"animation": False}, {"reducedMotion": True}])
def test_motion_switches_stop_drift_animation(animation):
    from theme_studio import materials as ts_materials

    raw = ts_materials.default_materials()
    raw["enabled"] = True
    raw.setdefault("animation", {}).update(animation)
    clean, _warnings = ts_materials.normalize_materials(raw)
    light, dark = ts_materials.compile_materials(clean)
    assert light["--nts-mt-anim"] == "none"
    assert dark["--nts-mt-anim"] == "none"


@pytest.mark.unit
def test_reset_theme_keeps_saved_material_presets(studio):
    from theme_studio import materials as ts_materials

    saved = theme_studio.run_entry_sync(
        "save_material_preset",
        {"name": "my-glass", "materials": ts_materials.default_materials()},
    )
    assert saved.ok, saved.error
    before = theme_studio.run_entry_sync("get_theme", {}).value["materials"]["custom_presets"]
    assert before, "precondition: a custom preset was stored"

    reset = theme_studio.run_entry_sync("reset_theme", {})
    assert reset.ok, reset.error
    after = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    assert set(after["custom_presets"]) == set(before)
    assert after["enabled"] is False


@pytest.mark.unit
def test_import_with_materials_keeps_saved_material_presets(studio):
    import json

    from theme_studio import materials as ts_materials

    saved = theme_studio.run_entry_sync(
        "save_material_preset",
        {"name": "my-glass", "materials": ts_materials.default_materials()},
    )
    assert saved.ok, saved.error
    incoming = ts_materials.default_materials()
    incoming["enabled"] = True
    payload = json.dumps({"vars": {"--nts-accent": "#ff8800"}, "materials": incoming})

    imported = theme_studio.run_entry_sync("import_theme", {"payload": payload})
    assert imported.ok, imported.error
    after = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    assert "my-glass" in after["custom_presets"]
    assert after["enabled"] is True


@pytest.mark.unit
def test_color_only_library_entry_does_not_reset_current_materials(studio):
    from theme_studio import materials as ts_materials

    current = ts_materials.default_materials()
    current["enabled"] = True
    applied = theme_studio.run_entry_sync("apply_theme", {"materials": current})
    assert applied.ok, applied.error

    record = studio._save_library_item(
        name="colors-only", vars_map={"--nts-accent": "#3366ff"}, dark_map={}, materials=None
    )
    assert "materials" not in record

    switched = theme_studio.run_entry_sync("apply_saved_theme", {"id": record["id"]})
    assert switched.ok, switched.error
    assert switched.value["material_enabled"] is True
    assert theme_studio.run_entry_sync("get_theme", {}).value["materials"]["enabled"] is True


@pytest.mark.unit
def test_shared_theme_with_materials_off_turns_recipient_materials_off(studio):
    exported = theme_studio.run_entry_sync("export_theme_archive", {"id": "amber-dusk"})
    assert exported.ok, exported.error
    imported = theme_studio.run_entry_sync(
        "import_theme_archive", {"filename": "amber-dusk.zip", "data": exported.value["data"]}
    )
    assert imported.ok, imported.error
    theme_id = imported.value["theme"]["id"]

    # The recipient currently has materials on.
    on = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk-material"})
    assert on.ok and on.value["material_enabled"] is True

    applied = theme_studio.run_entry_sync("apply_saved_theme", {"id": theme_id})
    assert applied.ok, applied.error
    assert applied.value["material_enabled"] is False


@pytest.mark.unit
def test_copied_theme_json_with_materials_off_turns_recipient_materials_off(studio):
    copied = theme_studio.run_entry_sync("theme_json", {"id": "amber-dusk"})
    assert copied.ok, copied.error
    assert json.loads(copied.value["payload"])["materials"] == {"enabled": False}

    on = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk-material"})
    assert on.ok and on.value["material_enabled"] is True
    tuned = theme_studio.run_entry_sync("get_theme", {}).value["materials"]

    imported = theme_studio.run_entry_sync("import_theme", {"payload": copied.value["payload"]})
    assert imported.ok, imported.error
    after = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    assert after["enabled"] is False
    # Only the switch is applied; the recipient's tuned material settings stay.
    assert after.get("preset") == tuned.get("preset")


@pytest.mark.unit
def test_builtin_material_badges_emit_stable_quality_ids_and_english_fallback(studio):
    from theme_studio import materials as ts_materials

    listed = theme_studio.run_entry_sync("list_themes", {})
    assert listed.ok, listed.error
    item = next(t for t in listed.value["themes"] if t["id"] == "amber-dusk-material")
    quality = item["material"]["quality"]
    assert quality in ts_materials.QUALITY_LABELS
    assert item["material"]["quality_label"] == ts_materials.QUALITY_LABELS[quality]


@pytest.mark.unit
def test_daily_schedule_applies_again_on_the_next_day(tmp_path):
    import json
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    (studio.data_dir / "schedule.json").write_text(
        json.dumps({"schema": 2, "enabled": True, "zones": {"morning": "amber-dusk"}}),
        encoding="utf-8",
    )
    clock = {"now": datetime(2026, 11, 23, 8, 0)}  # Monday morning
    studio._now = lambda: clock["now"]

    assert studio._schedule_tick()["action"] == "applied"
    clock["now"] = datetime(2026, 11, 23, 9, 30)
    assert studio._schedule_tick()["action"] == "unchanged"
    clock["now"] = datetime(2026, 11, 24, 8, 0)  # Tuesday morning
    assert studio._schedule_tick()["action"] == "applied"


@pytest.mark.unit
def test_legacy_schedule_without_date_applies_again_the_next_day(tmp_path):
    import json
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    # Written by a build before last_date existed: Monday morning already applied.
    (studio.data_dir / "schedule.json").write_text(
        json.dumps({
            "schema": 2,
            "enabled": True,
            "zones": {"morning": "amber-dusk"},
            "last_zone": "morning",
            "last_theme": "amber-dusk",
            "last_day_kind": "weekday",
        }),
        encoding="utf-8",
    )
    clock = {"now": datetime(2026, 11, 23, 8, 0)}
    studio._now = lambda: clock["now"]

    assert studio._schedule_tick()["action"] == "unchanged"
    clock["now"] = datetime(2026, 11, 24, 8, 0)
    assert studio._schedule_tick()["action"] == "applied"


@pytest.mark.unit
def test_reset_theme_refuses_when_theme_file_is_temporarily_unreadable(studio, monkeypatch):
    path_type = type(studio.theme_path)
    real_read_bytes = path_type.read_bytes

    def locked(self):
        if self == studio.theme_path:
            raise PermissionError("in use")
        return real_read_bytes(self)

    monkeypatch.setattr(path_type, "read_bytes", locked)
    result = theme_studio.run_entry_sync("reset_theme", {})
    assert not result.ok
    assert str(result.error) == msg("theme.reset.themeJsonUnreadable")


@pytest.mark.unit
def test_stamp_update_skips_when_schedule_cannot_be_read(tmp_path, monkeypatch):
    import json

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    path = studio.data_dir / "schedule.json"
    original = {"schema": 2, "enabled": True, "zones": {"morning": "amber-dusk"}}
    path.write_text(json.dumps(original), encoding="utf-8")

    path_type = type(path)
    real_read_text = path_type.read_text

    def flaky(self, *args, **kwargs):
        if self == path:
            raise PermissionError("in use")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", flaky)
    studio._update_schedule_stamp(last_zone="morning")
    monkeypatch.setattr(path_type, "read_text", real_read_text)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["enabled"] is True
    assert saved["zones"]["morning"] == "amber-dusk"
    assert "last_zone" not in saved


@pytest.mark.unit
@pytest.mark.parametrize("failure", ["unreadable", "malformed", "not-an-object"])
async def test_save_schedule_preserves_weekend_table_when_prior_config_cannot_be_read(tmp_path, monkeypatch, failure):
    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    path = studio.data_dir / "schedule.json"
    original = {
        "enabled": False,
        "zones": {"day": "amber-dusk"},
        "weekend_zones": {"night": "deleted-weekend-theme", "day": "amber-dusk-material"},
    }
    documents = {"unreadable": json.dumps(original), "malformed": "{", "not-an-object": "[]"}
    path.write_text(documents[failure], encoding="utf-8")
    before = path.read_bytes()
    real_read_text = type(path).read_text

    def read_text(target, *args, **kwargs):
        if target == path:
            raise PermissionError("in use")
        return real_read_text(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        if failure == "unreadable":
            patch.setattr(type(path), "read_text", read_text)
        result = await studio.save_schedule(enabled=False, zones={"night": "amber-dusk"})
    assert not result.ok
    assert path.read_bytes() == before

    path.write_text(json.dumps(original), encoding="utf-8")
    result = await studio.save_schedule(enabled=False, zones={"night": "amber-dusk"})
    assert result.ok, result.error
    saved = json.loads(path.read_bytes())
    assert saved["zones"]["night"] == "amber-dusk"
    assert saved["weekend_zones"]["day"] == "amber-dusk-material"
    assert saved["weekend_zones"]["night"] == "deleted-weekend-theme"
    assert result.value["stale"] == [{"day_kind": "weekend", "zone": "night", "theme_id": "deleted-weekend-theme"}]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("day", "enabled", "weekend_zones", "expected"),
    [
        (30, True, {"day": "amber-dusk-material"}, "amber-dusk"),
        (28, True, {"day": "amber-dusk-material"}, "amber-dusk-material"),
        (28, True, {}, "amber-dusk"),
        (28, True, {"night": "amber-dusk-material"}, ""),
        (28, False, {"day": "amber-dusk-material"}, "amber-dusk-material"),
    ],
)
async def test_save_and_get_schedule_share_current_slot(tmp_path, day, enabled, weekend_zones, expected):
    from datetime import datetime
    from unittest.mock import Mock

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    stamp = datetime(2026, 11, day, 13)
    studio._now = Mock(return_value=stamp)
    saved = await studio.save_schedule(enabled=enabled, zones={"day": "amber-dusk"}, weekend_zones=weekend_zones)

    assert saved.ok, saved.error
    studio._now.assert_called_once_with()
    slot = saved.value["now"]
    assert slot == {
        "zone": "day",
        "hour": 13,
        "day_kind": "weekend" if day == 28 else "weekday",
        "weekend": day == 28,
        "theme_id": expected,
    }
    applied = saved.value["applied"]
    if enabled and expected:
        assert (applied["action"], applied["theme_id"]) == ("applied", expected)
    elif enabled:
        assert applied["action"] == "unset"
    else:
        assert applied is None
    loaded = await studio.get_schedule()
    assert loaded.ok, loaded.error
    assert loaded.value["now"] == slot


@pytest.mark.unit
def test_stale_tick_does_not_apply_a_theme_the_schedule_no_longer_wants(tmp_path, monkeypatch):
    import json
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    (studio.data_dir / "schedule.json").write_text(
        json.dumps({"schema": 2, "enabled": True, "zones": {"morning": "amber-dusk"}}),
        encoding="utf-8",
    )
    studio._now = lambda: datetime(2026, 11, 23, 8, 0)

    real_read = studio._read_schedule
    calls = {"n": 0}

    def read_then_change(**kwargs):
        calls["n"] += 1
        result = real_read(**kwargs)
        if calls["n"] > 1:
            # The user re-picked the morning theme while the tick was running.
            result["zones"] = dict(result["zones"], morning="graphite")
        return result

    monkeypatch.setattr(studio, "_read_schedule", read_then_change)
    applied = []
    monkeypatch.setattr(studio, "_apply_theme_record", lambda theme_id: applied.append(theme_id) or {})

    assert studio._schedule_tick()["action"] == "superseded"
    assert applied == []


@pytest.mark.unit
def test_night_zone_occurrence_belongs_to_the_day_it_started():
    from datetime import datetime

    monday_late = ts_service._zone_occurrence_date(datetime(2026, 11, 23, 23, 0), "night")
    tuesday_early = ts_service._zone_occurrence_date(datetime(2026, 11, 24, 1, 0), "night")
    assert monday_late == tuesday_early == "2026-11-23"
    assert ts_service._zone_occurrence_date(datetime(2026, 11, 24, 8, 0), "morning") == "2026-11-24"


@pytest.mark.unit
@pytest.mark.parametrize("start_day", [27, 29])  # Friday and Sunday.
@pytest.mark.parametrize("weekend_theme", ["", "amber-dusk-material"])
def test_night_schedule_at_weekend_midnight(tmp_path, start_day, weekend_theme):
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    (studio.data_dir / "schedule.json").write_text(
        json.dumps({
            "enabled": True,
            "zones": {"night": "amber-dusk"},
            "weekend_zones": {"night": weekend_theme},
        }),
        encoding="utf-8",
    )
    studio._now = lambda: datetime(2026, 11, start_day, 23, 59)
    first = studio._schedule_tick()
    assert first["action"] == "applied"
    studio._apply_and_store(vars_in={"--nts-accent": "#ff00aa"})
    before = studio.theme_path.read_bytes()

    studio._now = lambda: datetime(2026, 11, start_day + 1, 0, 1)
    after_midnight = studio._schedule_tick()
    if weekend_theme:
        assert after_midnight["action"] == "applied"
        assert after_midnight["theme_id"] != first["theme_id"]
    else:
        assert after_midnight["action"] == "unchanged"
        assert studio.theme_path.read_bytes() == before


@pytest.mark.unit
def test_huge_integer_material_value_falls_back_instead_of_raising():
    from theme_studio import materials as ts_materials

    raw = ts_materials.default_materials()
    raw["global"]["opacity"] = 10**400
    clean, warnings = ts_materials.normalize_materials(raw)
    assert clean["global"]["opacity"] == ts_materials.default_materials()["global"]["opacity"]
    assert warnings


@pytest.mark.unit
def test_schedule_thread_restarts_after_shutdown(studio):
    first = studio._schedule_thread
    assert first is not None and first.is_alive()

    theme_studio.shutdown_service()
    first.join(timeout=5)
    assert not first.is_alive()

    restarted = theme_studio.startup_service()
    assert restarted is studio
    assert studio._schedule_thread is not first
    assert studio._schedule_thread.is_alive()


@pytest.mark.unit
def test_shutdown_stops_schedule_thread_and_waits_for_running_entry(studio):
    import threading
    import time

    worker = studio._schedule_thread
    assert worker is not None and worker.is_alive()

    # An entry still writing when shutdown starts: shutdown must wait for it.
    theme_studio._ENTRY_LOCK.acquire()
    threading.Timer(0.3, theme_studio._ENTRY_LOCK.release).start()
    started = time.monotonic()
    assert theme_studio.shutdown_service(3.0) is True
    assert time.monotonic() - started >= 0.25
    assert not worker.is_alive()
    assert theme_studio.service_started() is False


@pytest.mark.unit
def test_shutdown_gives_up_after_its_timeout(studio):
    import time

    theme_studio._ENTRY_LOCK.acquire()
    try:
        started = time.monotonic()
        assert theme_studio.shutdown_service(0.2) is False
        assert time.monotonic() - started < 2.0
    finally:
        theme_studio._ENTRY_LOCK.release()


@pytest.mark.unit
def test_requests_during_app_exit_do_not_restart_the_schedule_thread(studio):
    worker = studio._schedule_thread
    assert theme_studio.shutdown_service(3.0, final=True) is True
    worker.join(timeout=5)

    # A late request while the app exits still gets a working service ...
    result = theme_studio.run_entry_sync("get_theme", {})
    assert result.ok, result.error
    # ... but the schedule thread stays stopped.
    assert theme_studio.service_started() is False
    assert studio._schedule_thread is worker and not worker.is_alive()


@pytest.mark.unit
def test_startup_racing_with_exit_cannot_start_the_schedule_thread(tmp_path, monkeypatch):
    """A startup still running when the exit hook gave up waiting for the lock."""
    monkeypatch.setattr(theme_studio, "_service", None)
    monkeypatch.setattr(theme_studio, "_service_started", False)
    monkeypatch.setattr(theme_studio, "_app_exiting", False)
    monkeypatch.setattr(theme_studio, "_data_dir_override", tmp_path / "data")
    service = theme_studio.get_service()

    monkeypatch.setattr(theme_studio, "_app_exiting", True)
    # This is the step startup_sync() would reach after shutdown already ran.
    service._start_schedule_worker()
    assert service._schedule_thread is None


@pytest.mark.unit
def test_main_server_shutdown_hook_calls_theme_studio():
    import inspect

    from app.main_server import on_shutdown

    source = inspect.getsource(on_shutdown)
    assert "shutdown_service_async" in source
    assert 'what="theme studio shutdown"' in source


def _library_backup_zip(themes):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, doc in themes.items():
            archive.writestr(f"themes/{name}.json", json.dumps(doc))
    return base64.b64encode(buffer.getvalue()).decode("ascii")


@pytest.mark.unit
def test_library_restore_keeps_absent_and_switch_only_materials(studio):
    data = _library_backup_zip({
        "colors-only": {"name": "colors-only", "vars": {"--nts-accent": "#3366ff"}, "dark_vars": {}},
        "switch-only": {
            "name": "switch-only",
            "vars": {"--nts-accent": "#3366ff"},
            "dark_vars": {},
            "materials": {"enabled": False},
        },
    })
    result = theme_studio.run_entry_sync("import_library", {"data": data})
    assert result.ok, result.error
    records = {}
    for summary in result.value["themes"]:
        path = studio._library_dir() / f"{summary['id']}.json"
        records[summary["name"]] = json.loads(path.read_text(encoding="utf-8"))
    assert "materials" not in records["colors-only"]
    assert records["switch-only"]["materials"] == {"enabled": False}


@pytest.mark.unit
def test_library_backup_reports_images_it_could_not_pack(studio, monkeypatch):
    gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
    filename = studio._save_background_bytes(gif)
    studio._save_library_item(
        name="with-image",
        vars_map={"--nts-chat-bg-image": f'url("{studio._background_url(filename)}")'},
        dark_map={},
    )
    real_write = zipfile.ZipFile.write

    def locked(self, path, arcname=None, *args, **kwargs):
        if str(arcname or "").startswith("images/"):
            raise PermissionError("locked")
        return real_write(self, path, arcname, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", locked)
    result = theme_studio.run_entry_sync("export_to_file", {"kind": "library"})
    assert result.ok, result.error
    assert result.value["skipped_images"] == 1


@pytest.mark.unit
def test_json_download_of_a_disabled_current_theme_stays_disabled(studio):
    import json

    seeded = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk"})
    assert seeded.ok, seeded.error
    off = theme_studio.run_entry_sync("apply_theme", {"enabled": False})
    assert off.ok, off.error

    result = theme_studio.run_entry_sync("export_to_file", {"kind": "json"})
    assert result.ok, result.error
    doc = json.loads(base64.b64decode(result.value["data"]).decode("utf-8"))
    assert doc["enabled"] is False


@pytest.mark.unit
def test_json_download_keeps_a_switch_only_materials_patch(studio):
    import json

    result = theme_studio.run_entry_sync("export_to_file", {"kind": "json", "theme_id": "amber-dusk"})
    assert result.ok, result.error
    payload = base64.b64decode(result.value["data"]).decode("utf-8")
    assert json.loads(payload)["materials"] == {"enabled": False}

    on = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk-material"})
    assert on.ok and on.value["material_enabled"] is True
    tuned = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    imported = theme_studio.run_entry_sync("import_theme", {"payload": payload})
    assert imported.ok, imported.error
    after = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    assert after["enabled"] is False
    assert after.get("preset") == tuned.get("preset")


@pytest.mark.unit
def test_library_backup_reports_backgrounds_deleted_before_the_backup(studio):
    gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
    filename = studio._save_background_bytes(gif)
    studio._save_library_item(
        name="with-image",
        vars_map={"--nts-chat-bg-image": f'url("{studio._background_url(filename)}")'},
        dark_map={},
    )
    (studio._backgrounds_dir() / filename).unlink()

    result = theme_studio.run_entry_sync("export_to_file", {"kind": "library"})
    assert result.ok, result.error
    assert result.value["skipped_images"] == 1


@pytest.mark.unit
def test_library_backup_uses_the_file_name_as_theme_id(studio):
    library = studio._library_dir()
    library.mkdir(parents=True, exist_ok=True)
    (library / "copied-entry.json").write_text(
        json.dumps({
            "id": "original-entry",
            "name": "copy",
            "vars": {"--nts-accent": "#3366ff"},
            "dark_vars": {},
        }),
        encoding="utf-8",
    )
    _, data, count = studio._build_library_archive()
    assert count == 1
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert "themes/copied-entry.json" in archive.namelist()
        doc = json.loads(archive.read("themes/copied-entry.json").decode("utf-8"))
    assert doc["id"] == "copied-entry"


@pytest.mark.unit
def test_import_with_materials_off_as_string_does_not_wipe_palette(studio):
    seeded = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk"})
    assert seeded.ok, seeded.error
    before = theme_studio.run_entry_sync("get_theme", {}).value["vars"]
    assert before, "precondition: the palette has colors"

    payload = json.dumps({"vars": {}, "materials": {"enabled": "false"}})
    result = theme_studio.run_entry_sync("import_theme", {"payload": payload})
    assert not result.ok
    assert theme_studio.run_entry_sync("get_theme", {}).value["vars"] == before


@pytest.mark.unit
def test_apply_counts_a_cleared_variable_as_written(studio):
    seeded = theme_studio.run_entry_sync("apply_theme", {"vars": {"--nts-accent": "#3366ff"}})
    assert seeded.ok, seeded.error

    result = theme_studio.run_entry_sync(
        "apply_theme", {"vars": {"--nts-accent": None, "--nts-nope-var": "#ffffff"}}
    )
    assert result.ok, result.error
    assert result.value["rejected"]
    assert "--nts-accent" not in theme_studio.run_entry_sync("get_theme", {}).value["vars"]


@pytest.mark.unit
@pytest.mark.parametrize("name", ["frosted", "Frosted Glass", "CUSTOM", "磨砂玻璃", "すりガラス", "Матовое стекло"])
def test_material_preset_refuses_built_in_names(studio, name):
    from theme_studio import materials as ts_materials

    result = theme_studio.run_entry_sync(
        "save_material_preset", {"name": name, "materials": ts_materials.default_materials()}
    )
    assert not result.ok
    assert str(result.error) == msg("theme.preset.nameReserved", name=name)


@pytest.mark.unit
def test_localized_text_survives_deepcopy_and_pickle():
    import copy
    import pickle

    original = msg("core.unknownEntry", entry_id="nope")
    copied = copy.deepcopy(original)
    unpickled = pickle.loads(pickle.dumps(original))
    for clone in (copied, unpickled):
        assert str(clone) == str(original)
        assert clone.code == "core.unknownEntry"
        assert clone.params == {"entry_id": "nope"}


@pytest.mark.unit
def test_stale_schedule_tick_does_not_apply_after_disable(tmp_path):
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    # On disk the user has already disabled the schedule ...
    (studio.data_dir / "schedule.json").write_text(
        json.dumps({"schema": 2, "enabled": False, "zones": {"morning": "amber-dusk"}}),
        encoding="utf-8",
    )
    studio._now = lambda: datetime(2026, 11, 23, 8, 0)
    real_read = studio._read_schedule
    calls = {"count": 0}

    def read_schedule(**kwargs):
        calls["count"] += 1
        schedule = real_read(**kwargs)
        if calls["count"] == 1:
            # ... but the tick's unlocked snapshot was taken just before that.
            schedule = dict(schedule, enabled=True)
        return schedule

    applied = []
    studio._read_schedule = read_schedule
    studio._apply_theme_record = lambda theme_id: applied.append(theme_id) or {}

    assert studio._schedule_tick()["action"] == "disabled"
    assert applied == []


@pytest.mark.unit
def test_delayed_schedule_tick_rechecks_fresh_stamp_under_lock(tmp_path):
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()
    # On disk a concurrent forced save_schedule() tick already applied this slot and wrote last_* stamps.
    (studio.data_dir / "schedule.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "enabled": True,
                "zones": {"morning": "amber-dusk"},
                "last_zone": "morning",
                "last_day_kind": "weekday",
                "last_theme": "amber-dusk",
                "last_date": "2026-11-23",
            }
        ),
        encoding="utf-8",
    )
    studio._now = lambda: datetime(2026, 11, 23, 8, 0)
    real_read = studio._read_schedule
    calls = {"count": 0}

    def read_schedule(**kwargs):
        calls["count"] += 1
        schedule = real_read(**kwargs)
        if calls["count"] == 1:
            # Delayed background tick captured an unlocked snapshot before the forced tick finished.
            schedule = {
                k: v
                for k, v in schedule.items()
                if k not in {"last_zone", "last_day_kind", "last_theme", "last_date"}
            }
        return schedule

    applied = []
    studio._read_schedule = read_schedule
    studio._apply_theme_record = lambda theme_id: applied.append(theme_id) or {}

    result = studio._schedule_tick()
    assert result == {
        "action": "unchanged",
        "zone": "morning",
        "day_kind": "weekday",
        "theme_id": "amber-dusk",
    }
    assert applied == []

    # An explicit forced tick still applies even when the stamp already matches.
    forced = studio._schedule_tick(force=True)
    assert forced["action"] == "applied"
    assert applied == ["amber-dusk"]


@pytest.mark.unit
def test_save_material_preset_holds_write_lock_across_read_and_apply(tmp_path):
    import asyncio
    import threading
    from theme_studio import materials as ts_materials

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()

    initial_mat = ts_materials.default_materials()
    initial_mat["enabled"] = True
    initial_mat["global"]["blur"] = 18
    studio._apply_and_store(name="Initial", materials_in=initial_mat)

    scheduled_mat = ts_materials.default_materials()
    scheduled_mat["enabled"] = True
    scheduled_mat["global"]["blur"] = 37

    real_read = studio._read_unlocked
    save_read_entered = threading.Event()
    allow_save_continue = threading.Event()
    sched_started = threading.Event()
    sched_done = threading.Event()
    first_call = {"done": False}
    save_holder = {}
    sched_error = []

    def gated_read(*args, **kwargs):
        result = real_read(*args, **kwargs)
        if not first_call["done"]:
            first_call["done"] = True
            save_read_entered.set()
            assert allow_save_continue.wait(timeout=5)
        return result

    studio._read_unlocked = gated_read

    def run_save():
        save_holder["result"] = asyncio.run(studio.save_material_preset(name="SavedA"))

    def run_scheduled_switch():
        sched_started.set()
        try:
            studio._apply_and_store(
                name="Scheduled",
                vars_in={"--nts-accent": "#ff00aa"},
                materials_in=scheduled_mat,
            )
        except Exception as exc:  # noqa: BLE001
            sched_error.append(exc)
        finally:
            sched_done.set()

    t_save = threading.Thread(target=run_save)
    t_save.start()
    assert save_read_entered.wait(timeout=5)

    # Another thread must not be able to acquire _WRITE_LOCK between the read and write.
    acquired = ts_service._WRITE_LOCK.acquire(blocking=False)
    if acquired:
        ts_service._WRITE_LOCK.release()
    assert not acquired, "save_material_preset must hold _WRITE_LOCK across snapshot read and write"

    t_sched = threading.Thread(target=run_scheduled_switch)
    t_sched.start()
    assert sched_started.wait(timeout=5)
    assert not sched_done.is_set()

    allow_save_continue.set()
    t_save.join(timeout=5)
    t_sched.join(timeout=5)
    assert not t_save.is_alive()
    assert not t_sched.is_alive()
    assert sched_error == []
    assert save_holder["result"].ok
    assert save_holder["result"].value["materials"]["custom_presets"]["SavedA"]["global"]["blur"] == 18

    final = real_read(strict=True)
    assert final["name"] == "Scheduled"
    assert final["materials"]["global"]["blur"] == 37
    assert final["materials"]["custom_presets"]["SavedA"]["global"]["blur"] == 18


def _rgba_parts(value):
    body = value[value.index("(") + 1 : value.rindex(")")]
    return [float(part) for part in body.split(",")]


@pytest.mark.unit
def test_bad_rgba_alpha_only_resets_that_color():
    from theme_studio import materials as ts_materials

    raw = ts_materials.default_materials()
    raw["global"]["tint"] = "rgba(1, 2, 3, 1.2.3)"
    raw["lighting"]["edgeColor"] = "#123456"
    clean, warnings = ts_materials.normalize_materials(raw)
    assert clean["global"]["tint"] == ts_materials.PARAM_BY_KEY["tint"].default
    assert clean["lighting"]["edgeColor"] == "#123456"
    assert warnings


@pytest.mark.unit
def test_dark_tint_mix_keeps_the_input_alpha():
    from theme_studio import materials as ts_materials

    def dark_bg_alpha(tint):
        raw = ts_materials.default_materials()
        raw["global"]["tint"] = tint
        clean, _warnings = ts_materials.normalize_materials(raw)
        return _rgba_parts(ts_materials.compile_materials(clean)[1]["--nts-mt-bg"])[3]

    opaque = dark_bg_alpha("rgba(255, 255, 255, 1)")
    half = dark_bg_alpha("rgba(255, 255, 255, 0.5)")
    assert abs(half - opaque / 2) < 0.002


@pytest.mark.unit
def test_component_opacity_uses_the_dark_tint_in_dark_mode():
    from theme_studio import materials as ts_materials

    raw = ts_materials.default_materials()
    # Same opacity as the global one, so the component background must equal the global one.
    raw["components"] = {"chat": {"mode": "custom", "opacity": raw["global"]["opacity"]}}
    clean, _warnings = ts_materials.normalize_materials(raw)
    light, dark = ts_materials.compile_materials(clean)
    assert light["--nts-mt-c-bg-chat"] == light["--nts-mt-bg"]
    assert dark["--nts-mt-c-bg-chat"] == dark["--nts-mt-bg"]


@pytest.mark.unit
def test_component_preset_spec_matches_supported_presets_and_legacy_values_keep_their_effect(studio):
    from theme_studio import materials as ts_materials

    spec = theme_studio.run_entry_sync("material_spec", {}).value
    assert spec["component_preset_ids"] == list(ts_materials.PRESETS)
    assert "custom" in spec["presets"]
    assert "custom" not in spec["component_preset_ids"]

    raw = ts_materials.default_materials()
    raw["components"] = {
        "input": {"mode": "preset", "preset": "custom"},
        "dialog": {"mode": "preset", "preset": "legacy", "blur": 17},
        "topbar": {"mode": "preset", "preset": "clear"},
    }
    clean, _warnings = ts_materials.normalize_materials(raw)
    assert clean["components"] == {
        "dialog": {"mode": "custom", "blur": 17},
        "topbar": {"mode": "preset", "preset": "clear"},
    }
    light, dark = ts_materials.compile_materials(clean)
    for variables in (light, dark):
        assert "--nts-mt-c-blur-input" not in variables
        assert variables["--nts-mt-c-blur-dialog"] == "17px"
        assert variables["--nts-mt-c-blur-topbar"] == "12px"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("keyword", "rgb"), [("white", [255, 255, 255]), ("Black", [0, 0, 0]), ("transparent", [0, 0, 0])]
)
def test_color_keywords_that_validate_also_compile(keyword, rgb):
    from theme_studio import materials as ts_materials

    raw = ts_materials.default_materials()
    raw["lighting"]["edgeColor"] = keyword
    clean, warnings = ts_materials.normalize_materials(raw)
    assert clean["lighting"]["edgeColor"] == keyword
    assert not warnings
    parts = _rgba_parts(ts_materials.compile_materials(clean)[0]["--nts-mt-edge-color"])
    assert parts[:3] == rgb
    assert parts[3] == (0.0 if keyword == "transparent" else 1.0)


@pytest.mark.unit
def test_startup_survives_unwritable_theme_file(tmp_path, monkeypatch):
    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")

    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(studio, "_ensure_file", refuse)
    try:
        assert studio.startup_sync()["status"] == "ready"
    finally:
        studio.shutdown()


@pytest.mark.unit
def test_apply_theme_filtered_custom_presets_does_not_resurrect_deleted_or_overwrite_newer(studio):
    """Submitting only added/edited custom presets keeps concurrent deletes and updates intact."""
    from theme_studio import materials as ts_materials

    deleted_cfg = ts_materials.default_materials()
    deleted_cfg["global"]["blur"] = 10.0
    edited_cfg = ts_materials.default_materials()
    edited_cfg["global"]["blur"] = 12.0
    assert theme_studio.run_entry_sync(
        "save_material_preset", {"name": "DeletedByOther", "materials": deleted_cfg}
    ).ok
    assert theme_studio.run_entry_sync(
        "save_material_preset", {"name": "EditedByOther", "materials": edited_cfg}
    ).ok

    # Simulate another open panel deleting DeletedByOther and updating EditedByOther on disk.
    assert theme_studio.run_entry_sync("delete_material_preset", {"name": "DeletedByOther"}).ok
    newer_cfg = ts_materials.default_materials()
    newer_cfg["global"]["blur"] = 28.0
    assert theme_studio.run_entry_sync(
        "save_material_preset", {"name": "EditedByOther", "materials": newer_cfg}
    ).ok

    # A stale panel with unapplied blur edits submits only its newly added preset in custom_presets.
    added_cfg = ts_materials.default_materials()
    added_cfg["global"]["blur"] = 22.0
    payload = ts_materials.default_materials()
    payload["enabled"] = True
    payload["global"]["blur"] = 22.0
    payload["preset"] = "EditedByOther"
    payload["custom_presets"] = {
        "AddedBySelf": {
            section: added_cfg[section]
            for section in ("global", "lighting", "refraction", "surface", "animation")
        }
    }
    applied = theme_studio.run_entry_sync("apply_theme", {"materials": payload})
    assert applied.ok, applied.error

    after = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    assert "DeletedByOther" not in after["custom_presets"]
    assert "AddedBySelf" in after["custom_presets"]
    assert after["custom_presets"]["EditedByOther"]["global"]["blur"] == 28.0
    assert after["global"]["blur"] == 22.0
    assert after["preset"] == "EditedByOther"

    # When the stale panel had the deleted preset selected, applying falls back to "custom".
    stale_selected = ts_materials.default_materials()
    stale_selected["preset"] = "DeletedByOther"
    stale_selected["custom_presets"] = {}
    reapplied = theme_studio.run_entry_sync("apply_theme", {"materials": stale_selected})
    assert reapplied.ok, reapplied.error
    after_reapply = theme_studio.run_entry_sync("get_theme", {}).value["materials"]
    assert "DeletedByOther" not in after_reapply["custom_presets"]
    assert after_reapply["preset"] == "custom"


@pytest.mark.unit
def test_apply_theme_omitting_enabled_preserves_disk_enabled_state(studio):
    """Omitting enabled on apply_theme updates name/vars without overwriting disk enabled."""
    disabled = theme_studio.run_entry_sync("apply_theme", {"enabled": False})
    assert disabled.ok, disabled.error
    assert theme_studio.run_entry_sync("get_theme", {}).value["enabled"] is False

    renamed = theme_studio.run_entry_sync(
        "apply_theme", {"name": "RenamedWhileDisabled", "vars": {"--nts-accent": "#123456"}}
    )
    assert renamed.ok, renamed.error

    after = theme_studio.run_entry_sync("get_theme", {}).value
    assert after["enabled"] is False
    assert after["name"] == "RenamedWhileDisabled"
    assert after["vars"]["--nts-accent"] == "#123456"


@pytest.mark.unit
def test_weekend_schedule_keeps_missing_theme_instead_of_falling_back_to_weekday(tmp_path):
    """Deleting the sole weekend theme keeps current palette via missing branch; empty weekend falls back."""
    import asyncio
    from datetime import datetime

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "data")
    studio._ensure_dirs()

    # Seed current theme.json with a recognizable palette so we can verify it stays untouched.
    initial_theme = {
        "schema": 1,
        "name": "KeepCurrent",
        "enabled": True,
        "vars": {"--nts-accent": "#224466"},
        "dark_vars": {},
    }
    (studio.data_dir / "theme.json").write_text(json.dumps(initial_theme), encoding="utf-8")

    # Weekdays all use built-in amber-dusk; weekend only configures day -> a deleted custom theme.
    schedule_path = studio.data_dir / "schedule.json"
    schedule_path.write_text(
        json.dumps(
            {
                "schema": 2,
                "enabled": True,
                "zones": {
                    "morning": "amber-dusk",
                    "day": "amber-dusk",
                    "evening": "amber-dusk",
                    "night": "amber-dusk",
                },
                "weekend_zones": {
                    "morning": "",
                    "day": "deleted-weekend-theme",
                    "evening": "",
                    "night": "",
                },
            }
        ),
        encoding="utf-8",
    )
    # Saturday 13:00 (weekend, day zone).
    studio._now = lambda: datetime(2026, 11, 28, 13, 0)

    res = studio._schedule_tick()
    assert res == {
        "action": "missing",
        "zone": "day",
        "day_kind": "weekend",
        "theme_id": "deleted-weekend-theme",
    }
    after_missing = json.loads((studio.data_dir / "theme.json").read_text(encoding="utf-8"))
    assert after_missing["name"] == "KeepCurrent"
    assert after_missing["vars"]["--nts-accent"] == "#224466"

    # get_schedule() still exposes the deleted weekend entry in stale after _schedule_tick().
    got = asyncio.run(studio.get_schedule())
    assert got.ok
    assert got.value["now"]["theme_id"] == res["theme_id"]
    assert got.value["schedule"]["weekend_zones"]["day"] == ""
    assert "last_theme" not in json.loads(schedule_path.read_text(encoding="utf-8"))
    assert any(
        item["day_kind"] == "weekend" and item["zone"] == "day" and item["theme_id"] == "deleted-weekend-theme"
        for item in got.value["stale"]
    )

    # Locked recheck also preserves missing weekend references: if the schedule changes on disk
    # between unlocked read and locked recheck to a deleted weekend theme, tick returns superseded
    # instead of falling back to weekday and applying amber-dusk.
    real_read = studio._read_schedule
    calls = {"count": 0}

    def read_with_concurrent_weekend_delete(**kwargs):
        calls["count"] += 1
        data = real_read(**kwargs)
        if calls["count"] == 1:
            # First (unlocked) read saw an empty weekend table -> selected weekday amber-dusk.
            data = dict(data, weekend_zones={z: "" for z in ts_service.SCHEDULE_ZONES})
        return data

    studio._read_schedule = read_with_concurrent_weekend_delete
    try:
        superseded = studio._schedule_tick(force=True)
    finally:
        studio._read_schedule = real_read
    assert superseded == {"action": "superseded", "zone": "day", "day_kind": "weekend"}
    after_superseded = json.loads((studio.data_dir / "theme.json").read_text(encoding="utf-8"))
    assert after_superseded["name"] == "KeepCurrent"

    # When the weekend table is genuinely empty, Saturday falls back to the weekday theme.
    schedule_path.write_text(
        json.dumps(
            {
                "schema": 2,
                "enabled": True,
                "zones": {
                    "morning": "amber-dusk",
                    "day": "amber-dusk",
                    "evening": "amber-dusk",
                    "night": "amber-dusk",
                },
                "weekend_zones": {z: "" for z in ts_service.SCHEDULE_ZONES},
            }
        ),
        encoding="utf-8",
    )
    fallback = studio._schedule_tick()
    assert fallback["action"] == "applied"
    assert fallback["day_kind"] == "weekend"
    assert fallback["theme_id"] == "amber-dusk"


@pytest.mark.unit
async def test_missing_schedule_writes_once_and_applies_after_restore(tmp_path, monkeypatch):
    from datetime import datetime
    from unittest.mock import Mock

    # Case 1: slot already applied X -> delete X -> user manually picks Z -> restore X.
    # Restoring X must keep the user's manual Z until the next occurrence (action=unchanged),
    # and missing ticks while X is deleted write schedule.json only once.
    studio_mid = ts_service.ThemeStudioService(data_dir=tmp_path / "mid_slot")
    studio_mid._now = lambda: datetime(2026, 11, 28, 13)
    theme_x = studio_mid._save_library_item(name="Restore me", vars_map={"--nts-accent": "#123456"}, dark_map={})
    theme_z = studio_mid._save_library_item(name="Manual pick", vars_map={"--nts-accent": "#abcdef"}, dark_map={})
    saved = await studio_mid.save_schedule(enabled=True, zones={"day": theme_x["id"]})
    assert saved.ok and saved.value["applied"]["action"] == "applied"
    assert (await studio_mid.delete_theme(id=theme_x["id"])).ok
    assert (await studio_mid.apply_saved_theme(id=theme_z["id"])).ok

    write_mid = Mock(wraps=studio_mid._save_schedule_unlocked)
    log_mid = Mock()
    monkeypatch.setattr(studio_mid, "_save_schedule_unlocked", write_mid)
    monkeypatch.setattr(studio_mid, "_log", log_mid)
    assert studio_mid._schedule_tick()["action"] == "missing"
    assert (await studio_mid.get_schedule()).ok
    assert studio_mid._schedule_tick()["action"] == "missing"
    assert (await studio_mid.get_schedule()).ok
    assert write_mid.call_count == 1
    warning_messages = [args[1] for args, _ in log_mid.call_args_list if args[0] == "warning"]
    assert len(warning_messages) == len(set(warning_messages))

    assert (await studio_mid.restore_theme(id=theme_x["id"])).ok
    assert studio_mid._schedule_tick()["action"] == "unchanged"
    mid_theme = json.loads((studio_mid.data_dir / "theme.json").read_text(encoding="utf-8"))
    assert mid_theme["name"] == "Manual pick"
    assert mid_theme["vars"]["--nts-accent"] == "#abcdef"

    # Case 2: delete X before the day slot starts -> enter day slot (missing writes once)
    # -> restore X -> next tick applies X and then stays unchanged.
    studio_pre = ts_service.ThemeStudioService(data_dir=tmp_path / "pre_slot")
    now_box = {"now": datetime(2026, 11, 29, 8)}
    studio_pre._now = lambda: now_box["now"]
    pre_morning = studio_pre._save_library_item(name="Morning theme", vars_map={"--nts-accent": "#336699"}, dark_map={})
    pre_day = studio_pre._save_library_item(name="Day restore", vars_map={"--nts-accent": "#654321"}, dark_map={})
    saved_pre = await studio_pre.save_schedule(
        enabled=True, zones={"morning": pre_morning["id"], "day": pre_day["id"]}
    )
    assert saved_pre.ok and saved_pre.value["applied"]["action"] == "applied"
    assert (await studio_pre.delete_theme(id=pre_day["id"])).ok

    now_box["now"] = datetime(2026, 11, 29, 13)
    write_pre = Mock(wraps=studio_pre._save_schedule_unlocked)
    monkeypatch.setattr(studio_pre, "_save_schedule_unlocked", write_pre)
    assert studio_pre._schedule_tick()["action"] == "missing"
    assert studio_pre._schedule_tick()["action"] == "missing"
    assert write_pre.call_count == 1

    assert (await studio_pre.restore_theme(id=pre_day["id"])).ok
    assert studio_pre._schedule_tick()["action"] == "applied"
    pre_theme = json.loads((studio_pre.data_dir / "theme.json").read_text(encoding="utf-8"))
    assert pre_theme["name"] == "Day restore"
    assert pre_theme["vars"]["--nts-accent"] == "#654321"
    assert studio_pre._schedule_tick()["action"] == "unchanged"
    assert write_pre.call_count == 2


@pytest.mark.unit
async def test_custom_presets_capped_for_json_export_roundtrip(tmp_path):
    import base64

    from theme_studio import materials as ts_materials

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "preset_cap")
    seeded = await studio.apply_saved_theme(id="mono-slate-material")
    assert seeded.ok, seeded.error

    # Write a legacy/hand-edited theme.json with 100 custom presets (would exceed IMPORT_MAX_CHARS uncapped).
    on_disk = json.loads(studio.theme_path.read_text(encoding="utf-8"))
    base_sections = {sec: dict(on_disk["materials"][sec]) for sec in ts_materials.SECTIONS}
    on_disk["materials"]["custom_presets"] = {
        f"preset-{i:03d}-long-custom-name-padding": base_sections for i in range(100)
    }
    on_disk["materials"]["preset"] = "preset-099-long-custom-name-padding"
    studio.theme_path.write_text(json.dumps(on_disk, ensure_ascii=False, indent=2), encoding="utf-8")

    exported = await studio.export_theme()
    assert exported.ok, exported.error
    payload = exported.value["payload"]
    assert len(payload) <= ts_service.IMPORT_MAX_CHARS
    exported_doc = json.loads(payload)
    assert len(exported_doc["materials"]["custom_presets"]) == ts_materials.CUSTOM_PRESETS_MAX
    assert exported_doc["materials"]["preset"] == "custom"

    # Both export_theme() text and export_to_file(kind="json") bytes round-trip cleanly into a fresh service.
    fresh = ts_service.ThemeStudioService(data_dir=tmp_path / "fresh_import")
    imported = await fresh.import_theme(payload=payload)
    assert imported.ok, imported.error
    assert len(imported.value["materials"]["custom_presets"]) == ts_materials.CUSTOM_PRESETS_MAX

    file_export = await studio.export_to_file(kind="json")
    assert file_export.ok, file_export.error
    raw_json = base64.b64decode(file_export.value["data"])
    assert len(raw_json.decode("utf-8")) <= ts_service.IMPORT_MAX_CHARS
    imported_file = await fresh.import_theme_archive(
        filename=file_export.value["filename"],
        data=file_export.value["data"],
    )
    assert imported_file.ok, imported_file.error

    # At the cap, adding a 51st distinct preset via save_material_preset or duplicate_material_preset fails cleanly,
    # while overwriting or renaming an existing preset still succeeds.
    over_save = await fresh.save_material_preset(name="overflow-51st")
    assert not over_save.ok
    over_dup = await fresh.duplicate_material_preset(
        name="preset-000-long-custom-name-padding",
        new_name="overflow-copy",
    )
    assert not over_dup.ok

    overwrite = await fresh.save_material_preset(name="preset-000-long-custom-name-padding")
    assert overwrite.ok, overwrite.error
    renamed = await fresh.rename_material_preset(
        name="preset-000-long-custom-name-padding",
        new_name="renamed-preset-000",
    )
    assert renamed.ok, renamed.error
    assert len(renamed.value["names"]) == ts_materials.CUSTOM_PRESETS_MAX
    assert "renamed-preset-000" in renamed.value["names"]


@pytest.mark.unit
async def test_json_export_paths_reject_payloads_exceeding_import_limit(tmp_path, monkeypatch):
    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "export_guard")
    seeded = await studio.apply_saved_theme(id="mono-slate-material")
    assert seeded.ok, seeded.error
    saved = await studio.save_theme(name="OversizedExportCheck")
    assert saved.ok, saved.error
    theme_id = saved.value["theme"]["id"]

    monkeypatch.setattr(ts_service, "IMPORT_MAX_CHARS", 256)

    exp_current = await studio.export_theme()
    assert not exp_current.ok
    assert "256" in str(exp_current.error)

    exp_file = await studio.export_to_file(kind="json")
    assert not exp_file.ok
    assert "256" in str(exp_file.error)

    exp_share = await studio.theme_json(theme_id=theme_id)
    assert not exp_share.ok
    assert "256" in str(exp_share.error)


@pytest.mark.unit
async def test_apply_theme_rejects_custom_preset_overflow_without_writing(tmp_path):
    from theme_studio import materials as ts_materials

    studio = ts_service.ThemeStudioService(data_dir=tmp_path / "apply_cap")
    base = ts_materials.default_materials()
    base["enabled"] = True
    sections = {sec: dict(base[sec]) for sec in ts_materials.SECTIONS}

    # Seed 49 saved presets so disk is one slot below CUSTOM_PRESETS_MAX (50).
    base["custom_presets"] = {f"saved-{i:02d}": sections for i in range(ts_materials.CUSTOM_PRESETS_MAX - 1)}
    seeded = await studio.apply_theme(vars={"--nts-accent": "#112233"}, materials=base)
    assert seeded.ok, seeded.error

    # Panel A commits the 50th preset successfully.
    panel_a = ts_materials.default_materials()
    panel_a["enabled"] = True
    panel_a["preset"] = "PanelA-50"
    panel_a["custom_presets"] = {"PanelA-50": sections}
    res_a = await studio.apply_theme(materials=panel_a)
    assert res_a.ok, res_a.error
    assert len(res_a.value["materials"]["custom_presets"]) == ts_materials.CUSTOM_PRESETS_MAX

    # Panel B also added a 50th preset locally and now applies: must fail atomically without
    # dropping the draft under an Ok response or partially applying accompanying palette edits.
    panel_b = ts_materials.default_materials()
    panel_b["enabled"] = True
    panel_b["global"]["blur"] = 39
    panel_b["preset"] = "PanelB-50"
    panel_b["custom_presets"] = {"PanelB-50": sections}
    res_b = await studio.apply_theme(vars={"--nts-accent": "#ff0000"}, materials=panel_b)
    assert not res_b.ok
    assert str(ts_materials.CUSTOM_PRESETS_MAX) in str(res_b.error)

    on_disk = json.loads(studio.theme_path.read_text(encoding="utf-8"))
    assert on_disk["vars"]["--nts-accent"] == "#112233"
    assert "PanelA-50" in on_disk["materials"]["custom_presets"]
    assert "PanelB-50" not in on_disk["materials"]["custom_presets"]
    assert on_disk["materials"]["global"]["blur"] != 39

    # A single call attempting to add more than CUSTOM_PRESETS_MAX presets is also rejected.
    bulk = ts_materials.default_materials()
    bulk["enabled"] = True
    bulk["custom_presets"] = {f"bulk-{i:02d}": sections for i in range(ts_materials.CUSTOM_PRESETS_MAX + 5)}
    res_bulk = await studio.apply_theme(materials=bulk)
    assert not res_bulk.ok

    # Updating an existing preset or tweaking blur while at the cap still succeeds.
    update_existing = ts_materials.default_materials()
    update_existing["enabled"] = True
    update_existing["global"]["blur"] = 33
    update_existing["custom_presets"] = {"PanelA-50": sections}
    res_update = await studio.apply_theme(materials=update_existing)
    assert res_update.ok, res_update.error
    assert res_update.value["materials"]["global"]["blur"] == 33


@pytest.mark.unit
async def test_material_only_theme_roundtrips_through_file_export_import_apply_and_backup(tmp_path):
    from theme_studio import materials as ts_materials

    source = ts_service.ThemeStudioService(data_dir=tmp_path / "mat_only_src")
    mat = ts_materials.default_materials()
    mat["enabled"] = True
    mat["global"]["blur"] = 37
    applied = await source.apply_theme(name="GlassOnly", materials=mat)
    assert applied.ok, applied.error
    assert applied.value["vars"] == {}
    assert applied.value["dark_vars"] == {}

    json_export = await source.export_to_file(kind="json")
    assert json_export.ok, json_export.error
    zip_export = await source.export_to_file(kind="zip")
    assert zip_export.ok, zip_export.error

    # Both JSON and ZIP file exports must import cleanly via import_theme_archive, apply cleanly,
    # share via theme_json, and survive library backup/restore.
    dest = ts_service.ThemeStudioService(data_dir=tmp_path / "mat_only_dest")
    for exported, expected_fmt in ((json_export, "json"), (zip_export, "zip")):
        imported = await dest.import_theme_archive(
            filename=exported.value["filename"],
            data=exported.value["data"],
        )
        assert imported.ok, (expected_fmt, imported.error)
        assert imported.value["source_format"] == expected_fmt
        theme_id = imported.value["theme"]["id"]

        applied_saved = await dest.apply_saved_theme(id=theme_id)
        assert applied_saved.ok, (expected_fmt, applied_saved.error)
        on_disk = json.loads(dest.theme_path.read_text(encoding="utf-8"))
        assert on_disk["vars"] == {}
        assert on_disk["dark_vars"] == {}
        assert on_disk["materials"]["enabled"] is True
        assert on_disk["materials"]["global"]["blur"] == 37

        shared_json = await dest.theme_json(theme_id=theme_id)
        assert shared_json.ok, (expected_fmt, shared_json.error)

    backup = await dest.export_to_file(kind="library")
    assert backup.ok, backup.error
    restored = ts_service.ThemeStudioService(data_dir=tmp_path / "mat_only_restored")
    restore_res = await restored.import_library(
        filename=backup.value["filename"],
        data=backup.value["data"],
    )
    assert restore_res.ok, restore_res.error
    assert restore_res.value["imported"] == 2

    # Negative guards: disabled-materials empty bundle and invalid-vars bundle with enabled materials are still rejected.
    disabled_payload = base64.b64encode(
        json.dumps({"schema": 1, "name": "Empty", "vars": {}, "dark_vars": {}, "materials": {"enabled": False}}).encode("utf-8")
    ).decode("ascii")
    assert not (await dest.import_theme_archive(filename="empty.json", data=disabled_payload)).ok

    invalid_vars_payload = base64.b64encode(
        json.dumps(
            {"schema": 1, "name": "BadVars", "vars": {"--nts-accent": "not-a-color"}, "dark_vars": {}, "materials": {"enabled": True}}
        ).encode("utf-8")
    ).decode("ascii")
    assert not (await dest.import_theme_archive(filename="bad.json", data=invalid_vars_payload)).ok

