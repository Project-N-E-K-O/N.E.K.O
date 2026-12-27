"""Recent-memory exchange must never enumerate or erase original archives."""

from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.support.loop_waits import WaitBudget

from memory.recent_sync import RecentMemoryAdapter
from services.chat_sync.ledger import ChatDomain
from services.chat_sync.recent import RecentMemorySync
from services.chat_sync.recent_protocol import canonical, changes, snapshot
from services.chat_sync.writer import ChatSyncWriter
from utils.recent_memory_protocol import MEMO_ID, merge, mutation


OWNER = "12345678-1234-1234-1234-123456789abc"
UID = "a" * 32
DOMAIN = ChatDomain(OWNER, UID)


def entry(key="b", text="same", role="user"):
    return {"id": MEMO_ID if role == "memo" else key * 32, "role": role, "text": text, "originalTime": None}


class Server:
    def __init__(self):
        self.rows, self.hidden, self.receipts, self.requests = [], [], {}, []
        self.lose_receipt = False

    async def request(self, method, path, body):
        assert path in (f"/v1/chat-sync/characters/{UID}/recent-memory", f"/v1/chat-sync/characters/{UID}/recent-memory/view")
        if method == "GET" or path.endswith("/view"):
            return {"schemaVersion": 1, "ownerId": OWNER, "characterSyncId": UID,
                    "revision": len(self.receipts), "entries": deepcopy(self.rows)}
        value = mutation(json.loads(body))
        self.requests.append(body)
        operation = value["operationId"]
        if operation not in self.receipts:
            self.rows, self.hidden = merge(self.rows, self.hidden, value)
            self.receipts[operation] = {"ownerId": OWNER, "characterSyncId": UID,
                                        "operationId": operation, "revision": len(self.receipts) + 1}
        if self.lose_receipt:
            self.lose_receipt = False
            raise OSError("synthetic response loss")
        return deepcopy(self.receipts[operation])


async def commit(operation, *args):
    return operation(*args)


@pytest.fixture
def devices(tmp_path, monkeypatch):
    monkeypatch.setattr("memory.recent_sync.assert_cloudsave_writable", lambda *args, **kwargs: None)

    def create(label, rows):
        root = tmp_path / label
        path = root / "memory" / "Role" / "recent.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(rows))
        archive = path.with_name("time_indexed.db")
        with sqlite3.connect(archive) as conn:
            conn.execute("CREATE TABLE time_indexed_original(message TEXT)")
            conn.execute("INSERT INTO time_indexed_original VALUES('old history outside recent memory')")
        before = hashlib.sha256(archive.read_bytes()).hexdigest()
        directory = root / "sync"
        directory.mkdir()
        writer = ChatSyncWriter(directory, root / "installation-witness.json", database_names=("state.sqlite3",))
        adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=root / "memory", project_memory_dir=root / "memory"))
        with writer.initialize():
            sync = RecentMemorySync(directory / "state.sqlite3", adapter)
        return sync, path, archive, before

    return create


def row(role, text, **metadata):
    return {"type": role, "data": {"content": text, "metadata": metadata}}


def test_sync_replaces_boundary_in_both_metadata_locations(devices, monkeypatch):
    from utils import recent_file
    from utils.llm_client import messages_from_dict

    monkeypatch.setattr(recent_file, "_PENDING", {})
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    arrival = recent_file.RECENT_SYNC_ARRIVAL_META_KEY
    old = row("human", "old", **{key: "old", arrival: True})
    old["metadata"] = {key: "old", arrival: True}
    target = row("ai", "settled")
    target["metadata"] = {}
    sync, path, _, _ = devices("mixed-metadata", [old, target])
    pending = recent_file.RecentPending()
    pending.disk_boundary_id = "new"
    pending.disk_boundary_anchor = recent_file.legacy_boundary_anchor(1, "ai", "settled", {})
    with recent_file.recent_file_access(path) as locked:
        recent_file.set_recent_pending_unlocked(locked, pending)

    sync.adapter.read("Role")
    saved = json.loads(path.read_text())
    assert [item["metadata"].get(key) for item in saved] == [None, "new"]
    assert [message.metadata.get(key) for message in messages_from_dict(saved)] == [None, "new"]
    assert saved[0]["metadata"][arrival] and saved[0]["data"]["metadata"][arrival]
    assert not recent_file.get_recent_pending(path).replaces_boundary


@pytest.mark.parametrize("keyed", [False, True], ids=["legacy", "identified"])
@pytest.mark.parametrize("fail_receipt", [False, True], ids=["direct", "receipt-error"])
def test_download_does_not_move_unconfirmed_boundary_to_an_identical_turn(devices, monkeypatch, keyed, fail_receipt):
    from memory.recent import _dialogue_anchor, _history_with_pending
    from utils import recent_file
    from utils.llm_client import HumanMessage, messages_from_dict

    monkeypatch.setattr(recent_file, "_PENDING", {})
    # The original row was replaced after settlement failed. An unrelated
    # local turn with identical text will take its place on remote deletion.
    sync, path, _, _ = devices("shifted", [row("human", "edited"), row("human", "same")])
    pending = recent_file.RecentPending()
    pending.disk_boundary_id = "lost"
    original = HumanMessage("same", metadata={"recent_memory_id": "a" * 32} if keyed else {})
    pending.disk_boundary_anchor = _dialogue_anchor(original, 0)
    with recent_file.recent_file_access(path) as locked:
        recent_file.set_recent_pending_unlocked(locked, pending)

    local = sync.adapter.read("Role")
    assert sync.adapter.apply("Role", local["entries"], local["fingerprint"])
    assert recent_file.get_recent_pending(path).disk_boundary_anchor == pending.disk_boundary_anchor
    if fail_receipt:
        receipt = ("domain", "1" * 32)
        write_sidecar = recent_file.write_recent_sidecar_unlocked

        def fail_confirmation(target, filename, payload, **kwargs):
            if filename.endswith(".write-receipts.json") and payload["domain"]["applied"] is True:
                raise OSError("receipt confirmation failed")
            return write_sidecar(target, filename, payload, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(recent_file, "write_recent_sidecar_unlocked", fail_confirmation)
            with pytest.raises(OSError, match="receipt confirmation failed"):
                sync.adapter.apply("Role", local["entries"][1:], local["fingerprint"], receipt=receipt)
        assert sync.adapter.applied("Role", receipt)
    else:
        assert sync.adapter.apply("Role", local["entries"][1:], local["fingerprint"])
    remaining = recent_file.get_recent_pending(path)
    history = _history_with_pending(messages_from_dict(json.loads(path.read_text())), remaining)
    assert [message.content for message in history] == ["same"]
    assert recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY not in history[0].metadata
    assert remaining.disk_boundary_id == "lost"
    assert remaining.disk_boundary_anchor == (pending.disk_boundary_anchor if keyed else None)


def test_recent_projection_reuses_the_sent_media_identity_without_reading_archives(devices):
    identity = "e" * 32
    sync, path, archive, digest = devices("media", [row("human", "sent image",
        chat_original_source={"recordId": identity, "originalTime": "1792700000000"})])
    assert sync.adapter.read("Role")["entries"] == [{"id": identity, "role": "user",
        "text": "sent image", "originalTime": "1792700000000"}]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest


def test_recent_projection_keeps_iso_original_time_usable_for_fact_extraction(devices):
    from datetime import datetime
    from app.memory_server.rows import _extract_role_tagged_messages_from_rows
    from utils.llm_client import convert_to_messages
    identity = 'e' * 32
    original_time = '2026-10-01T12:00:00+08:00'
    sync, path, archive, digest = devices('iso-source', [row('human', 'real original',
        chat_original_source={'recordId': identity, 'originalTime': original_time})])
    assert sync.adapter.read('Role')['entries'][0]['originalTime'] == '1790827200000'
    stored = json.loads(path.read_text())[0]
    assert stored['data']['metadata']['chat_original_source']['originalTime'] == original_time
    messages = convert_to_messages(_extract_role_tagged_messages_from_rows([
        (datetime(2026, 10, 26), 'restored-session', json.dumps(stored))]))
    assert messages[0].additional_kwargs == {
        'memory_source_id': 'sync:' + identity, 'memory_source_created_at': 1790827200000}
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize('reply', ['REPLY_02', 'corrected reply'])
def test_review_retained_text_keeps_sync_identity_and_send_time(tmp_path, monkeypatch, reply):
    from dataclasses import replace
    from tests.unit.test_recent_file_lock import _make_manager, _write_disk
    from utils.llm_client import HumanMessage, AIMessage
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY
    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    monkeypatch.setattr('memory.recent_sync.assert_cloudsave_writable', lambda *args, **kwargs: None)
    path = tmp_path / 'Role' / 'recent.json'
    path.parent.mkdir()
    manager, name, _ = _make_manager(tmp_path, character_name='Role', path=str(path))
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path, project_memory_dir=tmp_path))
    original = [HumanMessage('ORDER_02', metadata={'recent_memory_id': 'a' * 32, 'recent_memory_time': '2000'}),
                AIMessage('REPLY_02', metadata={'recent_memory_id': 'b' * 32, 'recent_memory_time': '2001'})]
    # Settlement stamped the current row after the review took its snapshot.
    stamped = replace(original[1], metadata={
        **original[1].metadata, RECENT_SUMMARY_BOUNDARY_META_KEY: 'renew-1',
    })
    _write_disk(str(path), [original[0], stamped])
    manager._commit_review_locked(str(path), name, original, [HumanMessage('ORDER_02'), AIMessage(reply)])
    assert adapter.read(name)['entries'] == [
        {'id': 'a' * 32, 'role': 'user', 'text': 'ORDER_02', 'originalTime': '2000'},
        {'id': 'b' * 32, 'role': 'assistant', 'text': reply, 'originalTime': '2001'},
    ]
    persisted = json.loads(path.read_text())
    assert persisted[-1]['data']['metadata'][RECENT_SUMMARY_BOUNDARY_META_KEY] == 'renew-1'


