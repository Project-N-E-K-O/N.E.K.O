"""Card export compresses its archive in a worker thread, not on the event loop.

Packing a large model (hundreds of MB of textures) takes seconds; doing it on the
shared event loop stalls chat, voice and every other request until it finishes.
"""

import threading
from pathlib import Path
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


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["plain", "portrait"])
@pytest.mark.parametrize("cancel_mode", ["request", "loop_shutdown"])
async def test_cancelled_export_keeps_temp_dir_until_archive_thread_finishes(
    tmp_path, endpoint, cancel_mode,
):
    """Cancelling the request mid-archive must not clean up under the running thread.

    ``request``: the request task is cancelled twice; a second cancellation must
    not cut the wait short. ``loop_shutdown``: like ``asyncio.run`` at exit,
    every other task is cancelled too, including the inner ``to_thread`` task,
    which then reports done while the thread is still writing.
    """
    import asyncio

    from main_routers.characters_router import cards

    config = _config(tmp_path, _user_mmd_dir(tmp_path), "/user_mmd/Folder Model/folder.pmx")
    started = threading.Event()
    release = threading.Event()
    archive_dirs = []
    real_writestr = zipfile.ZipFile.writestr

    def blocking_writestr(self, *args, **kwargs):
        if not started.is_set():
            archive_dirs.append(Path(self.filename).parent)
            started.set()
            release.wait(10)
        return real_writestr(self, *args, **kwargs)

    async def export():
        if endpoint == "plain":
            return await cards.export_catgirl_card("Exported")
        return await cards.export_catgirl_with_portrait(
            "Exported", portrait=_portrait(), include_model=True,
        )

    with patch.object(cards, "get_config_manager", return_value=config), \
            patch.object(zipfile.ZipFile, "writestr", blocking_writestr):
        task = asyncio.create_task(export())
        assert await asyncio.to_thread(started.wait, 10)
        archive_dir = archive_dirs[0]

        for _ in range(2):
            if cancel_mode == "loop_shutdown":
                for other in asyncio.all_tasks():
                    if other is not asyncio.current_task():
                        other.cancel()
            else:
                task.cancel()
            await asyncio.sleep(0.05)
        assert not task.done()
        assert archive_dir.exists()

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not archive_dir.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["plain", "portrait"])
async def test_shutdown_while_archive_is_still_queued_does_not_hang(tmp_path, endpoint):
    """Cancelling every task while the archive job still waits for a free worker.

    The job has not started yet, so nothing marks it finished from inside; the
    cancel path must still return once the executor gets to it, instead of
    waiting forever (which would stall ``asyncio.run`` shutdown).
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from main_routers.characters_router import cards

    config = _config(tmp_path, _user_mmd_dir(tmp_path), "/user_mmd/Folder Model/folder.pmx")
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(executor)
    busy = threading.Event()
    release = threading.Event()

    def occupy_worker():
        busy.set()
        release.wait(10)

    async def export():
        if endpoint == "plain":
            return await cards.export_catgirl_card("Exported")
        return await cards.export_catgirl_with_portrait(
            "Exported", portrait=_portrait(), include_model=True,
        )

    try:
        blocker = loop.run_in_executor(None, occupy_worker)
        while not busy.is_set():
            await asyncio.sleep(0.01)
        with patch.object(cards, "get_config_manager", return_value=config):
            task = asyncio.create_task(export())
            await asyncio.sleep(0.1)  # the archive job is now queued behind the blocker
            for other in asyncio.all_tasks():
                if other is not asyncio.current_task():
                    other.cancel()
            await asyncio.sleep(0.05)
            release.set()
            await blocker
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(task), 10)
    finally:
        release.set()
        executor.shutdown(wait=True)
