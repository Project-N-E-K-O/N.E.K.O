"""Regression coverage for automatic AnySearch selection in the host gateway."""

from __future__ import annotations

import asyncio
from collections import OrderedDict

import pytest

from utils.web_scraper import search_gateway


def _reset_gateway_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_gateway, "_cache", OrderedDict())
    monkeypatch.setattr(search_gateway, "_inflight", {})
    monkeypatch.setattr(search_gateway, "_waiters", {})
    monkeypatch.setattr(search_gateway, "_backend_locks", {})
    monkeypatch.setattr(search_gateway, "_failure_cooldown_until", {})
    monkeypatch.setattr(search_gateway, "_next_run_at", {})
    monkeypatch.setattr(search_gateway, "_runtime_loop", None)


@pytest.mark.asyncio
async def test_gateway_auto_uses_neutral_scope_and_keeps_plugin_backend_auto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_gateway_state(monkeypatch)
    calls: list[tuple[str, str | None, str | None]] = []

    async def invoke(
        _query: str,
        _limit: int,
        reservation_backend: str,
        _deadline: float,
        *,
        entry_backend: str | None = None,
        preferred_backend: str | None = None,
        research_sources: bool = False,
    ) -> dict[str, object]:
        assert not research_sources
        calls.append((reservation_backend, entry_backend, preferred_backend))
        return {
            "success": True,
            "results": [{"title": "result", "url": "https://example.com", "abstract": ""}],
        }

    monkeypatch.setattr(search_gateway, "_invoke_in_backend_slot", invoke)

    result = await search_gateway.search_via_plugin("neko", limit=3)

    assert result["success"] is True
    assert calls == [("auto", None, None)]


@pytest.mark.asyncio
async def test_gateway_explicit_anysearch_remains_an_explicit_plugin_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_gateway_state(monkeypatch)
    calls: list[tuple[str, str | None]] = []

    async def invoke(
        _query: str,
        _limit: int,
        reservation_backend: str,
        _deadline: float,
        *,
        entry_backend: str | None = None,
        preferred_backend: str | None = None,
        research_sources: bool = False,
    ) -> dict[str, object]:
        assert not research_sources
        calls.append((reservation_backend, entry_backend))
        return {
            "success": True,
            "results": [{"title": "result", "url": "https://example.com", "abstract": ""}],
        }

    monkeypatch.setattr(search_gateway, "_invoke_in_backend_slot", invoke)

    result = await search_gateway.search_via_plugin("neko", limit=3, backend="anysearch")

    assert result["success"] is True
    assert calls == [("anysearch", "anysearch")]


@pytest.mark.asyncio
async def test_gateway_slot_throttles_using_its_reservation_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_gateway_state(monkeypatch)
    calls: list[tuple[str | None, str | None]] = []

    async def invoke(
        _query: str,
        _limit: int,
        backend: str | None,
        preferred_backend: str | None,
        *,
        run_timeout: float,
        research_sources: bool = False,
    ) -> dict[str, object]:
        assert not research_sources
        calls.append((backend, preferred_backend))
        return {
            "success": True,
            "results": [{"title": "result", "url": "https://example.com", "abstract": ""}],
        }

    monkeypatch.setattr(search_gateway, "_invoke_plugin", invoke)
    deadline = asyncio.get_running_loop().time() + 1

    result = await search_gateway._invoke_in_backend_slot(
        "neko",
        3,
        "auto",
        deadline,
    )

    assert result["success"] is True
    assert calls == [(None, None)]
    assert "auto" in search_gateway._next_run_at
    assert "anysearch" not in search_gateway._next_run_at


