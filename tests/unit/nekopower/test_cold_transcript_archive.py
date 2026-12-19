# -*- coding: utf-8 -*-
"""Unit tests for 7-day cold NekoPower transcript gzip archiving and transparent read/fork/reopen."""

from __future__ import annotations

import gzip
import os
import threading
import time
from pathlib import Path

import pytest

from nekopower.host import records
from nekopower.host.ledger import Ledger
from nekopower.host.paths import HostPaths, TRANSCRIPT_ARCHIVE_NAME, TRANSCRIPT_NAME
from nekopower.host.space import TaskAgentSpace
from nekopower.host.space_keeper import SpaceKeeper
from nekopower.runtime.fork import fork_record
from nekopower.runtime.loop.messages import AssistantMessage, UserMessage
from nekopower.runtime.loop.session import MessageEntry
from nekopower.runtime.loop.session.jsonl import entry_to_json_line
from nekopower.runtime.session import SessionRecorder
from nekopower.runtime.transcript_io import (
    TranscriptTooLargeError,
    compress_transcript,
    decompress_transcript,
    has_transcript,
    read_transcript_bytes,
)


def _write_sample_transcript(session_dir: Path, *, repeat: int = 25) -> bytes:
    session_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    parent_id: str | None = None
    for idx in range(repeat):
        u = MessageEntry(
            parent_id=parent_id,
            message=UserMessage(content=f"Turn {idx}: please inspect architecture note alpha-{idx}."),
        )
        lines.append(entry_to_json_line(u))
        parent_id = u.id
        a = MessageEntry(
            parent_id=parent_id,
            message=AssistantMessage(
                content=f"Reviewed architecture note alpha-{idx}; summary repeated for compression test."
            ),
        )
        lines.append(entry_to_json_line(a))
        parent_id = a.id
    raw = "".join(lines).encode("utf-8")
    (session_dir / TRANSCRIPT_NAME).write_bytes(raw)
    return raw


def test_compress_read_records_fork_and_reopen_roundtrip(tmp_path):
    """Compressed ``transcript.jsonl.gz`` shrinks on disk, stays readable/forkable, and restores on reopen."""
    session_dir = tmp_path / "sessions" / "sess-cold-1"
    raw = _write_sample_transcript(session_dir, repeat=30)
    old_mtime = time.time() - 10 * 86400
    os.utime(session_dir / TRANSCRIPT_NAME, (old_mtime, old_mtime))

    outcome = compress_transcript(session_dir)
    assert outcome is not None
    bytes_before, bytes_after = outcome
    assert bytes_before == len(raw)
    assert 0 < bytes_after < bytes_before
    assert not (session_dir / TRANSCRIPT_NAME).exists()
    archived = session_dir / TRANSCRIPT_ARCHIVE_NAME
    assert archived.is_file()
    assert abs(archived.stat().st_mtime - old_mtime) < 2.0
    assert has_transcript(session_dir)
    assert read_transcript_bytes(session_dir) == raw

    # records.py search / page / whole_entry transparently read .jsonl.gz without decompressing to disk.
    hits, total = records.search_record(
        session_dir / TRANSCRIPT_NAME,
        "alpha-12",
        hits=5,
        excerpt_tokens=80,
        max_bytes=10 * 1024 * 1024,
    )
    assert total >= 2
    assert hits
    page = records.read_page(
        archived,
        None,
        5,
        entry_tokens=120,
        scan_bytes=1024 * 1024,
    )
    assert len(page["entries"]) == 5
    whole = records.read_whole_entry(
        archived,
        page["entries"][-1]["at"],
        entry_tokens=200,
        max_bytes=1024 * 1024,
    )
    assert whole["text"]
    assert not (session_dir / TRANSCRIPT_NAME).exists()

    # fork_record forks directly from compressed source without touching source dir.
    fork_dir = tmp_path / "sessions" / "sess-fork-1"
    fork_dir.mkdir(parents=True)
    forked = fork_record(session_dir, fork_dir)
    assert forked.entries == 60
    assert (fork_dir / TRANSCRIPT_NAME).is_file()
    assert not (session_dir / TRANSCRIPT_NAME).exists()

    # Reopening via SessionRecorder transparently decompresses back to transcript.jsonl.
    recorder = SessionRecorder(session_dir / TRANSCRIPT_NAME)
    entries = recorder._read_blocking()
    assert len(entries) == 60
    assert (session_dir / TRANSCRIPT_NAME).is_file()
    assert not archived.exists()


def test_gzip_bomb_rejected_by_decompressed_byte_cap(tmp_path):
    """Reading a compressed transcript enforces the decompressed byte cap against gzip bombs."""
    session_dir = tmp_path / "sessions" / "sess-bomb"
    session_dir.mkdir(parents=True)
    archived = session_dir / TRANSCRIPT_ARCHIVE_NAME
    with gzip.open(archived, "wb") as gz:
        gz.write(b"x" * 200_000)

    with pytest.raises(TranscriptTooLargeError):
        read_transcript_bytes(archived, max_bytes=4_096)


