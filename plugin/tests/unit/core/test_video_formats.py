from io import BytesIO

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
        await video_store.receive_videos(socket, "secret", "demo")
    assert socket.send.await_args_list == [call(b"error"), call(b"next"), call(b"next")]
    assert limits.release.call_count == limits.acquire.await_count == 2
    assert all(f.closed for f in files)
