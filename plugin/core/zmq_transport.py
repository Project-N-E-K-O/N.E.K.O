"""ZeroMQ transport for plugin host ↔ child process communication.

Replaces ``multiprocessing.Queue`` with four ZMQ PUSH/PULL channels:

* **Downlink** (host → child): commands, plugin-to-plugin responses
* **Control uplink** (child → host): size-bounded results, status, and
  plugin-to-plugin requests — message channels are refused on it
* **Message uplink** (child → host): size-bounded individual and batched
  plugin messages
* **Image uplink** (child → host): bounded raw image uploads

Downlink messages are serialised with :mod:`pickle` for compatibility with
existing host commands. Uplink messages, which cross from untrusted plugin code
into the host, use MessagePack so decoding cannot execute plugin-controlled
objects, and carry a per-host token the host checks before acting on them. Both
directions carry a *channel tag* so the receiver can demux.

The image uplink keeps its own framing — JSON metadata plus a separate raw
bytes frame — because re-packing megabytes through MessagePack would buy
nothing. The same token rides inside its metadata frame instead, so every
child → host channel is gated by one credential.

Channel tags
~~~~~~~~~~~~
- ``cmd``   – commands (downlink)
- ``res``   – request/response results (uplink)
- ``sts``   – status updates (uplink)
- ``msg``   — individual messages (message uplink)
- ``msg_batch`` — batched messages (message uplink)
- ``comm``  – plugin-to-plugin requests (uplink)
- ``resp``  – plugin-to-plugin responses (downlink)
"""
from __future__ import annotations

import asyncio
from collections import deque
import concurrent.futures
import math
import json
import os
import pickle
import queue
import secrets
import threading
import time
import weakref
from pathlib import PurePath
from typing import Any, Optional, Tuple

import ormsgpack
import zmq
import zmq.asyncio

from plugin.logging_config import logger

# ── Channel constants ──────────────────────────────────────────────
CH_CMD = "cmd"
CH_RES = "res"
CH_STS = "sts"
CH_MSG = "msg"
CH_MSG_BATCH = "msg_batch"
CH_COMM = "comm"
CH_RESP = "resp"

_LINGER_MS = 1000
# Which channels each child -> host socket is allowed to carry. Each host
# socket decodes with its own set, so a plugin holding the control endpoint
# cannot use it to push message frames around the message plane's own ceiling.
_CONTROL_UPLINK_CHANNELS = frozenset({CH_RES, CH_STS, CH_COMM})
_MESSAGE_UPLINK_CHANNELS = frozenset({CH_MSG, CH_MSG_BATCH})
_UPLINK_CHANNELS = _CONTROL_UPLINK_CHANNELS | _MESSAGE_UPLINK_CHANNELS
_UPLINK_PACK_OPTIONS = (
    ormsgpack.OPT_NON_STR_KEYS
    | ormsgpack.OPT_PASSTHROUGH_TUPLE
    | ormsgpack.OPT_SERIALIZE_NUMPY
    | ormsgpack.OPT_SERIALIZE_PYDANTIC
)

# Unpacking must include OPT_NON_STR_KEYS for symmetry with packing.
#
# This is mandatory: ormsgpack uses extension types for nonstring map keys; decoding without
# this option raises `ValueError: invalid type U16`. A handler returning
# ``{"by_year": {2024: 3}}`` (or bool/float keys) packs successfully but fails
# unpacking. _consume_uplink logs and continues, preventing CH_RES from reaching
# _dispatch_result, so its pending future never resolves and the caller receives
# an unexplained timeout after PLUGIN_TRIGGER_TIMEOUT.
#
# The other three options are packing-only (PASSTHROUGH_TUPLE / SERIALIZE_NUMPY /
# SERIALIZE_PYDANTIC affect serialization only), so only this one is needed here.
_UPLINK_UNPACK_OPTIONS = ormsgpack.OPT_NON_STR_KEYS


def _normalize_uplink_extension(value: object) -> object:
    if isinstance(value, PurePath):
        return str(value)
    raise TypeError(f"unsupported uplink value type: {type(value).__name__}")


def pack_rpc_payload(value: Any) -> bytes:
    """The control protocol's supported value types, shared by its adapters."""
    return ormsgpack.packb(value, default=_normalize_uplink_extension, option=_UPLINK_PACK_OPTIONS)


def unpack_rpc_payload(raw: bytes) -> Any:
    return ormsgpack.unpackb(raw, option=_UPLINK_UNPACK_OPTIONS)


def _result_fault(payload: dict, code: str, message: str) -> dict:
    req_id = payload.get("req_id")
    return {"req_id": req_id if isinstance(req_id, (str, int)) else "unknown", "success": False,
            "data": None, "error": {"code": code, "message": message}}


def _encode_uplink(token: str, channel: str, payload: Any) -> bytes:
    if not token or channel not in _UPLINK_CHANNELS or not isinstance(payload, dict):
        raise TypeError("invalid uplink message")
    try:
        return pack_rpc_payload([token, channel, payload])
    except Exception as exc:
        if channel == CH_RES:
            return pack_rpc_payload([token, channel, _result_fault(payload, "SERIALIZATION_FAILED",
                "Plugin result is not MessagePack-serializable")])
        raise TypeError("uplink payload must be MessagePack-serializable") from exc


def _encode_bounded_uplink(token: str, channel: str, payload: Any) -> bytes:
    data = _encode_uplink(token, channel, payload)
    try:
        _refuse_oversized_uplink_frame(channel, data)
    except ValueError:
        if channel != CH_RES or not isinstance(payload.get("req_id"), str):
            raise
        data = _encode_uplink(token, channel, _result_fault(payload, "RESULT_TOO_LARGE",
            f"Plugin result exceeds control transport limit: {len(data)} > {_control_uplink_max_bytes()} bytes"))
        _refuse_oversized_uplink_frame(channel, data)
    return data


def _decode_uplink(
    raw: bytes,
    *,
    expected_token: str,
    allowed_channels: frozenset,
) -> Tuple[str, dict]:
    try:
        decoded = unpack_rpc_payload(raw)
    except Exception as exc:
        raise ValueError("invalid uplink payload") from exc
    if not isinstance(decoded, list) or len(decoded) != 3:
        raise ValueError("invalid uplink payload")
    supplied_token, channel, payload = decoded
    if (
        not isinstance(supplied_token, str)
        or not expected_token
        or not secrets.compare_digest(
            supplied_token.encode("utf-8"),
            expected_token.encode("utf-8"),
        )
    ):
        raise ValueError("invalid uplink credential")
    if channel not in _UPLINK_CHANNELS or not isinstance(payload, dict):
        raise ValueError("invalid uplink payload")
    if channel not in allowed_channels:
        raise ValueError("invalid uplink channel")
    return channel, payload


_IMAGE_HWM = 8
_IMAGE_MAX_BYTES = 8 * 1024 * 1024
_IMAGE_AUTH_KEY = "_auth"

