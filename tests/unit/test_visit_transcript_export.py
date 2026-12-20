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


"""Visit export priorities, without a web host, account store or cloud client."""

from unittest.mock import AsyncMock

import pytest

from services.visit import transcript_export as export

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _row(lp, side, text):
    return {"lp": lp, "side": side, "from": "own_cat", "ts": 100 + lp, "text": text, "truncated": False}


async def test_live_records_win_without_rebuilding_an_upload():
    live = {"source": "memory", "lines": []}
    disk = AsyncMock(side_effect=AssertionError("unexpected disk read"))
    assert await export.local_transcript(
        "v", read_memory=AsyncMock(return_value=live), read_persisted=disk,
    ) == (live, None)
    disk.assert_not_awaited()


async def test_partial_copies_keep_local_shape_identity_and_unknown_drop_count():
    spool = export.spool_transcript(
        "v", {"peer_uid": None}, [{"ln": "guest:1", **_row(1, "guest", "local")}],
        short_code=lambda uid: uid[:6], transport=None, pending=None, anomalies=1,
    )
    upload = {"request": {"role": "host", "lines": [
        _row(1, "guest", "later"), _row(1, "host", "first"), _row(1, "host", "replayed"),
    ]}}
    disk = AsyncMock(return_value=((spool, 2), (upload, 3)))
    complete, partial = await export.local_transcript(
        "v", read_memory=AsyncMock(return_value=None), read_persisted=disk,
    )
    disk.assert_awaited_once_with()
    assert complete is None and partial["dropped_lines"] == 3
    assert export.merge_cloud(partial, None) is partial
    cloud = {"source": "cloud", "lines": [_row(1, "host", "cloud"), _row(2, "host", "extra")]}
    merged = export.merge_cloud(partial, cloud)
    assert merged["source"] == "spool" and merged["peer_uid"] is None and merged["dropped_lines"] == 3
    assert [(row["line_id"], row["text"]) for row in merged["lines"]] == [
        ("host:1", "first"), ("guest:1", "local"), ("host:2", "extra"),
    ]
    assert len(spool["lines"]) == 1 and len(partial["lines"]) == 2 and len(cloud["lines"]) == 2


async def test_partial_upload_and_cloud_stay_in_the_compact_wire_format():
    first = _row(1, "guest", "one")
    second = _row(2, "host", "two")
    upload = {"request": {"role": "guest", "lines": [first]}}
    complete, partial = await export.local_transcript(
        "v", read_memory=AsyncMock(return_value=None),
        read_persisted=AsyncMock(return_value=(None, (upload, 1))),
    )
    assert complete is None
    assert export.merge_cloud(partial, {"lines": [second]}) == {
        "visit_id": "v", "source": "upload", "role": "guest", "lines": [first, second], "dropped_lines": 1,
    }