def test_review_still_removes_empty_image_message(tmp_path, monkeypatch):
    from tests.unit.test_recent_file_lock import _make_manager, _write_disk
    from utils.llm_client import HumanMessage, AIMessage
    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    monkeypatch.setattr('memory.recent_sync.assert_cloudsave_writable', lambda *args, **kwargs: None)
    path = tmp_path / 'Role' / 'recent.json'
    path.parent.mkdir()
    manager, name, _ = _make_manager(tmp_path, character_name='Role', path=str(path))
    original = [HumanMessage('', metadata={'recent_memory_id': 'a' * 32}),
                AIMessage('reply', metadata={'recent_memory_id': 'b' * 32})]
    _write_disk(str(path), original)
    manager._commit_review_locked(str(path), name, original, [AIMessage('reply')])
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path, project_memory_dir=tmp_path))
    assert adapter.read(name)['entries'] == [
        {'id': 'b' * 32, 'role': 'assistant', 'text': 'reply', 'originalTime': None},
    ]


def _identified_review_messages():
    from utils.llm_client import HumanMessage, AIMessage

    return [
        (HumanMessage if index % 2 == 0 else AIMessage)(text, metadata={
            'recent_memory_id': 'abcdef'[index] * 32,
            'recent_memory_time': str(1000 + index),
            'chat_original_source': {'recordId': 'abcdef'[index] * 32, 'originalTime': str(1000 + index)},
        })
        for index, text in enumerate(['user-A', 'reply-A', 'user-B', 'reply-B', 'user-C', 'reply-C'])
    ]


@pytest.fixture
def review_identity_case(tmp_path, monkeypatch):
    from tests.unit.test_recent_file_lock import _make_manager, _write_disk, _read_disk

    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    monkeypatch.setattr('memory.recent_sync.assert_cloudsave_writable', lambda *args, **kwargs: None)
    path = tmp_path / 'Role' / 'recent.json'
    path.parent.mkdir()
    manager, name, _ = _make_manager(tmp_path, character_name='Role', path=str(path))
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path, project_memory_dir=tmp_path))

    def run(original, corrected, *, current=None, **kwargs):
        _write_disk(str(path), original if current is None else current)
        before = path.read_bytes()
        status, _, _ = manager._commit_review_locked(str(path), name, original, corrected, **kwargs)
        if status != 'patched':
            assert path.read_bytes() == before
        return status, _read_disk(str(path)), adapter.read(name)['entries']

    return run


@pytest.mark.parametrize('kept', [(0, 1), (2, 3, 4, 5), (0, 1, 4, 5), (4, 5, 0, 1)])
def test_review_deletion_and_reordering_keep_content_identity(review_identity_case, kept):
    from utils.llm_client import messages_to_dict

    original = _identified_review_messages()
    corrected = [type(original[index])(original[index].content) for index in kept]
    status, saved, entries = review_identity_case(original, corrected)
    assert status == 'patched'
    assert messages_to_dict(saved) == messages_to_dict([original[index] for index in kept])
    assert [(entry['id'], entry['originalTime']) for entry in entries] == [
        (original[index].metadata['recent_memory_id'], original[index].metadata['recent_memory_time']) for index in kept
    ]


def test_review_rewritten_earlier_pair_uses_explicit_sources(review_identity_case):
    from utils.llm_client import HumanMessage, AIMessage

    original = _identified_review_messages()
    status, saved, _ = review_identity_case(original, [HumanMessage('edited user-A'), AIMessage('edited reply-A')],
                                          source_indexes=[0, 1])
    assert status == 'patched'
    assert [message.content for message in saved] == ['edited user-A', 'edited reply-A']
    assert [message.metadata for message in saved] == [message.metadata for message in original[:2]]


@pytest.mark.parametrize('source_index', [0, 2])
def test_review_duplicate_text_uses_explicit_source_identity(review_identity_case, source_index):
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    original[0].content = original[2].content = 'same user text'
    status, saved, _ = review_identity_case(original, [HumanMessage('same user text')], source_indexes=[source_index])
    assert status == 'patched'
    assert saved[0].metadata == original[source_index].metadata


def test_review_ambiguous_legacy_duplicate_leaves_disk_unchanged(review_identity_case):
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()
    original[0].content = original[2].content = 'same user text'
    status, saved, _ = review_identity_case(original, [HumanMessage('same user text')])
    assert status == 'failed'
    assert messages_to_dict(saved) == messages_to_dict(original)


@pytest.mark.parametrize('sources', [[-1], [99], [True], ['0'], [1], [0, 0]])
def test_review_invalid_sources_leave_disk_unchanged(review_identity_case, sources):
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()
    corrected = [HumanMessage('edited user') for _ in sources]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=sources)
    assert status == 'failed'
    assert messages_to_dict(saved) == messages_to_dict(original)


def _unsynced_typed_review_messages():
    """Typed chat carries chat_original_source even when the character never enabled sync."""
    return [
        type(message)(message.content, metadata={'chat_original_source': message.metadata['chat_original_source']})
        for message in _identified_review_messages()
    ]


@pytest.mark.parametrize('sources', [None, [None, None], [99, 98], [1, 0]])
def test_review_without_sync_projection_is_not_blocked_by_unproven_sources(review_identity_case, sources):
    from utils.llm_client import HumanMessage

    original = _unsynced_typed_review_messages()
    corrected = [HumanMessage('rewritten user A'), HumanMessage('rewritten user B')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=sources)
    assert status == 'patched'
    assert [message.content for message in saved] == ['rewritten user A', 'rewritten user B']
    if sources == [1, 0]:
        # Index 1 is a character line: that position stays unknown, index 0 still proves user-A.
        assert 'chat_original_source' not in (saved[0].metadata or {})
        assert saved[1].metadata == original[0].metadata
    else:
        assert all('chat_original_source' not in (message.metadata or {}) for message in saved)


def test_review_without_sync_projection_still_carries_proven_original_source(review_identity_case):
    from utils.llm_client import HumanMessage, AIMessage

    original = _unsynced_typed_review_messages()
    status, saved, _ = review_identity_case(original, [HumanMessage('edited user-A'), AIMessage('edited reply-A')],
                                          source_indexes=[0, 1])
    assert status == 'patched'
    assert [message.metadata for message in saved] == [message.metadata for message in original[:2]]


@pytest.mark.parametrize('bad', ['oops', 99])
def test_review_unknown_position_still_blocks_elimination_for_its_neighbor(review_identity_case, bad):
    """An omitted rewrite must not claim the last row an invalid-index rewrite may stand for."""
    from utils.llm_client import HumanMessage, AIMessage

    original = _unsynced_typed_review_messages()[:3]
    corrected = [HumanMessage('edited user-A'), AIMessage('edited reply-A'), HumanMessage('x'), HumanMessage('y')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[0, 1, bad, None])
    assert status == 'patched'
    assert [message.content for message in saved][-2:] == ['x', 'y']
    assert all('chat_original_source' not in (message.metadata or {}) for message in saved[-2:])


