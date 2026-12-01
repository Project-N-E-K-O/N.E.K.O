from __future__ import annotations

import base64
import json
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, Dict, Optional

import zmq
from plugin.logging_config import logger


def _json_default(obj: Any) -> Any:
    """Make the PUB JSON serialiser tolerate non-JSON-native values.

    The message_plane wire payload carries a legacy ``binary_data`` field as
    raw ``bytes`` (the canonical image already rides in ``parts[].binary_base64``).
    Plain ``json.dumps`` raises on ``bytes``, and that failure was swallowed
    upstream — silently dropping every image-bearing push_message before it
    reached any subscriber. Base64-encode bytes; stringify anything else so a
    single unexpected field can never drop the whole message.
    """
    if isinstance(obj, (bytes, bytearray)):
        return base64.b64encode(bytes(obj)).decode("ascii")
    logger.debug("pub server: stringifying unexpected non-JSON value of type {}", type(obj).__name__)
    return str(obj)


_PUB_QUEUE_MAXSIZE = 2048


@dataclass
class MessagePlanePubServer:
    endpoint: str
    max_queue_size: int = _PUB_QUEUE_MAXSIZE

    def __post_init__(self) -> None:
        self._ctx = zmq.Context.instance()
        self._max_queue_size = max(1, int(self.max_queue_size))
        self._queue: deque[Optional[tuple[bytes, bytes]]] = deque()
        self._state_lock = threading.Lock()
        self._not_empty = threading.Condition(self._state_lock)
        self._closed = False
        self._socket_closed = threading.Event()
        self._sock: Optional[zmq.Socket] = None
        self._thread: Optional[threading.Thread] = None

        ready = threading.Event()
        bind_errors: list[BaseException] = []

        def _run_pub() -> None:
            sock: Optional[zmq.Socket] = None
            try:
                sock = self._ctx.socket(zmq.PUB)
                sock.linger = 0
                sock.bind(self.endpoint)
                self._sock = sock
                ready.set()
                while True:
                    with self._not_empty:
                        while not self._queue:
                            self._not_empty.wait()
                        item = self._queue.popleft()
                    if item is None:
                        break
                    topic_bytes, body_bytes = item
                    try:
                        sock.send_multipart([topic_bytes, body_bytes])
                    except Exception as exc:
                        logger.debug("pub server publish failed: {}", exc)
            except BaseException as exc:
                bind_errors.append(exc)
                ready.set()
            finally:
                try:
                    if sock is not None:
                        try:
                            sock.close(linger=0)
                        except Exception:
                            pass
                    self._sock = None
                finally:
                    self._socket_closed.set()

        self._thread = threading.Thread(
            target=_run_pub,
            name="message-plane-pub",
            daemon=True,
        )
        self._thread.start()
        if not ready.wait(timeout=5.0):
            with self._not_empty:
                self._closed = True
                self._enqueue_stop_sentinel_locked()
            self._thread.join(timeout=1.0)
            raise RuntimeError(f"Timed out binding pub server: {self.endpoint}")
        if bind_errors:
            with self._not_empty:
                self._closed = True
                self._enqueue_stop_sentinel_locked()
            self._thread.join(timeout=1.0)
            raise bind_errors[0]
        logger.info("pub server bound: {}", self.endpoint)

    def _enqueue_locked(self, item: Optional[tuple[bytes, bytes]]) -> bool:
        max_size = max(1, int(getattr(self, "_max_queue_size", self.max_queue_size)))
        dropped = False
        while len(self._queue) >= max_size:
            self._queue.popleft()
            dropped = True
        self._queue.append(item)
        self._not_empty.notify()
        return dropped

    def _enqueue_stop_sentinel_locked(self) -> None:
        self._enqueue_locked(None)

    def publish(self, topic: str, event: Dict[str, Any]) -> None:
        """Enqueue an encoded topic/payload pair for the dedicated PUB thread."""
        with self._not_empty:
            if self._closed or self._sock is None:
                raise RuntimeError("Socket is not bound")
        t = str(topic).encode("utf-8")
        try:
            body = json.dumps(event, ensure_ascii=False, default=_json_default).encode("utf-8")
        except Exception as exc:
            logger.debug("pub server publish failed (topic={}): {}", topic, exc)
            return
        with self._not_empty:
            if self._closed or self._sock is None:
                raise RuntimeError("Socket is not bound")
            dropped = self._enqueue_locked((t, body))
        if dropped:
            logger.warning("pub server queue full; dropped oldest queued event")

    def is_socket_closed(self) -> bool:
        ev = getattr(self, "_socket_closed", None)
        if ev is not None:
            return ev.is_set()
        thread = getattr(self, "_thread", None)
        return thread is None or not thread.is_alive()

    def close(self) -> None:
        """Stop the dedicated PUB thread and close the bound socket."""
        with self._not_empty:
            if self._closed:
                return
            self._closed = True
            self._enqueue_stop_sentinel_locked()
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)
