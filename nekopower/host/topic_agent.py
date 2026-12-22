"""A temporary read-only familiar. No task host, project, ledger or notifications."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from math import isfinite
from time import monotonic

from nekopower.host.local_research import Document, ResearchTurn, run_research
from nekopower.runtime.protocol import ModelConfig


async def memory_model() -> ModelConfig | None:
    """Use the same memory tier as the existing single-query topic fallback."""
    from nekopower.host.role_models import PluginModelSlots

    config = await PluginModelSlots().host_tier("memory")
    if not config or (not config.get("api_key") and config.get("provider_type") != "chatgpt"):
        return None
    # Reserve 256 output tokens for the old single query in a 3,000 token window.
    return ModelConfig(**config, max_output_tokens=686, request_timeout_seconds=6, max_retries=0)


def _track(turn: ResearchTurn) -> None:
    # LLMClientProvider suppresses the normal SDK hooks, so forward the
    # terminal usage once. Missing counts must not become a zero-token call.
    if turn.input_tokens is None or turn.output_tokens is None:
        return
    from utils.token_tracker import TokenTracker

    TokenTracker.get_instance().record(
        model=turn.model, prompt_tokens=turn.input_tokens, completion_tokens=turn.output_tokens,
        total_tokens=turn.input_tokens + turn.output_tokens, cached_tokens=turn.cached_tokens or 0,
        cache_write_tokens=turn.cache_write_tokens or 0, call_type="topic_research",
        source="nekopower", success=turn.status not in {"error", "aborted"},
    )


async def run_topic_agent(brief, session, *, search, on_turn, extract_anysearch=None):
    """One prompt, bounded sources and a provider owned by this invocation."""
    from config.prompts._locale import normalize_prompt_locale
    from config.prompts.prompts_research import RESEARCH_INSTRUCTIONS
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.tools import web

    config = await memory_model()
    if config is None or not session.active():
        return None

    # Across all requests, including repeated context and tool schemas. Leave
    # one small single-query derivation outside the research model's allowance.
    remaining = 24_576 - 2_048
    reserved = 0

    def admit(estimate):
        nonlocal remaining, reserved
        if not session.active() or estimate > remaining:
            return False
        remaining -= estimate
        reserved = estimate
        return True

    def record(turn):
        nonlocal remaining
        if turn.input_tokens is not None:
            remaining -= max(0, turn.input_tokens - reserved)
        on_turn(turn)
        _track(turn)

    queries = set()
    anonymous_sources: dict[str, float] = {}
    reads = 0

    async def lookup(query):
        query = " ".join(query.split())
        if not 2 <= len(query) <= 120 or len(queries) >= 2 or query.casefold() in queries:
            return []
        queries.add(query.casefold())
        try:
            async with asyncio.timeout(session.budget.per_call):
                response = await search(query, limit=6)
        except Exception:
            return []
        if not response.get("success") or not session.active():
            return []
        documents = []
        for row in response.get("results", ())[:6]:
            if not isinstance(row, Mapping) or not isinstance(row.get("title"), str):
                continue
            url = row.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            # Only the gateway can mark this invocation's anonymous results.
            deadline = row.get("research_expires_at")
            if row.get("backend") == "anysearch" and type(deadline) in (float, int) and isfinite(deadline):
                anonymous_sources[url] = deadline
            documents.append(Document(row["title"], url, ""))
        return documents

    async def read(doc):
        nonlocal reads
        if reads >= 4:
            return ""
        reads += 1
        try:
            async with asyncio.timeout(session.budget.per_call):
                try:
                    page = await web.fetch_page(doc.url, skip_proxied=True)
                except web.ProxyRequired:
                    # The model may choose a page after the plugin's original
                    # cache deadline. Never restart that clock at lookup time.
                    if (extract_anysearch is None or not session.active()
                            or monotonic() >= anonymous_sources.get(doc.url, 0.0)):
                        return ""
                    text = await extract_anysearch(doc.url)
                    return text if session.active() and isinstance(text, str) else ""
                if not session.active() or not 200 <= page.status < 300:
                    return ""
                if page.kind == "html":
                    text = await asyncio.to_thread(web.html_to_markdown, page.content)
                    return "" if text == web.WEB_FETCH_HTML_OMITTED else text
                return page.content
        except Exception:
            # A source error is not a document. Do not feed exception text to a model.
            return ""

    # Do not share conversation history, previous hints or a persistent session.
    prompt = RESEARCH_INSTRUCTIONS[normalize_prompt_locale(brief.lang)]
    request = replace(brief, interest=brief.interest[:512], floor_angle="",
                      keywords=tuple(k[:128] for k in brief.keywords[:8]))
    provider = LLMClientProvider(config, admit_single_attempt=admit)
    try:
        return await run_research(
            request, session, provider=provider, model=config.model, system=prompt,
            lookup=lookup, read_body=read, on_turn=record,
        )
    finally:
        await provider.aclose()
