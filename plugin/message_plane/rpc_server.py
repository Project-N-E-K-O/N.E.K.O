from __future__ import annotations

from collections import deque
import concurrent.futures
import json
import queue
import threading
import time
import uuid
from typing import Any, Deque, Dict, Optional, Tuple

import zmq
import ormsgpack
from plugin.logging_config import logger

from plugin.settings import (
    MESSAGE_PLANE_FRAMES_STORE_MAXLEN,
    MESSAGE_PLANE_GET_RECENT_MAX_LIMIT,
    MESSAGE_PLANE_PAYLOAD_MAX_BYTES,
    MESSAGE_PLANE_RPC_MAX_RPS,
    MESSAGE_PLANE_RPC_WORKERS,
    MESSAGE_PLANE_STORE_MAXLEN,
    MESSAGE_PLANE_TOPIC_MAX,
    MESSAGE_PLANE_TOPIC_NAME_MAX_LEN,
    MESSAGE_PLANE_VALIDATE_MODE,
)

from pydantic import ValidationError

from .protocol import (
    PROTOCOL_VERSION,
    BusGetRecentArgs,
    BusQueryArgs,
    ConversationGetArgs,
    ConversationGetMessageArgs,
    err_response,
    ok_response,
)

from .pub_server import MessagePlanePubServer
from .rpc_auth import rpc_auth_secret, verify_rpc_token
from .stores import (
    HOST_OWNED_STORE_NAMES,
    CONVERSATIONS_STORE_NAME,
    StoreRegistry,
    TopicLimitExceededError,
    TopicStore,
    build_default_store_registry,
)
from .validation import validate_rpc_envelope


_CONVERSATION_READ_MAX_BYTES = 2 * 1024 * 1024


def _conversation_response(req_id: str, result: Any) -> Dict[str, Any]:
    """Bound new reads before packing a potentially large retained window."""
    items = result["items"] if isinstance(result, dict) and "items" in result else [result]
    size = 256  # Response envelope and snapshot metadata.
    try:
        for item in items:
            size += len(json.dumps(item, ensure_ascii=False, allow_nan=False).encode("utf-8")) + 1
            if size > _CONVERSATION_READ_MAX_BYTES:
                return err_response(req_id, "Conversation read exceeds size limit", code="RESPONSE_TOO_LARGE")
    except (TypeError, ValueError, UnicodeError):
        return err_response(req_id, "Invalid conversation response", code="PROTOCOL_ERROR")
    return ok_response(req_id, result)


