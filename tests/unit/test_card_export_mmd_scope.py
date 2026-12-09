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
