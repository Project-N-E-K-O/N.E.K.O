"""Character card export packs only the bound MMD model, never the whole MMD directory.

A model uploaded as a single ``.pmx`` (``POST /api/model/mmd/upload``) is stored
directly in the user MMD root. Packing "the model's folder" for it used to pack
the root itself: every other model, ``animation/`` and ``emotion_config/``.
"""

import io
import struct
import zipfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class _FakeUpload:
    def __init__(self, filename, data):
        self.filename = filename
        self._data = data
        self._offset = 0

    async def read(self, size=-1):
        if size is None or size < 0:
            size = len(self._data) - self._offset
        chunk = self._data[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk


def _archive_names(png: bytes) -> list[str]:
    offset = 8
    while offset < len(png):
        (length,) = struct.unpack(">I", png[offset:offset + 4])
        chunk_type = png[offset + 4:offset + 8]
        data = png[offset + 8:offset + 8 + length]
        if chunk_type == b"neKo":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return zf.namelist()
        offset += 12 + length
    raise AssertionError("card has no neKo chunk")


def _portrait():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), color="#ffffff").save(buffer, format="PNG")
    return _FakeUpload("portrait.png", buffer.getvalue())


def _user_mmd_dir(tmp_path):
    mmd_dir = tmp_path / "mmd"
    (mmd_dir / "Folder Model" / "tex").mkdir(parents=True)
    (mmd_dir / "Folder Model" / "folder.pmx").write_bytes(b"pmx")
    (mmd_dir / "Folder Model" / "tex" / "body.png").write_bytes(b"png")
    # What a single-file upload leaves in the MMD root.
    (mmd_dir / "solo.pmx").write_bytes(b"pmx")
    # Unrelated user content that must never ride along.
    (mmd_dir / "other_model").mkdir()
    (mmd_dir / "other_model" / "paid_model.pmx").write_bytes(b"other")
    (mmd_dir / "animation").mkdir()
    (mmd_dir / "animation" / "dance.vmd").write_bytes(b"vmd")
    (mmd_dir / "emotion_config").mkdir()
    (mmd_dir / "emotion_config" / "solo.json").write_text("{}", encoding="utf-8")
    return mmd_dir


def _config(tmp_path, mmd_dir, model_path):
    config_manager = MagicMock()
    config_manager.aload_characters = AsyncMock(return_value={"猫娘": {
        "Exported": {
            "昵称": "Exported",
            "_reserved": {"avatar": {
                "model_type": "live3d",
                "mmd": {"model_path": model_path},
            }},
        },
    }})
    config_manager.mmd_dir = mmd_dir
    config_manager.card_faces_dir = tmp_path
    config_manager.card_face_meta_path = MagicMock(return_value=tmp_path / "card_meta.json")
    return config_manager


async def _model_entries_of_both_exports(tmp_path, model_path):
    from main_routers.characters_router import cards

    config = _config(tmp_path, _user_mmd_dir(tmp_path), model_path)
    with patch.object(cards, "get_config_manager", return_value=config):
        plain = await cards.export_catgirl_card("Exported")
        portrait = await cards.export_catgirl_with_portrait(
            "Exported", portrait=_portrait(), include_model=True,
        )
    return [
        sorted(name for name in _archive_names(bytes(response.body)) if name.startswith("model/"))
        for response in (plain, portrait)
    ]


@pytest.mark.asyncio
async def test_single_file_mmd_model_exports_only_its_own_file(tmp_path):
    for entries in await _model_entries_of_both_exports(tmp_path, "/user_mmd/solo.pmx"):
        assert entries == ["model/solo/solo.pmx"]


@pytest.mark.asyncio
async def test_folder_mmd_model_still_exports_its_whole_folder(tmp_path):
    for entries in await _model_entries_of_both_exports(tmp_path, "/user_mmd/Folder Model/folder.pmx"):
        assert entries == [
            "model/Folder Model/folder.pmx",
            "model/Folder Model/tex/body.png",
        ]


