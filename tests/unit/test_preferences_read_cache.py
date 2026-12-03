"""The decoded preferences payload is reused until the file itself changes.

A single conversation turn reads ``user_preferences.json`` three to five times
(privacy gate, tracker, slop filter, conversation settings). Each read used to
resolve the active path, ``stat`` for existence, open, read and ``json.load``.
The payload only changes when the file does, so it is cached behind its
file identity and metadata; these tests pin the two properties that make that
safe: an unchanged file is not re-parsed, and a changed one is never served
from the stale payload.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from utils import preferences


@pytest.fixture
def preferences_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user_preferences.json"
    monkeypatch.setattr(
        preferences,
        "_get_active_preferences_path",
        lambda: str(path),
    )
    preferences._PREFERENCES_JSON_CACHE.clear()
    yield path
    preferences._PREFERENCES_JSON_CACHE.clear()


@pytest.fixture
def parse_counter(monkeypatch: pytest.MonkeyPatch) -> list:
    calls: list = []
    real_load = preferences.json.load

    def counting_load(handle):
        calls.append(handle)
        return real_load(handle)

    monkeypatch.setattr(preferences.json, "load", counting_load)
    return calls


@pytest.mark.unit
def test_unchanged_file_is_parsed_once(preferences_file: Path, parse_counter: list) -> None:
    preferences_file.write_text(
        json.dumps([{"model_path": "m1", "position": [1, 2, 3]}], ensure_ascii=False),
        encoding="utf-8",
    )

    first = preferences.load_user_preferences()
    second = preferences.load_user_preferences()
    preferences.load_global_conversation_settings()

    assert len(parse_counter) == 1
    assert first == second
    assert first[0]["model_path"] == "m1"


@pytest.mark.unit
def test_rewritten_file_is_read_again(preferences_file: Path, parse_counter: list) -> None:
    preferences_file.write_text(
        json.dumps([{"model_path": "before"}], ensure_ascii=False), encoding="utf-8"
    )
    assert preferences.load_user_preferences()[0]["model_path"] == "before"

    preferences_file.write_text(
        json.dumps([{"model_path": "after-rewrite"}], ensure_ascii=False), encoding="utf-8"
    )

    assert preferences.load_user_preferences()[0]["model_path"] == "after-rewrite"
    assert len(parse_counter) == 2


@pytest.mark.unit
def test_atomic_replacement_is_read_even_with_the_same_mtime_and_size(preferences_file: Path) -> None:
    preferences.atomic_write_json(str(preferences_file), [{"model_path": "m1"}])
    original_stat = preferences_file.stat()
    assert preferences.load_user_preferences()[0]["model_path"] == "m1"

    preferences.atomic_write_json(str(preferences_file), [{"model_path": "m2"}])
    os.utime(preferences_file, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    replacement = preferences_file.stat()
    assert (replacement.st_mtime_ns, replacement.st_size) == (original_stat.st_mtime_ns, original_stat.st_size)
    assert preferences.load_user_preferences()[0]["model_path"] == "m2"


@pytest.mark.unit
def test_mutations_do_not_leak_between_reads(preferences_file: Path) -> None:
    preferences_file.write_text(
        json.dumps([{"model_path": "m1", "position": [1, 2, 3]}], ensure_ascii=False),
        encoding="utf-8",
    )

    first = preferences.load_user_preferences()
    first[0]["model_path"] = "mutated"
    first[0]["position"].append(4)

    second = preferences.load_user_preferences()

    assert second[0]["model_path"] == "m1"
    assert second[0]["position"] == [1, 2, 3]


@pytest.mark.unit
def test_deleted_file_drops_the_cached_payload(preferences_file: Path) -> None:
    preferences_file.write_text(
        json.dumps([{"model_path": "m1"}], ensure_ascii=False), encoding="utf-8"
    )
    assert preferences.load_user_preferences()

    preferences_file.unlink()

    assert preferences.load_user_preferences() == []
    assert str(preferences_file) not in preferences._PREFERENCES_JSON_CACHE
