"""Bounded, in-memory caption evidence for one explicitly selected video.

The local adapter publishes observations in player order. It supplies only
visible text, never a track or a transcript. No cue can execute an action.
Positions and gaps are in media seconds. The clock measures elapsed real
seconds. It can expire a reaction but never reveal an unplayed word.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True, eq=False)
class Playback:
    """One continuous run. Reuse the object, never reconstruct it by value."""


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Cue:
    key: str
    text: str
    start_s: float
    end_s: float | None


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Evidence:
    """Two observed lines to consider, not proof of their semantic relation."""

    setup: Cue
    result: Cue
    keyword: str | None
    until_s: float
    max_age_s: float = 2.5


def _seconds(value: float) -> bool:
    return type(value) in (float, int) and 0 <= value <= 2**42  # milliseconds fit an exact float


def _merge(text: str, last: str, visible: str) -> str:
    """Rolling captions can extend, slide, then correct the visible suffix."""
    if not last or visible.startswith(text):
        return visible
    if visible == last:
        return text
    if text.endswith(visible):
        # A shorter suffix can be a correction that removes a negation.
        return visible
    if visible.startswith(last) or visible[:2] == last[:2]:
        return text[:-len(last)] + visible
    for overlap in range(min(len(last), len(visible)), 1, -1):
        if last[-overlap:] == visible[:overlap]:
            return text + visible[overlap:]
    # No reliable overlap. Do not concatenate unrelated text.
    return visible


# Each onset belongs to an already observed line, not an inferred scene ID.
PlayedRows = tuple[tuple[str, float], ...]


def _premise_key(text: str) -> int:
    return hash(tuple(text.split()))


@dataclass(frozen=True, slots=True)
class _Presentation:
    """Fingerprint the observed exchange and its cited premise, never retain text."""

    key: int
    start_s: float
    last_s: float
    # For a callback beyond the last two lines, remember only the cited
    # row's offset from the answer, its onset and a fingerprint of its words.
    cited: tuple[int, float, int] | None = None

    @classmethod
    def exchange(cls, question: str, answer: str, start_s: float, last_s: float) -> _Presentation:
        return cls(hash((question, answer)), start_s, last_s)

    def repeats(self, old: _Presentation) -> bool:
        # A seek can rebuild native cues with new IDs and slightly shifted
        # onsets. Sampled overlays can also overlap at different play rates.
        return self.key == old.key and (
            abs(self.start_s - old.start_s) <= 0.25
            or (self.start_s <= old.last_s and old.start_s <= self.last_s)
        )


class MediaSession:
    """Single writer. The host must recheck before playback and stop on invalidation."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._owner: Playback | None = None
        self._history: deque[Cue] = deque(maxlen=8)
        self._shown: deque[_Presentation] = deque(maxlen=256)
        self._speaking = False
        self._reset()

    def _reset(self) -> None:
        self._history.clear()
        self._recent_keys: deque[str] = deque(maxlen=self._history.maxlen)
        self._continuation: Cue | None = None
        self._visible = ""
        # The current row's interval can be completed after display. Only
        # cue ordering and revisions use it, never playback or reveal timing.
        self._interval_end_s: float | None = None
        self._blocked = False
        self._gap: float | None = None
        self._ended: float | None = None
        self._last_visible_s: float | None = None
        self._revealed: float | None = None
        self._candidate: Evidence | None = None
        self._claimed = False
        self._voice_s: float | None = None

    def share(self, *, captions: bool = False, position_s: float = 0, rate: float = 1) -> Playback:
        """A new video starts an independent timeline, even at the same position."""
        self._shown.clear()
        self._captions = captions is True
        return self._bind(position_s, rate, paused=False)

    def _bind(self, position_s: float, rate: float, *, paused: bool) -> Playback:
        self._owner = None
        self._reset()
        if not _seconds(position_s) or not _seconds(rate) or not 0 < rate <= 16:
            raise ValueError("invalid playback clock")
        self._position = position_s
        self._rate = rate
        self._sampled = self._clock()
        self._rate_since = self._sampled
        self._accrued_s = 0.0
        self._paused = paused
        self._owner = Playback()
        return self._owner

    def revoke(self, owner: Playback) -> bool:
        if owner is None or owner is not self._owner:
            return False
        self._owner = None
        self._captions = False
        self._reset()
        self._shown.clear()
        return True

    def clear(self) -> None:
        """The role switched players or ended the current viewing."""
        if self._owner is not None:
            self.revoke(self._owner)

    def interrupt(self) -> None:
        """The role accepted a user turn during the current beat."""
        self._withdraw()

    def pause(self, owner: Playback) -> Playback | None:
        """Also used while buffering or showing ads. Resume via seek at the landing."""
        if owner is not None and owner is self._owner:
            return self._bind(self._position, self._rate, paused=True)
        return None

    def seek(self, owner: Playback, position_s: float) -> Playback | None:
        """Retire old observations, retain only receipt deduplication for this video."""
        if owner is not None and owner is self._owner:
            return self._bind(position_s, self._rate, paused=False)
        return None

    def _live(self, owner: Playback) -> bool:
        return owner is not None and owner is self._owner and not self._paused

    def _withdraw(self) -> None:
        self._candidate = None
        self._blocked = True
        self._gap = None

    def user_speech(self, active: bool) -> None:
        """Local VAD belongs to the role and survives a switch to a new player."""
        self._speaking = active is not False
        if self._speaking:
            self._withdraw()

    def dialogue(self, owner: Playback) -> None:
        """A new utterance supersedes the last opportunity. For cuts use seek."""
        if self._live(owner):
            self._withdraw()

    def _elapsed_media(self, now: float) -> float:
        """Account for each speed since the last observed advance, never reveal text."""
        return self._accrued_s + (now - self._rate_since) * self._rate

    def _remaining(self, until_s: float, now: float) -> float:
        if now - self._sampled > 1.0:
            return 0.0
        return (until_s - self._position - self._elapsed_media(now)) / self._rate

    def progress(
        self, owner: Playback, position_s: float, *, rate: float | None = None,
        gap_until_s: float | None = None,
    ) -> bool:
        """Supply currentTime and optional trusted quiet-until time, never future text."""
        if not self._live(owner):
            return False
        rate = self._rate if rate is None else rate
        if (
            not _seconds(position_s) or not _seconds(rate) or not 0 < rate <= 16
            or (gap_until_s is not None and not _seconds(gap_until_s))
            or position_s < self._position
        ):
            self._reset()
            self._paused = True
            return False
        now = self._clock()
        elapsed = self._elapsed_media(now)
        # No catch-up after a stalled clock or an unannounced jump. A repeated
        # sample at the same position must not extend the playback lease.
        if now - self._sampled > 1.0 or position_s - self._position > elapsed + 0.5:
            self._reset()
            self._paused = True
            return False
        if position_s > self._position:
            self._sampled = now
            elapsed = 0.0
        self._rate_since, self._accrued_s = now, elapsed
        self._position, self._rate, self._gap = position_s, rate, gap_until_s
        if self._history and self._ended is None:
            end = self._history[-1].end_s
            if end is not None and position_s >= end:
                self._ended = now
        return True

    def cue(
        self, owner: Playback, key: str, text: str, *, start_s: float,
        end_s: float | None = None, rolling: bool = False,
    ) -> Cue | None:
        """One displayed cue. An edit replaces its version and invalidates old work."""
        if not self._live(owner) or not self._captions or not _seconds(start_s):
            return None
        if start_s > self._position or (end_s is not None and not _seconds(end_s)):
            return None
        current = self._history[-1] if self._history else None
        same_key = current is not None and current.key == key
        # A folded continuation still counts as seen, even if no longer a row.
        seen = key in self._recent_keys or any(c.key == key for c in self._history)
        if end_s is not None and end_s <= self._position:
            if same_key and current.start_s == start_s:
                if text != self._visible or self._interval_end_s not in (None, end_s):
                    self._reset()
                elif start_s < end_s:
                    self._interval_end_s = end_s
            elif current is not None and not seen and current.start_s < start_s < end_s:
                # Missing a new line breaks adjacency.
                self._reset()
            return None
        if (
            type(key) is not str or not 0 < len(key) <= 128
            or type(text) is not str or not 0 < len(text) <= 512 or not text.strip()
        ):
            # A currently visible but unusable line still supersedes the last one.
            self._reset()
            return None
        if same_key:
            if current.start_s != start_s or self._ended is not None:
                # A still-visible correction can extend a cue that previously
                # appeared complete. Old evidence can no longer support a line.
                self._reset()
                return None
            merged = _merge(current.text, self._visible, text) if rolling else text
            if len(merged) > 512:
                # Trimming a prefix can change the meaning of the evidence.
                self._reset()
                return None
            self._visible = text
            if merged == current.text and end_s == current.end_s:
                return current
            self._history.pop()
            text = merged
        else:
            if current and (
                seen or start_s < current.start_s
                or (self._interval_end_s is not None and start_s < self._interval_end_s)
            ):
                # A reopened or overlapping line cannot be silently skipped:
                # the next line must not be paired across it.
                self._reset()
                return None
            # Continue to reject reopened keys even after folding their text.
            self._recent_keys.append(key)
            # Only fold a silent, unedited copy once its successor is visible.
            # Keep the original key and onset for evidence expiry. The last
            # observed end, not the first fragment's, bounds the next gap.
            if current is not None and current is self._continuation:
                self._history.pop()
                first = self._history[-1]
                self._history[-1] = Cue(first.key, first.text, first.start_s, current.end_s)
            self._visible = text
            self._blocked = self._speaking
        self._continuation = None
        self._gap = self._candidate = self._revealed = self._ended = self._last_visible_s = None
        self._claimed = False
        self._voice_s = None
        self._interval_end_s = end_s
        cue = Cue(key, text, start_s, end_s)
        self._history.append(cue)
        return cue

    def mark_continuation(self, owner: Playback, result: Cue) -> None:
        """A silent repeat can be omitted once its successor is visible."""
        if (self._live(owner) and len(self._history) >= 2 and self._history[-1] is result
                and result.end_s is not None and self._history[-2].end_s == result.start_s
                and self._history[-2].text == result.text):
            self._continuation = result

    def read(self, owner: Playback) -> tuple[Cue, ...]:
        return tuple(self._history) if self._live(owner) else ()

    def end(
        self, owner: Playback, result: Cue, *, disappeared_at: float | None = None,
        last_visible_s: float | None = None,
    ) -> bool:
        """Visible caption disappeared. Never advance a known end by observation."""
        if not self._live(owner) or not self._history or self._history[-1] is not result:
            return False
        if result.end_s is not None and self._position < result.end_s:
            return False
        now = self._clock()
        if disappeared_at is not None and (
            result.end_s is not None or not _seconds(disappeared_at) or disappeared_at > now
        ):
            return False
        if last_visible_s is not None and (
            result.end_s is not None or not _seconds(last_visible_s)
            or not result.start_s <= last_visible_s <= self._position
        ):
            return False
        if self._ended is None:
            self._ended = now if disappeared_at is None else disappeared_at
            self._last_visible_s = last_visible_s
        return True

    def _presentation(self, result: Cue) -> _Presentation:
        # Native cues use their onset. Only rendered rows have a sampled span.
        last = self._last_visible_s if self._last_visible_s is not None else result.start_s
        return _Presentation.exchange(self._history[-2].text, result.text, result.start_s, last)

    def _displayed(self, item: _Presentation, rows: PlayedRows | None = None) -> bool:
        for old in self._shown:
            if not item.repeats(old):
                continue
            if old.cited is not None:
                # A shorter replay or an unrelated edit cannot reopen a beat.
                # Only a changed version of the same observed premise can.
                if rows is None:
                    rows = tuple((cue.text, cue.start_s) for cue in self._history)
                offset, onset, fingerprint = old.cited
                if len(rows) >= offset:
                    text, start = rows[-offset]
                    if abs(start - onset) <= 0.25 and _premise_key(text) != fingerprint:
                        continue
            return True
        return False

    def may_preview(
        self, owner: Playback, start_s: float, question: str, answer: str, *, exchange: PlayedRows = (),
    ) -> bool:
        """A visible overlay pair can be read, never claimed, before its gap."""
        return (
            self._live(owner) and self._captions and not self._speaking
            and self._candidate is None and 0 <= start_s <= self._position
            and self._clock() - self._sampled <= 1.0
            and not self._displayed(_Presentation.exchange(question, answer, start_s, self._position), exchange)
        )

    def window(
        self, owner: Playback, result: Cue, *, until_s: float, max_age_s: float = 2.5, reserve_s: float = 0,
    ) -> tuple[Cue, ...]:
        """Check before spending on a reading. Do not reserve the opportunity."""
        now = self._clock()
        if (
            not self._live(owner) or self._blocked or self._speaking
            or self._candidate is not None or len(self._history) < 2
            or result is not self._history[-1]
            or not _seconds(until_s) or until_s <= self._position
            or not _seconds(max_age_s) or max_age_s <= 0
            or not _seconds(reserve_s) or self._remaining(until_s, now) <= reserve_s
            or (self._ended is not None and now - self._ended + reserve_s >= max_age_s)
            or self._displayed(self._presentation(result))
        ):
            return ()
        lines = tuple(c for c in self._history if result.start_s - c.start_s <= 90)
        return lines if len(lines) >= 2 else ()

    def prepare(
        self, owner: Playback, setup: Cue, result: Cue, *, until_s: float,
        keyword: str | None = None, max_age_s: float = 2.5,
    ) -> Evidence | None:
        """Pin actual cue versions. Only one interpretation may own a beat."""
        lines = self.window(owner, result, until_s=until_s, max_age_s=max_age_s)
        if setup not in lines[:-1] or (keyword is not None and (
            type(keyword) is not str or not keyword.strip() or keyword not in result.text
        )):
            return None
        self._candidate = Evidence(setup, result, keyword, until_s, max_age_s)
        return self._candidate

    def heard(self, owner: Playback, candidate: Evidence, word: str) -> bool:
        """The player has aligned the actual end of this word, now."""
        if (
            not self._live(owner) or candidate is None or candidate is not self._candidate
            or not candidate.keyword or candidate.keyword != word
            or candidate.result.text.count(word) != 1
        ):
            return False
        if self._revealed is None and self._ended is None:
            self._revealed = self._clock()
        return True

    def pending(self, owner: Playback, candidate: Evidence) -> bool:
        """An unrevealed line may still be pending after a negative ready check."""
        return self._live(owner) and candidate is not None and candidate is self._candidate

    def retime_native(self, owner: Playback, candidate: Evidence, until_s: float) -> Evidence:
        """An unrevealed native cue can change speed without gaining real time."""
        if (self.pending(owner, candidate) and not self._claimed
                and self._revealed is None and self._ended is None
                and candidate.result.end_s is not None
                and until_s == candidate.result.end_s + candidate.max_age_s * self._rate):
            if self._remaining(candidate.until_s, self._clock()) <= 0:
                self._withdraw()
                return candidate
            self._candidate = replace(candidate, until_s=until_s)
            return self._candidate
        return candidate

    def ready(self, owner: Playback, candidate: Evidence, *, voice_s: float | None = None) -> bool:
        """No voice duration means a silent reaction. A missing gap never proves silence."""
        if not self.pending(owner, candidate):
            return False
        now = self._clock()
        remaining = self._remaining(candidate.until_s, now)
        revealed = self._revealed if self._revealed is not None else self._ended
        if (
            self._speaking or remaining <= 0
            or (revealed is not None and now - revealed >= candidate.max_age_s)
        ):
            self._withdraw()
            return False
        if revealed is None:
            return False
        if voice_s is None:
            voice_s = self._voice_s
        if voice_s is None:
            return True
        if self._gap is None or not _seconds(voice_s) or voice_s <= 0:
            return False
        available = min(
            remaining, self._remaining(self._gap, now),
            candidate.max_age_s - (now - revealed),
        )
        return voice_s + 0.1 <= available

    def claim(self, owner: Playback, candidate: Evidence, *, voice_s: float | None = None) -> bool:
        """Recheck after preparation using actual audio length. Never claim twice."""
        if self._claimed or not self.ready(owner, candidate, voice_s=voice_s):
            return False
        self._claimed = True
        self._voice_s = voice_s
        return True

    def receipt(self, owner: Playback, candidate: Evidence) -> bool:
        """Record the host's actual presentation-start acknowledgement exactly once."""
        if not self._claimed or not self.ready(owner, candidate):
            return False
        item = self._presentation(candidate.result)
        if candidate.setup is not self._history[-2]:
            offset = len(self._history) - self._history.index(candidate.setup)
            item = replace(item, cited=(offset, candidate.setup.start_s, _premise_key(candidate.setup.text)))
        self._shown.append(item)
        self._withdraw()
        return True
