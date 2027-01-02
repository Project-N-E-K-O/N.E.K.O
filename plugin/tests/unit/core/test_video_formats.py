from io import BytesIO
from types import SimpleNamespace

import pytest

from plugin.core.video_store import _has_doctype, _validate


def test_sdk_matches_host_playback_contract():
    from config import video_media
    from plugin.sdk.shared.core import media

    assert media.MAX_VIDEO_BYTES == video_media.MAX_VIDEO_BYTES
    assert media.VIDEO_TYPES == video_media.VIDEO_TYPES


def test_webm_requires_exactly_one_complete_doctype():
    def _is_webm(data):
        return _has_doctype(data, b"webm")

    header = b"\x1a\x45\xdf\xa3"
    doc = b"\x42\x82\x84webm"
    assert _is_webm(header + b"\x87" + doc)
    assert not _is_webm(header + b"\x87" + doc[:-1])
    assert not _is_webm(header + b"\x8e" + doc * 2)
    assert not _is_webm(header + b"\x8b\x42\x82\x88matroska")


@pytest.mark.parametrize(("data", "mime", "error"), [
    (b"\x00\x00\x00\x14ftypqt  ", "video/mp4", "expected MP4"),
    (b"\x00\x00\x00\x14ftypisom", "video/webm", "expected WebM"),
    (b"", "video/x-msvideo", "unsupported container"),
])
def test_reject_other_containers(data, mime, error):
    with pytest.raises(ValueError, match=error):
        _validate(BytesIO(data), mime)


