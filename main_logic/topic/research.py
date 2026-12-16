"""Optional local research for a topic. The pool owns persistence and cleanup."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from main_logic.research.session import Brief, Budget, Executor, ResearchSession
from main_logic.research.store import ResearchStore
from main_logic.role_runtime.partitions import Partition
from main_logic.role_runtime.runtime import RoleRuntime
from main_logic.topic.materials import Fetcher, enrich_topic_materials_online

_LOG = logging.getLogger(__name__)
_PARTITION = Partition("research", priority=15, ttl=30, max_bytes=8192)


@dataclass(frozen=True, slots=True)
class ResearchBinding:
    owner: RoleRuntime
    execute: Executor | None = None
    budget: Budget = Budget()
    local_media: Mapping[str, Fetcher] | None = None


ResearchStatus = Literal["cached", "researched", "missing_executor", "fallback", "interrupted", "timeout"]
Resolver = Callable[[str], ResearchBinding | None]
_resolve: Resolver | None = None


def register_research_resolver(resolve: Resolver | None) -> None:
    global _resolve
    _resolve = resolve


class TopicResearch:
    def __init__(self, signal_path, resolve: Resolver | None = None):
        self._resolve = resolve
        self._store = (
            ResearchStore(Path(signal_path).with_suffix(".research.sqlite3"))
            if signal_path else None
        )
        self._reset = 0
        self._purged: dict[str, int] = defaultdict(int)

    def _invalidate(self, name: str | None) -> None:
        if name is None:
            self._reset += 1
        else:
            self._purged[name] += 1

    def _clear(self, name: str | None) -> None:
        store = self._store
        if store is not None:
            try:
                store.purge(name)
            except (OSError, sqlite3.Error) as exc:
                # Cache failure must not interrupt the pool's own character cleanup.
                self._store = None
                _LOG.warning("Research cache cleanup incomplete (%s)", type(exc).__name__)

    def purge(self, name: str | None = None) -> None:
        self._invalidate(name)
        self._clear(name)

    async def purge_async(self, name: str | None = None) -> None:
        self._invalidate(name)
        if self._store is not None:
            await asyncio.to_thread(self._clear, name)

    async def prepare(
        self, name: str, material: dict, lang: str, *,
        current: Callable[[], bool], fallback: Callable[[dict], Awaitable[None]],
    ) -> ResearchStatus | None:
        """Report the actual source without adding internal fields to the candidate."""
        resolve = self._resolve or _resolve
        if resolve is None:
            return None
        try:
            binding = resolve(name)
        except Exception as exc:
            _LOG.debug("Local topic research unavailable (%s)", type(exc).__name__)
            return None
        if binding is None:
            return None
        if binding.execute is None and self._store is None:
            return "missing_executor"
        owner = binding.owner
        revision = owner.input_revision
        reset, generation = self._reset, self._purged.get(name, 0)
        brief = Brief(
            str(material.get("interest") or "").strip(), lang,
            tuple(str(k) for k in material.get("keywords") or ()),
            str(material.get("online_angle") or ""),
        )
        if not brief.interest:
            return None

        def unchanged():
            return (
                reset == self._reset and generation == self._purged.get(name, 0)
                and not owner.closed and owner.input_revision == revision and current()
            )

        def live():
            return unchanged() and owner.current()

        try:
            async with asyncio.timeout(binding.budget.total):
                try:
                    status, result = await self._run(binding, name, brief, live, unchanged)
                except Exception as exc:
                    _LOG.debug("Local topic research incomplete (%s)", type(exc).__name__)
                    status, result = "fallback", None
                if not live() or status == "interrupted":
                    return "interrupted"
                if result is None:
                    if binding.execute is None:
                        return "missing_executor"
                    # Preserve the floor even if the total deadline cancels a partial fallback.
                    result = deepcopy(material)
                    await fallback(result)
                    if not live():
                        return "interrupted"
                material.update(result)
                return status
        except TimeoutError:
            return "timeout"

    async def _run(self, binding, name, brief, live, unchanged):
        owner = binding.owner
        role_id = owner.kernel.role_id
        store = self._store

        async def collect(active):
            if store is not None:
                saved = await asyncio.to_thread(store.read, name, role_id, brief)
                if saved is not None or not active():
                    return saved, True
            if binding.execute is None:
                return None, False
            finding = await ResearchSession(binding.budget).run(brief, binding.execute)
            return finding, False

        with _PARTITION.work(owner, preemptible=True) as branch:
            result = await _PARTITION.wait_read(owner, branch, collect, current=live)
            if result is None or not live():
                return "interrupted", None  # Never revive this attempt with the fallback.
            finding, cached = result
            if finding is None:
                return "fallback", None
            material = finding.material(brief)
            if binding.local_media and finding.media_intent:
                rows = await enrich_topic_materials_online(
                    [{"interest": brief.interest, "keywords": list(brief.keywords)}],
                    fetchers=binding.local_media, media_intent=finding.media_intent,
                    lang=brief.lang, max_materials=1,
                )
                links = material["material_hint"]["links"]
                seen = {row["url"] for row in links}
                for row in rows[0].get("material_hint", {}).get("links", []):
                    if row["url"] and row["url"] not in seen and len(links) < 4:
                        seen.add(row["url"])
                        links.append(row)
            if not live():
                return "interrupted", None
            version = owner.kernel.publish(
                branch, material, ttl=_PARTITION.ttl, expected_revision=0
            )
            payload = owner.kernel.read(
                owner.root, branch, revision=version, max_bytes=_PARTITION.max_bytes
            )
            if not payload:
                return "interrupted", None
            if not cached and store is not None:
                await asyncio.to_thread(
                    store.save, name, role_id, brief, finding, current=unchanged,
                )
            return ("cached" if cached else "researched"), payload
