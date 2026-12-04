from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass, field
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


@dataclass
class MessagePlanePubServer:
    endpoint: str
    ctx: Optional[zmq.Context] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._ctx = self.ctx if self.ctx is not None else zmq.Context.instance()
        self._sock = self._ctx.socket(zmq.PUB)
        self._sock.linger = 0
        try:
            self._sock.bind(self.endpoint)
        except Exception as e:
            self._sock.close(linger=0)
            self._sock = None  # Clean up the socket
            raise e
        logger.info("pub server bound: {}", self.endpoint)

    def publish(self, topic: str, event: Dict[str, Any]) -> None:
        t = str(topic).encode("utf-8")
        try:
            body = json.dumps(event, ensure_ascii=False, default=_json_default).encode("utf-8")
        except Exception as exc:
            logger.debug("pub server publish failed (topic={}): {}", topic, exc)
            return
        with self._lock:
            sock = self._sock
            if sock is None:
                return
            try:
                sock.send_multipart([t, body])
            except Exception as exc:
                logger.debug("pub server publish failed (topic={}): {}", topic, exc)

    def close(self) -> None:
        with self._lock:
            sock = self._sock
            self._sock = None
            if sock is not None:
                try:
                    sock.close(linger=0)
                except Exception:
                    pass
