"""Exercise the tutorial packs without relying on a developer's existing extraction."""

import io
import shutil
import tarfile

import pytest

from scripts import tutorial_audio as audio


def test_fresh_checkout_installs_the_shipped_dialogue_and_repairs_only_stale_files(tmp_path):
    target = tmp_path / "static"
    dialogue = "tutorial/yui15/dialogue"
    shutil.copytree(audio.STATIC / dialogue, target / dialogue)
    background = target / "assets/tutorial/yui15/morning.webp"
    background.parent.mkdir(parents=True)
    background.write_bytes(b"existing background")

    with pytest.raises(ValueError, match="Missing or outdated"):
        audio.prepare(target, check=True)
    assert not (background.parent / "en").exists()
    assert audio.prepare(target) == 8 * (110 + 1) + 25
    assert audio.prepare(target, check=True) == 0
    original = background.parent / "en/0-1601.mp3"
    missing = target / "tutorial/encounter/voices/ja.js"
    keep = background.parent / "ru/1-101.mp3"
    stamp = keep.stat().st_mtime_ns
    expected = original.read_bytes()
    original.write_bytes(b"x" * len(expected))
    missing.unlink()
    with pytest.raises(ValueError, match="Missing or outdated"):
        audio.prepare(target, check=True)
    assert not missing.exists()
    assert audio.prepare(target) == 2
    assert original.read_bytes() == expected
    assert missing.is_file()
    assert audio.prepare(target) == 0
    assert keep.stat().st_mtime_ns == stamp
    assert background.read_bytes() == b"existing background"


def test_repack_is_reproducible_and_bad_source_cannot_partially_publish(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "LANGUAGES", ("es", "pt"))
    target = tmp_path / "static"
    packs = tmp_path / "packs"
    dialogue = target / "tutorial/yui15/dialogue"
    dialogue.mkdir(parents=True)
    for lang in audio.LANGUAGES:
        (dialogue / f"{lang}.json").write_text('{"0-1601": {}}', encoding="utf-8")
    for names in audio.inventory(target).values():
        for name in names:
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"first")
    assert audio.prepare(target, packs, pack=True) == 2
    assert audio.prepare(target, packs, pack=True) == 0
    clip = target / "assets/tutorial/yui15/es/0-1601.mp3"
    clip.write_bytes(b"revised")
    assert audio.prepare(target, packs, pack=True) == 1
    clip.unlink()
    bad = packs / "pt.tar.gz"
    bad.write_bytes(bad.read_bytes()[:-1])
    with pytest.raises(ValueError, match="checksum mismatch"):
        audio.prepare(target, packs)
    assert not clip.exists()


@pytest.mark.parametrize("name,kind", [
    ("../outside", tarfile.REGTYPE),
    ("clip.mp3", tarfile.SYMTYPE),
    ("clip.mp3", tarfile.LNKTYPE),
    ("clip.mp3", tarfile.REGTYPE),
])
def test_archives_require_each_expected_regular_file_exactly_once(name, kind):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for path, mode in [(name, kind), ("clip.mp3", tarfile.REGTYPE)]:
            item = tarfile.TarInfo(path)
            item.type = mode
            item.size = 1
            archive.addfile(item, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="Invalid tutorial archive member"):
        audio.decode(stream.getvalue(), ["clip.mp3"])


def test_archive_must_cover_every_dialogue_key():
    names = audio.inventory(audio.STATIC)["en"]
    data = (audio.PACKS / "en.tar.gz").read_bytes()
    with pytest.raises(ValueError, match="Missing tutorial archive members"):
        audio.decode(data, [*names, "assets/tutorial/yui15/en/1-999.mp3"])
