"""What the stack under test sends out, counted from inside the child process.

Three things need this:

- **Fast-forward** must not jump the clock while a model call is in flight, so
  it asks :meth:`CallTracker.busy_reason`.
- **The run record** wants every outbound call on the NEKO side: where to,
  which model, how long, what status, and the prompt when asked for.
- **Evidence** that nothing unexpected was contacted (no speech synthesis, no
  telemetry): every host name the process resolved and every address it
  connected to.

The HTTP layer is wrapped where the libraries meet the network
(``httpx.AsyncClient.send``, ``httpx.Client.send``,
``aiohttp.ClientSession._request``, ``requests.Session.send``); the product is
not edited. Host names come from an audit hook on ``socket.getaddrinfo`` and
``socket.connect``, which sees every library.

Standard library only at import. Library modules are imported inside
:func:`install`, which the child entry calls before any product module.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

_real_monotonic = time.monotonic  # bound before the simulated clock replaces the name

#: Real seconds to hold fast-forward after an outbound call that was rate
#: limited or failed, so the caller's retry wait happens in real time.
HOLD_AFTER_RATE_LIMIT = 15.0
HOLD_AFTER_ERROR = 5.0
#: A call in flight for longer than this (real seconds) is a response nobody
#: closed, not work: the longest timeout in the product is the 180 s stream read.
IN_FLIGHT_STALE_AFTER = 900.0

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_CHAT_PATH_SUFFIXES = ("/chat/completions", "/responses", "/messages", "/embeddings")
_MAX_RECORDED_TEXT = 20000


def _truncate(value: Any, limit: int = _MAX_RECORDED_TEXT) -> Any:
    """Shorten long strings (base64 images) anywhere inside a JSON-like value."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"...<{len(value) - limit} more chars>"
    if isinstance(value, list):
        return [_truncate(item, limit) for item in value]
    if isinstance(value, dict):
        return {key: _truncate(item, limit) for key, item in value.items()}
    return value


class CallTracker:
    """Counts outbound calls in flight and keeps a log of finished ones."""

    def __init__(self, *, own_ports: set[int], record_dir: str | None, record_prompts: bool) -> None:
        self._own_ports = set(own_ports)
        self._lock = threading.Lock()
        self._seq = 0
        self._inflight: dict[int, dict[str, Any]] = {}
        self._hold_until = 0.0
        self.calls: list[dict[str, Any]] = []
        self.totals: Counter[str] = Counter()
        self._record_prompts = record_prompts
        self._prompt_file = None
        #: Called (from any thread) whenever a call finishes; the child entry
        #: points it at the loop so a waiting fast-forward looks again at once.
        self.on_change = None
        if record_dir and record_prompts:
            os.makedirs(record_dir, exist_ok=True)
            self._prompt_file = open(  # noqa: SIM115 - kept open for the life of the process
                os.path.join(record_dir, "neko_llm_requests.jsonl"), "a", encoding="utf-8"
            )

    # ------------------------------------------------------------ classification

    def _describe(self, method: str, url: str) -> dict[str, Any]:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
        loopback = host in _LOOPBACK_HOSTS
        return {
            "method": method.upper(),
            "scheme": parts.scheme,
            "host": host,
            "port": port,
            "path": parts.path,
            "loopback": loopback,
            # Calls between the two servers of this stack are work in flight;
            # other loopback targets (a monitor nobody runs, the dead port the
            # social base is pointed at) are not.
            "counts_as_busy": (not loopback) or port in self._own_ports,
        }

    # --------------------------------------------------------------- begin/end

    def begin(self, method: str, url: str, body: bytes | None = None) -> int:
        info = self._describe(method, url)
        info["started_real"] = _real_monotonic()
        info["started_sim"] = time.time()
        if body and not info["loopback"] and info["path"].endswith(_CHAT_PATH_SUFFIXES):
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                payload = None
            if isinstance(payload, dict):
                info["model"] = payload.get("model")
                info["stream"] = bool(payload.get("stream"))
                if self._prompt_file is not None:
                    info["_payload"] = payload
        with self._lock:
            self._seq += 1
            token = self._seq
            self._inflight[token] = info
        return token

    def end(self, token: int, *, status: int | None = None, error: str | None = None, usage: Any = None) -> None:
        now_real = _real_monotonic()
        with self._lock:
            info = self._inflight.pop(token, None)
            if info is None:
                return
            failed = error is not None or (status is not None and status >= 500)
            limited = status == 429
            if not info["loopback"]:
                if limited:
                    self._hold_until = max(self._hold_until, now_real + HOLD_AFTER_RATE_LIMIT)
                elif failed:
                    self._hold_until = max(self._hold_until, now_real + HOLD_AFTER_ERROR)
            payload = info.pop("_payload", None)
            record = {
                "seq": token,
                "sim_time": info["started_sim"],
                "method": info["method"],
                "host": info["host"],
                "port": info["port"],
                "path": info["path"],
                "loopback": info["loopback"],
                "model": info.get("model"),
                "stream": info.get("stream"),
                "status": status,
                "error": error,
                "duration_ms": int((now_real - info["started_real"]) * 1000),
            }
            if isinstance(usage, dict):
                record["usage"] = usage
            key = "loopback" if info["loopback"] else "external"
            self.totals[f"{key}_calls"] += 1
            if limited:
                self.totals["rate_limited"] += 1
            if failed:
                self.totals[f"{key}_failed"] += 1
            if not info["loopback"]:
                self.calls.append(record)
            prompt_file = self._prompt_file if payload is not None else None
            if prompt_file is not None:
                line = json.dumps(
                    {
                        "seq": token,
                        "sim_time": info["started_sim"],
                        "host": info["host"],
                        "path": info["path"],
                        "status": status,
                        "request": _truncate(payload),
                    },
                    ensure_ascii=False,
                )
                prompt_file.write(line + "\n")
                prompt_file.flush()
        notify = self.on_change
        if notify is not None:
            notify()

    # -------------------------------------------------------------------- busy

    def busy_reason(self) -> str:
        now = _real_monotonic()
        with self._lock:
            for info in self._inflight.values():
                if info["counts_as_busy"] and now - info["started_real"] < IN_FLIGHT_STALE_AFTER:
                    return "http"
            if now < self._hold_until:
                return "hold"
        return ""

    def inflight(self) -> list[dict[str, Any]]:
        now = _real_monotonic()
        with self._lock:
            return [
                {
                    "host": info["host"],
                    "port": info["port"],
                    "path": info["path"],
                    "age_real": round(now - info["started_real"], 3),
                    "counts_as_busy": info["counts_as_busy"],
                }
                for info in self._inflight.values()
            ]

    def calls_since(self, index: int) -> dict[str, Any]:
        with self._lock:
            entries = self.calls[index:]
            return {"next": index + len(entries), "calls": entries, "totals": dict(self.totals)}


