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
    old_run = target / ("1" * 32)
    old_run.mkdir(parents=True)
    (old_run / "turn-0001.wav").write_bytes(b"old-audio")
    (old_run / "index.jsonl").write_text("{}\n", encoding="utf-8")
    old_ts = time.time() - 3600
    for item in (old_run, *old_run.iterdir()):
        os.utime(item, (old_ts, old_ts))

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

    # Wait specifically for the new non-expired run dir to finish writing AND old_run to be removed;
    # do not match the pre-seeded "{}\n" inside old_run.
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
            if d != old_run and _complete_record_count(d / "index.jsonl") >= 1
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
    assert new_runs[0] != old_run


async def test_audio_evidence_prunes_oldest_runs_and_turns_within_byte_budget(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    older_run = target / ("2" * 32)
    older_run.mkdir(parents=True)
    (older_run / "turn-0001.wav").write_bytes(b"x" * 600)
    (older_run / "index.jsonl").write_text('{"event":"turn_audio"}\n', encoding="utf-8")
    old_ts = time.time() - 10
    for item in (older_run, *older_run.iterdir()):
        os.utime(item, (old_ts, old_ts))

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
                f"wavs={[p.name for p in current_runs[0].glob('turn-*.wav')] if current_runs else []}, "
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
    other_run = target / ("3" * 32)
    other_run.mkdir(parents=True)
    (other_run / "turn-0001.wav").write_bytes(b"other-audio")
    (other_run / "index.jsonl").write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    fresh_ts = time.time() - 10
    for item in (other_run, *other_run.iterdir()):
        os.utime(item, (fresh_ts, fresh_ts))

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
    for item in (other_run, *other_run.iterdir()):
        os.utime(item, (expired_ts, expired_ts))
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


def test_audio_evidence_budget_continues_when_oldest_run_unlink_fails(
    tmp_path: Path, monkeypatch
) -> None:
    from main_logic.asr_client.endpointing.smart_turn_audio_evidence import (
        _enforce_total_bytes_budget,
    )

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    locked_oldest = target / ("a" * 32)
    removable_second = target / ("b" * 32)
    current_run = target / ("c" * 32)
    for d in (locked_oldest, removable_second, current_run):
        d.mkdir(parents=True)

    (locked_oldest / "turn-0001.wav").write_bytes(b"a" * 1000)
    (removable_second / "turn-0001.wav").write_bytes(b"b" * 1000)
    current_wav = current_run / "turn-0001.wav"
    current_wav.write_bytes(b"c" * 500)

    now = time.time()
    for item in (locked_oldest, *locked_oldest.iterdir()):
        os.utime(item, (now - 300, now - 300))
    for item in (removable_second, *removable_second.iterdir()):
        os.utime(item, (now - 200, now - 200))

    real_unlink = Path.unlink

    def _failing_unlink(self: Path, *args, **kwargs):
        if self.parent == locked_oldest:
            raise PermissionError("file in use")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _failing_unlink)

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


