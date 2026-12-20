"""Offline checks for the research-only AnySearch reader."""

import asyncio
import json

import httpx2 as httpx
import pytest

from utils.web_scraper import research_extract


_URL = "https://example.org/guide"


async def _read(monkeypatch, respond):
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        monkeypatch.setattr(research_extract, "get_external_http_client", lambda: client)
        return await research_extract.extract_anysearch_page(_URL)


async def test_extract_returns_only_selected_page_text(monkeypatch):
    def respond(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.anysearch.com/v1/extract"
        assert "authorization" not in request.headers
        assert json.loads(request.content) == {"url": _URL}
        return httpx.Response(200, json={"code": 0, "data": {
            "url": _URL, "title": "Guide", "content": "  Real page text.\n",
        }})

    assert await _read(monkeypatch, respond) == "Real page text."


@pytest.mark.parametrize("payload", [
    {"code": 1, "data": {"content": "failed"}},
    {"data": {"title": "Guide", "snippet": "Not page text."}},
    {"data": {"url": "https://example.org/other", "content": "Unrelated"}},
    {"data": {"content": ["unexpected"]}},
    {"data": {"content": " "}},
])
async def test_no_usable_page_is_not_evidence(monkeypatch, payload):
    assert await _read(monkeypatch, lambda _: httpx.Response(200, json=payload)) == ""


@pytest.mark.parametrize("status", [302, 402, 429, 503])
async def test_no_retries_or_redirects(monkeypatch, status):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://example.org/new"})

    assert await _read(monkeypatch, respond) == ""
    assert len(requests) == 1


async def test_limit_read_and_respect_cancellation(monkeypatch):
    monkeypatch.setattr(research_extract, "_MAX_RESPONSE_BYTES", 32)
    assert await _read(monkeypatch, lambda _: httpx.Response(200, json={"data": {"content": "x" * 64}})) == ""

    def cancel(_):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _read(monkeypatch, cancel)
