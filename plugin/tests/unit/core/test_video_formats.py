from io import BytesIO

import pytest

from plugin.core.video_store import _is_webm, _validate


def test_webm_requires_exactly_one_complete_doctype():
    header = b"\x1a\x45\xdf\xa3"
    doc = b"\x42\x82\x84webm"
    assert _is_webm(header + b"\x87" + doc)
    assert not _is_webm(header + b"\x87" + doc[:-1])
    assert not _is_webm(header + b"\x8e" + doc * 2)
    assert not _is_webm(header + b"\x8b\x42\x82\x88matroska")


@pytest.mark.parametrize(("data", "mime", "error"), [
    (b"\x00\x00\x00\x14ftypqt  ", "video/mp4", "expected MP4"),
    (b"\x00\x00\x00\x14ftypisom", "video/webm", "expected WebM"),
    (b"", "video/x-matroska", "unsupported container"),
])
def test_reject_other_containers(data, mime, error):
    with pytest.raises(ValueError, match=error):
        _validate(BytesIO(data), mime)
