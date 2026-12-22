"""Conditional GET (``304 Not Modified``) support for host-served files.

The host serves plugin static UI files and i18n bundles through plain
``FileResponse`` / ``Response`` objects. Those carry ``ETag`` (and, for files,
``Last-Modified``) but Starlette never evaluates ``If-None-Match`` /
``If-Modified-Since`` for them, so every revalidation downloaded the full body.
These helpers let a route answer ``304`` like a regular static file server.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timezone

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


# An entity tag is an optionally weak quoted string; commas inside the quotes
# belong to the tag, so the list must be tokenised rather than split on ",".
_ENTITY_TAG_RE = re.compile(r'(?:[Ww]/)?"[^"]*"')
# The three HTTP-date forms a recipient must accept (RFC 9110 section 5.6.7),
# matched as whole strings; all of them denote UTC. parsedate_tz() is avoided
# because it silently treats unknown zone names and trailing junk as UTC.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_RE = "(?P<month>" + "|".join(_MONTHS) + ")"
_TIME_RE = r"(?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})"
_HTTP_DATE_RES = (
    # IMF-fixdate: Sun, 06 Nov 1994 08:49:37 GMT
    re.compile(r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), (?P<day>\d{2}) " + _MONTH_RE + r" (?P<year>\d{4}) " + _TIME_RE + " GMT"),
    # RFC 850: Sunday, 06-Nov-94 08:49:37 GMT
    re.compile(
        r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), (?P<day>\d{2})-"
        + _MONTH_RE + r"-(?P<year2>\d{2}) " + _TIME_RE + " GMT"
    ),
    # asctime: Sun Nov  6 08:49:37 1994
    re.compile(r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) " + _MONTH_RE + r" (?P<day>[ \d]\d) " + _TIME_RE + r" (?P<year>\d{4})"),
)


def _opaque_tag(entity_tag: str) -> str:
    """Return the quoted opaque part of an entity tag, dropping a weak prefix."""
    tag = entity_tag.strip()
    if tag[:2] in ("W/", "w/"):
        tag = tag[2:].lstrip()
    return tag


def _etag_matches(if_none_match: str, etag: str | None) -> bool:
    """Weak comparison of ``If-None-Match`` against the current ETag."""
    if any(field.strip() == "*" for field in if_none_match.split("\n")):
        # "*" matches any current representation; the route only gets here for
        # an existing file.
        return True
    if not etag:
        return False
    current = _opaque_tag(etag)
    return any(_opaque_tag(candidate) == current for candidate in _ENTITY_TAG_RE.findall(if_none_match))


def _parse_http_date(value: str) -> datetime | None:
    value = value.strip()
    for pattern in _HTTP_DATE_RES:
        match = pattern.fullmatch(value)
        if match is not None:
            break
    else:
        return None
    fields = match.groupdict()
    if fields.get("year2") is not None:
        # RFC 850 two-digit year: a year more than 50 years ahead is taken as
        # the most recent past year with the same last two digits.
        year = 2000 + int(fields["year2"])
        if year > datetime.now(timezone.utc).year + 50:
            year -= 100
    else:
        year = int(fields["year"])
    try:
        return datetime(
            year,
            _MONTHS.index(fields["month"]) + 1,
            int(fields["day"]),
            int(fields["hour"]),
            int(fields["minute"]),
            int(fields["second"]),
            tzinfo=timezone.utc,
        )
    except ValueError:
        # Out-of-range fields (e.g. 31 Feb, hour 25): not a valid HTTP date.
        return None


def _not_modified_since(if_modified_since: str, last_modified: str | None) -> bool:
    if not last_modified:
        return False
    since = _parse_http_date(if_modified_since)
    modified = _parse_http_date(last_modified)
    if since is None or modified is None:
        return False
    if since > datetime.now(timezone.utc):
        # A date later than the server's clock is invalid; ignore it so a
        # skewed client cannot pin a stale copy until that date arrives.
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
    Only GET and HEAD requests are evaluated; anything else gets ``response``
    back as-is. (The plugin UI routes register GET only, so HEAD never reaches
    them today.)
    """
    if request.method not in ("GET", "HEAD"):
        return response
    # Repeated If-None-Match fields form one list; Headers.get() returns only
    # the first. Fields are joined with "\n" so a lone "*" field stays distinct.
    request_headers: dict[str, str] = {}
    if_none_match = request.headers.getlist("if-none-match")
    if if_none_match:
        request_headers["if-none-match"] = "\n".join(if_none_match)
    if_modified_since = request.headers.get("if-modified-since")
    if if_modified_since is not None:
        request_headers["if-modified-since"] = if_modified_since
    if not is_not_modified(request_headers, response.headers):
        return response
    headers = {
        name: response.headers[name]
        for name in _NOT_MODIFIED_HEADERS
        if name in response.headers
    }
    return Response(status_code=304, headers=headers)