class NetAudit:
    """Every host name resolved and every address connected to, with counts."""

    def __init__(self) -> None:
        self.resolved: Counter[str] = Counter()
        self.connected: Counter[str] = Counter()
        self._lock = threading.Lock()

    def hook(self, event: str, args: tuple) -> None:
        if event == "socket.getaddrinfo":
            try:
                host, port = args[0], args[1]
                key = f"{host}:{port}"
            except Exception:  # noqa: BLE001 - an audit hook must never break the call it observes
                return
            with self._lock:
                self.resolved[key] += 1
        elif event == "socket.connect":
            try:
                address = args[1]
                key = f"{address[0]}:{address[1]}" if isinstance(address, tuple) else str(address)
            except Exception:  # noqa: BLE001 - same
                return
            with self._lock:
                self.connected[key] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"resolved": dict(self.resolved), "connected": dict(self.connected)}


def _patch_httpx(tracker: CallTracker) -> None:
    import httpx

    original_async_send = httpx.AsyncClient.send
    original_sync_send = httpx.Client.send

    def _body_of(request) -> bytes | None:
        try:
            return request.content
        except Exception:  # noqa: BLE001 - a streaming request body has no content yet
            return None

    def _usage_of(response) -> Any:
        try:
            if "json" in response.headers.get("content-type", ""):
                data = response.json()
                if isinstance(data, dict):
                    return data.get("usage")
        except Exception:  # noqa: BLE001 - the body is the caller's to read; never fail on it here
            return None
        return None

    async def async_send(self, request, *args, stream=False, **kwargs):
        token = tracker.begin(request.method, str(request.url), _body_of(request))
        try:
            response = await original_async_send(self, request, *args, stream=stream, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        if not stream or response.is_closed:
            tracker.end(token, status=response.status_code, usage=_usage_of(response))
            return response
        # A streamed response is in flight until its body is closed.
        original_aclose = response.aclose
        closed = False

        async def aclose():
            nonlocal closed
            try:
                await original_aclose()
            finally:
                if not closed:
                    closed = True
                    tracker.end(token, status=response.status_code)

        response.aclose = aclose
        return response

    def sync_send(self, request, *args, stream=False, **kwargs):
        token = tracker.begin(request.method, str(request.url), _body_of(request))
        try:
            response = original_sync_send(self, request, *args, stream=stream, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        if not stream or response.is_closed:
            tracker.end(token, status=response.status_code, usage=_usage_of(response))
            return response
        original_close = response.close
        closed = False

        def close():
            nonlocal closed
            try:
                original_close()
            finally:
                if not closed:
                    closed = True
                    tracker.end(token, status=response.status_code)

        response.close = close
        return response

    httpx.AsyncClient.send = async_send
    httpx.Client.send = sync_send


def _patch_aiohttp(tracker: CallTracker) -> None:
    try:
        import aiohttp
    except ImportError:
        return
    original_request = aiohttp.ClientSession._request

    async def _request(self, method, str_or_url, **kwargs):
        token = tracker.begin(str(method), str(str_or_url))
        try:
            response = await original_request(self, method, str_or_url, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        # Headers are in; the body (or the upgraded websocket) is the caller's.
        tracker.end(token, status=response.status)
        return response

    aiohttp.ClientSession._request = _request


def _patch_requests(tracker: CallTracker) -> None:
    try:
        import requests
    except ImportError:
        return
    original_send = requests.Session.send

    def send(self, request, **kwargs):
        body = request.body if isinstance(request.body, (bytes, bytearray)) else None
        token = tracker.begin(request.method or "GET", request.url or "", bytes(body) if body else None)
        try:
            response = original_send(self, request, **kwargs)
        except BaseException as exc:
            tracker.end(token, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        tracker.end(token, status=response.status_code)
        return response

    requests.Session.send = send


def install(*, own_ports: set[int], record_dir: str | None, record_prompts: bool) -> tuple[CallTracker, NetAudit]:
    """Wrap the HTTP libraries and arm the network audit hook. Call once."""
    tracker = CallTracker(own_ports=own_ports, record_dir=record_dir, record_prompts=record_prompts)
    audit = NetAudit()
    sys.addaudithook(audit.hook)
    _patch_httpx(tracker)
    _patch_aiohttp(tracker)
    _patch_requests(tracker)
    return tracker, audit


__all__ = ["CallTracker", "NetAudit", "install"]