@pytest.mark.asyncio
async def test_mmd_model_path_outside_the_mmd_dir_is_not_packed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.pmx").write_bytes(b"pmx")
    (outside / "core_config.json").write_text("{}", encoding="utf-8")

    for entries in await _model_entries_of_both_exports(tmp_path, "/user_mmd/../outside/secret.pmx"):
        assert entries == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model_name",
    [
        "solo.pmx", "pngtuber.pmx", "PNGTuber.pmx", "emotion_config.pmx", "animation.pmx", "Animation.pmx",
        "..pmx", "...pmx",
    ],
)
async def test_single_file_mmd_model_round_trips_through_card_import(tmp_path, model_name):
    """The exported single-file model imports back as a bound MMD model.

    ``model/pngtuber/`` is skipped by the importer, and ``animation/`` /
    ``emotion_config/`` are MMD folders that hide models, so a root model with one
    of those names must ship under another folder. A stem made only of dots
    (``..pmx``, ``...pmx``) would be collapsed out of the archive path.
    """
    from main_routers.characters_router import cards

    export_mmd_dir = _user_mmd_dir(tmp_path)
    (export_mmd_dir / model_name).write_bytes(b"pmx")
    with patch.object(cards, "get_config_manager",
                      return_value=_config(tmp_path, export_mmd_dir, f"/user_mmd/{model_name}")):
        exported = await cards.export_catgirl_card("Exported")

    import_mmd_dir = tmp_path / "import_mmd"
    import_mmd_dir.mkdir()
    import_config = MagicMock()
    import_config.aload_characters = AsyncMock(return_value={"猫娘": {}})
    import_config.asave_characters = AsyncMock()
    import_config.ensure_card_faces_directory = MagicMock()
    import_config.card_face_meta_path = MagicMock(return_value=tmp_path / "import_meta.json")
    import_config.mmd_dir = import_mmd_dir
    import_config.pngtuber_dir = tmp_path / "import_pngtuber"
    import_config.card_faces_dir = tmp_path / "import_faces"
    with patch.object(cards, "get_config_manager", return_value=import_config), \
            patch.object(cards, "get_initialize_character_data", return_value=None), \
            patch.object(
                cards,
                "_mark_new_character_greeting_pending_safe",
                new=AsyncMock(return_value=(True, None)),
            ), \
            patch.object(cards, "_write_card_meta", new=MagicMock()):
        response = await cards.import_character_card(
            zip_file=_FakeUpload("card.png", bytes(exported.body)),
            card_image=None,
        )

    assert response.status_code == 200, response.body
    saved = import_config.asave_characters.await_args.args[0]["猫娘"]
    avatar = next(iter(saved.values())).get("_reserved", {}).get("avatar", {})
    model_path = avatar.get("mmd", {}).get("model_path", "")
    assert model_path.startswith("/user_mmd/") and model_path.endswith(f"/{model_name}")
    assert (import_mmd_dir / model_path.removeprefix("/user_mmd/")).is_file()
    assert sorted(path.name for path in import_mmd_dir.iterdir()) == [model_path.split("/")[2]]
    assert model_path.split("/")[2].casefold() not in {"pngtuber", "animation", "emotion_config"}


@pytest.mark.asyncio
async def test_mmd_model_folder_named_pngtuber_ships_under_another_folder(tmp_path):
    from main_routers.characters_router import cards

    mmd_dir = _user_mmd_dir(tmp_path)
    (mmd_dir / "pngtuber").mkdir()
    (mmd_dir / "pngtuber" / "cat.pmx").write_bytes(b"pmx")
    (mmd_dir / "pngtuber" / "cat.png").write_bytes(b"png")
    with patch.object(cards, "get_config_manager",
                      return_value=_config(tmp_path, mmd_dir, "/user_mmd/pngtuber/cat.pmx")):
        exported = await cards.export_catgirl_card("Exported")

    entries = sorted(n for n in _archive_names(bytes(exported.body)) if n.startswith("model/"))
    assert entries == ["model/pngtuber_mmd/cat.pmx", "model/pngtuber_mmd/cat.png"]


@pytest.mark.asyncio
async def test_mmd_model_path_naming_a_folder_packs_nothing(tmp_path):
    for entries in await _model_entries_of_both_exports(tmp_path, "/user_mmd/Folder Model"):
        assert entries == []


@pytest.mark.asyncio
@pytest.mark.parametrize("model_name", ["..pmx", "...pmx"])
async def test_dot_only_mmd_model_name_ships_under_a_fallback_folder(tmp_path, model_name):
    from main_routers.characters_router import cards

    mmd_dir = _user_mmd_dir(tmp_path)
    (mmd_dir / model_name).write_bytes(b"pmx")
    config = _config(tmp_path, mmd_dir, f"/user_mmd/{model_name}")
    with patch.object(cards, "get_config_manager", return_value=config):
        plain = await cards.export_catgirl_card("Exported")
        portrait = await cards.export_catgirl_with_portrait(
            "Exported", portrait=_portrait(), include_model=True,
        )
    for response in (plain, portrait):
        entries = sorted(n for n in _archive_names(bytes(response.body)) if n.startswith("model/"))
        assert entries == [f"model/mmd_model/{model_name}"]
