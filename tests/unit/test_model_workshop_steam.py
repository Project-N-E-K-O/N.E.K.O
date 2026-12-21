"""Steam choices use the original role save, and can only complete for the selected Steam item."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_routers import shared_state
from main_routers.model_market_application import apply_installed
from services.model_workshop import steam
from services.model_workshop.market import Launches
from services.model_workshop.paths import WorkshopError
from tests.model_workshop_main_runtime import main_character_runtime
from tests.unit.test_model_workshop_apply_runtime import application, NAME, OTHER, no_network
from tests.unit.test_model_workshop_install import bundle_path
from tests.unit.test_model_workshop_migration import owner
from utils.config_manager import get_reserved

ITEM = "3678960050"
OP = "1" * 32


@pytest.fixture
def installed(tmp_path, monkeypatch):
    folder = tmp_path / steam.APP_ID / ITEM
    monkeypatch.setattr(steam, "get_workshop_library_roots", lambda: [])
    monkeypatch.setattr(steam, "register_workshop_roots_from_items", lambda items: None)

    def make(kind):
        _, files = bundle_path(tmp_path, kind)
        for relative, data in files.items():
            path = folder / "测试 model" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return folder
    return make


@pytest.mark.asyncio
@pytest.mark.parametrize("format", ["live2d", "vrm", "pmx", "pmd"])
async def test_subscription_through_real_character_save(application, owner, installed, monkeypatch, no_network, format):
    _, config = application
    kind = "mmd" if format in ("pmx", "pmd") else format
    folder = installed(format)
    if kind == "vrm":
        (folder / "测试 model/Avatar.vrm").rename(folder / "测试 model/100%20 Avatar..v2.vrm")
    elif format == "pmx":
        (folder / "测试 model/Models/Avatar.pmx").rename(folder / "测试 model/Models/Avatar#1.pmx")
    elif format == "pmd":
        (folder / "测试 model/Models/Avatar.pmd").rename(folder / "测试 model/Models/100%20 Avatar..v2.pmd")
    monkeypatch.setattr(config, "workshop_dir", folder.parent)
    samples = iter([None, (None, 12, 0, ""), (None, 12, 17, ""), None])
    checked = []
    def sample(item):
        checked.append(item)
        return next(samples, (None, 12, 5, str(folder)))
    monkeypatch.setattr(steam, "_sample", sample)
    monkeypatch.setattr(steam, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    from utils import config_manager
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *args, **kwargs: config)
    async with main_character_runtime(config, {NAME: "idle", OTHER: "idle"}) as runtime:
        shared_state.init_shared_state(role_state=runtime.module.role_state, config_manager=config,
            steamworks=None, templates=None, init_one_catgirl=runtime.module.init_one_catgirl)
        launches = Launches()
        row = launches.create(config)
        before = copy.deepcopy(config.load_characters()["猫娘"])
        row, fresh = launches.select_steam(config, row.request_id, ITEM, OP)
        assert fresh and launches.select_steam(config, row.request_id, ITEM, OP) == (row, False)
        with pytest.raises(WorkshopError, match="selection_changed"):
            launches.select(config, row.request_id, int(ITEM), "a" * 64, 12, OP)
        await steam.observe_selection(config, row)
        assert row.phase == "installed" and len(checked) == 5 and set(checked) == {ITEM}
        assert config.load_characters()["猫娘"] == before
        receipt = await apply_installed(config, row)
        assert receipt["phase"] == "saved" and receipt["source"] == "steam_workshop" and receipt["publishedfileid"] == ITEM
        after = config.load_characters()["猫娘"]
        assert after[OTHER] == before[OTHER]
        assert get_reserved(after[NAME], "character_origin") == get_reserved(before[NAME], "character_origin")
        avatar = get_reserved(after[NAME], "avatar")
        assert avatar["asset_source_id"] == ITEM and avatar["asset_source"] == "steam_workshop"
        assert get_reserved(runtime.module.character_basic_config[NAME], "avatar") == avatar
        if kind == "live2d":
            assert avatar[kind]["model_path"] == "测试 model/Avatar.model3.json"
        elif kind == "vrm":
            from main_routers.config_router.page_config import _resolve_vrm_path
            stored = avatar[kind]["model_path"]
            assert stored == f"/workshop/{ITEM}/测试 model/100%20 Avatar..v2.vrm"
            assert _resolve_vrm_path(stored, config, NAME) == row.result["url"]
        elif format == "pmx":
            assert avatar[kind]["model_path"] == f"/workshop/{ITEM}/测试 model/Models/Avatar#1.pmx"
        else:
            assert avatar[kind]["model_path"] == row.result["url"]
        async def reselect():
            again = Launches().create(config)
            again.selection, again.steam_install, again.result, again.phase = row.selection, row.steam_install, row.result, "installed"
            assert (await apply_installed(config, again))["phase"] == "completed"

        await reselect()
        if format == "pmx":
            # Reopening a role saved by an older client must retain its existing preference key.
            roles = config.load_characters()
            get_reserved(roles["猫娘"][NAME], "avatar")["mmd"]["model_path"] = row.result["url"]
            config.save_characters(roles)
            await reselect()
            assert config.load_characters() == roles


def test_card_only_workshop_item_cannot_be_applied(tmp_path):
    folder = tmp_path / steam.APP_ID / ITEM
    folder.mkdir(parents=True)
    (folder / "character.json").write_text("{}")
    with pytest.raises(WorkshopError, match="steam_invalid_model"):
        steam.resolve_install(SimpleNamespace(workshop_dir=folder.parent), ITEM, 12, folder)


@pytest.mark.parametrize("card_dir", ["", "Cards/archive"])
def test_missing_texture_ambiguous_entry_and_changed_install(installed, monkeypatch, caplog, card_dir):
    folder = installed("live2d")
    config = SimpleNamespace(workshop_dir=folder.parent)
    proof, _ = steam.resolve_install(config, ITEM, 12, folder)
    row = SimpleNamespace(steam_id=ITEM, steam_install=proof)
    monkeypatch.setattr(steam, "_sample", lambda item: (None, 12, 5, str(folder)))
    steam.verify_install(row)
    (folder / "extra.model3.json").write_text("{}")
    with pytest.raises(WorkshopError, match="changed"):
        steam.verify_install(row)
    with pytest.raises(WorkshopError, match="invalid_model"):
        steam.resolve_install(config, ITEM, 12, folder)
    # Both the Market and the by-ID manager use the card's exact entry when the item contains two.
    from utils.frontend_utils import find_workshop_item_model_file
    (folder / card_dir).mkdir(parents=True, exist_ok=True)
    (folder / card_dir / "chosen.chara.json").write_text(json.dumps({"live2d": proof.entry}))
    declared, _ = steam.resolve_install(config, ITEM, 12, folder)
    assert declared.entry == proof.entry
    assert find_workshop_item_model_file(str(folder)) == str(folder / proof.entry)
    (folder / "extra.model3.json").unlink()
    (folder / "测试 model/textures/face.png").unlink()
    with pytest.raises(WorkshopError, match="invalid_model"):
        steam.resolve_install(config, ITEM, 12, folder)
    assert any(ITEM in record.getMessage() and "missing_model_resource" in record.getMessage()
               and "textures/face.png" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_login_refresh_during_validation_resumes_the_same_install(installed, monkeypatch):
    folder = installed("live2d")
    checks = iter([None, "market_auth_pending", None])
    def check(config):
        if code := next(checks):
            raise WorkshopError(code)
    row = SimpleNamespace(steam_id=ITEM, check=check)
    monkeypatch.setattr(steam, "_sample", lambda item: (None, 12, 5, str(folder)))
    monkeypatch.setattr(steam, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    await steam.observe_selection(SimpleNamespace(workshop_dir=folder.parent), row)
    assert row.phase == "installed" and row.steam_install.folder == folder


@pytest.mark.asyncio
@pytest.mark.parametrize(("last", "code"), [((None, 1, 4, ""), "unsubscribed"), ((None, 2, 1, ""), "changed")])
async def test_late_unsubscribe_or_identity_change_stops_before_apply(monkeypatch, last, code):
    samples = iter([(None, 1, 17, ""), None, last])
    monkeypatch.setattr(steam, "_sample", lambda item: next(samples))
    monkeypatch.setattr(steam, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    row = SimpleNamespace(steam_id=ITEM, check=lambda config: None, result=None)
    with pytest.raises(WorkshopError, match=code):
        await steam.observe_selection(None, row)
    assert row.result is None


@pytest.mark.asyncio
async def test_sdk_download_rejection_returns_a_terminal_reason(monkeypatch):
    ticks = iter((0, 0, 16))
    monkeypatch.setattr(steam, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(steam, "_sample", lambda item: (None, 1, 1, ""))
    monkeypatch.setattr(steam, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(steam.workshop_download, "request_workshop_item_download", lambda *args, **kwargs: False)
    row = SimpleNamespace(steam_id=ITEM, check=lambda config: None, result=None)
    with pytest.raises(WorkshopError, match="steam_download_failed"):
        await steam.observe_selection(None, row)
    assert row.result is None


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong", [{"app_id": 1}, {"publishedfileid": "1"}, {"publishedfileid": int(ITEM)},
                                   {"source": "neko_workshop"}, {}, {"model_format": "unknown"}])
async def test_main_rechecks_catalog_identity_before_waiting(monkeypatch, wrong):
    import httpx2 as httpx
    client_class = httpx.AsyncClient
    detail = {"source": "steam_workshop", "app_id": 4099310, "publishedfileid": ITEM, "model_format": "live2d"}
    def respond(request):
        assert request.url.path == f"/api/v1/steam-models/{ITEM}"
        return httpx.Response(200, json=detail | wrong)
    monkeypatch.setattr(steam, "httpx", SimpleNamespace(AsyncClient=lambda **kwargs:
        client_class(transport=httpx.MockTransport(respond), **kwargs)))
    monkeypatch.setattr(steam, "get_market_api_url", lambda: "https://market.test")
    if not wrong or wrong.get("model_format") == "unknown":
        await steam._check_catalog_item(ITEM)
    else:
        with pytest.raises(WorkshopError, match="invalid_selection"):
            await steam._check_catalog_item(ITEM)


@pytest.mark.parametrize("extension", ["PMX", "PmD"])
def test_steam_mmd_checks_referenced_textures_only(installed, extension):
    folder = installed(extension.lower())
    entry = folder / "测试 model/Models" / ("Avatar." + extension.lower())
    entry.rename(entry.with_suffix("." + extension))
    (folder / "unrelated.png").write_bytes(b"preview")
    config = SimpleNamespace(workshop_dir=folder.parent)
    proof, _ = steam.resolve_install(config, ITEM, 12, folder)
    assert proof.entry.endswith(extension)
    (folder / "测试 model/Textures/face.png").write_bytes(b"broken material")
    with pytest.raises(WorkshopError, match="invalid_model"):
        steam.resolve_install(config, ITEM, 12, folder)


@pytest.mark.parametrize(("filename", "reference"), [
    ("textures/face color.png", "textures/face%20color.png"),
    ("textures/face%20color.png", "textures/face%2520color.png"),
    ("textures/脸 #1.png", "textures/%E8%84%B8%20%231.png"),
    (" face.png", "./ face.png"),
    (" face.png", "textures/../ face.png"),
    (" face.png", "%20face.png"),
    ("face.png", " face.png"),
])
def test_live2d_steam_dependencies_use_url_spelling(installed, filename, reference):
    folder = installed("live2d")
    entry = folder / "测试 model/Avatar.model3.json"
    (entry.parent / "textures/face.png").rename(entry.parent / filename)
    model = json.loads(entry.read_bytes())
    model["FileReferences"]["Textures"] = [reference]
    entry.write_text(json.dumps(model))
    assert steam.resolve_install(SimpleNamespace(workshop_dir=folder.parent), ITEM, 12, folder)[0].entry == entry.relative_to(folder).as_posix()


@pytest.mark.parametrize("shared_ref", ["../face.png", "%2e%2e/face.png"])
def test_live2d_parent_references_stay_inside_item(installed, shared_ref):
    folder = installed("live2d")
    entry = folder / "测试 model/Avatar.model3.json"
    texture = folder / "face.png"
    (entry.parent / "textures/face.png").rename(texture)
    data = json.loads(entry.read_bytes())
    refs = data["FileReferences"]
    refs["Textures"] = [shared_ref]
    entry.write_text(json.dumps(data))
    config = SimpleNamespace(workshop_dir=folder.parent)
    assert steam.resolve_install(config, ITEM, 12, folder)[0].entry == "测试 model/Avatar.model3.json"
    texture.rename(folder.parent / "face.png")
    refs["Textures"] = ["../../face.png"]
    entry.write_text(json.dumps(data))
    with pytest.raises(WorkshopError, match="invalid_model"):
        steam.resolve_install(config, ITEM, 12, folder)


@pytest.mark.parametrize("reference", ["textures/%2E%2E/../face.png", "textures//../face.png", "textures//%2e%2e/face.png"])
def test_live2d_checks_the_texture_requested_by_pixi(installed, reference):
    folder = installed("live2d")
    entry = folder / "测试 model/Avatar.model3.json"
    model = json.loads(entry.read_bytes())
    model["FileReferences"]["Textures"] = [reference]
    entry.write_text(json.dumps(model))
    config = SimpleNamespace(workshop_dir=folder.parent)
    assert steam.resolve_install(config, ITEM, 12, folder)[0].entry == entry.relative_to(folder).as_posix()
    # A valid PNG with the same name elsewhere in the item cannot replace the requested texture.
    (entry.parent / "textures/face.png").rename(folder / "face.png")
    with pytest.raises(WorkshopError, match="invalid_model"):
        steam.resolve_install(config, ITEM, 12, folder)


def test_live2d_rejects_suffix_the_loader_cannot_discover(installed):
    folder = installed("live2d")
    entry = folder / "测试 model/Avatar.model3.json"
    entry.rename(entry.with_name("Avatar.MODEL3.JSON"))
    with pytest.raises(WorkshopError, match="invalid_model"):
        steam.resolve_install(SimpleNamespace(workshop_dir=folder.parent), ITEM, 12, folder)


def test_declared_legacy_vrm_path_recovers_only_a_real_candidate(tmp_path):
    from utils.workshop_model_entry import declared_entry
    entries = {"Avatar.vrm", "Other.vrm"}
    for name in entries:
        (tmp_path / name).touch()
    (tmp_path / "card.chara.json").write_text(json.dumps({"vrm": "/user_vrm/Avatar.vrm"}))
    assert declared_entry(tmp_path, entries) == "Avatar.vrm"
    (tmp_path / "Cards").mkdir()
    (tmp_path / "Cards/second.chara.json").write_text(json.dumps({"vrm": "Other.vrm"}))
    assert declared_entry(tmp_path, entries) is None


@pytest.fixture
def multi_model_item(installed, monkeypatch):
    from main_routers.characters_router import live2d_models as models
    from utils import frontend_utils
    folder = installed("live2d")
    entry = "测试 model/Avatar.model3.json"
    (folder / "root.model3.json").write_text("{}")
    (folder / "chosen.chara.json").write_text(json.dumps({"live2d": entry}))
    monkeypatch.setattr(frontend_utils, "find_workshop_item_by_id", lambda item: (str(folder), "/workshop"))
    monkeypatch.setattr(models, "find_models", lambda: [
        {"name": "root", "item_id": ITEM, "path": f"/workshop/{ITEM}/root.model3.json"},
        {"name": "测试 model", "path": "/static/测试 model/Avatar.model3.json"},
    ])
    from main_routers import workshop_router
    monkeypatch.setattr(workshop_router, "get_subscribed_workshop_items", AsyncMock(return_value={}))
    return entry


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_id", [ITEM, ""])
async def test_snapshot_uses_declared_live2d_even_when_absent_from_catalog(multi_model_item, explicit_id):
    from main_routers.characters_router import live2d_models as models
    from urllib.parse import quote
    entry = multi_model_item
    profile = {"_reserved": {"avatar": {"asset_source": "steam_workshop", "asset_source_id": ITEM,
                                       "live2d": {"model_path": entry}}}}
    response = await models.resolve_live2d_model_snapshot(NAME, explicit_id, {"猫娘": {NAME: profile}})
    data = json.loads(response.body)
    assert data["success"] and data["model_info"]["path"] == f"/workshop/{ITEM}/" + quote(entry)


@pytest.mark.asyncio
async def test_page_boot_restores_saved_model_when_item_declares_another(multi_model_item, monkeypatch):
    from main_routers.config_router import page_config
    from main_routers.characters_router import live2d_models
    from urllib.parse import quote

    profile = {"_reserved": {"avatar": {"asset_source": "steam_workshop", "asset_source_id": ITEM,
                                       "live2d": {"model_path": "root.model3.json"}}}}
    profiles = {NAME: profile}
    snapshot = (("master", NAME, {}, profiles), NAME, 1, 0)
    monkeypatch.setattr(page_config, "get_config_manager", lambda: SimpleNamespace())
    monkeypatch.setattr(page_config, "read_current_catgirl_snapshot", AsyncMock(return_value=snapshot))

    page = await page_config.get_page_config(SimpleNamespace(headers={}), model_boot=True)
    assert page["success"] and page["model_path"] == f"/workshop/{ITEM}/root.model3.json"

    selected = await live2d_models.resolve_live2d_model_snapshot(NAME, ITEM, {"猫娘": profiles})
    assert json.loads(selected.body)["model_info"]["path"] == f"/workshop/{ITEM}/" + quote(multi_model_item)


@pytest.mark.asyncio
@pytest.mark.parametrize("exact_file_exists,declared_in_directory", [(False, True), (True, True), (False, False)])
async def test_migrated_directory_binding_restores_same_folder(
        multi_model_item, tmp_path, exact_file_exists, declared_in_directory):
    from urllib.parse import quote
    from main_routers.characters_router import live2d_models
    from utils.config_manager.reserved_schema import migrate_catgirl_reserved

    directory = multi_model_item.rsplit("/", 1)[0]
    profile = {"live2d": directory, "live2d_item_id": ITEM}
    migrate_catgirl_reserved(profile)
    saved = get_reserved(profile, "avatar", "live2d", "model_path")
    assert saved == f"{directory}/{directory}.model3.json"
    item = tmp_path / steam.APP_ID / ITEM
    if exact_file_exists:
        (item / saved).write_text("{}")
    if not declared_in_directory:
        (item / "chosen.chara.json").write_text(json.dumps({"live2d": "root.model3.json"}))

    result = await live2d_models.resolve_live2d_model_snapshot(NAME, "", {"猫娘": {NAME: profile}})
    model = json.loads(result.body)["model_info"]
    expected = saved if exact_file_exists else multi_model_item
    assert model["path"] == f"/workshop/{ITEM}/" + quote(expected)
    assert model["item_id"] == (ITEM if declared_in_directory and not exact_file_exists else "")


def test_migrated_nested_directory_requires_a_unique_match(tmp_path):
    from utils.config_manager.reserved_schema import migrate_catgirl_reserved
    from utils.frontend_utils import _workshop_item_live2d_file

    profile = {"live2d": "Hiyori", "live2d_item_id": ITEM}
    migrate_catgirl_reserved(profile)
    saved = get_reserved(profile, "avatar", "live2d", "model_path")
    assert saved == "Hiyori/Hiyori.model3.json"
    model = tmp_path / "Models/Hiyori/avatar.model3.json"
    model.parent.mkdir(parents=True)
    model.touch()
    assert _workshop_item_live2d_file(str(tmp_path), saved)[0] == str(model)
    other = tmp_path / "Extras/Hiyori/other.model3.json"
    other.parent.mkdir(parents=True)
    other.touch()
    assert _workshop_item_live2d_file(str(tmp_path), saved) == (None, False)


def test_ambiguous_migrated_directory_defers_to_existing_name_lookup(multi_model_item, tmp_path):
    from utils.frontend_utils import resolve_workshop_live2d_binding

    item = tmp_path / steam.APP_ID / ITEM
    directory = multi_model_item.rsplit("/", 1)[0]
    (item / directory / "Other.model3.json").write_text("{}")
    guessed = f"{directory}/{directory}.model3.json"
    assert resolve_workshop_live2d_binding(ITEM, guessed) == (None, False)
    assert resolve_workshop_live2d_binding(ITEM) == (f"/workshop/{ITEM}/{multi_model_item}", True)


def test_missing_install_directory_reports_changed(installed):
    folder = installed("live2d")
    folder.rename(folder.with_name("moved"))
    with pytest.raises(WorkshopError, match="steam_changed"):
        steam._inventory(folder)
    with pytest.raises(WorkshopError, match="steam_changed"):
        steam.resolve_install(SimpleNamespace(workshop_dir=folder.parent), ITEM, 12, folder)