async def test_audio_evidence_preserves_non_run_dirs_and_foreign_files(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn"
    foreign_dir = target / "models"
    foreign_dir.mkdir(parents=True)
    foreign_model = foreign_dir / "weights.bin"
    foreign_model.write_bytes(b"m" * 2000)
    root_note = target / "notes.txt"
    root_note.write_text("keep-root-note", encoding="utf-8")

    # Even inside an expired 32-hex run dir, non-evidence foreign files must stay intact.
    expired_run = target / ("d" * 32)
    expired_run.mkdir(parents=True)
    (expired_run / "turn-0001.wav").write_bytes(b"old-audio")
    (expired_run / "index.jsonl").write_text("{}\n", encoding="utf-8")
    foreign_in_run = expired_run / "keep.txt"
    foreign_in_run.write_text("keep-inside-run", encoding="utf-8")

    old_ts = time.time() - 3600
    for item in (foreign_dir, foreign_model, expired_run, *expired_run.iterdir()):
        os.utime(item, (old_ts, old_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "900",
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

    deadline = time.monotonic() + 10.0
    while True:
        new_runs = [
            d
            for d in target.iterdir()
            if d.is_dir() and d not in (foreign_dir, expired_run) and _complete_record_count(d / "index.jsonl") >= 1
        ]
        if new_runs and not (expired_run / "turn-0001.wav").exists() and not (expired_run / "index.jsonl").exists():
            break
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for foreign-file preservation check")
        await asyncio.sleep(0.01)

    assert foreign_model.read_bytes() == b"m" * 2000
    assert root_note.read_text(encoding="utf-8") == "keep-root-note"
    assert foreign_in_run.read_text(encoding="utf-8") == "keep-inside-run"


async def test_audio_evidence_budget_skips_active_sibling_recorder_dir(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    older_closed = target / ("e" * 32)
    older_closed.mkdir(parents=True)
    (older_closed / "turn-0001.wav").write_bytes(b"o" * 600)
    (older_closed / "index.jsonl").write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    old_ts = time.time() - 120
    for item in (older_closed, *older_closed.iterdir()):
        os.utime(item, (old_ts, old_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )

    # Create a sibling active run directory AFTER recorder startup so its mtime >= _started_wall_time.
    active_sibling = target / ("f" * 32)
    active_sibling.mkdir(parents=True)
    sibling_wav = active_sibling / "turn-0001.wav"
    sibling_wav.write_bytes(b"s" * 500)
    future_ts = time.time() + 5
    for item in (active_sibling, sibling_wav):
        os.utime(item, (future_ts, future_ts))

    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    deadline = time.monotonic() + 10.0
    while True:
        own_runs = [
            d
            for d in target.iterdir()
            if d.is_dir() and d not in (older_closed, active_sibling) and _complete_record_count(d / "index.jsonl") >= 1
        ]
        if own_runs and not older_closed.exists():
            break
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for sibling-safe budget eviction")
        await asyncio.sleep(0.01)

    assert not older_closed.exists()
    assert sibling_wav.exists()


async def test_audio_evidence_skips_single_turn_exceeding_total_budget(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "900",
        },
        repo_root=tmp_path,
    )
    # Fits under 900 bytes (~364B WAV + ~390B index).
    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    # 1 second of PCM16 (32,000 bytes) far exceeds the 900-byte total budget and must be skipped.
    recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 16_000)
    recorder.complete(
        identity=(1, 0, 2),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()

    run_dirs = _wait_for_written_run_dir(target, expected_records=1)
    assert len(run_dirs) == 1
    assert (run_dirs[0] / "turn-0001.wav").exists()
    assert not (run_dirs[0] / "turn-0002.wav").exists()
    total = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    assert total <= 900


async def test_audio_evidence_max_age_zero_falls_back_to_default(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recent_run = target / ("0" * 32)
    recent_run.mkdir(parents=True)
    (recent_run / "turn-0001.wav").write_bytes(b"recent-audio")
    (recent_run / "index.jsonl").write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    recent_ts = time.time() - 3600
    for item in (recent_run, *recent_run.iterdir()):
        os.utime(item, (recent_ts, recent_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "0",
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

    run_dirs = _wait_for_written_run_dir(target, expected_records=1)
    assert recent_run in run_dirs
    assert len(run_dirs) == 2


async def test_audio_evidence_enforces_root_total_budget_with_protected_sibling_run(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    sibling_run = target / ("1" * 32)
    sibling_run.mkdir(parents=True)
    sibling_wav = sibling_run / "turn-0001.wav"
    sibling_index = sibling_run / "index.jsonl"
    sibling_wav.write_bytes(b"\x00" * 800)
    sibling_index.write_text('{"file":"turn-0001.wav"}\n'.ljust(200, " "), encoding="utf-8")
    future_ts = time.time() + 10.0
    for item in (sibling_run, sibling_wav, sibling_index):
        os.utime(item, (future_ts, future_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    # Single turn fits under 1300 bytes alone, but exceeds 1300 combined with protected 1000-byte sibling.
    recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder.close()
    recorder._writer.join(timeout=5.0)
    assert not recorder._writer.is_alive()

    assert sibling_wav.exists()
    total_over = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    assert total_over <= 1300
    own_wavs = [
        p for d in target.iterdir() if d.is_dir() and d != sibling_run for p in d.glob("turn-*.wav")
    ]
    assert own_wavs == []

    target_ok = tmp_path / "data" / "smart_turn" / "audio-evidence-ok"
    small_sibling = target_ok / ("2" * 32)
    small_sibling.mkdir(parents=True)
    small_wav = small_sibling / "turn-0001.wav"
    small_index = small_sibling / "index.jsonl"
    small_wav.write_bytes(b"\x00" * 150)
    small_index.write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    for item in (small_sibling, small_wav, small_index):
        os.utime(item, (future_ts, future_ts))

    recorder_ok = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target_ok),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    recorder_ok.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
    recorder_ok.complete(
        identity=(1, 0, 1),
        reason="candidate_pause",
        probability=0.9,
        threshold=0.5,
    )
    await recorder_ok.close()
    recorder_ok._writer.join(timeout=5.0)
    assert not recorder_ok._writer.is_alive()

    assert small_wav.exists()
    own_dirs_ok = [
        d for d in target_ok.iterdir() if d.is_dir() and d != small_sibling and (d / "turn-0001.wav").exists()
    ]
    assert len(own_dirs_ok) == 1
    assert sum(p.stat().st_size for p in target_ok.rglob("*") if p.is_file()) <= 1300


async def test_audio_evidence_protects_idle_live_sibling_recorder_from_quota_eviction(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder_a = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "2000",
        },
        repo_root=tmp_path,
    )
    recorder_b = None
    try:
        recorder_a.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder_a.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        run_a_dirs = _wait_for_written_run_dir(target, expected_records=1)
        assert len(run_a_dirs) == 1
        run_a = run_a_dirs[0]

        # Backdate live sibling A so latest_mtime < recorder_b._started_wall_time.
        old_ts = time.time() - 120.0
        for item in (run_a, *run_a.iterdir()):
            os.utime(item, (old_ts, old_ts))

        recorder_b = create_smart_turn_audio_evidence_recorder(
            environ={
                SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
                SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
                SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "2000",
            },
            repo_root=tmp_path,
        )
        for seq in (1, 2):
            recorder_b.accepted_audio(identity=(2, 0, seq), pcm16=b"\x02\x00" * 160)
            recorder_b.complete(
                identity=(2, 0, seq),
                reason="candidate_pause",
                probability=0.9,
                threshold=0.5,
            )
        await recorder_b.close()
        recorder_b._writer.join(timeout=5.0)
        assert not recorder_b._writer.is_alive()

        # Live sibling A remained registered, so B must keep A's run intact.
        assert (run_a / "turn-0001.wav").exists()
        assert (run_a / "index.jsonl").exists()
        # Confirm recorder B persisted turn 2 under budget pressure.
        assert (recorder_b._run_dir / "turn-0002.wav").exists()
        assert (recorder_b._run_dir / "index.jsonl").exists()
        records_b = [
            json.loads(line)
            for line in (recorder_b._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert any(rec.get("file") == "turn-0002.wav" for rec in records_b)

        # Resuming A writes turn 2 into its live indexed run under budget.
        recorder_a.accepted_audio(identity=(1, 0, 2), pcm16=b"\x03\x00" * 160)
        recorder_a.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder_a.close()
        recorder_a._writer.join(timeout=5.0)
        assert not recorder_a._writer.is_alive()

        assert (run_a / "turn-0002.wav").exists()
        records_a = [
            json.loads(line)
            for line in (run_a / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert any(rec.get("file") == "turn-0002.wav" for rec in records_a)
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 2000
    finally:
        if recorder_b is not None:
            await recorder_b.close()
        await recorder_a.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows locks open index file against external unlink")
async def test_audio_evidence_reopens_index_after_external_run_dir_removal(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "10000",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        run_dirs = _wait_for_written_run_dir(target, expected_records=1)
        assert len(run_dirs) == 1
        run_dir = run_dirs[0]

        # Simulate external run directory removal while recorder remains open.
        shutil.rmtree(run_dir)
        assert not run_dir.exists()

        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 160)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert (run_dir / "turn-0002.wav").exists()
        index_path = run_dir / "index.jsonl"
        assert index_path.exists()
        records = [
            json.loads(line)
            for line in index_path.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0002.wav"]
    finally:
        await recorder.close()


async def test_audio_evidence_only_manages_recorder_wav_names_and_tolerates_symlink_loops(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    expired_run = target / ("a" * 32)
    expired_run.mkdir(parents=True)
    manual_wav = expired_run / "turn-manual.wav"
    high_seq_wav = expired_run / "turn-10000.wav"
    keep_wav = expired_run / "turn-10001.wav"
    manual_wav.write_bytes(b"manual-keep")
    high_seq_wav.write_bytes(b"old-recorder-wav")
    keep_wav.write_bytes(b"fresh-recorder-wav")
    index_path = expired_run / "index.jsonl"
    index_path.write_text(
        json.dumps({"file": "turn-10000.wav"})
        + "\n"
        + json.dumps({"file": "turn-10001.wav"})
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 3600.0
    fresh_ts = time.time()
    os.utime(high_seq_wav, (old_ts, old_ts))
    os.utime(manual_wav, (old_ts, old_ts))
    os.utime(keep_wav, (fresh_ts, fresh_ts))
    os.utime(index_path, (fresh_ts, fresh_ts))
    os.utime(expired_run, (fresh_ts, fresh_ts))

    if os.name != "nt":
        loop_a = target / ("b" * 32)
        loop_b = target / ("c" * 32)
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "100000",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert not high_seq_wav.exists()
        assert keep_wav.exists()
        assert manual_wav.read_bytes() == b"manual-keep"
        assert (recorder._run_dir / "turn-0001.wav").exists()
        records_expired = [
            json.loads(line)
            for line in index_path.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records_expired] == ["turn-10001.wav"]
    finally:
        await recorder.close()


async def test_audio_evidence_reclaims_closed_history_when_skipping_oversized_turn(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    old_closed = target / ("d" * 32)
    old_closed.mkdir(parents=True)
    (old_closed / "turn-0001.wav").write_bytes(b"h" * 1200)
    (old_closed / "index.jsonl").write_text(
        json.dumps({"file": "turn-0001.wav"}).ljust(300, " ") + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 120.0
    for item in (old_closed, *old_closed.iterdir()):
        os.utime(item, (old_ts, old_ts))

    active_sibling = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "10000",
        },
        repo_root=tmp_path,
    )
    recorder = None
    try:
        active_sibling.accepted_audio(identity=(2, 0, 1), pcm16=b"\x01\x00")
        active_sibling.complete(
            identity=(2, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        deadline = time.monotonic() + 5.0
        while _complete_record_count(active_sibling._run_dir / "index.jsonl") < 1:
            if time.monotonic() >= deadline:
                raise AssertionError("Timed out waiting for active sibling initial turn")
            await asyncio.sleep(0.01)

        recorder = create_smart_turn_audio_evidence_recorder(
            environ={
                SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
                SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
                SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "500",
            },
            repo_root=tmp_path,
        )
        # Exceeds 500-byte budget and must be skipped, yet closed 1500B history must be reclaimed.
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x02\x00" * 350)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert not old_closed.exists()
        assert (active_sibling._run_dir / "turn-0001.wav").exists()
        assert not (recorder._run_dir / "turn-0001.wav").exists()
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 500
    finally:
        if recorder is not None:
            await recorder.close()
        await active_sibling.close()


async def test_audio_evidence_retries_index_compaction_after_transient_replace_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    real_replace = evidence_mod.os.replace
    attempts = 0

    def flaky_replace(src, dst):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr(evidence_mod.os, "replace", flaky_replace)

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "100000",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        _wait_for_written_run_dir(target, expected_records=1)
        old_ts = time.time() - 3600.0
        os.utime(recorder._run_dir / "turn-0001.wav", (old_ts, old_ts))

        # Triggers expired turn-0001.wav deletion + failed initial compaction, then turn 2 write.
        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 160)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert attempts >= 2
        assert not (recorder._run_dir / "turn-0001.wav").exists()
        assert (recorder._run_dir / "turn-0002.wav").exists()
        records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0002.wav"]
    finally:
        await recorder.close()


async def test_audio_evidence_rollback_preserves_index_for_undeletable_older_wav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    sibling_run = target / ("f" * 32)
    sibling_run.mkdir(parents=True)
    sibling_wav = sibling_run / "turn-0001.wav"
    sibling_index = sibling_run / "index.jsonl"
    sibling_wav.write_bytes(b"s" * 300)
    sibling_index.write_text('{"file":"turn-0001.wav"}\n'.ljust(200, " "), encoding="utf-8")
    future_ts = time.time() + 60.0
    for item in (sibling_run, sibling_wav, sibling_index):
        os.utime(item, (future_ts, future_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        deadline = time.monotonic() + 5.0
        while _complete_record_count(recorder._run_dir / "index.jsonl") < 1:
            if time.monotonic() >= deadline:
                raise AssertionError("Timed out waiting for turn 1 index write")
            await asyncio.sleep(0.01)

        protected_old_wav = recorder._run_dir / "turn-0001.wav"
        real_unlink = Path.unlink

        def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
            if self == protected_old_wav:
                raise OSError("busy older wav")
            return real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", guarded_unlink)

        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 180)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert protected_old_wav.exists()
        assert not (recorder._run_dir / "turn-0002.wav").exists()
        records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0001.wav"]
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 1300
    finally:
        await recorder.close()


async def test_audio_evidence_budget_remeasures_total_before_deleting_current_wav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1600",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 100)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        deadline = time.monotonic() + 5.0
        while _complete_record_count(recorder._run_dir / "index.jsonl") < 1:
            if time.monotonic() >= deadline:
                raise AssertionError("Timed out waiting for turn 1")
            await asyncio.sleep(0.01)

        old_closed = target / ("0" * 32)
        old_closed.mkdir(parents=True)
        (old_closed / "turn-0001.wav").write_bytes(b"o" * 200)
        old_ts = time.time() - 120.0
        for item in (old_closed, *old_closed.iterdir()):
            os.utime(item, (old_ts, old_ts))

        concurrent_run = target / ("1" * 32)
        concurrent_run.mkdir(parents=True)
        concurrent_wav = concurrent_run / "turn-0001.wav"
        concurrent_wav.write_bytes(b"c" * 600)
        future_ts = time.time() + 60.0
        for item in (concurrent_run, concurrent_wav):
            os.utime(item, (future_ts, future_ts))

        real_remove_dir = evidence_mod._remove_evidence_run_dir

        def remove_and_simulate_concurrent_rollback(run_dir: Path) -> None:
            real_remove_dir(run_dir)
            if run_dir == old_closed and concurrent_wav.exists():
                concurrent_wav.unlink()

        monkeypatch.setattr(
            evidence_mod,
            "_remove_evidence_run_dir",
            remove_and_simulate_concurrent_rollback,
        )

        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 100)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        # Live remeasurement sees freed concurrent bytes and retains turn-0001.wav & turn-0002.wav.
        assert not old_closed.exists()
        assert (recorder._run_dir / "turn-0001.wav").exists()
        assert (recorder._run_dir / "turn-0002.wav").exists()
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 1600
    finally:
        await recorder.close()


def test_audio_evidence_filter_index_lines_ignores_unhashable_file_value() -> None:
    from main_logic.asr_client.endpointing.smart_turn_audio_evidence import (
        _filter_index_lines,
    )

    raw_lines = [
        '{"file": []}',
        '{"file": {"nested": 1}}',
        '{"file": 123}',
        "not-json",
        '{"file":"turn-0001.wav"}',
        '{"file":"turn-0002.wav"}',
    ]
    kept = _filter_index_lines(raw_lines, keep_wav_names={"turn-0001.wav"})
    assert kept == ['{"file":"turn-0001.wav"}']


async def test_audio_evidence_retries_closed_run_index_compaction_after_transient_replace_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    closed_run = target / ("9" * 32)
    closed_run.mkdir(parents=True)
    expired_wav = closed_run / "turn-0001.wav"
    fresh_wav = closed_run / "turn-0002.wav"
    expired_wav.write_bytes(b"old-audio")
    fresh_wav.write_bytes(b"fresh-audio")
    closed_index = closed_run / "index.jsonl"
    closed_index.write_text(
        json.dumps({"file": "turn-0001.wav"})
        + "\n"
        + json.dumps({"file": "turn-0002.wav"})
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 3600.0
    fresh_ts = time.time()
    os.utime(expired_wav, (old_ts, old_ts))
    os.utime(fresh_wav, (fresh_ts, fresh_ts))
    os.utime(closed_index, (fresh_ts, fresh_ts))
    os.utime(closed_run, (fresh_ts, fresh_ts))

    real_replace = evidence_mod.os.replace
    attempts = 0

    def flaky_replace(src, dst):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient closed run replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr(evidence_mod.os, "replace", flaky_replace)

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "100000",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert attempts >= 2
        assert not expired_wav.exists()
        assert fresh_wav.exists()
        assert not evidence_mod._is_closed_run_pending_compact(closed_run)
        records = [
            json.loads(line)
            for line in closed_index.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0002.wav"]
    finally:
        await recorder.close()


async def test_audio_evidence_budget_accounts_for_dropped_index_lines_and_scans_linearly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence-turns"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1500",
        },
        repo_root=tmp_path,
    )
    try:
        for seq in (1, 2, 3):
            recorder.accepted_audio(identity=(1, 0, seq), pcm16=b"\x01\x00" * 150)
            recorder.complete(
                identity=(1, 0, seq),
                reason="candidate_pause",
                probability=0.9,
                threshold=0.5,
            )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert not (recorder._run_dir / "turn-0001.wav").exists()
        assert (recorder._run_dir / "turn-0002.wav").exists()
        assert (recorder._run_dir / "turn-0003.wav").exists()
        records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0002.wav", "turn-0003.wav"]
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 1500
    finally:
        await recorder.close()

    linear_target = tmp_path / "data" / "smart_turn" / "audio-evidence-linear"
    run_dir = linear_target / ("a" * 32)
    run_dir.mkdir(parents=True)
    lines: list[str] = []
    base_ts = time.time() - 100.0
    for idx in range(1, 13):
        name = f"turn-{idx:04d}.wav"
        wav_file = run_dir / name
        wav_file.write_bytes(b"w" * 100)
        os.utime(wav_file, (base_ts + idx, base_ts + idx))
        lines.append(json.dumps({"file": name}))
    (run_dir / "index.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    total_calls = 0
    real_total_bytes = evidence_mod._evidence_total_bytes

    def counting_total_bytes(root: Path) -> int:
        nonlocal total_calls
        total_calls += 1
        return real_total_bytes(root)

    monkeypatch.setattr(evidence_mod, "_evidence_total_bytes", counting_total_bytes)
    assert evidence_mod._enforce_total_bytes_budget(
        linear_target,
        current_run_dir=run_dir,
        current_wav_path=run_dir / "turn-0012.wav",
        max_total_bytes=400,
    )
    assert total_calls <= 3


async def test_audio_evidence_unachievable_budget_preserves_index_for_surviving_wav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    turn1_budget_done = threading.Event()
    real_enforce_budget = evidence_mod._enforce_total_bytes_budget

    def tracking_enforce_budget(*args, **kwargs):
        try:
            return real_enforce_budget(*args, **kwargs)
        finally:
            turn1_budget_done.set()

    monkeypatch.setattr(
        evidence_mod,
        "_enforce_total_bytes_budget",
        tracking_enforce_budget,
    )

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 150)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(turn1_budget_done.wait, 5.0)

        sibling_run = target / ("b" * 32)
        sibling_run.mkdir(parents=True)
        sibling_wav = sibling_run / "turn-0001.wav"
        sibling_wav.write_bytes(b"s" * 1400)
        future_ts = time.time() + 60.0
        for item in (sibling_run, sibling_wav):
            os.utime(item, (future_ts, future_ts))

        protected_old_wav = recorder._run_dir / "turn-0001.wav"
        turn2_wav = recorder._run_dir / "turn-0002.wav"
        unlinked_turn2 = False
        real_unlink = Path.unlink

        def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
            nonlocal unlinked_turn2
            if self == protected_old_wav:
                raise OSError("busy older wav")
            real_unlink(self, missing_ok=missing_ok)
            if self == turn2_wav:
                unlinked_turn2 = True

        monkeypatch.setattr(Path, "unlink", guarded_unlink)

        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 150)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert unlinked_turn2 is True
        assert protected_old_wav.exists()
        assert not turn2_wav.exists()
        records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0001.wav"]
    finally:
        await recorder.close()


def test_audio_evidence_remove_run_dir_preserves_index_for_undeletable_wav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    closed_run = target / ("7" * 32)
    closed_run.mkdir(parents=True)
    locked_wav = closed_run / "turn-0001.wav"
    deletable_wav = closed_run / "turn-0002.wav"
    locked_wav.write_bytes(b"locked-audio")
    deletable_wav.write_bytes(b"deletable-audio")
    index_path = closed_run / "index.jsonl"
    index_path.write_text(
        json.dumps({"file": "turn-0001.wav"})
        + "\n"
        + json.dumps({"file": "turn-0002.wav"})
        + "\n",
        encoding="utf-8",
    )

    real_unlink = Path.unlink
    real_replace = evidence_mod.os.replace
    fail_replace = True

    def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == locked_wav:
            raise OSError("locked wav")
        return real_unlink(self, missing_ok=missing_ok)

    def flaky_replace(src, dst):
        if fail_replace:
            raise OSError("transient replace error")
        return real_replace(src, dst)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)
    monkeypatch.setattr(evidence_mod.os, "replace", flaky_replace)

    evidence_mod._remove_evidence_run_dir(closed_run)
    assert not deletable_wav.exists()
    assert locked_wav.exists()
    assert index_path.exists()
    assert evidence_mod._is_closed_run_pending_compact(closed_run)

    fail_replace = False
    evidence_mod._retry_pending_closed_run_compactions(
        target,
        exclude=target / ("0" * 32),
    )
    assert not evidence_mod._is_closed_run_pending_compact(closed_run)
    assert index_path.exists()
    records = [
        json.loads(line)
        for line in index_path.read_text("utf-8").splitlines()
        if line.strip()
    ]
    assert [rec.get("file") for rec in records] == ["turn-0001.wav"]


def test_audio_evidence_age_pruning_shares_root_budget_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    expired_run = target / ("8" * 32)
    expired_run.mkdir(parents=True)
    (expired_run / "turn-0001.wav").write_bytes(b"expired-audio")
    (expired_run / "index.jsonl").write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    old_ts = time.time() - 3600.0
    for item in (expired_run, *expired_run.iterdir()):
        os.utime(item, (old_ts, old_ts))

    worker_attempted = threading.Event()
    worker_blocked = threading.Event()
    finished = threading.Event()
    worker: threading.Thread | None = None

    class _TrackingRLock:
        def __init__(self, inner: threading.RLock) -> None:
            self._inner = inner

        def __enter__(self):
            if threading.current_thread() is worker:
                worker_attempted.set()
                if not self._inner.acquire(blocking=False):
                    worker_blocked.set()
                    self._inner.acquire()
                return self
            self._inner.acquire()
            return self

        def __exit__(self, exc_type, exc, tb):
            self._inner.release()
            return False

    def run_prune() -> None:
        evidence_mod._prune_expired_runs(
            target,
            exclude=target / ("0" * 32),
            max_age_seconds=60,
        )
        finished.set()

    real_lock = evidence_mod._root_budget_lock(target)
    proxy_lock = _TrackingRLock(real_lock)
    monkeypatch.setitem(evidence_mod._ROOT_BUDGET_LOCKS, target.resolve(), proxy_lock)

    worker = threading.Thread(target=run_prune, daemon=True)
    with proxy_lock:
        worker.start()
        assert worker_attempted.wait(timeout=5.0)
        assert worker_blocked.wait(timeout=5.0)
        assert not finished.is_set()
        assert expired_run.exists()

    assert finished.wait(timeout=5.0)
    worker.join(timeout=5.0)
    assert not expired_run.exists()


async def test_audio_evidence_ignores_invalid_utf8_line_in_historical_index(
    tmp_path: Path,
) -> None:
    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    closed_run = target / ("6" * 32)
    closed_run.mkdir(parents=True)
    expired_wav = closed_run / "turn-0001.wav"
    fresh_wav = closed_run / "turn-0002.wav"
    expired_wav.write_bytes(b"expired-audio")
    fresh_wav.write_bytes(b"fresh-audio")
    closed_index = closed_run / "index.jsonl"
    closed_index.write_bytes(
        b'{"file":"turn-0001.wav"}\n\xff\xfeinvalid\n{"file":"turn-0002.wav"}\n'
    )
    old_ts = time.time() - 3600.0
    fresh_ts = time.time()
    os.utime(expired_wav, (old_ts, old_ts))
    os.utime(fresh_wav, (fresh_ts, fresh_ts))
    os.utime(closed_index, (fresh_ts, fresh_ts))
    os.utime(closed_run, (fresh_ts, fresh_ts))

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "100000",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert (recorder._run_dir / "turn-0001.wav").exists()
        assert _complete_record_count(recorder._run_dir / "index.jsonl") == 1
        assert not expired_wav.exists()
        assert fresh_wav.exists()
        records = [
            json.loads(line)
            for line in closed_index.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records] == ["turn-0002.wav"]
    finally:
        await recorder.close()


async def test_audio_evidence_retries_pending_compactions_on_close_after_writer_breaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    closed_run = target / ("5" * 32)
    closed_run.mkdir(parents=True)
    closed_expired = closed_run / "turn-0001.wav"
    closed_fresh = closed_run / "turn-0002.wav"
    closed_expired.write_bytes(b"expired-closed")
    closed_fresh.write_bytes(b"fresh-closed")
    closed_index = closed_run / "index.jsonl"
    closed_index.write_text(
        json.dumps({"file": "turn-0001.wav"})
        + "\n"
        + json.dumps({"file": "turn-0002.wav"})
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 3600.0
    fresh_ts = time.time()
    os.utime(closed_expired, (old_ts, old_ts))
    os.utime(closed_fresh, (fresh_ts, fresh_ts))
    os.utime(closed_index, (fresh_ts, fresh_ts))
    os.utime(closed_run, (fresh_ts, fresh_ts))

    turn1_budget_done = threading.Event()
    real_enforce_budget = evidence_mod._enforce_total_bytes_budget

    def tracking_enforce_budget(*args, **kwargs):
        try:
            return real_enforce_budget(*args, **kwargs)
        finally:
            turn1_budget_done.set()

    monkeypatch.setattr(
        evidence_mod,
        "_enforce_total_bytes_budget",
        tracking_enforce_budget,
    )

    fail_replace = False
    real_replace = evidence_mod.os.replace

    def flaky_replace(src, dst):
        if fail_replace:
            raise OSError("transient replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr(evidence_mod.os, "replace", flaky_replace)

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV: "60",
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "100000",
        },
        repo_root=tmp_path,
    )
    try:
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(turn1_budget_done.wait, 5.0)

        os.utime(recorder._run_dir / "turn-0001.wav", (old_ts, old_ts))
        fail_replace = True

        writer_broke = threading.Event()
        real_write_wav = evidence_mod._write_pcm16_wav

        def failing_write_wav(path: Path, pcm16: bytes) -> None:
            if path.name == "turn-0002.wav":
                writer_broke.set()
                raise OSError("disk hiccup")
            return real_write_wav(path, pcm16)

        monkeypatch.setattr(evidence_mod, "_write_pcm16_wav", failing_write_wav)

        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 160)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(writer_broke.wait, 5.0)

        # Enqueue turn 3 after writer broke; recording stays halted while pending compactions retry on close.
        recorder.accepted_audio(identity=(1, 0, 3), pcm16=b"\x03\x00" * 160)
        recorder.complete(
            identity=(1, 0, 3),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        fail_replace = False
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert not (recorder._run_dir / "turn-0001.wav").exists()
        assert not (recorder._run_dir / "turn-0002.wav").exists()
        assert not (recorder._run_dir / "turn-0003.wav").exists()
        own_records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert own_records == []

        assert not closed_expired.exists()
        assert closed_fresh.exists()
        assert not evidence_mod._is_closed_run_pending_compact(closed_run)
        closed_records = [
            json.loads(line)
            for line in closed_index.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in closed_records] == ["turn-0002.wav"]
    finally:
        await recorder.close()


async def test_audio_evidence_retries_failed_current_wav_rollback_before_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    sibling_run = target / ("4" * 32)
    sibling_run.mkdir(parents=True)
    sibling_wav = sibling_run / "turn-0001.wav"
    sibling_index = sibling_run / "index.jsonl"
    sibling_wav.write_bytes(b"s" * 800)
    sibling_index.write_text('{"file":"turn-0001.wav"}\n'.ljust(200, " "), encoding="utf-8")
    future_ts = time.time() + 60.0
    for item in (sibling_run, sibling_wav, sibling_index):
        os.utime(item, (future_ts, future_ts))

    turn1_budget_done = threading.Event()
    real_enforce_budget = evidence_mod._enforce_total_bytes_budget

    def tracking_enforce_budget(*args, **kwargs):
        try:
            return real_enforce_budget(*args, **kwargs)
        finally:
            turn1_budget_done.set()

    monkeypatch.setattr(
        evidence_mod,
        "_enforce_total_bytes_budget",
        tracking_enforce_budget,
    )

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    try:
        turn1_wav = recorder._run_dir / "turn-0001.wav"
        unlink_attempts = 0
        real_unlink = Path.unlink

        def fail_first_unlink(self: Path, missing_ok: bool = False) -> None:
            nonlocal unlink_attempts
            if self == turn1_wav:
                unlink_attempts += 1
                if unlink_attempts == 1:
                    raise OSError("temporarily locked")
            return real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", fail_first_unlink)

        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(turn1_budget_done.wait, 5.0)

        assert unlink_attempts == 1
        assert turn1_wav.exists()
        mid_records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in mid_records] == ["turn-0001.wav"]

        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert unlink_attempts >= 2
        assert not turn1_wav.exists()
        assert sibling_wav.exists()
        final_records = [
            json.loads(line)
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert final_records == []
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 1300
    finally:
        await recorder.close()


async def test_audio_evidence_retries_failed_historical_run_eviction_on_close_without_current_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    old_run = target / ("3" * 32)
    old_run.mkdir(parents=True)
    old_wav = old_run / "turn-0001.wav"
    old_index = old_run / "index.jsonl"
    old_wav.write_bytes(b"h" * 1400)
    old_index.write_text('{"file":"turn-0001.wav"}\n'.ljust(100, " "), encoding="utf-8")
    old_ts = time.time() - 60.0
    for item in (old_run, old_wav, old_index):
        os.utime(item, (old_ts, old_ts))

    turn1_budget_done = threading.Event()
    real_enforce_budget = evidence_mod._enforce_total_bytes_budget

    def tracking_enforce_budget(*args, **kwargs):
        try:
            return real_enforce_budget(*args, **kwargs)
        finally:
            turn1_budget_done.set()

    monkeypatch.setattr(
        evidence_mod,
        "_enforce_total_bytes_budget",
        tracking_enforce_budget,
    )

    unlink_attempts = 0
    block_old_unlink = True
    real_unlink = Path.unlink

    def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
        nonlocal unlink_attempts
        if self == old_wav:
            unlink_attempts += 1
            if block_old_unlink:
                raise OSError("locked historical wav")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "500",
        },
        repo_root=tmp_path,
    )
    try:
        # Turn size (~44 + 480 + index > 500) skips creating current_run_dir directly.
        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 240)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(turn1_budget_done.wait, 5.0)

        assert unlink_attempts == 1
        assert not recorder._run_dir.exists()
        assert old_wav.exists()
        assert [
            json.loads(line).get("file")
            for line in old_index.read_text("utf-8").splitlines()
            if line.strip()
        ] == ["turn-0001.wav"]

        block_old_unlink = False
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert unlink_attempts >= 2
        assert not old_run.exists()
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) == 0
    finally:
        await recorder.close()

    clean_target = tmp_path / "data" / "smart_turn" / "audio-evidence-clean"
    clean_old_run = clean_target / ("2" * 32)
    clean_old_run.mkdir(parents=True)
    clean_old_wav = clean_old_run / "turn-0001.wav"
    clean_old_wav.write_bytes(b"c" * 900)
    (clean_old_run / "index.jsonl").write_text('{"file":"turn-0001.wav"}\n', encoding="utf-8")
    for item in (clean_old_run, *clean_old_run.iterdir()):
        os.utime(item, (old_ts, old_ts))

    incomplete_calls = 0

    def record_incomplete() -> None:
        nonlocal incomplete_calls
        incomplete_calls += 1

    assert evidence_mod._enforce_total_bytes_budget(
        clean_target,
        current_run_dir=clean_target / ("1" * 32),
        current_wav_path=None,
        max_total_bytes=500,
        started_wall_time=time.time(),
        on_quota_incomplete=record_incomplete,
    )
    assert not clean_old_run.exists()
    assert incomplete_calls == 0


async def test_audio_evidence_pauses_new_turns_while_pending_quota_cleanup_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    sibling_run = target / ("b" * 32)
    sibling_run.mkdir(parents=True)
    sibling_wav = sibling_run / "turn-0001.wav"
    sibling_wav.write_bytes(b"s" * 1000)
    future_ts = time.time() + 60.0
    for item in (sibling_run, sibling_wav):
        os.utime(item, (future_ts, future_ts))

    budget_calls = 0
    turn1_done = threading.Event()
    turn2_done = threading.Event()
    real_enforce_budget = evidence_mod._enforce_total_bytes_budget

    def tracking_enforce_budget(*args, **kwargs):
        nonlocal budget_calls
        try:
            return real_enforce_budget(*args, **kwargs)
        finally:
            budget_calls += 1
            if budget_calls == 1:
                turn1_done.set()
            elif budget_calls == 2:
                turn2_done.set()

    monkeypatch.setattr(
        evidence_mod,
        "_enforce_total_bytes_budget",
        tracking_enforce_budget,
    )

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1500",
        },
        repo_root=tmp_path,
    )
    try:
        turn1_wav = recorder._run_dir / "turn-0001.wav"
        turn2_wav = recorder._run_dir / "turn-0002.wav"
        turn3_wav = recorder._run_dir / "turn-0003.wav"
        written_wavs: list[Path] = []
        real_write_wav = evidence_mod._write_pcm16_wav

        def tracking_write_wav(path: Path, pcm16: bytes) -> None:
            written_wavs.append(path)
            return real_write_wav(path, pcm16)

        monkeypatch.setattr(evidence_mod, "_write_pcm16_wav", tracking_write_wav)

        block_turn1_unlink = True
        real_unlink = Path.unlink

        def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
            if self == turn1_wav and block_turn1_unlink:
                raise OSError("turn1 still locked")
            return real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", guarded_unlink)

        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 240)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(turn1_done.wait, 5.0)
        assert turn1_wav.exists()

        # While turn-0001 rollback keeps failing, turn-0002 must stay paused and not be written.
        recorder.accepted_audio(identity=(1, 0, 2), pcm16=b"\x02\x00" * 240)
        recorder.complete(
            identity=(1, 0, 2),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(turn2_done.wait, 5.0)
        assert not turn2_wav.exists()
        assert [
            json.loads(line).get("file")
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ] == ["turn-0001.wav"]

        block_turn1_unlink = False
        recorder.accepted_audio(identity=(1, 0, 3), pcm16=b"\x03\x00" * 20)
        recorder.complete(
            identity=(1, 0, 3),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert turn1_wav in written_wavs
        assert turn2_wav not in written_wavs
        assert turn3_wav in written_wavs
        assert not turn1_wav.exists()
        assert not turn2_wav.exists()
        assert turn3_wav.exists()
        assert sibling_wav.exists()
        assert [
            json.loads(line).get("file")
            for line in (recorder._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ] == ["turn-0003.wav"]
        assert sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) <= 1500
    finally:
        await recorder.close()


async def test_audio_evidence_rolls_back_wav_when_index_append_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    # Case A: index flush fails after writing line -> WAV unlinked and orphan index line stripped immediately.
    target_a = tmp_path / "data" / "smart_turn" / "audio-evidence-flush-fail"
    sibling_a = target_a / ("c" * 32)
    sibling_a.mkdir(parents=True)
    sibling_wav_a = sibling_a / "turn-0001.wav"
    sibling_wav_a.write_bytes(b"s" * 1000)
    future_ts = time.time() + 60.0
    for item in (sibling_a, sibling_wav_a):
        os.utime(item, (future_ts, future_ts))

    real_open_append = evidence_mod._open_private_append_text
    flush_failed = threading.Event()

    class _FailingFlushStream:
        def __init__(self, inner) -> None:
            self._inner = inner

        def write(self, data: str) -> int:
            return self._inner.write(data)

        def flush(self) -> None:
            self._inner.flush()
            flush_failed.set()
            raise OSError("flush failed")

        def fileno(self) -> int:
            return self._inner.fileno()

        def close(self) -> None:
            self._inner.close()

    monkeypatch.setattr(
        evidence_mod,
        "_open_private_append_text",
        lambda path: _FailingFlushStream(real_open_append(path)),
    )

    recorder_a = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target_a),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    try:
        recorder_a.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder_a.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(flush_failed.wait, 5.0)
        await recorder_a.close()
        recorder_a._writer.join(timeout=5.0)
        assert not recorder_a._writer.is_alive()

        assert not (recorder_a._run_dir / "turn-0001.wav").exists()
        assert sibling_wav_a.exists()
        records_a = [
            json.loads(line)
            for line in (recorder_a._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert records_a == []
        assert sum(p.stat().st_size for p in target_a.rglob("*") if p.is_file()) <= 1300
    finally:
        await recorder_a.close()

    # Case B: index open fails and initial rollback unlink fails -> retained WAV path is retried on close.
    target_b = tmp_path / "data" / "smart_turn" / "audio-evidence-open-fail"
    sibling_b = target_b / ("d" * 32)
    sibling_b.mkdir(parents=True)
    sibling_wav_b = sibling_b / "turn-0001.wav"
    sibling_wav_b.write_bytes(b"s" * 1000)
    for item in (sibling_b, sibling_wav_b):
        os.utime(item, (future_ts, future_ts))

    def failing_open_append(path: Path):
        del path
        raise OSError("index open failed")

    monkeypatch.setattr(evidence_mod, "_open_private_append_text", failing_open_append)

    recorder_b = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target_b),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1300",
        },
        repo_root=tmp_path,
    )
    try:
        turn1_wav_b = recorder_b._run_dir / "turn-0001.wav"
        unlink_blocked_event = threading.Event()
        block_unlink = True
        unlink_attempts = 0
        real_unlink = Path.unlink

        def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
            nonlocal unlink_attempts
            if self == turn1_wav_b:
                unlink_attempts += 1
                if block_unlink:
                    unlink_blocked_event.set()
                    raise OSError("temporarily locked")
            return real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", guarded_unlink)

        recorder_b.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder_b.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(unlink_blocked_event.wait, 5.0)
        assert unlink_attempts == 1
        assert turn1_wav_b.exists()

        block_unlink = False
        await recorder_b.close()
        recorder_b._writer.join(timeout=5.0)
        assert not recorder_b._writer.is_alive()

        assert unlink_attempts >= 2
        assert not turn1_wav_b.exists()
        assert sibling_wav_b.exists()
        assert sum(p.stat().st_size for p in target_b.rglob("*") if p.is_file()) <= 1300
    finally:
        await recorder_b.close()


async def test_audio_evidence_pauses_writes_when_quota_blocking_index_compaction_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    real_replace = evidence_mod.os.replace
    block_replace = True
    replace_failures = 0

    def guarded_replace(src, dst):
        nonlocal replace_failures
        if block_replace:
            replace_failures += 1
            raise PermissionError("locked index")
        return real_replace(src, dst)

    monkeypatch.setattr(evidence_mod.os, "replace", guarded_replace)

    # Phase A: persistent PermissionError on os.replace pauses further writes instead of growing index unboundedly.
    target_a = tmp_path / "data" / "smart_turn" / "audio-evidence-replace-locked"
    recorder_a = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target_a),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1500",
        },
        repo_root=tmp_path,
    )
    try:
        for seq in range(1, 21):
            recorder_a.accepted_audio(identity=(1, 0, seq), pcm16=b"\x01\x00" * 40)
            recorder_a.complete(
                identity=(1, 0, seq),
                reason="candidate_pause",
                probability=0.9,
                threshold=0.5,
            )
        await recorder_a.close()
        recorder_a._writer.join(timeout=5.0)
        assert not recorder_a._writer.is_alive()

        assert replace_failures >= 1
        records_a = [
            json.loads(line)
            for line in (recorder_a._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert len(records_a) <= 4
        total_a = sum(p.stat().st_size for p in target_a.rglob("*") if p.is_file())
        assert total_a <= 1500
    finally:
        await recorder_a.close()

    # Phase B: once PermissionError clears, close/follow-up compacts index, restores budget <= 1500, and admits new turns.
    target_b = tmp_path / "data" / "smart_turn" / "audio-evidence-replace-recovers"
    replace_failures = 0
    first_replace_failed = threading.Event()
    arm_blocked_turn = False
    blocked_turn_done = threading.Event()
    real_enforce_budget = evidence_mod._enforce_total_bytes_budget

    def tracking_enforce_budget(*args, **kwargs):
        armed_now = arm_blocked_turn
        try:
            return real_enforce_budget(*args, **kwargs)
        finally:
            if replace_failures >= 1:
                first_replace_failed.set()
            if armed_now:
                blocked_turn_done.set()

    monkeypatch.setattr(
        evidence_mod,
        "_enforce_total_bytes_budget",
        tracking_enforce_budget,
    )

    written_wavs_b: list[Path] = []
    real_write_wav = evidence_mod._write_pcm16_wav

    def tracking_write_wav_b(path: Path, pcm16: bytes) -> None:
        written_wavs_b.append(path)
        return real_write_wav(path, pcm16)

    monkeypatch.setattr(evidence_mod, "_write_pcm16_wav", tracking_write_wav_b)

    recorder_b = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target_b),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "1500",
        },
        repo_root=tmp_path,
    )
    try:
        for seq in range(1, 4):
            recorder_b.accepted_audio(identity=(2, 0, seq), pcm16=b"\x02\x00" * 40)
            recorder_b.complete(
                identity=(2, 0, seq),
                reason="candidate_pause",
                probability=0.9,
                threshold=0.5,
            )
        assert await asyncio.to_thread(first_replace_failed.wait, 5.0)

        arm_blocked_turn = True
        recorder_b.accepted_audio(identity=(2, 0, 4), pcm16=b"\x02\x00" * 40)
        recorder_b.complete(
            identity=(2, 0, 4),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        assert await asyncio.to_thread(blocked_turn_done.wait, 5.0)
        assert not (recorder_b._run_dir / "turn-0004.wav").exists()

        block_replace = False
        arm_blocked_turn = False
        recorder_b.accepted_audio(identity=(2, 0, 5), pcm16=b"\x03\x00" * 40)
        recorder_b.complete(
            identity=(2, 0, 5),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder_b.close()
        recorder_b._writer.join(timeout=5.0)
        assert not recorder_b._writer.is_alive()

        assert (recorder_b._run_dir / "turn-0004.wav") not in written_wavs_b
        assert (recorder_b._run_dir / "turn-0005.wav") in written_wavs_b
        assert (recorder_b._run_dir / "turn-0005.wav").exists()
        assert not (recorder_b._run_dir / "turn-0004.wav").exists()
        records_b = [
            json.loads(line)
            for line in (recorder_b._run_dir / "index.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert records_b[-1].get("file") == "turn-0005.wav"
        assert sum(p.stat().st_size for p in target_b.rglob("*") if p.is_file()) <= 1500
    finally:
        await recorder_b.close()


def test_audio_evidence_closed_run_compaction_retry_preserves_mtime_and_skips_symlinks(
    tmp_path: Path,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    closed_run = target / ("7" * 32)
    closed_run.mkdir(parents=True)
    surviving_wav = closed_run / "turn-0002.wav"
    surviving_wav.write_bytes(b"kept-audio")
    closed_index = closed_run / "index.jsonl"
    closed_index.write_text(
        json.dumps({"file": "turn-0001.wav"})
        + "\n"
        + json.dumps({"file": "turn-0002.wav"})
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 600.0
    for item in (surviving_wav, closed_index, closed_run):
        os.utime(item, (old_ts, old_ts))

    evidence_mod._mark_closed_run_pending_compact(closed_run)
    try:
        evidence_mod._retry_pending_closed_run_compactions(
            target,
            exclude=target / ("0" * 32),
        )
    finally:
        evidence_mod._clear_closed_run_pending_compact(closed_run)

    assert not evidence_mod._is_closed_run_pending_compact(closed_run)
    assert closed_index.stat().st_mtime <= old_ts + 1.0
    assert closed_run.stat().st_mtime <= old_ts + 1.0
    records = [
        json.loads(line)
        for line in closed_index.read_text("utf-8").splitlines()
        if line.strip()
    ]
    assert [rec.get("file") for rec in records] == ["turn-0002.wav"]

    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("keep-mtime", encoding="utf-8")
    fresh_ts = time.time()
    os.utime(outside_file, (fresh_ts, fresh_ts))
    link_path = closed_run / "symlink-index.jsonl"
    try:
        os.symlink(outside_file, link_path)
    except (OSError, NotImplementedError):
        return
    evidence_mod._restore_mtime_not_newer(link_path, old_ts)
    assert outside_file.stat().st_mtime >= fresh_ts - 1.0


def test_audio_evidence_closed_run_compaction_retry_defers_when_mtime_read_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    closed_run = target / ("8" * 32)
    closed_run.mkdir(parents=True)
    surviving_wav = closed_run / "turn-0002.wav"
    surviving_wav.write_bytes(b"kept-audio")
    closed_index = closed_run / "index.jsonl"
    closed_index.write_text(
        json.dumps({"file": "turn-0001.wav"})
        + "\n"
        + json.dumps({"file": "turn-0002.wav"})
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 600.0
    for item in (surviving_wav, closed_index, closed_run):
        os.utime(item, (old_ts, old_ts))

    resolved_closed_run = closed_run.resolve()
    real_latest_mtime = evidence_mod._run_dir_latest_mtime
    mtime_attempts = 0

    def flaky_latest_mtime(run_dir: Path) -> float:
        nonlocal mtime_attempts
        if run_dir.resolve() == resolved_closed_run:
            mtime_attempts += 1
            if mtime_attempts == 1:
                raise OSError("transient stat failure")
        return real_latest_mtime(run_dir)

    real_compact = evidence_mod._compact_index_file
    compact_calls = 0

    def tracked_compact(run_dir: Path, *, keep_wav_names: set[str]) -> bool:
        nonlocal compact_calls
        if run_dir.resolve() == resolved_closed_run:
            compact_calls += 1
        return real_compact(run_dir, keep_wav_names=keep_wav_names)

    monkeypatch.setattr(evidence_mod, "_run_dir_latest_mtime", flaky_latest_mtime)
    monkeypatch.setattr(evidence_mod, "_compact_index_file", tracked_compact)

    evidence_mod._mark_closed_run_pending_compact(closed_run)
    try:
        evidence_mod._retry_pending_closed_run_compactions(
            target,
            exclude=target / ("0" * 32),
        )
        assert compact_calls == 0
        assert evidence_mod._is_closed_run_pending_compact(closed_run)
        assert closed_index.stat().st_mtime <= old_ts + 1.0
        assert closed_run.stat().st_mtime <= old_ts + 1.0
        records_before = [
            json.loads(line)
            for line in closed_index.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records_before] == [
            "turn-0001.wav",
            "turn-0002.wav",
        ]

        evidence_mod._retry_pending_closed_run_compactions(
            target,
            exclude=target / ("0" * 32),
        )
        assert compact_calls == 1
        assert not evidence_mod._is_closed_run_pending_compact(closed_run)
        assert closed_index.stat().st_mtime <= old_ts + 1.0
        assert closed_run.stat().st_mtime <= old_ts + 1.0
        records_after = [
            json.loads(line)
            for line in closed_index.read_text("utf-8").splitlines()
            if line.strip()
        ]
        assert [rec.get("file") for rec in records_after] == ["turn-0002.wav"]
    finally:
        evidence_mod._clear_closed_run_pending_compact(closed_run)


async def test_audio_evidence_failed_turn_cleanup_holds_root_lock_continuously(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import main_logic.asr_client.endpointing.smart_turn_audio_evidence as evidence_mod

    target = tmp_path / "data" / "smart_turn" / "audio-evidence"
    target.mkdir(parents=True)

    class _RecordingRLock:
        def __init__(self, inner: threading.RLock) -> None:
            self._inner = inner
            self.depth = 0
            self.release_count = 0

        def __enter__(self):
            self._inner.acquire()
            self.depth += 1
            return self

        def __exit__(self, exc_type, exc, tb):
            self.depth -= 1
            if self.depth == 0:
                self.release_count += 1
            self._inner.release()
            return False

    real_lock = evidence_mod._root_budget_lock(target)
    recording_lock = _RecordingRLock(real_lock)
    monkeypatch.setitem(evidence_mod._ROOT_BUDGET_LOCKS, target.resolve(), recording_lock)

    def failing_open_append(path: Path):
        del path
        raise OSError("index open failed")

    monkeypatch.setattr(evidence_mod, "_open_private_append_text", failing_open_append)

    recorder = create_smart_turn_audio_evidence_recorder(
        environ={
            SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV: "1",
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV: str(target),
            SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV: "10000",
        },
        repo_root=tmp_path,
    )
    try:
        turn1_wav = recorder._run_dir / "turn-0001.wav"
        real_write_wav = evidence_mod._write_pcm16_wav
        real_unlink = Path.unlink
        write_release_count = None
        unlink_release_count = None
        unlink_depth = None

        def tracked_write_wav(path: Path, pcm16: bytes) -> None:
            nonlocal write_release_count
            if path == turn1_wav:
                write_release_count = recording_lock.release_count
            return real_write_wav(path, pcm16)

        def tracked_unlink(self: Path, missing_ok: bool = False) -> None:
            nonlocal unlink_release_count, unlink_depth
            if self == turn1_wav:
                unlink_release_count = recording_lock.release_count
                unlink_depth = recording_lock.depth
            return real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(evidence_mod, "_write_pcm16_wav", tracked_write_wav)
        monkeypatch.setattr(Path, "unlink", tracked_unlink)

        recorder.accepted_audio(identity=(1, 0, 1), pcm16=b"\x01\x00" * 160)
        recorder.complete(
            identity=(1, 0, 1),
            reason="candidate_pause",
            probability=0.9,
            threshold=0.5,
        )
        await recorder.close()
        recorder._writer.join(timeout=5.0)
        assert not recorder._writer.is_alive()

        assert write_release_count is not None
        assert unlink_release_count == write_release_count
        assert unlink_depth is not None and unlink_depth >= 1
        assert not turn1_wav.exists()
    finally:
        await recorder.close()
