from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import time
import wave
from pathlib import Path

import pytest

from main_logic.asr_client.endpointing.smart_turn_audio_evidence import (
    SMART_TURN_AUDIO_EVIDENCE_DIR_ENV,
    SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV,
    SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV,
    SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV,
    create_smart_turn_audio_evidence_recorder,
)


def _complete_record_count(index_path: Path) -> int:
    # Accept only complete, flushed JSON lines: the writer opens, writes, then flushes;
    # file existence alone can expose an empty file or partial line.
    try:
        lines = index_path.read_text("utf-8").splitlines()
    except OSError:
        return 0
    complete = 0
    for line in lines:
        try:
            json.loads(line)
        except ValueError:
            return complete
        complete += 1
    return complete


def _wait_for_written_run_dir(
    target: Path,
    expected_records: int = 1,
    timeout_s: float = 10.0,
) -> list[Path]:
    # Wait for persistence: close() gives the writer only a short acknowledgment window, not a disk guarantee.
    # Writes normally finish in milliseconds, but Windows CI disk delays can exceed that window; immediately
    # calling iterdir after close() can see an absent directory or newly opened empty index.
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            run_dirs = list(target.iterdir())
        except FileNotFoundError:
            run_dirs = []
        if run_dirs and all(
            _complete_record_count(d / "index.jsonl") >= expected_records
            for d in run_dirs
        ):
            return run_dirs
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"等待 {target} 落盘超时（{timeout_s}s）："
                f"run_dirs={[d.name for d in run_dirs]}，"
                f"records={[_complete_record_count(d / 'index.jsonl') for d in run_dirs]}"
            )
        time.sleep(0.01)


async def test_audio_evidence_is_off_without_explicit_opt_in(tmp_path: Path) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target)},
        repo_root=tmp_path,
    )

    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    assert recorder.enabled is False
    assert not target.exists()


async def test_audio_evidence_writes_local_wav_and_index_under_data(
    tmp_path: Path,
) -> None:
    pcm16 = b"\x01\x00\x02\x00" * 160
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
        },
        repo_root=tmp_path,
    )

    recorder.accepted_audio(identity=(1, 0, 1), pcm16=pcm16)
    recorder.complete(
        identity=(1, 0, 1),
        reason="strict_retry",
        probability=0.91,
        threshold=0.5,
    )
    await recorder.close()

    run_dirs = _wait_for_written_run_dir(target)
    assert recorder.enabled is True
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    wav_path = run_dir / "turn-0001.wav"
    index_path = run_dir / "index.jsonl"
    assert wav_path.exists()
    assert index_path.exists()

    with wave.open(str(wav_path), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.getframerate() == 16_000
        assert wav_file.readframes(wav_file.getnframes()) == pcm16

    records = [json.loads(line) for line in index_path.read_text("utf-8").splitlines()]
    assert len(records) == 1
    record = records[0]
    assert record["schema"] == "neko.smart_turn.audio_evidence.v1"
    assert record["event"] == "turn_audio"
    assert record["file"] == "turn-0001.wav"
    assert record["reason"] == "strict_retry"
    assert record["probability"] == 0.91
    assert record["threshold"] == 0.5
    assert record["pcm_sha256"] == hashlib.sha256(pcm16).hexdigest()
    assert record["duration_ms"] == 20


async def test_audio_evidence_rejects_paths_outside_repository_data(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(outside),
        },
        repo_root=tmp_path,
    )

    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    assert recorder.enabled is False
    assert not outside.exists()


async def test_audio_evidence_discards_uncompleted_audio(tmp_path: Path) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
        },
        repo_root=tmp_path,
    )

    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.discard()
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
async def test_audio_evidence_enforces_private_posix_permissions(tmp_path: Path) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
        },
        repo_root=tmp_path,
    )

    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    run_dirs = _wait_for_written_run_dir(target)
    run_dir = run_dirs[0]
    wav_path = run_dir / "turn-0001.wav"
    index_path = run_dir / "index.jsonl"
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(wav_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(index_path.stat().st_mode) == 0o600


async def test_audio_evidence_prunes_expired_runs_by_max_age(tmp_path: Path) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    old_run = target / "expired-run"
    old_run.mkdir(parents=True)
    (old_run / "turn-0001.wav").write_bytes(b"old-audio")
    (old_run / "index.jsonl").write_text("{}\n", encoding="utf-8")
    old_ts = time.time() - 3600
    os.utime(old_run, (old_ts, old_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
        },
        repo_root=tmp_path,
    )
    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    run_dirs = _wait_for_written_run_dir(target)
    assert not old_run.exists()
    assert len(run_dirs) == 1
    assert run_dirs[0].name != "expired-run"


async def test_audio_evidence_prunes_oldest_runs_and_turns_within_byte_budget(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    older_run = target / "older-run"
    older_run.mkdir(parents=True)
    (older_run / "turn-0001.wav").write_bytes(b"x" * 600)
    (older_run / "index.jsonl").write_text('{"event":"turn_audio"}\n', encoding="utf-8")
    old_ts = time.time() - 10
    os.utime(older_run, (old_ts, old_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "900",
        },
        repo_root=tmp_path,
    )
    for seq in (1, 2):
        recorder.accepted_audio(identity=(1, 0, seq), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, seq),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
    await recorder.close()

    # Wait until the current run's index records both completed turns.
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        current_runs = [d for d in target.iterdir() if d.is_dir() and d != older_run]
        if current_runs and _complete_record_count(current_runs[0] / "index.jsonl") >= 2:
            break
        await asyncio.sleep(0.01)

    assert not older_run.exists()
    current_runs = [d for d in target.iterdir() if d.is_dir()]
    assert len(current_runs) == 1
    wav_files = sorted(p.name for p in current_runs[0].glob("turn-*.wav"))
    assert "turn-0001.wav" not in wav_files
    assert "turn-0002.wav" in wav_files
