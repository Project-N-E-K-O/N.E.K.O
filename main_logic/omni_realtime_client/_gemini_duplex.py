"""Gemini Live Interactions. One logical session may span multiple sockets."""

from __future__ import annotations

import asyncio
import base64
import json
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from contextlib import AsyncExitStack, suppress
import time

from ._live_dialogue import LiveDialogue
from ._shared import ToolCall, ToolDefinition, ToolResult, logger, normalize_gemini_tts_voice
from ._transport_contract import (
    RealtimeTransportCapabilities, RealtimeTransportKind, WebSocketRealtimeTransportAdapter,
)

# Silence advances the model's media clock. Send it only while an activated
# session owns the receive loop, never while parked or before promotion.
_GAP = 0.1
_ZERO = bytes(3200)
_LEAD = 0.250
_PCM_PER_SECOND = 48000  # 24 kHz mono PCM16 output
_MAX_QUEUED = 30 * _PCM_PER_SECOND
_MAX_UNSENT_RECEIPTS = 8
_MAX_RECEIPT_BYTES = 16 * 1024


@dataclass(frozen=True)
class _UnsentReceipt:
    leg: asyncio.Event
    interaction: str
    owner: object
    name: str
    arguments: str
    payload: str
    reply_epoch: int | None
    delivery_check: Callable[[], ToolResult | None] | None


def _client(api_key):
    from google import genai

    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})


def _argument_contract(schema):
    """Ignore translated descriptions only on schema nodes, never property names."""
    if not isinstance(schema, dict):
        return schema
    result = dict(schema)
    result.pop("description", None)
    if isinstance(result.get("properties"), dict):
        result["properties"] = {
            key: _argument_contract(value) for key, value in result["properties"].items()
        }
    if "items" in result:
        result["items"] = _argument_contract(result["items"])
    return result


def _same_tool(advertised, current):
    if advertised.name != current.name or current.metadata.get("offline_only"):
        return False
    if advertised is current:
        return True
    # A language refresh rebuilds built-in definitions and their bound
    # methods. A different handler, owner or plugin still requires reattachment.
    if (advertised.metadata.get("source") != "builtin"
            or current.metadata.get("source") != "builtin"):
        return False
    before, after = advertised.handler, current.handler
    if before is None or after is None:
        return False
    same_handler = before is after or (
        getattr(before, "__func__", None) is not None
        and before.__func__ is getattr(after, "__func__", None)
        and before.__self__ is after.__self__
    )
    # The built-in toolkit has a narrower voice schema. Only take the
    # schema from that view, never the identity of the actual handler.
    voice = current.metadata.get("realtime_definition")
    parameters = voice.parameters if isinstance(voice, ToolDefinition) else current.parameters
    return same_handler and _argument_contract(advertised.parameters) == _argument_contract(parameters)


def _tool_receipt(reply, *, withhold):
    # Execution and disclosure are separate. A registration change cannot
    # undo an action. Keep its outcome, but don't send withdrawn content.
    result = reply.output if isinstance(reply.output, dict) else {"value": reply.output}
    if withhold:
        if not reply.is_error:
            return False, {"status": "tool_returned", "result_withheld": True, "retry": False}
        if result.get("error") == "plugin_outcome_unknown":
            return True, {"error": "plugin_outcome_unknown", "retry": False}
        return True, {"error": "tool outcome withheld", "retry": False}
    # Never publish the executor's raw exception diagnostic.
    if reply.is_error and reply.error_message and set(result) == {"error"}:
        return True, {"error": "tool failed", "retry": False}
    return reply.is_error, result


def _settings(client):
    # Minimal is not a valid Duplex level. No search, camera or second judge.
    config = {"thinking_level": "low", "audio_config": {"input_stream": "audio/pcm;rate=16000"}}
    if client.voice:
        name, known = normalize_gemini_tts_voice(client.voice)
        if known:
            config["speech_config"] = [{"voice": name}]
    return config