def test_review_same_role_neighbors_keep_their_own_identity(review_identity_case):
    from utils.llm_client import HumanMessage

    original = [HumanMessage(message.content, metadata=message.metadata) for message in _identified_review_messages()]
    status, saved, _ = review_identity_case(original, [HumanMessage(original[index].content) for index in (0, 2, 5)])
    assert status == 'patched'
    assert [message.metadata for message in saved] == [original[index].metadata for index in (0, 2, 5)]


@pytest.mark.parametrize('kept, sources', [
    ((0, 2), [2, 0]),  # Two unchanged same-role rows naming each other.
    ((0, 2, 4), [2, 4, 0]),  # The same swap as a three-row cycle.
    ((0,), [2]),  # Row 2 is not kept, so nothing else accounts for the index.
])
def test_review_verbatim_text_cannot_claim_another_rows_identity(review_identity_case, kept, sources):
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()
    corrected = [HumanMessage(original[index].content) for index in kept]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=sources)
    assert status == 'failed'
    assert messages_to_dict(saved) == messages_to_dict(original)


def test_review_verbatim_swap_is_reported_as_an_invalid_source():
    from memory.recent import _resolve_review_sources
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    corrected = [HumanMessage('user-A'), HumanMessage('user-B')]
    with pytest.raises(ValueError, match='^invalid_review_sources$'):
        _resolve_review_sources(original, corrected, [2, 0], strict=True)
    assert _resolve_review_sources(original, corrected, [2, 0], strict=False) == [None, None]


def test_review_verbatim_swap_without_sync_projection_stays_unknown(review_identity_case):
    from utils.llm_client import HumanMessage

    original = _unsynced_typed_review_messages()
    corrected = [HumanMessage('user-A'), HumanMessage('user-B')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[2, 0])
    assert status == 'patched'
    assert [message.content for message in saved] == ['user-A', 'user-B']
    assert all('chat_original_source' not in (message.metadata or {}) for message in saved)


def test_review_rejected_index_cannot_be_reinferred_and_frees_its_row(review_identity_case):
    """The mislabeled position stays unknown; the row it named stays open to an omitted index."""
    from utils.llm_client import HumanMessage

    original = _unsynced_typed_review_messages()[:3]
    corrected = [HumanMessage('user-B'), HumanMessage('user-A')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[0, None])
    assert status == 'patched'
    assert 'chat_original_source' not in (saved[0].metadata or {})
    assert saved[1].metadata == original[0].metadata


def test_review_verbatim_reorder_with_own_indexes_keeps_identity(review_identity_case):
    from utils.llm_client import HumanMessage, AIMessage

    original = _identified_review_messages()
    corrected = [HumanMessage('user-B'), AIMessage('reply-A'), HumanMessage('user-A'), AIMessage('reply-B')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[2, 1, 0, 3])
    assert status == 'patched'
    assert [message.content for message in saved] == ['user-B', 'reply-A', 'user-A', 'reply-B']
    assert [message.metadata for message in saved] == [original[index].metadata for index in (2, 1, 0, 3)]


def test_review_rewrite_may_match_a_row_that_stays_verbatim(review_identity_case):
    """Normalizing a repeat to a neighbor's wording is a rewrite: that neighbor keeps its own text."""
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    corrected = [HumanMessage('user-B'), HumanMessage('user-B')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[0, 2])
    assert status == 'patched'
    assert [message.content for message in saved] == ['user-B', 'user-B']
    assert [message.metadata for message in saved] == [original[0].metadata, original[2].metadata]


def test_review_rewrite_may_match_a_row_an_omitted_index_keeps_verbatim(review_identity_case):
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    corrected = [HumanMessage('user-B'), HumanMessage('user-B')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[0, None])
    assert status == 'patched'
    assert [message.content for message in saved] == ['user-B', 'user-B']
    assert [message.metadata for message in saved] == [original[0].metadata, original[2].metadata]


def test_review_omitted_index_cannot_keep_a_row_an_explicit_index_rewrote(review_identity_case):
    """The omitted copy of user-B must not shield index 0, nor inherit user-C's identity."""
    from memory.recent import _resolve_review_sources
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()
    corrected = [HumanMessage('user-B'), HumanMessage('user-B'), HumanMessage('edited user-B')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[0, None, 2])
    assert status == 'failed'
    assert messages_to_dict(saved) == messages_to_dict(original)
    assert _resolve_review_sources(original, corrected, [0, None, 2], strict=False) == [None, None, 2]


def test_review_elimination_cannot_give_a_rewritten_rows_text_another_identity(review_identity_case):
    from memory.recent import _resolve_review_sources
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()[:3]
    corrected = [HumanMessage('user-B'), HumanMessage('edited user-B')]
    assert _resolve_review_sources(original, corrected, [None, 2], strict=True) == [None, 2]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[None, 2])
    assert status == 'failed'
    assert messages_to_dict(saved) == messages_to_dict(original)


@pytest.mark.parametrize('indexes', [[2, None, 1], None])
def test_review_elimination_still_resolves_a_rewrite_matching_a_kept_row(indexes):
    from memory.recent import _resolve_review_sources
    from utils.llm_client import HumanMessage, AIMessage

    original = _identified_review_messages()[:3]
    corrected = [HumanMessage('user-B'), HumanMessage('user-B'), AIMessage('reply-A')]
    assert _resolve_review_sources(original, corrected, indexes, strict=True) == [2, 0, 1]


def test_review_omitted_index_of_another_role_does_not_keep_a_row():
    from memory.recent import _resolve_review_sources
    from utils.llm_client import HumanMessage, AIMessage

    original = _identified_review_messages()
    corrected = [HumanMessage('user-B'), AIMessage('user-B')]
    with pytest.raises(ValueError, match='^invalid_review_sources$'):
        _resolve_review_sources(original, corrected, [0, None], strict=True)


def test_review_malformed_position_does_not_keep_a_row():
    from memory.recent import _MALFORMED_REVIEW_SOURCE, _resolve_review_sources
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    corrected = [HumanMessage('user-B'), HumanMessage('user-B')]
    assert _resolve_review_sources(original, corrected, [0, _MALFORMED_REVIEW_SOURCE], strict=False) == [None, None]


def test_review_rewrite_matching_another_role_is_not_a_mislabel(review_identity_case):
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()
    status, saved, _ = review_identity_case(original, [HumanMessage('reply-A')], source_indexes=[0])
    assert status == 'patched'
    assert messages_to_dict(saved)[0]['data']['content'] == 'reply-A'
    assert saved[0].metadata == original[0].metadata


def test_review_equal_text_rows_may_exchange_indexes(review_identity_case):
    """Equal rows are indistinguishable, so this is not the different-content swap."""
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    original[0].content = original[2].content = 'same user text'
    corrected = [HumanMessage('same user text'), HumanMessage('same user text')]
    status, saved, _ = review_identity_case(original, corrected, source_indexes=[2, 0])
    assert status == 'patched'
    assert [message.metadata for message in saved] == [original[2].metadata, original[0].metadata]


def test_review_keeps_concurrent_append_and_theater_capsule(review_identity_case):
    from utils.llm_client import HumanMessage, AIMessage, SystemMessage, messages_to_dict

    original = _identified_review_messages()
    capsule = SystemMessage('theater', metadata={'source': 'theater_numeric_v2', 'memory_tier': 'episode_summary',
                                               'story_id': 'story', 'session_id': 'session'})
    appended = HumanMessage('new concurrent message', metadata={'recent_memory_id': '9' * 32})
    current = original[:2] + [capsule] + original[2:] + [appended]
    status, saved, _ = review_identity_case(original, [HumanMessage('user-A'), AIMessage('reply-A')], current=current)
    assert status == 'patched'
    assert messages_to_dict(saved) == messages_to_dict([capsule, *original[:2], appended])


def test_review_compressed_prefix_cannot_resurrect_outdated_sources(review_identity_case):
    from utils.llm_client import HumanMessage, AIMessage, SystemMessage, messages_to_dict

    original = _identified_review_messages()
    memo = SystemMessage('new compressed memo')
    current = [memo, *original[2:]]
    corrected = [HumanMessage('edited user-C'), AIMessage('edited reply-C'), HumanMessage('user-A'), AIMessage('reply-A')]
    status, saved, _ = review_identity_case(original, corrected, current=current, source_indexes=[4, 5, 0, 1])
    assert status == 'patched'
    assert isinstance(saved[0], SystemMessage) and saved[0].content == memo.content
    assert [message.content for message in saved[1:]] == ['edited user-C', 'edited reply-C']
    assert [message.metadata for message in saved[1:]] == [message.metadata for message in original[4:]]
    assert messages_to_dict(original)[0]['data']['content'] == 'user-A'