# ── Uplink frame size ceilings ─────────────────────────────────────
#
# RCVHWM bounds how MANY frames may queue on a PULL socket, never how large one
# frame is. Without a size ceiling the host receives and MessagePack-decodes
# whatever a plugin writes onto the socket, and push_message()'s local size
# check is no defence: a plugin that writes an authenticated frame onto the
# socket directly never runs it. The image uplink has carried MAXMSGSIZE from
# the start; both MessagePack uplinks carry one now too.
#
# The number is derived, not chosen. Downstream, ingest measures each delta
# item against MESSAGE_PLANE_PAYLOAD_MAX_BYTES and drops the whole item when it
# is over, so a payload above that cap cannot survive ingest no matter what the
# transport does with it. One frame here is either a single such payload
# (CH_MSG) or one batch of them (CH_MSG_BATCH), and the batcher flushes at
# PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE items, so the largest frame legitimate
# traffic can produce is batch_size * payload_max. The headroom on top covers
# the msgpack envelope wrapped around those payloads -- the token, the channel
# tag, the "items" array header, tens of bytes in practice -- and is generous
# because the failure mode of a ceiling set too low is silent loss of real
# traffic (see below), while the cost of extra slack is bounded by the same
# per-frame allocation this limit exists to bound. Both settings are host-side,
# so plugin code cannot widen the ceiling by setting an env var.
#
# The control uplink used to borrow that same number. It no longer does, and
# the reason is worth keeping: payload_max * batch_max carries a batch
# multiplier, and the control channel is never batched -- borrowing it handed
# every control frame about 128 MiB, which with this socket's high-water mark
# is not a bound at all. ``_control_uplink_max_bytes`` below now derives its
# own from the widest legitimate CH_RES (tool images + an output allowance +
# envelope); see PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES in plugin/settings.py.
#
# The CH_COMM EXPORT_PUSH that used to justify the borrowed number -- base64 of
# at most EXPORT_INLINE_BINARY_MAX_BYTES, roughly 341 KiB on today's defaults --
# is an order of magnitude below that derivation, so it still clears easily; a
# test pins that. The ceiling, not the channel check, is what bounds the
# per-frame allocation: libzmq has already read the frame into memory by the
# time anything can look at its channel tag.
#
# What this does at runtime, because it is easy to expect the wrong thing:
# libzmq enforces MAXMSGSIZE in the receiving engine, not in the recv() call.
# An oversized frame is discarded there and the offending peer's connection is
# torn down (ZMTP 3.x). recv() does NOT raise, and the host never sees the
# bytes -- so there is no error path to write here. The observable behaviour is
# that the frame simply never arrives, and the child's PUSH socket reconnects
# with whatever it had in flight lost.
_MESSAGE_ENVELOPE_HEADROOM_BYTES = 64 * 1024


def _message_uplink_max_bytes() -> int:
    """Return the byte ceiling for one frame on the message uplink."""
    from plugin.core.child_settings import (
        get_message_plane_payload_max_bytes,
        get_plugin_zmq_message_push_batch_size,
    )

    payload_max = max(1, int(get_message_plane_payload_max_bytes()))
    batch_max = max(1, int(get_plugin_zmq_message_push_batch_size()))
    return payload_max * batch_max + _MESSAGE_ENVELOPE_HEADROOM_BYTES


def _control_uplink_max_bytes() -> int:
    """Return the byte ceiling for one frame on the control uplink.

    NOT the message plane's ceiling any more. That number is
    ``payload_max * batch_max``, and the batch multiplier is definitionally
    wrong for a channel that is never batched -- borrowing it handed every
    control frame about 128 MiB, which together with this socket's 5,000-message
    high-water mark is not a bound at all.

    Its own number instead, derived from the widest legitimate control frame.
    Today that is a CH_RES carrying tool images: at most ``_MAX_TOOL_IMAGES``
    of ``_MAX_TOOL_IMAGE_B64_BYTES`` each. The other candidate, a CH_COMM
    EXPORT_PUSH, is an order of magnitude smaller (~341 KiB base64). A test
    pins the relationship to those tool-image constants, so tightening this
    cannot silently start deleting real tool results -- which is exactly what
    the old comment refused to risk, and why it settled for the wrong number.
    """
    from plugin.core.child_settings import get_plugin_zmq_control_uplink_max_bytes

    return max(1, int(get_plugin_zmq_control_uplink_max_bytes()))


def _refuse_oversized_uplink_frame(channel: str, data: bytes) -> None:
    """Fail loudly here rather than letting the receiving engine drop it.

    libzmq enforces MAXMSGSIZE in the receiver's engine, and an oversized frame
    does not merely get discarded — it takes the offending peer's connection
    with it (see the note above ``_control_uplink_max_bytes``). So a single
    valid-but-large tool result would tear down the plugin's control uplink,
    with nothing on either side saying why.

    The ceiling is a transport fact, not a contract: the SDK places no limit on
    what a tool may return, so this cannot be "the output limit". It is the
    point at which the caller has to be told, instead of the host waiting for a
    result that was destroyed in transit. Callers of ``ChannelSender.put`` all
    log around it, so this surfaces as a named failure with both numbers in it.
    """
    # Handle control channels only. Message-side dropping is intentional and tested; upstream already validates
    # each record against MESSAGE_PLANE_PAYLOAD_MAX_BYTES, making transport's limit the last defense,
    # and the test explicitly requires silent dropping with a live connection. Control frames have neither guarantee:
    # SDK tool output is unbounded and shares one frame with images.
    if channel in _MESSAGE_UPLINK_CHANNELS:
        return
    cap = _control_uplink_max_bytes()
    if len(data) > cap:
        raise ValueError(
            f"uplink frame too large for channel {channel}: "
            f"{len(data)} > {cap} bytes; the receiving socket would drop it "
            "and close the connection"
        )


def _authenticate_image_metadata(
    metadata: dict,
    *,
    expected_token: str,
) -> dict:
    """Strip and verify the uplink token carried by an image metadata frame.

    The image uplink does not go through ``_decode_uplink`` — re-packing
    megabytes of pixels through MessagePack would buy nothing — so the same
    credential check lives here instead. It is the only gate on this socket:
    without it, this would be the one child → host path any local process that
    can guess the port could write to.
    """
    supplied_token = metadata.pop(_IMAGE_AUTH_KEY, None)
    if (
        not isinstance(supplied_token, str)
        or not expected_token
        or not secrets.compare_digest(
            supplied_token.encode("utf-8"),
            expected_token.encode("utf-8"),
        )
    ):
        raise ValueError("invalid image uplink credential")
    return metadata


# ═══════════════════════════════════════════════════════════════════
# Host-side transport (runs in the user_plugin_server process)
# ═══════════════════════════════════════════════════════════════════

_IMG_LOCK_SHUTDOWN_WAIT_S = 2.0

# Time to await exit after abandoning drain, sufficient only for the current send, not another drain budget.
_BATCHER_ABANDON_JOIN_S = 1.0

# send_uplink_nowait send-lock timeout: enough to yield to one in-flight send, not a queueing budget.
_UPLINK_NOWAIT_LOCK_WAIT_S = 0.05

# Wait for the uplink send lock before closing; if unavailable, ctx.term() interrupts its owner,
# which closes the socket itself. This value allows scheduling margin, not draining time.
_UPLINK_CLOSE_LOCK_WAIT_S = 2.0


