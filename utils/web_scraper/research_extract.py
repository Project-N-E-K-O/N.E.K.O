"""Read a selected anonymous AnySearch source for one research session."""

from __future__ import annotations

import json

import httpx2 as httpx

from utils.external_http_client import get_external_http_client


_EXTRACT_URL = "https://api.anysearch.com/v1/extract"
# Allow JSON escaping around the provider's 50,000-character content limit.
_MAX_RESPONSE_BYTES = 1024 * 1024


async def extract_anysearch_page(url: str) -> str:
    """Fetch once. The caller binds the URL to a search result and owns the deadline."""
    if not url.startswith(("https://", "http://")):
        return ""
    try:
        async with get_external_http_client().stream(
            "POST",
            _EXTRACT_URL,
            json={"url": url},
            headers={"X-Anysearch-Client": "neko-web-search/0.1.6"},
            follow_redirects=False,
            timeout=5.0,
        ) as response:
            if response.status_code != 200:
                return ""
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                    return ""
                body.extend(chunk)
        envelope = json.loads(body)
    except (httpx.HTTPError, ValueError, RecursionError):
        return ""

    if not isinstance(envelope, dict) or envelope.get("code", 0) != 0:
        return ""
    data = envelope.get("data")
    if not isinstance(data, dict) or data.get("url", url) != url:
        return ""
    content = data.get("content")
    return content[:50_000].strip() if isinstance(content, str) else ""