@pytest.mark.parametrize('time', [None, '1000'])
def test_review_preserves_original_proof_without_recent_projection_metadata(review_identity_case, time):
    from utils.llm_client import HumanMessage

    original = _identified_review_messages()
    for message in original:
        message.metadata = {'chat_original_source': message.metadata['chat_original_source']}
    original[0].metadata['chat_original_source']['originalTime'] = time
    status, saved, entries = review_identity_case(original, [HumanMessage('user-A')])
    assert status == 'patched'
    assert saved[0].metadata == original[0].metadata
    assert entries == [{'id': 'a' * 32, 'role': 'user', 'text': 'user-A', 'originalTime': time}]


def test_review_does_not_overwrite_a_changed_source_identity(review_identity_case):
    from copy import deepcopy
    from utils.llm_client import HumanMessage, messages_to_dict

    original = _identified_review_messages()
    current = deepcopy(original)
    current[0].metadata['recent_memory_id'] = '9' * 32
    status, saved, _ = review_identity_case(original, [HumanMessage('user-A')], current=current, source_indexes=[0])
    assert status == 'failed'
    assert messages_to_dict(saved) == messages_to_dict(current)


@pytest.mark.parametrize('source', [0, 2, None, True, '0', 99])
@pytest.mark.asyncio
async def test_review_model_response_carries_source_index_to_persistence(tmp_path, monkeypatch, source):
    from tests.unit.test_recent_file_lock import _make_manager, _write_disk, _read_disk, _ReviewLLM
    from utils.llm_client import messages_to_dict

    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    manager, name, path = _make_manager(tmp_path)
    original = _identified_review_messages()
    _write_disk(path, original)
    prompts = []
    llm = _ReviewLLM([{'source_index': source, 'role': 'Master', 'content': 'edited user'}])
    invoke = llm.ainvoke

    async def capture_prompt(prompt):
        prompts.append(prompt)
        return await invoke(prompt)

    monkeypatch.setattr(llm, 'ainvoke', capture_prompt)
    monkeypatch.setattr(manager, '_get_review_llm', lambda: llm)
    status, _ = await manager.review_history(name, snapshot=original)
    saved = _read_disk(path)
    if type(source) is int and source in (0, 2):
        assert status == 'patched'
        assert saved[0].content == 'edited user'
        assert saved[0].metadata == original[source].metadata
    else:
        assert status == 'failed'
        assert messages_to_dict(saved) == messages_to_dict(original)
    assert all(f'[source_index={index}]' in prompts[0] for index in range(len(original)))
    assert 'recent_memory_id' not in prompts[0] and 'chat_original_source' not in prompts[0]


@pytest.mark.parametrize('bad', ['oops', True, 1.5, None])
@pytest.mark.parametrize('synced', [True, False])
@pytest.mark.asyncio
async def test_review_malformed_source_index_cannot_borrow_the_last_unmatched_identity(tmp_path, monkeypatch, bad, synced):
    """With one same-role row left, a malformed index must not fall back to elimination in a synced window."""
    from tests.unit.test_recent_file_lock import _make_manager, _write_disk, _read_disk, _ReviewLLM
    from utils.llm_client import messages_to_dict

    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    manager, name, path = _make_manager(tmp_path)
    original = (_identified_review_messages() if synced else _unsynced_typed_review_messages())[:3]
    _write_disk(path, original)
    llm = _ReviewLLM([{'source_index': 0, 'role': 'Master', 'content': 'edited user-A'},
                      {'source_index': 1, 'role': 'assistant', 'content': 'edited reply-A'},
                      {'source_index': bad, 'role': 'Master', 'content': 'totally unrelated'}])
    monkeypatch.setattr(manager, '_get_review_llm', lambda: llm)
    status, _ = await manager.review_history(name, snapshot=original)
    saved = _read_disk(path)
    if synced:
        assert status == 'failed'
        assert messages_to_dict(saved) == messages_to_dict(original)
    else:
        assert status == 'patched'
        assert [message.content for message in saved] == ['edited user-A', 'edited reply-A', 'totally unrelated']
        assert [message.metadata for message in saved[:2]] == [message.metadata for message in original[:2]]
        # The malformed position stays unknown: it must not borrow user-B's original source.
        assert 'chat_original_source' not in (saved[2].metadata or {})


@pytest.mark.parametrize('memo_position', [0, 1, None])
@pytest.mark.asyncio
async def test_review_source_indices_follow_memo_normalization(tmp_path, monkeypatch, memo_position):
    from tests.unit.test_recent_file_lock import _make_manager, _write_disk, _read_disk, _ReviewLLM
    from utils.llm_client import SystemMessage

    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    manager, name, path = _make_manager(tmp_path)
    original = [SystemMessage('memo'), *_identified_review_messages()]
    _write_disk(path, original)
    corrected = [{'source_index': 1, 'role': 'Master', 'content': 'edited user'},
                 {'source_index': 2, 'role': name, 'content': 'edited reply'}]
    if memo_position is not None:
        corrected.insert(memo_position, {'source_index': 0, 'role': 'SYSTEM_MESSAGE', 'content': 'edited memo'})
    monkeypatch.setattr(manager, '_get_review_llm', lambda: _ReviewLLM(corrected))
    status, _ = await manager.review_history(name, snapshot=original)
    saved = _read_disk(path)
    assert status == 'patched'
    assert saved[0].content == ('memo' if memo_position is None else 'edited memo')
    assert [message.metadata for message in saved[1:]] == [message.metadata for message in original[1:3]]


@pytest.mark.parametrize('locale', ['zh', 'zh-TW', 'en', 'es', 'ja', 'ko', 'pt', 'ru'])
def test_review_prompt_requires_source_indices_in_each_locale(locale):
    from config.prompts.prompts_memory import get_history_review_prompt

    prompt = get_history_review_prompt(locale) % ('Master', 'Neko', 'history', 'Master', 'Neko')
    assert '[source_index=N]' in prompt
    assert '"source_index": 0' in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("original", ["1792700000000", "2026-10-01T12:00:00+08:00"])