# Each host has an uplink token (HostTransport.__init__) stored in state.plugin_hosts.
# Plugins start through bare multiprocessing.Process, using fork on POSIX. When plugin B starts,
# its child inherits the full table, including A's HostTransport,
# token, and downlink/uplink endpoints. B can construct ChildTransport with A's
# credentials and send valid CH_RES/CH_STS/CH_COMM to A's socket, where
# they appear to originate from A, bypassing this branch's new per-host authentication.
#
# plane_bridge's ingest token has a similar hook, but recasts only its own module variable;
# per-host tokens in shared state need separate erasure here.
#
# Defense in depth, not a boundary: token bytes remain in the child's forked heap,
# accessible to a malicious plugin inspecting its own memory. The structural solution is avoiding fork
# through spawn/forkserver. Windows already uses spawn, so plugin code already supports
# it; that performance-affecting architecture change is outside this scope.
# Track transports before credentials are minted, including hosts still starting.
# Weak references do not extend socket lifetimes. The child hook runs without
# inherited locks; only its surviving thread can mutate this registry.
class _ThreadSafeWeakSet(weakref.WeakSet):
    """WeakSet with a reentrant lock protecting concurrent mutations and snapshots."""

    def __init__(self, lock: threading.RLock | None = None, data: Any = None) -> None:
        self._lock: threading.RLock = lock if lock is not None else threading.RLock()
        super().__init__(data)

    def reset_lock_after_fork(self, lock: threading.RLock | None = None) -> None:
        """Install a fresh lock in a fork child and clear orphaned iteration guards."""
        self._lock = lock if lock is not None else threading.RLock()
        with self._lock:
            # A parent thread mid-iteration never runs _IterationGuard.__exit__ in the child;
            # clear orphaned guards so future GC removals commit instead of piling up.
            self._iterating.clear()
            if self._pending_removals:
                self._commit_removals()

    def add(self, item: Any) -> None:
        with self._lock:
            super().add(item)

    def discard(self, item: Any) -> None:
        with self._lock:
            super().discard(item)

    def remove(self, item: Any) -> None:
        with self._lock:
            super().remove(item)

    def update(self, other: Any) -> None:
        with self._lock:
            super().update(other)

    def clear(self) -> None:
        with self._lock:
            super().clear()

    def __contains__(self, item: object) -> bool:
        with self._lock:
            return super().__contains__(item)

    def __len__(self) -> int:
        with self._lock:
            return super().__len__()

    def __iter__(self) -> Any:
        with self._lock:
            snapshot = tuple(super().__iter__())
        return iter(snapshot)


_HOST_TRANSPORTS_LOCK = threading.RLock()
_HOST_TRANSPORTS: weakref.WeakSet[HostTransport] = _ThreadSafeWeakSet(_HOST_TRANSPORTS_LOCK)


def _scrub_inherited_transport_credentials() -> None:
    global _HOST_TRANSPORTS_LOCK
    # Reinitialize the lock in the fork child without acquiring a potentially held parent lock.
    _HOST_TRANSPORTS_LOCK = threading.RLock()
    reset_lock = getattr(_HOST_TRANSPORTS, "reset_lock_after_fork", None)
    if callable(reset_lock):
        reset_lock(_HOST_TRANSPORTS_LOCK)
    for transport in tuple(_HOST_TRANSPORTS):
        transport.clear_inherited_credentials()
    _HOST_TRANSPORTS.clear()


_TRANSPORT_CREDENTIAL_FORK_HOOK_REGISTERED = False
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_scrub_inherited_transport_credentials)
    _TRANSPORT_CREDENTIAL_FORK_HOOK_REGISTERED = True


# Limits apply only to new bounded RPC results and BUS_CHANGE observations.
_DOWNLINK_FRAME_MAX = 2 * 1024 * 1024
_DOWNLINK_HOST_BYTES = 8 * 1024 * 1024
_DOWNLINK_GLOBAL_BYTES = 32 * 1024 * 1024
_DOWNLINK_HOST_ITEMS = 128
_DOWNLINK_GLOBAL_ITEMS = 1024
_DOWNLINK_TREE_NODES = 250_000
_DOWNLINK_TREE_DEPTH = 32
_downlink_credit_lock = threading.Lock()
_downlink_state_init_lock = threading.Lock()
_downlink_global_bytes = 0
_downlink_global_items = 0


class DownlinkCapacityError(RuntimeError):
    """A bounded response cannot be accepted by the shared downlink."""


def validate_bounded_downlink(value: Any) -> None:
    """Bound work before first serialization, rejecting non-JSON trees."""
    stack = [(value, 0)]
    nodes = 0
    size = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > _DOWNLINK_TREE_NODES or depth > _DOWNLINK_TREE_DEPTH:
            raise DownlinkCapacityError("Downlink value exceeds structural limit")
        if item is None or isinstance(item, bool):
            size += 5
        elif isinstance(item, int):
            if item.bit_length() > 1024:
                raise DownlinkCapacityError("Downlink integer exceeds limit")
            size += len(str(item))
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise DownlinkCapacityError("Downlink number is not finite")
            size += 32
        elif isinstance(item, str):
            if len(item) > _DOWNLINK_FRAME_MAX:
                raise DownlinkCapacityError("Downlink value exceeds frame limit")
            # Both wire encodings carry UTF-8 strings without JSON escaping.
            # Count in C; scanning every character here would stall the receive
            # loop before STOP can even reach the priority queue.
            size += len(item.encode('utf-8')) + 5
        elif isinstance(item, (list, tuple)):
            size += 2 + len(item)
            if len(item) > _DOWNLINK_TREE_NODES - nodes:
                raise DownlinkCapacityError("Downlink value exceeds structural limit")
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, dict):
            size += 2 + 2 * len(item)
            if len(item) * 2 > _DOWNLINK_TREE_NODES - nodes:
                raise DownlinkCapacityError("Downlink value exceeds structural limit")
            for key, child in item.items():
                if not isinstance(key, str):
                    raise DownlinkCapacityError("Downlink key is not a string")
                stack.append((key, depth + 1))
                stack.append((child, depth + 1))
        else:
            raise DownlinkCapacityError("Downlink value is not a JSON tree")
        if size > _DOWNLINK_FRAME_MAX:
            raise DownlinkCapacityError("Downlink value exceeds frame limit")


