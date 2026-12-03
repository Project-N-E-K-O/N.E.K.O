"""Compress the text assets the main server hands to the browser.

Static JavaScript, stylesheets and JSON are served straight off disk, so a cold
page load shipped ~36 MB of mostly-compressible text uncompressed. This
middleware compresses compressible GET responses and remembers the result per
file, which keeps the per-request CPU cost to a dictionary lookup after the
first hit.

Brotli is preferred when the client supports it and the optional ``brotli``
package is installed (it ships with the desktop runtime): on the JS bundles it
is ~10-15% smaller than gzip at comparable CPU cost. Everything falls back to
gzip, so a host without the package behaves exactly as before.
"""

from __future__ import annotations

import gzip
import threading
from collections import OrderedDict

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders

try:  # optional dependency: the desktop runtime bundles it, CI may not
    import brotli as _brotli
except Exception:  # pragma: no cover - exercised only where brotli is absent
    _brotli = None

COMPRESSIBLE_TYPE_MARKERS = (
    "application/javascript",
    "application/ecmascript",
    "application/json",
    "application/ld+json",
    "application/manifest+json",
    "application/xml",
    "image/svg+xml",
    "text/",
)

# Cubism/Mesh model payloads ship as application/octet-stream but gzip down to
# about half their size, which matters because they ride along with every load.
COMPRESSIBLE_SUFFIXES = (
    ".moc3",
    ".model3.json",
    ".motion3.json",
    ".exp3.json",
    ".physics3.json",
    ".pose3.json",
    ".gltf",
    ".glb",
)

SKIP_PATH_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp3",
    ".wav",
    ".ogg",
    ".mp4",
    ".webm",
    ".zip",
    ".gz",
    ".br",
)


class StaticCompressionMiddleware:
    """Compress text responses when the client accepts gzip."""

    def __init__(
        self,
        app,
        *,
        minimum_size: int = 1024,
        maximum_size: int = 8 * 1024 * 1024,
        cache_max_bytes: int = 48 * 1024 * 1024,
        compress_level: int = 6,
        brotli_quality: int = 5,
    ) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.maximum_size = maximum_size
        self.cache_max_bytes = cache_max_bytes
        self.compress_level = compress_level
        # Quality 5 keeps the first (uncached) encode close to gzip's cost while
        # still beating it on every bundle we ship.
        self.brotli_quality = brotli_quality if _brotli is not None else 0
        self._cache: "OrderedDict[tuple, bytes]" = OrderedDict()
        self._cache_bytes = 0
        self._lock = threading.Lock()

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "GET":
            await self.app(scope, receive, send)
            return
        encoding = self._negotiate_encoding(Headers(scope=scope).get("accept-encoding", ""))
        if not encoding:
            await self.app(scope, receive, send)
            return

        state: dict = {"compress": False, "encoding": encoding}
        parts: list[bytes] = []

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = Headers(raw=message["headers"])
                decision = self._decide(scope, message["status"], headers)
                state["compress"] = decision
                if not decision:
                    await send(message)
                    return
                mutable = MutableHeaders(raw=list(message["headers"]))
                mutable["vary"] = _merge_vary(mutable.get("vary"), "Accept-Encoding")
                state["start"] = {
                    "status": message["status"],
                    "headers": list(mutable.raw),
                    "path": scope.get("path", ""),
                    "content_length": headers.get("content-length"),
                    "last_modified": headers.get("last-modified"),
                    "etag": headers.get("etag"),
                }
                return
            if message["type"] == "http.response.body":
                if not state.get("compress"):
                    await send(message)
                    return
                parts.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                await self._finish_body(state["start"], parts, send, state["encoding"])
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)

    def _negotiate_encoding(self, accept_encoding: str) -> str:
        """Pick the smallest encoding both sides can handle, or '' for identity."""
        if _accepts_encoding(accept_encoding, "br") and self.brotli_quality:
            return "br"
        if _accepts_encoding(accept_encoding, "gzip"):
            return "gzip"
        return ""

    def _decide(self, scope, status: int, headers: Headers) -> bool:
        if status != 200:
            return False
        if headers.get("content-encoding"):
            return False
        content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
        if not content_type:
            return False
        path = str(scope.get("path", "")).lower()
        by_type = any(marker in content_type for marker in COMPRESSIBLE_TYPE_MARKERS)
        if not by_type and not path.endswith(COMPRESSIBLE_SUFFIXES):
            return False
        if path.endswith(SKIP_PATH_SUFFIXES):
            return False
        if scope.get("query_string") and b"range=" in scope["query_string"]:
            return False
        try:
            content_length = int(headers.get("content-length") or 0)
        except ValueError:
            return False
        if content_length < self.minimum_size or content_length > self.maximum_size:
            return False
        return True

    async def _finish_body(self, start: dict, parts: list[bytes], send, encoding: str) -> None:
        state_encoding = encoding
        body = b"".join(parts)
        if len(body) < self.minimum_size:
            mutable = MutableHeaders(raw=start["headers"])
            mutable["content-length"] = str(len(body))
            await send({"type": "http.response.start", "status": start["status"], "headers": list(mutable.raw)})
            await send({"type": "http.response.body", "body": body, "more_body": False})
            return

        # Compressing a 1.4 MB bundle costs 25-90 ms of CPU; a cold page load
        # asks for ~120 compressible files, so doing that inline would stall the
        # event loop (and every other request) in bursts. Hand it to the worker
        # pool instead; the per-file cache still makes later hits free.
        # Only memoise responses that carry a validator. A generated document has
        # neither ETag nor Last-Modified, so (path, length) alone would pin the
        # first copy forever: the page shell embeds ?v=<mtime> stamps, an edit
        # keeps the byte count identical, and every browser would keep asking for
        # the previous asset versions out of its immutable cache.
        cache_key = None
        if start["etag"] or start["last_modified"]:
            cache_key = (
                start["path"],
                str(len(body)),
                start["last_modified"] or "",
                start["etag"] or "",
                state_encoding,
            )
        compressed = await run_in_threadpool(
            self._cached_encode,
            encoding=state_encoding,
            key=cache_key,
            body=body,
        )
        mutable = MutableHeaders(raw=start["headers"])
        mutable["content-encoding"] = state_encoding
        mutable["content-length"] = str(len(compressed))
        # A gzipped body is not byte-identical to the file, so a strong validator
        # must be downgraded and byte ranges no longer apply.
        etag = mutable.get("etag")
        if etag and not etag.startswith("W/"):
            mutable["etag"] = f'W/{etag}'
        if mutable.get("accept-ranges"):
            del mutable["accept-ranges"]
        await send({"type": "http.response.start", "status": start["status"], "headers": list(mutable.raw)})
        await send({"type": "http.response.body", "body": compressed, "more_body": False})

    def _cached_encode(self, *, encoding: str, key: tuple | None, body: bytes) -> bytes:
        if key is None:
            return self._encode(encoding, body)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        compressed = self._encode(encoding, body)
        if len(compressed) >= len(body) or len(compressed) > self.cache_max_bytes:
            return compressed
        with self._lock:
            self._cache[key] = compressed
            self._cache.move_to_end(key)
            self._cache_bytes += len(compressed)
            while self._cache_bytes > self.cache_max_bytes and self._cache:
                _, evicted = self._cache.popitem(last=False)
                self._cache_bytes -= len(evicted)
        return compressed

    def _encode(self, encoding: str, body: bytes) -> bytes:
        if encoding == "br" and self.brotli_quality:
            try:
                return _brotli.compress(body, quality=self.brotli_quality, lgwin=22)
            except Exception:  # pragma: no cover - never fail a request over this
                pass
        return gzip.compress(body, compresslevel=self.compress_level, mtime=0)


