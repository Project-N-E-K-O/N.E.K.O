"""Which background loops of the stack under test ran, and when.

Two sources, both keyed by simulated time:

- **Wake log** (from the child's event loop): every time a loop's timer fired.
  It tells when a loop *woke up*; most wake-ups find nothing to do.
- **Log lines** of the memory and main servers: the line each loop prints when
  it actually does work. The log timestamps are simulated time because the
  logging module reads the patched clock.

:data:`BACKGROUND_LOOPS` lists the loops with the function whose timer marks
a wake-up and the log patterns that mark work done. It is hand-kept; when the
product gains or renames a loop, its wake-ups still appear in the wake log
under their function name, only the friendly row here is missing.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LoopSpec:
    name: str
    wake_origin: str  # "<file name>:<function name>" of its timer in the wake log; "" when it has none of its own
    work_patterns: tuple[str, ...]
    note: str = ""


BACKGROUND_LOOPS: tuple[LoopSpec, ...] = (
    LoopSpec("idle_maintenance", "evidence_loops.py:_periodic_idle_maintenance_loop", (r"\[IdleMaint\]",),
             "needs 10 s without requests; runs history compression, fact dedup, review, pinned-fact check"),
    LoopSpec("history_compression", "", (r"历史记录过长", r"已提交历史记录后台压缩"), "part of idle maintenance; more than 20 messages"),
    LoopSpec("review", "", (r"\[Review/spawn\]", r"记忆整理任务完成"), "part of idle maintenance"),
    LoopSpec("legacy_dedup", "", (r"\[LegacyDedup\]",), "one-off per character"),
    LoopSpec("signal_extraction", "signal_extraction.py:_periodic_signal_extraction_loop",
             (r"\[SignalLoop\]", r"\[PathB\]"), "after 10 turns, or 5 minutes with new turns"),
    LoopSpec("fact_extraction", "", (r"\[FactStore\].*提取了",), "done by signal extraction or post-turn"),
    LoopSpec("rebuttal", "evidence_loops.py:_periodic_rebuttal_loop", (r"\[Rebuttal\]",),
             "needs confirmed reflections"),
    # The step is not this loop's alone: the product also takes it after a turn, after signal
    # extraction and at a new dialog, and the loop's own line is printed only when its pass was
    # the one that moved something. What the step logs wherever it was asked for is the outcome
    # of a promotion it tried; a reflection short of the score is passed over without a line.
    LoopSpec("auto_promote", "evidence_loops.py:_periodic_auto_promote_loop", (r"\[AutoPromote\]", r"\[Promote\] .*outcome="),
             "also taken after a turn, after signal extraction and at a new dialog; work is a promotion that was tried"),
    LoopSpec("reflection_synthesis", "refine_loops.py:_periodic_reflection_synthesis_loop", (r"\[ReflectionSynth\]",),
             "needs 5 unabsorbed facts"),
    LoopSpec("introspection", "refine_loops.py:_periodic_introspection_loop",
             (r"\[Introspection\]", r"\[BehaviorNotes\]"), "idle; due at once the first time, then every 7 days"),
    LoopSpec("persona_refine", "refine_loops.py:_periodic_persona_refine_loop", (r"\[PersonaRefine\]",),
             "every 30 minutes; needs vectors"),
    LoopSpec("reflection_refine", "refine_loops.py:_periodic_reflection_refine_loop", (r"\[ReflectionRefine\]",),
             "every 30 minutes; needs vectors"),
    LoopSpec("scoped_refine", "refine_loops.py:_periodic_scoped_refine_loop", (r"\[ScopedRefine\]",),
             "every 30 minutes; needs 8 entries on one topic"),
    LoopSpec("habitual_phrases", "habitual_phrase_loop.py:_periodic_habitual_phrase_loop", (r"\[HabitualPhrases\]",),
             "idle; recomputed once per 24 hours"),
    LoopSpec("archive_sweep", "evidence_loops.py:_periodic_archive_sweep_loop", (r"\[StarMapCache\]",),
             "hourly; archives after 14 days, star map after 7"),
    LoopSpec("event_log_compact", "evidence_loops.py:_periodic_event_log_compact_loop", (r"\[EventLogCompact\]",),
             "every 6 hours; needs a 512 KB log or a first line older than 30 days"),
    LoopSpec("memory_recheck", "evidence_loops.py:_periodic_slow_memory_recheck_loop", (r"\[MemoryRecheck\]",),
             "only has work when old schema-v1 data exists"),
    LoopSpec("received_extraction", "received_extraction.py:_periodic_received_extraction_loop",
             (r"\[ReceivedExtraction\]",), "needs chat sync; idle in a sandbox"),
    LoopSpec("organizer", "long_term_sync.py:_periodic_organizer_loop", (), "needs a sync binding; idle in a sandbox"),
    LoopSpec("embedding_worker", "embedding_worker.py:_run", (r"EmbeddingService: ready",),
             "local ONNX vectors; polls every 5 or 20 s, shorter than a wake point, so its wake-ups are not logged"),
    LoopSpec("idle_session_reset", "lifecycle.py:_idle_session_reset_loop", (r"idle_session_reset: ",),
             "main server; ends a session after 30 minutes of silence"),
)

_TIMESTAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
#: Lines that show which speech-synthesis path a session took.
TTS_PATTERNS = (r"dummy worker", r"TTS Worker 未启用")


def scan_logs(log_dir: Path, patterns: dict[str, tuple[str, ...]]) -> dict[str, list[str]]:
    """Simulated timestamps of the log lines matching each named pattern set."""
    compiled = {name: [re.compile(pattern) for pattern in group] for name, group in patterns.items() if group}
    hits: dict[str, list[str]] = {name: [] for name in compiled}
    if not log_dir.is_dir():
        return hits
    for path in sorted(log_dir.glob("*.log")):
        if path.name.endswith("_error.log"):
            continue  # the error log repeats lines of the main log
        try:
            text = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            match = _TIMESTAMP.match(line)
            if not match:
                continue
            for name, group in compiled.items():
                if any(pattern.search(line) for pattern in group):
                    hits[name].append(match.group(1))
    return hits


def summarize_wakes(wake_log: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per origin: how often it woke, and the first and last simulated time."""
    origins: list[str] = wake_log.get("origins", [])
    summary: dict[str, dict[str, Any]] = {}
    for stamp, index in wake_log.get("wakes", []):
        origin = origins[index] if 0 <= index < len(origins) else "?"
        row = summary.setdefault(origin, {"count": 0, "first": stamp, "last": stamp})
        row["count"] += 1
        row["first"] = min(row["first"], stamp)
        row["last"] = max(row["last"], stamp)
    for row in summary.values():
        row["first"] = dt.datetime.fromtimestamp(row["first"]).isoformat(timespec="seconds")
        row["last"] = dt.datetime.fromtimestamp(row["last"]).isoformat(timespec="seconds")
    return summary


