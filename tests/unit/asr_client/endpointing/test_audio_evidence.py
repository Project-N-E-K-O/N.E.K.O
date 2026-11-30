from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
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

    # Wait specifically for the new non-expired run dir to finish writing AND expired-run to be removed;
    # do not match the pre-seeded "{}\n" inside expired-run.
    deadline = time.monotonic() + 10.0
    new_runs: list[Path] = []
    while True:
        try:
            entries = [d for d in target.iterdir() if d.is_dir()]
        except FileNotFoundError:
            entries = []
        new_runs = [
            d
            for d in entries
            if d.name != "expired-run" and _complete_record_count(d / "index.jsonl") >= 1
        ]
        if not old_run.exists() and len(new_runs) == 1:
            break
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"Timed out waiting for expired-run cleanup and new run write under {target}: "
                f"entries={[d.name for d in entries]}, old_exists={old_run.exists()}"
            )
        await asyncio.sleep(0.01)

    assert not old_run.exists()
    assert len(new_runs) == 1
    assert new_runs[0].name != "expired-run"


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

    def _total_bytes(root: Path) -> int:
        return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())

    def _parsed_index_files(run_dir: Path) -> list[str]:
        try:
            lines = (run_dir / "index.jsonl").read_text("utf-8").splitlines()
            return [json.loads(line)["file"] for line in lines if line.strip()]
        except (OSError, ValueError, KeyError):
            return []

    # Wait until older-run is deleted, turn-0001.wav is pruned, index.jsonl is compacted,
    # and the total disk footprint fits within the 900-byte budget.
    deadline = time.monotonic() + 10.0
    current_runs: list[Path] = []
    while True:
        current_runs = [d for d in target.iterdir() if d.is_dir()]
        if (
            not older_run.exists()
            and len(current_runs) == 1
            and not (current_runs[0] / "turn-0001.wav").exists()
            and (current_runs[0] / "turn-0002.wav").exists()
            and _parsed_index_files(current_runs[0]) == ["turn-0002.wav"]
            and _total_bytes(target) <= 900
        ):
            break
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"Timed out waiting for byte-budget pruning under {target}: "
                f"runs={[d.name for d in current_runs]}, "
                f"wavs={[p.name for d in current_runs[0].glob('turn-*.wav')] if current_runs else []}, "
                f"index={_parsed_index_files(current_runs[0]) if current_runs else []}, "
                f"total_bytes={_total_bytes(target)}"
            )
        await asyncio.sleep(0.01)

    assert not older_run.exists()
    assert len(current_runs) == 1
    wav_files = sorted(p.name for p in current_runs[0].glob("turn-*.wav"))
    assert wav_files == ["turn-0002.wav"]
    assert _parsed_index_files(current_runs[0]) == ["turn-0002.wav"]
    assert _total_bytes(target) <= 900


async def test_audio_evidence_continuously_prunes_aged_runs_and_current_run_turns(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    other_run = target / "other-run"
    other_run.mkdir(parents=True)
    (other_run / "turn-0001.wav").write_bytes(b"other-audio")
    (other_run / "index.jsonl").write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    fresh_ts = time.time() - 10
    os.utime(other_run, (fresh_ts, fresh_ts))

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

    deadline = time.monotonic() + 10.0
    current_dir: Path | None = None
    while True:
        candidates = [d for d in target.iterdir() if d.is_dir() and d != other_run]
        if (
            candidates
            and (candidates[0] / "turn-0001.wav").exists()
            and _complete_record_count(candidates[0] / "index.jsonl") >= 1
        ):
            current_dir = candidates[0]
            break
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for turn 1 to flush")
        await asyncio.sleep(0.01)

    assert other_run.exists()

    # Age both the other run directory and turn-0001.wav inside the current run beyond max_age_seconds.
    expired_ts = time.time() - 120
    os.utime(other_run, (expired_ts, expired_ts))
    turn1_wav = current_dir / "turn-0001.wav"
    os.utime(turn1_wav, (expired_ts, expired_ts))

    recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 160)
    recorder.complete(
        identity=(1, 0, 2),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    def _index_files() -> list[str]:
        try:
            lines = (current_dir / "index.jsonl").read_text("utf-8").splitlines()
            return [json.loads(line)["file"] for line in lines if line.strip()]
        except (OSError, ValueError, KeyError):
            return []

    deadline = time.monotonic() + 10.0
    while True:
        if (
            not other_run.exists()
            and not turn1_wav.exists()
            and (current_dir / "turn-0002.wav").exists()
            and _index_files() == ["turn-0002.wav"]
        ):
            break
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"Timed out waiting for continuous age pruning: other_exists={other_run.exists()}, "
                f"turn1_exists={turn1_wav.exists()}, index={_index_files()}"
            )
        await asyncio.sleep(0.01)


def test_audio_evidence_budget_continues_when_oldest_run_rmtree_fails(
    tmp_path: Path, monkeypatch
) -> None:
    from main_logic.asr_client.endpointing.smart_turn_audio_evidence import (
        _enforce_total_bytes_budget,
    )

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    locked_oldest = target / "locked-oldest"
    removable_second = target / "removable-second"
    current_run = target / "current-run"
    for d in (locked_oldest, removable_second, current_run):
        d.mkdir(parents=True)

    (locked_oldest / "turn-0001.wav").write_bytes(b"a" * 1000)
    (removable_second / "turn-0001.wav").write_bytes(b"b" * 1000)
    current_wav = current_run / "turn-0001.wav"
    current_wav.write_bytes(b"c" * 500)

    now = time.time()
    os.utime(locked_oldest, (now - 300, now - 300))
    os.utime(removable_second, (now - 200, now - 200))

    real_rmtree = shutil.rmtree

    def _failing_rmtree(path, *args, **kwargs):
        if Path(path) == locked_oldest:
            return None  # Simulate ignore_errors=True failing to delete locked_oldest.
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", _failing_rmtree)

    # Total = 2500, budget = 1600: failing to remove locked_oldest (1000B) must NOT deduct 1000B,
    # so removable_second (1000B) must still be pruned to bring total down to 1500B <= 1600B.
    _enforce_total_bytes_budget(
        target,
        current_run_dir=current_run,
        current_wav_path=current_wav,
        max_total_bytes=1600,
    )

    assert locked_oldest.exists()
    assert not removable_second.exists()
    assert current_wav.exists()