@pytest.mark.parametrize(("fmt", "mime", "codec", "target"), [
    ("mov", "quicktime", "libx264", "mp4"),
    ("mov", "quicktime", "libx265", "mp4"),
    ("matroska", "x-matroska", "libaom-av1", "webm"),
    ("matroska", "x-matroska", "libx264", "mp4"),
    ("matroska", "x-matroska", "libvpx-vp9", "webm"),
    ("ipod", "x-m4v", "libx264", "mp4"),
    ("3gp", "3gpp", "libx264", "mp4"),
    ("3g2", "3gpp2", "libx264", "mp4"),
])
def test_remux(fmt, mime, codec, target):
    import av

    data = BytesIO()
    options = {"timecode": "00:00:00:00"} if fmt == "mov" and codec == "libx264" else {}
    with av.open(data, "w", format=fmt) as out:
        stream = out.add_stream(codec, rate=10)
        stream.metadata.update(options)
        if codec == "libx265":
            stream.options = {"tune": "zerolatency", "x265-params": "bframes=0:log-level=error"}
        stream.width = stream.height = 64
        frame = av.VideoFrame(64, 64, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        frame.pts = 0
        out.mux(stream.encode(frame))
        if codec == "libx265":
            frame.pts = 1
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    result = BytesIO()
    if options:
        data.seek(0)
        with av.open(data) as source:
            assert source.streams.data
    assert _validate(data, "video/" + mime, result) == "video/" + target
    result.seek(0)
    with av.open(result) as clip:
        assert not clip.streams.data
        if codec == "libx265":
            assert clip.streams.video[0].codec_context.codec_tag == "hvc1"
        assert next(clip.decode(video=0)).width == 64


def _h264_mkv(rate):
    import av

    data = BytesIO()
    with av.open(data, "w", format="matroska") as out:
        stream = out.add_stream("libx264", rate=rate)
        stream.width = stream.height = 64
        frame = av.VideoFrame(64, 64, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for i in range(60):
            frame.pts = i
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    return data


def test_mkv_remux_respects_source_rate_limit():
    import av

    result = BytesIO()
    assert _validate(_h264_mkv(60), "video/x-matroska", result) == "video/mp4"
    result.seek(0)
    with av.open(result) as clip:
        assert sum(1 for _ in clip.decode(video=0)) == 60
    with pytest.raises(ValueError, match="frame rate"):
        _validate(_h264_mkv(61), "video/x-matroska", BytesIO())


def test_mkv_remuxed_to_mp4_can_be_uploaded_again():
    import av

    remuxed = BytesIO()
    assert _validate(_h264_mkv(60), "video/x-matroska", remuxed) == "video/mp4"
    remuxed.seek(0)
    with av.open(remuxed) as clip:
        assert float(clip.streams.video[0].average_rate) > 60
        assert float(clip.streams.video[0].base_rate) == 60
        assert sum(1 for _ in clip.decode(video=0)) == 60
    remuxed.seek(0)
    assert _validate(remuxed, "video/mp4") == "video/mp4"


def test_vfr_uses_average_rate_instead_of_nominal_rate(monkeypatch):
    import sys
    from types import SimpleNamespace

    video = SimpleNamespace(
        type="video",
        base_rate=120,
        average_rate=60,
        width=64,
        height=64,
        codec_context=SimpleNamespace(codec=SimpleNamespace(canonical_name="h264")),
    )

    class Streams:
        def __init__(self):
            self.video = [video]
            self.audio = []

        def __iter__(self):
            return iter(self.video)

    class Clip:
        duration = 1_000_000

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    clip = Clip()
    clip.streams = Streams()
    fake_av = SimpleNamespace(time_base=1_000_000, open=lambda *_args, **_kwargs: clip)
    monkeypatch.setitem(sys.modules, "av", fake_av)
    data = BytesIO(b"\x00\x00\x00\x14ftypisom")

    assert _validate(data, "video/mp4") == "video/mp4"


def test_unconfirmed_upload_expiry_preserves_existing_cache(monkeypatch):
    import time

    from plugin.core import video_store

    old = BytesIO(b"previously confirmed")
    unconfirmed = BytesIO(b"client timed out")
    key = b"u" * 16
    monkeypatch.setattr(video_store, "_clips", {
        "old": video_store._Clip(time.monotonic() + 30, "demo", old, "video/mp4", len(old.getvalue())),
    })
    monkeypatch.setattr(video_store, "_pending_confirmations", {
        key: ("unconfirmed", "demo", unconfirmed, "video/mp4"),
    })

    video_store._expire_unconfirmed(key, "unconfirmed")

    assert "old" in video_store._clips
    assert "unconfirmed" not in video_store._clips
    assert unconfirmed.closed
    assert not old.closed
    old.close()


def test_stale_unconfirmed_expiry_does_not_remove_reused_key(monkeypatch):
    from plugin.core import video_store

    current = BytesIO(b"current upload")
    key = b"r" * 16
    monkeypatch.setattr(video_store, "_clips", {})
    monkeypatch.setattr(video_store, "_pending_confirmations", {
        key: ("new-token", "demo", current, "video/mp4"),
    })

    video_store._expire_unconfirmed(key, "old-token")

    assert video_store._pending_confirmations[key][0] == "new-token"
    assert not current.closed
    current.close()


@pytest.mark.asyncio
async def test_video_eviction_retries_when_executor_rejects_close(monkeypatch):
    import asyncio
    from unittest.mock import Mock

    from plugin.core import video_store

    monkeypatch.setattr(video_store, "_clips", {})
    monkeypatch.setattr(video_store, "_CACHE_BYTES", 1)
    old, new = BytesIO(b"a"), BytesIO(b"b")
    video_store._publish("a", old)
    loop = asyncio.get_running_loop()
    with monkeypatch.context() as patch:
        timer = Mock()
        patch.setattr(loop, "call_later", timer)
        patch.setattr(loop, "run_in_executor", Mock(side_effect=RuntimeError))
        token = video_store._publish("b", new)
        expiry, retry = timer.call_args_list
        assert expiry.args == (video_store._TTL, video_store._expire, token)
        assert video_store.video_size(token) == 1
    retry.args[1](*retry.args[2:])
    video_store._expire(token)
    async with asyncio.timeout(2):
        while not (old.closed and new.closed):
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_slow_video_read_does_not_block_other_clips(monkeypatch):
    import asyncio
    import threading

    from plugin.core import video_store

    monkeypatch.setattr(video_store, "_clips", {})
    monkeypatch.setattr(video_store, "_CACHE_BYTES", 8)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    resume = threading.Event()

    class SlowVideo(BytesIO):
        def read(self, count):
            loop.call_soon_threadsafe(started.set)
            assert resume.wait(5)
            return super().read(count)

        def seek(self, *args):
            assert not started.is_set(), "metadata access moved the active reader"
            return super().seek(*args)

    slow = SlowVideo(b"slow")
    key = video_store._publish("a", slow)
    reader = asyncio.create_task(asyncio.to_thread(video_store.read_chunk, key, 1, 2))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert video_store.video_size(key) == 4
        other = BytesIO(b"fast")
        second = video_store._publish("b", other)
        assert video_store.video_size(second) == 4
        assert video_store.read_chunk(second, 0, 4) == b"fast"
        video_store._expire(second)
        assert video_store.video_size(second) is None
        async with asyncio.timeout(2):
            while not other.closed:
                await asyncio.sleep(0.01)
        newest = BytesIO(b"newer")
        third = video_store._publish("c", newest)
        assert video_store.video_size(key) is None
        assert not slow.closed
        newest.close()
        assert video_store.read_chunk(third, 0, 1) == b""
    finally:
        resume.set()
        result = await reader
    assert result == b"lo"
    async with asyncio.timeout(2):
        while not slow.closed:
            await asyncio.sleep(0.01)


@pytest.mark.skipif(not hasattr(__import__("os"), "fork"), reason="requires POSIX fork")
def test_forked_process_drops_inherited_video_cache():
    import os
    import signal
    import select
    import time

    from plugin.core import video_store

    token = "f" * 64
    data = BytesIO(b"private video")
    staged = BytesIO(b"unconfirmed video")
    video_store._track_temp(data)
    video_store._track_temp(staged)
    video_store._clips[token] = video_store._Clip(time.monotonic() + 30, "owner", data, "video/mp4", len(data.getvalue()))
    pending_key = b"p" * 16
    video_store._pending_confirmations[pending_key] = ("pending", "owner", staged, "video/mp4")
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        valid = (
            video_store.video_size(token, "owner") is None
            and pending_key not in video_store._pending_confirmations
            and data.closed
            and staged.closed
        )
        os.write(write_fd, b"ok" if valid else b"failed")
        os._exit(0)
    os.close(write_fd)
    try:
        assert select.select([read_fd], [], [], 5)[0], "fork child did not finish"
        assert os.read(read_fd, 16) == b"ok"
        assert video_store.video_size(token, "owner") == len(b"private video")
        assert not data.closed
    finally:
        os.close(read_fd)
        video_store._clips.pop(token, None)
        video_store._pending_confirmations.pop(pending_key, None)
        video_store._close_temp(data)
        video_store._close_temp(staged)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_plugin", [False, True], ids=["repeat-cancel", "plugin-shutdown"])
async def test_cancel_during_write_defers_close_and_release(monkeypatch, stop_plugin):
    import asyncio
    import threading
    from unittest.mock import AsyncMock, Mock

    from plugin.core import video_store

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    resume = threading.Event()

    def slow_write(chunk):
        loop.call_soon_threadsafe(started.set)
        assert resume.wait(5)
        raise OSError("late write failure")

    pending = Mock()
    pending.tell.return_value = 0
    pending.write.side_effect = slow_write
    gate = Mock(acquire=AsyncMock())
    monkeypatch.setattr(video_store, "VIDEOS", gate)
    monkeypatch.setattr(video_store.tempfile, "TemporaryFile", Mock(return_value=pending))
    socket = AsyncMock()
    socket.getsockopt = Mock(return_value=0)
    socket.poll.return_value = True
    socket.recv.return_value = b"secret:" + bytes(20) + (1).to_bytes(4) + b"\x00x"
    transport = SimpleNamespace(uplink_token="secret")
    task = asyncio.create_task(video_store.receive_videos(socket, transport, "demo"))
    shutdown = None
    try:
        await asyncio.wait_for(started.wait(), 3)
        if stop_plugin:
            from plugin.core.communication import PluginCommunicationResourceManager

            manager = PluginCommunicationResourceManager(plugin_id="demo", transport=transport, logger=Mock())
            manager._video_consumer_task = task
            shutdown = asyncio.create_task(manager.shutdown(timeout=0.02))
            done, _ = await asyncio.wait({shutdown}, timeout=1)
            assert shutdown in done, "plugin shutdown waited for the blocked write"
            shutdown.result()
            assert manager._video_consumer_task is None
        else:
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
        assert not task.done()
        pending.close.assert_not_called()
        gate.release.assert_not_called()
    finally:
        resume.set()
        if shutdown is not None:
            await shutdown
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    socket.send.assert_not_awaited()
    pending.close.assert_called_once()
    gate.release.assert_called_once_with("demo")


@pytest.mark.asyncio
async def test_disk_full_does_not_stop_receiver(monkeypatch):
    import asyncio
    from unittest.mock import ANY, AsyncMock, Mock, call
    from plugin.core import video_store
    from plugin.core.media_limits import UploadGate

    gate = UploadGate(1, 0, 4, 4, 1)
    monkeypatch.setattr(video_store, "VIDEOS", gate)
    broken = Mock()
    broken.tell.return_value = 0
    broken.write.side_effect = OSError(28, "disk full")
    broken.close.side_effect = OSError(28, "flush failed")
    good = BytesIO()
    monkeypatch.setattr(video_store.tempfile, "TemporaryFile", Mock(side_effect=[broken, good]))
    publish = Mock(return_value="a" * 64)
    monkeypatch.setattr(video_store, "_publish", publish)
    data = BytesIO()
    _validate(_h264_mkv(30), "video/x-matroska", data)
    packet = bytes(4) + len(data.getvalue()).to_bytes(4) + bytes(1) + data.getvalue()
    socket = AsyncMock()
    socket.getsockopt = Mock(return_value=0)
    socket.poll.side_effect = [True, True, True, asyncio.CancelledError()]
    socket.recv.side_effect = [
        b"secret:" + b"a" * 16 + packet,
        b"secret:" + b"b" * 16 + packet,
        b"secret:" + b"b" * 16 + b"\xff",
    ]
    with pytest.raises(asyncio.CancelledError):
        await video_store.receive_videos(socket, SimpleNamespace(uplink_token="secret"), "demo")
    broken.write.assert_called_once()
    broken.close.assert_called_once()
    publish.assert_called_once_with("demo", good, "video/mp4", token=ANY)
    assert socket.send.await_args_list[0] == call(b"error")
    assert len(socket.send.await_args_list[1].args[0]) == 65
    assert socket.send.await_args_list[1].args[0][0] == 0
    assert socket.send.await_args_list[2] == call(b"ok")
    assert not gate._owners


@pytest.mark.asyncio
async def test_new_first_chunk_replaces_interrupted_upload(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock, call
    from plugin.core import video_store

    chunk = video_store.VIDEO_CHUNK
    packet = bytes(4) + (chunk + 1).to_bytes(4) + bytes(1 + chunk)
    socket = AsyncMock()
    socket.getsockopt = Mock(side_effect=[1, 1, 0, 0, 0])
    socket.poll.side_effect = [True, True, True, asyncio.CancelledError()]
    socket.recv.side_effect = [b"bad", b"extra"] + [b"secret:" + key * 16 + packet for key in (b"a", b"b")]
    limits = Mock()
    limits.acquire = AsyncMock()
    monkeypatch.setattr(video_store, "VIDEOS", limits)
    files = [BytesIO(), BytesIO()]
    monkeypatch.setattr(video_store.tempfile, "TemporaryFile", Mock(side_effect=files))
    with pytest.raises(asyncio.CancelledError):
        await video_store.receive_videos(socket, SimpleNamespace(uplink_token="secret"), "demo")
    assert socket.send.await_args_list == [call(b"error"), call(b"next"), call(b"next")]
    assert limits.release.call_count == limits.acquire.await_count == 2
    assert all(f.closed for f in files)


@pytest.mark.asyncio
async def test_pending_confirmation_key_cannot_be_reused(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock, call
    from plugin.core import video_store

    key = b"x" * 16
    staged = BytesIO(b"retained upload")
    monkeypatch.setattr(video_store, "_pending_confirmations", {
        key: ("token", "demo", staged, "video/mp4"),
    })
    gate = Mock()
    gate.acquire = AsyncMock()
    gate.release = Mock()
    monkeypatch.setattr(video_store, "VIDEOS", gate)
    temp_file = Mock()
    make_temp = Mock(return_value=temp_file)
    monkeypatch.setattr(video_store.tempfile, "TemporaryFile", make_temp)
    packet = bytes(4) + (1).to_bytes(4) + bytes(1) + b"x"
    socket = AsyncMock()
    socket.getsockopt = Mock(return_value=0)
    socket.poll.side_effect = [True, asyncio.CancelledError()]
    socket.recv.return_value = b"secret:" + key + packet

    with pytest.raises(asyncio.CancelledError):
        await video_store.receive_videos(socket, SimpleNamespace(uplink_token="secret"), "demo")

    assert socket.send.await_args_list == [call(b"error")]
    gate.acquire.assert_not_awaited()
    make_temp.assert_not_called()
    assert staged.closed
