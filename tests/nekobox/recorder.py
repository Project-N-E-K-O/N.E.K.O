"""What a run leaves behind: the files under ``<run dir>/record/``.

Line-oriented streams are appended to as the run goes, so an interrupted run
keeps everything up to the interruption:

- ``conversation.jsonl``  -- every message of both sides with its simulated time
- ``ledger.jsonl``        -- the truth ledger (written by ``simuser.ledger``)
- ``simuser_calls.jsonl`` -- one line per model call of the simulated user
- ``neko_calls.jsonl``    -- one line per outbound call of the stack under test
- ``advances.jsonl``      -- one line per fast-forward
- ``events.jsonl``        -- session starts and ends, proactive requests, errors
- ``neko_llm_requests.jsonl`` -- request bodies of the stack's model calls
  (written by the child itself when prompt recording is on)

Whole-file documents are written once: ``run_config.json``, ``plan.json`` and,
at the end, ``summary.json``.

Every line passes through ``keys.scrub`` before it is written.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.nekobox import keys
from tests.nekobox.atomic_io import atomic_write_bytes


class RunRecorder:
    def __init__(self, record_dir: Path) -> None:
        self.dir = record_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.counts: dict[str, int] = {}

    def path(self, name: str) -> Path:
        return self.dir / name

    def append(self, stream: str, item: dict[str, Any]) -> None:
        """Append one JSON line to ``<stream>.jsonl``."""
        line = keys.scrub(json.dumps(item, ensure_ascii=False))
        with self.path(f"{stream}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        self.counts[stream] = self.counts.get(stream, 0) + 1

    def write_json(self, name: str, data: Any) -> Path:
        """Write a whole JSON document, atomically."""
        text = keys.scrub(json.dumps(data, ensure_ascii=False, indent=2))
        target = self.path(name)
        atomic_write_bytes(target, text.encode("utf-8"))
        return target

    def read_stream(self, stream: str) -> list[dict[str, Any]]:
        target = self.path(f"{stream}.jsonl")
        if not target.exists():
            return []
        rows = []
        for line in target.read_bytes().decode("utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows


__all__ = ["RunRecorder"]