async def test_summary_repair_survives_sync_projection_only(devices, tmp_path, monkeypatch, original):
    from unittest.mock import AsyncMock
    from app.memory_server import review, routes, runtime
    from memory.recent import RecentSummaryPendingError
    from tests.unit.test_recent_file_lock import _make_manager
    from utils.llm_client import HumanMessage
    from utils.recent_file import RECENT_SYNC_ARRIVAL_META_KEY

    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", lambda *a, **kw: None)
    desktop, path, _, _ = devices("desktop", [
        row("human", "same", chat_original_source={"recordId": "e" * 32, "originalTime": original}),
        row("ai", "reply"),
        row("human", "same", recent_memory_id="a" * 32),
        row("ai", "retained"), row("human", "tail"), row("ai", "last"),
    ])
    manager, name, _ = _make_manager(tmp_path, character_name="Role", path=str(path))
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime, "_settle_locks", {})
    register = AsyncMock()
    monkeypatch.setattr(review, "_on_compress_done", register)
    with pytest.raises(RecentSummaryPendingError) as error:
        await manager.update_history([], name, defer_summary=True, on_compress_done=AsyncMock(side_effect=OSError()))
    retry = error.value.retry
    assert retry.length == 6 and retry.cutoff == 3
    await manager.update_history([HumanMessage("live")], name, compress=False)
    entries = desktop.adapter.read(name)["entries"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved[0]["data"]["metadata"]["recent_memory_time"] == entries[0]["originalTime"] is not None
    payload = {"retry": retry, "language": "en", "detailed": False}
    await routes._repair_summary(name, payload)
    register.assert_awaited_once()
    assert [m.content for m in register.await_args.args[1]] == ["same", "reply", "same"]

    # Neither an equal-text replacement nor an edit inside the retained tail
    # may be mistaken for metadata assignment. A later turn cannot fill a gap.
    for change in ("id", "source", "arrival", "time", "edit", "role", "order", "delete"):
        rows = deepcopy(saved)
        if change == "id":
            rows[2]["data"]["metadata"]["recent_memory_id"] = "c" * 32
        elif change == "source":
            rows[0]["data"]["metadata"]["chat_original_source"]["recordId"] = "b" * 32
        elif change == "arrival":
            rows[1]["data"]["metadata"][RECENT_SYNC_ARRIVAL_META_KEY] = True
        elif change == "time":
            rows[0]["data"]["metadata"]["recent_memory_time"] = "1234567890000"
        elif change == "edit":
            rows[4]["data"]["content"] = "changed"
        elif change == "role":
            rows[1]["type"] = "human"
        elif change == "order":
            rows[0], rows[2] = rows[2], rows[0]
        else:
            rows.pop(0)
        path.write_text(json.dumps(rows), encoding="utf-8")
        await routes._repair_summary(name, payload)
        assert register.await_count == 1, change


@pytest.mark.asyncio
async def test_hot_swap_keeps_synced_dialogue_but_not_equal_live_cache_rows(devices, tmp_path, monkeypatch):
    from app.memory_server.routes import _recent_history_until
    from tests.unit.test_recent_file_lock import _make_manager
    from utils.llm_client import AIMessage, HumanMessage
    from utils.recent_file import RECENT_SYNC_ARRIVAL_META_KEY

    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    desktop, path, _, _ = devices('desktop', [])
    phone, _, _, _ = devices('phone', [
        row('human', 'same question', recent_memory_id='b' * 32),
        row('ai', 'same reply', recent_memory_id='c' * 32),
    ])
    manager, name, _ = _make_manager(tmp_path, character_name='Role', path=str(path))
    await manager.update_history([AIMessage('settled')], name, compress=False, boundary_id='renew-1')
    # The desktop's user line will acquire an ID when sync first reads it.
    await manager.update_history([
        HumanMessage('same question'),
        AIMessage('same reply', metadata={'memory_message_id': 'd' * 32, RECENT_SYNC_ARRIVAL_META_KEY: True}),
    ], name, compress=False)
    server = Server()
    await desktop.sync(DOMAIN, name, server.request, commit)
    await phone.sync(DOMAIN, name, server.request, commit)
    assert (await desktop.sync(DOMAIN, name, server.request, commit))['changed']

    async def check_prompt():
        history = await manager.aget_recent_history(name)
        assert [m.metadata['recent_memory_id'] for m in history] == [r['id'] for r in server.rows]
        visible = _recent_history_until(history, 'renew-1', name)
        assert [m.metadata['recent_memory_id'] for m in visible] == [server.rows[0]['id'], 'b' * 32, 'c' * 32]
        return history

    await check_prompt()
    # A later edit to the same ID and an unchanged pull must keep its origin.
    server.rows[-1]['text'] = 'edited reply'
    assert (await desktop.sync(DOMAIN, name, server.request, commit))['changed']
    assert not (await desktop.sync(DOMAIN, name, server.request, commit))['changed']
    history = await check_prompt()
    assert history[-1].content == 'edited reply'
    # Review retains the proven origin only. Neither a cache write nor a
    # review replacement can claim another device supplied the local pair.
    replacements = [type(m)(m.content) for m in history]
    replacements[1].metadata = {RECENT_SYNC_ARRIVAL_META_KEY: True}
    status, _, _ = manager._commit_review_locked(
        str(path), name, history, replacements, source_indexes=list(range(len(history))),
    )
    assert status == 'patched'
    await check_prompt()


@pytest.mark.asyncio
async def test_review_sync_keeps_existing_ids_and_times_without_touching_archives(devices, tmp_path, monkeypatch):
    from tests.unit.test_recent_file_lock import _make_manager
    from utils.llm_client import HumanMessage, AIMessage, messages_to_dict

    monkeypatch.setattr('memory.recent.assert_cloudsave_writable', lambda *args, **kwargs: None)
    original = _identified_review_messages()
    left = devices('review-left', messages_to_dict(original))
    right = devices('review-right', [])
    server = Server()
    await left[0].sync(DOMAIN, 'Role', server.request, commit)
    await right[0].sync(DOMAIN, 'Role', server.request, commit)
    manager, name, path = _make_manager(tmp_path, character_name='Role', path=str(left[1]))
    status, _, _ = manager._commit_review_locked(path, name, original,
        [HumanMessage('user-A'), AIMessage('edited reply-A')], source_indexes=[0, 1])
    assert status == 'patched'
    await left[0].sync(DOMAIN, 'Role', server.request, commit)
    await right[0].sync(DOMAIN, 'Role', server.request, commit)
    expected = [{'id': 'a' * 32, 'role': 'user', 'text': 'user-A', 'originalTime': '1000'},
                {'id': 'b' * 32, 'role': 'assistant', 'text': 'edited reply-A', 'originalTime': '1001'}]
    assert server.rows == expected
    assert right[0].adapter.read('Role')['entries'] == expected
    for _, _, archive, digest in (left, right):
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest


def test_recent_merge_orders_delayed_known_times_and_keeps_unknown_slots():
    first = {**entry('a', 'first'), 'originalTime': '1000'}
    second = {**entry('b', 'second'), 'originalTime': '2000'}
    third = {**entry('c', 'third'), 'originalTime': '3000'}
    unknown = entry('d', 'unknown')
    memo = entry(role='memo', text='memo')
    result, _ = merge([memo, first, unknown, third], [],
        {'operationId': 'e' * 32, 'upserts': [second], 'removedIds': []})
    assert result == [memo, first, unknown, second, third]


@pytest.mark.asyncio
async def test_two_devices_share_recent_dialogue_memo_and_removal_without_touching_archives(devices):
    left = devices("left", [row("system", "先前对话的备忘录: summary"), row("human", "visible recent chat")])
    right = devices("right", [])
    server = Server()
    await left[0].sync(DOMAIN, "Role", server.request, commit)
    await right[0].sync(DOMAIN, "Role", server.request, commit)
    assert [item["text"] for item in server.rows] == ["先前对话的备忘录: summary", "visible recent chat"]
    assert "old history" not in canonical(server.rows).decode()
    right[1].write_text(json.dumps([row("system", "先前对话的备忘录: edited summary")]))
    await right[0].sync(DOMAIN, "Role", server.request, commit)
    await left[0].sync(DOMAIN, "Role", server.request, commit)
    for sync, path, archive, before in [left, right]:
        assert [item["text"] for item in sync.adapter.read("Role")["entries"]] == ["先前对话的备忘录: edited summary"]
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == before


@pytest.mark.asyncio
async def test_lost_receipt_retries_identical_projection_bytes(devices):
    sync, _, _, _ = devices("left", [row("human", "visible")])
    server = Server()
    server.lose_receipt = True
    with pytest.raises(OSError):
        await sync.sync(DOMAIN, "Role", server.request, commit)
    await sync.sync(DOMAIN, "Role", server.request, commit)
    assert len(server.receipts) == 1
    assert server.requests[0] == server.requests[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['before_native', 'native_replace', 'after_replace', 'after_native', 'database'])
@pytest.mark.parametrize('local_edit', ['none', 'append', 'memo', 'clear'])
async def test_interrupted_download_recovers_before_uploading_local_changes(devices, monkeypatch, failure, local_edit):
    from services.chat_sync import recent as recent_module
    from utils.recent_file import write_recent_payload

    left = devices('interrupted-left', [row('system', 'base X')])
    right = devices('interrupted-right', [])
    server = Server()
    await left[0].sync(DOMAIN, 'Role', server.request, commit)
    await right[0].sync(DOMAIN, 'Role', server.request, commit)
    write_recent_payload(right[1], [row('system', 'remote A')])
    await right[0].sync(DOMAIN, 'Role', server.request, commit)
    original_apply = left[0].adapter.apply
    original_connect = recent_module.store_connection
    from utils import recent_file
    original_write = recent_file.atomic_write_json
    written = False

    class InterruptedProcess(BaseException):
        pass

    def interrupted_apply(*args, **kwargs):
        nonlocal written
        if failure == 'before_native':
            raise OSError('synthetic interruption before native write')
        applied = original_apply(*args, **kwargs)
        written = True
        if failure == 'after_native':
            raise OSError('synthetic interruption after native write')
        return applied

    def unavailable_database(*args):
        if written and failure == 'database':
            raise sqlite3.OperationalError('synthetic database unavailable after native write')
        return original_connect(*args)

    def interrupted_replace(path, *args, **kwargs):
        if failure == 'native_replace' and Path(path) == left[1]:
            raise OSError('synthetic interruption before atomic replacement')
        result = original_write(path, *args, **kwargs)
        if failure == 'after_replace' and Path(path) == left[1]:
            raise InterruptedProcess()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(left[0].adapter, 'apply', interrupted_apply)
        patch.setattr(recent_module, 'store_connection', unavailable_database)
        patch.setattr(recent_file, 'atomic_write_json', interrupted_replace)
        with pytest.raises((OSError, sqlite3.OperationalError, InterruptedProcess)):
            await left[0].sync(DOMAIN, 'Role', server.request, commit)
    native_text = 'base X' if failure in ('before_native', 'native_replace') else 'remote A'
    assert left[0].adapter.read('Role')['entries'][0]['text'] == native_text
    assert left[0].state(DOMAIN.key())['base'][0]['text'] == 'base X'
    if local_edit != 'none':
        payload = json.loads(left[1].read_text())
        if local_edit == 'append':
            payload.append(row('human', 'genuine local addition', recent_memory_id='e' * 32))
        elif local_edit == 'memo':
            payload[0]['data']['content'] = 'genuine local memo'
        else:
            payload = []
        write_recent_payload(left[1], payload)
    write_recent_payload(right[1], [row('system', 'newer remote B')])
    await right[0].sync(DOMAIN, 'Role', server.request, commit)
    requests_before = len(server.requests)
    adapter = RecentMemoryAdapter(left[0].adapter.config)
    restarted = RecentMemorySync(left[0].path, adapter)
    await restarted.sync(DOMAIN, 'Role', server.request, commit)
    expected = [] if local_edit == 'clear' else [entry(role='memo', text=(
        'genuine local memo' if local_edit == 'memo' else 'newer remote B'))]
    if local_edit == 'append':
        expected.append(entry('e', 'genuine local addition'))
    assert server.rows == expected
    assert restarted.adapter.read('Role')['entries'] == expected
    if local_edit == 'none':
        assert len(server.requests) == requests_before
    for _, _, archive, digest in (left, right):
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest


@pytest.mark.asyncio
async def test_download_and_separate_memory_process_preserve_both_saves(devices, monkeypatch, tmp_path):
    import subprocess
    import sys
    import time
    from memory import recent_sync as native

    sync, path, archive, digest = devices('separate-writer', [row('system', 'base memo')])
    server = Server()
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    await server.request('PUT', f'/v1/chat-sync/characters/{UID}/recent-memory', canonical({
        'operationId': 'f' * 32, 'upserts': [entry(role='memo', text='remote memo')], 'removedIds': []}))
    ready, done = tmp_path / 'writer-ready', tmp_path / 'writer-done'
    child = '''
import json,sys
from pathlib import Path
from utils.recent_file import recent_file_access,read_recent_text_unlocked,write_recent_payload_unlocked
Path(sys.argv[2]).touch()
with recent_file_access(sys.argv[1]) as path:
    rows=json.loads(read_recent_text_unlocked(path))
    rows.append({'type':'human','data':{'content':'native process chat','metadata':{'recent_memory_id':'e'*32,'recent_memory_time':None}}})
    write_recent_payload_unlocked(path,rows)
Path(sys.argv[3]).touch()
'''
    original = native.write_recent_payload_unlocked
    processes = []

    def download_write(target, payload, **kwargs):
        process = subprocess.Popen([sys.executable, '-c', child, str(path), str(ready), str(done)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        processes.append(process)
        budget = WaitBudget(5)
        while not ready.exists() and not budget.spent():
            time.sleep(0.01)
        assert ready.exists(), 'separate writer did not start'
        time.sleep(0.15)
        return original(target, payload, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(native, 'write_recent_payload_unlocked', download_write)
            await sync.sync(DOMAIN, 'Role', server.request, commit)
        for process in processes:
            _, stderr = process.communicate(timeout=5)
            assert process.returncode == 0, stderr
        assert done.exists()
        expected = [entry(role='memo', text='remote memo'), entry('e', 'native process chat')]
        assert sync.adapter.read('Role')['entries'] == expected
        await sync.sync(DOMAIN, 'Role', server.request, commit)
        assert server.rows == expected
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)


def test_native_download_receipts_survive_later_writes_and_remain_domain_scoped(devices):
    sync, path, _, _ = devices('native-receipts', [row('system', 'old memo')])
    from utils.recent_file import write_recent_payload

    first = (DOMAIN.key(), '1' * 32)
    other = (DOMAIN.key() + '/other-owner', '2' * 32)
    local = sync.adapter.read('Role')
    assert sync.adapter.apply('Role', [entry(role='memo', text='download A')], local['fingerprint'], receipt=first)
    local = sync.adapter.read('Role')
    assert sync.adapter.apply('Role', [entry(role='memo', text='download B')], local['fingerprint'], receipt=other)
    write_recent_payload(path, [])
    adapter = RecentMemoryAdapter(sync.adapter.config)
    assert adapter.applied('Role', first) is True
    assert adapter.applied('Role', other) is True
    assert adapter.applied('Role', (first[0], '3' * 32)) is False


def test_native_write_receipts_do_not_cross_legacy_files_in_the_same_directory(tmp_path):
    from utils import recent_file

    first = tmp_path / 'recent_One.json'
    second = tmp_path / 'recent_Two.json'
    receipt = ('one', '1' * 32)
    with recent_file.recent_file_access(first) as path:
        recent_file.write_recent_payload_unlocked(path, [row('system', 'download A')], receipt=receipt)
    recent_file.write_recent_payload(second, [row('system', 'unrelated local edit')])
    with recent_file.recent_file_access(first) as path:
        assert recent_file.read_recent_write_receipt_unlocked(path, *receipt) is True


def test_native_write_receipt_moves_with_a_legacy_character_rename(tmp_path):
    from utils import recent_file
    from utils.character_memory import rename_character_memory_storage

    config = SimpleNamespace(memory_dir=tmp_path, project_memory_dir=tmp_path)
    old = tmp_path / 'recent_Old.json'
    receipt = ('stable-domain', '1' * 32)
    with recent_file.recent_file_access(old) as path:
        recent_file.write_recent_payload_unlocked(path, [row('system', 'download A')], receipt=receipt)
    rename_character_memory_storage(config, 'Old', 'New')
    adapter = RecentMemoryAdapter(config)
    assert adapter.applied('New', receipt) is True
    assert adapter.read('New')['entries'][0]['text'] == 'download A'


def test_uncertain_native_receipt_blocks_sync_but_allows_a_local_save(tmp_path):
    from utils import recent_file

    path = tmp_path / 'recent.json'
    receipt = ('domain', '1' * 32)
    with recent_file.recent_file_access(path) as resolved:
        recent_file.write_recent_payload_unlocked(resolved, [row('system', 'download A')], receipt=receipt)
    path.write_text(json.dumps([row('system', 'externally restored memory')]))
    recent_file.write_recent_payload(path, [row('system', 'normal local save')])
    assert json.loads(path.read_text())[0]['data']['content'] == 'normal local save'
    with recent_file.recent_file_access(path) as resolved:
        with pytest.raises(ValueError, match='recent_write_receipt_conflict'):
            recent_file.read_recent_write_receipt_unlocked(resolved, *receipt)


def test_failed_replacement_keeps_the_old_file_and_a_clean_retry(devices, monkeypatch):
    """A write interrupted after the temp file is complete still leaves only the old content."""
    sync, path, _, _ = devices('interrupted', [row('human', 'old chat')])
    local = sync.adapter.read('Role')
    before = path.read_bytes()
    receipt = ('domain', '1' * 32)

    def busy(*args):
        raise OSError('synthetic replace failure')

    with monkeypatch.context() as patch:
        patch.setattr('utils.file_utils._replace_with_busy_retry', busy)
        with pytest.raises(OSError, match='synthetic replace failure'):
            sync.adapter.apply('Role', [entry('c', 'download')], local['fingerprint'], receipt=receipt)
    assert path.read_bytes() == before
    assert sorted(item.name for item in path.parent.iterdir() if item.name.endswith('.tmp')) == []
    assert sync.adapter.applied('Role', receipt) is False
    assert sync.adapter.apply('Role', [entry('c', 'download')], local['fingerprint'], receipt=('domain', '2' * 32)) is True
    assert sync.adapter.read('Role')['entries'][0]['text'] == 'download'


@pytest.mark.asyncio
async def test_unverified_replacement_never_advances_the_sync_base(devices, monkeypatch):
    """Otherwise the next diff would upload the rows the file never received as deletions."""
    from utils import recent_file

    sync, path, _, _ = devices('unverified', [row('human', 'old chat')])
    server = Server()
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    base = sync.state(DOMAIN.key())['base']
    uploads = list(server.requests)
    server.rows = server.rows + [entry('c', 'from another device')]
    before = path.read_bytes()
    real_write = recent_file.atomic_write_json

    def lost_replacement(target, payload, **kwargs):
        if Path(target) != path:
            real_write(target, payload, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(recent_file, 'atomic_write_json', lost_replacement)
        result = await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert result['hasMore'] is True and result['changed'] is False
    assert path.read_bytes() == before
    assert sync.state(DOMAIN.key())['base'] == base
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert server.requests == uploads
    assert {item['text'] for item in sync.adapter.read('Role')['entries']} == {'old chat', 'from another device'}


@pytest.mark.asyncio
async def test_truncated_replacement_blocks_upload_and_keeps_the_base(devices, monkeypatch):
    """If bytes ever land incomplete, the hash check stops the base and nothing reaches the cloud."""
    from utils import recent_file

    sync, path, _, _ = devices('truncated-write', [row('human', 'old chat')])
    server = Server()
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    base = sync.state(DOMAIN.key())['base']
    uploads = list(server.requests)
    server.rows = server.rows + [entry('c', 'from another device')]

    real_write = recent_file.atomic_write_json

    def truncated(target, payload, **kwargs):
        if Path(target) != path:
            real_write(target, payload, **kwargs)
        else:
            path.write_text(json.dumps(payload, **kwargs)[:10], encoding='utf-8')

    with monkeypatch.context() as patch:
        patch.setattr(recent_file, 'atomic_write_json', truncated)
        with pytest.raises(ValueError, match='^recent_write_receipt_conflict$'):
            await sync.sync(DOMAIN, 'Role', server.request, commit)
    landed = path.read_bytes()
    assert sync.state(DOMAIN.key())['base'] == base
    with pytest.raises(ValueError, match='^recent_write_receipt_conflict$'):
        await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert server.requests == uploads
    assert path.read_bytes() == landed


@pytest.mark.asyncio
@pytest.mark.parametrize('broken', ['', '[{"type":"human","data":{"content":"cut o'])
async def test_incomplete_local_file_is_neither_uploaded_nor_overwritten_by_sync(devices, broken):
    sync, path, _, _ = devices('incomplete-local', [row('human', 'old chat')])
    server = Server()
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    base = sync.state(DOMAIN.key())['base']
    uploads = list(server.requests)
    server.rows = server.rows + [entry('c', 'from another device')]
    path.write_text(broken)
    with pytest.raises(ValueError):
        await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert path.read_text() == broken
    assert server.requests == uploads
    assert sync.state(DOMAIN.key())['base'] == base


@pytest.mark.parametrize('broken', [b'', b'[{"type":"human","data":{"content":"cut o', b'{"not":"a list"}', b'\xff\xfe\xff'])
def test_unreadable_reports_damaged_content_without_touching_it(devices, broken):
    sync, path, _, _ = devices('damaged', [row('human', 'old chat')])
    assert sync.adapter.unreadable('Role') is False
    path.write_bytes(broken)
    assert sync.adapter.unreadable('Role') is True
    assert path.read_bytes() == broken
    path.write_text(json.dumps([row('human', 'repaired')]))
    assert sync.adapter.unreadable('Role') is False


def test_unreadable_says_nothing_when_the_content_was_not_inspected(devices, monkeypatch):
    from utils import recent_file

    sync, path, _, _ = devices('not-inspected', [row('human', 'old chat')])
    path.unlink()
    assert sync.adapter.unreadable('Role') is False, 'a missing file is an empty history'
    path.write_text('{')

    def access(error):
        def raising(*args, **kwargs):
            raise error
        return raising

    with monkeypatch.context() as patch:
        patch.setattr('memory.recent_sync.recent_file_access', access(recent_file.RecentFileLockTimeout('busy')))
        assert sync.adapter.unreadable('Role') is False
    with monkeypatch.context() as patch:
        patch.setattr('memory.recent_sync.recent_file_access', access(recent_file.RecentFileDeletedError('gone')))
        assert sync.adapter.unreadable('Role') is False
    with monkeypatch.context() as patch:
        patch.setattr(sync.adapter, 'path', access(ValueError('invalid name')))
        assert sync.adapter.unreadable('Role') is False


@pytest.mark.asyncio
async def test_status_reports_a_damaged_file_and_clears_once_repaired(tmp_path, monkeypatch):
    """The notice must not leave the block a recorded failure would: repair alone resumes sync."""
    import httpx2 as httpx
    from tests.unit.test_chat_sync_runtime import SyntheticService, setup_runtime

    monkeypatch.setattr('memory.recent_sync.assert_cloudsave_writable', lambda *args, **kwargs: None)
    path = tmp_path / 'memory' / 'Neko' / 'recent.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([row('human', 'current chat')]))
    remote = Server()

    class RecentService(SyntheticService):
        async def request(self, request):
            if request.url.path.endswith(('/recent-memory', '/recent-memory/view')):
                return httpx.Response(200, json=await remote.request(request.method, request.url.path, request.content or None))
            return await super().request(request)

    service = RecentService()
    service.owner = OWNER
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path / 'memory', project_memory_dir=tmp_path / 'memory'))
    runtime, _, _ = setup_runtime(tmp_path, service, recent_memory_adapter=adapter)
    code = 'recent_memory_file_unreadable'

    async def diagnostics():
        return (await runtime.status())['bindings'][0]['localMemoryDiagnostics']

    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Neko')
        presence = await runtime.session_presence_provider()
        assert await diagnostics() == []
        await runtime._channel_pass(UID, 'pull', presence=presence)
        uploads = list(remote.requests)
        path.write_text('[{"cut')
        assert await diagnostics() == [code]
        assert path.read_text() == '[{"cut'
        # Sync still refuses the file, and neither the refusal nor the status read records a failure.
        with pytest.raises(ValueError):
            await runtime._channel_pass(UID, 'pull', presence=presence)
        assert runtime.scheduler.last_error(DOMAIN.key()) is None
        assert remote.requests == uploads
        # A paused role is not reported on.
        await runtime.pause(UID)
        assert await diagnostics() == []
        await runtime.enable(UID, 'Neko')
        assert await diagnostics() == [code]
        # A role whose name cannot be resolved must not break the whole status read.
        resolve = runtime.recent_character_name

        async def failing(_uid):
            raise OSError('synthetic characters read failure')

        runtime.recent_character_name = failing
        assert await diagnostics() == []
        runtime.recent_character_name = resolve

        path.write_text(json.dumps([row('human', 'current chat'), row('human', 'written after the repair')]))
        assert await diagnostics() == []
        runtime.scheduler.request_check(DOMAIN.key(), 'pull')
        with closing(runtime.scheduler._connect()) as conn, conn:
            conn.execute("UPDATE scheduler_tasks SET retry_at=0 WHERE domain=? AND channel='pull'", (DOMAIN.key(),))
        result = await runtime._channel_pass(UID, 'pull', presence=presence)
        assert result is not None and result['uploaded'] >= 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('broken_sidecar, code', [
    (False, 'recent_write_receipt_conflict'),
    (True, 'invalid_recent_write_receipt'),
])
async def test_unconfirmed_write_stays_blocked_and_reports_its_real_cause(tmp_path, monkeypatch, broken_sidecar, code):
    """Reporting is the chosen response: neither re-enabling nor a local save releases the block."""
    import httpx2 as httpx
    from contextlib import closing
    from services.chat_sync.writer import store_connection
    from tests.unit.test_chat_sync_runtime import SyntheticService, setup_runtime
    from utils import recent_file

    monkeypatch.setattr('memory.recent_sync.assert_cloudsave_writable', lambda *args, **kwargs: None)
    path = tmp_path / 'memory' / 'Neko' / 'recent.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([row('human', 'current chat')]))
    remote = Server()

    class RecentService(SyntheticService):
        recent_requests = 0

        async def request(self, request):
            if request.url.path.endswith(('/recent-memory', '/recent-memory/view')):
                self.recent_requests += 1
                return httpx.Response(200, json=await remote.request(request.method, request.url.path, request.content or None))
            return await super().request(request)

    service = RecentService()
    service.owner = OWNER
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path / 'memory', project_memory_dir=tmp_path / 'memory'))
    runtime, _, _ = setup_runtime(tmp_path, service, recent_memory_adapter=adapter)
    key, token = DOMAIN.key(), '1' * 32
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Neko')
        presence = await runtime.session_presence_provider()
        with recent_file.recent_file_access(path) as resolved:
            recent_file.write_recent_payload_unlocked(resolved, [row('human', 'downloaded')], receipt=(key, token))
        with closing(store_connection(runtime.recent_memory.path)) as conn, conn:
            conn.execute('INSERT OR REPLACE INTO recent_memory_apply VALUES(?,?,?,?)', (key, token, '[]', 1))
        path.write_text(json.dumps([row('human', 'restored outside the writer')]))
        if broken_sidecar:
            Path(recent_file.recent_sidecar_path(path, recent_file._write_receipts_filename(path))).write_text('{')

        with pytest.raises(ValueError, match=f'^{code}$'):
            await runtime._channel_pass(UID, 'pull', presence=presence)
        assert runtime.scheduler.last_error(key) == code
        status = await runtime.status()
        assert status['bindings'][0]['lastSyncError'] == code
        await runtime.pause(UID)
        await runtime.enable(UID, 'Neko')
        with pytest.raises(ValueError, match=f'^{code}$'):
            await runtime._channel_pass(UID, 'pull', presence=presence)
        recent_file.write_recent_payload(path, [row('human', 'normal local save still works')])
        assert json.loads(path.read_text())[0]['data']['content'] == 'normal local save still works'
        assert service.recent_requests == 0
        assert remote.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_recovered_download_keeps_shared_ids_out_of_a_later_exclusion(devices, monkeypatch):
    sync, _, _, _ = devices('excluded-after-failure', [])
    server = Server()
    server.rows = [entry('c', 'already downloaded from cloud')]
    original = sync.adapter.apply

    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('synthetic database confirmation interruption')

    with monkeypatch.context() as patch:
        patch.setattr(sync.adapter, 'apply', interrupted)
        with pytest.raises(OSError):
            await sync.sync(DOMAIN, 'Role', server.request, commit)
    sync.exclude(DOMAIN.key(), ['c' * 32])
    restarted = RecentMemorySync(sync.path, RecentMemoryAdapter(sync.adapter.config))
    await restarted.sync(DOMAIN, 'Role', server.request, commit)
    assert server.rows == [entry('c', 'already downloaded from cloud')]
    assert server.requests == []
    assert restarted.state(DOMAIN.key())['excluded'] == []


