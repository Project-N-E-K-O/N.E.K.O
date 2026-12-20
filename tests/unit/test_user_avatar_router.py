"""The user's own avatar: choosing, uploading, and staying out of the profile card."""
import asyncio
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from config import get_character_gender_kind
from main_routers.characters_router import crud, user_avatar as route
from main_routers.system_router import _shared as security
from utils import chat_avatar_store, user_avatar_store as store
from utils.config_manager import ConfigManager

URL = "/api/characters/master/avatar"
IMAGE_URL = URL + "/image"
UID = "a" * 32


def png(color=(12, 24, 48, 255), size=320):
    output = io.BytesIO()
    Image.new("RGBA", (size, size), color).save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def backend(tmp_path, monkeypatch):
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_path), patch.object(
        ConfigManager, "_get_standard_data_directory_candidates", return_value=[tmp_path],
    ), patch.object(ConfigManager, "get_legacy_app_root_candidates", return_value=[]), patch.object(
        ConfigManager, "_get_project_root", return_value=tmp_path,
    ):
        manager = ConfigManager("UserAvatarTests")
    manager._get_standard_data_directory_candidates = lambda: [tmp_path]
    manager.get_legacy_app_root_candidates = lambda: []
    manager.save_characters({
        "当前猫娘": "A", "猫娘": {"A": {"昵称": "A", "_reserved": {"character_uid": UID}}},
        "主人": {"档案名": "阿澄", "性别": "男", "喜欢的事": "爬山"},
    })
    for module in (route, crud):
        monkeypatch.setattr(module, "get_config_manager", lambda: manager)

    async def reload():
        return None

    monkeypatch.setattr(crud, "get_initialize_character_data", lambda: reload)
    monkeypatch.setattr(security, "AUTOSTART_CSRF_TOKEN", "avatar-test-csrf")
    app = FastAPI()
    app.include_router(route.router)
    headers = {"Origin": "http://testserver", security._AUTOSTART_CSRF_HEADER: "avatar-test-csrf"}
    return SimpleNamespace(client=TestClient(app), manager=manager, headers=headers)


def record_file(backend):
    return backend.manager.app_docs_dir / "chat_avatars" / store.RECORD_NAME


def upload(backend, image=None, headers=None):
    return backend.client.put(IMAGE_URL, headers=backend.headers if headers is None else headers,
                              content=png() if image is None else image)


def delete(backend, custom_url):
    return backend.client.request("DELETE", custom_url, headers=backend.headers)


def choose(backend, choice):
    return backend.client.put(URL, headers=backend.headers, json={"choice": choice})


@pytest.mark.parametrize("gender,expected", [
    ({"性别": "男"}, "cartoon-boy"), ({"性别": "女"}, "cartoon-girl"), ({"性别": "Female"}, "cartoon-girl"),
    ({"性别": "남성"}, "cartoon-boy"), ({"性别": "не скажу"}, ""), ({"性别": "女装大佬"}, ""), ({}, ""),
])
def test_nobody_chose_shows_the_cartoon_that_matches_the_gender_field(backend, gender, expected):
    characters = backend.manager.load_characters()
    characters["主人"] = {"档案名": "阿澄", **gender}
    backend.manager.save_characters(characters)
    body = backend.client.get(URL).json()
    assert body["choice"] == "default"
    assert body["url"] == store.PRESETS.get(expected, "")
    assert body["limits"]["source_max_pixels"] == store.SOURCE_MAX_PIXELS


def test_every_shipped_gender_value_is_recognized():
    from config import _VALUE_TRANSLATIONS
    for table in _VALUE_TRANSLATIONS.values():
        assert get_character_gender_kind({"性别": table["男"]}) == "male"
        assert get_character_gender_kind({"性别": table["女"]}) == "female"


def test_choose_a_preset_then_an_upload_then_back(backend):
    chosen = choose(backend, "cartoon-girl")
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["url"] == store.PRESETS["cartoon-girl"]

    uploaded = upload(backend)
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["choice"] == "custom" and body["url"] == body["custom_url"]
    image = backend.client.get(body["url"])
    assert image.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(image.content)).size == (320, 320)

    # The uploaded picture stays available after trying a preset.
    preset = choose(backend, "cartoon-girl").json()
    assert preset["url"] == store.PRESETS["cartoon-girl"] and preset["custom_url"]
    assert choose(backend, "custom").json()["choice"] == "custom"

    removed = delete(backend, body["custom_url"]).json()
    assert removed["choice"] == "default" and removed["custom_url"] == ""
    assert backend.client.get(IMAGE_URL).status_code == 404
    assert choose(backend, "custom").status_code == 409


