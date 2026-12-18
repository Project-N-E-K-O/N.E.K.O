"""One paired page owns one revocable branch, never persistent caption history."""

from __future__ import annotations

import time
from contextlib import suppress

from .runtime import get_runtime
from .sessions import SessionError

_PAGE = frozenset({"fork", "read", "publish", "share"})
_FRAGMENT = frozenset({"publish", "share"})


def displayed_reaction(line: str) -> dict[str, str]:
    """The receipt proves what was displayed. The director's interpretation stays private."""
    return {
        "last_displayed_video_quip": line,
        "scope": "personal_reaction_only",
        "plot_evidence": "unavailable",
    }


class ViewingBranch:
    """Only a confirmed presentation may be published to the dialogue parent."""

    def __init__(self, manager):
        self.host = get_runtime(manager)
        if self.host is None:
            raise SessionError("no current viewing owner")
        self.kernel = self.host.kernel
        self.page = self.kernel.fork(self.host.root, "viewing", permissions=_PAGE, priority=45)
        self.receipt = None

    def current(self) -> bool:
        info = self.kernel.query(self.page)
        return self.host.current() and info is not None and info.status == "active"

    def close(self):
        with suppress(SessionError):
            self.kernel.destroy(self.page)

    def forget(self):
        if self.receipt is not None:
            with suppress(SessionError):
                # An empty projection replaces the words atomically. A zero-TTL
                # publish would be rejected, leaving the previous words readable.
                self.kernel.publish(self.page, {}, expected_revision=self.receipt)
            self.receipt = None

    def shown(self, line: str, ttl: float) -> bool:
        if not self.current():
            return False
        try:
            self.receipt = self.kernel.publish(
                self.page, displayed_reaction(line), ttl=ttl,
            )
            return True
        except SessionError:
            return False

    def read(self):
        if self.receipt is not None and self.current():
            return self.kernel.read(self.host.root, self.page, revision=self.receipt, max_bytes=512)
        return None

    def open_fragment(self, lines: tuple[str, ...], ttl: float):
        if not self.current():
            raise SessionError("viewing ended")
        return Fragment(self, lines, ttl)


class Fragment:
    """Private caption window replaced by one validated verdict before presentation."""

    def __init__(self, page: ViewingBranch, lines: tuple[str, ...], ttl: float):
        self.page = page
        self.kernel = page.kernel
        self.handle = self.kernel.fork(
            page.page, "caption", permissions=_FRAGMENT, priority=35, preemptible=True,
        )
        try:
            self.version = self.kernel.publish(self.handle, {"lines": list(lines)}, ttl=ttl)
        except SessionError:
            self.close()
            raise

    def close(self):
        with suppress(SessionError):
            self.kernel.destroy(self.handle)

    def read(self):
        if not self.page.current():
            return None
        return self.kernel.read(self.page.page, self.handle, revision=self.version)

    def complete(self, verdict):
        if self.read() is None:
            return None
        # No quotations or page identifiers leave the reading.
        data = {key: verdict[key] for key in ("setup", "line", "relation")}
        self._publish_verdict(data)
        return self.read()

    def _publish_verdict(self, data):
        self.version = self.kernel.publish(self.handle, data, ttl=5, expected_revision=self.version)
        self._refresh_after = time.monotonic() + 2

    def waiting_for_reveal(self):
        # Native cues can last much longer than a model request. Extend only
        # the validated verdict while the player proves continuing playback.
        if time.monotonic() >= self._refresh_after:
            data = self.read()
            if data is not None:
                with suppress(SessionError):
                    self._publish_verdict(data)
