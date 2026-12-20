# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Voice handoff timeline, input route identity, and audio streaming helpers.

Internal mixin composed by ``main_logic.omni_realtime_client._transport._TransportMixin``.
Patchable symbols on ``_transport`` are resolved lazily via function-local
``from . import _transport as _transport_facade`` imports.
"""

from ._shared import base64
from ._transport_contract import resolve_realtime_transport_adapter


class _TransportIngressMixin:

    def _note_voice_handoff_input_open(self) -> int:
        """Record local evidence that native PCM belongs to an open utterance."""
        self._voice_handoff_input_sequence = (
            getattr(self, "_voice_handoff_input_sequence", 0) + 1
        )
        self._voice_handoff_input_generation = self._connection_generation
        self._voice_handoff_input_open = True
        return self._voice_handoff_input_sequence


    def _rollback_voice_handoff_input_open(self, expected_sequence: int) -> None:
        """Undo an onset marker when this frame was definitely not admitted."""
        if (
            getattr(self, "_voice_handoff_input_sequence", 0) == expected_sequence
            and getattr(self, "_voice_handoff_input_generation", None)
            == getattr(self, "_connection_generation", None)
            and getattr(self, "_voice_handoff_sent_input_sequence", 0)
            < expected_sequence
        ):
            self._voice_handoff_input_open = False
            self._voice_handoff_input_sequence = max(0, expected_sequence - 1)
            if getattr(self, "_is_openai_live", False) is True and self.ws is not None:
                self.ws.dialogue.notify_input_change()


    def _ensure_voice_handoff_audio_timeline(self) -> None:
        generation = self._connection_generation
        if getattr(self, "_voice_handoff_audio_generation", None) == generation:
            return
        self._voice_handoff_audio_generation = generation
        self._voice_handoff_audio_samples = 0
        self._voice_handoff_sent_input_sequence = 0
        self._voice_handoff_loud_end_sample = None
        self._voice_handoff_server_item_id = None
        self._voice_handoff_server_boundary_unknown = False


    def _note_voice_handoff_audio_append(
        self, *, samples: int, input_sequence: int,
    ) -> None:
        """Bind admitted input to the server's cumulative PCM sample timeline.

        This runs at send_event's pre-send boundary, after throttling and its
        semaphore. A louder frame still waiting for admission has a newer
        local sequence and cannot be cleared by an earlier server endpoint.
        """
        self._ensure_voice_handoff_audio_timeline()
        self._voice_handoff_audio_samples += samples
        if input_sequence > self._voice_handoff_sent_input_sequence:
            self._voice_handoff_sent_input_sequence = input_sequence
            self._voice_handoff_loud_end_sample = self._voice_handoff_audio_samples


    def _note_voice_handoff_server_boundary(self, event: dict) -> bool:
        """Apply only the PCM range actually ended by server VAD.

        OpenAI-compatible server VAD reports audio_end_ms from the session's
        input-audio timeline. Wall time and response arrival order cannot
        identify which local PCM an old speech_stopped event has consumed.
        """
        self._ensure_voice_handoff_audio_timeline()
        item_id = event.get("item_id")
        current_item = getattr(self, "_voice_handoff_server_item_id", None)
        if item_id and current_item and item_id != current_item:
            return False
        end_ms = event.get("audio_end_ms")
        if type(end_ms) is not int or end_ms < 0:
            if self._has_server_vad:
                self._voice_handoff_server_boundary_unknown = True
                return False
            return True
        self._voice_handoff_server_boundary_unknown = False
        end_sample = getattr(self, "_voice_handoff_loud_end_sample", None)
        sequence = getattr(self, "_voice_handoff_sent_input_sequence", 0)
        if (
            end_sample is not None
            and getattr(self, "_voice_handoff_audio_generation", None)
            == self._connection_generation
            and end_sample * 1000 <= end_ms * self._uplink_sample_rate
        ):
            self._note_voice_handoff_input_boundary(expected_sequence=sequence)
        return True


    def _note_voice_handoff_input_boundary(
        self,
        *,
        expected_sequence: int | None = None,
    ) -> None:
        """Close only the input marker owned by the current connection."""
        if (
            expected_sequence is not None
            and getattr(self, "_voice_handoff_input_sequence", 0)
            != expected_sequence
        ):
            return
        if getattr(self, "_voice_handoff_input_generation", None) == getattr(
            self,
            "_connection_generation",
            None,
        ):
            self._voice_handoff_input_open = False


    def can_handoff_voice_input(self) -> bool:
        """Whether native microphone input is at a safe connection boundary.

        The Core hot-swap path calls this before pausing its local activation
        writer and once more after that pause has settled.  It must therefore
        be a synchronous observation only: waiting here would stop the PCM or
        receive path that is responsible for reaching the next boundary.

        Server-VAD providers expose an open utterance through
        ``_audio_in_buffer`` and close the local marker at ``speech_stopped``.
        Providers without those events close it at their owned manual commit or
        response terminal.  Loud PCM opens the generation-stamped marker before
        audio processing, covering the gap between admission and a delayed
        server ``speech_started`` event.  A false result defers the normal
        hot-swap to a later turn-completion event; it never closes or clears
        this input.
        """
        if getattr(self, "_fatal_error_occurred", False):
            return False
        if resolve_realtime_transport_adapter(self).live_handle(self) is None:
            return False
        input_open = bool(
            getattr(self, "_voice_handoff_input_open", False)
            and getattr(self, "_voice_handoff_input_generation", None)
            == getattr(self, "_connection_generation", None)
        )
        input_after_response_start = (
            getattr(self, "_voice_handoff_input_generation", None)
            == getattr(self, "_connection_generation", None)
            and getattr(self, "_voice_handoff_input_sequence", 0)
            > getattr(self, "_voice_handoff_response_input_sequence", 0)
        )
        return not bool(
            getattr(self, "_audio_in_buffer", False)
            or input_open
            or input_after_response_start
            or (
                getattr(self, "_voice_handoff_server_boundary_unknown", False)
                and getattr(self, "_voice_handoff_audio_generation", None)
                == getattr(self, "_connection_generation", None)
            )
        )


    def _clear_input_route_identities(self) -> None:
        self._input_route_identity_captured = False
        self._input_route_identity = None
        self._input_route_identity_by_item.clear()
        self._reset_input_route_identity_stream()


    def _reset_input_route_identity_stream(self) -> None:
        """Forget the per-buffer route observation after it was consumed."""
        self._input_route_identity_stream_armed = False
        self._input_route_identity_stream_owner = None


    def _note_input_route_identity_frame(self, identity) -> None:
        """Track the route owning the most recent frame before an onset.

        The local onset gate (RMS / RNNoise) and the provider's server VAD are
        independent detectors with independent thresholds, so "server VAD fired
        but the local gate never armed a snapshot" is an ordinary outcome rather
        than an anomaly. This observation covers that case: the frames
        themselves still prove which route was active while they were captured.

        Deliberately last-write-wins. Read the alternatives before changing it;
        this line has already oscillated across four revisions, because every
        variant that tries to be stricter here fails in the OTHER direction:

        * Arming once and keeping the first owner (or freezing on one raw-RMS
          frame) strands the mark on a pre-switch route, so the first utterance
          after entering or replacing a route is rejected.
        * Accumulating a per-buffer verdict and binding ``None`` when the buffer
          looks like it spans two routes has to decide when its window ends, and
          every window it fails to close leaks a stale owner into the next
          utterance. Tried; it drops the player's first line whenever the mic was
          already open across a route switch. See
          ``test_idle_frames_before_a_route_switch_do_not_strand_the_next_utterance``
          and ``test_a_finished_utterance_does_not_poison_the_next_one``.

        Every one of those failures is a SILENT drop: the mismatch is rejected in
        ``handle_input_transcript`` above the takeover dispatcher, so the game
        receives nothing and nothing is logged. Overwriting is self-correcting
        instead -- a stale owner survives at most until the next frame.

        The accepted residual is the reverse error: if the route switches inside
        the provider's onset delay and a post-switch frame is streamed before the
        delayed ``speech_started``, that utterance binds the new route. The
        exposure window is that onset delay (hundreds of ms), an order of
        magnitude below the seconds-scale STT latency this ownership guards
        against, and it additionally needs speech quiet enough that the local
        gate never fired. Before this mechanism existed the misattribution window
        was the entire STT latency, unconditionally -- so this is a much smaller
        instance of a pre-existing error, not a new one.

        Eliminating that residual needs the input buffer isolated when the route
        changes, not another ownership heuristic. That belongs to the realtime
        audio subsystem and must also cover Gemini, where ``clear_audio_buffer``
        is a no-op and transcripts arrive with no ``item_id`` at all.

        No "an utterance is already open" guard: once ``speech_started`` has
        bound an item, that binding is fixed, and every frame between two onsets
        is equally "before the next onset", so suppressing the ones after an
        onset cannot change any outcome.
        """
        self._input_route_identity_stream_armed = True
        self._input_route_identity_stream_owner = identity


    def _pending_input_route_identity_commit(self):
        """Read the owner a MANUAL commit would freeze, without freezing it.

        MANUAL mode disables server VAD, so no ``speech_started`` ever arrives
        and nothing binds an owner for the buffer being committed. The commit
        itself IS that boundary, exactly as ``speech_started`` is in server-VAD
        mode. The value is read here, at the boundary, so that frames streamed
        while the commit is in flight cannot move it.

        Returns ``_NO_ROUTE_IDENTITY_COMMIT`` when there is nothing to freeze --
        a distinct sentinel because ``None`` is itself a valid owner (no route).
        Never overrides a local onset snapshot: that is stronger evidence than
        the frame mark.
        """
        from . import _transport as _transport_facade

        if self._input_route_identity_captured:
            return _transport_facade._NO_ROUTE_IDENTITY_COMMIT
        if not self._input_route_identity_stream_armed:
            return _transport_facade._NO_ROUTE_IDENTITY_COMMIT
        return self._input_route_identity_stream_owner


    def _apply_input_route_identity_commit(self, pending) -> None:
        """Pin ownership once the MANUAL boundary actually reached the provider.

        Only called on the success paths. A commit that never went out (no
        session, missing SDK types, a send that raised on a still-usable
        connection) leaves ownership unfrozen on purpose: that buffer will never
        produce a transcript, so a freeze left behind would answer for the NEXT
        utterance instead, and after a route change every one of those would be
        rejected as a mismatch and silently dropped.
        """
        from . import _transport as _transport_facade

        if pending is _transport_facade._NO_ROUTE_IDENTITY_COMMIT:
            return
        if self._input_route_identity_captured:
            return
        self._input_route_identity = pending
        self._input_route_identity_captured = True


    def _resolve_input_route_identity_owner(self):
        """Return the route that owned the audio currently buffered, if provable.

        Ownership comes only from observed frames or a local onset snapshot,
        never from the route that happens to be active when a provider event
        lands. With no evidence at all the answer is ``None``, not a guess.

        That last case is reachable and must stay fail-closed: ``stream_audio``
        calls ``clear_audio_buffer()`` itself on detected silence, which drops
        the frame observation, so a ``speech_started`` the server had already
        emitted for the pre-clear audio can arrive afterwards -- possibly after
        the route moved on. Reading the live route there would tag the old audio
        with the new route. Nothing is dropped by refusing: every frame arms the
        observation (for Gemini too, which reaches this via ``stream_audio``
        before its provider branch), so a genuine utterance always has evidence
        by the time its onset is reported, and the buffer is only cleared here
        because there was silence rather than speech.
        """
        if self._input_route_identity_captured:
            return self._input_route_identity
        if self._input_route_identity_stream_armed:
            return self._input_route_identity_stream_owner
        return None


    def _read_input_route_identity(self):
        identity = None
        reader = getattr(self, "get_input_route_identity", None)
        if callable(reader):
            try:
                candidate = reader()
                if (
                    isinstance(candidate, tuple)
                    and len(candidate) == 3
                ):
                    identity = tuple(str(part or "") for part in candidate)
            except Exception:
                identity = None
        return identity


    def _capture_input_route_identity(self) -> None:
        """Compatibility helper that snapshots the current route immediately."""
        self._capture_input_route_identity_snapshot(
            self._read_input_route_identity()
        )


    def _capture_input_route_identity_snapshot(self, identity) -> None:
        """Commit the ingress snapshot owning the first confirmed speech frame."""
        if self._input_route_identity_captured or bool(
            getattr(self, "_audio_in_buffer", False)
        ):
            return
        self._input_route_identity = identity
        self._input_route_identity_captured = True


    def _remember_input_route_identity(self, item_id: object = None) -> None:
        """Compatibility helper for tests and non-stream ingress paths."""
        from . import _transport as _transport_facade

        identity = self._read_input_route_identity()
        item_key = str(item_id or "").strip()
        if item_key:
            identities = self._input_route_identity_by_item
            identities.pop(item_key, None)
            identities[item_key] = identity
            while len(identities) > _transport_facade._INPUT_ROUTE_IDENTITY_ITEM_LIMIT:
                identities.pop(next(iter(identities)))
            return
        self._input_route_identity = identity
        self._input_route_identity_captured = True


    def _bind_input_route_identity_to_item(self, item_id: object = None) -> None:
        """Bind a server-VAD item to the captured speech owner when available."""
        from . import _transport as _transport_facade

        item_key = str(item_id or "").strip()
        if not item_key:
            return
        # Bind the route that actually owned this audio, in decreasing order of
        # proof strength:
        #   1. the local onset snapshot, when the client gate armed one;
        #   2. otherwise the route observed on the streamed frames themselves —
        #      the server event can arrive after the active route changes, but
        #      the frames it is reporting on were still captured under a known
        #      route, and one stable value across the whole buffer proves it;
        #   3. None only when the route genuinely changed mid-buffer, so no
        #      single owner exists.
        # Pinning None whenever the local gate stayed quiet (its threshold is
        # independent of the server's) would make ordinary soft speech
        # unroutable and drop it before the takeover dispatcher ever sees it.
        # Rejecting audio that predates a route switch stays the caller's job:
        # ``handle_input_transcript`` compares this owner against the live route.
        identity = self._resolve_input_route_identity_owner()
        identities = self._input_route_identity_by_item
        identities.pop(item_key, None)
        identities[item_key] = identity
        while len(identities) > _transport_facade._INPUT_ROUTE_IDENTITY_ITEM_LIMIT:
            identities.pop(next(iter(identities)))
        self._input_route_identity = None
        self._input_route_identity_captured = False
        self._reset_input_route_identity_stream()


    def _take_input_route_identity(self, item_id: object = None):
        item_key = str(item_id or "").strip()
        if item_key:
            if item_key in self._input_route_identity_by_item:
                return self._input_route_identity_by_item.pop(item_key)
            if self._has_server_vad:
                # A server-VAD item has an exact owner or no provable owner. If
                # its bounded mapping was evicted, falling through would consume
                # the next utterance's global snapshot and misattribute the old
                # final. MANUAL/client-VAD providers may still attach item IDs
                # without ever emitting the event that creates this map.
                return None
        identity = self._resolve_input_route_identity_owner()
        self._input_route_identity = None
        self._input_route_identity_captured = False
        self._reset_input_route_identity_stream()
        return identity


    async def _deliver_input_transcript(
        self, transcript: str, *, item_id: object = None, on_role_advice=None,
        source_game_route_identity=Ellipsis,
    ) -> bool:
        # A timestamp estimate must never overrule an observed audio owner.
        # None is a captured no-game route, distinct from a missing snapshot.
        have_owner = source_game_route_identity is not Ellipsis and (
            self._input_route_identity_captured or self._input_route_identity_stream_armed
        )
        identity = self._take_input_route_identity(item_id)
        if source_game_route_identity is not Ellipsis:
            if have_owner and identity != source_game_route_identity:
                return False
            identity = source_game_route_identity
        routed_callback = getattr(self, "on_input_transcript_with_route", None)
        if callable(routed_callback):
            result = await routed_callback(
                transcript,
                source_game_route_identity=identity,
                **({"on_role_advice": on_role_advice} if on_role_advice is not None else {}),
            )
            return result is not False
        if self.on_input_transcript:
            return (await self.on_input_transcript(transcript)) is not False
        return True


    async def stream_audio(
        self,
        audio_chunk: bytes,
        *,
        captured_at: float | None = None,
        raise_on_error: bool = False,
        require_output_commit: bool = False,
    ) -> bool | None:
        """Stream raw audio data to the API.

        Supports two input modes:
        - 48kHz from PC: Apply RNNoise then downsample to 16kHz
        - 16kHz from mobile: Pass through directly (no RNNoise)

        ``False`` means the provider transport definitively did not accept the
        frame. ``None`` preserves the legacy locally-buffered result for DSP or
        resampler frames that did not produce a provider write yet.

        ``require_output_commit`` is an activation-only receipt contract.  The
        ordinary microphone path deliberately keeps the BASE return value of
        ``None`` even when the transport reports a definitive result.
        """
        from . import _transport as _transport_facade

        # Return immediately after fatal errors.
        if self._fatal_error_occurred:
            return False if require_output_commit else None

        audio_timeline_at = (
            float(captured_at)
            if isinstance(captured_at, (int, float)) and captured_at > 0
            else _transport_facade.time.time()
        )

        # Local volume detection uses raw-input RMS, preventing mistaken buffer clearing during VAD delay.
        ingress_route_identity = self._read_input_route_identity()
        self._ensure_voice_handoff_audio_timeline()
        handoff_input_sequence = getattr(self, "_voice_handoff_input_sequence", 0)
        # Observe ownership on every frame, not only on frames the local onset
        # gate accepts: server VAD may commit an utterance the gate never heard.
        self._note_input_route_identity_frame(ingress_route_identity)
        raw_loud = self.note_pcm16_ingress_activity(audio_chunk)
        if raw_loud:
            # Publish user engagement before waiting on the shared admission
            # boundary. A proactive callback holding that lock must see speech
            # that arrived during its media transaction and defer its response;
            # all VAD state transitions and provider writes remain serialized
            # below.
            self._last_local_loud_time = audio_timeline_at
            handoff_input_sequence = self._note_voice_handoff_input_open()

        # Detect input sample rate based on chunk size
        # 48kHz: 480 samples (10ms) = 960 bytes
        # 16kHz: 512 samples (~32ms) = 1024 bytes
        num_samples = len(audio_chunk) // 2  # 16-bit = 2 bytes per sample
        is_48khz = (num_samples == 480)  # RNNoise frame size


        use_rnnoise_path = is_48khz and self._audio_processor is not None
        # Apply RNNoise noise reduction only for 48kHz input (PC)
        if use_rnnoise_path:
            # Use async wrapper to avoid blocking main loop
            audio_chunk = await self.process_audio_chunk_async(audio_chunk)

            # Skip if RNNoise is buffering (returns empty)
            if len(audio_chunk) == 0:
                self._rollback_voice_handoff_input_open(handoff_input_sequence)
                return None

        audio_processor = self._audio_processor
        use_rnnoise_path = use_rnnoise_path and audio_processor is not None
        _rnnoise_vad_live = (
            use_rnnoise_path
            and audio_processor.noise_reduce_enabled
            and audio_processor._denoiser is not None
        )

        # Serialize at the actual user-audio admission boundary, not inside the
        # provider receive loop. A callback that already owns the boundary can
        # finish its native image+text transaction before new PCM is admitted;
        # receive-side audio/done/error events remain continuously drainable.
        async with self._ensure_turn_admission_lock():
            if self._fatal_error_occurred:
                return False
            admitted_at = _transport_facade.time.time()

            # Unified VAD update (priority: server VAD > RNNoise > RMS).
            if (
                self._client_vad_active
                and audio_timeline_at - self._client_vad_last_speech_time
                > self._client_vad_grace_period
            ):
                self._client_vad_active = False
            self._rnnoise_vad_active = _rnnoise_vad_live
            # Local onset evidence for route ownership, deliberately OUTSIDE the
            # `not self._has_server_vad` guard below: server VAD can commit an
            # utterance this local gate never accepted, and the snapshot is the
            # stronger evidence either way. `ingress_route_identity` was read
            # before the first await, so what moves here is only when it is
            # stored, not which route it names.
            if _rnnoise_vad_live:
                if audio_processor.speech_probability > 0.4:
                    handoff_input_sequence = self._note_voice_handoff_input_open()
                    self._capture_input_route_identity_snapshot(
                        ingress_route_identity
                    )
            elif raw_loud:
                # RMS is the only local onset signal for 16 kHz/mobile input or
                # when RNNoise is unavailable. Commit the pre-await ingress
                # owner, never the route that happens to be active afterwards.
                self._capture_input_route_identity_snapshot(ingress_route_identity)
            if not self._has_server_vad:
                if _rnnoise_vad_live:
                    if audio_processor.speech_probability > 0.4:
                        self._user_recent_activity_time = admitted_at
                        if self._speech_detect_start == 0.0:
                            self._speech_detect_start = audio_timeline_at
                        elif (
                            audio_timeline_at - self._speech_detect_start
                            >= self._speech_sustain_threshold
                        ):
                            self._client_vad_last_speech_time = audio_timeline_at
                            self._client_vad_active = True
                    else:
                        self._speech_detect_start = 0.0
                elif raw_loud:
                    self._client_vad_last_speech_time = audio_timeline_at
                    self._client_vad_active = True

            # Silence clearing trusts RNNoise when available, otherwise VAD plus continuous local silence.
            if self._should_clear_audio_buffer_on_silence(
                audio_timeline_at,
                use_rnnoise_path,
            ):
                self._silence_reset_pending = False
                await self.clear_audio_buffer()

            return await resolve_realtime_transport_adapter(self).send_audio_pcm16(
                self,
                audio_chunk,
                handoff_input_sequence=handoff_input_sequence,
                raise_on_error=raise_on_error,
                require_output_commit=require_output_commit,
                **({"ingress_route_identity": ingress_route_identity}
                   if getattr(self, "_is_openai_live", False) is True else {}),
            )

    async def _stream_audio_websocket(
        self,
        audio_chunk: bytes,
        *,
        handoff_input_sequence: int,
        require_output_commit: bool = False,
    ) -> bool | None:
        """Upsample and emit one 16kHz PCM audio chunk over the WebSocket transport."""
        # By this point audio_chunk is always 16kHz (RNNoise-downsampled,
        # mobile-native, or hot-swap-cache replay). Upsample to the provider
        # uplink rate as the very last step (24kHz for OpenAI; no-op others).
        audio_chunk = self._resample_uplink(audio_chunk)
        if not audio_chunk:
            self._rollback_voice_handoff_input_open(handoff_input_sequence)
            return None  # resampler still buffering — nothing to send this frame

        audio_b64 = base64.b64encode(audio_chunk).decode()

        append_event = {
            "type": "input_audio_buffer.append",
            "audio": audio_b64
        }
        sent = await self.send_event(
            append_event,
        )
        if sent:
            self._note_voice_handoff_audio_append(
                samples=len(audio_chunk) // 2,
                input_sequence=handoff_input_sequence,
            )
        elif sent is False:
            self._rollback_voice_handoff_input_open(handoff_input_sequence)
        return sent if require_output_commit else None
