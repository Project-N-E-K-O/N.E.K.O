"""Lazy, optional research binding. Never construct a task host at startup."""
from __future__ import annotations

import hashlib
import json
import os
from functools import partial

from main_logic.role_runtime import resources, settings
from main_logic.role_runtime.runtime import get_runtime
from main_logic.topic.research import OrdinaryTopicsOnly, ResearchBinding, register_research_resolver


def _record(role_id, turn):
    resources.inference_budget.record_usage(
        role_id, "research", input_tokens=turn.input_tokens, output_tokens=turn.output_tokens,
        cached_tokens=turn.cached_tokens, cache_write_tokens=turn.cache_write_tokens,
    )


def install_local_research(manager, *, provider, model, system, documents) -> bool:
    """Explicit document snapshots take precedence over the ordinary web route."""
    if not _enabled():
        return False
    owner = get_runtime(manager)
    if owner is None or owner.component("local_research") is not None:
        return False
    from nekopower.host.local_research import local_research

    execute = local_research(
        provider=provider, model=model, system=system, documents=documents,
        on_turn=partial(_record, owner.kernel.role_id),
    )
    if execute is None:
        return False
    catalog = documents[:128]
    # Keep only a digest, never the snapshot text, in the report key.
    digest = hashlib.sha256()
    for doc in catalog:
        digest.update(json.dumps([doc.title, doc.url, doc.kind, doc.body]).encode())
    binding = ResearchBinding(
        owner, execute, local_media=_local_media(catalog),
        cache_source=f"snapshot:{digest.hexdigest()}",
        available=lambda: _enabled() and (not hasattr(manager, "agent_flags") or _can_research(manager)),
    )
    owner.attach("local_research", binding)
    return True


def _enabled() -> bool:
    return settings.full_enabled() and os.getenv("NEKO_RESEARCH") == "1"


def _can_research(manager) -> bool:
    flags = getattr(manager, "agent_flags", None) or {}
    return flags.get("agent_enabled") is True and flags.get("user_plugin_enabled") is True


def register_topic_research(get_manager) -> None:
    def resolve(name):
        if not _enabled():
            return "disabled"
        manager = get_manager(name)
        if manager is None or manager.lanlan_name != name:
            return None
        owner = get_runtime(manager)
        if owner is None:
            return None
        local = owner.component("local_research")
        if hasattr(manager, "agent_flags") and not _can_research(manager):
            return OrdinaryTopicsOnly(owner)
        if local is not None:
            return local
        # A local-only host without the session switches can still read its cache.
        if not hasattr(manager, "agent_flags"):
            return ResearchBinding(owner)

        def available():
            return (_enabled() and _can_research(manager) and get_manager(name) is manager
                    and owner.component("local_research") is None)

        async def execute(brief, session):
            # Called only inside a live research partition and after a cache miss.
            from nekopower.host.topic_agent import run_topic_agent
            from utils.web_scraper.research_extract import extract_anysearch_page
            from utils.web_scraper.search_gateway import search_via_plugin

            return await run_topic_agent(
                brief, session, search=partial(search_via_plugin, research_sources=True),
                extract_anysearch=extract_anysearch_page,
                on_turn=partial(_record, owner.kernel.role_id),
            )

        return ResearchBinding(owner, execute, available=available, cache_source="web")

    register_research_resolver(resolve)


def _local_media(documents):
    """Expose only the existing snapshot to topic media selection."""
    def fetcher(kind):
        async def fetch(query, limit):
            items = [
                {"title": doc.title, "url": doc.url} for doc in documents
                if doc.kind == kind and query.casefold() in doc.title.casefold()
            ][:limit]
            return {"success": bool(items), "data": items, "search": {"results": items}}
        return fetch

    return {doc.kind: fetcher(doc.kind) for doc in documents if doc.kind in {
        "video", "music", "meme", "news",
    }}
