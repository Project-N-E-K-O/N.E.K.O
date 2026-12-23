"""Numeric v2 ending receipts and public-memory archival."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from weakref import WeakValueDictionary

from memory.message_sources import THEATER_MEMORY_SOURCE

from .numeric_v2_performance import content_blocks, mixed_performance_blocks, scene_narration_text
from .numeric_v2_storage_transaction import discard_temporary_file, run_storage_mutation


# The caller strongly holds the lock inside with; idle receipt locks need not remain resident, so historical Session counts do not determine process memory.
_RECEIPT_LOCKS: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
_RECEIPT_LOCKS_GUARD = threading.Lock()
PUBLIC_ARCHIVES_PER_STORY_CHARACTER = 5
_RECEIPT_ID_RE = re.compile(r"^theater_end_[0-9a-f]{40}$")
# Set-aside save confirmations: monthly scans ignore them, explicit deletion still owns them.
_ORPHANED_RECEIPT_PREFIX = "orphaned-"
# Public cold archives that fail schema checks are moved here at startup. It is
# never trimmed; explicit character deletes, story forgets and package deletes
# erase the quarantined files that belong to their scope.
PUBLIC_ARCHIVE_QUARANTINE_DIRNAME = "quarantine_public_archives"
# Quarantine keeps the original ``sha256(session_id).json`` basename as the suffix.
_QUARANTINED_ARCHIVE_KEY_RE = re.compile(r"(?:^|-)([0-9a-f]{64})\.json$")
# Startup audit moves invalid/duplicate session files (full ledger and transcript)
# here as ``quarantined_file_name(reason, "<session_id>.json")``. It is never
# trimmed; explicit deletes/forgets erase the ones in their scope.
SESSION_QUARANTINE_DIRNAME = "quarantine"
# Files quarantined before the nonce was shortened carry a full 32-hex uuid.
_QUARANTINED_SESSION_NAME_RE = re.compile(
    r"^[a-z]+-\d+-[0-9a-f]{8}(?:[0-9a-f]{24})?-([A-Za-z0-9._-]+)\.json$"
)
_QUARANTINED_SESSION_FILE_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.json")
# Memory writes of end receipts deleted without a successor receipt (restart
# replacement, startup cleanup) wait here, one file per archive request, until
# the next archive/skip/forget of that character retracts them.
RETRACT_INTENT_DIRNAME = "retract_intents"
RETRACT_INTENT_SCHEMA = "neko.theater.retract-intent.v1"
# The memory service's latest story-forget marker per (story, character); the
# theater attaches it to archive requests issued after that forget completed.
FORGET_MARKER_DIRNAME = "forget_markers"
FORGET_MARKER_SCHEMA = "neko.theater.forget-marker.v1"
# Retention pruning is best-effort housekeeping after an archive is published.
# Keep retry scopes separate from ending receipts so an unrelated unreadable
# archive cannot block successor receipts from being created.
RETENTION_PENDING_DIRNAME = "public_archive_retention"
RETENTION_PENDING_SCHEMA = "neko.theater.public-archive-retention.v1"


class _PruneResult(int):
    """Removed archive count carrying whether the retention scan was complete."""  # noqa: DOCSTRING_CJK

    def __new__(cls, removed: int, *, scan_complete: bool) -> "_PruneResult":
        result = super().__new__(cls, removed)
        result.scan_complete = bool(scan_complete)
        return result


class _CommitResult(int):
    """Removed archive count carrying whether publication completed or was superseded."""  # noqa: DOCSTRING_CJK

    def __new__(cls, removed: int, *, status: str) -> "_CommitResult":
        result = super().__new__(cls, removed)
        result.status = str(status)
        return result


logger = logging.getLogger(__name__)


def quarantined_file_name(reason: str, original_name: str) -> str:
    """Name a quarantined file ``{reason}-{ms}-{nonce}-{original_name}``.

    The original basename stays as the suffix because scoped deletes attribute
    quarantined files by it. The nonce is kept short: without Windows long-path
    support a move past 260 characters fails, and a public archive basename
    alone is already 69 characters.
    """
    return f"{reason}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}-{original_name}"


def _retry_windows_permission_error(operation):
    """Retry transient Windows file-sharing failures without hiding persistent errors."""

    for delay in (0.005, 0.01, 0.02, 0.04, 0.08):
        try:
            return operation()
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(delay)
    return operation()


def _receipt_lock(path: Path) -> threading.Lock:
    """Serialize receipt creation by Session pointer within one process to prevent concurrent refreshes creating forks."""  # noqa: DOCSTRING_CJK

    key = str(path.resolve())
    with _RECEIPT_LOCKS_GUARD:
        lock = _RECEIPT_LOCKS.get(key)
        if lock is None:
            # Retain a strong local reference until return so the weak-reference table cannot immediately collect a new lock before with takes ownership.
            lock = threading.Lock()
            _RECEIPT_LOCKS[key] = lock
        return lock


class NumericV2ArchiveError(ValueError):
    """Invalid ending receipt or archive request."""  # noqa: DOCSTRING_CJK


class NumericV2ArchiveStore:
    """Persist archive receipts separately from story Sessions to avoid rewriting ended Ledgers."""  # noqa: DOCSTRING_CJK

    def __init__(self, theater_root: Path, *, write_transaction=nullcontext):
        self.write_transaction = write_transaction
        self.theater_root = Path(theater_root)
        self.root = Path(theater_root) / "numeric_v2" / "end_receipts"
        self.public_archive_root = Path(theater_root) / "numeric_v2" / "public_archives"
        self.public_archive_quarantine_root = (
            Path(theater_root) / "numeric_v2" / PUBLIC_ARCHIVE_QUARANTINE_DIRNAME
        )
        self.session_quarantine_root = (
            Path(theater_root) / "numeric_v2" / SESSION_QUARANTINE_DIRNAME
        )
        self.retract_intent_root = Path(theater_root) / "numeric_v2" / RETRACT_INTENT_DIRNAME
        self.forget_marker_root = Path(theater_root) / "numeric_v2" / FORGET_MARKER_DIRNAME
        self.retention_pending_root = Path(theater_root) / "numeric_v2" / RETENTION_PENDING_DIRNAME

    @staticmethod
    def _session_key(session_id: str) -> str:
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def _session_path(self, session_id: str) -> Path:
        return self.root / f"session-{self._session_key(session_id)}.json"

    def _forget_path(self, story_id: str, character_id: str) -> Path:
        key = json.dumps([story_id, character_id], ensure_ascii=False)
        return self.root.parent / "forget_transactions" / f"{self._session_key(key)}.json"

    def pending_forget(self, story_id: str, character_id: str) -> dict[str, Any] | None:
        """Return the durable, scoped intent left by an interrupted forget request."""
        pending = self._read(self._forget_path(story_id, character_id))
        if pending is not None and (
            pending.get("schema") != "neko.theater.forget.v1"
            or pending.get("story_id") != story_id
            or pending.get("character_id") != character_id
        ):
            raise NumericV2ArchiveError("numeric_forget_transaction_invalid")
        return pending

    def pending_forget_story_ids(self, character_id: str) -> list[str]:
        """Keep interrupted forget operations discoverable without their packages."""
        result = []
        for path in sorted((self.root.parent / "forget_transactions").glob("*.json")):
            pending = self._read(path)
            if pending and pending.get("character_id") == character_id:
                story_id = str(pending.get("story_id") or "")
                if self.pending_forget(story_id, character_id) != pending:
                    raise NumericV2ArchiveError("numeric_forget_transaction_invalid")
                result.append(story_id)
        return result

    def prepare_forget(self, *, story_id: str, character_id: str,
                       legacy_catgirl_name: str, session: Any = None) -> dict[str, Any]:
        """Freeze targets and the revision boundary before either service deletes data."""
        pending = self.pending_forget(story_id, character_id)
        if pending is not None:
            return pending
        scope = dict(story_id=story_id, character_id=character_id,
                     legacy_catgirl_name=legacy_catgirl_name)
        archives = self.list_public_archives(**scope, raise_on_io_error=True)
        receipts = self.receipt_paths_for_scope(**scope, raise_on_io_error=True)
        # An explicit forget also erases quarantined copies of this story's archives
        # and every quarantined archive whose owner can no longer be determined.
        quarantined = self.quarantined_public_archive_paths(
            **scope,
            session_ids=[str(session.session_id)] if session is not None else (),
            include_unattributable=True,
        )
        # Quarantined session files hold the full ledger; same policy as archives.
        quarantined_sessions = self.quarantined_session_paths(
            **scope,
            session_ids=[str(session.session_id)] if session is not None else (),
            include_unattributable=True,
        )
        pending = {
            "schema": "neko.theater.forget.v1", "story_id": story_id,
            "character_id": character_id,
            "session_id": session.session_id if session is not None else "",
            "through_revision": session.revision if session is not None else -1,
            "archive_files": [Path(archive["path"]).name for archive in archives],
            "receipt_files": [path.name for path in receipts],
            "quarantined_archive_files": [path.name for path in quarantined],
            "quarantined_session_files": [path.name for path in quarantined_sessions],
        }
        self._write(self._forget_path(story_id, character_id), pending)
        return pending

    def forget_paths_for_character(self, character_id: str) -> list[Path]:
        """Expose validated intent files for character deletion and rollback."""
        if not character_id:
            return []
        return [self._forget_path(story_id, character_id)
                for story_id in self.pending_forget_story_ids(character_id)]

    def _quarantined_file_names(self) -> list[str]:
        """List the quarantine directory strictly, so a failure never reads as "nothing there".

        ``Path.glob`` reports an unlistable directory as having no matches. A forget retried on that
        empty listing would delete the files it does know, drop the frozen intent and report success
        while the quarantined copy it was written for stays on disk.
        """

        quarantine_root = self.public_archive_quarantine_root
        if not quarantine_root.is_dir():
            return []
        try:
            with os.scandir(quarantine_root) as entries:
                return sorted(entry.name for entry in entries if entry.is_file())
        except OSError as exc:
            error = NumericV2ArchiveError("numeric_end_receipt_read_failed")
            error.path = str(quarantine_root)
            raise error from exc

    def _orphaned_receipt_names(self) -> list[str]:
        """List set-aside confirmations strictly so a frozen forget can retry their deletion."""

        if not self.root.is_dir():
            return []
        try:
            with os.scandir(self.root) as entries:
                names = [
                    entry.name
                    for entry in entries
                    if entry.is_file()
                    and entry.name.startswith(_ORPHANED_RECEIPT_PREFIX)
                    and entry.name.endswith(".json")
                ]
        except OSError as exc:
            error = NumericV2ArchiveError("numeric_end_receipt_read_failed")
            error.path = str(self.root)
            raise error from exc
        return sorted(names)

    def delete_forget_files(self, pending: Mapping[str, Any]) -> None:
        """Retry the original deletion list, including pointers orphaned by an interruption."""

        targets = []
        quarantined_names: list[str] | None = None
        orphaned_names: list[str] | None = None
        for key, root in (
            ("archive_files", self.public_archive_root),
            ("receipt_files", self.root),
            ("quarantined_archive_files", self.public_archive_quarantine_root),
        ):
            # Intents written before quarantine purging existed carry no quarantine list.
            names = pending.get(key, []) if key == "quarantined_archive_files" else pending[key]
            if not isinstance(names, list):
                raise NumericV2ArchiveError("numeric_forget_transaction_invalid")
            for name in names:
                if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_-]+\.json", name):
                    raise NumericV2ArchiveError("numeric_forget_transaction_invalid")
                targets.append(root / name)
                if key == "receipt_files":
                    # A restart may have set this receipt aside between the two attempts, and the
                    # next startup may quarantine the damaged set-aside copy under a generated name
                    # that still ends with this file name. Both copies belong to the frozen intent.
                    targets.append(root / f"{_ORPHANED_RECEIPT_PREFIX}{name}")
                    if orphaned_names is None:
                        # Listed once and strictly, like the quarantined copies: an unlistable
                        # directory must abort the retry instead of leaving a set-aside
                        # confirmation that ends with this name.
                        orphaned_names = self._orphaned_receipt_names()
                    targets.extend(
                        root / candidate
                        for candidate in orphaned_names
                        if candidate.endswith(name)
                    )
                    if quarantined_names is None:
                        # Listed once and strictly: an unlistable directory must abort the retry
                        # instead of completing it with the quarantined copy left behind.
                        quarantined_names = self._quarantined_file_names()
                    quarantine_root = self.public_archive_quarantine_root
                    targets.extend(
                        quarantine_root / candidate
                        for candidate in quarantined_names
                        if candidate.endswith(name)
                    )
        # Intents written before session-quarantine purging carry no such list.
        session_names = pending.get("quarantined_session_files", [])
        if not isinstance(session_names, list):
            raise NumericV2ArchiveError("numeric_forget_transaction_invalid")
        for name in session_names:
            if not isinstance(name, str) or not _QUARANTINED_SESSION_FILE_RE.fullmatch(name):
                raise NumericV2ArchiveError("numeric_forget_transaction_invalid")
            targets.append(self.session_quarantine_root / name)
        for path in targets:
            path.unlink(missing_ok=True)

    def complete_forget(self, story_id: str, character_id: str) -> None:
        self._forget_path(story_id, character_id).unlink(missing_ok=True)

    def _forget_marker_path(self, story_id: str, character_id: str) -> Path:
        key = json.dumps([story_id, character_id], ensure_ascii=False)
        return self.forget_marker_root / f"{self._session_key(key)}.json"

    def forget_marker(self, story_id: str, character_id: str) -> str:
        """Return the memory service's marker from this story's latest completed forget.

        Empty when the story was never forgotten for this character. Archive
        requests attach it so the memory service can tell them apart from late
        writes issued before the forget, which cannot know the marker.
        """
        payload = self._read(self._forget_marker_path(story_id, character_id))
        if payload is None:
            return ""
        marker = payload.get("forget_marker")
        if (
            payload.get("schema") != FORGET_MARKER_SCHEMA
            or payload.get("story_id") != story_id
            or payload.get("character_id") != character_id
            or not isinstance(marker, str)
            or not marker
        ):
            raise NumericV2ArchiveError("numeric_forget_marker_invalid")
        return marker

    def record_forget_marker(self, story_id: str, character_id: str, marker: str) -> None:
        """Durably adopt the marker a story forget just returned (before completing it)."""
        if not isinstance(marker, str) or not marker.strip():
            raise NumericV2ArchiveError("numeric_forget_marker_invalid")
        self._write(self._forget_marker_path(story_id, character_id), {
            "schema": FORGET_MARKER_SCHEMA,
            "story_id": story_id,
            "character_id": character_id,
            "forget_marker": marker,
        })

    def forget_marker_paths_for_character(self, character_id: str) -> list[Path]:
        """Markers die with their character, whose memory (and tombstones) go too."""
        if not character_id or not self.forget_marker_root.is_dir():
            return []
        paths = []
        for path in sorted(self.forget_marker_root.glob("*.json")):
            payload = self._read(path)
            if payload is not None and payload.get("character_id") == character_id:
                paths.append(path)
        return paths

    def _receipt_path(self, receipt_id: str) -> Path:
        # Receipt IDs must use the fixed server-generated format; forbid path separators and parent segments escaping the receipt root.
        if not _RECEIPT_ID_RE.fullmatch(str(receipt_id or "")):
            raise NumericV2ArchiveError("numeric_end_receipt_invalid")
        return self.root / f"{receipt_id}.json"

    def _public_archive_path(self, session_id: str) -> Path:
        return self.public_archive_root / f"{self._session_key(session_id)}.json"

    def _staged_archive_path(self, receipt_id: str) -> Path:
        # Pending archives share the receipt root so script-deletion transactions can use the same backup manifest.
        return self.root / f"staged-{self._receipt_path(receipt_id).stem}.json"

    def _retention_pending_path(
        self,
        *,
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> Path:
        key = json.dumps(
            [story_id, character_id, legacy_catgirl_name],
            ensure_ascii=False,
        )
        return self.retention_pending_root / f"{self._session_key(key)}.json"

    @staticmethod
    def _matches_character(
        payload: Mapping[str, Any],
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> bool:
        stored_character_id = str(payload.get("character_id") or "").strip()
        if character_id:
            return stored_character_id == character_id or bool(
                not stored_character_id
                and legacy_catgirl_name
                and str(payload.get("catgirl_name") or "").strip()
                == legacy_catgirl_name
            )
        return bool(
            not legacy_catgirl_name
            or str(payload.get("catgirl_name") or "").strip()
            == legacy_catgirl_name
        )

    @staticmethod
    def _same_performance(payload: Mapping[str, Any], opening_performed_at: str) -> bool:
        """Whether a cold archive was written for this performance, not an earlier one on a reused id.

        The opening clock is fixed when the Session starts and survives resuming, so it separates two
        performances that share a Session id after the previous file was replaced. Legacy archives carry
        no opening clock; those keep the revision cap alone, which still forbids crediting turns this
        performance never reached.
        """

        expected = str(opening_performed_at or "").strip()
        opening = payload.get("opening")
        stored = str(opening.get("performed_at") or "").strip() if isinstance(opening, Mapping) else ""
        return not expected or not stored or stored == expected

    @classmethod
    def _receipt_matches_staged(
        cls,
        receipt: Mapping[str, Any],
        staged: Mapping[str, Any],
    ) -> bool:
        """Whether a staged copy still belongs to the receipt that authorizes publishing it.

        The retry path decides from the receipt whether publishing is allowed at all, while the
        commit writes the staged body. If the two were swapped or edited independently, the body of
        another character or performance would be published under this confirmation. Fields the
        receipt never recorded (pre-upgrade receipts) stay permissive, exactly like the scans.
        """

        story = str(receipt.get("story_id") or "").strip()
        if story and story != str(staged.get("story_id") or "").strip():
            return False
        if not cls._matches_character(
            staged,
            str(receipt.get("character_id") or ""),
            str(receipt.get("catgirl_name") or ""),
        ):
            return False
        if not cls._same_performance(staged, str(receipt.get("opening_performed_at") or "")):
            return False
        # The commit takes both the published revision and the confirmation watermark from the
        # staged body. A version this receipt never confirmed must not be credited as saved, and a
        # version field that cannot be ordered against the receipt proves nothing either. Pre-upgrade
        # receipts carry no orderable number and keep relying on the identity checks above.
        #
        # A copy *below* the confirmed revision is as unusable as one above it: publishing it would
        # credit the receipt's whole range while the archive holds only a prefix of the dialogue, and
        # a restart that publishes the pointer receipt skips the backfill that would have rebuilt the
        # missing tail from the Session snapshot. Refusing keeps the copy for quarantine (restart
        # treats it as unverifiable and backfills at the confirmed revision) instead.
        through_revision = cls.orderable_confirmation_revision(receipt)
        if through_revision is None:
            return True
        staged_revision = staged.get("revision")
        return bool(
            isinstance(staged_revision, int)
            and not isinstance(staged_revision, bool)
            and staged_revision == through_revision
        )

    @staticmethod
    def _confirmation_revision(receipt: Mapping[str, Any]) -> int | None:
        """The version this receipt confirmed: its readable range, else its readable revision.

        ``dict.get(key, default)`` only falls back when the key is missing, so a damaged
        ``archive_through_revision`` beside an intact ``revision`` would be read as unusable and
        hide the receipt from publication, ordering and cleanup. Both fields are written from the
        same Session revision and ``update`` never changes the range, so the fallback cannot widen
        what a receipt claims.
        """

        for key in ("archive_through_revision", "revision"):
            value = receipt.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        return None

    @staticmethod
    def orderable_confirmation_revision(receipt: Mapping[str, Any]) -> int | None:
        """The version this receipt confirmed that an ordering step can compare.

        ``dict.get(key, default)`` only falls back when the key is missing, so a damaged
        ``archive_through_revision`` beside an intact ``revision`` used to read as unusable and
        block publishing, while the retry path had already accepted the same fallback. Both fields
        are written from the same Session revision and ``update`` never changes the range, so the
        fallback cannot widen what a receipt claims; a negative number names no version at all.
        """

        for key in ("archive_through_revision", "revision"):
            value = receipt.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(_retry_windows_permission_error(lambda: path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            error = NumericV2ArchiveError("numeric_end_receipt_read_failed")
            # On strict-enumeration failure, callers must identify the specific file so users can repair or move it.
            error.path = str(path)
            raise error from exc
        return value if isinstance(value, dict) else None

    @staticmethod
    def _staged_revision_beyond_session(
        archive: Mapping[str, Any],
        session_revision: int | None,
    ) -> bool:
        """Whether a staged copy reaches past the revision its Session actually recorded."""

        revision = archive.get("revision")
        if not isinstance(revision, int) or isinstance(revision, bool):
            return False
        if not isinstance(session_revision, int) or isinstance(session_revision, bool):
            return False
        return revision > session_revision

    @staticmethod
    def _invalid_staged_revision(archive: Mapping[str, Any]) -> bool:
        """Whether a staged body carries a revision no ordering step or reader can trust.

        Pre-upgrade copies may carry no revision at all; those stay permissive. A present value has
        to be a non-negative integer: strings and booleans never compare equal to a revision, and a
        negative number would be persisted as the confirmation watermark.
        """

        if "revision" not in archive:
            return False
        revision = archive.get("revision")
        return not (
            isinstance(revision, int)
            and not isinstance(revision, bool)
            and revision >= 0
        )

    @classmethod
    def _unorderable_confirmed_revision(cls, receipt: Mapping[str, Any]) -> bool:
        """Whether a receipt carries a confirmation watermark no ordering step can compare.

        Pre-upgrade receipts record neither field and stay permissive. Either readable field is
        enough to order the staged copy, exactly like the retry path that validated the request, so
        a damaged sibling must not block the same save. A present field that names no version
        proves nothing about what this receipt confirmed, and ``_receipt_matches_staged`` has to
        stay permissive for the legacy shape, so publishing under it would credit a version the
        receipt never reached.
        """

        if cls.orderable_confirmation_revision(receipt) is not None:
            return False
        return "archive_through_revision" in receipt or "revision" in receipt

    @staticmethod
    def _valid_public_archive_payload(payload: Mapping[str, Any] | None) -> bool:
        """Return whether a public archive payload names its story, session and owner."""
        return bool(
            payload is not None
            and payload.get("schema") == "neko.theater.numeric.v2.public-archive"
            and isinstance(payload.get("story_id"), str)
            and payload["story_id"].strip()
            and isinstance(payload.get("session_id"), str)
            and payload["session_id"].strip()
            and "character_id" in payload
            and isinstance(payload["character_id"], str)
        )

    @staticmethod
    def _write(path: Path, value: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent,
                prefix=f".{path.stem}-",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(json.dumps(dict(value), ensure_ascii=False, sort_keys=True).encode("utf-8"))
                temporary.flush()
                os.fsync(temporary.fileno())
            _retry_windows_permission_error(lambda: os.replace(temporary_path, path))
        except OSError as exc:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed") from exc
        finally:
            discard_temporary_file(temporary_path)

    @staticmethod
    def _reconciled_written_pointer(
        pointer: Mapping[str, Any],
        receipt: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Return the Session watermark a written receipt should backfill; never roll pointers back after a newer receipt takes ownership."""  # noqa: DOCSTRING_CJK

        if receipt.get("status") != "written":
            return None
        receipt_id = str(receipt.get("receipt_id") or "")
        if not receipt_id or str(pointer.get("receipt_id") or "") != receipt_id:
            return None
        # Same field-wise order as selection and recovery, and the same non-negative rule the
        # publication gate applies: ``dict.get`` only falls back on a missing key, so a damaged
        # range beside a readable revision would report "nothing to backfill" and leave the
        # pointer behind the confirmation memory already holds, while a negative range names no
        # version at all and would hide the version publication just confirmed.
        completed_revision = NumericV2ArchiveStore.orderable_confirmation_revision(receipt)
        if completed_revision is None:
            return None
        current_revision = pointer.get("archived_through_revision", -1)
        if not isinstance(current_revision, int) or isinstance(current_revision, bool):
            current_revision = -1
        if current_revision >= completed_revision:
            return None
        return {
            "receipt_id": receipt_id,
            "archived_through_revision": completed_revision,
        }

    @staticmethod
    def _same_receipt_owner(receipt: Mapping[str, Any], session: Any, session_id: str) -> bool:
        """Whether this receipt belongs to the same Session, story, character and performance."""  # noqa: DOCSTRING_CJK

        if str(receipt.get("session_id") or "") != session_id:
            return False
        if str(receipt.get("story_id") or "") != str(session.story_package_id or ""):
            return False
        if str(receipt.get("character_id") or "") != str(
            session.catgirl_binding.get("character_id") or ""
        ):
            return False
        stored_opening = str(receipt.get("opening_performed_at") or "").strip()
        current_opening = str(getattr(session, "opening_performed_at", "") or "").strip()
        # Legacy receipts predate the field; those keep the id, story and character match alone.
        return not stored_opening or not current_opening or stored_opening == current_opening

    def receipt_owns_session(self, receipt: Mapping[str, Any] | None, session: Any) -> bool:
        """Whether a receipt describes this exact Session's story, character and performance."""

        if not isinstance(receipt, Mapping):
            return False
        return self._same_receipt_owner(
            receipt,
            session,
            str(getattr(session, "session_id", "") or ""),
        )

    @classmethod
    def _same_ended_session(cls, receipt: Mapping[str, Any], session: Any, session_id: str) -> bool:
        """True when a receipt on disk describes exactly this ended Session revision."""  # noqa: DOCSTRING_CJK

        if receipt.get("revision") != int(session.revision):
            return False
        return cls._same_receipt_owner(receipt, session, session_id)

    def reconcile_written_receipt(self, receipt: Mapping[str, Any]) -> bool:
        """Repair interruption between receipt writing and Session watermark commit."""  # noqa: DOCSTRING_CJK

        session_id = str(receipt.get("session_id") or "")
        if not session_id:
            return False
        session_path = self._session_path(session_id)
        with _receipt_lock(session_path):
            pointer = self._read(session_path) or {}
            reconciled = self._reconciled_written_pointer(pointer, receipt)
            if reconciled is None:
                return False
            self._write(session_path, reconciled)
            return True

    @staticmethod
    def pending_retractions(receipt: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """Return the well-formed retraction obligations a receipt inherited."""

        result: list[dict[str, Any]] = []
        raw = (receipt or {}).get("pending_retractions")
        for entry in raw if isinstance(raw, list) else ():
            if not isinstance(entry, Mapping):
                continue
            request_id = str(entry.get("archive_request_id") or "").strip()
            attempt = entry.get("archive_attempt")
            through = entry.get("archive_through_revision")
            if (
                request_id
                and isinstance(attempt, int) and not isinstance(attempt, bool)
                and isinstance(through, int) and not isinstance(through, bool)
            ):
                result.append({
                    "archive_request_id": request_id,
                    "archive_attempt": attempt,
                    "archive_through_revision": through,
                })
        return result

    def _carried_retractions(self, previous: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """Collect the memory writes a replaced receipt may have left behind.

        A receipt that is neither written nor skipped may have issued archive
        attempts whose memory write timed out but still landed. Replacing it
        deletes its staged copy (the only local evidence), so the obligation to
        retract those attempts moves onto the new receipt instead.
        """

        if previous is None or previous.get("status") in {"written", "skipped"}:
            return []
        carried: dict[str, dict[str, Any]] = {}
        for entry in self.pending_retractions(previous):
            # An inherited obligation follows the same validity rule as this receipt's own fields:
            # the retract endpoint refuses a negative version, so carrying it would persist a
            # request every drain retries and fails without ever delivering it.
            if entry["archive_through_revision"] < 0:
                continue
            carried[entry["archive_request_id"]] = entry
        request_id = str(previous.get("archive_request_id") or "").strip()
        raw_attempt = previous.get("archive_attempt")
        attempt = (
            raw_attempt
            if isinstance(raw_attempt, int) and not isinstance(raw_attempt, bool) and raw_attempt > 0
            else 0
        )
        staged = self._staged_archive_path(str(previous.get("receipt_id") or "")).is_file()
        # Both fields are written from the same Session revision and ``update`` changes neither, so
        # whichever one is still readable bounds what this attempt could have sent. Reading them with
        # ``dict.get`` only fell back when the range was *missing*: a damaged range beside a readable
        # ``revision`` dropped the obligation and left the landed write unretracted, while the direct
        # retraction of the same receipt already falls back through ``receipt.get(...) or revision``.
        #
        # A negative number names no version and the retract endpoint refuses it (it requires
        # ``>= 0``), so such a field counts as damaged too: carrying it would persist an obligation
        # that can never be delivered and block every later save and skip of its successors.
        # ``_confirmation_revision`` deliberately stays permissive for listings and proofs; the paths
        # that credit a written receipt's version go through ``orderable_confirmation_revision``, so a
        # damaged negative field cannot hide the version publication already confirmed.
        through = None
        for key in ("archive_through_revision", "revision"):
            value = previous.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                through = value
                break
        if request_id and (attempt > 0 or staged) and through is not None:
            prior = carried.get(request_id)
            carried[request_id] = {
                "archive_request_id": request_id,
                "archive_attempt": max(attempt, int((prior or {}).get("archive_attempt") or 0)),
                "archive_through_revision": through,
            }
        return list(carried.values())

    def forget_retraction_obligations(self, pending: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Return the unresolved archive attempts of the receipts a forget deletes.

        Covers each receipt's own issued attempts and the ones it inherited from
        replaced receipts (``pending_retractions``). Unreadable receipts are
        skipped: this list is a best-effort second fence behind the memory
        server's story tombstone.
        """

        names = pending.get("receipt_files")
        obligations: dict[str, dict[str, Any]] = {}
        for name in names if isinstance(names, list) else ():
            if not isinstance(name, str) or not re.fullmatch(r"theater_end_[a-z0-9_-]+\.json", name):
                continue
            try:
                receipt = self._read(self.root / name)
            except NumericV2ArchiveError:
                continue
            if receipt is None:
                continue
            for entry in self._carried_retractions(receipt):
                obligations[entry["archive_request_id"]] = {
                    "story_id": str(receipt.get("story_id") or ""),
                    "session_id": str(receipt.get("session_id") or ""),
                    **entry,
                }
        return list(obligations.values())

    def _retract_intent_path(self, archive_request_id: str) -> Path:
        return self.retract_intent_root / f"{self._session_key(archive_request_id)}.json"

    def queue_retractions(
        self,
        receipt: Mapping[str, Any] | None,
        *,
        skip_request_ids: Iterable[str] = (),
    ) -> int:
        """Durably queue the unresolved memory writes of a receipt about to be deleted.

        Used where a receipt disappears without a successor that inherits its
        ``pending_retractions`` (restart replacement, startup cleanup). Written
        before the receipt and its staged copy are removed, so a crash in between
        keeps the obligation. Written and skipped receipts queue nothing: the
        player chose to keep that memory, or the skip already retracted it.
        """

        skipped = set(skip_request_ids)
        queued = 0
        for entry in self._carried_retractions(receipt):
            if entry["archive_request_id"] in skipped:
                continue
            path = self._retract_intent_path(entry["archive_request_id"])
            with _receipt_lock(path):
                try:
                    previous = self._read(path) or {}
                except NumericV2ArchiveError as exc:
                    if isinstance(exc.__cause__, OSError):
                        raise
                    previous = {}
                previous_attempt = previous.get("archive_attempt")
                if (
                    previous.get("archive_request_id") != entry["archive_request_id"]
                    or not isinstance(previous_attempt, int)
                    or isinstance(previous_attempt, bool)
                ):
                    previous_attempt = 0
                self._write(path, {
                    "schema": RETRACT_INTENT_SCHEMA,
                    "story_id": str((receipt or {}).get("story_id") or ""),
                    "session_id": str((receipt or {}).get("session_id") or ""),
                    "character_id": str((receipt or {}).get("character_id") or ""),
                    "catgirl_name": str((receipt or {}).get("catgirl_name") or ""),
                    **entry,
                    "archive_attempt": max(entry["archive_attempt"], previous_attempt),
                })
            queued += 1
        return queued

    def _retract_intents(self) -> list[tuple[Path, dict[str, Any]]]:
        if not self.retract_intent_root.is_dir():
            return []
        result = []
        for path in sorted(self.retract_intent_root.glob("*.json")):
            try:
                payload = self._read(path)
            except NumericV2ArchiveError:
                # Unreadable now; the next drain tries again. Never guess its owner.
                continue
            if (
                payload is None
                or payload.get("schema") != RETRACT_INTENT_SCHEMA
                or not str(payload.get("story_id") or "").strip()
                or not str(payload.get("session_id") or "").strip()
                or not self.pending_retractions({"pending_retractions": [payload]})
            ):
                continue
            result.append((path, payload))
        return result

    def pending_retract_intents(
        self,
        *,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> list[dict[str, Any]]:
        """Return the queued retractions owed to one character's memory."""

        return [
            payload
            for _path, payload in self._retract_intents()
            if self._matches_character(payload, character_id, legacy_catgirl_name)
        ]

    def retract_intent_paths_for_character(
        self,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> list[Path]:
        """Queued retractions die with their character, whose memory is deleted too."""

        if not character_id and not legacy_catgirl_name:
            return []
        return [
            path
            for path, payload in self._retract_intents()
            if self._matches_character(payload, character_id, legacy_catgirl_name)
        ]

    def complete_retract_intent(self, intent: Mapping[str, Any]) -> bool:
        """Drop a queued retraction once the memory service confirmed it.

        A concurrent queue call may have raised the attempt number meanwhile;
        that newer obligation stays queued.
        """

        path = self._retract_intent_path(str(intent.get("archive_request_id") or ""))
        with _receipt_lock(path):
            current = self._read(path)
            if current is None:
                return True
            attempt = current.get("archive_attempt")
            if (
                isinstance(attempt, int)
                and not isinstance(attempt, bool)
                and attempt > int(intent.get("archive_attempt") or 0)
            ):
                return False
            path.unlink(missing_ok=True)
            return True

    def create_or_get(self, session: Any) -> dict[str, Any]:
        session_id = str(session.session_id)
        session_path = self._session_path(session_id)
        with _receipt_lock(session_path):
            pointer = self._read(session_path)
            previous_receipt_id = str((pointer or {}).get("receipt_id") or "")
            if pointer and pointer.get("receipt_id"):
                existing = self.load(str(pointer["receipt_id"]))
                if existing is not None and not self._same_receipt_owner(existing, session, session_id):
                    # The pointer outlived a reused Session id. Returning this receipt would hand
                    # another performance's confirmation to this one, and taking the pointer over
                    # would publish its staged copy or inherit its watermark.
                    raise NumericV2ArchiveError("numeric_end_receipt_identity_conflict")
                reconciled = self._reconciled_written_pointer(pointer, existing or {})
                if reconciled is not None:
                    # A process can stop between atomic writes of a written receipt and watermark pointer; reconcile before creating the next receipt.
                    self._write(session_path, reconciled)
                    pointer = reconciled
                # A Session can exit and resume repeatedly; only matching revisions identify the same exit receipt.
                if existing is not None and existing.get("revision") == int(session.revision):
                    return existing
                if (
                    existing is not None
                    and existing.get("status") == "written"
                    and self.has_pending_public_archive(existing)
                    and not self._has_pending_forget(
                        str(existing.get("story_id") or ""),
                        str(existing.get("character_id") or ""),
                    )
                ):
                    # A successor receipt taking over the Session pointer must not orphan the
                    # previous written receipt's still-staged cold archive. Finish publishing it
                    # while the pointer still names that receipt; if publishing fails, keep the
                    # old pointer and staged copy intact and return the old retryable receipt so
                    # reads of the real ended Session are not blocked by the cold-archive error.
                    # Retention pruning has its own retry marker and never blocks takeover.
                    try:
                        commit_result = self.commit_staged_public_archive(
                            existing,
                            session_revision=int(session.revision),
                        )
                    except (NumericV2ArchiveError, OSError):
                        logger.warning(
                            "Numeric v2 keeps a written receipt pending publication before successor takeover: %s",
                            previous_receipt_id,
                            exc_info=True,
                        )
                        return existing
                    commit_status = getattr(commit_result, "status", "complete")
                    if commit_status not in {"complete", "superseded"}:
                        # `not_pointed` means the visible archive still lacks this version: it can
                        # belong to another performance that reused the id. Taking the pointer over
                        # below would delete this receipt and its staged copy as obsolete and drop
                        # the only cold copy of a save the player already confirmed, so keep the old
                        # pointer and let the retry publish first.
                        logger.warning(
                            "Numeric v2 keeps a written receipt whose staged archive the visible copy does not hold: %s",
                            previous_receipt_id,
                        )
                        return existing
                    if commit_status == "superseded":
                        latest_pointer = self._read(session_path) or {}
                        latest_receipt_id = str(latest_pointer.get("receipt_id") or "")
                        if latest_receipt_id and latest_receipt_id != previous_receipt_id:
                            latest = self.load(latest_receipt_id)
                            if latest is not None:
                                return latest
                            pointer = latest_pointer
                            previous_receipt_id = latest_receipt_id
            archived_through_revision = -1
            if pointer is not None:
                raw_archived_revision = pointer.get("archived_through_revision")
                if isinstance(raw_archived_revision, int) and not isinstance(raw_archived_revision, bool):
                    archived_through_revision = raw_archived_revision
                elif pointer.get("receipt_id"):
                    # Legacy pointers lack archive watermarks; treat successful old receipts as archived through their revision,
                    # avoiding duplicate neko-memory writes of the same public performance after an upgrade.
                    previous = self.load(str(pointer["receipt_id"]))
                    if previous is not None and previous.get("status") == "written":
                        previous_revision = previous.get("revision")
                        if isinstance(previous_revision, int) and not isinstance(previous_revision, bool):
                            archived_through_revision = previous_revision
            # Explicit forgetting means these revisions must never enter memory again; new receipts must not reset that watermark.
            forgotten_through_revision = getattr(session, "forgotten_through_revision", -1)
            if isinstance(forgotten_through_revision, int) and not isinstance(forgotten_through_revision, bool):
                archived_through_revision = max(
                    archived_through_revision,
                    forgotten_through_revision,
                )
            # Immutable ending facts determine both receipt/archive-request IDs, ensuring convergence after crashes or concurrent creation.
            seed = "\x1f".join(
                (
                    str(session.story_package_id),
                    session_id,
                    str(int(session.revision)),
                    str(session.catgirl_binding.get("character_id") or ""),
                )
            )
            digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
            receipt = {
                "schema": "neko.theater.numeric.v2.end-receipt",
                "receipt_id": f"theater_end_{digest[:40]}",
                "story_id": str(session.story_package_id),
                "session_id": session_id,
                "revision": int(session.revision),
                "character_id": str(session.catgirl_binding.get("character_id") or ""),
                "catgirl_name": str(session.catgirl_binding.get("catgirl_name") or ""),
                "status": "skipped" if archived_through_revision >= int(session.revision) else "pending",
                "archive_request_id": f"theater_archive_{digest}",
                "archive_from_revision": max(1, archived_through_revision + 1),
                "archive_through_revision": int(session.revision),
                "include_opening": archived_through_revision < 0,
                "opening_performed_at": str(getattr(session, "opening_performed_at", "") or ""),
            }
            if not previous_receipt_id:
                # The Session pointer can be lost on its own while the receipt (and its staged cold
                # archive) survives. The deterministic receipt ID still resolves that receipt: adopt
                # it instead of rewriting it as pending, or the page offers save/skip again and skip
                # retracts the remembered performance and deletes the only unpublished copy.
                detached = self._load_adoptable_receipt(receipt["receipt_id"])
                if (
                    detached is not None
                    and detached.get("revision") == int(session.revision)
                    and str(detached.get("character_id") or "")
                    == str(session.catgirl_binding.get("character_id") or "")
                    and not self._same_ended_session(detached, session, session_id)
                ):
                    # The id seed omits the opening clock, so another performance that reused this id
                    # maps to the same receipt name. Overwriting it would adopt its watermark and
                    # orphan its staged copy; refuse and let the caller report a retryable error.
                    raise NumericV2ArchiveError("numeric_end_receipt_identity_conflict")
                if detached is not None and self._same_ended_session(detached, session, session_id):
                    if detached.get("status") == "written":
                        # Credit the version the publication gate ordered this receipt by: a
                        # negative range names no version, so the readable ``revision`` wins.
                        completed_revision = self.orderable_confirmation_revision(detached)
                        if completed_revision is None:
                            completed_revision = int(session.revision)
                        self._write(session_path, {
                            "receipt_id": receipt["receipt_id"],
                            "archived_through_revision": max(archived_through_revision, completed_revision),
                        })
                        return detached
                # Resuming a Session never repairs a lost pointer. Publish still-staged written
                # receipts before the successor takes the pointer: afterwards they are no longer
                # the pointed receipt, so neither their retry nor the page can publish them,
                # and cold-start cleanup sees only an older visible archive and treats their
                # staged copy as redundant. A pending forget has already frozen its delete list
                # without this copy, so publishing now would leave a cold archive the retried
                # forget never removes; leave it staged instead.
                if not self._has_pending_forget(str(receipt["story_id"]), str(receipt["character_id"])):
                    for unpublished in self.list_unpublished_written_receipts(
                        session_id,
                        receipt["character_id"],
                        session=session,
                        raise_on_io_error=True,
                    ):
                        try:
                            # Persist the recovered watermark through the old receipt before its staged copy is
                            # consumed: if writing the successor fails, the retry must not declare the range that
                            # this publication just put into memory again.
                            self._restore_session_pointer(unpublished)
                            commit_result = self.commit_staged_public_archive(
                                unpublished,
                                session_revision=int(session.revision),
                            )
                        except (NumericV2ArchiveError, OSError):
                            # Handing the pointer to the successor would strand this confirmed
                            # version: its own retry is then a non-owner and only reports
                            # `superseded` while the visible archive stays older. Restore the
                            # pointer to it and return it, so the retry keeps publishing.
                            logger.warning(
                                "Numeric v2 keeps the old Session pointer when a staged written receipt still cannot publish: %s",
                                unpublished.get("receipt_id"),
                                exc_info=True,
                            )
                            return self._restore_session_pointer(unpublished)
                        if getattr(commit_result, "status", "complete") not in {"complete", "superseded"}:
                            return self._restore_session_pointer(unpublished)
                        # That confirmed version is now in the cold archive, therefore in memory. Carry its
                        # watermark into the successor receipt, or a later save declares the same range again
                        # and the capsule re-archives revisions the player already recorded.
                        # Same order as the publication gate: a negative range proves nothing,
                        # so the readable ``revision`` carries the confirmed watermark instead.
                        published_through = self.orderable_confirmation_revision(unpublished)
                        if published_through is not None:
                            archived_through_revision = max(archived_through_revision, published_through)
                # A version that already published leaves no staged copy, so the loop above sees nothing even
                # though its range is in memory. Recover that watermark from what outlives the lost pointer:
                # the newest written receipt of this Session for this story, character and performance, and
                # the cold archive, which is only replaced after memory confirmed the performance. Without it
                # the successor declares `archive_from_revision=1` and the capsule archives revisions the
                # player already recorded.
                ended_revision = int(session.revision)
                opening_performed_at = str(getattr(session, "opening_performed_at", "") or "")
                recovered_through = -1
                # Only a written receipt proves memory confirmed a version; the cold archive alone does
                # not, because a legacy reopen backfills it from the whole Session before its replacement.
                receipt_confirmed = -1
                # A transient read failure is not "nothing published": crediting nothing would make the
                # successor claim the archived range again, so abort and let the caller retry.
                newest_written = self.newest_written_receipt_for_session(
                    session_id,
                    character_id=str(receipt["character_id"]),
                    session=session,
                    raise_on_io_error=True,
                )
                if newest_written is not None:
                    # Selection already ordered this receipt by its readable fields; reading the
                    # range with ``dict.get`` here would discard that same receipt when only its
                    # range is damaged, dropping a confirmation the older readable sibling proves.
                    newest_through = self.orderable_confirmation_revision(newest_written)
                    if newest_through is not None:
                        receipt_confirmed = min(newest_through, ended_revision)
                        recovered_through = max(recovered_through, receipt_confirmed)
                try:
                    public_payload = self._read(self._public_archive_path(session_id))
                except NumericV2ArchiveError as exc:
                    if isinstance(exc.__cause__, OSError):
                        raise
                    # A corrupt cold archive stays uncredited; the next save must not claim its range.
                    public_payload = None
                if (
                    public_payload is not None
                    and self._valid_public_archive_payload(public_payload)
                    and str(public_payload.get("session_id") or "") == session_id
                    and str(public_payload.get("story_id") or "") == str(receipt["story_id"])
                    and self._matches_character(
                        public_payload,
                        str(receipt["character_id"]),
                        str(receipt["catgirl_name"]),
                    )
                    and self._same_performance(public_payload, opening_performed_at)
                ):
                    public_revision = public_payload.get("revision")
                    if isinstance(public_revision, int) and not isinstance(public_revision, bool):
                        archived_version = min(public_revision, ended_revision)
                        published_confirmed = public_payload.get("confirmed_revision")
                        if isinstance(published_confirmed, int) and not isinstance(
                            published_confirmed, bool
                        ):
                            # This copy recorded the version memory confirmed when it was published,
                            # so it bounds itself: an older receipt that outlived its newer sibling
                            # must not push a version that is already in memory back to `pending`.
                            archived_version = min(archived_version, published_confirmed)
                        elif receipt_confirmed >= 0:
                            # That legacy backfill can also hold turns memory never confirmed while a
                            # written receipt stops at the version that was. Credit the archive only up
                            # to that receipt, so the rest stays unarchived and the player can still save.
                            archived_version = min(archived_version, receipt_confirmed)
                        else:
                            # Neither the copy nor a written receipt says which version reached memory.
                            # A legacy backfill can hold turns the player never saved, so this copy
                            # proves nothing about confirmation.
                            archived_version = -1
                        recovered_through = max(recovered_through, archived_version)
                if recovered_through >= 0:
                    archived_through_revision = max(archived_through_revision, recovered_through)
            # The staged publication above may have advanced the watermark; the successor must be written
            # with the range that is still unarchived, not the one computed from the lost pointer alone.
            receipt["status"] = "skipped" if archived_through_revision >= int(session.revision) else "pending"
            receipt["archive_from_revision"] = max(1, archived_through_revision + 1)
            receipt["include_opening"] = archived_through_revision < 0
            if previous_receipt_id and previous_receipt_id != receipt["receipt_id"]:
                # Written before the old receipt and its staged copy are deleted, so
                # a crash in between never loses a pending retraction.
                carried = self._carried_retractions(self.load(previous_receipt_id))
                if carried:
                    receipt["pending_retractions"] = carried
            self._write(self._receipt_path(receipt["receipt_id"]), receipt)
            self._write(session_path, {
                "receipt_id": receipt["receipt_id"],
                "archived_through_revision": archived_through_revision,
            })
            if previous_receipt_id and previous_receipt_id != receipt["receipt_id"]:
                # A new revision owns the unique pointer; the old receipt and pending archive are no longer reachable.
                previous_receipt = self.load(previous_receipt_id)
                previous_public_exists = self._public_archive_path(session_id).is_file()
                # Pre-upgrade data may have reached memory without a cold archive; retain these old written
                # receipts until reopening backfills the archive, or the only compatibility evidence is lost.
                if (
                    previous_receipt is None
                    or previous_receipt.get("status") != "written"
                    or (
                        previous_public_exists
                        and not self._bounds_a_backfilled_archive(previous_receipt)
                    )
                ):
                    for stale_path in (
                        self._receipt_path(previous_receipt_id),
                        self._staged_archive_path(previous_receipt_id),
                    ):
                        try:
                            stale_path.unlink()
                        except FileNotFoundError:
                            pass
                        except OSError:
                            # The successor receipt and its pointer are already written, so this
                            # handoff has completed; a leftover file must not turn it into a
                            # failure the caller would have to retry reads for.
                            logger.warning(
                                "Numeric v2 cannot delete a superseded receipt file",
                                exc_info=True,
                            )
            return receipt

    def load(self, receipt_id: str) -> dict[str, Any] | None:
        return self._read(self._receipt_path(receipt_id))

    def _load_adoptable_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        """Read a receipt a rebuilt Session may adopt, treating unreadable content as absent.

        A corrupt receipt cannot be adopted, and letting it raise would fail every read of that
        ended Session until the file is removed by hand. Treating it as missing reproduces the
        pre-adoption behaviour: the rebuild overwrites it with a fresh pending receipt, so the
        page offers save/skip again instead of the Session staying unreadable. Transient I/O
        failures still propagate, because overwriting a temporarily unreadable receipt would
        discard a possibly valid written receipt and its staged cold archive.
        """

        try:
            return self.load(receipt_id)
        except NumericV2ArchiveError as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            logger.warning(
                "Numeric v2 replaces an unreadable end receipt while rebuilding a lost Session pointer: %s",
                receipt_id,
                exc_info=True,
            )
            return None

    def load_for_session(self, session_id: str) -> dict[str, Any] | None:
        pointer = self._read(self._session_path(str(session_id)))
        if not pointer or not pointer.get("receipt_id"):
            return None
        receipt = self.load(str(pointer["receipt_id"]))
        if receipt is not None:
            self.reconcile_written_receipt(receipt)
        return receipt

    def has_written_receipt_for_session(self, session_id: str, revision: int | None = None) -> bool:
        """Check pre-upgrade written receipts for cold-archive backfill before reopening."""  # noqa: DOCSTRING_CJK

        normalized_session_id = str(session_id or "").strip()
        revision_matches = isinstance(revision, int) and not isinstance(revision, bool)
        receipt_paths = self.root.glob("theater_end_*.json") if self.root.is_dir() else ()
        for path in receipt_paths:
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError:
                continue
            if (
                receipt is not None
                and str(receipt.get("session_id") or "") == normalized_session_id
                and receipt.get("status") == "written"
                and (not revision_matches or receipt.get("revision") == revision)
            ):
                return True
        return False

    def _receipt_scan_paths(self, *, raise_on_io_error: bool = False) -> list[Path]:
        """Receipt files to scan, raising when the receipt directory itself cannot be listed.

        ``Path.glob`` silently returns nothing when the listing fails (it swallows the
        ``PermissionError``/``NotADirectoryError`` raised by its own ``scandir``), so a strict scan
        built on it would read "no receipts" from a directory it never listed -- exactly the
        misreading a caller about to delete those receipts must not get. ``os.scandir`` reports the
        failure, the same way ``_scan_public_archives`` does for cold archives.
        """

        if not self.root.is_dir():
            return []
        try:
            with os.scandir(self.root) as entries:
                names = [
                    entry.name
                    for entry in entries
                    if entry.is_file() and re.fullmatch(r"theater_end_.+\.json", entry.name)
                ]
        except OSError as exc:
            if not raise_on_io_error:
                return []
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from exc
        return [self.root / name for name in sorted(names)]

    def newest_written_receipt_for_session(
        self,
        session_id: str,
        *,
        character_id: str = "",
        session: Any | None = None,
        raise_on_io_error: bool = False,
    ) -> dict[str, Any] | None:
        """Newest written receipt of this Session (and character), so reopening can backfill its own revision.

        ``session`` narrows the selection to that performance's story and opening clock: the receipt
        id seed omits both, so a reused Session id can leave a higher revision of another story that
        would otherwise win here and then fail the owner check downstream, dropping a watermark this
        performance really confirmed.

        ``raise_on_io_error`` aborts on a transient read failure instead of reporting "no receipt":
        a caller that replaces (and then deletes receipts of) the old Session must not read an
        unreadable receipt as absent. Corrupt content stays skipped, exactly as in the destructive
        archive scans, because receipt cleanup skips unreadable files and cannot delete them.
        """

        normalized_session_id = str(session_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        if not normalized_session_id or not self.root.is_dir():
            return None
        newest: dict[str, Any] | None = None
        newest_revision = -1
        for path in self._receipt_scan_paths(raise_on_io_error=raise_on_io_error):
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError as exc:
                if raise_on_io_error and isinstance(exc.__cause__, OSError):
                    raise
                continue
            if receipt is None or str(receipt.get("session_id") or "") != normalized_session_id:
                continue
            if (
                normalized_character_id
                and str(receipt.get("character_id") or "") != normalized_character_id
            ):
                # Another character's higher revision on the same reused id would otherwise shadow
                # this character's watermark and get adopted as its confirmation.
                continue
            if session is not None and not self._same_receipt_owner(receipt, session, normalized_session_id):
                # Same reused id, same character, another story or performance: its revision must not
                # stand in for this performance's confirmation either.
                continue
            if receipt.get("status") != "written":
                continue
            revision = self.orderable_confirmation_revision(receipt)
            if revision is None:
                continue
            if revision > newest_revision:
                newest_revision = revision
                newest = receipt
        return newest

    def update(
        self,
        receipt: Mapping[str, Any],
        *,
        status: str,
        archive_request_id: str = "",
        archive_attempt: int | None = None,
    ) -> dict[str, Any]:
        if status not in {"pending", "writing", "written", "skipped"}:
            raise NumericV2ArchiveError("numeric_archive_status_invalid")
        updated = dict(receipt)
        updated["status"] = status
        if archive_request_id:
            updated["archive_request_id"] = archive_request_id
        if archive_attempt is not None:
            # Numbered before each memory request so a later skip can fence
            # exactly the attempts that may still be in flight.
            updated["archive_attempt"] = int(archive_attempt)
        self._write(self._receipt_path(str(updated.get("receipt_id") or "")), updated)
        session_id = str(updated.get("session_id") or "")
        if session_id:
            session_path = self._session_path(session_id)
            with _receipt_lock(session_path):
                pointer = self._read(session_path) or {}
                archived_through_revision = pointer.get("archived_through_revision", -1)
                if not isinstance(archived_through_revision, int) or isinstance(archived_through_revision, bool):
                    archived_through_revision = -1
                if status == "written":
                    # The same non-negative order the publication gate uses. A negative range names
                    # no version, so crediting it would leave the watermark behind the version this
                    # receipt is about to publish and make every successor re-send that range.
                    completed_revision = self.orderable_confirmation_revision(updated)
                    if completed_revision is not None:
                        archived_through_revision = max(archived_through_revision, completed_revision)
                self._write(session_path, {
                    "receipt_id": str(updated.get("receipt_id") or ""),
                    "archived_through_revision": archived_through_revision,
                })
        return updated

    async def mutate(self, operation, *args, **kwargs):
        return await run_storage_mutation(self.write_transaction, operation, *args, **kwargs)

    async def acreate_or_get(self, session: Any) -> dict[str, Any]:
        """Persist online requests through threads to avoid blocking the FastAPI event loop."""  # noqa: DOCSTRING_CJK

        return await self.mutate(self.create_or_get, session)

    async def aload(self, receipt_id: str) -> dict[str, Any] | None:
        """Read ending receipts asynchronously."""  # noqa: DOCSTRING_CJK

        return await asyncio.to_thread(self.load, receipt_id)

    async def aload_for_session(self, session_id: str) -> dict[str, Any] | None:
        return await self.mutate(self.load_for_session, session_id)

    async def areconcile_written_receipt(self, receipt: Mapping[str, Any]) -> bool:
        return await self.mutate(self.reconcile_written_receipt, receipt)

    async def aupdate(
        self,
        receipt: Mapping[str, Any],
        *,
        status: str,
        archive_request_id: str = "",
        archive_attempt: int | None = None,
    ) -> dict[str, Any]:
        """Atomically update archival state asynchronously."""  # noqa: DOCSTRING_CJK

        return await self.mutate(
            self.update,
            receipt,
            status=status,
            archive_request_id=archive_request_id,
            archive_attempt=archive_attempt,
        )

    def write_public_archive(
        self,
        *,
        title: str,
        session: Any,
        ending: Mapping[str, Any] | None,
    ) -> int:
        """Atomically save complete public performance; hidden Runtime state never enters cold archives."""  # noqa: DOCSTRING_CJK

        archive_path = self._public_archive_path(str(session.session_id))
        try:
            previous = self._read(archive_path)
        except NumericV2ArchiveError as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            # A corrupt archive is not a valid snapshot to preserve; move it aside so the
            # backfill path can publish a readable copy. Transient OS errors propagate so the
            # caller aborts replacement and keeps the retry state intact.
            self._quarantine_public_archive(archive_path)
            previous = None
        if previous is not None and not self._valid_public_archive_payload(previous):
            self._quarantine_public_archive(archive_path)
            previous = None
        previous = previous or {}
        now = datetime.now(timezone.utc).isoformat()
        archive = build_numeric_v2_public_archive(
            title=title,
            session=session,
            ending=ending,
        )
        archive.update({
            "created_at": str(previous.get("created_at") or now),
            "updated_at": now,
            # Rewriting after pausing the same Session must preserve user favorites.
            "pinned": previous.get("pinned") is True,
        })
        self._write(archive_path, archive)
        try:
            return self._prune_public_archives_with_retry(
                story_id=str(session.story_package_id),
                character_id=str(session.catgirl_binding.get("character_id") or ""),
                legacy_catgirl_name=str(session.catgirl_binding.get("catgirl_name") or ""),
            )
        except (NumericV2ArchiveError, OSError):
            # 公开档已经落盘并生效：保留清理只是这次写入的维护副作用，写不了重试标记时不得让
            # 旧格式回执的重新开始失败（调用方会在替换会话前把它当成整体失败返回 400）。
            # 先补记重试标记，下一次任意清理（发布、收藏、重启保留清理）再补做。
            logger.warning("Numeric v2 cannot finish retention after writing a public archive", exc_info=True)
            character_id = str(session.catgirl_binding.get("character_id") or "")
            if character_id:
                try:
                    self._mark_retention_pending(
                        story_id=str(session.story_package_id),
                        character_id=character_id,
                        legacy_catgirl_name=str(session.catgirl_binding.get("catgirl_name") or ""),
                    )
                except (NumericV2ArchiveError, OSError):
                    pass
            return _PruneResult(0, scan_complete=False)

    def stage_public_archive(
        self,
        *,
        receipt: Mapping[str, Any],
        title: str,
        session: Any,
        ending: Mapping[str, Any] | None,
    ) -> None:
        """Save a recoverable pending public archive before memory-service migration."""  # noqa: DOCSTRING_CJK

        receipt_id = str(receipt.get("receipt_id") or "")
        if str(receipt.get("session_id") or "") != str(session.session_id):
            raise NumericV2ArchiveError("numeric_end_receipt_mismatch")
        public_path = self._public_archive_path(str(session.session_id))
        previous = self._read(public_path) or {}
        now = datetime.now(timezone.utc).isoformat()
        archive = build_numeric_v2_public_archive(
            title=title,
            session=session,
            ending=ending,
        )
        archive.update({
            "created_at": str(previous.get("created_at") or now),
            "updated_at": now,
            "pinned": previous.get("pinned") is True,
        })
        self._write(self._staged_archive_path(receipt_id), archive)

    def _quarantine_public_archive(self, public_path: Path) -> None:
        quarantine_root = self.public_archive_quarantine_root
        quarantine_root.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(
                public_path,
                quarantine_root / quarantined_file_name("invalid", public_path.name),
            )
        except FileNotFoundError:
            pass

    def commit_staged_public_archive(
        self,
        receipt: Mapping[str, Any],
        *,
        allow_non_pointed: bool = False,
        session_revision: int | None = None,
    ) -> _CommitResult:
        """After memory-service success, atomically publish the pending archive and enforce retention."""  # noqa: DOCSTRING_CJK

        receipt_id = str(receipt.get("receipt_id") or "")
        staged_path = self._staged_archive_path(receipt_id)
        archive = self._read(staged_path)
        if archive is None:
            raise NumericV2ArchiveError("numeric_public_archive_stage_missing")
        session_id = str(receipt.get("session_id") or "")
        if str(archive.get("session_id") or "") != session_id:
            raise NumericV2ArchiveError("numeric_end_receipt_mismatch")
        if not self._valid_public_archive_payload(archive):
            # The listing and detail paths refuse a payload without schema, story, session and owner,
            # so publishing it would hand the player an archive no read path accepts while the only
            # cold copy is consumed. Keep the staged copy and the receipt untouched so the retry can
            # still run once the stage is repaired.
            return _CommitResult(0, status="not_pointed")
        if self._invalid_staged_revision(archive):
            # A revision that is not a non-negative integer cannot be ordered against the visible
            # archive: the branches below would treat it as a fresh or same version, overwriting a
            # readable copy or writing the bogus number as ``confirmed_revision``. Keep the staged
            # copy for a manual repair, exactly like an unusable body.
            return _CommitResult(0, status="not_pointed")
        if self._unorderable_confirmed_revision(receipt):
            # A receipt whose watermark cannot be ordered cannot authorize any staged version:
            # ``_receipt_matches_staged`` stays permissive for pre-upgrade receipts, so a damaged
            # receipt paired with a staged copy reaching past the recorded performance (for example
            # revision 999 in a three-turn Session) would publish that number as the confirmed
            # revision. Keep the staged copy for a manual repair, exactly like an unusable body.
            return _CommitResult(0, status="not_pointed")
        if self._staged_revision_beyond_session(archive, session_revision):
            # ``_receipt_matches_staged`` only caps a copy whose receipt still carries an orderable
            # version. Callers that know the Session (the takeover branch does) pass it so a copy
            # reaching past the recorded performance cannot claim a version it never reached.
            return _CommitResult(0, status="not_pointed")
        if not self._receipt_matches_staged(receipt, archive):
            # Publishing is authorized by the receipt but the body comes from the staged copy. A
            # copy of another story, character or performance would be written under this
            # confirmation and reported as saved; keep both sides as they are instead.
            return _CommitResult(0, status="not_pointed")
        staged_opening = archive.get("opening")
        staged_opening_performed_at = (
            str(staged_opening.get("performed_at") or "") if isinstance(staged_opening, Mapping) else ""
        )
        pointer = self._read(self._session_path(session_id)) or {}
        pointed_receipt_id = str(pointer.get("receipt_id") or "")
        if not allow_non_pointed and pointed_receipt_id and pointed_receipt_id != receipt_id:
            # A resumed Session produced a newer receipt while this older written receipt kept its
            # staged copy for pre-upgrade compatibility. Its retry must not overwrite the newer
            # cold archive (or publish an obsolete version before that archive exists).
            try:
                covered = self.has_valid_public_archive(
                    session_id=session_id,
                    story_id=str(archive.get("story_id") or ""),
                    revision=archive.get("revision"),
                    character_id=str(archive.get("character_id") or ""),
                    catgirl_name=str(archive.get("catgirl_name") or ""),
                    opening_performed_at=staged_opening_performed_at,
                    require_confirmed_revision=True,
                )
            except NumericV2ArchiveError:
                covered = False
            if not covered:
                # `superseded` promises the visible archive already holds this version. A pointer
                # that merely belongs elsewhere proves nothing: report the receipt as still
                # unpublished so the caller restores it instead of dropping the only cold copy.
                return _CommitResult(0, status="not_pointed")
            return _CommitResult(0, status="superseded")
        public_path = self._public_archive_path(session_id)
        try:
            existing = self._read(public_path)
        except NumericV2ArchiveError as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            # Unparseable JSON no longer blocks publishing the staged copy: move the broken
            # file aside (never delete it) and treat the slot as empty. Transient OS errors
            # propagate so the route reports the cold archive as still pending for retry.
            self._quarantine_public_archive(public_path)
            existing = None
        if existing is not None and not self._valid_public_archive_payload(existing):
            # The listing and detail paths refuse this payload, so retaining it as a same-version
            # archive would publish nothing readable. Move it aside and publish the staged copy.
            self._quarantine_public_archive(public_path)
            existing = None
        staged_character_id = str(archive.get("character_id") or "")
        staged_catgirl_name = str(archive.get("catgirl_name") or "")
        if (
            existing is not None
            and str(existing.get("session_id") or "") == session_id
            and (
                str(existing.get("story_id") or "") != str(archive.get("story_id") or "")
                or not self._matches_character(existing, staged_character_id, staged_catgirl_name)
                or not self._same_performance(existing, staged_opening_performed_at)
            )
        ):
            # The single archive slot is keyed by Session id: a copy of another story, character or
            # performance holds none of these turns, and writing here would overwrite its visible
            # archive and inherit its favorites and creation time.
            return _CommitResult(0, status="not_pointed")
        if (
            existing is not None
            and str(existing.get("session_id") or "") == session_id
            and str(existing.get("story_id") or "") == str(archive.get("story_id") or "")
            and isinstance(archive.get("revision"), int)
            and isinstance(existing.get("revision"), int)
            and existing.get("revision") > archive.get("revision")
        ):
            if not self._same_performance(existing, staged_opening_performed_at):
                # A newer version can also belong to another performance that reused this id, where
                # the visible archive holds none of this performance's turns. Deleting the staged copy
                # as redundant would drop its only cold copy and report it as saved; keep it
                # unpublished so the retry can publish it once that archive is gone.
                return _CommitResult(0, status="not_pointed")
            # A late retry of an older confirmed version can outlive its pointer: its staged copy
            # survived one pointer loss, a successor version was published, and then the pointer
            # was lost again. The visible archive already holds every turn this older version had,
            # so publishing it would roll the Session back for later reads. Its own confirmation
            # still has to become durable first: the body can be newer while memory confirmed only
            # this version, and this receipt may be the last record of that boundary.
            through_revision = archive.get("revision")
            confirmed_revision = existing.get("confirmed_revision")
            if isinstance(through_revision, int) and not isinstance(through_revision, bool) and (
                not isinstance(confirmed_revision, int)
                or isinstance(confirmed_revision, bool)
                or confirmed_revision < through_revision
            ):
                existing["confirmed_revision"] = int(through_revision)
                self._write(public_path, existing)
            # Drop the redundant staged copy instead, and keep the visible copy untouched. The
            # confirmation is already durable, so an undeletable leftover must not fail the handoff.
            try:
                staged_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("Numeric v2 cannot delete a superseded staged archive", exc_info=True)
            return _CommitResult(0, status="superseded")
        if (
            existing is not None
            and str(existing.get("session_id") or "") == session_id
            and str(existing.get("story_id") or "") == str(archive.get("story_id") or "")
            and "revision" in archive
            and existing.get("revision") == archive.get("revision")
        ):
            # The same id, story and version may belong to another performance that reused the id.
            # Reusing its body would consume this staged copy while the visible archive keeps the
            # other performance, so this version would be reported as saved without ever being shown.
            if not self._same_performance(existing, staged_opening_performed_at):
                return _CommitResult(0, status="not_pointed")
            # A previous attempt already published this version and only retention or staged cleanup
            # failed. Keep the visible copy unchanged so later favorites and identity refreshes win;
            # this retry only finishes retention and removes the staged copy.
            archive = existing
            revision = archive.get("revision")
            if isinstance(revision, int) and not isinstance(revision, bool):
                confirmed = archive.get("confirmed_revision")
                if (
                    not isinstance(confirmed, int)
                    or isinstance(confirmed, bool)
                    or confirmed < int(revision)
                ):
                    # Persist this confirmation on the visible copy: a surviving older receipt would
                    # otherwise pull the watermark back after the pointer is lost, and the rebuild
                    # would offer this already-saved revision again.
                    archive["confirmed_revision"] = int(revision)
                    self._write(public_path, archive)
        else:
            if existing is not None:
                # Writing a newer revision must not drop a favorite or original creation time that
                # was confirmed on the visible archive after this copy was staged.
                if "pinned" in existing:
                    archive["pinned"] = existing.get("pinned") is True
                if existing.get("created_at"):
                    archive["created_at"] = str(existing.get("created_at"))
            revision = archive.get("revision")
            if isinstance(revision, int) and not isinstance(revision, bool):
                # Memory confirmed exactly this version before publication. Recording it lets a later
                # recovery bound this copy on its own, when no receipt for that version survives.
                archive["confirmed_revision"] = int(revision)
            self._write(public_path, archive)
        try:
            removed = self._prune_public_archives_with_retry(
                story_id=str(archive.get("story_id") or ""),
                character_id=str(archive.get("character_id") or ""),
                legacy_catgirl_name=str(archive.get("catgirl_name") or ""),
            )
        except (NumericV2ArchiveError, OSError):
            # 可见副本已经写入或核实，发布完成；清理是维护副作用。写不了重试标记时不得让已完成的发布回失败，
            # 否则暂存与旧回执会一直挂着「待发布」，后继回执再也接不上，玩家拿不到新结局的保存回执。
            logger.warning("Numeric v2 cannot finish retention after publishing", exc_info=True)
            removed = 0
        # Publication is complete once the visible copy is written or verified. Retention
        # cleanup keeps its own retry marker, so an unrelated corrupt archive cannot keep
        # this staged copy and block successor receipts.
        try:
            staged_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            # The visible copy is what readers see, so publication is complete; a staged file that
            # cannot be deleted is leftover storage. Failing here would keep reporting this receipt as
            # unpublished, and the successor would keep handing the pointer back to it instead of
            # letting the next ending create its own receipt.
            logger.warning("Numeric v2 cannot delete a published staged archive", exc_info=True)
        return _CommitResult(int(removed), status="complete")

    def has_staged_public_archive(self, receipt_id: str) -> bool:
        """True once an archive attempt staged its copy, i.e. a memory write may exist.

        Staging happens after the receipt enters ``writing`` and before the memory
        request is sent; only a commit or an explicit skip removes the file.
        """

        return self._staged_archive_path(receipt_id).is_file()

    def staged_archive_verdict(
        self,
        receipt: Mapping[str, Any],
        *,
        session_revision: int | None = None,
    ) -> str:
        """Classify a written receipt's staged copy before a restart publishes or discards it.

        ``publishable``: the copy passes the read contract and belongs to this receipt.
        ``unverifiable``: the copy itself can never be published — its body is damaged, fails the
        read contract, or names another story, character, performance or version. No retry fixes
        that, so a restart must not treat it as "not published yet" and block forever.
        ``absent``: no staged copy at all.
        Transient I/O failures propagate: they may clear on retry and must not be mistaken for a
        damaged copy.

        ``session_revision`` is the caller's own Session snapshot. A staged copy newer than it was
        staged from another state, so publishing it would credit turns this Session never reached —
        the commit takes both the published revision and the confirmation watermark from the staged
        body, and an unorderable receipt revision (``"?"``) would not bound it on its own.
        """

        receipt_id = str(receipt.get("receipt_id") or "")
        if not receipt_id or not self.has_staged_public_archive(receipt_id):
            return "absent"
        try:
            staged = self._read(self._staged_archive_path(receipt_id))
        except NumericV2ArchiveError as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            return "unverifiable"
        if staged is None or not self._valid_public_archive_payload(staged):
            return "unverifiable"
        if str(staged.get("session_id") or "") != str(receipt.get("session_id") or ""):
            return "unverifiable"
        if self._invalid_staged_revision(staged) or self._staged_revision_beyond_session(
            staged, session_revision
        ):
            # A string, boolean or negative number cannot be ordered at all, and a copy above the
            # caller's Session credits turns it never recorded. The receipt's own version may be
            # unorderable too, so neither the identity check nor this cap would bound either case;
            # committing would overwrite a valid copy or persist a bogus confirmation watermark.
            return "unverifiable"
        if self._unorderable_confirmed_revision(receipt):
            # The commit refuses to publish anything under a watermark it cannot order, so this copy
            # can never be published: reporting it as publishable would make every restart ask again
            # and answer "still pending" forever. Quarantine keeps the bytes for a manual repair,
            # exactly like a damaged body. Pre-upgrade receipts record neither field and stay
            # publishable.
            return "unverifiable"
        return "publishable" if self._receipt_matches_staged(receipt, staged) else "unverifiable"

    def quarantine_unverifiable_staged_archive(self, receipt: Mapping[str, Any]) -> bool:
        """Move a staged copy that can never be published aside, keeping its bytes.

        Deleting it would drop the only record of what the stage held, and leaving it in place would
        keep every restart reporting this save as pending. A quarantined copy is never read as an
        archive; an explicit forget or character delete erases it with the rest of the scope.
        """

        receipt_id = str(receipt.get("receipt_id") or "")
        if not receipt_id:
            return False
        path = self._staged_archive_path(receipt_id)
        quarantine_root = self.public_archive_quarantine_root
        try:
            quarantine_root.mkdir(parents=True, exist_ok=True)
            _retry_windows_permission_error(
                lambda: os.replace(
                    path,
                    quarantine_root / quarantined_file_name("unverifiable", path.name),
                )
            )
        except FileNotFoundError:
            # The destination directory can vanish between ``mkdir`` and ``os.replace``: only report
            # success when the source really is gone, otherwise the caller would delete the receipt
            # and the next startup would drop the surviving body as an unowned leftover.
            return not path.exists()
        except OSError:
            logger.warning(
                "Numeric v2 cannot quarantine an unverifiable staged archive",
                exc_info=True,
            )
            return False
        return True

    def has_pending_public_archive(self, receipt: Mapping[str, Any]) -> bool:
        """True when a written receipt's staged copy is the only copy of its confirmed version."""

        if str(receipt.get("status") or "") != "written":
            return False
        receipt_id = str(receipt.get("receipt_id") or "")
        if not receipt_id or not self.has_staged_public_archive(receipt_id):
            return False
        # The same non-negative order publication uses: a damaged range reads as the revision it
        # sits beside, and a negative number proves nothing about what the visible copy covers.
        through_revision = self.orderable_confirmation_revision(receipt)
        if through_revision is None:
            # An unreadable version number cannot prove the visible archive covers it.
            return True
        try:
            staged = self._read(self._staged_archive_path(receipt_id))
        except NumericV2ArchiveError:
            # An unreadable staged copy cannot prove publication; keep it for the retry.
            return True
        if staged is None:
            return True
        if str(staged.get("session_id") or "") != str(receipt.get("session_id") or "") or not (
            self._receipt_matches_staged(receipt, staged)
        ):
            # The staged copy is a leftover of this receipt's own Session but not of the version it
            # confirms. Ask the visible archive with the receipt's own identity: a copy that covers
            # the confirmed version has nothing left to publish, and keeping the stale copy pending
            # would make the takeover branch publish it, get refused and hand the player the old
            # receipt forever.
            if self._receipt_covered_by_its_own_archive(receipt, through_revision):
                return False
            # Querying the visible archive with the staged body's own story, character and opening
            # can find a copy of another performance that reused this id and report this receipt as
            # published, while the only copy of its version is still the staged file.
            return True
        staged_opening = staged.get("opening")
        staged_opening_performed_at = (
            str(staged_opening.get("performed_at") or "") if isinstance(staged_opening, Mapping) else ""
        )
        try:
            covered = self.has_valid_public_archive(
                session_id=str(receipt.get("session_id") or ""),
                story_id=str(staged.get("story_id") or receipt.get("story_id") or ""),
                revision=through_revision,
                character_id=str(staged.get("character_id") or receipt.get("character_id") or ""),
                catgirl_name=str(staged.get("catgirl_name") or receipt.get("catgirl_name") or ""),
                opening_performed_at=staged_opening_performed_at,
                require_confirmed_revision=True,
            )
        except NumericV2ArchiveError:
            # An unreadable public archive cannot prove publication either; keep the staged copy.
            return True
        # A newer copy of a reused Session id that belongs to another performance holds none of
        # these turns, so it covers nothing here; the staged copy is still the only cold copy.
        return not covered

    def _receipt_covered_by_its_own_archive(
        self,
        receipt: Mapping[str, Any],
        through_revision: int,
    ) -> bool:
        """Whether the visible archive already holds this receipt's own confirmed version.

        A stale staged copy is not proof of publication, but the archive can still cover the
        version this receipt confirmed: ask it with the receipt's story, character and opening
        clock rather than the staged body's. Unreadable or unverifiable archives stay pending.
        """

        try:
            return self.has_valid_public_archive(
                session_id=str(receipt.get("session_id") or ""),
                story_id=str(receipt.get("story_id") or ""),
                revision=int(through_revision),
                character_id=str(receipt.get("character_id") or ""),
                catgirl_name=str(receipt.get("catgirl_name") or ""),
                opening_performed_at=str(receipt.get("opening_performed_at") or ""),
                require_confirmed_revision=True,
            )
        except NumericV2ArchiveError:
            return False

    def _visible_archive_proves_the_confirmation(self, receipt: Mapping[str, Any]) -> bool:
        """Whether the visible copy already holds the version this receipt confirmed.

        A Session that still exists resumes from its own confirmation. A copy that stops before
        that version -- or a legacy copy at the same version carrying no ``confirmed_revision`` --
        leaves this receipt as the only record of the save, and setting it aside would drop that
        confirmation out of the recovery scans: the next reopen would then claim an older version
        and ask again for the opening and turns memory already holds.
        """

        session_id = str(receipt.get("session_id") or "")
        if not session_id or not self._public_archive_path(session_id).is_file():
            return False
        through_revision = self.orderable_confirmation_revision(receipt)
        if through_revision is None:
            return False
        return self._receipt_covered_by_its_own_archive(receipt, through_revision)

    def _bounds_a_backfilled_archive(
        self,
        receipt: Mapping[str, Any],
        *,
        include_equal: bool = True,
    ) -> bool:
        """Whether this written receipt is the only record of how far memory was confirmed.

        A pre-upgrade reopen backfills the cold archive from the whole Session, so its revision can
        exceed the version that reached memory. A copy published by this version carries
        ``confirmed_revision`` and bounds itself; without it this receipt is the only bound, and
        deleting it lets the next recovery credit turns the player never saved — or, at the same
        revision, rebuild the saved turns as unsaved ones. Unreadable archives keep the receipt for
        the same reason a failed scan must not read as "nothing to keep".

        ``include_equal=False`` is for callers that only need the receipt while the archive reaches
        *beyond* the confirmed version: at the same revision the archive itself is the bound, so the
        receipt adds nothing and may be deleted.
        """

        session_id = str(receipt.get("session_id") or "")
        if not session_id:
            return False
        path = self._public_archive_path(session_id)
        if not path.is_file():
            return False
        try:
            payload = self._read(path)
        except NumericV2ArchiveError as exc:
            if isinstance(exc.__cause__, OSError):
                return True
            return False
        if payload is None or not self._valid_public_archive_payload(payload):
            return False
        if str(payload.get("session_id") or "") != session_id:
            return False
        published_confirmed = payload.get("confirmed_revision")
        if isinstance(published_confirmed, int) and not isinstance(published_confirmed, bool):
            return False
        archive_revision = payload.get("revision")
        if not isinstance(archive_revision, int) or isinstance(archive_revision, bool):
            return False
        through_revision = self.orderable_confirmation_revision(receipt)
        if through_revision is None:
            return False
        # Equal revisions still count: a legacy copy proves the receipt's own version was published,
        # and this receipt is then the only record that memory confirmed exactly that version.
        if include_equal:
            return archive_revision >= through_revision
        return archive_revision > through_revision

    def _holds_unverifiable_confirmation(self, receipt: Mapping[str, Any]) -> bool:
        """Whether this written receipt is the last record of a save nothing else can prove.

        The staged copy is gone and the cold archive either does not exist or does not cover this
        receipt's own confirmed range, so no scan, rebuild or backfill can tell how far memory was
        confirmed. Deleting the receipt then erases the player's
        only record of what was saved; keeping it among the active receipts instead would let a
        pointer-less recovery adopt a Session that no longer exists.
        """

        if str(receipt.get("status") or "") != "written":
            return False
        receipt_id = str(receipt.get("receipt_id") or "").strip()
        session_id = str(receipt.get("session_id") or "").strip()
        if not receipt_id or not session_id:
            return False
        if self.has_staged_public_archive(receipt_id):
            return False
        through_revision = self.orderable_confirmation_revision(receipt)
        if through_revision is None:
            # A confirmation whose range cannot be read is unprovable as well.
            return True
        if not self._public_archive_path(session_id).is_file():
            return True
        # A visible copy proves the save only when it holds this receipt's own performance at the
        # version it confirmed. An older copy of the same performance, or a copy of another
        # performance that reused the id, holds none of these turns and cannot replace the record.
        return not self._receipt_covered_by_its_own_archive(receipt, through_revision)

    def _orphan_confirmation_receipt(self, path: Path) -> bool:
        """Move a surviving confirmation out of every receipt scan, keeping its bytes.

        The ``orphaned-`` prefix keeps it out of ``theater_end_*.json`` scans, pointer recovery and
        staged-copy cleanup: it is an audit record for a later manual recovery, not a live receipt.
        """

        target = path.with_name(f"{_ORPHANED_RECEIPT_PREFIX}{path.name}")
        if target.exists():
            # The receipt id omits the opening clock, so another performance that reused this
            # Session id maps to the same file name; a fixed target would let its confirmation
            # overwrite the first one. ``quarantined_file_name`` keeps the original basename as the
            # suffix (scoped deletes still attribute it) and prefixes a timestamp and nonce.
            target = path.with_name(
                quarantined_file_name(_ORPHANED_RECEIPT_PREFIX.rstrip("-"), path.name)
            )
        try:
            # Antivirus and sync tools hold the file for a moment on Windows; the same retry the
            # atomic writes use covers those transient failures.
            _retry_windows_permission_error(lambda: os.replace(path, target))
        except OSError:
            logger.warning("Numeric v2 cannot set aside an unverifiable save confirmation", exc_info=True)
            return False
        return True

    def _has_pending_forget(self, story_id: str, character_id: str) -> bool:
        """Whether an interrupted forget owns this story/character scope."""

        if not story_id or not character_id:
            return False
        try:
            return self.pending_forget(story_id, character_id) is not None
        except NumericV2ArchiveError:
            # An unreadable intent still means a forget was started; never publish past it.
            return True

    def repair_unordered_written_receipts(
        self,
        session_id: str,
        *,
        session: Any | None = None,
        raise_on_io_error: bool = False,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Rebuild the version fields of written receipts from their own staged copy.

        A receipt whose ``revision``/``archive_through_revision`` was corrupted can never enter the
        publishing order, so keeping its staged copy alive is not recovery on its own. The staged
        copy is a projection of the same confirmed version and carries the Session's revision at
        staging time, and it is accepted only when it describes this receipt's own Session, story,
        character and opening, so adopting its number restores the lost boundary instead of guessing.
        A receipt that still proves its version through one readable field is never widened: the
        staged copy must sit at that version, or the receipt stays unordered, because promoting a
        later copy would mark turns the player never confirmed as saved.

        Returns the repaired receipts and the ids that stayed unordered: their staged copy is gone,
        unreadable, or belongs to another performance, and only a manual repair can resolve those.
        """  # noqa: DOCSTRING_CJK

        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id or not self.root.is_dir():
            return [], []
        repaired: list[dict[str, Any]] = []
        unrepairable: list[str] = []
        for path in self._receipt_scan_paths(raise_on_io_error=raise_on_io_error):
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError as exc:
                if raise_on_io_error and isinstance(exc.__cause__, OSError):
                    raise
                continue
            if (
                receipt is None
                or str(receipt.get("session_id") or "") != normalized_session_id
                or str(receipt.get("status") or "") != "written"
                or (session is not None and not self._same_receipt_owner(receipt, session, normalized_session_id))
            ):
                continue
            through_revision = receipt.get("archive_through_revision")
            through_ordered = (
                isinstance(through_revision, int)
                and not isinstance(through_revision, bool)
                and through_revision >= 0
            )
            revision = receipt.get("revision")
            revision_ordered = (
                isinstance(revision, int) and not isinstance(revision, bool) and revision >= 0
            )
            if through_ordered and revision_ordered:
                continue
            # A negative number never names a version: ``_unorderable_confirmed_revision`` and
            # ``_invalid_staged_revision`` already refuse to order one, so such a field counts as
            # damaged here as well and the version falls through to the field that survived.
            # A negative number never names a version: ``_unorderable_confirmed_revision`` and
            # ``_invalid_staged_revision`` already refuse to order one, so such a field counts as
            # damaged here as well and the version falls through to the field that survived.
            # Both fields were written from the same Session revision, so whichever one survived is
            # the boundary the player confirmed. The staged copy may fill in the damaged sibling
            # only at that same version: adopting a later copy would promote turns this receipt
            # never confirmed into ``confirmed_revision``.
            confirmed_revision = (
                int(through_revision)
                if through_ordered
                else int(revision)
                if revision_ordered
                else None
            )
            receipt_id = str(receipt.get("receipt_id") or "")
            if not receipt_id:
                continue
            try:
                staged = self._read(self._staged_archive_path(receipt_id))
            except NumericV2ArchiveError as exc:
                if raise_on_io_error and isinstance(exc.__cause__, OSError):
                    # A temporarily locked or unreadable staged copy is not a damaged one: the strict
                    # restart path must abort and retry instead of reporting this receipt as
                    # unrepairable and replacing the Session without publishing it.
                    raise
                staged = None
            staged_revision = (staged or {}).get("revision")
            session_revision = getattr(session, "revision", None) if session is not None else None
            if (
                not isinstance(staged, Mapping)
                or not isinstance(staged_revision, int)
                or isinstance(staged_revision, bool)
                or staged_revision < 0
                or (
                    isinstance(session_revision, int)
                    and not isinstance(session_revision, bool)
                    and staged_revision > session_revision
                )
                or str(staged.get("session_id") or "") != normalized_session_id
                or str(staged.get("story_id") or "") != str(receipt.get("story_id") or "")
                or (
                    confirmed_revision is not None
                    and int(staged_revision) != confirmed_revision
                )
                or not self._matches_character(
                    receipt,
                    str(staged.get("character_id") or ""),
                    str(staged.get("catgirl_name") or ""),
                )
                or not self._same_performance(staged, str(receipt.get("opening_performed_at") or ""))
            ):
                # Guessing a boundary from another performance's copy would publish turns this
                # receipt never confirmed; keep it unordered and let a manual repair decide.
                if receipt_id not in unrepairable:
                    unrepairable.append(receipt_id)
                continue
            repaired_receipt = dict(receipt)
            repaired_receipt["revision"] = int(staged_revision)
            repaired_receipt["archive_through_revision"] = int(staged_revision)
            self._write(self._receipt_path(receipt_id), repaired_receipt)
            logger.warning(
                "Numeric v2 按暂存副本重建了回执版本字段: %s -> %s",
                receipt_id,
                int(staged_revision),
            )
            repaired.append(repaired_receipt)
        return repaired, unrepairable

    def list_unpublished_written_receipts(
        self,
        session_id: str,
        character_id: str,
        *,
        session: Any | None = None,
        raise_on_io_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Written receipts of this Session and character whose confirmed cold archive is still only staged.

        ``session`` restricts the list to that performance's story and opening clock, so publishing it
        never writes another performance that reused the id into this story's cold archive.

        Receipts whose version field cannot be parsed keep their files untouched and are left out
        of the publishing order: a corrupt number must not abort pointer recovery.
        ``raise_on_io_error`` aborts on a transient read failure for the same reason as
        ``newest_written_receipt_for_session``: a Session replacement must not publish nothing and
        then delete a receipt whose still-staged copy is the only remaining one.
        """

        normalized_session_id = str(session_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        if not normalized_session_id or not self.root.is_dir():
            return []
        receipts: list[dict[str, Any]] = []
        for path in self._receipt_scan_paths(raise_on_io_error=raise_on_io_error):
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError as exc:
                if raise_on_io_error and isinstance(exc.__cause__, OSError):
                    raise
                continue
            if (
                receipt is None
                or str(receipt.get("session_id") or "") != normalized_session_id
                or str(receipt.get("character_id") or "") != normalized_character_id
                or str(receipt.get("status") or "") != "written"
                or (session is not None and not self._same_receipt_owner(receipt, session, normalized_session_id))
                or not self.has_pending_public_archive(receipt)
            ):
                continue
            through_revision = receipt.get(
                "archive_through_revision",
                receipt.get("revision"),
            )
            if not isinstance(through_revision, int) or isinstance(through_revision, bool):
                continue
            receipts.append(receipt)
        receipts.sort(key=lambda item: int(
            item.get("archive_through_revision", item.get("revision", 0)) or 0,
        ))
        return receipts

    def _restore_session_pointer(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Point the Session back at a written receipt whose publication still has to happen."""

        session_id = str(receipt.get("session_id") or "")
        through_revision = self._confirmation_revision(receipt)
        if through_revision is None:
            through_revision = -1
        if session_id:
            self._write(self._session_path(session_id), {
                "receipt_id": str(receipt.get("receipt_id") or ""),
                "archived_through_revision": through_revision,
            })
        return dict(receipt)

    def has_valid_public_archive(
        self,
        *,
        session_id: str,
        story_id: str = "",
        revision: int | None = None,
        character_id: str = "",
        catgirl_name: str = "",
        opening_performed_at: str = "",
        require_confirmed_revision: bool = False,
    ) -> bool:
        """Whether a readable cold archive already covers the Session at the requested revision.

        Missing or corrupt archives return False so the caller can backfill them; transient
        I/O failures propagate so the caller aborts replacement instead of overwriting a
        cold archive that may still be valid and only temporarily unreadable. A newer copy of
        the same Session id may belong to another performance that reused the id, so callers
        pass the receipt's owner and opening clock: a foreign copy covers nothing here.
        ``require_confirmed_revision`` separates "the body holds these turns" from "memory confirmed
        them": a legacy backfill carries no ``confirmed_revision``, so a copy at exactly this revision
        cannot prove it was saved until the caller writes the confirmation itself.
        """

        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id:
            return False
        try:
            payload = self._read(self._public_archive_path(normalized_session_id))
        except NumericV2ArchiveError as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            return False
        if payload is None or not self._valid_public_archive_payload(payload):
            return False
        if str(payload.get("session_id") or "") != normalized_session_id:
            return False
        if story_id and str(payload.get("story_id") or "") != str(story_id):
            return False
        if character_id and not self._matches_character(payload, character_id, catgirl_name):
            return False
        if opening_performed_at and not self._same_performance(payload, opening_performed_at):
            return False
        if isinstance(revision, int) and not isinstance(revision, bool):
            payload_revision = payload.get("revision")
            if not isinstance(payload_revision, int) or isinstance(payload_revision, bool):
                return False
            if payload_revision < revision:
                return False
            if require_confirmed_revision:
                confirmed = payload.get("confirmed_revision")
                if isinstance(confirmed, int) and not isinstance(confirmed, bool):
                    return confirmed >= revision
                # Only a strictly newer body proves this older version's turns are all present; at
                # the same revision the confirmation still has to be written by the caller.
                return payload_revision > revision
            return True
        return True

    def has_public_archive(self, session_id: str) -> bool:
        """Whether this Session id already owns a cold archive, therefore an earlier performance.

        Reopening keeps cold archives while a replacement deletes the previous Session file, so the
        archive is the lasting mark that the id belongs to another performance.
        """

        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id:
            return False
        return self._public_archive_path(normalized_session_id).is_file()

    def session_id_is_claimed(self, session_id: str, *, raise_on_io_error: bool = True) -> bool:
        """Whether a pointer, receipt or staged copy still belongs to this Session id.

        A Session id may be reused once its file is gone, but a performance that only reached the
        receipt or staged stage still owns the id: its receipt name is derived without the opening
        clock, so a new performance would adopt that receipt or overwrite its staged copy. Callers
        ask before starting a performance on the id; ``raise_on_io_error`` keeps a transient read
        failure from reporting the id as free.
        """

        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id:
            return False
        if self.has_public_archive(normalized_session_id):
            return True
        if self._session_path(normalized_session_id).is_file():
            return True
        if not self.root.is_dir():
            return False
        try:
            with os.scandir(self.root) as entries:
                names = sorted(entry.name for entry in entries if entry.is_file())
        except OSError as exc:
            if raise_on_io_error:
                raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from exc
            return True
        for name in names:
            if not (
                re.fullmatch(r"theater_end_[0-9a-f]{40}\.json", name)
                or re.fullmatch(r"staged-theater_end_[0-9a-f]{40}\.json", name)
            ):
                continue
            try:
                payload = self._read(self.root / name)
            except NumericV2ArchiveError as exc:
                if isinstance(exc.__cause__, OSError):
                    if raise_on_io_error:
                        raise
                    # A transient read failure may still belong to this id, so keep the id taken.
                    return True
                # Corrupt JSON/UTF-8 proves no ownership: claiming it would lock every new id out
                # of the theater, and a damaged record cannot be adopted anyway.
                logger.warning(
                    "Numeric v2 skips an unreadable archive record when checking Session id ownership: %s",
                    self.root / name,
                )
                continue
            if payload is not None and str(payload.get("session_id") or "") == normalized_session_id:
                return True
        return False

    def discard_staged_public_archive(self, receipt_id: str) -> None:
        try:
            self._staged_archive_path(receipt_id).unlink()
        except FileNotFoundError:
            pass

    async def awrite_public_archive(
        self,
        *,
        title: str,
        session: Any,
        ending: Mapping[str, Any] | None,
    ) -> int:
        return await self.mutate(
            self.write_public_archive,
            title=title,
            session=session,
            ending=ending,
        )

    async def astage_public_archive(self, **kwargs) -> None:
        await self.mutate(self.stage_public_archive, **kwargs)

    async def acommit_staged_public_archive(
        self,
        receipt: Mapping[str, Any],
        *,
        allow_non_pointed: bool = False,
        session_revision: int | None = None,
    ) -> int:
        return await self.mutate(
            self.commit_staged_public_archive,
            receipt,
            allow_non_pointed=allow_non_pointed,
            session_revision=session_revision,
        )

    async def adiscard_staged_public_archive(self, receipt_id: str) -> None:
        await self.mutate(self.discard_staged_public_archive, receipt_id)

    def _scan_public_archives(
        self,
        *,
        story_id: str = "",
        character_id: str = "",
        legacy_catgirl_name: str = "",
        raise_on_io_error: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        normalized_story_id = str(story_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        archives: list[dict[str, Any]] = []
        scan_complete = True
        try:
            with os.scandir(self.public_archive_root) as entries:
                paths = [
                    Path(entry.path)
                    for entry in entries
                    if entry.name.endswith(".json")
                ]
        except FileNotFoundError:
            return [], True
        except OSError:
            if raise_on_io_error:
                raise
            return [], False
        for path in paths:
            try:
                payload = self._read(path)
                modified_ns = path.stat().st_mtime_ns
            except NumericV2ArchiveError:
                # Ordinary listings may skip unreadable archives; destructive operations must abort, including for corrupt JSON.
                if raise_on_io_error:
                    raise
                scan_complete = False
                continue
            except OSError:
                if raise_on_io_error:
                    raise
                scan_complete = False
                continue
            if not self._valid_public_archive_payload(payload):
                # Strict enumeration cannot establish story/character ownership of unknown payloads; abort instead of claiming complete deletion.
                if raise_on_io_error:
                    error = NumericV2ArchiveError("numeric_public_archive_invalid")
                    error.path = str(path)
                    raise error
                scan_complete = False
                continue
            if normalized_story_id and str(payload.get("story_id") or "") != normalized_story_id:
                continue
            if not self._matches_character(
                payload,
                normalized_character_id,
                normalized_legacy_name,
            ):
                continue
            ending = payload.get("ending") if isinstance(payload.get("ending"), dict) else {}
            raw_revision = payload.get("revision")
            revision = (
                raw_revision
                if isinstance(raw_revision, int) and not isinstance(raw_revision, bool)
                else 0
            )
            archives.append({
                "story_id": str(payload.get("story_id") or ""),
                "session_id": str(payload.get("session_id") or ""),
                "story_title": str(payload.get("story_title") or ""),
                "character_id": str(payload.get("character_id") or ""),
                "catgirl_name": str(payload.get("catgirl_name") or ""),
                "revision": revision,
                "episode_status": str(payload.get("episode_status") or "paused"),
                "ending_title": str(ending.get("title") or ""),
                "pinned": payload.get("pinned") is True,
                "created_at": str(payload.get("created_at") or ""),
                "updated_at": str(payload.get("updated_at") or ""),
                "path": str(path),
                "modified_ns": modified_ns,
            })
        archives.sort(
            key=lambda item: (
                str(item.get("updated_at") or ""),
                int(item.get("modified_ns") or 0),
                str(item.get("session_id") or ""),
            ),
            reverse=True,
        )
        return archives, scan_complete

    def list_public_archives(
        self,
        *,
        story_id: str = "",
        character_id: str = "",
        legacy_catgirl_name: str = "",
        raise_on_io_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Return only cold-archive summaries; listing endpoints do not expose complete performance bodies."""  # noqa: DOCSTRING_CJK

        return self._scan_public_archives(
            story_id=story_id,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            raise_on_io_error=raise_on_io_error,
        )[0]

    def quarantine_invalid_public_archives(
        self,
        quarantine_root: Path,
        *,
        skip_story_ids: frozenset[str] | set[str] = frozenset(),
    ) -> int:
        """Move unparseable public archives aside so strict scans stop failing on them.

        Only files that the normal listing already hides and the strict
        enumeration refuses are moved; nothing is deleted, and files that fail
        with an OS error are left in place because they may be valid. Archives
        that still name a story in ``skip_story_ids`` (a delete rollback that
        failed) are left for its recovery.
        """
        blocked_stories = {str(value).strip() for value in skip_story_ids if str(value).strip()}
        if not self.public_archive_root.is_dir():
            return 0
        moved = 0
        for path in sorted(self.public_archive_root.glob("*.json")):
            try:
                payload = self._read(path)
            except NumericV2ArchiveError as exc:
                if isinstance(exc.__cause__, OSError):
                    # Temporarily unreadable archives may still be valid; never move them.
                    continue
                payload = None
            if self._valid_public_archive_payload(payload) or not path.is_file():
                continue
            if (
                payload is not None
                and isinstance(payload.get("story_id"), str)
                and payload["story_id"].strip() in blocked_stories
            ):
                continue
            try:
                quarantine_root.mkdir(parents=True, exist_ok=True)
                # Move only, never delete; this directory is excluded from Session-quarantine count-based pruning.
                os.replace(path, quarantine_root / quarantined_file_name("invalid", path.name))
                moved += 1
            except OSError:
                # Left in place, the strict preflight scan still reports this file.
                logger.warning("Numeric v2 cannot quarantine public archive %s", path, exc_info=True)
                continue
        return moved

    @staticmethod
    def _payload_text(payload: Mapping[str, Any] | None, key: str) -> str:
        value = payload.get(key) if payload is not None else None
        return value.strip() if isinstance(value, str) else ""

    def _scope_session_ids(
        self,
        *,
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str,
    ) -> set[str]:
        """Collect session ids known to belong to a scope from archives, receipts and intents.

        They only widen hash matching for quarantined archives, so unreadable
        sources are skipped here; the callers' own strict scans fail closed.
        """
        scope = dict(
            story_id=story_id,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
        )
        session_ids = {
            str(archive.get("session_id") or "")
            for archive in self.list_public_archives(**scope)
        }
        for path in self.receipt_paths_for_scope(**scope):
            if not path.name.startswith("theater_end_"):
                # Set-aside confirmations keep their Session id, but that id may already belong to
                # another performance that reused it: it must not attribute quarantined files. Their
                # own readable payload still attributes what this scope owns.
                continue
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError:
                continue
            session_ids.add(self._payload_text(receipt, "session_id"))
        forget_root = self.root.parent / "forget_transactions"
        for path in sorted(forget_root.glob("*.json")) if forget_root.is_dir() else ():
            try:
                pending = self._read(path)
            except NumericV2ArchiveError:
                continue
            if pending is None or (
                story_id and self._payload_text(pending, "story_id") != story_id
            ) or (
                character_id and self._payload_text(pending, "character_id") != character_id
            ):
                continue
            session_ids.add(self._payload_text(pending, "session_id"))
        session_ids.discard("")
        return session_ids

    @classmethod
    def _character_attribution(
        cls,
        payload: Mapping[str, Any] | None,
        character_id: str,
        legacy_catgirl_name: str,
    ) -> bool | None:
        """Mirror ``_matches_character``, returning None when the owner is unknown."""
        stored_id = cls._payload_text(payload, "character_id")
        stored_name = cls._payload_text(payload, "catgirl_name")
        if character_id:
            if stored_id:
                return stored_id == character_id
            if stored_name:
                if not legacy_catgirl_name:
                    return False
                # A character renamed since this file was written still appears here under its old
                # name, and the name alone never proves the file belongs to somebody else: leave the
                # owner undecided so the Session id can attribute it.
                return True if stored_name == legacy_catgirl_name else None
            return None
        if not legacy_catgirl_name:
            return True
        if stored_name:
            return True if stored_name == legacy_catgirl_name else None
        return None

    @classmethod
    def _records_only_another_name(
        cls,
        payload: Mapping[str, Any] | None,
        character_id: str,
        legacy_catgirl_name: str,
    ) -> bool:
        """Whether a file names a different character while recording no character id at all."""

        if cls._payload_text(payload, "character_id"):
            return False
        stored_name = cls._payload_text(payload, "catgirl_name")
        return bool(stored_name) and bool(legacy_catgirl_name) and stored_name != legacy_catgirl_name

    def quarantined_public_archive_paths(
        self,
        *,
        story_id: str = "",
        character_id: str = "",
        legacy_catgirl_name: str = "",
        session_ids: Iterable[str] = (),
        include_unattributable: bool = False,
    ) -> list[Path]:
        """List quarantined public archives an explicit delete of this scope must erase.

        A quarantined file is attributable to the scope when its original
        ``sha256(session_id)`` basename or its ``session_id`` names an in-scope
        session, or when every scope dimension (story, character) it still
        records matches. A file recording a different story or character is
        never returned, even when its Session id or basename matches: Session
        ids are reused across performances. A file whose owner cannot be determined for this scope
        (unparseable, or missing the scoped fields) is returned only with
        ``include_unattributable``: the app never reads it, yet it may hold a
        private transcript, so an explicit character delete or story forget
        erases it. Transient read failures raise so the delete fails closed.
        """
        root = self.public_archive_quarantine_root
        if not root.is_dir():
            return []
        normalized_story_id = str(story_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        known_session_ids = {
            str(value or "").strip() for value in session_ids
        } | self._scope_session_ids(
            story_id=normalized_story_id,
            character_id=normalized_character_id,
            legacy_catgirl_name=normalized_legacy_name,
        )
        known_session_ids.discard("")
        known_keys = {self._session_key(value) for value in known_session_ids}
        result: list[Path] = []
        for path in sorted(root.glob("*.json")):
            if not path.is_file():
                continue
            try:
                payload = self._read(path)
            except NumericV2ArchiveError as exc:
                if isinstance(exc.__cause__, OSError):
                    # Temporary unreadability prevents confirming ownership; abort the entire destructive operation and identify the file.
                    raise
                payload = None
            key_match = _QUARANTINED_ARCHIVE_KEY_RE.search(path.name)
            if self._quarantined_in_scope(
                payload,
                name_matches_session=key_match is not None and key_match.group(1) in known_keys,
                known_session_ids=known_session_ids,
                story_id=normalized_story_id,
                character_id=normalized_character_id,
                legacy_catgirl_name=normalized_legacy_name,
                include_unattributable=include_unattributable,
            ):
                result.append(path)
        return result

    @classmethod
    def _quarantined_in_scope(
        cls,
        identity: Mapping[str, Any] | None,
        *,
        name_matches_session: bool,
        known_session_ids: set[str],
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str,
        include_unattributable: bool,
    ) -> bool:
        """Decide whether one quarantined file belongs to an explicit delete's scope.

        ``identity`` carries ``session_id``, ``story_id``, ``character_id`` and
        ``catgirl_name`` when the file was parseable enough to record them.
        """
        attributions: list[bool | None] = []
        if story_id:
            stored_story_id = cls._payload_text(identity, "story_id")
            attributions.append(
                stored_story_id == story_id if stored_story_id else None
            )
        name_only_conflict = False
        if character_id or legacy_catgirl_name:
            attribution = cls._character_attribution(identity, character_id, legacy_catgirl_name)
            attributions.append(attribution)
            name_only_conflict = attribution is None and cls._records_only_another_name(
                identity, character_id, legacy_catgirl_name,
            )
        if not attributions:
            # An empty scope attributes nothing by its fields.
            attributions.append(None)
        session_match = name_matches_session or (
            cls._payload_text(identity, "session_id") in known_session_ids
        )
        if False in attributions:
            # A file that still records another story or character is never in scope, even when its
            # Session id or stored basename matches: Session ids are reused across performances, and
            # a set-aside confirmation no longer proves who owns the id now.
            return False
        if name_only_conflict:
            # The file names a character this scope does not know but records no id to confirm it, and
            # a rename leaves exactly that behind in every file written under the old name. The
            # in-scope Session id decides; without one the file is left alone rather than handed to
            # ``include_unattributable``, which would erase another character's transcript.
            return session_match
        if True in attributions:
            return True
        if session_match:
            # The payload does not contradict the scope but records none of its dimensions: the id is
            # the only attribution left, so it decides (or the file counts as unattributable).
            return True
        return include_unattributable

    @classmethod
    def _quarantined_session_identity(cls, payload: Mapping[str, Any] | None) -> dict[str, str] | None:
        """Project a (possibly damaged) stored session onto the archive identity fields."""
        session = payload.get("session") if isinstance(payload, Mapping) else None
        if not isinstance(session, Mapping):
            return None
        binding = session.get("catgirl_binding")
        binding = binding if isinstance(binding, Mapping) else {}
        return {
            "session_id": cls._payload_text(session, "session_id"),
            "story_id": cls._payload_text(session, "story_package_id"),
            "character_id": cls._payload_text(binding, "character_id"),
            "catgirl_name": cls._payload_text(binding, "catgirl_name"),
        }

    def quarantined_session_paths(
        self,
        *,
        story_id: str = "",
        character_id: str = "",
        legacy_catgirl_name: str = "",
        session_ids: Iterable[str] = (),
        include_unattributable: bool = False,
    ) -> list[Path]:
        """List quarantined session files an explicit delete of this scope must erase.

        Startup audit moves invalid and duplicate session files, ledger and
        transcript included, into the session quarantine. They follow the same
        policy as quarantined public archives: a file is attributable when the
        ``session_id`` in its name or payload is an in-scope session, or when
        every scope dimension its payload still records matches; a file naming
        another story or character is never returned; a file whose owner
        cannot be determined is returned only with ``include_unattributable``
        (explicit character delete or story forget). Transient read failures
        raise so the delete fails closed. Nothing else removes these files.
        """
        root = self.session_quarantine_root
        if not root.is_dir():
            return []
        normalized_story_id = str(story_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        known_session_ids = {
            str(value or "").strip() for value in session_ids
        } | self._scope_session_ids(
            story_id=normalized_story_id,
            character_id=normalized_character_id,
            legacy_catgirl_name=normalized_legacy_name,
        )
        known_session_ids.discard("")
        result: list[Path] = []
        for path in sorted(root.glob("*.json")):
            if not path.is_file():
                continue
            try:
                payload = self._read(path)
            except NumericV2ArchiveError as exc:
                if isinstance(exc.__cause__, OSError):
                    # Temporary unreadability prevents confirming ownership; abort the entire destructive operation and identify the file.
                    raise
                payload = None
            name_match = _QUARANTINED_SESSION_NAME_RE.fullmatch(path.name)
            if self._quarantined_in_scope(
                self._quarantined_session_identity(payload),
                name_matches_session=(
                    name_match is not None and name_match.group(1) in known_session_ids
                ),
                known_session_ids=known_session_ids,
                story_id=normalized_story_id,
                character_id=normalized_character_id,
                legacy_catgirl_name=normalized_legacy_name,
                include_unattributable=include_unattributable,
            ):
                result.append(path)
        return result

    def load_public_archive(
        self,
        *,
        story_id: str,
        session_id: str,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> dict[str, Any]:
        """Read a public-performance body by script, Session, and current character."""  # noqa: DOCSTRING_CJK

        normalized_story_id = str(story_id or "").strip()
        normalized_session_id = str(session_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        if not normalized_story_id or not normalized_session_id:
            raise NumericV2ArchiveError("numeric_public_archive_not_found")
        payload = self._read(self._public_archive_path(normalized_session_id))
        if (
            payload is None
            or payload.get("schema") != "neko.theater.numeric.v2.public-archive"
            or str(payload.get("story_id") or "") != normalized_story_id
            or str(payload.get("session_id") or "") != normalized_session_id
            or not self._matches_character(
                payload,
                normalized_character_id,
                normalized_legacy_name,
            )
        ):
            # Return not found for both identity mismatch and missing files, avoiding disclosure of other characters' saved playthroughs.
            raise NumericV2ArchiveError("numeric_public_archive_not_found")
        return dict(payload)

    def prune_public_archives(
        self,
        *,
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> int:
        """Retain the latest five unfavorited archives; favorites do not count toward automatic eviction."""  # noqa: DOCSTRING_CJK

        archives, scan_complete = self._scan_public_archives(
            story_id=story_id,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
        )
        stale = [
            archive
            for archive in archives
            if not archive["pinned"]
        ][PUBLIC_ARCHIVES_PER_STORY_CHARACTER:]
        removed = 0
        for archive in stale:
            try:
                Path(str(archive["path"])).unlink()
                removed += 1
            except FileNotFoundError:
                pass
            except OSError:
                # One undeletable archive must not abort retention for the whole scope: report the scan
                # as incomplete so the retry marker keeps this backlog for the next pruning pass.
                logger.warning("Numeric v2 cannot delete an over-limit public archive", exc_info=True)
                scan_complete = False
        return _PruneResult(removed, scan_complete=scan_complete)

    def _mark_retention_pending(
        self,
        *,
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> None:
        path = self._retention_pending_path(
            story_id=story_id,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
        )
        with _receipt_lock(path):
            self._write(path, {
                "schema": RETENTION_PENDING_SCHEMA,
                "story_id": story_id,
                "character_id": character_id,
                "legacy_catgirl_name": legacy_catgirl_name,
            })

    def _retry_pending_retention(self) -> None:
        if not self.retention_pending_root.is_dir():
            return
        # 延迟导入：maintenance 顶层已导入本模块；恢复隔离中的故事必须跳过任何跨故事重放清理。
        from .numeric_v2_maintenance import numeric_v2_story_recovery_pending

        for path in sorted(self.retention_pending_root.glob("*.json")):
            try:
                pending = self._read(path)
            except NumericV2ArchiveError:
                continue
            if pending is None or pending.get("schema") != RETENTION_PENDING_SCHEMA:
                continue
            story_id = str(pending.get("story_id") or "").strip()
            character_id = str(pending.get("character_id") or "").strip()
            if not story_id or not character_id:
                # Name-only legacy scopes cannot be replayed safely after a rename reuses the name.
                try:
                    path.unlink()
                except OSError:
                    continue
                continue
            if numeric_v2_story_recovery_pending(self.theater_root, story_id):
                # 该故事仍处于删除回滚失败的恢复隔离中；保留待办与档案，等隔离解除后再清理。
                continue
            try:
                removed = self.prune_public_archives(
                    story_id=story_id,
                    character_id=character_id,
                    legacy_catgirl_name=str(pending.get("legacy_catgirl_name") or ""),
                )
            except (NumericV2ArchiveError, OSError):
                continue
            if not getattr(removed, "scan_complete", True):
                continue
            try:
                path.unlink()
            except OSError:
                continue

    def retention_pending_paths_for_character(
        self,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> list[Path]:
        """Retention retry markers die with their character; they carry only scope metadata."""

        if not self.retention_pending_root.is_dir():
            return []
        paths = []
        for path in sorted(self.retention_pending_root.glob("*.json")):
            try:
                pending = self._read(path)
            except NumericV2ArchiveError:
                continue
            if pending is None or pending.get("schema") != RETENTION_PENDING_SCHEMA:
                continue
            stored_id = str(pending.get("character_id") or "")
            if stored_id:
                if character_id and stored_id == character_id:
                    paths.append(path)
            elif legacy_catgirl_name and str(pending.get("legacy_catgirl_name") or "") == legacy_catgirl_name:
                paths.append(path)
        return paths

    def _prune_public_archives_with_retry(
        self,
        *,
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> _PruneResult:
        normalized_story_id = str(story_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        removed = self.prune_public_archives(
            story_id=normalized_story_id,
            character_id=normalized_character_id,
            legacy_catgirl_name=normalized_legacy_name,
        )
        if not getattr(removed, "scan_complete", True):
            if not normalized_character_id:
                # Legacy ID-less archives stay on the base best-effort retention path; persisting
                # a name-only marker could later prune another character that reuses the name.
                return removed
            try:
                self._mark_retention_pending(
                    story_id=normalized_story_id,
                    character_id=normalized_character_id,
                    legacy_catgirl_name=normalized_legacy_name,
                )
            except (NumericV2ArchiveError, OSError):
                logger.warning("Numeric v2 cannot persist retention retry marker", exc_info=True)
                raise
            return removed
        path = self._retention_pending_path(
            story_id=normalized_story_id,
            character_id=normalized_character_id,
            legacy_catgirl_name=normalized_legacy_name,
        )
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Numeric v2 cannot clear retention retry marker", exc_info=True)
        self._retry_pending_retention()
        return removed

    def set_public_archive_pinned(
        self,
        *,
        story_id: str,
        session_id: str,
        character_id: str,
        legacy_catgirl_name: str,
        pinned: bool,
    ) -> dict[str, Any]:
        """Allow only the current character to favorite its own cold archives for the specified script."""  # noqa: DOCSTRING_CJK

        path = self._public_archive_path(str(session_id or "").strip())
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        payload = self._read(path)
        if (
            payload is None
            or str(payload.get("story_id") or "") != str(story_id or "").strip()
            or not self._matches_character(
                payload,
                normalized_character_id,
                normalized_legacy_name,
            )
        ):
            raise NumericV2ArchiveError("numeric_public_archive_not_found")
        payload["pinned"] = pinned is True
        # Favoriting must not change performance time, or unfavoriting an old playthrough makes it appear newest,
        # causing retention to evict genuinely newer performances.
        self._write(path, payload)
        try:
            self._prune_public_archives_with_retry(
                story_id=str(payload.get("story_id") or ""),
                character_id=normalized_character_id,
                legacy_catgirl_name=normalized_legacy_name,
            )
        except (NumericV2ArchiveError, OSError):
            # 收藏值已经落盘并生效，清理只是这次操作的维护副作用；写不了重试标记时不得让已生效的收藏回“失败”，
            # 否则玩家会被提示重试、却看不到自己刚改的状态。后续任意清理（下一次收藏、发布、重启保留清理）会补做。
            logger.warning("Numeric v2 cannot finish retention after pinning", exc_info=True)
        return {"session_id": str(session_id), "pinned": payload["pinned"]}

    def update_character_binding(
        self,
        *,
        character_id: str,
        legacy_catgirl_name: str,
        catgirl_name: str,
    ) -> dict[str, int]:
        """On character rename, refresh identity projections in cold archives, ending receipts, and pending archives together."""  # noqa: DOCSTRING_CJK

        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        normalized_catgirl_name = str(catgirl_name or "").strip()
        if not normalized_character_id or not normalized_catgirl_name:
            raise NumericV2ArchiveError("numeric_archive_character_binding_invalid")

        updated_archives = 0
        for archive in self.list_public_archives(
            character_id=normalized_character_id,
            legacy_catgirl_name=normalized_legacy_name,
        ):
            path = Path(str(archive["path"]))
            payload = self._read(path)
            if payload is None or not self._matches_character(
                payload,
                normalized_character_id,
                normalized_legacy_name,
            ):
                continue
            payload["character_id"] = normalized_character_id
            payload["catgirl_name"] = normalized_catgirl_name
            self._write(path, payload)
            updated_archives += 1

        updated_receipts = 0
        updated_staged_archives = 0
        receipt_paths = (
            sorted([
                *self.root.glob("theater_end_*.json"),
                *self.root.glob(f"{_ORPHANED_RECEIPT_PREFIX}*.json"),
            ])
            if self.root.is_dir()
            else []
        )
        for path in receipt_paths:
            receipt = self._read(path)
            if receipt is None or not self._matches_character(
                receipt,
                normalized_character_id,
                normalized_legacy_name,
            ):
                continue
            receipt["character_id"] = normalized_character_id
            receipt["catgirl_name"] = normalized_catgirl_name
            self._write(path, receipt)
            updated_receipts += 1

            staged_path = self._staged_archive_path(
                str(receipt.get("receipt_id") or "")
            )
            staged = self._read(staged_path)
            if staged is None or not self._matches_character(
                staged,
                normalized_character_id,
                normalized_legacy_name,
            ):
                continue
            staged["character_id"] = normalized_character_id
            staged["catgirl_name"] = normalized_catgirl_name
            self._write(staged_path, staged)
            updated_staged_archives += 1

        return {
            "archives": updated_archives,
            "receipts": updated_receipts,
            "staged_archives": updated_staged_archives,
        }

    def delete_public_archives(
        self,
        *,
        story_id: str,
        character_id: str,
        legacy_catgirl_name: str = "",
    ) -> int:
        removed = 0
        for archive in self.list_public_archives(
            story_id=story_id,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            raise_on_io_error=True,
        ):
            try:
                Path(str(archive["path"])).unlink()
                removed += 1
            except FileNotFoundError:
                pass
        return removed

    def _orphaned_receipt_paths(self, *, raise_on_io_error: bool = False) -> list[Path]:
        """Set-aside save confirmations, which still belong to their story and character.

        They must never re-enter pointer recovery or staged cleanup, so they are not part of the
        active receipt scans; explicit deletion ("forget this story", deleting a character) does own
        their story id, character name and performance record, so it takes them along.
        """

        if not self.root.is_dir():
            return []
        if raise_on_io_error:
            try:
                with os.scandir(self.root) as entries:
                    names = [
                        entry.name
                        for entry in entries
                        if entry.is_file()
                        and entry.name.startswith(_ORPHANED_RECEIPT_PREFIX)
                        and entry.name.endswith(".json")
                    ]
            except OSError as exc:
                raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from exc
            return sorted(self.root / name for name in names)
        return sorted(self.root.glob(f"{_ORPHANED_RECEIPT_PREFIX}*.json"))

    def receipt_paths_for_scope(
        self,
        *,
        story_id: str = "",
        character_id: str = "",
        legacy_catgirl_name: str = "",
        raise_on_io_error: bool = False,
    ) -> list[Path]:
        """List receipts and Session pointers within scope for shared transactional backup/deletion."""  # noqa: DOCSTRING_CJK

        normalized_story_id = str(story_id or "").strip()
        normalized_character_id = str(character_id or "").strip()
        normalized_legacy_name = str(legacy_catgirl_name or "").strip()
        if not self.root.is_dir():
            return []
        paths: set[Path] = set()
        candidates = [
            *self._receipt_scan_paths(raise_on_io_error=raise_on_io_error),
            *self._orphaned_receipt_paths(raise_on_io_error=raise_on_io_error),
        ]
        for path in candidates:
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError:
                # Ordinary queries may skip unreadable receipts; destructive operations must abort, including for corrupt JSON.
                if raise_on_io_error:
                    raise
                continue
            if receipt is None:
                continue
            if normalized_story_id and str(receipt.get("story_id") or "") != normalized_story_id:
                continue
            if not self._matches_character(
                receipt,
                normalized_character_id,
                normalized_legacy_name,
            ):
                continue
            paths.add(path)
            if path.name.startswith(_ORPHANED_RECEIPT_PREFIX):
                # A set-aside confirmation no longer claims its Session id: the pointer or staged
                # copy under that id may already belong to another performance that reused it.
                continue
            staged_path = self._staged_archive_path(str(receipt.get("receipt_id") or ""))
            if staged_path.is_file():
                paths.add(staged_path)
            session_id = str(receipt.get("session_id") or "").strip()
            if session_id:
                paths.add(self._session_path(session_id))
        return sorted(paths)

    def delete_receipts(
        self,
        *,
        story_id: str = "",
        character_id: str = "",
        legacy_catgirl_name: str = "",
    ) -> int:
        if not any(
            str(value or "").strip()
            for value in (story_id, character_id, legacy_catgirl_name)
        ):
            raise NumericV2ArchiveError("numeric_receipt_delete_scope_required")
        paths = self.receipt_paths_for_scope(
            story_id=story_id,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            raise_on_io_error=True,
        )
        removed = 0
        for path in paths:
            try:
                path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
        return removed

    def delete_session_receipts(self, session_id: str, *, session: Any | None = None) -> int:
        """Delete invalidated receipts after restarting replaces the old Session.

        ``session`` keeps the leftovers of another story or performance that reused this id: they are
        not invalidated by this replacement, and their staged copy may still be the only cold copy.
        A receipt whose staged copy is still the only copy of a confirmed version is kept as well:
        the replacement publishes everything it can order before deleting, so what stays pending here
        has a version field that cannot be ordered or verified, and deleting it would silently drop
        the copy the player was already told was saved.
        """  # noqa: DOCSTRING_CJK

        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id:
            return 0
        removed = 0
        receipt_paths = self.root.glob("theater_end_*.json") if self.root.is_dir() else ()
        for path in receipt_paths:
            try:
                receipt = self._read(path)
            except NumericV2ArchiveError:
                continue
            if receipt is None or str(receipt.get("session_id") or "") != normalized_session_id:
                continue
            if session is not None and not self._same_receipt_owner(receipt, session, normalized_session_id):
                continue
            if self.has_pending_public_archive(receipt):
                # ``cleanup_receipts`` keeps this shape for the same reason: a written receipt queues
                # no retraction, so its staged copy may be the only copy of a version the player was
                # told was saved. The restart published every orderable receipt before replacing and
                # aborted on failure, so a receipt still pending here has a version field that cannot
                # be ordered or verified (review 5011672215).
                logger.warning(
                    "Numeric v2 重新开始保留版本无法排序的待发布暂存冷档: %s",
                    str(receipt.get("receipt_id") or ""),
                )
                continue
            if self._bounds_a_backfilled_archive(receipt, include_equal=False):
                # The visible archive reaches further than memory confirmed (a pre-upgrade
                # backfill). Deleting this receipt would erase the only record of the confirmed
                # boundary, and the next recovery would credit the whole archive; cleanup_receipts
                # keeps the same shape for the same reason.
                logger.warning(
                    "Numeric v2 重新开始保留确认边界的回执: %s",
                    str(receipt.get("receipt_id") or ""),
                )
                continue
            if self._holds_unverifiable_confirmation(receipt):
                # No staged copy and no visible archive: the replacement cannot publish this save
                # and nothing can rebuild it, so the receipt is the last record of what was
                # confirmed. Keep it as an orphan rather than deleting the player's only proof.
                if self._orphan_confirmation_receipt(path):
                    logger.warning(
                        "Numeric v2 重新开始保留了无法核验的保存确认: %s",
                        str(receipt.get("receipt_id") or ""),
                    )
                else:
                    # A failed move does not mean the following delete fails too: keep the file
                    # where it is so the only confirmation is never dropped.
                    logger.warning(
                        "Numeric v2 无法隔离无法核验的保存确认，保留原回执: %s",
                        str(receipt.get("receipt_id") or ""),
                    )
                continue
            # The replacement session has no successor receipt to inherit these.
            self.queue_retractions(receipt)
            try:
                path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
            staged_path = self._staged_archive_path(str((receipt or {}).get("receipt_id") or ""))
            try:
                staged_path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
        try:
            self._session_path(normalized_session_id).unlink()
            removed += 1
        except FileNotFoundError:
            pass
        return removed

    def cleanup_receipts(
        self,
        active_session_ids: set[str],
        *,
        skip_story_ids: frozenset[str] | set[str] = frozenset(),
    ) -> dict[str, int]:
        """Clean receipts with no Session pointer or superseded pointers on cold startup.

        Preserve receipts, pointers, and pending archives for skip_story_ids (failed deletion rollback awaiting manual recovery)
        unchanged, without scheduling revocations: their missing Sessions may be inside transaction backups.
        """  # noqa: DOCSTRING_CJK

        if not self.root.is_dir():
            return {"receipts_removed": 0, "pointers_removed": 0}
        normalized_active = {str(value) for value in active_session_ids if str(value)}
        blocked_stories = {str(value).strip() for value in skip_story_ids if str(value).strip()}

        def blocked(payload: Mapping[str, Any] | None) -> bool:
            return bool(
                blocked_stories
                and payload is not None
                and str(payload.get("story_id") or "").strip() in blocked_stories
            )

        # ``Path.glob`` reports an unlistable directory as empty, so reading "no receipt files" from a
        # directory that was never listed would drop live receipts from ``kept_receipt_ids`` and queue
        # their deletion a few lines later. List once, strictly, before anything is removed.
        try:
            with os.scandir(self.root) as entries:
                file_names = [entry.name for entry in entries if entry.is_file()]
        except OSError as exc:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from exc
        pointer_paths = [
            self.root / name for name in sorted(file_names) if re.fullmatch(r"session-.*\.json", name)
        ]
        receipt_paths = [
            self.root / name for name in sorted(file_names) if re.fullmatch(r"theater_end_.+\.json", name)
        ]
        staged_paths = [
            self.root / name for name in sorted(file_names) if re.fullmatch(r"staged-theater_end_.+\.json", name)
        ]

        kept_receipt_ids: set[str] = set()
        # Obligations a live receipt already inherited need no queue entry.
        carried_request_ids: set[str] = set()
        receipts_removed = 0
        pointers_removed = 0
        for pointer_path in pointer_paths:
            try:
                pointer = self._read(pointer_path)
            except NumericV2ArchiveError as exc:
                # Transient I/O failures must not mean garbage data, which would delete still-valid receipt pointers.
                if isinstance(exc.__cause__, OSError):
                    raise
                pointer = None
            receipt_id = str((pointer or {}).get("receipt_id") or "")
            receipt_unreadable = False
            try:
                receipt = self.load(receipt_id) if receipt_id else None
            except NumericV2ArchiveError as exc:
                if isinstance(exc.__cause__, OSError):
                    raise
                receipt = None
                receipt_unreadable = True
            else:
                # A receipt that exists but does not read as an object names no story either: it needs the
                # same ownership check as one that fails to parse. A genuinely missing receipt does not.
                receipt_unreadable = (
                    receipt is None and bool(receipt_id) and self._receipt_path(receipt_id).is_file()
                )
            session_id = str((receipt or {}).get("session_id") or "")
            if blocked(receipt):
                # Leave a recovery-blocked story exactly as it is.
                kept_receipt_ids.add(receipt_id)
                continue
            if receipt_unreadable and blocked_stories and _RECEIPT_ID_RE.fullmatch(receipt_id):
                # A receipt that no longer parses cannot say whose story it belongs to, and the pointer is
                # the only record of the watermark that story was confirmed through. The receipt loop
                # below keeps such a receipt beside its staged body, so keep the pointer with them:
                # removing it here would strip a blocked story of its confirmation watermark while
                # leaving the pair it belongs to untouched. A body that cannot be read proves nothing
                # either, so it keeps the pointer as well. Only a canonical receipt id can name a staged
                # file: a pointer carrying anything else keeps the plain cleanup path below, which drops
                # it as the broken record it is instead of failing startup on the path check.
                staged_path = self._staged_archive_path(receipt_id)
                if staged_path.is_file():
                    try:
                        staged = self._read(staged_path)
                    except NumericV2ArchiveError as exc:
                        if isinstance(exc.__cause__, OSError):
                            raise
                        staged = None
                    if staged is None or blocked(staged):
                        kept_receipt_ids.add(receipt_id)
                        continue
            if receipt is not None and session_id in normalized_active:
                kept_receipt_ids.add(receipt_id)
                carried_request_ids.update(
                    entry["archive_request_id"] for entry in self.pending_retractions(receipt)
                )
                continue
            if self.has_pending_public_archive(receipt or {}):
                # A written receipt whose only surviving copy of the confirmed cold archive is
                # still staged keeps both when its Session file is gone: cleanup would otherwise
                # delete the staged copy and the receipt, dropping a performance the player was
                # already told was saved (a written receipt queues no retraction).
                kept_receipt_ids.add(receipt_id)
                continue
            if (
                receipt is not None
                and receipt.get("status") == "written"
                and self._bounds_a_backfilled_archive(receipt)
            ):
                # Same evidence the receipt loop keeps: this receipt is the only record of how far
                # memory was confirmed, so the pointer and it both survive the cleanup.
                kept_receipt_ids.add(receipt_id)
                continue
            if self._holds_unverifiable_confirmation(receipt or {}):
                # The pointer still claims this Session, but neither a staged copy nor a cold
                # archive exists: the receipt is the last record of the confirmed save. Set the
                # record aside; the pointer goes with the Session it named, and keeping it would
                # only leave a dangling receipt id that the next startup drops anyway.
                if receipt is not None and self._orphan_confirmation_receipt(
                    self._receipt_path(receipt_id)
                ):
                    logger.warning(
                        "Numeric v2 启动清理保留了带指针的无法核验保存确认: %s",
                        receipt_id,
                    )
                else:
                    logger.warning(
                        "Numeric v2 无法隔离无法核验的保存确认，保留原回执: %s",
                        receipt_id,
                    )
                kept_receipt_ids.add(receipt_id)
                try:
                    pointer_path.unlink()
                    pointers_removed += 1
                except FileNotFoundError:
                    pass
                continue
            try:
                pointer_path.unlink()
                pointers_removed += 1
            except FileNotFoundError:
                pass
            if receipt is not None:
                # The session is gone; its possibly landed memory write is queued.
                self.queue_retractions(receipt)
                try:
                    self._receipt_path(receipt_id).unlink()
                    receipts_removed += 1
                except FileNotFoundError:
                    pass
        damaged_receipt_ids: set[str] = set()
        for receipt_path in receipt_paths:
            if receipt_path.stem in kept_receipt_ids:
                continue
            try:
                receipt = self._read(receipt_path)
            except NumericV2ArchiveError as exc:
                # Written compatibility receipts may be the only upgrade-backfill evidence; preserve them and abort cleanup on I/O failure.
                if isinstance(exc.__cause__, OSError):
                    raise
                # A receipt that no longer parses proves nothing about its staged copy: remember it so the
                # staged body below is set aside instead of being deleted on the strength of a broken file.
                damaged_receipt_ids.add(receipt_path.stem)
                receipt = None
            else:
                if receipt is None and receipt_path.is_file():
                    # Valid JSON that is not an object names no story either: like a receipt that fails
                    # to parse it cannot prove its staged copy may go, so the body takes the same
                    # quarantine path instead of being deleted beside the broken receipt.
                    damaged_receipt_ids.add(receipt_path.stem)
            if blocked(receipt):
                kept_receipt_ids.add(receipt_path.stem)
                continue
            receipt_session_id = str((receipt or {}).get("session_id") or "")
            if (
                receipt is not None
                and receipt.get("status") == "written"
                and self._bounds_a_backfilled_archive(receipt)
            ):
                # Deleting this receipt would erase the only record of how far memory was confirmed
                # while the visible archive reaches further (a pre-upgrade backfill); the next
                # recovery would then credit the whole archive and drop the player's unsaved turns.
                kept_receipt_ids.add(receipt_path.stem)
                continue
            if self.has_pending_public_archive(receipt or {}) or (
                receipt is not None
                and receipt.get("status") == "written"
                and receipt_session_id in normalized_active
                and not self._visible_archive_proves_the_confirmation(receipt)
            ):
                # Retain compatibility receipts whose upgrade backfill is incomplete, and written
                # receipts of a live Session whose visible copy does not reach the version they
                # confirmed: either way the receipt is the only record of the save, and the resume
                # path needs it to pick the version memory already holds.
                kept_receipt_ids.add(receipt_path.stem)
                continue
            if self._holds_unverifiable_confirmation(receipt or {}):
                # Same evidence as the restart path: a written receipt with neither a staged copy
                # nor a visible archive is the last record of the player's confirmed save, so keep
                # it out of the active scans instead of deleting it as an ownerless leftover.
                if self._orphan_confirmation_receipt(receipt_path):
                    logger.warning(
                        "Numeric v2 启动清理保留了无法核验的保存确认: %s",
                        receipt_path.stem,
                    )
                else:
                    logger.warning(
                        "Numeric v2 无法隔离无法核验的保存确认，保留原回执: %s",
                        receipt_path.stem,
                    )
                kept_receipt_ids.add(receipt_path.stem)
                continue
            if receipt_path.stem in damaged_receipt_ids and _RECEIPT_ID_RE.fullmatch(receipt_path.stem):
                # A receipt that no longer parses cannot prove its staged copy may go, and it is the only
                # record of which staged file has to be set aside: deleting it below would leave the next
                # startup unable to rediscover the damaged id, so that run would delete the body as an
                # unowned leftover. Move the body aside first; keep both when that is not possible yet.
                staged_path = self._staged_archive_path(receipt_path.stem)
                if staged_path.is_file():
                    # A receipt with nothing staged holds no body to protect: deleting it is what keeps a
                    # broken file from failing every later strict scope scan (rename, delete, forget).
                    if blocked_stories:
                        try:
                            staged = self._read(staged_path)
                        except NumericV2ArchiveError as exc:
                            if isinstance(exc.__cause__, OSError):
                                raise
                            # It may belong to a recovery-blocked story: leave the pair untouched.
                            continue
                        if staged is None or blocked(staged):
                            # A body that is not a JSON object cannot name its story: it may still belong
                            # to a recovery-blocked one, so keep the receipt and the body beside it.
                            continue
                    if not self.quarantine_unverifiable_staged_archive({"receipt_id": receipt_path.stem}):
                        logger.warning(
                            "Numeric v2 启动清理无法隔离解析失败回执的暂存正文，保留回执与暂存正文: %s",
                            receipt_path.stem,
                        )
                        continue
                    logger.warning(
                        "Numeric v2 启动清理保全了解析失败回执的暂存正文: %s",
                        receipt_path.stem,
                    )
            # Queued before the receipt (and, below, its staged copy) is removed.
            self.queue_retractions(receipt, skip_request_ids=carried_request_ids)
            try:
                receipt_path.unlink()
                receipts_removed += 1
            except FileNotFoundError:
                pass
        for staged_path in staged_paths:
            receipt_id = staged_path.stem.removeprefix("staged-")
            if receipt_id in kept_receipt_ids:
                continue
            if blocked_stories:
                try:
                    staged = self._read(staged_path)
                except NumericV2ArchiveError:
                    # Unreadable now: it may belong to a blocked story, keep it.
                    continue
                if staged is None or blocked(staged):
                    continue
            if receipt_id in damaged_receipt_ids:
                # The receipt loop above either moved this copy aside or kept it beside the receipt whose
                # quarantine failed: an unreadable receipt must never be the reason its staged body goes.
                continue
            try:
                staged_path.unlink()
            except FileNotFoundError:
                pass
        # Auditing the set-aside confirmations runs after the staged copies above: a transient read
        # failure aborts cleanup, and aborting earlier would leave staged copies of already-deleted
        # receipts on disk, where they keep claiming their Session id until the next startup.
        for orphan_path in self._orphaned_receipt_paths(raise_on_io_error=True):
            try:
                self._read(orphan_path)
            except NumericV2ArchiveError as exc:
                if isinstance(exc.__cause__, OSError):
                    # A transient read failure proves nothing about the content; abort.
                    raise
                # A set-aside confirmation that cannot be parsed can never be audited again, and no
                # other cleanup scans it: one damaged file would fail every strict scan (character
                # rename, delete, forget) forever. Quarantine keeps the bytes and lets scans recover.
                try:
                    quarantine_root = self.public_archive_quarantine_root
                    quarantine_root.mkdir(parents=True, exist_ok=True)
                    os.replace(
                        orphan_path,
                        quarantine_root / quarantined_file_name("invalid", orphan_path.name),
                    )
                except OSError:
                    logger.warning(
                        "Numeric v2 cannot quarantine an unreadable set-aside confirmation",
                        exc_info=True,
                    )
        return {
            "receipts_removed": receipts_removed,
            "pointers_removed": pointers_removed,
        }


def _visible_action(text: str) -> str:
    normalized = str(text or "").strip()
    if not normalized:
        return ""
    if (
        (normalized.startswith("（") and normalized.endswith("）"))
        or (normalized.startswith("(") and normalized.endswith(")"))
    ):
        return normalized
    return f"（{normalized}）"


def _performance_memory_parts(container: Mapping[str, Any], *, phase: str) -> tuple[list[dict[str, str]], str]:
    """Project one committed performance into a structured memory segment without text labels."""  # noqa: DOCSTRING_CJK

    parts: list[dict[str, str]] = []
    chunks: list[str] = []
    if "scene_narration" in container or "performance" in container:
        scene_narration = scene_narration_text(container)
        if scene_narration:
            parts.append({"kind": "scene_narration", "phase": phase, "text": scene_narration})
            chunks.append(scene_narration)
        for item in container.get("fixed_narrations", []):
            if item["position"] == "before":
                parts.append({"kind": "scene_narration", "phase": phase, "text": item["text"]})
                chunks.append(item["text"])
        performance = str(container.get("performance") or "").strip()
        if performance:
            for block in mixed_performance_blocks(performance):
                kind = "action" if block.get("type") == "action" else "dialogue"
                visible_text = _visible_action(block["text"]) if kind == "action" else block["text"]
                parts.append({"kind": kind, "phase": phase, "text": visible_text})
            chunks.append(performance)
        for item in container.get("fixed_narrations", []):
            if item["position"] == "after":
                parts.append({"kind": "scene_narration", "phase": phase, "text": item["text"]})
                chunks.append(item["text"])
        return parts, "\n\n".join(chunks)

    visible: list[str] = []
    for block in content_blocks(container):
        block_type = str(block.get("type") or "")
        if block_type == "dialogue":
            kind = "dialogue"
            text = str(block.get("text") or "").strip()
        elif block_type == "action":
            kind = "action"
            text = _visible_action(str(block.get("text") or "").strip())
        else:
            kind = "action" if phase in {"ordinary", "source_response"} else "scene_narration"
            raw_text = str(block.get("text") or "").strip()
            text = _visible_action(raw_text) if kind == "action" else raw_text
        if not text:
            continue
        parts.append({"kind": kind, "phase": phase, "text": text})
        visible.append(text)
    return parts, "\n".join(visible)


def _performance_memory_projection(
    performance: Mapping[str, Any],
    *,
    fallback_phase: str,
) -> tuple[list[dict[str, str]], str]:
    raw_segments = performance.get("segments")
    containers = raw_segments if isinstance(raw_segments, list) else [performance]
    all_parts: list[dict[str, str]] = []
    visible_chunks: list[str] = []
    for raw_container in containers:
        if not isinstance(raw_container, Mapping):
            continue
        phase = str(raw_container.get("phase") or fallback_phase).strip() or fallback_phase
        parts, text = _performance_memory_parts(raw_container, phase=phase)
        all_parts.extend(parts)
        if text:
            visible_chunks.append(text)
    return all_parts, "\n\n".join(visible_chunks)


def _session_reached_ending(session: Any) -> bool:
    # Natural completion has no lifecycle exit reason. This durable state still
    # identifies a completed run when an upgraded package cannot project its ending.
    return (
        getattr(session, "status", None) == "ended"
        and getattr(session, "ended_reason", None) in (None, "natural_ending")
    )


def _episode_metadata(
    *,
    title: str,
    session: Any,
    ending: Mapping[str, Any] | None,
    archive_from_revision: int,
    archive_through_revision: int,
    episode_summary: str,
) -> dict[str, Any]:
    ending_title = str((ending or {}).get("title") or "").strip()
    ending_summary = str((ending or {}).get("summary") or "").strip()
    return {
        "source": THEATER_MEMORY_SOURCE,
        "story_id": str(session.story_package_id),
        "session_id": str(session.session_id),
        "story_title": str(title),
        "episode_status": "completed" if ending_title or _session_reached_ending(session) else "paused",
        "ending_title": ending_title,
        "ending_summary": ending_summary,
        "archive_from_revision": int(archive_from_revision),
        "archive_through_revision": int(archive_through_revision),
        "memory_tier": "episode_summary",
        "message_kind": "episode_summary",
        "episode_summary": episode_summary,
        "performed_at": _episode_performed_at(
            session, archive_from_revision, archive_through_revision,
        ),
    }


def _episode_performed_at(session: Any, start: int, through: int) -> str:
    """Use the archived turn's clock, not receipt creation or archive time."""
    rows = [row for row in session.performance_history if start <= row.get("revision", 0) <= through]
    if rows:
        return str(rows[-1].get("performed_at") or "")
    return str(getattr(session, "opening_performed_at", "") or "")


def _compact_episode_summary(
    session: Any,
    *,
    max_chars: int = 360,
    archive_from_revision: int = 1,
    archive_through_revision: int | None = None,
    include_opening: bool = True,
) -> str:
    """Generate episode summaries deterministically; Theater cold archives hold the complete public body."""  # noqa: DOCSTRING_CJK

    through = session.revision if archive_through_revision is None else archive_through_revision
    forgotten = getattr(session, "forgotten_through_revision", -1)
    if not isinstance(forgotten, int) or isinstance(forgotten, bool):
        forgotten = -1
    history = [row for row in session.performance_history
               if max(archive_from_revision, forgotten + 1) <= row.get("revision", 0) <= through]
    if history:
        source = history[-1]
        fallback_phase = "ordinary"
    elif include_opening and forgotten < 0:
        source = session.opening_performance
        fallback_phase = "opening"
    else:
        return ""
    # 作者结局摘要是创作元数据，不能覆盖实际演出中可能不同的决定或结果。
    # 新记忆胶囊只摘取已提交正文，沿用原有水位和长度限制；旧摘要元数据不迁移。
    _, text = _performance_memory_projection(source, fallback_phase=fallback_phase)
    normalized = " ".join(text.split())
    if len(normalized) <= max_chars:
        return normalized
    candidate = normalized[:max_chars]
    cut = max(candidate.rfind(mark) for mark in "。！？")
    if cut >= max_chars // 2:
        return candidate[:cut + 1]
    return candidate.rstrip() + "……"


def build_numeric_v2_public_archive(
    *,
    title: str,
    session: Any,
    ending: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Project a complete public-performance cold archive without hidden state."""  # noqa: DOCSTRING_CJK

    forgotten_through_revision = getattr(session, "forgotten_through_revision", -1)
    if not isinstance(forgotten_through_revision, int) or isinstance(forgotten_through_revision, bool):
        forgotten_through_revision = -1
    if forgotten_through_revision < 0:
        opening_parts, opening_text = _performance_memory_projection(
            session.opening_performance,
            fallback_phase="opening",
        )
    else:
        # The opening is an initial fact predating revision 0; explicit forgetting must prevent revival in later cold archives.
        opening_parts, opening_text = [], ""
    turns: list[dict[str, Any]] = []
    for record in session.performance_history:
        revision = int(record.get("revision") or 0)
        if revision <= forgotten_through_revision:
            continue
        parts, performance_text = _performance_memory_projection(
            record,
            fallback_phase="ordinary",
        )
        turns.append({
            "revision": revision,
            "performed_at": str(record.get("performed_at") or ""),
            "player_input": str(record.get("input_text") or "").strip(),
            "performance": performance_text,
            "parts": parts,
        })
    return {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": str(session.story_package_id),
        "session_id": str(session.session_id),
        "story_title": str(title),
        "character_id": str(session.catgirl_binding.get("character_id") or ""),
        "catgirl_name": str(session.catgirl_binding.get("catgirl_name") or ""),
        "player_name": str(session.catgirl_binding.get("player_address") or "你"),
        "revision": int(session.revision),
        "episode_status": "completed" if ending or _session_reached_ending(session) else "paused",
        "ending": {
            "title": str((ending or {}).get("title") or "").strip(),
            "summary": str((ending or {}).get("summary") or "").strip(),
        },
        "opening": {
            "performed_at": str(getattr(session, "opening_performed_at", "") or ""),
            "performance": opening_text,
            "parts": opening_parts,
        },
        "turns": turns,
    }


def build_numeric_v2_memory_messages(
    *,
    title: str,
    session: Any,
    ending: Mapping[str, Any] | None,
    archive_from_revision: int = 1,
    archive_through_revision: int | None = None,
    include_opening: bool = True,
) -> list[dict[str, Any]]:
    """Build one theater memory capsule; complete performances remain only in Theater cold archives."""  # noqa: DOCSTRING_CJK

    through_revision = int(
        session.revision if archive_through_revision is None else archive_through_revision
    )
    from_revision = max(1, int(archive_from_revision))
    episode_summary = _compact_episode_summary(
        session, archive_from_revision=from_revision,
        archive_through_revision=through_revision, include_opening=include_opening,
    )
    if not episode_summary:
        return []
    episode = _episode_metadata(
        title=title,
        session=session,
        ending=ending,
        archive_from_revision=from_revision,
        archive_through_revision=through_revision,
        episode_summary=episode_summary,
    )
    return [{
        "role": "system",
        "content": [{"type": "text", "text": episode_summary}],
        "metadata": episode,
    }]


__all__ = [
    "NumericV2ArchiveError",
    "NumericV2ArchiveStore",
    "PUBLIC_ARCHIVES_PER_STORY_CHARACTER",
    "PUBLIC_ARCHIVE_QUARANTINE_DIRNAME",
    "THEATER_MEMORY_SOURCE",
    "build_numeric_v2_memory_messages",
    "build_numeric_v2_public_archive",
    "quarantined_file_name",
]
