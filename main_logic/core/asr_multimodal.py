"""Core ASR multimodal visual frame staging and turn-snapshot helpers.

Owner submodule for ``main_logic.core.asr_runtime`` (outside the mixin MRO).
Patched symbols on ``asr_runtime`` and ``main_logic.core`` are resolved lazily
via function-local ``from . import asr_runtime as _asr_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import asyncio
import bisect
from main_logic.asr_client.lifecycle import VoiceLifecycleState
from .multimodal_turn import (
    _MAX_PRERECORD_VISUAL_VALIDATIONS,
    _MAX_LIVE_TURN_RECORDS,
    _ONSET_TRUST_WINDOW_S,
    MultimodalTurn,
    _CoreMultimodalTurnRecord,
    _IndependentVisualFrame,
)

if TYPE_CHECKING:
    from main_logic.voice_turn.contracts import VoiceTurnToken


def _discard_independent_live_frames(self) -> None:
    """Forget staged live frames (no request_id) after a screen share stopped.

    Screenshots the user attached (request_id set) stay for their turn;
    frames already owned by a turn record stay with that turn.
    """
    latest = getattr(self, "_latest_independent_visual_frame", None)
    if latest is not None and latest.request_id is None:
        self._latest_independent_visual_frame = None
    self._prerecord_visual_frames = [
        frame
        for frame in getattr(self, "_prerecord_visual_frames", None) or []
        if frame.request_id is not None
    ]


def _stage_independent_visual_frame(
    self,
    image_b64: str,
    *,
    source: str,
    request_id: str | None,
    captured_at: float,
    consent_epoch: int | None = None,
) -> bool:
    """Stage one validated live frame without sending it to any model.

    ``consent_epoch`` is the screen-consent revocation epoch at the
    frame's arrival (before validation); None: the current one.
    """

    self._ensure_asr_runtime_state()
    if (
        self._asr_route_mode != "independent"
        or not image_b64
        or not isinstance(captured_at, (int, float))
    ):
        return False

    ingress = self._capture_ingress_token()
    previous = self._latest_independent_visual_frame
    stable_captured_at = float(captured_at)
    # Screen/camera validators run independently, fire-and-forget; earlier-captured frames can
    # stage later. Distinguish two decisions:
    # - Latest-frame cache must truly remain latest; out-of-order older arrivals cannot replace it.
    # - Older frames can still be valid members of this turn's speech interval and must enter sampling,
    #   or later neighboring frames displace what the user indicated when starting speech.
    supersedes_latest_cache = not (
        previous is not None
        and previous.session_epoch == ingress.session_epoch
        and previous.route_generation == self._voice_input_transition_generation
        and stable_captured_at <= previous.captured_at
    )

    self._independent_visual_generation += 1
    frame = _IndependentVisualFrame(
        image_b64=image_b64,
        session_epoch=ingress.session_epoch,
        route_generation=self._voice_input_transition_generation,
        generation=self._independent_visual_generation,
        captured_at=stable_captured_at,
        source=str(source or "unknown"),
        request_id=(str(request_id) if request_id is not None else None),
        consent_epoch=(
            consent_epoch
            if isinstance(consent_epoch, int)
            else getattr(self, "_screen_consent_revocation_epoch", 0)
        ),
    )
    if supersedes_latest_cache:
        self._latest_independent_visual_frame = frame
    # Periodic screenshot tasks continue arriving after semantic endpoint (DRAINING) until provider-final
    # dispatch. Those images no longer belong to this speech interval. Use the turn's own endpoint
    # cutoff, not current lifecycle state: concurrent validation may finish after endpoint for frames
    # captured while speaking, and state-only checks wrongly reject them.
    self._mark_independent_asr_endpoint_if_sealed()
    observed = False
    for record in tuple(self._core_multimodal_turns.values()):
        # Skip invalidated records retained only to preserve text from final dispatch; visual ownership
        # already passed to the successor. Feeding them lets records that will never use images
        # consume new frames, starving the current turn and leaving prerecord staging unarmed.
        if record.invalidated.is_set():
            continue
        if record.accepts(frame):
            record.observe(frame)
            observed = True
    # Check whether the current record exists, not whether any record exists: previous finals remain
    # preserved during dispatch, so dictionaries no longer become empty.
    if not observed and self._active_multimodal_turn_record() is None:
        # No record exists between voice confirmation and _begin_core_multimodal_turn. This frame already
        # completed validation, so neither task stacks nor the latest-only cache can recover it;
        # without retention, opening/middle frames in this window disappear permanently.
        self._retain_prerecord_visual_frame(frame)
    return supersedes_latest_cache or observed


def _current_turn_onset_for_prerecord(self) -> float | None:
    """This turn's speech onset, when it is recent enough to be trusted.

    Same trust window the record uses, so the buffer and the record agree
    on where the turn began. Returns None when no usable onset exists --
    then every retained frame stays a candidate, which is the old behaviour.
    """
    from . import asr_runtime as _asr_facade

    runtime = getattr(self, "_asr_runtime", None)
    # Prefer _asr_pending_turn_onset_at during overlap: successor speech begins while the previous
    # round drains, initially storing its boundary in pending state. Previous provider-final activates
    # it and copies onset into _asr_turn_onset_at. Reading only the latter sees previous-round
    # onset throughout overlap, counting post-closure/pre-successor frames as current, filling
    # bounded buffers and displacing genuine successor opening/middle frames.
    onset = getattr(runtime, "_asr_pending_turn_onset_at", None)
    if not isinstance(onset, (int, float)):
        onset = getattr(runtime, "_asr_turn_onset_at", None)
    if not isinstance(onset, (int, float)):
        return None
    age = _asr_facade.time.monotonic() - float(onset)
    if not 0.0 <= age <= _ONSET_TRUST_WINDOW_S:
        return None
    return float(onset)


def _retain_prerecord_visual_frame(
    self,
    frame: _IndependentVisualFrame,
) -> None:
    """Keep one already-validated frame until the onset-owned record exists."""

    frames = self._prerecord_visual_frames
    # Filter pre-speech frames using this round's onset before bounded thinning.
    #
    # Shared-screen/camera idle frames fill this eight-frame buffer before speech begins.
    # Thinning deliberately preserves distant endpoints, making idle frames occupy slots; newly captured
    # confirmation-to-registration frames are thinned together with idle history, then record creation
    # onset filtering removes every prespeech frame, leaving only the newest one and losing
    # opening/middle views. Prespeech frames do not belong to this turn and must not consume its slots.
    onset = self._current_turn_onset_for_prerecord()
    if onset is not None:
        stale = [item for item in frames if item.captured_at < onset]
        if stale:
            frames[:] = [item for item in frames if item.captured_at >= onset]
    # Order by capture time rather than arrival, which concurrent validation separates (the same
    # previous middle_candidates bug). Otherwise adjacent-span thinning treats nonchronological ends
    # as endpoints and may delete the actual earliest/latest frames.
    bisect.insort(
        frames,
        frame,
        key=lambda item: (item.captured_at, item.generation),
    )
    # Bound size without dropping the head, which captures speech onset and the user's referent;
    # removing it erases the prerecord window's beginning. Instead drop the most redundant
    # interior point with the smallest neighboring span, preserving endpoints, using the same
    # middle_candidates criterion so survivors still roughly cover the whole interval.
    while len(frames) > _MAX_PRERECORD_VISUAL_VALIDATIONS:
        victim = min(
            range(1, len(frames) - 1),
            key=lambda index: (
                frames[index + 1].captured_at - frames[index - 1].captured_at,
                index,
            ),
        )
        del frames[victim]


def _mark_independent_asr_endpoint_if_sealed(self) -> None:
    """Stamp the endpoint cutoff on the active turn once ASR seals it.

    Prefers the runtime's recorded seal instant (``_asr_turn_endpointed_at``)
    over the moment Core happens to look. Sampling the lifecycle state can
    only ever place the cutoff at an observation point, which drifts later
    than the real endpoint and lets a frame captured in that gap pass as if
    it belonged to the utterance. The recorded instant has no such drift.

    Falls back to the observation time for a runtime that exposes the
    lifecycle but not the timestamp, and leaves the cutoff unset when
    neither is available (previous admit-everything behaviour).
    """
    from . import asr_runtime as _asr_facade


    runtime = getattr(self, "_asr_runtime", None)
    endpointed_at = getattr(runtime, "_asr_turn_endpointed_at", None)
    # PROVIDER_FINAL clears live fields, so they describe only the in-flight round;
    # started_at suffices as a lower bound. Retained copies survive rounds and need stricter checks below.
    live_endpoint = isinstance(endpointed_at, (int, float))
    # Distinguish three sources, not merely live/nonlive:
    #   live: in-flight fields cleared by PROVIDER_FINAL.
    #   retained: cross-round copies, possibly belonging to the previous round.
    #   observed: monotonic sampled now during DRAINING if both are absent, necessarily belonging
    #             to this round, so cross-round restrictions do not apply.
    retained_endpoint = False
    if not live_endpoint:
        # PROVIDER_FINAL clears the live field, while Core freezes this turn only after transcript
        # dispatch, necessarily reading None then. Read a second copy preserved through final;
        # the started_at comparison below excludes previous-round residue.
        endpointed_at = getattr(
            runtime,
            "_asr_last_turn_endpointed_at",
            None,
        )
        retained_endpoint = isinstance(endpointed_at, (int, float))
        retained_key = getattr(
            runtime,
            "_asr_last_turn_endpointed_key",
            None,
        )
    if not isinstance(endpointed_at, (int, float)):
        lifecycle = getattr(runtime, "_asr_lifecycle", None)
        state = getattr(getattr(lifecycle, "snapshot", None), "state", None)
        if state is not VoiceLifecycleState.DRAINING:
            return
        endpointed_at = _asr_facade.time.monotonic()
    sealed_at = float(endpointed_at)
    for record in self._core_multimodal_turns.values():
        # Invalidated records remain only to preserve final-dispatch text and never provide images again;
        # assigning successor closure to them is meaningless and obscures state.
        if record.invalidated.is_set() or record.endpoint_at is not None:
            continue
        # Do not use started_at: overlapping successor speech starts before previous closure,
        # with onset recorded while the previous turn remains ACTIVE. Comparing started_at binds
        # previous closure as this cutoff, rejecting all later frames and making the whole round text-only.
        #
        # Cross-round retained copies must be later than record registration, since previous closure
        # necessarily predates this record. Live fields describe only the current round; retain
        # started_at there to bind extremely short utterances closed before registration.
        if retained_endpoint and isinstance(retained_key, str):
            # Retained copies survive rounds: first establish which turn owns them.
            #
            # Timestamps cannot decide: Windows monotonic granularity is ~15ms; this file's
            # _begin_core_multimodal_turn already switched to generation IDs for the same reason.
            # Previous closure and this round's own closure may both equal current registration
            # time, making either equality assumption wrong:
            # - Assign equality to previous round (strict >): current closure on the registration tick
            #   loses its cutoff, leaving endpoint_at None and including post-speech
            #   captures in this transcript.
            # - Assign equality to current round (>=): previous closure overwrites successor cutoff,
            #   and every later frame fails accepts(); once its opening frame expires,
            #   a longer utterance becomes entirely text-only.
            # Ownership removes guessing: runtime records the turn key when sealing,
            # matching record.turn_id; compare actual turn identity here.
            floor_ok = retained_key == record.turn_id
        elif retained_endpoint:
            # Compatibility for old runtimes/test doubles missing identity: fall back to timestamps
            # and assign equality to the previous round. Losing this turn's cutoff merely removes one filter;
            # misbinding previous closure makes the whole successor text-only, a larger cost.
            floor_ok = sealed_at > record.registered_at
        elif live_endpoint:
            # Live fields describe only the in-flight round, using started_at as lower bound; >= lets
            # extremely short utterances bind even when sealing precedes registration.
            floor_ok = sealed_at >= record.started_at
        else:
            # Observed now: necessarily current-round time, so retain the original criterion.
            floor_ok = sealed_at >= record.registered_at
        if floor_ok:
            record.endpoint_at = sealed_at


def _track_independent_visual_validation_task(
    self,
    task: asyncio.Task,
    *,
    captured_at: object,
) -> bool:
    """Bind one router-owned validation task to the active ASR turn."""

    self._ensure_asr_runtime_state()
    if (
        self._asr_route_mode != "independent"
        or not isinstance(task, asyncio.Task)
        or not isinstance(captured_at, (int, float))
    ):
        return False
    stable_captured_at = float(captured_at)
    record = self._active_multimodal_turn_record()
    if record is None:
        # No record between voice confirmation and _begin_core_multimodal_turn. Dropping this
        # task makes short utterances freeze text-only at final, invalidating records before frame
        # validation completes. Stage first and attach after record creation.
        self._stash_prerecord_visual_validation_task(task, stable_captured_at)
        return False
    if record.invalidated.is_set():
        return False
    ingress = self._capture_ingress_token()
    if (
        record.session_epoch != ingress.session_epoch
        or record.route_generation != self._voice_input_transition_generation
        or stable_captured_at < record.started_at
    ):
        return False
    self._bind_visual_validation_task(record, task, stable_captured_at)
    return True


def _bind_visual_validation_task(
    record: _CoreMultimodalTurnRecord,
    task: asyncio.Task,
    captured_at: float,
) -> None:
    record.pending_visual_validations[task] = captured_at

    def discard(completed: asyncio.Task) -> None:
        record.pending_visual_validations.pop(completed, None)

    task.add_done_callback(discard)


def _active_multimodal_turn_record(self):
    """Return the newest record that has not been superseded.

    Once older records are retained (so an in-flight final keeps its
    transcript), "whichever record comes first" no longer means "the
    current turn" — the retained ones are still there, just invalidated.
    """

    active = [
        record
        for record in self._core_multimodal_turns.values()
        if not record.invalidated.is_set()
        # Sealed records with endpoint_at are also inactive: accepts() excludes later captures,
        # but invalidation waits for provider-final before successor preparation. Treating them active
        # during this gap leaves successor frames rejected by them and excluded from prerecord
        # buffering because an active record exists, permanently losing
        # successor opening/middle frames except the latest-cache image.
        and record.endpoint_at is None
    ]
    if not active:
        return None
    return max(active, key=lambda record: record.registered_at)


def _stash_prerecord_visual_validation_task(
    self,
    task: asyncio.Task,
    captured_at: float,
) -> None:
    """Hold one validation task until the onset-owned record exists."""

    pending = self._prerecord_visual_validations
    pending[task] = captured_at
    # Bound tasks, normally limited to the brief confirmation-to-record window, to prevent
    # unlimited growth if record creation never happens.
    #
    # Evict like _prerecord_visual_frames: never discard the earliest task.
    # Router registers by capture order; earliest is speech onset. Losing it makes short speech
    # finalization unable to wait before record invalidation, omitting the frame showing what the user
    # initially referenced. Drop the most redundant interior point by neighboring span, retaining endpoints.
    while len(pending) > _MAX_PRERECORD_VISUAL_VALIDATIONS:
        ordered = sorted(pending.items(), key=lambda item: item[1])
        victim = min(
            range(1, len(ordered) - 1),
            key=lambda index: (
                ordered[index + 1][1] - ordered[index - 1][1],
                index,
            ),
        )
        pending.pop(ordered[victim][0], None)

    def discard(completed: asyncio.Task) -> None:
        self._prerecord_visual_validations.pop(completed, None)

    task.add_done_callback(discard)


def _attach_prerecord_visual_validation_tasks(
    self,
    record: _CoreMultimodalTurnRecord,
) -> None:
    """Move eligible pre-record validation tasks onto the new record."""

    stashed = self._prerecord_visual_validations
    self._prerecord_visual_validations = {}
    for task, captured_at in stashed.items():
        if task.done() or captured_at < record.started_at:
            continue
        self._bind_visual_validation_task(record, task, captured_at)


async def _await_independent_visual_validation_tasks(
    self,
    turn_id: str,
) -> None:
    """Bound final-freeze on validations captured during this ASR turn."""
    from . import asr_runtime as _asr_facade


    self._ensure_asr_runtime_state()
    record = self._core_multimodal_turns.get(turn_id)
    if record is None or record.invalidated.is_set():
        return
    freeze_at = _asr_facade.time.monotonic()
    if (
        record.route_generation != self._voice_input_transition_generation
        or record.session_epoch != self._capture_ingress_token().session_epoch
    ):
        return
    eligible = [
        task
        for task, captured_at in record.pending_visual_validations.items()
        if (
            not task.done()
            and record.started_at <= captured_at <= freeze_at
            and freeze_at - captured_at
            <= self._independent_visual_frame_ttl_s
        )
    ]
    if not eligible:
        return
    remaining_ttl = max(
        self._independent_visual_frame_ttl_s
        - (freeze_at - record.pending_visual_validations[task])
        for task in eligible
    )
    # Image validation is local/threaded work. Give an already-captured
    # frame a short chance to join its transcript without holding the
    # serial ASR final dispatcher behind a slow or wedged worker.
    timeout = min(0.5, remaining_ttl)
    if timeout <= 0:
        return

    all_validations = asyncio.gather(
        *(asyncio.shield(task) for task in eligible),
        return_exceptions=True,
    )
    invalidated = asyncio.create_task(record.invalidated.wait())
    try:
        await asyncio.wait(
            {all_validations, invalidated},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        if not all_validations.done():
            all_validations.cancel()
        if not invalidated.done():
            invalidated.cancel()
        await asyncio.gather(
            all_validations,
            invalidated,
            return_exceptions=True,
        )


def _begin_core_multimodal_turn(
    self,
    turn_id: str,
    token: VoiceTurnToken,
) -> None:
    """Register raw-image ownership at the independent-ASR turn boundary."""
    from . import asr_runtime as _asr_facade


    self._ensure_asr_runtime_state()
    # The independent-ASR registry admits one Core chat utterance at a
    # time. A newer prepare invalidates any older frame/text ownership
    # synchronously, before candidate creation or provider awaits.
    for previous in self._core_multimodal_turns.values():
        previous.invalidated.set()
    # Never clear(): an already accepted previous final may still run in the dispatcher, e.g.
    # awaiting bounded visual-validation joins. Removing its record makes identity rechecks conclude
    # state changed and return without persistence or submission, erasing the entire previous user turn
    # during overlap. invalidated already prevents image use; preserve the speech.
    # _abandon_core_voice_turn removes each record by turn_id in its own dispatch finally.
    # Eviction always depends on dispatch completion, never registration age, even at capacity:
    # evicting a final still held by handle_input_transcript loses an entire user utterance.
    # The memory cap applies only before dispatch begins, to prepared turns without finals,
    # as defensive bounds.
    while len(self._core_multimodal_turns) >= _MAX_LIVE_TURN_RECORDS:
        idle = [
            key
            for key, record in self._core_multimodal_turns.items()
            if not record.dispatch_started
        ]
        if not idle:
            # All records are dispatching: temporarily exceed the cap rather than lose data. Truly unlimited growth
            # means a stuck dispatcher, another bug that must not be hidden here by discarding user speech
            # conceal it.
            _asr_facade.logger.warning(
                "[%s] %d independent ASR turn records are all mid-dispatch; "
                "keeping them past the cap rather than dropping a final",
                self.lanlan_name,
                len(self._core_multimodal_turns),
            )
            break
        del self._core_multimodal_turns[
            min(
                idle,
                key=lambda key: self._core_multimodal_turns[key].registered_at,
            )
        ]
    # Ownership begins at voice confirmation, not this code's execution: _send_asr_lifecycle_state()
    # awaits delivery between them, and frames arriving then show speech onset,
    # including the user's initial referent. Runtime records _asr_turn_audio_started_at
    # on each SPEECH_CONFIRMED; use it only when sufficiently recent within TTL,
    # preventing stale values extending windows into previous turns.
    registered_at = _asr_facade.time.monotonic()
    started_at = registered_at
    runtime = getattr(self, "_asr_runtime", None)
    # Read _asr_turn_onset_at, not _asr_turn_audio_started_at: both SPEECH_CONFIRMED
    # paths set the latter only after _send_asr_lifecycle_state() completes,
    # incorrectly excluding captures during delivery if used as the start.
    onset = getattr(runtime, "_asr_turn_onset_at", None)
    if not isinstance(onset, (int, float)):
        onset = getattr(runtime, "_asr_turn_audio_started_at", None)
    # This checks whether onset belongs to this round, not frame freshness; freezing in
    # _snapshot_core_multimodal_turn separately fails closed for freshness. Reusing the frame's
    # five-second TTL wrongly rejects valid delayed registration: overlapping speech waits behind
    # provider finals up to 40 seconds, and ASR reconnects can delay registration beyond five seconds.
    # Wrong rejection resets started_at to registration and clears prerecord buffering, excluding every
    # frame since actual onset and making a round text-only despite continuous screen/camera input.
    #
    # Instead bound by maximum time a turn can wait for record creation: the largest provider-final
    # registry timeout, 40s, with double headroom. Still reject future onsets and preserve
    # the generation-baseline guarantee against reusing previous-turn frames.
    onset_known = (
        isinstance(onset, (int, float))
        and 0.0 <= registered_at - float(onset)
        <= _ONSET_TRUST_WINDOW_S
    )
    if onset_known:
        started_at = float(onset)
    record = _CoreMultimodalTurnRecord(
        turn_id=turn_id,
        session_epoch=token.ingress.session_epoch,
        route_generation=self._voice_input_transition_generation,
        start_image_generation=self._independent_visual_generation,
        started_at=started_at,
        registered_at=registered_at,
    )
    self._core_multimodal_turns[turn_id] = record
    self._attach_prerecord_visual_validation_tasks(record)
    # Merge the cached frame if captured in this window, allowing it past the generation baseline
    # too; otherwise accepts() rejects it by generation, and older frames are already
    # unrecoverable from the latest-only cache.
    #
    # Do this only with trusted onset. Otherwise timestamps cannot distinguish previous-turn residue
    # from this turn's opening frame: Windows monotonic granularity is ~15ms, so registration
    # and recent capture may be equal. Fall back to the hard generation baseline,
    # guaranteeing previous-turn frames are never reused.
    retained = self._prerecord_visual_frames
    self._prerecord_visual_frames = []
    latest = self._latest_independent_visual_frame
    candidates = list(retained)
    if latest is not None and all(
        item.generation != latest.generation for item in candidates
    ):
        candidates.append(latest)
    if onset_known:
        eligible = [
            item
            for item in candidates
            if item.session_epoch == record.session_epoch
            and item.route_generation == record.route_generation
            and item.captured_at >= record.started_at
        ]
        eligible.sort(key=lambda item: (item.captured_at, item.generation))
        for item in eligible:
            record.start_image_generation = min(
                record.start_image_generation,
                item.generation - 1,
            )
            record.observe(item)


def _snapshot_core_multimodal_turn(
    self,
    turn_id: str,
    transcript: str,
) -> MultimodalTurn | None:
    """Freeze the frame owned by ``turn_id``; stale frames are fail-closed."""
    from . import asr_runtime as _asr_facade


    self._ensure_asr_runtime_state()
    record = self._core_multimodal_turns.get(turn_id)
    if record is None:
        return None
    if record.invalidated.is_set():
        # Keep records only to preserve final text; successor preparation already owns visuals,
        # so these frames belong to the new round. None selects normal text-only submission,
        # not a failure path.
        return None
    # Capture endpoint again before freezing: staging runs only on frame arrival, so closure between
    # the last frame and final must be collected here or cutoff is missed.
    self._mark_independent_asr_endpoint_if_sealed()
    snapshot_at = _asr_facade.time.monotonic()
    if record.last_frame is None:
        latest = self._latest_independent_visual_frame
        if (
            latest is not None
            # Use record.accepts rather than duplicating conditions: fallback also obeys endpoint
            # cutoffs, preventing post-endpoint cached frames leaking into this round.
            and record.accepts(latest)
            and snapshot_at - latest.captured_at
            <= self._independent_visual_frame_ttl_s
        ):
            record.adopt_single_frame(latest)
    newest = record.last_frame
    if (
        newest is None
        or record.route_generation != self._voice_input_transition_generation
        or newest.session_epoch != record.session_epoch
        or newest.route_generation != record.route_generation
        or newest.captured_at < record.started_at
        # Only the latest frame must meet TTL, proving the visual stream is still alive. Opening/middle
        # frames naturally exceed TTL during long utterances; belonging to this turn's
        # interval establishes validity, so freshness must not reject them.
        or snapshot_at - newest.captured_at
        > self._independent_visual_frame_ttl_s
    ):
        return None
    consent_epoch = getattr(self, "_screen_consent_revocation_epoch", 0)
    frames = tuple(
        frame
        for frame in record.sampled_frames()
        if record.accepts(frame)
        # A live frame staged before a screen-consent revocation stays
        # out; a screenshot the user attached (request_id) may go.
        and (
            frame.request_id is not None
            or frame.consent_epoch is None
            or frame.consent_epoch == consent_epoch
        )
    )
    if not frames:
        return None
    # Turn-level provenance follows the newest frame that is kept.
    labelled = newest if newest in frames else frames[-1]
    return MultimodalTurn(
        turn_id=turn_id,
        session_epoch=record.session_epoch,
        route_generation=record.route_generation,
        start_image_generation=record.start_image_generation,
        image_generation=newest.generation,
        captured_at=newest.captured_at,
        images=tuple(frame.image_b64 for frame in frames),
        transcript=transcript,
        source=labelled.source,
        request_id=labelled.request_id,
        image_request_ids=tuple(frame.request_id for frame in frames),
        consent_epoch=consent_epoch,
    )
