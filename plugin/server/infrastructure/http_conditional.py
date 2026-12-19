"""Conditional GET (``304 Not Modified``) support for host-served files.

The host serves plugin static UI files and i18n bundles through plain
``FileResponse`` / ``Response`` objects. Those carry ``ETag`` (and, for files,
``Last-Modified``) but Starlette never evaluates ``If-None-Match`` /
``If-Modified-Since`` for them, so every revalidation downloaded the full body.
These helpers let a route answer ``304`` like a regular static file server.
"""
from __future__ import annotations

from collections.abc import Mapping
from email.utils import parsedate_to_datetime

from fastapi import Request
from fastapi.responses import Response

# Headers a 304 must carry if the 200 would (RFC 9110 section 15.4.5), plus the
# framing policy so a revalidated plugin page keeps the same embedding rules.
_NOT_MODIFIED_HEADERS = (
    "cache-control",
    "content-location",
    "date",
    "etag",
    "expires",
    "last-modified",
    "pragma",
    "vary",
    "x-frame-options",
)


def _opaque_tag(entity_tag: str) -> str:
    """Return the quoted opaque part of an entity tag, dropping a weak prefix."""
    tag = entity_tag.strip()
    if tag[:2] in ("W/", "w/"):
        tag = tag[2:].lstrip()
    return tag


def _etag_matches(if_none_match: str, etag: str | None) -> bool:
    """Weak comparison of ``If-None-Match`` against the current ETag."""
    candidates = [part.strip() for part in if_none_match.split(",") if part.strip()]
    if "*" in candidates:
        # "*" matches any current representation; the route only gets here for
        # an existing file.
        return True
    if not etag:
        return False
    current = _opaque_tag(etag)
    return any(_opaque_tag(candidate) == current for candidate in candidates)


def _not_modified_since(if_modified_since: str, last_modified: str | None) -> bool:
    if not last_modified:
        return False
    try:
        since = parsedate_to_datetime(if_modified_since)
        modified = parsedate_to_datetime(last_modified)
    except (TypeError, ValueError, IndexError, OverflowError):
        return False
    if since.tzinfo is None or modified.tzinfo is None:
        # HTTP dates are always GMT; naive results come from malformed input.
        return False
    return modified <= since


def is_not_modified(request_headers: Mapping[str, str], response_headers: Mapping[str, str]) -> bool:
    """Return True when the client's cached copy is still current.

    ``If-None-Match`` takes precedence; ``If-Modified-Since`` is only consulted
    when the request carries no ``If-None-Match`` (RFC 9110 section 13.2.2).
    """
    if_none_match = request_headers.get("if-none-match")
    if if_none_match is not None:
        return _etag_matches(if_none_match, response_headers.get("etag"))
    if_modified_since = request_headers.get("if-modified-since")
    if if_modified_since:
        return _not_modified_since(if_modified_since, response_headers.get("last-modified"))
    return False


def conditional_response(request: Request, response: Response) -> Response:
    """Return a bodiless 304 for ``response`` when the request's validators match.

    ``response`` must already carry its validator headers (for ``FileResponse``
    pass ``stat_result`` so Starlette fills in ``ETag`` / ``Last-Modified``).
    Only GET and HEAD are evaluated; anything else gets ``response`` back as-is.
    """
    if request.method not in ("GET", "HEAD"):
        return response
    if not is_not_modified(request.headers, response.headers):
        return response
    headers = {
        name: response.headers[name]
        for name in _NOT_MODIFIED_HEADERS
        if name in response.headers
    }
    return Response(status_code=304, headers=headers)
