"""Card export decides built-in vs user model by the saved binding, not by name alone.

A user-imported model may share a built-in's name (e.g. ``yui-sister``). The character's
saved ``asset_source`` says which one it displays: a local binding must pack the user's
model, while a builtin binding must not pack a same-named user model.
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


def _config(tmp_path, asset_source, model_path):
    config_manager = MagicMock()
    config_manager.aload_characters = AsyncMock(return_value={"猫娘": {
        "Exported": {
            "昵称": "Exported",
            "_reserved": {"avatar": {
                "model_type": "live2d",
                "asset_source": asset_source,
                "live2d": {"model_path": model_path},
            }},
        },
    }})
    config_manager.card_faces_dir = tmp_path
    config_manager.card_face_meta_path = MagicMock(return_value=tmp_path / "card_meta.json")
    return config_manager


def _model_dir(tmp_path):
    model_dir = tmp_path / "models" / "yui-sister"
    model_dir.mkdir(parents=True)
    (model_dir / "yui-sister.model3.json").write_text("{}", encoding="utf-8")
    return model_dir


def _portrait():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), color="#ffffff").save(buffer, format="PNG")
    return _FakeUpload("portrait.png", buffer.getvalue())


async def _export_both(cards, tmp_path):
    plain = await cards.export_catgirl_card("Exported")
    portrait = await cards.export_catgirl_with_portrait(
        "Exported", portrait=_portrait(), include_model=True,
    )
    return _archive_names(bytes(plain.body)), _archive_names(bytes(portrait.body))


_RELATIVE_PATH = "yui-sister/yui-sister.model3.json"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asset_source", "model_path", "found_user_model", "packed"),
    [
        ("local_imported", _RELATIVE_PATH, True, True),
        ("local", _RELATIVE_PATH, True, True),
        ("local", _RELATIVE_PATH, False, False),
        ("builtin", _RELATIVE_PATH, True, False),
        ("", _RELATIVE_PATH, True, False),
    ],
)
async def test_builtin_name_export_follows_saved_binding(
    tmp_path, asset_source, model_path, found_user_model, packed,
):
    from main_routers.characters_router import cards

    assert "yui-sister" in cards.BUILTIN_LIVE2D_MODEL_NAMES
    model_dir = _model_dir(tmp_path)
    config = _config(tmp_path, asset_source, model_path)
    with patch.object(cards, "get_config_manager", return_value=config), \
            patch.object(cards, "find_model_directory", return_value=(str(model_dir), "/user_live2d")), \
            patch.object(cards, "is_user_imported_model", return_value=found_user_model):
        plain_names, portrait_names = await _export_both(cards, tmp_path)

    model_file = "model/yui-sister/yui-sister.model3.json"
    assert (model_file in plain_names) is packed
    assert (model_file in portrait_names) is packed


def test_legacy_user_live2d_prefix_counts_as_user_binding():
    from main_routers.characters_router import cards

    data = {"_reserved": {"avatar": {}}}
    assert not cards._is_bound_to_builtin_live2d(
        data, "yui-sister", "/user_live2d/yui-sister/yui-sister.model3.json",
    )
    assert cards._is_bound_to_builtin_live2d(data, "yui-sister", _RELATIVE_PATH)
    assert not cards._is_bound_to_builtin_live2d(data, "someone-else", _RELATIVE_PATH)


@pytest.mark.asyncio
async def test_legacy_user_prefix_path_is_packed_by_both_exports(tmp_path):
    from main_routers.characters_router import cards

    model_dir = _model_dir(tmp_path)
    config = _config(tmp_path, "", "/user_live2d/yui-sister/yui-sister.model3.json")
    with patch.object(cards, "get_config_manager", return_value=config), \
            patch.object(cards, "find_model_directory", return_value=(str(model_dir), "/user_live2d")) as finder, \
            patch.object(cards, "is_user_imported_model", return_value=True):
        plain_names, portrait_names = await _export_both(cards, tmp_path)

    assert {call.args[0] for call in finder.call_args_list} == {"yui-sister"}
    assert "model/yui-sister/yui-sister.model3.json" in plain_names
    assert "model/yui-sister/yui-sister.model3.json" in portrait_names


@pytest.mark.asyncio
async def test_imported_card_binds_its_live2d_model_to_the_user_directory(tmp_path):
    from main_routers.characters_router import cards

    model_dir = _model_dir(tmp_path)
    export_config = _config(tmp_path, "local_imported", _RELATIVE_PATH)
    export_config.aload_characters.return_value["猫娘"]["Exported"]["_reserved"]["avatar"]["asset_source_id"] = "123"
    with patch.object(cards, "get_config_manager", return_value=export_config), \
            patch.object(cards, "find_model_directory", return_value=(str(model_dir), "/user_live2d")), \
            patch.object(cards, "is_user_imported_model", return_value=True):
        exported = await cards.export_catgirl_card("Exported")

    import_live2d_dir = tmp_path / "import_live2d"
    import_live2d_dir.mkdir()
    import_config = MagicMock()
    import_config.aload_characters = AsyncMock(return_value={"猫娘": {}})
    import_config.asave_characters = AsyncMock()
    import_config.ensure_card_faces_directory = MagicMock()
    import_config.card_face_meta_path = MagicMock(return_value=tmp_path / "import_meta.json")
    import_config.live2d_dir = import_live2d_dir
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
    avatar = next(iter(saved.values()))["_reserved"]["avatar"]
    assert (import_live2d_dir / "yui-sister" / "yui-sister.model3.json").is_file()
    assert avatar["live2d"]["model_path"] == _RELATIVE_PATH
    assert avatar["asset_source"] == "local_imported"
    assert avatar["asset_source_id"] == ""


def _make_png_header(width: int, height: int) -> bytes:
    import zlib

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IEND", b"")


@pytest.mark.asyncio
async def test_portrait_export_does_not_mutate_pil_max_image_pixels_and_rejects_oversize(
    tmp_path, monkeypatch,
):
    """Portrait validation enforces its pixel cap without mutating Pillow's global MAX_IMAGE_PIXELS."""
    import json
    from types import SimpleNamespace
    from PIL import Image
    from main_routers.characters_router import cards

    before = Image.MAX_IMAGE_PIXELS
    config = _config(tmp_path, "builtin", _RELATIVE_PATH)
    with patch.object(cards, "get_config_manager", return_value=config):
        ok_response = await cards.export_catgirl_with_portrait(
            "Exported", portrait=_portrait(), include_model=False,
        )
        assert ok_response.status_code == 200
        assert Image.MAX_IMAGE_PIXELS == before

        # A 10,001 x 10,001 header (~100.02M pixels) exceeds _MAX_PORTRAIT_IMAGE_PIXELS
        # while staying below Pillow's default 2x DecompressionBombError threshold (~178.9M),
        # and must fail at the pixel check before verify() touches missing IDAT chunks.
        oversize_header = _FakeUpload("huge.png", _make_png_header(10_001, 10_001))
        rejected_header = await cards.export_catgirl_with_portrait(
            "Exported", portrait=oversize_header, include_model=False,
        )
        assert rejected_header.status_code == 400
        assert "dimensions exceed allowed limit" in json.loads(rejected_header.body)["error"]
        assert Image.MAX_IMAGE_PIXELS == before

        # Send a complete valid 64x64 PNG (4,096 pixels) under a lowered pixel cap so the
        # endpoint returns 200 if the dimension check is ever removed, proving regression coverage.
        monkeypatch.setattr(cards, "_MAX_PORTRAIT_IMAGE_PIXELS", 1_000)
        rejected_valid = await cards.export_catgirl_with_portrait(
            "Exported", portrait=_portrait(), include_model=False,
        )
        assert rejected_valid.status_code == 400
        assert "dimensions exceed allowed limit" in json.loads(rejected_valid.body)["error"]
        assert Image.MAX_IMAGE_PIXELS == before

    with pytest.raises(ValueError, match="dimensions exceed allowed limit"):
        cards._check_portrait_image_dimensions(SimpleNamespace(size=(1_001, 1)))
    with pytest.raises(ValueError, match="dimensions exceed allowed limit"):
        cards._check_portrait_image_dimensions(SimpleNamespace(size=(0, 100)))
