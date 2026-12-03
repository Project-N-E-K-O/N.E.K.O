# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Guard: refreshing a metadata timestamp must not invalidate the metadata itself.

``read_packaged_metadata`` captures ``plugin.meta.json``'s stat through
``os.fstat`` during the bounded read and re-checks the file through
``Path.stat`` before trusting the result. On Windows those two calls fill
``st_ctime`` from different fields -- the descriptor reports the last-write
time, the path reports the creation time -- so every file whose timestamp was
refreshed by ``_stamp_metadata_verified`` looks "modified since the read".

Treating that as a modification rejects *every later read* of the same metadata
file: the host then falls back to ``plugin.toml``, which carries no entries
table because entries come from decorators at build time. A plugin installed
from a package consequently runs with zero registered entries and every hosted
UI action answers ``404 "UI action '<id>' is not a plugin entry"`` -- which is
exactly what a freshly installed theme plugin did on Windows.

The fix compares ``st_ctime`` only where the platform reports it consistently,
so these tests pin both halves: a descriptor/path ctime drift is tolerated on
Windows, still rejected on POSIX, and a real content change is rejected
everywhere.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from plugin.server.infrastructure import packaged_metadata as spm

ENCODED = b'{"schema_version": 5, "entries": []}'


def _identity(
    *, ino: int = 11, size: int = len(ENCODED), mtime_ns: int = 5_000, ctime_ns: int = 4_000
) -> SimpleNamespace:
    """The stat fields the currency check reads, with caller-chosen timestamps."""
    return SimpleNamespace(
        st_dev=3,
        st_ino=ino,
        st_size=size,
        st_mtime_ns=mtime_ns,
        st_ctime_ns=ctime_ns,
    )


class _FakeMetaPath:
    """Stand-in for the metadata path: only ``stat`` is consulted."""

    def __init__(self, current: Any) -> None:
        self._current = current
        self.stat_calls = 0

    def stat(self) -> Any:
        self.stat_calls += 1
        return self._current


def _patch_reread(monkeypatch: pytest.MonkeyPatch, stat: Any, encoded: bytes) -> None:
    """Make the byte re-read observe ``stat`` and ``encoded``."""

    def _read(_path: Any, **_kwargs: Any) -> tuple[Any, Any, bytes]:
        return ({"schema_version": 5}, stat, encoded)

    monkeypatch.setattr(spm, "_read_metadata_json", _read)


def test_windows_descriptor_and_path_ctime_disagreeing_is_not_a_modification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``os.fstat`` reports the write time, ``Path.stat`` the creation time."""
    on_disk = _identity(ctime_ns=4_000)
    from_descriptor = _identity(ctime_ns=5_000)
    meta_path = _FakeMetaPath(on_disk)
    _patch_reread(monkeypatch, from_descriptor, ENCODED)
    monkeypatch.setattr(spm.sys, "platform", "win32")

    assert spm._metadata_snapshot_is_current(meta_path, from_descriptor, ENCODED) is True


def test_posix_ctime_change_still_invalidates_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where both calls agree on ctime, a change means the file was touched."""
    on_disk = _identity(ctime_ns=4_000)
    from_descriptor = _identity(ctime_ns=5_000)
    meta_path = _FakeMetaPath(on_disk)
    _patch_reread(monkeypatch, from_descriptor, ENCODED)
    monkeypatch.setattr(spm.sys, "platform", "linux")

    assert spm._metadata_snapshot_is_current(meta_path, from_descriptor, ENCODED) is False


def test_content_change_is_rejected_even_where_ctime_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ignoring ctime must not weaken the byte comparison."""
    on_disk = _identity(mtime_ns=9_000)
    from_descriptor = _identity(mtime_ns=5_000)
    meta_path = _FakeMetaPath(on_disk)
    _patch_reread(monkeypatch, from_descriptor, b'{"schema_version": 4}')
    monkeypatch.setattr(spm.sys, "platform", "win32")

    assert spm._metadata_snapshot_is_current(meta_path, from_descriptor, ENCODED) is False


def test_same_timestamp_fast_path_still_accepts_unchanged_metadata() -> None:
    """The common path must not need a byte re-read at all."""
    identical = _identity()
    meta_path = _FakeMetaPath(identical)

    assert spm._metadata_snapshot_is_current(meta_path, identical) is True
    assert meta_path.stat_calls == 1


def test_replaced_inode_is_rejected_before_timestamps_are_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rename-over install changes the identity even with identical timestamps."""
    on_disk = _identity(ino=12)
    from_descriptor = _identity(ino=11)
    meta_path = _FakeMetaPath(on_disk)
    _patch_reread(monkeypatch, from_descriptor, ENCODED)
    monkeypatch.setattr(spm.sys, "platform", "win32")

    assert spm._metadata_snapshot_is_current(meta_path, from_descriptor, ENCODED) is False