@pytest.mark.asyncio
async def test_concurrent_equal_text_messages_keep_separate_identities(devices):
    left = devices("left", [row("human", "same")])[0]
    right = devices("right", [row("human", "same")])[0]
    server = Server()
    await left.sync(DOMAIN, "Role", server.request, commit)
    await right.sync(DOMAIN, "Role", server.request, commit)
    await left.sync(DOMAIN, "Role", server.request, commit)
    assert len(server.rows) == 2
    assert len({item["id"] for item in server.rows}) == 2


def test_removed_projection_cannot_be_resurrected_by_a_late_device():
    original = entry()
    rows, hidden = merge([original], [], {"operationId": "c" * 32, "upserts": [], "removedIds": [original["id"]]})
    rows, _ = merge(rows, hidden, {"operationId": "d" * 32, "upserts": [original], "removedIds": []})
    assert rows == []


def test_protocol_rejects_archive_metadata_and_wrong_owner():
    with pytest.raises(ValueError):
        changes([], [{**entry(), "metadata": {"archive": "private"}}])
    with pytest.raises(ValueError):
        snapshot({"schemaVersion": 1, "ownerId": "other", "characterSyncId": UID, "revision": 1, "entries": []}, OWNER, UID)


@pytest.mark.asyncio
async def test_opted_out_existing_memory_stays_local_until_explicitly_included(devices):
    sync, _, _, _ = devices('private', [row('system', 'private memo'), row('human', 'private chat')])
    local = sync.adapter.read('Role')['entries']
    sync.exclude(DOMAIN.key(), [item['id'] for item in local])
    server = Server()
    server.rows = [entry(role='memo', text='remote memo'), entry('c', 'remote chat')]
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert server.requests == []
    assert {item['text'] for item in sync.adapter.read('Role')['entries']} == {'private memo', 'private chat', 'remote chat'}
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert server.requests == []
    sync.exclude(DOMAIN.key(), [])
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert {item['text'] for item in server.rows} == {'private memo', 'private chat', 'remote chat'}


