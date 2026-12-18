"""Optional local research for a topic. The pool owns persistence and cleanup."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from main_logic.research.session import Brief, Budget, Executor, ResearchBusy, ResearchSession, fit_material
from main_logic.research.store import ResearchStore
from main_logic.role_runtime import resources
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
    available: Callable[[], bool] | None = None
    cache_source: str | None = None


ResearchStatus = Literal["cached", "researched", "missing_executor", "fallback", "interrupted", "timeout", "busy"]


@dataclass(frozen=True, slots=True)
class OrdinaryTopicsOnly:
    """The role is known, but the host cannot release research for it."""

    owner: RoleRuntime


# An unavailable manager may return. A disabled runtime cannot attest to a role.
Resolution = ResearchBinding | OrdinaryTopicsOnly | Literal["disabled"] | None
Resolver = Callable[[str], Resolution]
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
        self._uncleared: set[str | None] = set()

    def _invalidate(self, name: str | None) -> None:
        if self._store is not None:
            self._uncleared.add(name)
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
                # Keep the handle for an explicit retry, but do not reuse stale rows.
                _LOG.warning("Research cache cleanup incomplete (%s)", type(exc).__name__)
            else:
                if name is None:
                    self._uncleared.clear()
                else:
                    self._uncleared.discard(name)

    def purge(self, name: str | None = None) -> None:
        self._invalidate(name)
        self._clear(name)

    async def purge_async(self, name: str | None = None) -> None:
        self._invalidate(name)
        if self._store is not None:
            await asyncio.to_thread(self._clear, name)

    def _binding(self, name: str) -> Resolution:
        resolve = self._resolve or _resolve
        if resolve is None:
            return None
        try:
            return resolve(name)
        except Exception as exc:
            _LOG.debug("Local topic research unavailable (%s)", type(exc).__name__)
            return None

    def delivery_state(
        self, name: str, material: Mapping[str, object],
    ) -> Literal["ready", "unavailable", "replaced", "disabled", "ordinary_only"]:
        """Interrupted work, completed reports and alternatives share one role."""
        role_id = material.get("_topic_role_id")
        if role_id is None:
            return "ready"
        binding = self._binding(name)
        if binding == "disabled":
            return "disabled"
        if binding is None or not binding.owner.current():
            return "unavailable"
        if binding.owner.kernel.role_id != role_id:
            return "replaced"
        if (isinstance(binding, ResearchBinding) and "_research_source" in material
                and material["_research_source"] != binding.cache_source):
            return "ordinary_only"
        if isinstance(binding, OrdinaryTopicsOnly) and (
            material.get("_research_ready") or not material.get("deep_search_done")
        ):
            return "ordinary_only"
        return "ready"

    def fallback_slot(self, name: str):
        """A released model turn cannot lend its slot to the single-query fallback."""
        binding = self._binding(name)
        if not isinstance(binding, ResearchBinding) or not binding.owner.current():
            return nullcontext(False)
        return resources.inference_budget.attempt(binding.owner.kernel.role_id, "research")

    async def prepare(
        self, name: str, material: dict, lang: str, *,
        current: Callable[[], bool],
        fallback: Callable[[dict], Awaitable[bool | None]],
    ) -> ResearchStatus | None:
        """Keep the admitted role across interruptions, before any report exists."""
        binding = self._binding(name)
        role_id = material.get("_topic_role_id")
        if role_id is not None and (
            not isinstance(binding, ResearchBinding) or binding.owner.kernel.role_id != role_id
        ):
            return "interrupted"
        if not isinstance(binding, ResearchBinding):
            return None
        if binding.execute is None and self._store is None:
            return "missing_executor"
        owner = binding.owner
        revision = owner.input_revision
        reload_generation = owner.reload_generation
        reset, generation = self._reset, self._purged.get(name, 0)
        brief = Brief(
            str(material.get("interest") or "").strip(), lang,
            tuple(str(k) for k in material.get("keywords") or ()),
            str(material.get("online_angle") or ""),
        )
        if not brief.interest:
            return None
        # Pin before the first await. An interrupted read has no report to carry
        # its identity, and a later manager may have the same display name.
        material["_topic_role_id"] = owner.kernel.role_id

        def unchanged():
            return (
                reset == self._reset and generation == self._purged.get(name, 0)
                and not owner.closed and owner.input_revision == revision
                and owner.reload_generation == reload_generation and current()
            )

        def live():
            return unchanged() and owner.current() and (binding.available is None or binding.available())

        loop = asyncio.get_running_loop()

        try:
            async with asyncio.timeout(binding.budget.total) as budget_timeout:
                def deadline_reached() -> bool:
                    when = budget_timeout.when()
                    return budget_timeout.expired() or (when is not None and loop.time() >= when)

                try:
                    status, result = await self._run(
                        binding, name, brief, live, unchanged,
                        deadline_reached=deadline_reached,
                    )
                except ResearchBusy:
                    status, result = "busy", None
                except Exception as exc:
                    _LOG.debug("Local topic research incomplete (%s)", type(exc).__name__)
                    status, result = "fallback", None
                if not live() or status == "interrupted":
                    return "interrupted"
                if deadline_reached():
                    return "timeout"
                if status == "busy":
                    # Preserve the floor. A fallback would bypass the shared slot.
                    return status
                if result is None:
                    if binding.execute is None:
                        return "missing_executor"
                    # Preserve the floor even if the total deadline cancels a partial fallback.
                    result = deepcopy(material)
                    if await fallback(result) is False:
                        return "busy"
                    if not live():
                        return "interrupted"
                    if deadline_reached():
                        return "timeout"
                material.update(result)
                if status in ("cached", "researched"):
                    material["_research_ready"] = True
                    # A queued report must still match the selected source when released.
                    if material.get("status") == "pending":
                        material["_research_source"] = binding.cache_source
                return status
        except TimeoutError:
            return "interrupted" if not live() else "timeout"

    async def _run(
        self, binding, name, brief, live, unchanged, *,
        deadline_reached: Callable[[], bool] = lambda: False,
    ):
        owner = binding.owner
        role_id = owner.kernel.role_id
        store = None if None in self._uncleared or name in self._uncleared else self._store

        scope = {"source": binding.cache_source} if binding.cache_source else {}

        async def collect(active):
            if store is not None:
                try:
                    saved = await asyncio.to_thread(store.read, name, role_id, brief, **scope)
                except (OSError, sqlite3.Error) as exc:
                    _LOG.warning("Research cache read failed (%s)", type(exc).__name__)
                    saved = None
                if saved is not None or not active():
                    return saved, True
            if binding.execute is None or deadline_reached():
                return None, False
            session = ResearchSession(
                binding.budget, current=active,
                attempt=lambda: resources.inference_budget.attempt(role_id, "research"),
            )
            finding = await session.run(brief, binding.execute)
            return finding, False

        with _PARTITION.work(owner, preemptible=True) as branch:
            result = await _PARTITION.wait_read(owner, branch, collect, current=live)
            if result is None or not live():
                return "interrupted", None  # Never revive this attempt with the fallback.
            if deadline_reached():
                return "timeout", None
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
            if deadline_reached():
                return "timeout", None
            fit_material(material, _PARTITION.max_bytes)
            version = owner.kernel.publish(
                branch, material, ttl=_PARTITION.ttl, expected_revision=0
            )
            payload = owner.kernel.read(
                owner.root, branch, revision=version, max_bytes=_PARTITION.max_bytes
            )
            if not payload:
                return "interrupted", None
            if not cached and store is not None:
                try:
                    await asyncio.to_thread(
                        store.save, name, role_id, brief, finding, current=unchanged, **scope,
                    )
                except (OSError, sqlite3.Error) as exc:
                    # The report was already published and read. Avoid a second query.
                    _LOG.warning("Research cache write failed (%s)", type(exc).__name__)
            return ("cached" if cached else "researched"), payload