@pytest.mark.asyncio
async def test_space_keeper_archives_7d_to_30d_and_cleans_over_30d(tmp_path):
    """SpaceKeeper compresses 7..30d inactive transcripts, leaves <7d untouched, and cleans >30d archives."""
    paths = HostPaths(tmp_path / "nekopower")
    now = [1_800_000_000.0]
    ledger = Ledger(paths.ledger_db, clock=lambda: now[0])
    await ledger.open()
    space = TaskAgentSpace(paths.space, ledger=ledger, clock=lambda: now[0])

    try:
        sess_fresh = await ledger.create_session(kind="project", project="demo", lanlan_name="Lan")
        sess_cold = await ledger.create_session(kind="project", project="demo", lanlan_name="Lan")
        sess_expired = await ledger.create_session(kind="project", project="demo", lanlan_name="Lan")

        # Backdate session last_active_at: 2 days, 12 days, and 40 days ago.
        await ledger.run(
            lambda conn: (
                conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (now[0] - 2 * 86400, sess_fresh.id)),
                conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (now[0] - 12 * 86400, sess_cold.id)),
                conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (now[0] - 40 * 86400, sess_expired.id)),
            )
        )

        def dir_of(session):
            return paths.session_dir(session.id, session.project)

        _write_sample_transcript(dir_of(sess_fresh), repeat=10)
        _write_sample_transcript(dir_of(sess_cold), repeat=15)
        _write_sample_transcript(dir_of(sess_expired), repeat=10)
        # Pre-compress expired session to verify >30d cleanup deletes .jsonl.gz as well.
        assert compress_transcript(dir_of(sess_expired)) is not None

        loop_thread = threading.get_ident()

        def resolve_session(session):
            # The directory resolver may inspect a registered driver's receipt.
            assert threading.get_ident() != loop_thread
            return dir_of(session)

        keeper = SpaceKeeper(
            space=space,
            ledger=ledger,
            session_dir_of=resolve_session,
            clock=lambda: now[0],
        )

        archived_summary = await keeper.archive_cold_transcripts_now()
        assert archived_summary["archived"] == 1
        assert archived_summary["saved_bytes"] > 0

        # Fresh (<7d) remains plain; cold (12d) is compressed; expired (40d) stays ready for cleanup.
        assert (dir_of(sess_fresh) / TRANSCRIPT_NAME).is_file()
        assert not (dir_of(sess_fresh) / TRANSCRIPT_ARCHIVE_NAME).exists()
        assert not (dir_of(sess_cold) / TRANSCRIPT_NAME).exists()
        assert (dir_of(sess_cold) / TRANSCRIPT_ARCHIVE_NAME).is_file()
        assert (dir_of(sess_expired) / TRANSCRIPT_ARCHIVE_NAME).is_file()

        cleaned = await keeper.clean_expired_sessions_now()
        assert cleaned["cleaned"] == 1
        assert not (dir_of(sess_expired) / TRANSCRIPT_ARCHIVE_NAME).exists()
        assert (dir_of(sess_cold) / TRANSCRIPT_ARCHIVE_NAME).is_file()
    finally:
        await ledger.close()


def test_transcript_io_falls_back_from_missing_gz_to_restored_plain(tmp_path):
    """Callers holding a resolved ``transcript.jsonl.gz`` path still read cleanly after concurrent restore to plain."""
    from nekopower.runtime.transcript_io import open_transcript_binary

    session_dir = tmp_path / "sessions" / "sess-fallback"
    raw = _write_sample_transcript(session_dir, repeat=5)
    assert compress_transcript(session_dir) is not None
    archived_path = session_dir / TRANSCRIPT_ARCHIVE_NAME
    assert archived_path.is_file()

    # Restore plain transcript (deletes .jsonl.gz), simulating concurrent resume after path resolution.
    assert decompress_transcript(session_dir) == session_dir / TRANSCRIPT_NAME
    assert not archived_path.exists()

    # Passing the stale .jsonl.gz path transparently falls back to transcript.jsonl.
    assert read_transcript_bytes(archived_path) == raw
    handle, size = open_transcript_binary(archived_path)
    try:
        assert size == len(raw)
        assert handle.read() == raw
    finally:
        handle.close()


def test_compress_transcript_skips_files_exceeding_recovery_cap(tmp_path):
    """Plain transcripts larger than ``max_source_bytes`` are skipped so archiving never traps them behind the cap."""
    session_dir = tmp_path / "sessions" / "sess-huge"
    raw = _write_sample_transcript(session_dir, repeat=10)
    plain_path = session_dir / TRANSCRIPT_NAME

    outcome = compress_transcript(session_dir, max_source_bytes=len(raw) - 1)
    assert outcome is None
    assert plain_path.is_file()
    assert plain_path.read_bytes() == raw
    assert not (session_dir / TRANSCRIPT_ARCHIVE_NAME).exists()


@pytest.mark.asyncio
async def test_service_transcript_reresolves_when_gz_swapped_to_plain(tmp_path, monkeypatch):
    """If ``.jsonl.gz`` is decompressed & unlinked between resolve and stat, ``service.transcript`` re-resolves to plain."""
    from nekopower.runtime import transcript_io
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host
    from tests.unit.nekopower.plugin_server_fake import FakePluginServer

    server = FakePluginServer.install(monkeypatch)
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    try:
        sess = await host.ledger.create_session(
            kind="project", project="swap-demo", lanlan_name="Lan", workdir=str(tmp_path)
        )
        session_dir = host.task_agents.session_dir_of(sess)
        _write_sample_transcript(session_dir, repeat=3)
        assert compress_transcript(session_dir) is not None
        gz_path = session_dir / TRANSCRIPT_ARCHIVE_NAME
        assert gz_path.is_file()

        real_resolve = transcript_io.resolve_transcript_path
        swapped = [False]

        def _swap_on_first_resolve(sdir: Path):
            res = real_resolve(sdir)
            if not swapped[0] and res == gz_path:
                swapped[0] = True
                # Immediately decompress & unlink .gz after returning stale gz_path to simulate concurrent reopen.
                decompress_transcript(sdir)
            return res

        monkeypatch.setattr(transcript_io, "resolve_transcript_path", _swap_on_first_resolve)
        page = await host.transcript(sess.id)
        assert page is not None
        assert page["readable"] is True
        assert len(page["entries"]) > 0
        assert swapped[0] is True
    finally:
        await host.shutdown()
