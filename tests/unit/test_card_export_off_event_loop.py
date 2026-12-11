"""Card export compresses its archive in a worker thread, not on the event loop.

Packing a large model (hundreds of MB of textures) takes seconds; doing it on the
shared event loop stalls chat, voice and every other request until it finishes.
"""

import threading
import zipfile
from unittest.mock import patch

import pytest

from tests.unit.test_card_export_mmd_scope import _config, _portrait, _user_mmd_dir


def _record_zip_threads():
    threads = []
    real_write = zipfile.ZipFile.write
    real_writestr = zipfile.ZipFile.writestr

    def write(self, *args, **kwargs):
        threads.append(threading.current_thread())
        return real_write(self, *args, **kwargs)

    def writestr(self, *args, **kwargs):
        threads.append(threading.current_thread())
        return real_writestr(self, *args, **kwargs)

    return threads, patch.multiple(zipfile.ZipFile, write=write, writestr=writestr)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["plain", "portrait"])
async def test_card_export_builds_archive_off_the_event_loop(tmp_path, endpoint):
    from main_routers.characters_router import cards

    loop_thread = threading.current_thread()
    config = _config(tmp_path, _user_mmd_dir(tmp_path), "/user_mmd/Folder Model/folder.pmx")
    threads, zip_patch = _record_zip_threads()
    with patch.object(cards, "get_config_manager", return_value=config), zip_patch:
        if endpoint == "plain":
            response = await cards.export_catgirl_card("Exported")
        else:
            response = await cards.export_catgirl_with_portrait(
                "Exported", portrait=_portrait(), include_model=True,
            )

    assert response.status_code == 200
    # character.json, both model files and metadata.json
    assert len(threads) == 4
    assert all(thread is not loop_thread for thread in threads)
