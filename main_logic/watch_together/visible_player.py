"""One selected player's visible captions. Transport and presentation belong to the host.

The host binds one observer to one instance and closes it on grant loss or
disconnect. Never expose this object as an endpoint accepting page messages.
No silence is inferred from a lack of captions, so only text can be claimed.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from main_logic.media_session import Cue, MediaSession, Playback

from .caption_activity import CaptionActivity, Reaction, ReadingBudget

_AFTER_REVEAL_S = 1.25
_MIN_READING_MS = 320


def reading_ms(line: str) -> int:
    """Experimental minimum visible time, not a claim the viewer read it."""
    # Match player.js for Unicode code points, even outside the BMP.
    return min(1800, max(_MIN_READING_MS, 40 * len(line)))


class VisiblePlayer:
    """Consume ordered, synchronous observations without waiting for a reader."""

    def __init__(
        self, manager, *, current: Callable[[], bool],
        budget: ReadingBudget, cfg: dict, persona: str, character: str, language: str,
        clock: Callable[[], float] = time.monotonic, branch,
    ):
        self._manager = manager
        self._session = manager.session

        self._current = current
        self._params = dict(branch=branch, budget=budget, cfg=cfg, persona=persona, character=character, language=language)
        self._media = MediaSession(clock=clock)
        self._clock = clock
        self._owner: Playback | None = None
        self._reader: CaptionActivity | None = None
        self._seq = 0
        self._edit_position: float | None = None
        self._native_rate: float | None = None
        self._closed = False

    def _allowed(self):
        return (
            not self._closed and self._session is not None and self._manager.session is self._session
            and self._current()
        )

    def interrupt(self) -> None:
        """The controller can interrupt even if no further frame arrives."""
        if self._reader is not None:
            self._reader.interrupt()
    def still_welcome(self) -> bool:
        return self._reader is not None and self._reader._current()

    def _permit_review(self) -> bool:
        # Even a grant loss seen only at asynchronous dispatch retires history.
        if self._allowed():
            return True
        self.close()
        return False

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True
        self._edit_position = None
        if self._reader is not None:
            self._reader.close()
            self._reader = None
        if self._owner is not None:
            self._media.revoke(self._owner)
            self._owner = None

    def _pause(self) -> None:
        self._edit_position = None
        if self._reader is not None:
            # Rotate the playback first: closing the reader then cancels its
            # task without erasing this video's actual presentation receipts.
            self._owner = self._media.pause(self._owner)
            self._reader.close()
            self._reader = None

    def observe(self, frame: dict) -> None:
        """An incomplete stream cannot prove which words or transitions were missed."""
        # Only the host retains a confirmed quip when the viewer pauses.
        # Authorisation for a pending line ends on *every* kind of pause.
        if type(frame) is dict and frame.get("kind") == "pause" and frame.get("hold") is True:
            frame = frame.copy()
            del frame["hold"]
        if (
            type(frame) is not dict or frame.keys() != {"kind", "seq", "position", "rate", "cue"}
            or type(frame["seq"]) is not int or frame["seq"] != self._seq + 1
            or frame["kind"] not in ("resume", "pause", "frame") or not self._allowed()
        ):
            self.close()
            return
        self._seq += 1
        if frame["kind"] == "pause":
            self._pause()
            return
        pos, rate, cue = frame["position"], frame["rate"], frame["cue"]
        if frame["kind"] == "resume":
            self._pause()
            try:
                if self._owner is None:
                    self._owner = self._media.share(captions=True, position_s=pos, rate=rate)
                else:
                    self._owner = self._media.seek(self._owner, pos)
            except ValueError:
                self.close()
                return
            self._reader = CaptionActivity(
                self._manager, self._media, self._owner, authorised=self._permit_review,
                max_age_s=_AFTER_REVEAL_S, reserve_s=_MIN_READING_MS / 1000, **self._params,
            )
        if self._reader is None or not self._media.progress(self._owner, pos, rate=rate):
            self.close()
            return
        self._reader.observe_input()
        previous = self._media.read(self._owner)
        if cue is None:
            self._reader.recheck_native(None, pos)
            if previous and not self._media.end(self._owner, previous[-1]):
                # The line vanished before its declared end. It may have been
                # withdrawn or replaced. It cannot authorize a later reaction.
                self.close()
            elif previous and self._native_rate is not None and self._native_rate != rate:
                # Changing speed in a native gap clears every extension
                # ticket, including lines awaiting a display receipt.
                self._native_rate = None
                self._edit_position = None
                self._reader.withdraw()
            elif previous:
                self._confirm_edit(previous[-1], pos, rate)
            return
        if type(cue) is not dict or cue.keys() != {"key", "text", "start", "end"} or cue["end"] is None:
            self.close()
            return
        replacement_at = None
        if previous and previous[-1].key != cue["key"]:
            # The new visible cue ends the previous gap, even when its
            # reader is blocked in the transport. Withdraw before cue()
            # opens the new opportunity. Only _finished releases the slot.
            if self._reader.supersede_native() and previous[-1].text != cue["text"]:
                replacement_at = pos
        self._native_rate = rate
        shown = self._media.cue(
            self._owner, cue["key"], cue["text"], start_s=cue["start"], end_s=cue["end"],
        )
        if shown is None:
            self.close()
            return
        if previous:
            if previous[-1].key == shown.key:
                earlier = previous[-1]
                if shown is earlier:
                    self._reader.recheck_native(shown, pos, shown.end_s + _AFTER_REVEAL_S * rate)
                    self._confirm_edit(shown, pos, rate)
                elif not self._reader.editable(shown):
                    # A version change retires even an already prepared
                    # verdict. Never spend again on that same native cue.
                    self._edit_position = None
                    self._reader.withdraw()
                elif shown.text != earlier.text or self._edit_position is not None:
                    self._edit_position = pos
                return
            if shown.start_s < previous[-1].end_s:
                # A replacement object can represent the very same words
                # being corrected. Never treat the old words as a setup.
                self.close()
                return
        self._edit_position = None
        self._reader.offer(
            shown, until_s=shown.end_s + _AFTER_REVEAL_S * rate,
            previous=previous[-1] if previous else None, replacement_at=replacement_at,
        )

    def _confirm_edit(self, shown: Cue, pos: float, rate: float) -> None:
        # One advancing observation of the same version (or its actual end)
        # coalesces rolling corrections. Keep the original reveal deadline.
        if self._edit_position is None or pos <= self._edit_position:
            return
        self._edit_position = None
        if self._reader.editable(shown):
            self._reader.offer(shown, until_s=shown.end_s + _AFTER_REVEAL_S * rate)
        else:
            self._reader.withdraw()

    @property
    def prepared(self) -> bool:
        return self._reader is not None and self._reader.prepared

    def read(self) -> Reaction | None:
        """Peek only after the current subtitle has played through."""
        if not self._allowed():
            self.close()
        return self._reader.read() if self._reader else None

    def claim(self, item: Reaction) -> bool:
        return item is not None and item is self.read() and self._reader.claim(item)

    def discard(self, item: Reaction, *, expired=False) -> None:
        if self._reader:
            self._reader.discard(item, expired=expired)

    def receipt(self, item: Reaction) -> bool:
        """Called once the host actually presented the claimed text."""
        return item is not None and item is self.read() and self._reader.receipt(item)
