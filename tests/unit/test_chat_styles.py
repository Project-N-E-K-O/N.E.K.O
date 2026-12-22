"""The source-only CSS loader must fail if it cannot reproduce Vite's local cascade."""

from pathlib import Path

import pytest

from tests.chat_styles import CHAT_STYLES, read_chat_styles

pytestmark = pytest.mark.frontend_contract


def test_chat_styles_require_the_original_cascade(tmp_path: Path) -> None:
    entry = tmp_path / "styles.css"
    lines = CHAT_STYLES.read_text(encoding="utf-8").splitlines()
    lines[-2], lines[-1] = lines[-1], lines[-2]
    entry.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(AssertionError, match="Unexpected chat CSS cascade"):
        read_chat_styles(entry)


def test_chat_styles_reject_missing_unlisted_and_nested_sheets(tmp_path: Path) -> None:
    entry = tmp_path / "styles.css"
    entry.write_bytes(CHAT_STYLES.read_bytes())
    directory = tmp_path / "styles"
    directory.mkdir()
    with pytest.raises(FileNotFoundError):
        read_chat_styles(entry)
    extra = directory / "extra.css"
    extra.write_text(".extra {}", encoding="utf-8")
    with pytest.raises(AssertionError, match="Unlisted chat styles"):
        read_chat_styles(entry)
    extra.rename(directory / "tokens-and-base.css")
    (directory / "tokens-and-base.css").write_text("@import './missing.css';", encoding="utf-8")
    with pytest.raises(AssertionError, match="nested CSS imports"):
        read_chat_styles(entry)