def _matches(origin: str, wake_origin: str) -> bool:
    """Whether a wake-log origin ("<path>:<qualified name>") is the timer of a loop spec."""
    path, _, qualname = origin.rpartition(":")
    file_name, _, function = wake_origin.partition(":")
    return path.endswith(file_name) and qualname.rsplit(".", 1)[-1] == function


def loop_report(wake_log: dict[str, Any], log_dir: Path) -> list[dict[str, Any]]:
    """One row per known loop: wake-ups and work done, with simulated times."""
    wakes = summarize_wakes(wake_log)
    work = scan_logs(log_dir, {spec.name: spec.work_patterns for spec in BACKGROUND_LOOPS})
    rows = []
    for spec in BACKGROUND_LOOPS:
        woke = {"count": 0, "first": None, "last": None}
        if spec.wake_origin:
            for origin, row in wakes.items():
                if _matches(origin, spec.wake_origin):
                    woke = row
                    break
        worked = work.get(spec.name, [])
        rows.append(
            {
                "loop": spec.name,
                "wake_ups": woke["count"],
                "first_wake": woke["first"],
                "last_wake": woke["last"],
                "work_log_lines": len(worked),
                "work_times": worked[:40],
                "note": spec.note,
            }
        )
    return rows


__all__ = ["BACKGROUND_LOOPS", "LoopSpec", "TTS_PATTERNS", "loop_report", "scan_logs", "summarize_wakes"]