class HostTransport:
    """Async ZMQ transport for the host (main-process) side.

    Create in ``PluginHost.__init__`` — sockets are bound immediately so that
    the endpoint strings are available for the child process args.

    All public send/recv methods are *coroutines* and must be called from the
    event loop.
    """

    # Class-level defaults keep unit tests that build HostTransport via
    # ``__new__`` (populating only the fields they exercise) compatible with
    # lifecycle/state guards added in ``__init__``.
    _closed: bool = False
    _sockets_closed: bool = False
    _pending_closing: bool = False
    _pending_closed: bool = False
    _downlink_state_lock: threading.Lock | None = None
    _pending_close_future: concurrent.futures.Future[None] | None = None

    def __init__(self) -> None:
        with _HOST_TRANSPORTS_LOCK:
            _HOST_TRANSPORTS.add(self)
        self._ctx = zmq.asyncio.Context()
        self._uplink_token = secrets.token_urlsafe(32)

        # Downlink: host → child (PUSH/PULL)
        self._dl_sock = self._ctx.socket(zmq.PUSH)
        self._dl_sock.setsockopt(zmq.LINGER, _LINGER_MS)
        # A small host-side pipe keeps unsent frames in the application queue,
        # where credits, eviction and STOP-before-bulk apply. It bounds only
        # this side: the child's PULL keeps the default RCVHWM (1000 frames),
        # so up to that many accepted frames can still sit ahead of STOP.
        self._dl_sock.setsockopt(zmq.SNDHWM, 8)
        self._dl_sock.bind("tcp://127.0.0.1:*")
        self.downlink_endpoint: str = self._dl_sock.getsockopt(zmq.LAST_ENDPOINT).decode()

        # Uplink: child → host (PUSH/PULL)
        self._ul_sock = self._ctx.socket(zmq.PULL)
        self._ul_sock.setsockopt(zmq.LINGER, 0)
        self._ul_sock.setsockopt(zmq.RCVHWM, 5000)
        # RCVHWM above is a frame count; this is the frame size. recv() below
        # refuses CH_MSG/CH_MSG_BATCH on this socket, but that refusal cannot
        # bound memory on its own: libzmq has already allocated the frame by
        # the time the channel tag can be read, so without a ceiling a plugin
        # could aim an arbitrarily large batch at the control endpoint and the
        # host would pay for it before rejecting it. See
        # _control_uplink_max_bytes for where the number comes from, and the
        # note above it for what libzmq does with a frame over it (drops the
        # frame AND the peer, silently -- recv never raises).
        self._ul_sock.setsockopt(zmq.MAXMSGSIZE, _control_uplink_max_bytes())
        self._ul_sock.bind("tcp://127.0.0.1:*")
        self.uplink_endpoint: str = self._ul_sock.getsockopt(zmq.LAST_ENDPOINT).decode()

        # Message uplink: physically separate plugin traffic from lifecycle,
        # tool, and status responses so slow message routing cannot create
        # head-of-line blocking on the control uplink.
        self._msg_sock = self._ctx.socket(zmq.PULL)
        self._msg_sock.setsockopt(zmq.LINGER, 0)
        self._msg_sock.setsockopt(zmq.RCVHWM, 5000)
        # RCVHWM above is a frame count; this is the frame size. See
        # _message_uplink_max_bytes for how the bound is derived and what
        # libzmq does with a frame that exceeds it (it drops the frame and
        # drops the peer -- recv never raises).
        self._msg_sock.setsockopt(zmq.MAXMSGSIZE, _message_uplink_max_bytes())
        self._msg_sock.bind("tcp://127.0.0.1:*")
        self.message_uplink_endpoint: str = self._msg_sock.getsockopt(
            zmq.LAST_ENDPOINT
        ).decode()

        # Bulk image uplink: isolated from status/result/control traffic so a
        # full media queue cannot head-of-line block the plugin control plane.
        self._img_sock = self._ctx.socket(zmq.PULL)
        self._img_sock.setsockopt(zmq.LINGER, 0)
        self._img_sock.setsockopt(zmq.RCVHWM, _IMAGE_HWM)
        self._img_sock.setsockopt(zmq.MAXMSGSIZE, _IMAGE_MAX_BYTES)
        self._img_sock.bind("tcp://127.0.0.1:*")
        self.image_uplink_endpoint: str = self._img_sock.getsockopt(zmq.LAST_ENDPOINT).decode()
        self.video_socket = self._ctx.socket(zmq.REP)
        self.video_socket.setsockopt(zmq.LINGER, 0)
        self.video_socket.setsockopt(zmq.RCVHWM, 2)
        self.video_socket.setsockopt(zmq.MAXMSGSIZE, 512 * 1024 + 256)
        self.video_socket.bind("tcp://127.0.0.1:*")
        self.video_endpoint = self.video_socket.getsockopt_string(zmq.LAST_ENDPOINT)

        self._closed = False
        self._sockets_closed = False
        self._pending_closing = False
        self._pending_closed = False
        self._downlink_state_lock = threading.Lock()
        self._pending_close_future: concurrent.futures.Future[None] | None = None
        self._downlink_priority = deque()
        self._downlink_bulk = deque()
        self._downlink_bytes = 0
        self._downlink_items = 0
        self._downlink_drain_task = None
        self._downlink_owner_loop = None

    def clear_inherited_credentials(self) -> None:
        """Erase this transport's copied credential in a forked child."""
        self._uplink_token = ""

    @property
    def uplink_token(self) -> str:
        return self._uplink_token

    # ── send helpers ─────────────────────────────────────────────

    async def send_command(self, msg: dict) -> None:
        """Send commands, giving unsent lifecycle traffic priority over bulk."""
        bounded = msg.get("type") == "BUS_CHANGE" and msg.get("bus") == "conversations"
        await self._enqueue_downlink(CH_CMD, msg, bounded=bounded)

    async def send_response(self, msg: dict, *, bounded: bool = False) -> None:
        await self._enqueue_downlink(CH_RESP, msg, bounded=bounded)

    @property
    def _resources_closed(self) -> bool:
        return self._sockets_closed and self._pending_closed

    def _get_downlink_state_lock(self) -> threading.Lock:
        lock = self._downlink_state_lock
        if lock is None:
            with _downlink_state_init_lock:
                lock = self._downlink_state_lock
                if lock is None:
                    lock = threading.Lock()
                    self._downlink_state_lock = lock
        return lock

    def _release_downlink(self, item) -> None:
        global _downlink_global_bytes, _downlink_global_items
        if not item['bounded']:
            return
        size = len(item['frame'])
        with _downlink_credit_lock:
            if item['released']:
                return
            item['released'] = True
            self._downlink_bytes -= size
            self._downlink_items -= 1
            _downlink_global_bytes -= size
            _downlink_global_items -= 1

    async def _enqueue_downlink(self, channel: str, msg: dict, *, bounded: bool) -> None:
        global _downlink_global_bytes, _downlink_global_items
        if self._closed:
            raise RuntimeError("Downlink is closed")
        if bounded:
            validate_bounded_downlink(msg)
        frame = pickle.dumps((channel, msg))
        if bounded and len(frame) > _DOWNLINK_FRAME_MAX:
            raise DownlinkCapacityError("Downlink frame exceeds limit")
        loop = asyncio.get_running_loop()
        if self._downlink_owner_loop is None or (
            self._downlink_owner_loop.is_closed() and
            not self._downlink_priority and not self._downlink_bulk
        ):
            self._downlink_owner_loop = loop
        elif self._downlink_owner_loop is not loop:
            raise RuntimeError("Downlink is bound to another event loop")
        future = loop.create_future()
        observation = channel == CH_CMD and msg.get("type") == "BUS_CHANGE"
        item = {'frame': frame, 'future': future, 'bounded': bounded,
                'observation': observation, 'released': False, 'sending': False}
        if bounded:
            while True:
                with _downlink_credit_lock:
                    available = not (
                        self._downlink_bytes + len(frame) > _DOWNLINK_HOST_BYTES or
                        self._downlink_items >= _DOWNLINK_HOST_ITEMS or
                        _downlink_global_bytes + len(frame) > _DOWNLINK_GLOBAL_BYTES or
                        _downlink_global_items >= _DOWNLINK_GLOBAL_ITEMS
                    )
                    if available:
                        self._downlink_bytes += len(frame)
                        self._downlink_items += 1
                        _downlink_global_bytes += len(frame)
                        _downlink_global_items += 1
                if available:
                    break
                # Observations are best effort: evict the oldest unsent local
                # observation, never a request result. Its caller sees failure
                # and can invalidate the affected view.
                old = next((entry for entry in self._downlink_bulk
                            if entry['observation'] and not entry['sending']), None) if observation else None
                if old is None:
                    raise DownlinkCapacityError("Downlink capacity exhausted")
                self._downlink_bulk.remove(old)
                self._release_downlink(old)
                if not old['future'].done():
                    old['future'].set_exception(DownlinkCapacityError("Observation evicted"))
        queue = self._downlink_bulk if bounded else self._downlink_priority
        with self._get_downlink_state_lock():
            if self._closed:
                self._release_downlink(item)
                raise RuntimeError("Downlink is closed")
            queue.append(item)
            if self._downlink_drain_task is None or self._downlink_drain_task.done():
                self._downlink_drain_task = asyncio.create_task(self._drain_downlink())
        try:
            await future
        finally:
            if not future.done():
                future.cancel()
            # Cancelled senders immediately give their credits back. The drain
            # skips their entries before touching the socket.
            if future.cancelled() and not item['sending']:
                try:
                    queue.remove(item)
                except ValueError:
                    pass
                self._release_downlink(item)

    async def _drain_downlink(self) -> None:
        try:
            while self._downlink_priority or self._downlink_bulk:
                queue = self._downlink_priority if self._downlink_priority else self._downlink_bulk
                item = queue[0]
                future = item['future']
                if future.done():
                    queue.popleft()
                    self._release_downlink(item)
                    continue
                try:
                    item['sending'] = True
                    await self._dl_sock.send(item['frame'], flags=zmq.DONTWAIT)
                except zmq.Again:
                    item['sending'] = False
                    # Never hold an awaited socket send: reselect priority after
                    # a short yield, so a blocked bulk frame cannot pin STOP.
                    await asyncio.sleep(0.005)
                    continue
                except Exception as exc:
                    item['sending'] = False
                    if item in queue:
                        queue.remove(item)
                    self._release_downlink(item)
                    if not future.done():
                        future.set_exception(exc)
                else:
                    item['sending'] = False
                    if item in queue:
                        queue.remove(item)
                    self._release_downlink(item)
                    if not future.done():
                        future.set_result(None)
        finally:
            self._downlink_drain_task = None

    # ── recv helper ──────────────────────────────────────────────

    async def recv(self, timeout_ms: int = 1000) -> Optional[Tuple[str, dict]]:
        """Receive one ``(channel, payload)`` from the control uplink.

        Returns *None* on timeout. Message channels are refused here: they have
        their own socket with its own ceiling, and accepting them on this one
        would let a plugin route message traffic around that ceiling.
        """
        if await self._ul_sock.poll(timeout=timeout_ms):
            raw = await self._ul_sock.recv()
            return _decode_uplink(
                raw,
                expected_token=self._uplink_token,
                allowed_channels=_CONTROL_UPLINK_CHANNELS,
            )
        return None

    async def recv_message(
        self,
        timeout_ms: int = 1000,
    ) -> Optional[Tuple[str, dict]]:
        """Receive one authenticated message or message batch."""
        if await self._msg_sock.poll(timeout=timeout_ms):
            raw = await self._msg_sock.recv()
            return _decode_uplink(
                raw,
                expected_token=self._uplink_token,
                allowed_channels=_MESSAGE_UPLINK_CHANNELS,
            )
        return None

    async def recv_image(self, timeout_ms: int = 1000) -> Optional[Tuple[dict, bytes]]:
        """Receive one metadata/raw-bytes upload from the isolated media socket."""
        if await self._img_sock.poll(timeout=timeout_ms):
            frames = await self._img_sock.recv_multipart()
            if len(frames) != 2:
                raise ValueError("image upload must contain metadata and data frames")
            try:
                metadata = json.loads(frames[0].decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("image upload metadata must be valid JSON") from exc
            if not isinstance(metadata, dict):
                raise TypeError("image upload metadata must be a dict")
            if not all(isinstance(key, str) for key in metadata):
                raise TypeError("image upload metadata keys must be strings")
            metadata = _authenticate_image_metadata(
                metadata,
                expected_token=self._uplink_token,
            )
            return metadata, bytes(frames[1])
        return None

    # ── lifecycle ────────────────────────────────────────────────

    def close(self) -> None:
        state_lock = self._get_downlink_state_lock()
        with state_lock:
            self._closed = True
            if self._sockets_closed and self._pending_closed:
                return
            drain_task = self._downlink_drain_task
            has_pending = bool(
                self._downlink_priority
                or self._downlink_bulk
                or (drain_task is not None and not drain_task.done())
            )
            if not has_pending and not self._pending_closing:
                self._pending_closed = True
                if self._pending_close_future is not None and not self._pending_close_future.done():
                    self._pending_close_future.set_result(None)
            elif self._pending_closing and (
                self._pending_close_future is None or self._pending_close_future.done()
            ):
                self._pending_close_future = concurrent.futures.Future()

        def close_pending() -> None:
            with state_lock:
                if self._pending_closed or self._pending_closing:
                    return
                self._pending_closing = True
                task = self._downlink_drain_task
                items = list(self._downlink_priority) + list(self._downlink_bulk)
                self._downlink_priority.clear()
                self._downlink_bulk.clear()
                pending_fut = self._pending_close_future
            completed = False
            idx = 0
            try:
                if task is not None and not task.done():
                    try:
                        task.cancel()
                    except RuntimeError:
                        pass
                for idx, item in enumerate(items):
                    self._release_downlink(item)
                    if not item['future'].done():
                        try:
                            item['future'].set_exception(RuntimeError("Downlink is closed"))
                        except RuntimeError:
                            pass
                completed = True
            finally:
                with state_lock:
                    self._pending_closing = False
                    if completed:
                        self._pending_closed = True
                    else:
                        for leftover in items[idx:]:
                            if not leftover.get("released") or not leftover["future"].done():
                                target_q = (
                                    self._downlink_bulk
                                    if leftover.get("bounded")
                                    else self._downlink_priority
                                )
                                target_q.append(leftover)
                    pending_fut = self._pending_close_future or pending_fut
                if completed and pending_fut is not None and not pending_fut.done():
                    pending_fut.set_result(None)

        owner = self._downlink_owner_loop
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        scheduled_on_owner = False
        pending_cf: concurrent.futures.Future[None] | None = None
        try:
            if not self._pending_closed:
                if owner is not None and owner is not current and owner.is_running():
                    with state_lock:
                        if not self._pending_closed:
                            if self._pending_close_future is None or self._pending_close_future.done():
                                self._pending_close_future = concurrent.futures.Future()
                            pending_cf = self._pending_close_future
                    if pending_cf is not None:
                        try:
                            owner.call_soon_threadsafe(close_pending)
                            scheduled_on_owner = True
                        except RuntimeError:
                            close_pending()
                else:
                    close_pending()
        finally:
            if not self._sockets_closed:
                sockets_closed = True
                for sock in (
                    getattr(self, "_dl_sock", None),
                    getattr(self, "_ul_sock", None),
                    getattr(self, "_msg_sock", None),
                    getattr(self, "_img_sock", None),
                    getattr(self, "video_socket", None),
                ):
                    if sock is None or getattr(sock, "closed", False):
                        continue
                    try:
                        sock.close(linger=0)
                    except Exception:
                        sockets_closed = False
                ctx = getattr(self, "_ctx", None)
                if sockets_closed and ctx is not None and not getattr(ctx, "closed", False):
                    try:
                        ctx.term()
                    except Exception:
                        sockets_closed = False
                if sockets_closed:
                    self._sockets_closed = True
            if scheduled_on_owner and not self._pending_closed:
                if current is None and pending_cf is not None:
                    try:
                        pending_cf.result(timeout=0.05)
                    except Exception:
                        pass
                if not self._pending_closed and (owner is None or not owner.is_running()):
                    close_pending()

    async def _await_pending_close(self, *, timeout: float = 1.0) -> None:
        """Await cross-loop downlink cleanup without blocking the caller event loop."""
        if self._pending_closed:
            return
        pending_cf = self._pending_close_future
        owner = self._downlink_owner_loop
        if pending_cf is not None and not pending_cf.done():
            try:
                await asyncio.wait_for(
                    asyncio.wrap_future(pending_cf),
                    timeout=max(0.05, float(timeout)),
                )
            except (asyncio.TimeoutError, TimeoutError):
                pass
        if not self._pending_closed and (owner is None or not owner.is_running()):
            self.close()


# ═══════════════════════════════════════════════════════════════════
# Child-side transport (runs in the plugin child process)
# ═══════════════════════════════════════════════════════════════════

class ChildTransport:
    """Transport for the child (plugin-process) side.

    * **Downlink receive** uses ``zmq.asyncio`` for native ``await``.
    * **Uplink sends** use regular ``zmq.PUSH`` sockets guarded by
      :class:`threading.Lock` instances so that timer threads can safely call
      ``channel_sender(...).put_nowait(...)`` without conflicting with the
      event-loop thread.
    """

    def __init__(
        self,
        downlink_endpoint: str,
        uplink_endpoint: str,
        uplink_token: str,
        *,
        message_uplink_endpoint: str,
        image_uplink_endpoint: str | None = None,
        video_endpoint: str | None = None,
        sync_ctx: zmq.Context | None = None,
        async_ctx: zmq.asyncio.Context | None = None,
    ) -> None:
        # Sync context — used for the uplink PUSH socket (thread-safe via lock)
        self._owns_sync_ctx = sync_ctx is None
        self._sync_ctx = sync_ctx if sync_ctx is not None else zmq.Context()

        self._ul_sock = self._sync_ctx.socket(zmq.PUSH)
        self._ul_sock.setsockopt(zmq.LINGER, _LINGER_MS)
        self._ul_sock.setsockopt(zmq.SNDHWM, 5000)
        self._ul_sock.connect(uplink_endpoint)
        self._ul_lock = threading.Lock()

        self._msg_sock = self._sync_ctx.socket(zmq.PUSH)
        self._msg_sock.setsockopt(zmq.LINGER, _LINGER_MS)
        self._msg_sock.setsockopt(zmq.SNDHWM, 5000)
        self._msg_sock.connect(message_uplink_endpoint)
        self._msg_lock = threading.Lock()
        self._message_batcher = None
        self._message_batcher_init_lock = threading.Lock()

        # Async context — used for the downlink PULL socket (event-loop only)
        self._owns_async_ctx = async_ctx is None
        self._async_ctx = async_ctx if async_ctx is not None else zmq.asyncio.Context()
        self._dl_sock = self._async_ctx.socket(zmq.PULL)
        self._dl_sock.setsockopt(zmq.LINGER, 0)
        self._dl_sock.connect(downlink_endpoint)

        self._img_sock: Any | None = None
        self._img_lock = threading.Lock()
        if image_uplink_endpoint:
            self._img_sock = self._sync_ctx.socket(zmq.PUSH)
            self._img_sock.setsockopt(zmq.LINGER, 0)
            self._img_sock.setsockopt(zmq.SNDHWM, _IMAGE_HWM)
            self._img_sock.connect(image_uplink_endpoint)

        self._downlink_endpoint = downlink_endpoint
        self._uplink_endpoint = uplink_endpoint
        self._message_uplink_endpoint = message_uplink_endpoint
        self._uplink_token = uplink_token
        self.video_endpoint = video_endpoint
        self._video_busy = threading.Lock()
        self._video_upload: asyncio.Task | None = None
        self._closed = False

    # ── downlink (async, event-loop only) ────────────────────────

    async def recv_downlink(self, timeout_ms: int = 1000) -> Optional[Tuple[str, dict]]:
        """Receive ``(channel, payload)`` from the downlink, or *None* on timeout."""
        if await self._dl_sock.poll(timeout=timeout_ms):
            raw = await self._dl_sock.recv()
            return pickle.loads(raw)  # type: ignore[return-value]
        return None

    async def send_video(self, data: Any, timeout: float, *, mime: str = "video/mp4") -> dict:
        if not self._video_busy.acquire(blocking=False):
            raise RuntimeError("video upload already pending")
        try:
            self._video_upload = asyncio.create_task(self._send_video(data, timeout, mime))
            return await self._video_upload
        except asyncio.CancelledError:
            if self._closed and not asyncio.current_task().cancelling():
                raise RuntimeError("video transport closed during upload") from None
            raise
        finally:
            self._video_upload = None
            self._video_busy.release()

    async def _send_video(self, data: Any, timeout: float, mime: str) -> dict:
        from plugin.core.media_io import _run_file_operation
        from plugin.sdk.shared.core.media import MAX_VIDEO_BYTES, VIDEO_CHUNK, VIDEO_INPUTS, VIDEO_TYPES

        if self._closed or not self.video_endpoint:
            raise RuntimeError("video transport unavailable")
        async with asyncio.timeout(timeout):
            if isinstance(data, bytes):
                size = len(data)
            else:
                size = await _run_file_operation(data.seek, 0, 2)
                await _run_file_operation(data.seek, 0)
            if not 0 < size <= MAX_VIDEO_BYTES:
                raise ValueError("video must be between 1 byte and 512 MiB")
            format_id = bytes([VIDEO_INPUTS.index(mime)])
            request_key = secrets.token_bytes(16)
            prefix = self._uplink_token.encode() + b":" + request_key
            with zmq.asyncio.Context.instance().socket(zmq.REQ) as sock:
                sock.setsockopt(zmq.LINGER, 0)
                sock.setsockopt(zmq.MAXMSGSIZE, 512)
                sock.connect(self.video_endpoint)
                for offset in range(0, size, VIDEO_CHUNK):
                    if self._closed:
                        raise RuntimeError("video transport closed during upload")
                    header = offset.to_bytes(4) + size.to_bytes(4)
                    count = min(VIDEO_CHUNK, size - offset)
                    chunk = (data[offset:offset + count] if isinstance(data, bytes)
                             else await _run_file_operation(data.read, count))
                    if len(chunk) != count:
                        raise ValueError("video changed during upload")
                    await sock.send(prefix + header + format_id + chunk)
                    reply = await sock.recv()
                    if self._closed:
                        raise RuntimeError("video transport closed during upload")
                    if reply.startswith(b"error:"):
                        raise RuntimeError(reply[6:].decode("ascii", "replace"))
                    if reply == b"error":
                        raise RuntimeError("video rejected or upload busy")
                if len(reply) != 65 or reply[0] >= len(VIDEO_TYPES):
                    raise RuntimeError("invalid video response")
                mime = VIDEO_TYPES[reply[0]]
                token = reply[1:].decode("ascii")
                if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
                    raise RuntimeError("invalid video response")
                await sock.send(prefix + b"\xff")
                if await sock.recv() != b"ok":
                    raise RuntimeError("video upload was not committed")
                return {"type": "video", "mime": mime, "url": f"/media/video/{token}"}

    async def send_image(
        self,
        request_id: str,
        *,
        mime: str,
        data: bytes,
        timeout: float,
    ) -> None:
        """Send raw image bytes without using the shared control uplink."""
        if self._img_sock is None:
            raise RuntimeError("image transport is not configured")
        payload = bytes(data)
        if len(payload) > _IMAGE_MAX_BYTES:
            raise ValueError(
                f"image payload exceeds the {_IMAGE_MAX_BYTES} byte transport limit"
            )
        metadata = json.dumps(
            {
                "type": "IMAGE_UPLOAD",
                "request_id": str(request_id),
                "mime": str(mime),
                # Same credential the MessagePack uplinks carry, in the frame
                # the host already parses: one answer to "who is allowed to
                # write into the host" across all uplinks.
                _IMAGE_AUTH_KEY: self._uplink_token,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        await asyncio.to_thread(
            self._send_image_sync,
            metadata,
            payload,
            timeout,
        )

    def _send_image_sync(
        self,
        metadata: bytes,
        payload: bytes,
        timeout: float,
    ) -> None:
        """Bound one image send while serialising access across plugin threads."""
        if timeout <= 0:
            raise ValueError("image transport timeout must be positive")
        started_at = time.monotonic()
        if not self._img_lock.acquire(timeout=timeout):
            raise TimeoutError(f"image transport send timed out after {timeout}s")
        try:
            if self._closed or self._img_sock is None:
                raise RuntimeError("image transport is closed")
            remaining = timeout - (time.monotonic() - started_at)
            if remaining <= 0 or not self._img_sock.poll(
                timeout=max(1, int(remaining * 1000)),
                flags=zmq.POLLOUT,
            ):
                raise TimeoutError(f"image transport send timed out after {timeout}s")
            try:
                self._img_sock.send_multipart([metadata, payload], flags=zmq.NOBLOCK)
            except zmq.Again:
                raise TimeoutError(
                    f"image transport send timed out after {timeout}s"
                ) from None
        finally:
            # If a shutdown started while this send held the lock, the sender
            # is the last thread that will touch the socket, so the sender
            # closes it. libzmq sockets are not thread safe: closing one from
            # another thread while a send or poll is in progress is undefined
            # behaviour, not merely impolite (CodeRabbit).
            if self._closed:
                self._close_img_sock_locked()
            self._img_lock.release()

    # ── uplink (thread-safe, any thread) ─────────────────────────

    def send_uplink(self, channel: str, msg: Any, *, timeout: float = 10.0) -> None:
        """Thread-safe bounded send on the uplink.

        ``timeout`` used to be accepted and ignored: the send was a plain
        blocking ``sock.send``, so a host that stopped draining (or a socket
        sitting at its 5,000-message HWM) wedged the calling thread for good.
        That is the plugin event loop, and it is what a bounded shutdown waits
        on.

        It also held ``lock`` the whole time, which is what made
        ``send_uplink_nowait`` — the "non-blocking" one — block. Bounding this
        bounds that.

        Raises ``queue.Full`` when it cannot deliver in time; the context's
        backpressure handling classifies that as a full uplink.
        """
        data = _encode_bounded_uplink(self._uplink_token, channel, msg)
        sock, lock = self._uplink_socket(channel)
        budget = max(0.0, float(timeout))
        deadline = time.monotonic() + budget
        if budget > 0:
            acquired = lock.acquire(timeout=budget)
        else:
            acquired = lock.acquire(blocking=False)
        if not acquired:
            raise queue.Full(f"uplink busy: {channel}")
        try:
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            # poll before NOBLOCK rather than a plain send: the wait has to be
            # interruptible by the deadline, and it must happen under the lock
            # because libzmq sockets are not thread safe.
            if not sock.poll(remaining_ms, zmq.POLLOUT):
                raise queue.Full(f"uplink not writable within {budget}s: {channel}")
            sock.send(data, zmq.NOBLOCK)
        finally:
            # During shutdown this thread is the final socket user and must close it, following
            # the same rule as _send_image_sync's finally.
            if self._closed:
                self._close_uplink_sock_locked(sock)
            lock.release()

    def send_uplink_nowait(self, channel: str, msg: Any) -> None:
        """Thread-safe non-blocking send on the uplink.

        The lock wait is capped rather than removed. Dropping on the first
        contended microsecond would lose messages that today only ever wait for
        one in-flight send; blocking on it without a cap is what made this
        method's name a lie while a bounded ``send_uplink`` held the lock.
        """
        data = _encode_bounded_uplink(self._uplink_token, channel, msg)
        sock, lock = self._uplink_socket(channel)
        if not lock.acquire(timeout=_UPLINK_NOWAIT_LOCK_WAIT_S):
            raise queue.Full(f"uplink busy: {channel}")
        try:
            sock.send(data, zmq.NOBLOCK)
        finally:
            if self._closed:
                self._close_uplink_sock_locked(sock)
            lock.release()

    def _uplink_socket(self, channel: str):
        if channel in _MESSAGE_UPLINK_CHANNELS:
            return self._msg_sock, self._msg_lock
        return self._ul_sock, self._ul_lock

    def send_fast_message_nowait(self, msg: Any) -> None:
        if self._closed:
            raise RuntimeError("plugin transport is closed")
        batcher = self._message_batcher
        if batcher is None:
            with self._message_batcher_init_lock:
                if self._closed:
                    raise RuntimeError("plugin transport is closed")
                batcher = self._message_batcher
                if batcher is None:
                    from plugin.core.child_settings import (
                        get_message_plane_push_batcher_enqueue_timeout_seconds,
                        get_message_plane_push_batcher_max_queue,
                        get_message_plane_push_batcher_reject_ratio,
                        get_plugin_zmq_message_push_batch_size,
                        get_plugin_zmq_message_push_flush_interval_ms,
                    )

                    batcher = _AuthenticatedMessageBatcher(
                        self,
                        batch_size=get_plugin_zmq_message_push_batch_size(),
                        flush_interval_ms=get_plugin_zmq_message_push_flush_interval_ms(),
                        max_queue=get_message_plane_push_batcher_max_queue(),
                        reject_ratio=get_message_plane_push_batcher_reject_ratio(),
                        enqueue_timeout_s=(
                            get_message_plane_push_batcher_enqueue_timeout_seconds()
                        ),
                    )
                    batcher.start()
                    self._message_batcher = batcher
        batcher.enqueue(msg)

    # ── channel senders ──────────────────────────────────────────

    def channel_sender(self, channel: str) -> "ChannelSender":
        """Return a :class:`ChannelSender` bound to *channel*."""
        if channel == CH_MSG:
            return MessageChannelSender(self, channel)
        return ChannelSender(self, channel)

    # ── lifecycle ────────────────────────────────────────────────

    def _close_uplink_sock_locked(self, sock: Any) -> None:
        """Close one uplink socket. Callers decide whether they hold its lock."""
        if sock is not None:
            try:
                sock.close(linger=0)
            except Exception:
                pass

    def _close_img_sock_locked(self) -> None:
        """Close the media socket. Callers decide whether they hold _img_lock."""
        if self._img_sock is not None:
            try:
                self._img_sock.close(linger=0)
            except Exception:
                pass

    def close(self) -> None:
        # getattr guards throughout: unit tests build this object with
        # ``__new__`` and populate only the members they exercise, so close()
        # must not assume every field the real ``__init__`` sets.
        batcher_init_lock = getattr(self, "_message_batcher_init_lock", None)
        if batcher_init_lock is None:
            batcher_init_lock = threading.Lock()
        with batcher_init_lock:
            if self._closed:
                return
            self._closed = True
            batcher = getattr(self, "_message_batcher", None)
            self._message_batcher = None
        # Only the upload's loop may cancel its pending ZMQ operations.
        upload = getattr(self, "_video_upload", None)
        if upload is not None:
            try:
                upload.get_loop().call_soon_threadsafe(upload.cancel)
            except RuntimeError:
                pass  # The plugin thread has already closed its loop.
        batcher_exited = True
        if batcher is not None:
            try:
                batcher_exited = bool(batcher.stop(timeout=2.0))
            except Exception:
                batcher_exited = False
            if not batcher_exited:
                logger.warning(
                    "authenticated message batcher still running at shutdown; "
                    "closing its socket under the send lock"
                )
        # Downlink has only recv users without concurrent senders; close directly.
        dl_sock = getattr(self, "_dl_sock", None)
        if dl_sock is not None:
            try:
                dl_sock.close(linger=0)
            except Exception:
                pass

        # Close both uplink sockets under their respective locks, like media sockets
        # discussed below. libzmq sockets are not thread-safe; closing during another thread's
        # send/poll causes crashes, not merely impolite behavior.
        #
        # If locking fails, do not close, matching media behavior rather than forcing closure:
        # ctx.term() interrupts the owner's poll/send with ETERM, its finally sees
        # self._closed and closes the socket, then term returns. Thus deferred closure does not hang termination.
        # Fetch paired attributes with getattr instead of _uplink_socket: tests construct via __new__ and populate
        # only needed fields, so close() cannot assume every __init__ field exists,
        # as documented above.
        for label, sock_attr, lock_attr in (
            (CH_STS, "_ul_sock", "_ul_lock"),
            (CH_MSG, "_msg_sock", "_msg_lock"),
        ):
            sock = getattr(self, sock_attr, None)
            lock = getattr(self, lock_attr, None)
            if sock is None or lock is None:
                continue
            acquired = False
            try:
                acquired = lock.acquire(timeout=_UPLINK_CLOSE_LOCK_WAIT_S)
            except Exception:
                acquired = False
            if acquired:
                try:
                    self._close_uplink_sock_locked(sock)
                finally:
                    try:
                        lock.release()
                    except Exception:
                        pass
            else:
                logger.warning(
                    f"uplink send lock still held at shutdown ({label}); "
                    "leaving the close to the sender it interrupts"
                )
        # Bounded, and deliberately not unconditional. A handler inside
        # _send_image_sync holds this lock for its whole upload, so an
        # unconditional acquire made shutdown wait on an in-flight upload
        # (Codex P2). Closing the socket anyway is not the answer either:
        # libzmq sockets are not thread safe, so closing one while a send is in
        # progress is undefined behaviour -- a crash instead of a hang
        # (CodeRabbit).
        if self._img_lock.acquire(timeout=_IMG_LOCK_SHUTDOWN_WAIT_S):
            try:
                self._close_img_sock_locked()
            finally:
                self._img_lock.release()

        # Both contexts terminate here, including the one that may still own
        # an open media socket.
        #
        # This looks like it should block -- term() does wait for every socket
        # in the context to close. It does not, because zmq_ctx_term first
        # interrupts blocked calls in that context with ETERM and only then
        # waits. The in-flight sender's poll/send raises ContextTerminated at
        # once, its finally closes the media socket, and term returns.
        # Measured on pyzmq 27.1.0 / libzmq 4.3.5: a poll(30_000) blocked on a
        # full PUSH socket is interrupted in 0.000s and term returns
        # immediately.
        #
        # An earlier revision deferred this termination to the sender, on the
        # belief that terminating here would wait out the sender's full upload
        # timeout. That belief was wrong, and the deferral was worse than the
        # thing it avoided: the flag was written outside _img_lock and read
        # inside it, so a sender that finished first read a stale False and
        # nobody terminated the context -- and the designated hand-off thread
        # is a daemon the process never joins.
        if getattr(self, "_owns_async_ctx", True):
            async_ctx = getattr(self, "_async_ctx", None)
            if async_ctx is not None:
                try:
                    async_ctx.term()
                except Exception:
                    # Best-effort ZMQ context teardown during shutdown.
                    pass
        if getattr(self, "_owns_sync_ctx", True):
            sync_ctx = getattr(self, "_sync_ctx", None)
            if sync_ctx is not None:
                try:
                    sync_ctx.term()
                except Exception:
                    # Best-effort ZMQ context teardown during shutdown.
                    pass


# ═══════════════════════════════════════════════════════════════════
# ChannelSender — child-side send handles
# ═══════════════════════════════════════════════════════════════════

class ChannelSender:
    """Send-only handle that tags each message with a *channel* and sends it
    through the shared :class:`ChildTransport` uplink.

    :class:`~plugin.core.context.PluginContext` holds these as
    ``status_queue`` and ``message_queue``.
    """

    __slots__ = ("_transport", "_ch")

    def __init__(self, transport: ChildTransport, channel: str) -> None:
        self._transport = transport
        self._ch = channel

    def put(self, obj: Any, *, timeout: float | None) -> None:
        # An unlimited RPC still bounds the frame send itself.
        if timeout is None:
            self._transport.send_uplink(self._ch, obj)
        else:
            self._transport.send_uplink(self._ch, obj, timeout=timeout)

    def put_nowait(self, obj: Any) -> None:
        self._transport.send_uplink_nowait(self._ch, obj)


class MessageChannelSender(ChannelSender):
    """Message sender with an authenticated, bounded batching fast path."""

    def put_fast_nowait(self, obj: Any) -> None:
        self._transport.send_fast_message_nowait(obj)


class _AuthenticatedMessageBatcher:
    def __init__(
        self,
        transport: ChildTransport,
        *,
        batch_size: int,
        flush_interval_ms: int,
        max_queue: int,
        reject_ratio: float,
        enqueue_timeout_s: float,
    ) -> None:
        self._transport = transport
        self._batch_size = max(1, int(batch_size))
        self._flush_interval_s = max(0.001, float(flush_interval_ms) / 1000.0)
        self._max_queue = int(max_queue)
        self._queue: queue.Queue[dict] = queue.Queue(maxsize=self._max_queue)
        self._reject_ratio = min(1.0, max(0.0, float(reject_ratio)))
        self._enqueue_timeout_s = max(0.0, float(enqueue_timeout_s))
        self._dropped = 0
        self._stop = threading.Event()
        # Hard stop: _run exits immediately without draining once set. Only stop() sets it after join
        # timeout; normal shutdown still sends the queue. Create it in __init__ like _stop,
        # because _run can be called directly without start(), as tests do.
        self._abandon = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        # This is also the restart entry, motivating is_alive above, so reset both shutdown flags
        # here. Otherwise new threads enter _run and immediately exit on _abandon/_stop,
        # silently sending nothing, consistent with the batcher's fire-and-forget nature.
        self._stop.clear()
        self._abandon.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="plugin-authenticated-message-batcher",
            daemon=True,
        )
        self._thread.start()

    def enqueue(self, item: Any) -> None:
        if self._stop.is_set() or not isinstance(item, dict):
            raise RuntimeError("authenticated message batcher unavailable")
        if (
            self._max_queue > 0
            and self._reject_ratio > 0
            and self._queue.qsize() >= self._queue.maxsize * self._reject_ratio
        ):
            raise queue.Full
        self._queue.put(item, timeout=self._enqueue_timeout_s)

    def stop(self, timeout: float = 1.0) -> bool:
        """Stop the worker. Returns whether it actually exited.

        The drain below is deliberately generous — ``_run`` keeps flushing
        while the queue is non-empty even after ``_stop`` — and the queue holds
        up to 100,000 items, so a loaded shutdown can outlast any timeout. The
        caller closes ``_msg_sock`` next, and libzmq sockets are not thread
        safe: closing one while this thread is inside ``send_uplink_nowait`` is
        undefined behaviour, not a lost batch.

        So the timeout escalates instead of being advisory: give up the
        remaining batches, then join again. The return value tells the caller
        whether touching the socket is safe.
        """
        self._stop.set()
        t = self._thread
        if t is None:
            return True
        budget = max(0.0, float(timeout))
        t.join(timeout=budget)
        if not t.is_alive():
            return True
        # Abandon an undrainable queue; discarded batches would not survive shutdown anyway.
        self._abandon.set()
        t.join(timeout=_BATCHER_ABANDON_JOIN_S)
        return not t.is_alive()

    def _run(self) -> None:
        batch: list[dict] = []
        deadline = time.monotonic() + self._flush_interval_s
        while not self._abandon.is_set() and (
            batch or not self._stop.is_set() or not self._queue.empty()
        ):
            remaining = max(0.0, deadline - time.monotonic())
            try:
                item = self._queue.get(timeout=remaining)
            except queue.Empty:
                item = None
            if item is not None:
                batch.append(item)
            now = time.monotonic()
            if not batch and item is None:
                deadline = now + self._flush_interval_s
                continue
            if batch and (
                len(batch) >= self._batch_size
                or now >= deadline
                or (self._stop.is_set() and self._queue.empty())
            ):
                try:
                    self._transport.send_uplink_nowait(
                        CH_MSG_BATCH,
                        {"items": batch},
                    )
                except Exception as exc:
                    self._dropped += len(batch)
                    logger.warning(
                        "Authenticated message batch dropped "
                        f"(items={len(batch)} total_dropped={self._dropped} "
                        f"error_type={type(exc).__name__})"
                    )
                batch = []
                deadline = now + self._flush_interval_s
