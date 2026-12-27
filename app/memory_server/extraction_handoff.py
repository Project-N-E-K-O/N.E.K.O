"""Pin an extraction to the writer, grant and character whose messages it read."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from memory import received_messages
from memory.long_term_sync import (
    DesktopLongTermAdapter, LongTermMemoryRecoveryRequired, _view_generation, require_consistent_views,
)
from memory.recent import _await_recent_mutation_to_completion
from utils.cloudsave_runtime import MaintenanceModeError, cloudsave_writable_transaction

from . import long_term_sync, review, runtime


class ExtractionDeferred(RuntimeError):
    """Keep the input for a later poll without charging a failed model attempt."""


class ExtractionOwnerChanged(ExtractionDeferred):
    """The character these messages belong to is gone or replaced: there is nothing to read again."""


class ExtractionStorageDeferred(ExtractionDeferred):
    """Repeated storage failures should back off without abandoning the batch."""


@dataclass(frozen=True)
class _Grant:
    adapter: DesktopLongTermAdapter
    binding: dict
    epoch: tuple

    @property
    def domain(self):
        return self.adapter.capture_domain(self.binding, self.epoch)

    def mark(self):
        self.adapter.mark_capture_owed(self.binding, self.epoch)


@contextmanager
def current_grant(name, *, blocking=True):
    """Worker only. Never leak a memory file error through the chat writer's fault gate."""
    from services.chat_sync.writer import WriterQuarantined

    writer = long_term_sync._authority()
    try:
        if writer is None:
            yield None
            return
        with writer.locked(blocking=blocking):
            try:
                uid = long_term_sync._uid(name)
                binding = long_term_sync._binding(uid) if uid else None
                if binding is None:
                    yield None
                    return
                yield _Grant(DesktopLongTermAdapter(runtime._config_manager), binding, writer.epoch())
            except (OSError, sqlite3.Error, MaintenanceModeError) as exc:
                raise ExtractionStorageDeferred('extraction_storage_unavailable') from exc
    except LongTermMemoryRecoveryRequired as exc:
        raise ExtractionDeferred('extraction_view_recovery_pending') from exc
    except (OSError, sqlite3.Error, MaintenanceModeError) as exc:
        # Also without a writer, where no fault gate has to be kept out of it.
        raise ExtractionStorageDeferred('extraction_storage_unavailable') from exc
    except WriterQuarantined as exc:
        # Lasts until the user confirms the recovery, like a blocked deletion.
        raise ExtractionDeferred('extraction_writer_quarantined') from exc


