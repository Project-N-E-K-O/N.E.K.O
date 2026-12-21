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

"""Contract tests for the visit upload, speech and debrief service boundary."""

from __future__ import annotations

import asyncio
import inspect
import typing
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.visit import sanitize as logic_sanitize
from main_routers.visit_router import debrief, line_speaker, transcript_upload
from services.visit import debrief as diary
from services.visit import host, sanitize
from services.visit import line_speaker as speech
from services.visit import transcript_upload as upload
from tests.unit.visit_memory_test_helpers import vid

pytestmark = pytest.mark.unit


def test_service_classes_state_and_facade_signatures():
    assert line_speaker.LineSpeaker is speech.LineSpeaker
    assert line_speaker.SpeechRouter is speech.SpeechRouter
    assert logic_sanitize.PeerNgramHit is sanitize.PeerNgramHit
    assert speech.redact_outbound_with_spans is logic_sanitize.redact_outbound_with_spans
    assert transcript_upload.UploadJournal is upload.UploadJournal
    assert transcript_upload._workers is upload._workers
    assert transcript_upload._open_streams is upload._open_streams
    assert transcript_upload._VISIT_LOCKS is upload._VISIT_LOCKS
    assert debrief._locks is diary._locks
    assert debrief._running is diary._running
    assert debrief._timers is diary._timers
    for module in (diary, speech, upload, sanitize, debrief, line_speaker, transcript_upload):
        for obj in vars(module).values():
            if inspect.isfunction(obj) and obj.__module__ == module.__name__:
                typing.get_type_hints(obj)
    for ports in (diary.DebriefPorts, upload.UploadPorts):
        typing.get_type_hints(ports)


def test_host_bindings_are_explicit_and_fail_closed():
    binding = host.HostBinding(diary.DebriefPorts)
    with pytest.raises(host.CapabilityNotInstalled, match="DebriefPorts"):
        binding()
    with pytest.raises(TypeError, match="DebriefPorts"):
        binding.install(upload.ports())  # type: ignore[arg-type]
    binding.install(diary.ports())
    assert binding() is diary.ports()


@pytest.mark.asyncio
async def test_recovery_uses_current_upload_facade_and_process_lock(monkeypatch, tmp_path):
    visit_id = vid(4)
    doc = {"request": {}}
    lock = transcript_upload.visit_lock(visit_id)
    assert lock is upload.visit_lock(visit_id)

    async def attempt(ident, body, root):
        assert (ident, body, root) == (visit_id, doc, tmp_path)
        assert lock.locked()
        return upload.UploadResult(done=True)

    send = AsyncMock(side_effect=attempt)
    retry = Mock()
    monkeypatch.setattr(transcript_upload, "config_dir_provider", lambda: tmp_path)
    monkeypatch.setattr(transcript_upload, "_upload", send)
    monkeypatch.setattr(transcript_upload, "schedule_visit_retry", retry)
    assert await upload.upload_visit_transcript(visit_id, doc) is True
    send.assert_awaited_once()
    retry.assert_called_once_with(
        visit_id, config_dir=tmp_path, initial_delay_s=transcript_upload.VISIT_UPLOAD_RETRY_BACKOFF_S[0],
    )
    assert not lock.locked()


@pytest.mark.asyncio
async def test_debrief_commit_keeps_legacy_lifecycle_and_lock_order(monkeypatch):
    visit_id = vid(5)
    state = {"debrief_choice": "committing:diary", "own_char_uid": "current"}
    spool = SimpleNamespace(read_state=AsyncMock(return_value=state))
    events = []

    @asynccontextmanager
    async def hold(uids):
        assert uids == ["current"]
        assert debrief._visit_lock(visit_id).locked()
        events.append("enter")
        try:
            yield
        finally:
            events.append("leave")

    async def commit(ident, trigger, target, saved, epoch):
        assert (ident, trigger, target, saved) == (visit_id, "http", spool, state)
        assert epoch == diary._timer_epoch
        events.append("commit")
        return 200, {"ok": True}

    monkeypatch.setattr(debrief, "_spool", lambda ident: spool)
    monkeypatch.setattr(debrief, "_hold_lifecycle", hold)
    monkeypatch.setattr(debrief, "_commit_held", commit)
    assert await diary.run_commit(visit_id, "http") == (200, {"ok": True})
    assert events == ["enter", "commit", "leave"]
    assert not diary._visit_lock(visit_id).locked()


@pytest.mark.asyncio
async def test_debrief_looks_up_current_display_owner_and_record_builder(monkeypatch):
    from main_routers.visit_router import accounts

    host = object()
    state = {"own_uid": "acct", "own_char_uid": "role"}
    monkeypatch.setattr(accounts, "own_visit_uid", AsyncMock(return_value="acct"))
    monkeypatch.setattr(debrief, "_own_char", AsyncMock(return_value="new-name"))
    monkeypatch.setattr(debrief, "_host", Mock(return_value=host))
    assert await diary._target(state) == ("new-name", host)
    debrief._host.assert_called_once_with("new-name")

    build = AsyncMock(side_effect=LookupError("sentinel"))
    monkeypatch.setattr(debrief, "build_debrief_record", build)
    lines = [{"from": "own_cat", "text": "test"}]
    rt = SimpleNamespace(_replay_lines=lambda: lines, lang="en")
    with pytest.raises(LookupError, match="sentinel"):
        await diary.run_debrief(rt, input_stamp=0)
    build.assert_awaited_once_with(lines, "en")


@pytest.mark.asyncio
async def test_upload_recovery_uses_current_validator_and_matcher(monkeypatch, tmp_path):
    visit_id = vid(6)
    doc = {"request": {}}
    validate = Mock(return_value=True)
    match = AsyncMock(side_effect=LookupError("sentinel"))
    monkeypatch.setattr(transcript_upload, "sealed_upload_doc_usable", validate)
    monkeypatch.setattr(transcript_upload, "sealed_upload_doc_matches_state", match)
    monkeypatch.setattr(transcript_upload, "_load_json", lambda path: doc)
    journal = upload.UploadJournal(tmp_path, visit_id)
    await asyncio.to_thread(journal.sealed_path.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(journal.sealed_path.touch)
    with pytest.raises(LookupError, match="sentinel"):
        await upload.attempt_upload(visit_id, config_dir=tmp_path)
    validate.assert_called_once_with(doc, visit_id)
    match.assert_awaited_once_with(tmp_path, visit_id, doc)
