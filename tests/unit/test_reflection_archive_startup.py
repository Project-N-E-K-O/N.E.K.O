"""Startup visibility when legacy and sharded reflection archives coexist."""

import asyncio
from collections import Counter
from unittest.mock import AsyncMock

import pytest

from memory import cold_store
from memory.archive_shards import MIGRATION_SENTINEL_FILENAME, REFLECTION_ARCHIVE_DIRNAME
from utils.file_utils import atomic_write_json


_CHARACTER = "ArchiveTest"


@pytest.fixture
def start_memory_archives(clean_user_data_dir, tmp_path, monkeypatch):
    from app.memory_server import evidence_loops
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine
    from utils.config_manager import get_config_manager

    monkeypatch.setattr(get_config_manager(), "memory_dir", tmp_path)

    async def start(*, interrupt=False):
        # Reconstruct the engines on every boot, using the same on-disk character.
        facts = FactStore()
        engine = ReflectionEngine(facts, PersonaManager())
        with monkeypatch.context() as boot:
            boot.setattr(evidence_loops.runtime, "fact_store", facts)
            boot.setattr(evidence_loops.runtime, "reflection_engine", engine)
            if interrupt:
                # Cancel the next boot step after the real reflection importer ran.
                boot.setattr(facts, "aone_shot_archive_migration", AsyncMock(side_effect=asyncio.CancelledError))
            await evidence_loops._aone_shot_archive_migration_if_needed(_CHARACTER)

    return start


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["mixed", "leftover-flat", "interrupted"])
async def test_reflection_history_visible_once_across_restarts(tmp_path, start_memory_archives, scenario):
    directory = tmp_path / _CHARACTER
    directory.mkdir()
    older = {"id": "older", "text": "first reflection", "archived_at": "2026-01-01T11:00:00"}
    newer = {"id": "newer", "text": "second reflection", "archived_at": "2026-01-02T11:00:00"}
    flat = directory / "reflections_archive.json"
    atomic_write_json(flat, [older])

    if scenario == "interrupted":
        with pytest.raises(asyncio.CancelledError):
            await start_memory_archives(interrupt=True)

    folder = directory / REFLECTION_ARCHIVE_DIRNAME
    folder.mkdir(exist_ok=True)
    atomic_write_json(folder / "2026-01-02_aaaaaaaa.json", [newer])
    if scenario == "leftover-flat":
        # A restore can bring back the old file after an import already committed.
        atomic_write_json(folder / "2026-01-01_bbbbbbbb.json", [older])
        atomic_write_json(folder / MIGRATION_SENTINEL_FILENAME, {
            "migrated_at": "2026-01-03T11:00:00", "source": flat.name, "entries": 1, "shards": 1,
        })

    for _ in range(2):
        await start_memory_archives()
        rows = cold_store.read_full(str(directory), kind="reflection")
        assert Counter((row["id"], row["text"]) for row in rows) == Counter(
            (row["id"], row["text"]) for row in (older, newer)
        )
        stubs = cold_store.status(str(directory), kind="reflection")
        assert Counter((row["id"], row["text_sha256"]) for row in stubs) == Counter(
            (row["id"], cold_store.text_sha256(row["text"])) for row in (older, newer)
        )
        assert all("text" not in row for row in stubs)
