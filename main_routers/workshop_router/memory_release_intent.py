"""Recover exact Workshop admission claims after a Main-only restart."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from filelock import FileLock

from utils.asyncio_retirement import await_completion_with_cancel, await_retirement
from utils.character_memory import character_config_mutation_lock
from utils.cloudsave_runtime import is_write_fence_active
from utils.config_manager import get_character_uid, is_valid_character_uid
from utils.file_utils import atomic_write_json, read_json_tolerating_replace

from ._shared import logger


def _directory(manager) -> Path:
    # The local state directory sits under the storage anchor, outside cloudsave.
    # A different runtime root under the same anchor never inherits this work.
    root = Path(manager.app_docs_dir)
    state = Path(getattr(manager, "local_state_dir", root / "state"))
    if not root.is_absolute() or not state.is_absolute():
        raise ValueError("Workshop recovery requires an absolute storage root")
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()[:16]
    return state / "workshop-claims" / key


def _checksum(path: Path, entries: dict) -> str:
    # Detect a damaged record, even when a changed token still parses as JSON.
    data = json.dumps([path.stem, entries], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _write_claims(path: Path, entries: dict) -> None:
    atomic_write_json(path, {"claims": entries, "checksum": _checksum(path, entries)}, strict_dir_sync=True)


@dataclass
class ReleaseIntent:
    path: Path
    lock: FileLock

    @classmethod
    def acquire(cls, path: Path) -> ReleaseIntent:
        lock = FileLock(path.with_suffix(".lock"), timeout=0, thread_local=False)
        lock.acquire()
        return cls(path, lock)

    def finish(self, settled: bool) -> None:
        try:
            if settled:
                self.path.unlink(missing_ok=True)
        finally:
            self.lock.release()
        # Each key belongs to just one operation and is never published again.
        if settled:
            self.path.with_suffix(".lock").unlink(missing_ok=True)


def begin_release(manager, uids: dict[str, str | None], claims: dict[str, str]) -> ReleaseIntent | None:
    """Persist before the first RPC and exclusively own the record through the roster commit."""
    # Memory rejects a missing UID before acquiring any hold.
    entries = {name: (uid, claims[name]) for name, uid in uids.items() if uid}
    if not entries:
        return None
    directory = _directory(manager)
    directory.mkdir(parents=True, exist_ok=True)
    intent = ReleaseIntent.acquire(directory / f"{uuid.uuid4().hex}.json")
    try:
        _write_claims(intent.path, entries)
    except BaseException:
        intent.finish(True)
        raise
    return intent


def _pending(manager) -> list[Path]:
    try:
        return [path for path in _directory(manager).iterdir() if re.fullmatch(r"[a-f0-9]{32}\.json", path.name)]
    except FileNotFoundError:
        return []


def _read_claims(manager, path: Path) -> tuple[dict, dict, bool] | None:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Invalid Workshop record")
        record = read_json_tolerating_replace(path)
        entries = record.get("claims") if isinstance(record, dict) else None
        if not isinstance(entries, dict) or not entries or record.get("checksum") != _checksum(path, entries):
            raise ValueError("Invalid Workshop record")
        for name, entry in entries.items():
            if not (name and isinstance(entry, list) and len(entry) == 2 and is_valid_character_uid(entry[0])
                    and isinstance(entry[1], str) and entry[1]):
                raise ValueError("Invalid Workshop claim")
    except FileNotFoundError:
        return {}, {}, False
    except ValueError:
        logger.warning("Workshop claim recovery ignored an invalid record")
        return None

    # Consult the actual published roster, never a cached or synthesized default.
    if path.parent != _directory(manager) or is_write_fence_active(manager):
        raise RuntimeError("Workshop storage unavailable for recovery")
    roster = read_json_tolerating_replace(manager.get_runtime_config_path("characters.json"))
    roles = roster.get("猫娘") if isinstance(roster, dict) else None
    if not isinstance(roles, dict):
        raise ValueError("Invalid character roster")
    uids = {name: get_character_uid(card) for name, card in roles.items() if isinstance(card, dict)}
    counts = Counter(uids.values())
    claims = {}
    uncertain = {}
    for name, (uid, token) in entries.items():
        if name not in roles:
            continue  # Committed deletion. Only a new publication may supersede its hold.
        if not uids.get(name) or counts[uids[name]] != 1:
            uncertain[name] = entries[name]
        elif uids[name] == uid:
            claims[name] = (token,)
    return claims, uncertain, len(uncertain) < len(entries)


async def recover_release(manager, path: Path) -> None:
    """Withdraw only this transaction's still-published owners and retire on acknowledgement."""
    from ..characters_router import notify_memory_server_reload

    async with character_config_mutation_lock:
        intent, cancelled = await await_completion_with_cancel(asyncio.to_thread(ReleaseIntent.acquire, path))
        settled = False
        try:
            if cancelled:
                raise asyncio.CancelledError
            result = await await_retirement(asyncio.to_thread(_read_claims, manager, path))
            if result is None:
                return
            claims, uncertain, progressed = result
            if claims and not await notify_memory_server_reload(
                reason="恢复未完成的工坊角色记忆声明撤回",
                release_derived_task_claims=claims,
                replay_released_outbox=True,
            ):
                raise RuntimeError("Workshop claim withdrawal not acknowledged")
            if uncertain:
                # Persist only the unresolved names. A crash before replacement
                # can repeat the same token withdrawal, never a different one.
                if progressed:
                    await await_retirement(asyncio.to_thread(_write_claims, path, uncertain))
                raise RuntimeError("Unconfirmed Workshop identities")
            settled = True
        finally:
            await await_retirement(asyncio.to_thread(intent.finish, settled))


async def recover_pending_releases(manager) -> None:
    """A busy owner or offline Memory should not delay other independent records."""
    retry = False
    for path in await asyncio.to_thread(_pending, manager):
        try:
            await recover_release(manager, path)
        except Exception:
            retry = True
    if retry:
        raise RuntimeError("Workshop claim recovery still pending")