def test_deleting_a_picture_another_page_already_replaced_is_refused(backend):
    old = upload(backend, png((200, 0, 0, 255))).json()["custom_url"]
    # Choosing a preset meanwhile does not make it another picture.
    choose(backend, "cartoon-girl")
    assert backend.client.get(URL).json()["custom_url"] == old
    new = upload(backend, png((0, 0, 200, 255))).json()["custom_url"]
    assert new != old
    for address in (old, IMAGE_URL):
        refused = delete(backend, address)
        assert refused.status_code == 409 and refused.json()["code"] == "user_avatar_image_replaced"
    assert backend.client.get(URL).json()["url"] == new
    assert delete(backend, new).json()["custom_url"] == ""
    # Asking again after it is gone is not an error.
    assert delete(backend, new).status_code == 200


def test_an_old_address_shows_the_current_picture_but_nobody_keeps_it(backend):
    old = upload(backend, png((200, 0, 0, 255))).json()["url"]
    assert "max-age" in backend.client.get(old).headers["cache-control"]
    new = upload(backend, png((0, 0, 200, 255))).json()["url"]
    stale, current = backend.client.get(old), backend.client.get(new)
    assert stale.content == current.content
    assert stale.headers["cache-control"] == "no-store"
    assert "max-age" in current.headers["cache-control"]


def test_bundled_presets_exist_and_are_square():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for url in store.PRESETS.values():
        with Image.open(root / url.lstrip("/")) as image:
            assert image.size == (320, 320)


@pytest.mark.parametrize("image,status", [
    (b"not a picture", 422), (png(size=64), 422), (b"x" * (chat_avatar_store.NORMALIZED_MAX_BYTES + 1), 413),
], ids=["not-an-image", "wrong-size", "too-large"])
def test_rejected_upload_leaves_the_current_avatar_alone(backend, image, status):
    choose(backend, "cartoon-girl")
    before = record_file(backend).read_bytes()
    assert upload(backend, image).status_code == status
    assert record_file(backend).read_bytes() == before


@pytest.mark.parametrize("body", [b"", b"[]", b"{}", b'{"choice": 1}', b'{"choice": "../../x"}', b'{"choice": "default", "url": "x"}'])
def test_bad_choice_is_refused(backend, body):
    response = backend.client.put(URL, headers=backend.headers, content=body)
    assert response.status_code == 400
    assert not record_file(backend).exists()


def test_writes_need_the_local_page(backend):
    for headers in ({}, {"Origin": "http://testserver"}, {**backend.headers, "Origin": "https://evil.example"}):
        assert upload(backend, headers=headers).status_code == 403
        assert backend.client.put(URL, headers=headers, json={"choice": "cartoon-girl"}).status_code == 403
        assert backend.client.request("DELETE", IMAGE_URL, headers=headers).status_code == 403
    assert not record_file(backend).exists()


@pytest.mark.parametrize("raw", [b"", b"{", b"[]", json.dumps({"schema_version": 1, "revision": "1" * 32, "choice": "custom",
                                                              "data_url": "data:image/png;base64,AAAA"}).encode()])
def test_damaged_record_reads_as_unset_and_can_be_replaced(backend, raw):
    record_file(backend).parent.mkdir(parents=True, exist_ok=True)
    record_file(backend).write_bytes(raw)
    body = backend.client.get(URL).json()
    assert body["choice"] == "default" and body["custom_url"] == ""
    assert choose(backend, "cartoon-girl").json()["choice"] == "cartoon-girl"
    assert backend.client.get(URL).json()["choice"] == "cartoon-girl"


@pytest.mark.parametrize("image_id", [[], "", 0, None, "../x"])
def test_picture_without_a_usable_id_reads_as_unset(backend, image_id):
    """Such a picture could be shown but never deleted."""
    upload(backend)
    record = json.loads(record_file(backend).read_text(encoding="utf-8"))
    record_file(backend).write_text(json.dumps({**record, "image_id": image_id}), encoding="utf-8")
    body = backend.client.get(URL).json()
    assert body["choice"] == "default" and body["custom_url"] == ""
    assert upload(backend).json()["choice"] == "custom"


def test_retired_preset_falls_back_but_keeps_the_uploaded_picture(tmp_path):
    record = store.write_record(tmp_path, data_url=chat_avatar_store.normalize_png(png()))
    record["choice"] = "retired-look"
    store.record_path(tmp_path).write_text(json.dumps(record), encoding="utf-8")
    loaded = store.read_record(tmp_path)
    assert loaded["choice"] == "default" and loaded["data_url"] == record["data_url"]


