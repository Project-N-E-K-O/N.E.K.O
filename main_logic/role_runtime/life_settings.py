"""Project the global creation preference onto installed studios, without polling."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from weakref import WeakKeyDictionary

from utils.conversation_settings_constants import WORK_COMPANION_KEYS

from . import install_work

_KEY = WORK_COMPANION_KEYS["hobbies"]


class _View:
    """A single revision for all desks using the same preferences file."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self._last_revision: int | None = None
        self._last_write = 0
        self._verify_notices = False
        self.enabled: bool | None = None
        self.applied = True

    @property
    def edit_revision(self) -> int | None:
        """A failed read blocks edits but does not make old notices current."""
        return self._last_revision if self.enabled is not None else None

    async def accept_notice(self, snapshot, disable_generation: int | None) -> None:
        if self._verify_notices:
            await self.refresh(notice=True, disable_generation=disable_generation)
        elif self._last_revision is None or snapshot.revision >= self._last_revision:
            self.publish(snapshot)

    def publish(self, snapshot, *, pause=False) -> bool:
        from utils.preferences import get_preferences_write_generation

        from . import life_surface

        previous = self.enabled
        # A restored file can reuse revision numbers. After a read gap or
        # rollback even a *higher* notification can belong to the old file.
        # Verify subsequent settings-page saves for this view only.
        if snapshot is None or (self._last_revision is not None and snapshot.revision < self._last_revision):
            self._verify_notices = True
        if snapshot is not None:
            self._last_revision = snapshot.revision
            self._last_write = get_preferences_write_generation()
        self.enabled = install_work.resolve_choice("hobbies", snapshot.settings) if snapshot else None
        # Stop the clocks without certifying an unreadable setting or allowing an edit.
        choice = False if pause else self.enabled
        notify_all = previous is not self.enabled or not self.applied
        self.applied = True
        for studio, view in list(_studios.items()):
            # A temporarily reloading role must stop accruing time on opt-out too.
            if view is self and studio.owner._attached():
                try:
                    # A heartbeat can read an intervening opt-out before its
                    # notification. Only the desk knows if it needs to resume.
                    reconciled = choice is not None and studio.creation_changed(choice)
                    if notify_all or reconciled:
                        life_surface.changed(studio)
                except Exception:
                    # One failing desk must not stop the others from observing a committed opt-out.
                    self.applied = False
        return self.applied

    async def refresh(self, *, notice=False, disable_generation=None):
        from utils import preferences

        try:
            if notice:
                snapshot = await preferences.aload_global_conversation_settings_snapshot(strict=True, locked=True)
                # A missing file or a first-install default cannot confirm an explicit edit.
                if type(snapshot.settings.get(_KEY)) is not bool:
                    snapshot = None
            else:
                snapshot = await preferences.aload_global_conversation_settings_snapshot(
                    strict=True, work_default=True,
                )
        except Exception:
            snapshot = None
        # After a restore even a higher revision may be stale. Only pause
        # for this process's confirmed opt-out, still current after the read.
        pause = (
            snapshot is None and disable_generation is not None and disable_generation > self._last_write
            and preferences.preferences_write_generation_current(disable_generation)
        )
        self.publish(snapshot, pause=pause)

    async def save(self, enabled: bool, current: Callable[[], bool]) -> bool:
        from utils import chat_avatar_connections, preferences

        revision = self.edit_revision
        if revision is None or install_work.locked("hobbies") or current() is not True:
            return False
        try:
            result = await preferences.asave_global_conversation_settings_versioned(
                {_KEY: enabled}, expected_revision=revision,
            )
        except Exception:
            return False
        if not result.success or result.conflict or result.snapshot.settings.get(_KEY) is not enabled:
            await self.refresh()
            return False
        applied = self.publish(result.snapshot)
        try:
            changed = await chat_avatar_connections.notify_conversation_settings_write_result(result)
        except Exception:
            return False
        return applied and self.enabled is enabled and _KEY in (changed or ())


_studios = WeakKeyDictionary()


def register(studio) -> None:
    """Subscribe even desks with no open window. Do not retain a retired role."""
    _studios[studio] = next(
        (view for other, view in _studios.items() if other.identity[0] == studio.identity[0]),
        None,
    ) or _View()


def _view(owner):
    studio = owner.component("life")
    return _studios.get(studio) if studio is not None else None


async def load(owner) -> None:
    view = _view(owner)
    if view is not None:
        async with view.lock:
            if owner.current():
                await view.refresh()


async def apply_saved(snapshot, *, disable_generation: int | None = None) -> None:
    """Apply a committed conversation-settings edit even when no studio page is open."""
    from utils.config_manager import peek_app_docs_dir

    root = peek_app_docs_dir()
    if root is None or _KEY not in snapshot.settings:
        return
    for studio, view in list(_studios.items()):
        if studio.identity[0] == root / "companion":
            async with view.lock:
                await view.accept_notice(snapshot, disable_generation if snapshot.settings.get(_KEY) is False else None)
            return


def edit_revision(owner) -> int | None:
    view = _view(owner)
    return view.edit_revision if view else None


def fields(owner) -> dict:
    view = _view(owner)
    locked = install_work.locked("hobbies")
    enabled = view.enabled if view else None
    return dict(creation_enabled=False if locked else enabled, creation_locked=locked)


def resume_creation(owner) -> None:
    """Reconcile a paused desk with the latest published choice, without a new settings read."""
    studio = owner.component("life")
    if studio is not None and studio.disabled and fields(owner)["creation_enabled"] is True:
        studio.creation_changed(True)
    elif studio is not None and not studio.disabled:
        studio.resume_rest()


async def change(owner, enabled: bool, *, current: Callable[[], bool]) -> bool:
    """Write one field at the displayed revision. Never replay a stale click."""
    view = _view(owner)
    if view is None or type(enabled) is not bool or view.enabled is enabled:
        return False

    def authorized():
        return owner.current() and current() is True

    revision = view.edit_revision
    if revision is None or not authorized():
        return False
    async with view.lock:
        if view.edit_revision != revision:
            return False
        # The worker thread may already have replaced the file when its requesting
        # page disconnects. Finish projecting that commit before releasing the lock.
        write = asyncio.create_task(view.save(enabled, authorized), name="studio-choice")
        try:
            saved = await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise
        return saved and authorized()
