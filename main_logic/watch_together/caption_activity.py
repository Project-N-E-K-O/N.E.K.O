"""One invited video, one background reader. No implicit sharing or voice turns.

The trusted player adapter grants caption access to MediaSession separately
from analysis by a provider. It reports player events in order and must call
close() on withdrawal, loss of control or a source change. No subtitle data
is accepted as configuration, player timing or tool input.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Literal

from main_logic.media_session import Cue, Evidence, MediaSession, Playback, PlayedRows
from main_logic.role_runtime import resources
from main_logic.role_runtime.sessions import cancel_on_change

from .caption_text import (
    NEARBY_SECONDS, callback_index, citation_width, paired_reveal, sentence_end, separate_rows, suspended_answer,
)

_PIVOT = re.compile(
    r"其实|然而|可是|结果|原来|居然|才怪|根本|明明|并不|并没|才不|不对|哪有|反而|"
    r"其實|結果|原來|並不|並沒|不對|也沒想到|だけど|まさか|ところが|"
    r"\b(?:but|actually|instead|except|never|turns out|sin embargo|en cambio|en realidad|"
    r"porém|no entanto|na verdade|однако|на самом деле|зато|оказалось|그런데|하지만|오히려|사실은)\b",
    re.IGNORECASE,
)
_TERMS = re.compile(r"[a-zA-Z]{5,}|[\u3400-\u9fff]{2,}")
_NUMBER = re.compile(r"\d+|[一二三四五六七八九十百千万两]+(?=[份只个次碗盘点岁分钟天])")


def _terms(text: str) -> set[str]:
    # A word or a shared Chinese bigram is only a reason to inspect a beat.
    return {
        part for word in _TERMS.findall(text.casefold())
        for part in ([word] if word.isascii() else [word[i:i + 2] for i in range(len(word) - 1)])
    }


_ADJACENT_GAP_S = .5


def _same_native_line(previous: Cue | None, cue: Cue) -> bool:
    return (previous is not None and cue.end_s is not None
            and previous.end_s == cue.start_s and previous.text == cue.text)


def _awaiting_reveal(lines: tuple[Cue, ...]) -> bool:
    return (len(lines) >= 2 and sentence_end(lines[-2].text) == "question"
            and bool(suspended_answer(lines[-1].text)))


def _candidate(
    lines: tuple[Cue, ...], *, continuation: bool = False,
) -> Literal["highlight", "context", "deferred"] | None:
    """Text clues can promote an exchange. The reader decides whether it pays off."""
    previous, now = lines[-2].text, lines[-1].text
    if lines[-1].end_s is not None:
        # Native captions can just retire the top row. If *all* we have
        # is one uninterrupted repeat, the question hasn't been answered.
        # Keep the visible version editable. An earlier distinct premise,
        # a speaker label or a gap can make a repetition a real callback.
        rows = now.splitlines()
        if rows and all(
            before.end_s == after.start_s and before.text.splitlines()[-len(rows):] == rows
            for before, after in zip(lines, lines[1:])
        ):
            return None
    # A one-character caption can be a complete answer or the first
    # frame of a rolling line. Wait for its real end and use the paced budget.
    width = min(citation_width(now), max(citation_width(c.text) for c in lines[:-1]))
    if not width:
        return None
    if width == 1:
        return "deferred" if lines[-1].end_s is not None else None
    # Keep a possible lead-in with its answer, regardless of question duration.
    if lines[-1].end_s is not None and _awaiting_reveal(lines):
        return "deferred"
    # Pace an ordinary review by playback, even for questions, trailing
    # punctuation or tracks whose two rows change order. Text signals below
    # can promote a window, never suppress this opportunity.
    ending = sentence_end(now)
    previous_end = lines[-2].end_s
    trailing = bool(suspended_answer(now))
    paced = (len(lines) >= 3 or lines[-1].start_s - lines[-2].start_s >= 1
             or (previous_end is not None and lines[-1].start_s > previous_end)
             or (bool(ending) and not trailing))
    # Brief adjacent cues may still be rolling. Their actual end is also
    # a pacing signal, even if the track never supplies punctuation.
    fallback = "context" if paced else "deferred"
    if lines[-1].end_s is not None and _awaiting_reveal(lines[:-1]):
        adjacent = continuation and all(
            c.end_s is not None and 0 <= d.start_s - c.end_s <= _ADJACENT_GAP_S
            for c, d in zip(lines[-3:-1], lines[-2:])
        )
        if separate_rows(lines[-3].text) and separate_rows(previous):
            return "highlight" if adjacent and paired_reveal(lines[-3].text, previous, now) else fallback
        if adjacent and ending == "statement" and not trailing and not re.search(r"[:：]", now):
            return "highlight"
    if _PIVOT.search(now) or sentence_end(previous) == "question":
        return "highlight"
    if _NUMBER.search(previous) and _NUMBER.search(now):
        return "highlight"
    terms = _terms(now)
    if terms and any(terms.intersection(_terms(c.text)) for c in lines[:-1]):
        if (ending != "question" or terms.intersection(_terms(previous))
                or callback_index(tuple(c.text for c in lines)) is not None):
            return "highlight"
    return fallback


@dataclass(slots=True)
class ReadingBudget:
    """Host-owned allowance shared across rebinds. Attempts include timeouts."""

    limit: int
    reviews: int = 0
    attempts: int = 0
    failed: int = 0
    prepared: int = 0
    presented: int = 0  # First paint only. Browser reading and follow-up are separate.
    readable: int = field(default=0, init=False)
    insufficient: int = field(default=0, init=False)
    legacy_paints: int = field(default=0, init=False)
    followup_ready: int = field(default=0, init=False)
    short_window: int = field(default=0, init=False)
    candidates: int = 0
    suppressed: int = 0
    discarded: int = 0
    expired: int = 0
    stale_verdicts: int = 0
    context_overflow: int = field(default=0, init=False)
    timed_out: int = 0
    abstained: int = 0
    rejected: int = 0
    malformed: int = 0
    _busy: bool = field(default=False, init=False)
    _window: deque[float] = field(default_factory=deque, init=False, repr=False)
    _burst: deque[float] = field(default_factory=deque, init=False, repr=False)
    _due: float | None = field(default=None, init=False, repr=False)
    _context: deque[float] = field(default_factory=deque, init=False, repr=False)

    def __post_init__(self):
        if type(self.limit) is not int or self.limit < 0:
            raise ValueError("invalid caption budget")

    def _admit(self, *, spend: bool, context: bool = False) -> bool:
        now = time.monotonic()
        for window in (self._window, self._burst, self._context):
            while window and window[0] <= now - 3600:
                window.popleft()
        if len(self._window) >= self.limit:
            return False

        # One setup + a quick correction can use the burst. A long run of
        # overlapping cues should not spend the entire burst in a few seconds.
        if len(self._window) >= 2 and now - self._window[-2] < 2:
            return False
        if context:
            # Within the shared allowance, at most six regular reviews per hour.
            # Rebinding can change the limit. Keep the history and pace both.
            cap = min(6, max(1, self.limit // 3))
            if len(self._context) >= cap or (self._context and now - self._context[-1] < 3600 / cap):
                return False

        # Leave one sixth of the hourly budget for bursts. A steady stream of
        # candidates must not consume a whole hour in the first half of a film.
        # Keep very small, explicitly chosen limits usable immediately.
        burst = min(self.limit, max(6, self.limit // 6))
        steady = self.limit - burst
        regular = steady > 0 and (self._due is None or now >= self._due)
        if not regular and len(self._burst) >= burst:
            return False
        if spend:
            if regular:
                # Keep fractional cadence across unevenly spaced cues. A long
                # quiet scene can carry forward at most one extra opportunity.
                previous = now if self._due is None else self._due
                self._due = max(now, previous + 3600 / steady)
            else:
                self._burst.append(now)
            if context:
                self._context.append(now)
            self._window.append(now)
        return True

    def available(self, *, context: bool = False) -> bool:
        return self._admit(spend=False, context=context)

    def spend(self, *, context: bool = False) -> bool:
        if not self._admit(spend=True, context=context):
            return False
        self.attempts += 1
        return True

    def account(self, job: dict) -> None:
        # These outcomes already spent an attempt. Keep only aggregate
        # counts, never a line, quotation, raw response or diagnostic.
        outcome = job.get("caption_outcome")
        if outcome == "abstained":
            self.abstained += 1
        elif outcome == "rejected":
            self.rejected += 1
        elif job.get("structured_output_failures"):
            self.malformed += 1
        elif outcome == "failed":
            self.failed += 1


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Reaction:
    evidence: Evidence
    line: str


def _indices(rows: PlayedRows) -> tuple[int, ...]:
    """Consider nearby cues, allowing a longer callback only for an explicit quotation."""
    if len(rows) < 2:
        return ()
    now = rows[-1][1]
    indices = tuple(range(len(rows)))
    if len(rows) == 2 and now - rows[0][1] <= NEARBY_SECONDS:
        return indices
    # A unique self-quote can reach back beyond the normal horizon on a
    # committed track. Preserve the actual cue objects, never merged text.
    nearby = tuple(i for i in indices if now - rows[i][1] <= NEARBY_SECONDS)
    index = callback_index(tuple(text for text, _ in rows))
    if index is not None:
        if now - rows[index][1] > NEARBY_SECONDS:
            # The quote can refer back across a silence. It cannot replace
            # a correction that was just played or revive other distant rows.
            return (index, *nearby)
        return indices[index:]
    return nearby if len(nearby) >= 2 else ()


@dataclass(frozen=True, slots=True, repr=False)
class _NativeCue:
    """One native version owns both its edit eligibility and repeat suppression."""

    cue: Cue
    stamp: tuple
    continuation: bool = False
    status: Literal["pending", "local", "abstained"] = "pending"
    confirm_after: float | None = None
    # A replacement normally needs another visible sample. Only a cancelled,
    # unspent context can yield its opportunity to a highlight at the actual end.
    # A deferred pair needs a confirmed end before its first ordinary review.
    on_end: Literal["all", "highlight", "none", "deferred"] = "all"

    def review_lines(self, lines: tuple[Cue, ...]) -> tuple[Cue, ...]:
        # MediaSession folds a silent copy when the next cue arrives. While
        # waiting, show the same deferred line just once. Keep the actual last
        # cue and all setup indices intact for the original receipt.
        if (self.status == "local" and self.on_end == "deferred" and self.confirm_after is None
                and len(lines) >= 3 and lines[-1] is self.cue and _same_native_line(lines[-2], self.cue)):
            return (*lines[:-2], self.cue)
        return lines


@dataclass(slots=True, eq=False, repr=False)
class _Reading:
    """Only committed cue identities can back a display or its receipt."""

    texts: tuple[str, ...]
    cues: tuple[Cue, ...]
    until_s: float
    context: bool


def input_generation(manager):
    owner = manager._role_runtime
    return owner.input_revision, owner.reload_generation


def activity_stamp(manager) -> tuple:
    session = manager.session
    # A queued utterance may start and finish between two observations
    # without changing the speech ID. Retire pending candidates, but leave
    # an already confirmed quip available for the user's next question.
    return input_generation(manager) + (
        getattr(manager, "_playback_epoch", None),
        getattr(manager, "last_user_engagement_time", None),
        getattr(session, "_user_recent_activity_time", None),
        getattr(session, "_ai_recent_activity_time", None),
        getattr(manager, "current_speech_id", None),
    )


class CaptionActivity:
    """Bound to a single playback run on the host's event loop."""

    def __init__(
        self, manager, media: MediaSession, owner: Playback, *,
        authorised: Callable[[], bool], budget: ReadingBudget, cfg: dict,
        persona: str, character: str, language: str, branch, timeout_s: float = 2.5, max_age_s: float = 2.5,
        reserve_s: float = 0,
    ):
        if type(timeout_s) not in (int, float) or not 0 < timeout_s <= 10:
            raise ValueError("invalid caption timeout")
        if type(max_age_s) not in (int, float) or not 0 < max_age_s <= 2.5:
            raise ValueError("invalid caption age")
        self._branch = branch
        self._fragment = None
        self._age = max_age_s
        self._reserve = reserve_s
        self._manager, self._session = manager, manager.session
        self._media, self._owner = media, owner
        self._authorised = authorised
        self._budget, self._timeout = budget, timeout_s
        self._params = dict(cfg=cfg, persona=persona, character=character, language=language)
        self._last: tuple[str, float] | None = None
        self._origin = input_generation(manager)
        self._observed_through = -1.0
        self._retired_through = -1.0
        self._stamp: tuple | None = None
        self._native: _NativeCue | None = None
        self._reaction: Reaction | None = None
        self._task: asyncio.Task | None = None
        self._reading: _Reading | None = None
        self._closed = False

    def _retire_fragment(self):
        if self._fragment is not None:
            self._fragment.close()
            self._fragment = None

    def discard(self, item: Reaction | None, *, expired=False) -> None:
        if item is not None and self._reaction is item:
            self._budget.discarded += 1
            self._budget.expired += int(expired)
            self._reaction = None
            self._retire_fragment()

    def close(self) -> None:
        self._closed = True
        self._native = None
        self._retire_fragment()
        self.discard(self._reaction)
        self._media.revoke(self._owner)
        if self._task is not None and not self._task.cancelling():
            self._task.cancel()

    def _welcome(self) -> bool:
        manager = self._manager
        if self._closed:
            return False
        state = self._branch.host.component("work")
        if state is None:
            return False
        state = state.read()
        if state["mode"] != "game" or not state["invited"] or state["initiative"] == "quiet":
            return False
        try:
            # Same local playback, goodbye, takeover and reply gate as plugin
            # results. The adapter separately verifies current control + grant.
            active = getattr(manager, "_independent_asr_user_turn_active", None)
            route = getattr(manager, "_asr_route_mode", None)
            if route == "native":
                # Local onset precedes server VAD. Unlike a hot swap, a later
                # caption need not wait for a model reply to an empty utterance.
                session = self._session
                local_open = (
                    getattr(session, "_voice_handoff_input_open", False)
                    and getattr(session, "_voice_handoff_input_generation", None)
                    == getattr(session, "_connection_generation", None)
                )
                if (
                    local_open or getattr(session, "_audio_in_buffer", False)
                    or getattr(getattr(session, "_response_arbiter", None), "is_busy", False)
                ):
                    return False
            if route == "independent" and not callable(active):
                return False
            return (
                self._session is not None and manager.session is self._session
                and self._authorised() is True and manager._can_release_proactive() is True
                and not getattr(self._session, "_client_vad_active", False)
                and not (callable(active) and active())
            )
        except Exception:
            return False

    def _window(self, result: Cue, until_s: float) -> tuple[Cue, ...]:
        lines = self._media.window(self._owner, result, until_s=until_s, max_age_s=self._age)
        # The previous user turn also retires nearby evidence. A batch
        # can contain several new cues, so cut at the last observed onset,
        # not at the current answer. Keep the original objects for receipts.
        if lines and lines[0].start_s <= self._retired_through:
            lines = tuple(c for c in lines if c.start_s > self._retired_through)
        rows = tuple((c.text, c.start_s) for c in lines)
        return tuple(lines[i] for i in _indices(rows))

    def interrupt(self) -> None:
        self._origin = None
        self.withdraw()

    def observe_committed(self, result: Cue) -> None:
        """Only the playback onset survives, never the actual subtitle."""
        origin = input_generation(self._manager)
        if self._origin != origin:
            self._origin = origin
            self._retired_through = self._observed_through
        self._observed_through = result.start_s

    def offer(
        self, result: Cue, *, until_s: float,
        previous: Cue | None = None, replacement_at: float | None = None,
        ended: bool = False,
    ) -> asyncio.Task | None:
        """Offer a stable cue once. A trusted turn boundary can flag an implicit callback."""
        draft, self._native = self._native, None
        self.observe_committed(result)
        if self._closed:
            return None
        if self._budget._busy:
            # Only the cue that just cancelled our own request can inherit
            # its opportunity. Other players and ordinary contention never queue.
            if (replacement_at is not None and self._task is not None
                    and self._budget.available() and self._welcome()):
                # Native _last is recorded only when the request spends its slot.
                unspent_context = (
                    previous is not None and self._reading is not None and self._reading.context
                    and self._last != (previous.key, previous.start_s)
                )
                self._native = _NativeCue(
                    result, activity_stamp(self._manager), confirm_after=replacement_at,
                    on_end="highlight" if unspent_context else "none",
                )
            return None
        lines = self._window(result, until_s)
        if len(lines) < 2 or self._last == (result.key, result.start_s):
            return None
        # This reader cannot infer when a keyword was actually heard. If a
        # known cue end is already out of bounds there is no possible reveal.
        if result.end_s is not None and result.end_s >= until_s:
            return None
        # Silent native fragments fold into the first cue in the evidence
        # window. The pending decision belongs to the last physical cue.
        prior = previous or lines[-2]
        continuation = (
            draft is not None and draft.status != "abstained"
            and len(lines) >= 3 and draft.stamp == activity_stamp(self._manager)
            # An edit replaces only the answer. Carry forward its original
            # adjacency, never a verdict or an opportunity from an older cue.
            and (draft.cue is prior or (previous is None and draft.continuation and draft.cue is result))
        )
        # A track can split one uninterrupted line across many native
        # cue IDs. Reuse only a local miss or explicit abstention. A positive
        # verdict, timeout or superseded request never transfers.
        identical = _same_native_line(previous, result)
        if (identical and draft is not None and draft.cue is previous
                and draft.status in ("local", "abstained") and draft.stamp == activity_stamp(self._manager)):
            # The previous ID ended without a gap. Its unspent turn belongs
            # to the final fragment, never to the first copy.
            kind = "deferred" if draft.on_end == "deferred" else None
        else:
            kind = _candidate(lines, continuation=continuation)
        if ended and draft is not None and draft.on_end == "highlight" and kind != "highlight":
            return None
        if ended and kind is not None:
            # Adjacent copies cannot turn a deferred answer into a highlight.
            if kind == "deferred" or (draft and draft.on_end == "deferred" and draft.confirm_after is None):
                kind = "context"
        if kind in (None, "deferred") or (kind == "context" and not self._budget.available(context=True)):
            # A live native cue may grow from a fragment into a payoff.
            # Only a purely local miss can be reconsidered. No deferred
            # work on busy, blocked, already dispatched or expired turns.
            if result.end_s is not None and self._budget.available() and self._welcome():
                stamp = activity_stamp(self._manager)
                defer = kind == "deferred" and self._budget.available(context=True)
                self._native = _NativeCue(
                    result, stamp, continuation, status="local", on_end="deferred" if defer else "all",
                )
                if identical:
                    self._media.mark_continuation(self._owner, result)
            return None
        if not self._welcome():
            return None
        self._budget.candidates += 1
        if not self._budget.available():
            self._budget.suppressed += 1
            return None
        if result.end_s is not None:
            # A native reading stays editable until before_request spends its
            # slot. This also applies when an edit promoted it to a highlight.
            self._native = _NativeCue(result, activity_stamp(self._manager), continuation)
        else:
            self._last = (result.key, result.start_s)
        visible = draft.review_lines(lines) if ended and draft is not None else lines
        return self._start(_Reading(
            tuple(c.text for c in visible), lines, until_s, context=kind == "context",
        ))

    def _start(self, reading: _Reading) -> asyncio.Task:
        self.discard(self._reaction)
        self._retire_fragment()
        self._stamp = activity_stamp(self._manager)
        self._budget._busy = True
        self._reading = reading
        self._task = asyncio.create_task(self._read(reading))
        # A cancellation before the coroutine first runs also releases the slot.
        self._task.add_done_callback(self._finished)
        return self._task

    def observe_input(self) -> None:
        """Retire even a transient interruption that leaves no transcript."""
        pending = self._task is not None or self._reaction is not None
        if self._native is None and not pending:
            return
        stamp = activity_stamp(self._manager) if self._welcome() else None
        if self._native is not None and self._native.stamp != stamp:
            self._native = None
        if pending and self._stamp is not None and self._stamp != stamp:
            self.withdraw()

    def revise_native(self, previous: Cue, cue: Cue, position: float, until_s: float) -> None:
        """Keep timing corrections local to the same version and disposition."""
        draft = self._native
        changed = previous.text != cue.text
        if (previous.key != cue.key or previous.start_s != cue.start_s
                or (draft is not None and draft.cue is not previous)
                or (changed and (draft is None or draft.status == "abstained"))):
            # Dispatch ends edit eligibility, not the lifetime of the request.
            self.withdraw()
            return
        if draft is not None:
            if changed or draft.confirm_after is not None:
                # New words and pending replacements need an advancing observation.
                self._native = replace(draft, cue=cue, confirm_after=position)
                return
            self._native = replace(draft, cue=cue)
            if draft.status != "pending":
                # Timing edits replace the physical cue. Revalidate a silent
                # continuation against the original words and adjacency.
                if draft.status == "local":
                    self._media.mark_continuation(self._owner, cue)
                return

        # Same words, revised end. Validate against the old media deadline.
        # Neither the original task nor its fragment gets extra wall time.
        item = self._reaction
        if item is not None:
            # Replacing a cue retired the old evidence, even before reveal.
            old = item.evidence
            if (old.result is previous and self._current()
                    and self._fragment is not None and self._fragment.read() is not None
                    and old.setup in self._window(cue, old.until_s)[:-1]):
                evidence = self._media.prepare(
                    self._owner, old.setup, cue, until_s=until_s, max_age_s=self._age,
                )
                if evidence is not None:
                    self._reaction = replace(item, evidence=evidence)
                    return
            self.withdraw()
            return
        reading, task = self._reading, self._task
        if (reading is not None and reading.cues[-1] is previous
                and task is not None and not task.done() and not task.cancelling()):
            revised = (*reading.cues[:-1], cue)
            if self._window(cue, reading.until_s) == revised:
                reading.cues = revised
                reading.until_s = until_s

    def _finished(self, task: asyncio.Task) -> None:
        if self._task is task:
            self._task = None
            self._reading = None
            self._budget._busy = False

    def supersede_native(self) -> bool:
        # An unconfirmed version cannot give its turn to a different cue.
        if self._native is not None and self._native.confirm_after is not None:
            self._native = None
        if self._task is None or self._task.done():
            return False
        owned = not self._task.cancelling() and self._current()
        self.withdraw()
        return owned

    def recheck_native(self, cue: Cue, position: float, until_s: float, *, ended: bool = False) -> None:
        """Only a fresh player observation can start work, never the release callback."""
        # Keep a dispatched review on the same visible version. Its media
        # deadline depends on playback speed, unlike the real time limit.
        if not ended:
            reading, item = self._reading, self._reaction
            if reading is not None and reading.cues and reading.cues[-1] is cue:
                reading.until_s = until_s
            if item is not None and item.evidence.result is cue and item.evidence.until_s != until_s:
                evidence = self._media.retime_native(self._owner, item.evidence, until_s)
                if evidence is not item.evidence:
                    self._reaction = replace(item, evidence=evidence)
        draft = self._native
        if draft is None or (draft.confirm_after is None and not (ended and draft.on_end == "deferred")):
            return
        if cue is not draft.cue or draft.stamp != activity_stamp(self._manager) or not self._welcome():
            self.withdraw()
            return
        if ended and draft.on_end == "none":
            self._native = None
            return
        # Only _finished frees the old slot. Reclassify the latest text once
        # the player confirms it, never from a cancellation callback.
        if draft.confirm_after is not None and position <= draft.confirm_after:
            return
        if self._task is not None:
            self._native = replace(draft, confirm_after=position)
            return
        # A frame without captions can fall between the lead-in and its answer.
        # Keep the full media gap even at slow speeds. If the original window
        # runs out, skip the fallback rather than preempting the answer.
        if (ended and cue.end_s is not None and position - cue.end_s <= _ADJACENT_GAP_S
                and _awaiting_reveal(draft.review_lines(self._media.read(self._owner)))):
            return
        self.offer(cue, until_s=until_s, ended=ended)

    def withdraw(self) -> None:
        """Cancel obsolete work. Only _finished may release the shared slot."""
        self._retire_fragment()
        self._stamp = self._native = None
        self.discard(self._reaction)
        self._media.dialogue(self._owner)
        if self._task is not None and not self._task.cancelling():
            self._task.cancel()

    def _current(self) -> bool:
        return self._welcome() and self._stamp == activity_stamp(self._manager)

    def _prepare(self, reading: _Reading, verdict: dict) -> None:
        if self._fragment is None or self._fragment.read() != verdict:
            return
        setup = reading.cues[verdict["setup"]]
        evidence = self._media.prepare(
            self._owner, setup, reading.cues[-1], until_s=reading.until_s, max_age_s=self._age,
        )
        if evidence is not None:
            self._reaction = Reaction(evidence, verdict["line"])
            self._budget.prepared += 1

    async def _read(self, reading: _Reading) -> None:
        pool = resources.inference_budget
        role = self._branch.kernel.role_id
        job = {}
        sent = False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        fragment = None

        def current():
            if loop.time() >= deadline or not self._current():
                return False
            return self._window(reading.cues[-1], reading.until_s) == reading.cues

        def permitted():
            return (current() and fragment is not None
                    and fragment.read() == {"lines": list(reading.texts)})

        def fits() -> bool:
            # Keep enough time for a readable gap after dispatch.
            return not self._reserve or bool(self._media.window(
                self._owner, reading.cues[-1], until_s=reading.until_s,
                max_age_s=self._age, reserve_s=self._reserve,
            ))

        def before_request() -> bool:
            nonlocal sent
            if sent or not permitted():
                return False
            if not fits():
                self._budget.short_window += 1
                return False
            spend = partial(self._budget.spend, context=reading.context)
            sent = stack.enter_context(pool.attempt(role, "caption_review", spend=spend))
            if sent:
                cue = reading.cues[-1]
                self._last = (cue.key, cue.start_s)
                self._native = None
                stack.callback(self._budget.account, job)
            else:
                self._budget.suppressed += 1
            return sent

        if not current():
            return
        if pool.preflight_external(role, "caption_review") != "available":
            self._budget.suppressed += 1
            return
        self._budget.reviews += 1
        try:
            from main_logic.watch_together.caption_reader import review

            fragment = self._branch.open_fragment(reading.texts, self._timeout)
            self._fragment = fragment
            snapshot = fragment.read()
            if not snapshot:
                return
            state = self._branch.host.component("work").read()
            with ExitStack() as stack:
                changed, remaining = fragment.kernel.watch_projection(fragment.handle, fragment.version)
                deadline = min(deadline, loop.time() + remaining)
                with cancel_on_change(changed):
                    async with asyncio.timeout_at(deadline):
                        verdict = await review(
                            **self._params, lines=tuple(snapshot["lines"]), length=state["length"], job=job,
                            distant_quote=reading.cues[-1].start_s - reading.cues[0].start_s > NEARBY_SECONDS,
                            before_request=before_request,
                            request_scope=lambda: nullcontext(partial(pool.record_usage, role, "caption_review")),
                        )
                        if sent and not verdict and not job.get("structured_output_failures"):
                            job.setdefault("caption_outcome", "failed")
            if not sent:
                if job.get("caption_outcome") == "context_overflow":
                    self._budget.context_overflow += 1
                return
            if not verdict:
                if (job.get("caption_outcome") == "abstained" and reading.cues
                        and reading.cues[-1].end_s is not None and current()):
                    last = reading.cues[-1]
                    self._native = _NativeCue(last, self._stamp, status="abstained")
                return
            if not current():
                self._budget.stale_verdicts += 1
                return
            verdict = fragment.complete(verdict)
            if not verdict:
                self._budget.stale_verdicts += 1
                return
            self._prepare(reading, verdict)
        except TimeoutError:
            self._budget.timed_out += 1
            self._budget.failed += 1
        except Exception:
            # A dispatch veto also closes the client with PermissionError.
            if sent:
                self._budget.failed += 1
        finally:
            if fragment is not None and self._fragment is fragment and self._reaction is None:
                self._retire_fragment()

    @property
    def prepared(self) -> bool:
        return self._reaction is not None

    def read(self) -> Reaction | None:
        """Read back only after the caption has finished playing."""
        item = self._reaction
        if item is None:
            return None
        if not self._current() or (self._fragment is None or self._fragment.read() is None):
            self.discard(item)
            return None
        live = self._media.pending(self._owner, item.evidence)
        if self._media.ready(self._owner, item.evidence):
            return item
        if not self._media.pending(self._owner, item.evidence):
            self.discard(item, expired=live)
        elif self._fragment is not None:
            self._fragment.waiting_for_reveal()
        return None

    def claim(self, item: Reaction) -> bool:
        return (
            item is not None and item is self.read()
            and self._media.claim(self._owner, item.evidence)
        )

    def receipt(self, item: Reaction) -> bool:
        """Call only at actual presentation start, never when the model finishes."""
        if item is None or item is not self.read() or not self._media.receipt(self._owner, item.evidence):
            return False
        self._reaction = None
        self._retire_fragment()
        self._budget.presented += 1
        return True