class DuplexConnection:
    def __init__(self, client):
        self.client = client
        self.generation = None
        self.sdk = _client(client.api_key)
        self.stack = AsyncExitStack()
        self.id = None
        self.socket = None
        self.closing = False
        self.send_lock = asyncio.Condition()
        self._leg_ending = asyncio.Event()
        self._reattaching = None
        self.last_frame = 0.0
        self.last_route = None
        self.gap_bytes = 0
        self.dialogue = LiveDialogue(
            client, self.current, output_caption=lambda *_: None, on_reply_end=self._retire_reply,
            blank_ends_input=True,
        )
        self.dialogue.timeline.shared_media_clock = False
        self.streams = {}
        self.queue = deque()
        self.queued_bytes = 0
        self.calls = set()
        # Failed writes only. Retain no handler, images, or full ToolResult.
        self._unsent = {}
        self._reply_epoch = 0
        self._interrupted_through = -1
        self.tools_paused = False
        self.tools = {
            tool.name: tool for tool in client._tool_definitions
        } if client.has_tools() else {}
        self.reader = None
        self._admission = None
        self._receive_ended = asyncio.Event()

    def current(self):
        return (
            not self.closing and self.client.ws is self
            and self.client._connection_generation == self.generation
        )

    async def start(self, instructions):
        tools = [t.to_openai_realtime() for t in self.tools.values()]
        async with asyncio.timeout(20):
            interaction = await self.sdk.aio.interactions.create(
                model="gemini-live-duplex-1", store=False, api_version="v1beta",
                system_instruction=instructions, generation_config=_settings(self.client),
                **({"tools": tools} if tools else {}),
            )
            self.id = interaction.id
            await self._attach()

    async def _attach(self):
        # The SDK can return before the handshake is acknowledged. Never
        # hand an unconfirmed transport to the microphone.
        leg = AsyncExitStack()
        try:
            socket = await leg.enter_async_context(
                self.sdk.aio.interactions.connect(self.id, api_version="v1beta", timeout=10)
            )
            events = socket.receive()
            ack = await anext(events, None)
            if getattr(ack, "event_type", None) != "interaction.connected":
                raise ConnectionError("Gemini Duplex connection was not acknowledged")
        except BaseException:
            await leg.aclose()
            raise
        # Never clear an event that a sender on the previous socket may
        # still be waiting on. The interaction itself survives a reattach.
        self._leg_ending = asyncio.Event()
        self.stack, self.socket, self.events = leg, socket, events

    async def _next_event(self):
        # The SDK can still have events in the same frame as the notice.
        # Consume them, and subsequent frames, through the normal close.
        while self.current():
            event = await anext(self.events, None)
            if event is not None:
                if event.event_type == "interaction.requires_reconnection":
                    self._leg_ending.set()
                    continue
                return event
            if not self._leg_ending.is_set() or not self.current():
                return None
            await self._reconnect()
        return None

    async def _reconnect(self):
        # Only the pending SDK read waits for the handshake. Playback and
        # admission continue. Never overlap two sockets or replay a write.
        self._reattaching = asyncio.current_task()
        try:
            async with asyncio.timeout(12):
                async with self.send_lock:
                    if not self.current():
                        return
                    self.socket = None
                await self.stack.aclose()
                if self.current():
                    await self._attach()
        finally:
            async with self.send_lock:
                self._reattaching = None
                self.send_lock.notify_all()

    async def _writable(self):
        # Called with send_lock held. Waiting on the condition releases it.
        await self.send_lock.wait_for(lambda: self._reattaching is None or not self.current())
        return self.current() and not self._receive_ended.is_set() and self.socket is not None

    async def upload(self, pcm, *, sequence=0, route=None, silence=False, send_guard=None):
        async with self.send_lock:
            if not await self._writable():
                return False
            # The microphone lease can change while waiting for the send
            # lock or a replacement socket, even on the same interaction.
            if send_guard is not None and not send_guard():
                return False
            if silence and time.monotonic() - self.last_frame < _GAP:
                return False
            await self.socket.send({
                "event_type": "input.audio.append",
                "data": base64.b64encode(pcm).decode("ascii"),
            })
            if not self.current():
                # send() returned normally. The host decides ownership;
                # never classify this as unsent or touch a successor's clock.
                return True
            self.last_frame = time.monotonic()
            # Keep the local input clock in wire order. Padding must not
            # claim an unsent voice sequence or switch the ingress source.
            client = self.client
            sent = getattr(client, "_voice_handoff_sent_input_sequence", 0)
            if silence:
                sequence, route = sent, self.last_route
            else:
                self.last_route = route
            loud = sequence > sent
            samples = len(pcm) // 2
            client._note_voice_handoff_audio_append(samples=samples, input_sequence=sequence)
            end = client._voice_handoff_audio_samples
            self.dialogue.timeline.sent(
                (end - samples) // 16, end // 16, sequence, route,
                loud=loud, soft=not silence and not loud and any(pcm),
            )
            return True

    async def _silence(self):
        while self.current():
            await asyncio.sleep(_GAP)
            try:
                await self.upload(_ZERO, silence=True)
            except RuntimeError:
                # The SDK may already have seen a reconnect notice later
                # in the same batch. Wait for the reader to identify the
                # end of this socket, not the end of the whole interaction.
                ending = self._leg_ending
                async with asyncio.timeout(1):
                    await ending.wait()

    def _transcript(self, kind, event):
        key = getattr(event, "transcript_id", None)
        if not key:
            return
        if kind == "output.transcript.start":
            source = getattr(event, "source", None)
            if source in ("user", "model"):
                if len(self.streams) >= 32:
                    self.streams.pop(next(iter(self.streams)))
                self.streams[key] = source
            return
        if kind == "output.transcript.stop":
            self.streams.pop(key, None)
            return
        if (kind != "output.transcript.delta" or key not in self.streams
                or getattr(event, "transcription_type", None) == "interim"):
            return
        # Interactions supplies no per-word PCM timestamps. Use the current
        # input position for ordering only, with the captured route as guard.
        position = getattr(self.client, "_voice_handoff_audio_samples", 0) // 16
        self.dialogue.transcript(
            {"delta": getattr(event, "text", None), "start_ms": position, "end_ms": position},
            user=self.streams[key] == "user",
        )

    def _function_call(self, event):
        call_id = getattr(event, "call_id", None)
        name = getattr(event, "name", None)
        if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
            return
        if call_id in self.calls:
            pending = self._unsent.get(call_id)
            if pending is None or pending.leg is self._leg_ending or name != pending.name:
                return
            args = getattr(event, "arguments", None)
            try:
                requested = json.dumps({} if args is None else args, sort_keys=True, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                return
            # A different request sharing the ID cannot consume a valid retry.
            if requested == pending.arguments:
                del self._unsent[call_id]
                self.client._create_tool_task(self._resend_receipt(pending), call_ids=(call_id,))
            return
        self.calls.add(call_id)
        owner = self.client._capture_tool_task_owner(self)
        self.client._create_tool_task(
            self._answer_tool(owner, call_id, name, getattr(event, "arguments", None), self._reply_epoch),
            call_ids=(call_id,),
        )

    def _registered(self, name):
        return name in self.tools and any(
            t.name == name and _same_tool(self.tools[name], t)
            for t in self.client._tool_definitions
        )

    def _retire_reply(self, *, interrupted: bool):
        # Both boundaries expire cached and queued retries. Only an actual
        # interruption also invalidates first sends from earlier quiet gaps.
        if interrupted:
            self._interrupted_through = self._reply_epoch
        self._reply_epoch += 1
        self._unsent = {key: item for key, item in self._unsent.items() if item.reply_epoch is None}

    def _reply_expired(self, epoch, *, first_send=False):
        if epoch is None:
            return False
        if self.dialogue.muted or epoch <= self._interrupted_through:
            return True
        return not first_send and epoch != self._reply_epoch

    async def _resend_receipt(self, pending: _UnsentReceipt):
        async with self.send_lock:
            if (not await self._writable() or pending.interaction != self.id or self.tools_paused
                    or self._reply_expired(pending.reply_epoch) or not self._registered(pending.name)
                    or not self.client._tool_task_owner_is_current(pending.owner)):
                return
            # The provider requested this exact call again. Never replay a
            # stale body. Only an attempted action still bound to this role
            # and tool may substitute its no-retry status for the result.
            replacement = pending.delivery_check() if pending.delivery_check is not None else None
            receipt = json.loads(pending.payload)
            if replacement is not None:
                if not replacement.silent_receipt:
                    return
                receipt["is_error"], receipt["result"] = _tool_receipt(replacement, withhold=True)
            await self.socket.send(receipt)
            if self.current() and not self.dialogue.muted and self.client._tool_task_owner_is_current(pending.owner):
                self.client._note_live_result_sent()

    async def _answer_tool(self, owner, call_id, name, args, reply_epoch=None):
        if reply_epoch is None:
            reply_epoch = self._reply_epoch

        def valid():
            return (self.current() and not self._receive_ended.is_set()
                    and self.client._tool_task_owner_is_current(owner))

        def allowed(candidate):
            return (
                candidate == name and valid() and not self.dialogue.muted
                and not self.tools_paused and self._registered(name)
            )

        failed, result = True, {"error": "tool unavailable", "retry": False}
        reply = None
        never_ran = []
        timed_out = False
        if (not self.dialogue.muted and not self.tools_paused
                and (self.dialogue.user.parts or self.dialogue.admitting_input)):
            try:
                async with asyncio.timeout(5):
                    await self.dialogue.input_ready.wait()
            except TimeoutError:
                timed_out = True
                result = {"error": "input admission timed out", "retry": False}
        if not valid():
            return
        if args is None:
            args = {}
        if (not timed_out and allowed(name) and self.dialogue.recent.text() and isinstance(args, dict)
                and self.client.on_tool_call is not None):
            call = ToolCall(
                name=name, arguments=args, call_id=call_id, may_run=allowed, never_ran=never_ran,
                matches_definition=lambda tool: _same_tool(self.tools[name], tool),
            )
            reply = await self.client._execute_tool_call(call)
        async with self.send_lock:
            if not await self._writable() or not valid():
                return
            temporary_epoch = None
            if self.tools_paused:
                failed, result = True, {"error": "tools paused after stop", "stop": True, "retry": False}
            elif never_ran and reply is not None and reply.is_error and isinstance(reply.output, dict):
                # Return only the two local admission outcomes. Never forward
                # arbitrary diagnostics or treat an unexecuted call as replayable.
                reason = reply.output.get("error")
                if reason in ("action_not_confirmed", "one_confirmation_per_turn"):
                    result = {"error": reason, "retry": False}
            elif reply is not None and not never_ran:
                if reply.expires_with_reply or reply.screen_evidence:
                    temporary_epoch = reply_epoch
                failed, result = _tool_receipt(
                    reply.for_delivery(),
                    withhold=self._reply_expired(temporary_epoch, first_send=True) or not self._registered(name),
                )
            receipt = {
                "event_type": "function_result", "call_id": call_id,
                "name": name, "is_error": failed, "result": result,
            }
            try:
                await self.socket.send(receipt)
            except Exception:
                if (reply is not None and not never_ran and valid() and not self.tools_paused
                        and not self._reply_expired(temporary_epoch) and self._registered(name)):
                    # Freeze exactly the wire payload while still holding the
                    # old leg. Never replay across interactions or new turns.
                    with suppress(TypeError, ValueError, RecursionError):
                        original = json.dumps(args, sort_keys=True, allow_nan=False)
                        encoded = json.dumps(receipt, ensure_ascii=False, allow_nan=False)
                        if len(original) + len(encoded.encode("utf-8")) <= _MAX_RECEIPT_BYTES:
                            if len(self._unsent) >= _MAX_UNSENT_RECEIPTS:
                                self._unsent.pop(next(iter(self._unsent)))
                            self._unsent[call_id] = _UnsentReceipt(
                                self._leg_ending, self.id, owner, name, original, encoded,
                                temporary_epoch, reply.delivery_check,
                            )
                raise
            if valid() and not self.dialogue.muted:
                self.client._note_live_result_sent()

    def _buffer(self, data):
        if not data:
            return
        pcm = base64.b64decode(data, validate=True)
        if len(pcm) % 2:
            raise ValueError("Invalid Gemini Duplex audio")
        self.dialogue.observe_audio(pcm)
        if self.dialogue.muted:
            return
        # Provider output may be seconds ahead. Keep it interruptible here,
        # rather than pushing the entire lead to the browser.
        for i in range(0, len(pcm), 4800):
            part = pcm[i:i + 4800]
            if any(part):
                if self.queued_bytes + len(part) > _MAX_QUEUED:
                    raise ValueError("Excessive Gemini Duplex playback backlog")
                self.queue.append((part, self.gap_bytes / _PCM_PER_SECOND))
                self.gap_bytes = 0
                self.queued_bytes += len(part)
            elif self.queue or self.dialogue.play_until:
                # Attach intervening silence to the next voiced chunk. Pure
                # trailing silence neither feeds the player nor holds a turn.
                self.gap_bytes += len(part)

    def _next_playback(self):
        _, gap = self.queue[0]
        if gap:
            return self.dialogue.play_until + gap
        return self.dialogue.play_until - _LEAD + 0.100

    async def _play_due(self):
        if self.queue and self.dialogue.clock() >= self._next_playback():
            pcm, _ = self.queue.popleft()
            self.queued_bytes -= len(pcm)
            await self.dialogue.play_audio(pcm)

    async def _pump(self, *, final=False):
        dialogue = self.dialogue
        await self._play_due()
        if self._admission is not None and self._admission.done():
            finished, self._admission = self._admission, None
            finished.result()
        # Clean EOF is itself a speech boundary. Only final transcript
        # fragments already received can be pending here.
        if self._admission is None and (dialogue.user.parts if final else dialogue.input_due()):
            self._admission = asyncio.create_task(dialogue.commit_input())
            # Capture the transcript before processing the next SDK event.
            await asyncio.sleep(0)
        if self._admission is not None:
            # The receiver also waits on admission itself. An expired caption
            # or reply deadline must not busy-loop while the host is blocked.
            return max(0.0, self._next_playback() - dialogue.clock()) if self.queue else None
        if final:
            # No more speech is coming. Preserve the playback clock, but
            # don't wait out the normal quiet timer after the last sample.
            dialogue.deadline = dialogue.play_until
        await dialogue.settle_output(playback_pending=bool(self.queue))
        output_due = self._next_playback() if self.queue else dialogue.deadline
        deadlines = [t for t in (dialogue.input_deadline, output_due) if t is not None]
        return max(0.0, min(deadlines) - dialogue.clock()) if deadlines else None

    async def _finish_exchange(self):
        # Complete an in-flight callback before committing newer fragments.
        # Bound host I/O by real time even if the media clock is paused
        # or the caller disabled the normal transcript debounce.
        deadline = time.monotonic() + LiveDialogue.QUIET_S
        while self.current() and not self.dialogue.muted:
            delay = await self._pump(final=True)
            if self._admission is not None:
                if delay is None:
                    delay = max(
                        deadline - time.monotonic(),
                        self.dialogue.play_until - self.dialogue.clock(),
                    )
                    if delay <= 0 and not self._admission.done():
                        return
                await asyncio.wait((self._admission,), timeout=min(_GAP, max(0, delay)))
            elif delay is None:
                return
            else:
                # Recheck ownership even during a long pause between words.
                await asyncio.sleep(min(delay, _GAP))

    async def _events(self):
        # Never cancel a pending SDK read merely because a caption or a
        # playback timer fell due. A receive cancellation can detach a leg.
        pending = None
        try:
            while self.current():
                if pending is None:
                    pending = asyncio.create_task(self._next_event())
                delay = await self._pump()
                if not self.current():
                    break
                if not pending.done():
                    waiting = (pending, self._admission) if self._admission is not None else (pending,)
                    await asyncio.wait(waiting, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
                    if not pending.done():
                        continue
                if not self.current():
                    break
                event = pending.result()
                pending = None
                if event is None or event.event_type == "interaction.completed":
                    self._end_receive()
                    await self._finish_exchange()
                    return
                kind = event.event_type
                if kind == "output.audio.append":
                    self._buffer(event.data)
                elif kind == "output.interrupted":
                    self._clear_playback()
                    self.streams = {key: source for key, source in self.streams.items() if source == "user"}
                    had_audio = self.dialogue.has_audio
                    self.dialogue.discard_output()
                    if had_audio and self.client.on_audio_done:
                        await self.client.on_audio_done()
                elif kind.startswith("output.transcript."):
                    self._transcript(kind, event)
                    if self._admission is None and not self.dialogue.user.parts:
                        await self.dialogue.flush_captions()
                elif kind == "function_call":
                    self._function_call(event)
                elif kind in ("interaction.cancelled", "interaction.canceled", "error"):
                    break
        finally:
            self._end_receive()
            self._clear_playback()
            tasks = list(filter(None, (pending, self._admission)))
            self._admission = None
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _end_receive(self):
        self._unsent.clear()
        self._receive_ended.set()
        self._leg_ending.set()

    async def run(self):
        if self.reader is not None:
            raise RuntimeError("Gemini Duplex already has a receiver")
        self.reader = asyncio.current_task()
        tasks = [asyncio.create_task(self._events()), asyncio.create_task(self._silence())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except Exception as exc:
            logger.warning("Gemini Duplex stream ended (%s)", type(exc).__name__)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.reader = None
        if self.current():
            await self.client._recover_receive_loop_disconnect(
                self, self.generation, "Gemini Duplex session ended",
                status_code="CHARACTER_DISCONNECTED",
            )

    def _clear_playback(self):
        self.queue.clear()
        self.gap_bytes = self.queued_bytes = 0

    def interrupt(self, *, pause_tools=True):
        if pause_tools:
            self._unsent.clear()
            self.tools_paused = True
            self.client.note_user_turn_started()
        else:
            # Wake pending admissions before interrupt() clears the event.
            # Muting blocks execution but leaves same-turn receipts alive.
            self.dialogue.input_ready.set()
        self._clear_playback()
        self.streams.clear()
        self.dialogue.interrupt()

    async def close(self):
        self.closing = True
        self._end_receive()
        self._clear_playback()
        self.dialogue.close_observation("unknown")
        transition = self._reattaching
        if transition is not None and transition is not asyncio.current_task():
            transition.cancel()
            await asyncio.gather(transition, return_exceptions=True)
        try:
            async with asyncio.timeout(3), self.send_lock:
                if self.socket is not None:
                    await self.socket.cancel()
        except Exception as exc:
            logger.info("Gemini Duplex end unconfirmed (%s)", type(exc).__name__)
        finally:
            try:
                await self.stack.aclose()
            finally:
                await self.sdk.aio.aclose()
                self.sdk.close()


class GeminiDuplexTransportAdapter(WebSocketRealtimeTransportAdapter):
    kind = RealtimeTransportKind.GEMINI_DUPLEX
    capabilities = RealtimeTransportCapabilities(
        kind=kind, uses_json_events=False, uses_response_arbiter=False,
        supports_separate_passive_swap_prime=False, supports_async_native_image_rejection=False,
        supports_clear_audio_buffer=False, supports_mid_session_tool_update=False,
    )

    async def connect(self, client, instructions, *, native_audio=True):
        connection = DuplexConnection(client)
        try:
            await connection.start(instructions)
        except BaseException:
            with suppress(Exception):
                await connection.close()
            raise
        client.ws = connection
        client._on_connection_attached()
        connection.generation = client._connection_generation
        client.instructions = instructions
        client._fatal_error_occurred = False
        if client._audio_processor is not None:
            client._audio_processor.reset()

    async def run_receive_loop(self, client):
        if client.ws is not None:
            await client.ws.run()

    async def send_audio_pcm16(
        self, client, audio_chunk, *, handoff_input_sequence, ingress_route_identity=None,
        raise_on_error=False, require_output_commit=False, send_guard=None,
    ):
        conn = client.ws
        sent = conn is not None and await conn.upload(
            audio_chunk, sequence=handoff_input_sequence, route=ingress_route_identity,
            send_guard=send_guard,
        )
        if sent is False:
            client._rollback_voice_handoff_input_open(handoff_input_sequence)
        return sent if require_output_commit else None

    async def clear_audio_buffer(self, client):
        return None

    async def cancel_response(self, client, *, wait=False, timeout=3.0, send_guard=None):
        if client.ws is not None and (send_guard is None or send_guard()):
            client.ws.interrupt()


GEMINI_DUPLEX_TRANSPORT_ADAPTER = GeminiDuplexTransportAdapter()