class StaticCachePolicyMiddleware:
    """Keep versioned static files without revalidating, and keep documents fresh.

    Static files are served with an ETag but no ``Cache-Control``, so a reload
    re-asks for every one of the ~370 requests even when nothing changed. Files
    the templates request with a ``?v=`` token are content-versioned by the app
    itself, so they can be marked immutable; everything else is left alone, which
    keeps unversioned art free to refresh as soon as it changes on disk.

    HTML documents get the opposite treatment. They name those versioned URLs,
    and they carry no validator either (they are rendered per request), so a
    browser was free to reuse a cached copy heuristically: an edited page kept
    loading the previous asset versions until a hard refresh. ``no-cache`` makes
    every navigation revalidate while still allowing a cached copy to be used
    when the reload is a back/forward trip.
    """

    def __init__(self, app, *, prefixes=("/static/",), max_age: int = 31536000, version_params=("v",)) -> None:
        self.app = app
        self.prefixes = prefixes
        self.max_age = max_age
        self.version_params = version_params

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                policy = self._decide(scope, message["status"], Headers(raw=message["headers"]))
                if policy:
                    mutable = MutableHeaders(raw=list(message["headers"]))
                    mutable["cache-control"] = policy
                    message = {**message, "headers": list(mutable.raw)}
            await send(message)

        await self.app(scope, receive, send_wrapper)

    def _decide(self, scope, status: int, headers: Headers) -> str | None:
        if status != 200:
            return None
        if headers.get("cache-control"):
            return None
        content_type = (headers.get("content-type") or "").lower()
        if content_type.startswith("text/html"):
            return "no-cache"
        path = str(scope.get("path", ""))
        if not any(path.startswith(prefix) for prefix in self.prefixes):
            return None
        if not self._is_versioned(scope.get("query_string") or b""):
            return None
        return f"public, max-age={self.max_age}, immutable"

    def _is_versioned(self, query_string: bytes) -> bool:
        if not query_string:
            return False
        for pair in query_string.decode("latin-1").split("&"):
            name, _, value = pair.partition("=")
            if name in self.version_params and value.strip():
                return True
        return False


def _accepts_encoding(accept_encoding: str, coding: str) -> bool:
    if not accept_encoding:
        return False
    coding = coding.lower()
    for token in accept_encoding.split(","):
        offered, _, params = token.strip().partition(";")
        offered = offered.strip().lower()
        if offered not in (coding, "*"):
            continue
        # An explicit ``br;q=0`` must beat a ``*`` that would otherwise allow it.
        params = params.strip().lower()
        if params.startswith("q="):
            try:
                if float(params[2:]) <= 0:
                    continue
            except ValueError:
                continue
        return True
    return False


def _accepts_gzip(accept_encoding: str) -> bool:
    """Kept for callers/tests that only care about the gzip branch."""
    return _accepts_encoding(accept_encoding, "gzip")


def _merge_vary(existing: str | None, value: str) -> str:
    if not existing:
        return value
    tokens = {token.strip() for token in existing.split(",") if token.strip()}
    if any(token.lower() == value.lower() for token in tokens):
        return existing
    tokens.add(value)
    return ", ".join(sorted(tokens))