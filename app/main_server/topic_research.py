"""Lazy, optional binding of role-local research. Never construct a service here."""
from __future__ import annotations

import os

from main_logic.role_runtime import resources, settings
from main_logic.role_runtime.runtime import get_runtime
from main_logic.topic.research import ResearchBinding, register_research_resolver


def install_local_research(manager, *, provider, model, system, documents) -> bool:
    """Called by an existing local host with its own read-only source snapshot."""
    if not _enabled():
        return False
    owner = get_runtime(manager)
    if owner is None:
        return False
    from nekopower.host.local_research import local_research

    role_id = owner.kernel.role_id

    def record(turn):
        resources.inference_budget.record_usage(
            role_id, "research", input_tokens=turn.input_tokens, output_tokens=turn.output_tokens,
            cached_tokens=turn.cached_tokens, cache_write_tokens=turn.cache_write_tokens,
        )

    execute = local_research(
        provider=provider, model=model, system=system, documents=documents, on_turn=record,
    )
    if execute is None:
        return False
    binding = ResearchBinding(owner, execute, local_media=_local_media(documents[:128]))
    owner.attach("local_research", binding)
    return True


def _enabled() -> bool:
    return settings.enabled() and os.getenv("NEKO_RESEARCH") == "1"


def register_topic_research(get_manager) -> None:
    def resolve(name):
        if not _enabled():
            return None
        manager = get_manager(name)
        if manager is None or manager.lanlan_name != name:
            return None
        owner = get_runtime(manager)
        if owner is None:
            return None
        # The application can reuse prior evidence after a restart, including
        # when a familiar has not supplied an executor for this role yet.
        return owner.component("local_research") or ResearchBinding(owner)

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