class MessagePlaneRpcServer:
    def __init__(
        self,
        *,
        endpoint: str,
        pub_server: Optional[MessagePlanePubServer] = None,
        store_maxlen: int = MESSAGE_PLANE_STORE_MAXLEN,
        stores: Optional[StoreRegistry] = None,
        auth_secret: Optional[str] = None,
        max_rps: Optional[int] = None,
        max_workers: Optional[int] = None,
    ) -> None:
        self.endpoint = endpoint
        self._ctx = zmq.Context.instance()
        self._sock = self._ctx.socket(zmq.ROUTER)
        self._sock.linger = 0
        # Warn if binding to non-localhost address
        if not any(x in endpoint for x in ("127.0.0.1", "localhost", "::1")):
            logger.warning("binding to non-localhost endpoint: {} - ensure this is intentional", endpoint)
        self._sock.bind(self.endpoint)
        if stores is not None:
            self._stores = stores
        else:
            self._stores = build_default_store_registry(
                maxlen=store_maxlen,
                frames_maxlen=MESSAGE_PLANE_FRAMES_STORE_MAXLEN,
            )
        self._pub = pub_server
        self._auth_secret = rpc_auth_secret() if auth_secret is None else str(auth_secret)
        self._max_rps = max(1, int(max_rps if max_rps is not None else MESSAGE_PLANE_RPC_MAX_RPS))
        self._max_workers = max(1, int(max_workers if max_workers is not None else MESSAGE_PLANE_RPC_WORKERS))
        self._rate_lock = threading.Lock()
        self._rate_windows: Dict[str, Deque[float]] = {}
        self._resp_queue: queue.Queue[tuple[list[bytes], Dict[str, Any], str]] = queue.Queue()
        self._wakeup_ep = f"inproc://mp-rpc-wake-{uuid.uuid4().hex}"
        self._wakeup_lock = threading.Lock()
        self._wakeup_recv = self._ctx.socket(zmq.PAIR)
        self._wakeup_recv.linger = 0
        self._wakeup_recv.bind(self._wakeup_ep)
        self._wakeup_send = self._ctx.socket(zmq.PAIR)
        self._wakeup_send.linger = 0
        self._wakeup_send.connect(self._wakeup_ep)
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._closed = False
        self._running = False
        self._stop_requested = False

    def _resolve_store(self, args: Dict[str, Any]) -> Optional[TopicStore]:
        store = args.get("store")
        if store is None:
            store = args.get("bus")
        st = self._stores.get(store)
        return st

    def _signal_wakeup(self) -> None:
        lock = getattr(self, "_wakeup_lock", None)
        sock = getattr(self, "_wakeup_send", None)
        if lock is None or sock is None:
            return
        with lock:
            if getattr(self, "_closed", False):
                return
            try:
                sock.send(b"\x01", flags=zmq.DONTWAIT)
            except Exception:
                pass

    def _rate_monotonic(self) -> float:
        return time.monotonic()

    def _check_rate_limit(self, caller_id: str) -> bool:
        lock = getattr(self, "_rate_lock", None)
        windows = getattr(self, "_rate_windows", None)
        if lock is None or windows is None:
            return True
        limit = max(1, int(getattr(self, "_max_rps", MESSAGE_PLANE_RPC_MAX_RPS)))
        with lock:
            now = self._rate_monotonic()
            cutoff = now - 1.0
            dq = windows.get(caller_id)
            if dq is None:
                if len(windows) >= 2048:
                    stale = [k for k, w in windows.items() if not w or w[-1] <= cutoff]
                    for k in stale:
                        windows.pop(k, None)
                dq = deque()
                windows[caller_id] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True

    def close(self) -> None:
        self._stop_requested = True
        self._closed = True
        self._running = False
        lock = getattr(self, "_wakeup_lock", None)
        send_sock = getattr(self, "_wakeup_send", None)
        if lock is not None and send_sock is not None:
            with lock:
                try:
                    send_sock.close(linger=0)
                except Exception:
                    pass
                self._wakeup_send = None
        for attr in ("_wakeup_recv", "_sock"):
            sock = getattr(self, attr, None)
            if sock is not None:
                try:
                    sock.close(linger=0)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _recv(self) -> Optional[Tuple[list[bytes], Dict[str, Any], str]]:
        try:
            parts = self._sock.recv_multipart()
        except Exception:
            return None
        if len(parts) < 2:
            return None
        raw = parts[-1]
        enc = "json"
        try:
            msg = json.loads(raw.decode("utf-8"))
        except Exception:
            try:
                msg = ormsgpack.unpackb(raw)
                enc = "msgpack"
            except Exception:
                msg = {}
        envelope = parts[:-1]
        return envelope, msg, enc

    def _send(self, envelope: list[bytes], msg: Dict[str, Any], *, enc: str) -> None:
        if enc == "msgpack":
            payload = ormsgpack.packb(msg)
        else:
            payload = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        self._sock.send_multipart([*envelope, payload])

    def _light_item(self, ev: Dict[str, Any]) -> Dict[str, Any]:
        idx = ev.get("index")
        return {
            "seq": ev.get("seq"),
            "ts": ev.get("ts"),
            "store": ev.get("store"),
            "topic": ev.get("topic"),
            "index": idx if isinstance(idx, dict) else {},
        }

    def _admit_request(
        self, req: Dict[str, Any]
    ) -> Tuple[Optional[Tuple[str, str, Dict[str, Any], str]], Optional[Dict[str, Any]]]:
        if not isinstance(req, dict):
            return None, err_response("", "invalid rpc envelope")
        req_id = str(req.get("req_id") or "")
        req_clean = dict(req)
        auth_token = req_clean.pop("_auth", None)
        verified_plugin = verify_rpc_token(
            auth_token,
            secret=getattr(self, "_auth_secret", ""),
        )
        if not verified_plugin:
            return None, err_response(req_id, "unauthorized", code="UNAUTHORIZED")

        env, err = validate_rpc_envelope(req_clean, mode=MESSAGE_PLANE_VALIDATE_MODE)
        if err is not None:
            return None, err_response(req_id, err)

        if env is not None:
            op = env.op
            args = env.args
            claimed_from = env.from_plugin
        else:
            op = str(req_clean.get("op") or "")
            v = req_clean.get("v")
            if v not in (None, PROTOCOL_VERSION):
                return None, err_response(req_id, f"unsupported protocol version: {v!r}")

            args = req_clean.get("args")
            if not isinstance(args, dict):
                args = {}
            claimed_from = req_clean.get("from_plugin")

        if claimed_from is not None and (
            not isinstance(claimed_from, str) or claimed_from != verified_plugin
        ):
            return None, err_response(req_id, "from_plugin mismatch", code="UNAUTHORIZED")

        if not self._check_rate_limit(verified_plugin):
            return None, err_response(
                req_id,
                "rate limit exceeded",
                code="RATE_LIMITED",
                details={"plugin_id": verified_plugin},
            )

        return (req_id, op, args, verified_plugin), None

    def _handle(
        self,
        req: Dict[str, Any],
        *,
        _admitted: Optional[Tuple[str, str, Dict[str, Any], str]] = None,
    ) -> Dict[str, Any]:
        if _admitted is None:
            admitted, err_resp = self._admit_request(req)
            if err_resp is not None or admitted is None:
                return err_resp if err_resp is not None else err_response("", "invalid rpc envelope")
            req_id, op, args, _verified_plugin = admitted
        else:
            req_id, op, args, _verified_plugin = _admitted

        validate_mode = str(MESSAGE_PLANE_VALIDATE_MODE or "off")

        if op in ("ping", "health"):
            return ok_response(req_id, {"ok": True, "ts": time.time()})

        if op == "bus.list_topics":
            st = self._resolve_store(args)
            if st is None:
                return err_response(req_id, "invalid store")
            topics = st.list_topics()
            return ok_response(
                req_id,
                {
                    "store": st.name,
                    "stores": self._stores.list_store_names(),
                    "topics": topics,
                    "topic_count": len(topics),
                },
            )

        if op == "bus.publish":
            st = self._resolve_store(args)
            if st is None:
                return err_response(req_id, "invalid store")
            if st.name in HOST_OWNED_STORE_NAMES:
                # This operation lacks caller identity: any plugin process can connect to the loopback RPC socket
                # and send a self-chosen plugin_id in its payload. Host-owned store records directly become
                # speech heard by the user (messages), images 'seen' by the model
                # (frames), or conversation context (conversations), so reject all such writes here
                # instead of trying to identify forged records afterward.
                #
                # The host is unaffected: it uses the token-protected ingest socket, not this path.
                return err_response(req_id, "store is host-owned")
            topic = str(args.get("topic") or "")
            payload = args.get("payload")
            if not topic:
                return err_response(req_id, "topic is required")
            if len(topic) > MESSAGE_PLANE_TOPIC_NAME_MAX_LEN:
                return err_response(req_id, "topic too long")

            if not isinstance(payload, dict):
                payload = {"value": payload}

            try:
                payload_bytes = ormsgpack.packb(payload)
            except Exception:
                try:
                    payload_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                except Exception:
                    return err_response(req_id, "payload not JSON-serializable")
            if len(payload_bytes) > MESSAGE_PLANE_PAYLOAD_MAX_BYTES:
                return err_response(req_id, "payload too large")

            try:
                event = st.publish(topic, payload, max_topics=MESSAGE_PLANE_TOPIC_MAX)
            except TopicLimitExceededError:
                return err_response(req_id, "too many topics")
            if self._pub is not None:
                self._pub.publish(f"{st.name}.{topic}", event)
            return ok_response(req_id, {"accepted": True, "event": event})

        if op in ("bus.conversations.get", "bus.conversations.get_message"):
            try:
                model = (ConversationGetArgs if op.endswith(".get") else ConversationGetMessageArgs).model_validate(args)
            except ValidationError:
                return err_response(req_id, "invalid args", code="BAD_ARGS", details={"op": op})
            store = self._stores.get(CONVERSATIONS_STORE_NAME)
            if store is None:
                return err_response(req_id, "conversations store unavailable")
            if op.endswith(".get"):
                values = model.model_dump()
                items, snapshot_seq = store.conversation_messages(
                    filters=values,
                    limit=min(values["max_count"], MESSAGE_PLANE_GET_RECENT_MAX_LIMIT),
                    order=values["order"],
                )
                return _conversation_response(req_id, {
                    "items": items,
                    "snapshot_seq": snapshot_seq,
                    "effective_limit": min(values["max_count"], MESSAGE_PLANE_GET_RECENT_MAX_LIMIT),
                })
            return _conversation_response(req_id, store.conversation_message(model.message_id))

        if op == "bus.get_recent":
            if validate_mode in ("warn", "strict"):
                try:
                    _ = BusGetRecentArgs.model_validate(args)
                except ValidationError as e:
                    if validate_mode == "warn":
                        logger.warning("invalid args for {}: {}", op, e)
                    else:
                        return err_response(req_id, "invalid args", code="BAD_ARGS", details={"op": op})

            st = self._resolve_store(args)
            if st is None:
                return err_response(req_id, "invalid store")
            topic = str(args.get("topic") or "")
            light = bool(args.get("light", False))
            limit = args.get("limit", 200)
            try:
                limit_i = int(limit)
            except Exception:
                limit_i = 200
            if not topic:
                return err_response(req_id, "topic is required")
            if limit_i > MESSAGE_PLANE_GET_RECENT_MAX_LIMIT:
                limit_i = MESSAGE_PLANE_GET_RECENT_MAX_LIMIT
            items = st.get_recent(topic, limit_i)
            if light:
                try:
                    items = [self._light_item(ev) for ev in items]
                except Exception:
                    items = []
            return ok_response(req_id, {"store": st.name, "topic": topic, "items": items, "light": bool(light)})

        if op == "bus.query":
            if validate_mode in ("warn", "strict"):
                try:
                    _ = BusQueryArgs.model_validate(args)
                except ValidationError as e:
                    if validate_mode == "warn":
                        logger.warning("invalid args for {}: {}", op, e)
                    else:
                        return err_response(req_id, "invalid args", code="BAD_ARGS", details={"op": op})

            st = self._resolve_store(args)
            if st is None:
                return err_response(req_id, "invalid store")

            light = bool(args.get("light", False))

            topic_raw = args.get("topic")
            topic = None
            if topic_raw is not None:
                topic = str(topic_raw)

            limit = args.get("limit", 200)
            try:
                limit_i = int(limit)
            except Exception:
                limit_i = 200
            if limit_i > MESSAGE_PLANE_GET_RECENT_MAX_LIMIT:
                limit_i = MESSAGE_PLANE_GET_RECENT_MAX_LIMIT

            items = st.query(
                topic=topic,
                plugin_id=args.get("plugin_id"),
                source=args.get("source"),
                kind=args.get("kind"),
                type_=args.get("type"),
                conversation_id=args.get("conversation_id"),
                priority_min=args.get("priority_min"),
                since_ts=args.get("since_ts"),
                until_ts=args.get("until_ts"),
                limit=limit_i,
            )
            if light:
                try:
                    items = [self._light_item(ev) for ev in items]
                except Exception:
                    items = []
            return ok_response(
                req_id,
                {
                    "store": st.name,
                    "topic": topic,
                    "items": items,
                    "light": bool(light),
                },
            )

        return err_response(req_id, f"unknown op: {op}")

    def _drain_wakeup_and_send(self) -> None:
        wakeup_recv = getattr(self, "_wakeup_recv", None)
        if wakeup_recv is not None:
            while True:
                try:
                    wakeup_recv.recv(flags=zmq.DONTWAIT)
                except zmq.Again:
                    break
                except Exception:
                    break
        resp_queue = getattr(self, "_resp_queue", None)
        if resp_queue is None:
            return
        while True:
            if getattr(self, "_closed", False) or getattr(self, "_sock", None) is None:
                break
            try:
                envelope, resp, enc = resp_queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._send(envelope, resp, enc=enc)
            except Exception:
                logger.warning("failed to send response")

    def serve_forever(self) -> None:
        if getattr(self, "_stop_requested", False) or getattr(self, "_closed", False):
            self._running = False
            return
        self._running = True
        poller = zmq.Poller()
        poller.register(self._sock, zmq.POLLIN)
        wakeup_recv = getattr(self, "_wakeup_recv", None)
        if wakeup_recv is not None:
            poller.register(wakeup_recv, zmq.POLLIN)
        max_workers = max(1, int(getattr(self, "_max_workers", MESSAGE_PLANE_RPC_WORKERS)))
        max_in_flight = max_workers * 16
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="mp-rpc-worker",
        )
        self._executor = executor
        in_flight: Dict[concurrent.futures.Future[Any], Tuple[list[bytes], str, str]] = {}
        logger.info("rpc server bound: {}", self.endpoint)

        def _dispatch(
            envelope: list[bytes],
            req: Dict[str, Any],
            admitted: Tuple[str, str, Dict[str, Any], str],
            enc: str,
        ) -> None:
            try:
                resp = self._handle(req, _admitted=admitted)
            except Exception:
                req_id = admitted[0]
                logger.exception("rpc handler error for req_id={}", req_id)
                resp = err_response(req_id, "internal error")
            self._resp_queue.put((envelope, resp, enc))
            self._signal_wakeup()

        try:
            while self._running and not getattr(self, "_stop_requested", False):
                if in_flight:
                    in_flight = {fut: meta for fut, meta in in_flight.items() if not fut.done()}
                try:
                    events = dict(poller.poll(timeout=250))
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    if not self._running or getattr(self, "_stop_requested", False):
                        break
                    continue
                if wakeup_recv is not None and wakeup_recv in events:
                    self._drain_wakeup_and_send()
                if self._sock in events:
                    recvd = self._recv()
                    if recvd is None:
                        continue
                    envelope, req, enc = recvd
                    if not self._running or getattr(self, "_stop_requested", False):
                        if not getattr(self, "_closed", False) and getattr(self, "_sock", None) is not None:
                            req_id = str(req.get("req_id") or "") if isinstance(req, dict) else ""
                            try:
                                self._send(
                                    envelope,
                                    err_response(req_id, "server stopping", code="STOPPING"),
                                    enc=enc,
                                )
                            except Exception:
                                logger.warning("failed to send response")
                        break
                    # Authenticate and enforce per-plugin rate limits before allocating shared worker capacity.
                    try:
                        admitted, err_resp = self._admit_request(req)
                    except Exception:
                        req_id = str(req.get("req_id") or "") if isinstance(req, dict) else ""
                        logger.exception("rpc handler error for req_id={}", req_id)
                        admitted, err_resp = None, err_response(req_id, "internal error")
                    if err_resp is not None or admitted is None:
                        try:
                            self._send(
                                envelope,
                                err_resp if err_resp is not None else err_response("", "invalid rpc envelope"),
                                enc=enc,
                            )
                        except Exception:
                            logger.warning("failed to send response")
                        continue
                    req_id, op, _args, _verified_plugin = admitted
                    if op in ("ping", "health"):
                        try:
                            resp = self._handle(req, _admitted=admitted)
                        except Exception:
                            logger.exception("rpc handler error for req_id={}", req_id)
                            resp = err_response(req_id, "internal error")
                        try:
                            self._send(envelope, resp, enc=enc)
                        except Exception:
                            logger.warning("failed to send response")
                        continue
                    if len(in_flight) >= max_in_flight:
                        in_flight = {fut: meta for fut, meta in in_flight.items() if not fut.done()}
                    if len(in_flight) >= max_in_flight:
                        try:
                            self._send(
                                envelope,
                                err_response(req_id, "server busy", code="BUSY"),
                                enc=enc,
                            )
                        except Exception:
                            logger.warning("failed to send response")
                        continue
                    fut = executor.submit(_dispatch, envelope, req, admitted, enc)
                    in_flight[fut] = (envelope, req_id, enc)
        finally:
            self._executor = None
            # Cancel unstarted queued RPCs and reply immediately before waiting on active workers.
            for fut, (envelope, req_id, enc) in list(in_flight.items()):
                if fut.cancel():
                    self._resp_queue.put(
                        (
                            envelope,
                            err_response(req_id, "server stopping", code="STOPPING"),
                            enc,
                        )
                    )
                    in_flight.pop(fut, None)
            self._drain_wakeup_and_send()
            executor.shutdown(wait=True, cancel_futures=True)
            for fut, (envelope, req_id, enc) in in_flight.items():
                if fut.cancelled():
                    self._resp_queue.put(
                        (
                            envelope,
                            err_response(req_id, "server stopping", code="STOPPING"),
                            enc,
                        )
                    )
            self._drain_wakeup_and_send()

    def stop(self) -> None:
        self._stop_requested = True
        self._running = False
        self._signal_wakeup()