@pytest.mark.asyncio
async def test_late_edit_and_active_conversation_defer_download_without_losing_changes(devices):
    sync, path, _, _ = devices('race', [])
    server = Server()
    server.rows = [entry('c', 'from phone')]
    busy = [False]

    async def request(method, endpoint, body):
        value = await server.request(method, endpoint, body)
        if method == 'GET' or endpoint.endswith('/view'):
            busy[0] = True
        return value

    result = await sync.sync(DOMAIN, 'Role', request, commit, can_apply=lambda: not busy[0])
    assert result['hasMore'] and json.loads(path.read_text()) == []

    async def late_edit(method, endpoint, body):
        value = await server.request(method, endpoint, body)
        if method == 'GET' or endpoint.endswith('/view'):
            path.write_text(json.dumps([row('human', 'local edit during download')]))
        return value

    result = await sync.sync(DOMAIN, 'Role', late_edit, commit)
    assert result['hasMore']
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert {item['text'] for item in server.rows} == {'from phone', 'local edit during download'}


@pytest.mark.asyncio
async def test_remote_timestamp_survives_projection_roundtrip(devices):
    sync, _, _, _ = devices('timestamps', [])
    server = Server()
    server.rows = [{**entry('c', 'known time'), 'originalTime': '1791534030123'}]
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert server.requests == []
    assert sync.adapter.read('Role')['entries'] == server.rows