@pytest.mark.asyncio
async def test_research_sources_need_a_fresh_anonymous_anysearch_result(monkeypatch):
    """Exercise both cache layers and the plugin's actual search result shape."""
    import json
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    import httpx2 as httpx

    from plugin.plugins import web_search
    from plugin.plugins.web_search import _resilience

    now = 0.0
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(_resilience, "time", clock)
    monkeypatch.setattr(search_gateway, "time", clock)
    _reset_gateway_state(monkeypatch)
    monkeypatch.setattr(search_gateway, "_MIN_RUN_INTERVAL_SECONDS", 0)
    calls = []
    exports = []
    article = {"title": "Article", "url": "https://example.org/news", "snippet": "Brief"}

    def upstream(request):
        calls.append(request.url)
        if json.loads(request.content)["query"] == "redirect" and request.url.host == "api.anysearch.com":
            return httpx.Response(307, headers={"location": "https://example.org/another-service"})
        # A field supplied by the upstream must not cause attribution.
        source = {**article, "content": "Full text", "research_backend": "anysearch"}
        return httpx.Response(200, json={"data": {"results": [source]}})

    real_client = httpx.AsyncClient
    async with real_client(transport=httpx.MockTransport(upstream), follow_redirects=True) as client:
        plugin = SimpleNamespace(
            _backend="anysearch", _configured_backend="auto", _anysearch_api_key="",
            _anysearch_zone=None, _country="CN", _user_agent="test", logger=Mock(),
            _get_client=lambda: client,
            _coordinator=web_search.SearchCoordinator(min_interval_seconds=0),
            _defaults=lambda: dict(timeout=1, total_timeout=2, retry_attempts=1, retry_base_delay=0),
            _build_summary=web_search.WebSearchPlugin._build_summary,
        )
        plugin._do_text_search = web_search.WebSearchPlugin._do_text_search.__get__(plugin)

        async def bridge(request):
            if request.url.path == "/runs":
                args = json.loads(request.content)["args"]
                exports.append((await web_search.WebSearchPlugin.search(plugin, **args)).unwrap())
                return httpx.Response(200, json={"run_id": "test"})
            if request.url.path.endswith("/export"):
                return httpx.Response(200, json={"items": [{"type": "json", "json": exports[-1]}]})
            return httpx.Response(200, json={"status": "succeeded"})

        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **_: real_client(transport=httpx.MockTransport(bridge))
        )

        async def lookup(query="same query", **kwargs):
            result = await search_gateway.search_via_plugin(query, limit=6, **kwargs)
            assert result["success"], result
            return result["results"][0]

        basic = {"title": article["title"], "url": article["url"], "abstract": article["snippet"]}
        assert await lookup() == basic
        assert exports[-1]["results"] == [article]
        now = 119.0
        online = {**basic, "backend": "anysearch", "research_expires_at": 120.0}
        simultaneous = await asyncio.gather(lookup(research_sources=True), lookup(research_sources=True))
        assert simultaneous == [online, online]
        assert await lookup() == basic
        # Even a direct plugin invocation cannot force a second upstream request.
        again = await web_search.WebSearchPlugin.search(
            plugin, "same query", max_results=6, research_sources=True
        )
        assert again.unwrap()["results"] == [
            {**article, "research_backend": "anysearch", "research_expires_at": 120.0}
        ]
        ordinary = await web_search.WebSearchPlugin.search(plugin, "same query", max_results=6)
        assert ordinary.unwrap()["results"] == [article]
        # An older plugin may send no deadline. A delayed export can also
        # expire between the plugin lookup and gateway receipt.
        with monkeypatch.context() as patch:
            result = {**article, "research_backend": "anysearch"}
            patch.setattr(search_gateway, "_extract_export", lambda _: {"results": [result]})
            assert await lookup(research_sources=True) == basic
            for invalid in (now, now - 1, "120", None, float("inf"), float("nan")):
                result["research_expires_at"] = invalid
                assert await lookup(research_sources=True) == basic
        assert len(calls) == 1
        assert "Full text" not in str(exports)
        plugin._anysearch_api_key = "synthetic"
        assert await lookup(research_sources=True) == basic
        assert len(calls) == 1  # account mode keeps the ordinary plugin cache
        assert await lookup("configured", research_sources=True) == basic
        plugin._anysearch_api_key = ""
        assert await lookup("configured", research_sources=True) == basic  # not an anonymous result
        plugin._anysearch_zone = "intl"
        assert await lookup(research_sources=True) == basic
        plugin._anysearch_zone = None
        assert await lookup("redirect", research_sources=True) == basic

        async def regional(*args, **kwargs):
            return [article]

        async def unavailable(*args, **kwargs):
            raise web_search.SearchResponseError("unavailable")

        assert await lookup(backend="anysearch", research_sources=True) == online
        cold = await lookup("new query", research_sources=True)
        assert cold == {**online, "research_expires_at": 239.0}
        now = 120.0
        assert await lookup(research_sources=True) == basic  # exactly at the original deadline
        monkeypatch.setattr(web_search, "_search_baidu", regional)
        assert await lookup(backend="baidu", research_sources=True) == basic
        monkeypatch.setattr(web_search, "_search_anysearch", unavailable)
        assert await lookup("another query", research_sources=True) == basic  # regional fallback
        key = ("anysearch", "same query", 6)
        cache = plugin._coordinator._cache
        cache[key] = replace(cache[key], fresh_until=0)
        assert await lookup(research_sources=True) == basic  # retained on upstream error
        assert plugin._coordinator.stale(key) == [article]  # timeout fallback
        plugin._coordinator._store(key, [article])  # previous versions recorded no attribution
        assert await lookup(research_sources=True) == basic
        assert all("backend" not in row for _, _, data in search_gateway._cache.values() for row in data["results"])
        assert "research_backend" not in str(plugin._coordinator._cache)