@dataclass(frozen=True)
class ExtractionHandoff:
    """One model window. No lock, credentials or message text survive in this token."""

    name: str
    store: object
    identity: tuple
    uid: str | None
    domain: str | None
    generation: str | None

    def _check_owner(self):
        from .routes import published_character_identity
        if (not review.is_character_periodic_write_admitted(self.name)
                or published_character_identity(self.name) != self.identity):
            raise ExtractionOwnerChanged('extraction_owner_changed')
        if self.store is not runtime.fact_store:
            # Any character's creation, rename or deletion rebuilds the stores. This one is still there.
            raise ExtractionDeferred('extraction_store_reloaded')

    def _check_views(self, grant):
        self._check_owner()
        if self.domain != (grant.domain if grant else None):
            raise ExtractionDeferred('extraction_grant_changed')
        if grant is None and self.uid is not None and long_term_sync._uid(self.name) != self.uid:
            raise ExtractionOwnerChanged('extraction_owner_changed')
        directory = Path(runtime._config_manager.memory_dir) / self.name
        require_consistent_views(directory)
        if ((grant and grant.adapter.incoming_path(self.uid).is_file())
                or _view_generation(directory) != self.generation):
            raise ExtractionDeferred('extraction_view_changed')

    def _check_before_commit(self):
        with current_grant(self.name) as grant:
            self._check_views(grant)

    async def check_current(self):
        """Check the original window again after a read or long-running model call."""
        await asyncio.to_thread(self._check_before_commit)

    async def check_arrivals(self, paths, checked):
        """A replaced queue or stale server check cannot feed the model."""
        def check():
            with current_grant(self.name) as grant:
                self._check_views(grant)
                if (grant.adapter.checked_at(self.uid) or 0) < checked or not all(path.is_file() for path in paths):
                    raise ExtractionDeferred('extraction_batch_changed')

        await asyncio.to_thread(check)

    @asynccontextmanager
    async def committing(self, store, name):
        """Inside the fact lock. No settle/reload lock or model call in this section."""
        if store is not self.store or name != self.name:
            raise ExtractionOwnerChanged('extraction_owner_changed')
        with runtime.lifecycle_gate.periodic_write(name) as admitted:
            if not admitted:
                raise ExtractionOwnerChanged('extraction_retired')
            await self.check_current()
            yield

    @contextmanager
    def writing(self, target, *, judgment=False):
        """Serialize each file commit with grant changes, downloads and cloud replacement."""
        with current_grant(self.name, blocking=not judgment) as grant:
            with cloudsave_writable_transaction(self.store._config_manager, operation='save', target=target):
                self._check_views(grant)
                if judgment and grant is not None:
                    published = long_term_sync._published_organizer(self.name)
                    if (not published or published[0] != self.uid or not published[2]
                            or published[2]['deviceId'] != published[1]):
                        raise ExtractionDeferred('extraction_organizer_changed')

                def before_write():
                    if grant is not None:
                        grant.mark()
                    self._check_owner()

                yield before_write

    async def commit_file(self, target, operation, *args, **kwargs):
        """Fence the physical write. Pin resolution and other model work run outside it."""
        def write():
            with self.writing(target):
                return operation(*args, **kwargs)

        with runtime.lifecycle_gate.periodic_write(self.name) as admitted:
            if not admitted:
                raise ExtractionOwnerChanged('extraction_retired')
            return await _await_recent_mutation_to_completion(write)

    async def commit_judgment(self, operation=None, *args, **kwargs):
        """Stage the batch, then fence each fact flag and vote journal write.

        The first call precedes dispatch. A later call may run after waiting
        for the target's lock, so it must re-check the same grant and view.
        Never wait for a busy chat writer under the settlement lock.
        """
        def write():
            with self.writing(f'memory/{self.name}', judgment=True) as before_write:
                before_write()
                if operation is not None:
                    return operation(*args, **kwargs)

        with runtime.lifecycle_gate.periodic_write(self.name) as admitted:
            if not admitted:
                raise ExtractionOwnerChanged('extraction_retired')
            return await _await_recent_mutation_to_completion(write)

    def _request_capture(self):
        with current_grant(self.name) as grant:
            self._check_views(grant)
            grant.mark()

    async def schedule(self):
        """Also cover local-only messages and judgments without new progress IDs."""
        if self.domain is None:
            return
        with runtime.lifecycle_gate.periodic_write(self.name) as admitted:
            if not admitted:
                raise ExtractionOwnerChanged('extraction_retired')
            await _await_recent_mutation_to_completion(self._request_capture)
        long_term_sync._spawn_extraction_capture(self.name, self.uid)

    def _finish_received(self, paths, read_ids, extracted):
        with current_grant(self.name) as grant:
            with cloudsave_writable_transaction(self.store._config_manager, operation='save', target=paths[0]):
                self._check_views(grant)
                adapter = grant.adapter
                if extracted:
                    # Empty results still carry progress. A held candidate may have no
                    # progress yet but the other facts from its batch still need capture.
                    grant.mark()
                elif read_ids and not adapter.capture_owed(grant.binding, grant.epoch):
                    # An older client may have advanced progress and then stopped before
                    # registering the capture. A replaced (sent) operation cannot cover it.
                    local = adapter.read_local(grant.binding, grant.epoch)
                    if local is None and adapter.local_path(grant.binding).exists():
                        raise ExtractionDeferred('extraction_receipt_changed')
                    latest = (local or {}).get('pending') or (local or {}).get('base')
                    document = (latest or {}).get('document') or {}
                    if read_ids.difference((document.get('progress') or {}).get('a', ())):
                        grant.mark()
                self._check_owner()
                received_messages.discard(paths)

    async def finish_received(self, paths, read_ids, extracted):
        async with self.store._get_persist_alock(self.name), self.committing(self.store, self.name):
            await _await_recent_mutation_to_completion(self._finish_received, paths, read_ids, extracted)
        if extracted:
            long_term_sync._spawn_extraction_capture(self.name, self.uid)


async def begin_extraction(store, name, *, required_uid=None):
    """Resolve once before model work. Standalone characters retain the local write path."""
    from .routes import published_character_identity

    if required_uid is None and not getattr(runtime._config_manager, 'memory_dir', None):
        return None
    identity = published_character_identity(name)

    def resolve():
        with current_grant(name) as grant:
            if grant is None and required_uid is not None:
                raise ExtractionDeferred('extraction_not_bound')
            # Local characters have no marker, but stale SQL/model results must
            # still fail on a reload, deletion or same-name replacement.
            uid = grant.binding['character_uid'] if grant else long_term_sync._uid(name)
            if required_uid is not None and required_uid != uid:
                raise ExtractionOwnerChanged('extraction_owner_changed')
            directory = Path(runtime._config_manager.memory_dir) / name
            token = ExtractionHandoff(name, store, identity, uid, grant.domain if grant else None, _view_generation(directory))
            token._check_views(grant)
            return token

    return await asyncio.to_thread(resolve)