@pytest.mark.asyncio
async def test_visible_legacy_and_multimodal_text_sync_without_exporting_or_stripping_local_images(devices):
    image = {'type': 'image_url', 'image_url': {'url': 'local private image'}}
    sync, path, _, _ = devices('mixed', [
        {'role': 'user', 'content': 'legacy chat'},
        row('human', [{'type': 'text', 'text': 'photo caption'}, image]),
    ])
    server = Server()
    server.rows = [entry('e', 'remote addition')]
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    assert {item['text'] for item in server.rows} == {'legacy chat', 'photo caption', 'remote addition'}
    assert 'local private image' not in canonical(server.rows).decode()
    saved = json.loads(path.read_text())
    assert any(isinstance(item.get('data', {}).get('content'), list) and image in item['data']['content'] for item in saved)


@pytest.mark.asyncio
@pytest.mark.parametrize('pause_during_download', [False, True])
async def test_runtime_uses_only_recent_endpoint_and_checks_binding_before_applying(tmp_path, monkeypatch, pause_during_download):
    import httpx2 as httpx
    from tests.unit.test_chat_sync_runtime import SyntheticService, setup_runtime

    monkeypatch.setattr('memory.recent_sync.assert_cloudsave_writable', lambda *args, **kwargs: None)
    path = tmp_path / 'memory' / 'Neko' / 'recent.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([row('system', 'memo'), row('human', 'current chat')]))
    remote = Server()

    class RecentService(SyntheticService):
        async def request(self, request):
            if request.url.path.endswith(('/recent-memory', '/recent-memory/view')):
                self.requests.append(request)
                assert request.headers['X-Neko-Chat-Binding'] == 'c' * 32
                value = await remote.request(request.method, request.url.path, request.content or None)
                if request.method == 'GET' or request.url.path.endswith('/view'):
                    value['entries'].append(entry('f', 'from phone'))
                    if pause_during_download:
                        await runtime.pause(UID)
                return httpx.Response(200, json=value)
            assert '/batches/' not in request.url.path and not request.url.path.endswith('/changes')
            return await super().request(request)

    service = RecentService()
    service.owner = OWNER
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path / 'memory', project_memory_dir=tmp_path / 'memory'))
    runtime, _, _ = setup_runtime(tmp_path, service, recent_memory_adapter=adapter)
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Neko')
        presence = await runtime.session_presence_provider()
        if pause_during_download:
            with pytest.raises(ValueError, match='chat_sync_binding_changed'):
                await runtime._channel_pass(UID, 'pull', presence=presence)
            assert [item['data']['content'] for item in json.loads(path.read_text())] == ['memo', 'current chat']
        else:
            result = await runtime._channel_pass(UID, 'pull', presence=presence)
            assert result['uploaded'] == 2
            assert [item['data']['content'] for item in json.loads(path.read_text())] == ['memo', 'current chat', 'from phone']
            assert runtime.recent_memory.state(DOMAIN.key())['revision'] == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_cloud_expiry_keeps_local_rows_memo_and_archive_and_does_not_reupload(devices):
    sync, path, archive, before = devices('expiry', [row('system', '先前对话的备忘录: keep memo'), row('human', 'keep chat')])
    server = Server()
    await sync.sync(DOMAIN, 'Role', server.request, commit)
    local = sync.adapter.read('Role')['entries']
    uploaded_before = list(server.requests)
    server.rows = []
    async def expired(method, endpoint, body):
        value = await server.request(method, endpoint, body)
        if endpoint.endswith('/view'):
            value['expiredIds'] = [entry['id'] for entry in local]
        return value
    result = await sync.sync(DOMAIN, 'Role', expired, commit)
    assert not result['changed'] and not result['hasMore']
    assert sync.adapter.read('Role')['entries'] == local
    assert sync.state(DOMAIN.key())['base'] == local
    await sync.sync(DOMAIN, 'Role', expired, commit)
    assert server.requests == uploaded_before
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == before