def test_saving_the_profile_keeps_the_avatar_and_the_avatar_never_enters_the_profile(backend):
    """The card is replaced whole on every save and its fields reach the model, so neither may touch the other."""
    uploaded = upload(backend).json()
    before = record_file(backend).read_bytes()

    class ProfileRequest:
        async def json(self):
            return {"性别": "女", "喜欢的事": "看海"}

    assert asyncio.run(crud.update_master(ProfileRequest())) == {"success": True}
    assert record_file(backend).read_bytes() == before
    assert backend.client.get(URL).json()["url"] == uploaded["url"]

    card = backend.manager.load_characters()["主人"]
    assert set(card) <= {"档案名", "性别", "喜欢的事", "_reserved"}
    master_for_model = backend.manager.get_character_data()[2]
    for text in (json.dumps(card, ensure_ascii=False), json.dumps(master_for_model, ensure_ascii=False, default=str)):
        assert "avatar" not in text.lower() and "data:image" not in text


def test_changing_the_gender_field_tells_chat_pages_to_read_the_default_again(backend, monkeypatch):
    sent = []

    async def broadcast(revision):
        sent.append(revision)

    monkeypatch.setattr(crud, "broadcast_user_avatar_changed", broadcast)

    def save(**fields):
        class ProfileRequest:
            async def json(self):
                return fields
        assert asyncio.run(crud.update_master(ProfileRequest())) == {"success": True}

    save(性别="男", 喜欢的事="看海")
    assert sent == []
    save(性别="女")
    assert sent == [""]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice,committed", [("cartoon-girl", True), ("custom", False)], ids=["committed", "rejected"])
async def test_cancelled_request_still_announces_a_choice_that_reached_the_disk(backend, monkeypatch, choice, committed):
    entered, release = threading.Event(), threading.Event()
    real_commit = route._commit
    notify = AsyncMock()

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return real_commit(*args)

    monkeypatch.setattr(route, "_commit", blocked)
    monkeypatch.setattr(route, "notify_user_avatar_changed", notify)
    monkeypatch.setattr(route, "_validate_local_mutation_request", lambda *_args, **_kwargs: None)

    async def read_change():
        return {"choice": choice}

    task = asyncio.create_task(route._save(None, read_change))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    record = store.read_record(record_file(backend).parent)
    assert record["choice"] == ("cartoon-girl" if committed else "default")
    assert [call.args for call in notify.await_args_list] == ([(record["revision"],)] if committed else [])


@pytest.mark.asyncio
async def test_profile_save_cancelled_during_the_reload_still_announces_the_new_default(backend, monkeypatch):
    sent, reloading, release = [], asyncio.Event(), asyncio.Event()

    async def broadcast(revision):
        sent.append(revision)

    async def slow_reload():
        reloading.set()
        await release.wait()

    class ProfileRequest:
        async def json(self):
            return {"性别": "女"}

    monkeypatch.setattr(crud, "broadcast_user_avatar_changed", broadcast)
    monkeypatch.setattr(crud, "get_initialize_character_data", lambda: slow_reload)
    task = asyncio.create_task(crud.update_master(ProfileRequest()))
    await asyncio.wait_for(reloading.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sent == [""]


def test_nothing_is_written_when_the_answer_could_not_be_built(backend, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("profile unreadable")

    monkeypatch.setattr(backend.manager, "load_characters", broken)
    with pytest.raises(RuntimeError):
        choose(backend, "cartoon-girl")
    assert not record_file(backend).exists()


def test_saved_choice_is_broadcast_to_chat_pages(backend):
    from utils.chat_avatar_connections import register_chat_avatar_connection, unregister_chat_avatar_connection

    class Peer:
        def __init__(self):
            self.messages = []

        async def send_text(self, payload):
            self.messages.append(json.loads(payload))

    peer = Peer()
    register_chat_avatar_connection(peer)
    try:
        body = choose(backend, "cartoon-girl").json()
    finally:
        unregister_chat_avatar_connection(peer)
    assert peer.messages == [{"type": "user_avatar_changed", "revision": body["revision"]}]


def test_the_record_is_not_mistaken_for_a_deleted_characters_avatar(backend):
    """The per-character store sweeps records whose character is gone out of the same folder."""
    upload(backend)
    directory = record_file(backend).parent
    chat_avatar_store.write_record(directory, UID, chat_avatar_store.normalize_png(png()), "0", "first", live_uids={UID})
    assert record_file(backend).is_file()
