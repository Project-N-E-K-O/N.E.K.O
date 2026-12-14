"""Host-owned platform contracts and registry; no model/persona/memory implementation.

Adapters normalize transport events and use the shared channel boundary. A source
is trusted host configuration, never a field deserialized from an inbound message.
The existing channel engine remains behind that boundary during core-dialogue migration.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict, NotRequired, runtime_checkable

from nekopower.host.platform_input import PlatformAttachment

logger = logging.getLogger(__name__)
_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
# Platform namespaces must also fit the shared channel storage/ingress contract.
_PLATFORM_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_STATES = frozenset({"stopped", "connecting", "connected", "reconnecting", "error"})


@dataclass(frozen=True)
class PlatformSource:
    platform: str
    # Only enable when native delivery proves the bot was admitted to the group.
    # This never grants owner identity, tool access, or overrides local revocation.
    group_delivery_is_admission: bool = False

    def __post_init__(self) -> None:
        if type(self.group_delivery_is_admission) is not bool:
            raise ValueError("invalid_group_admission")
        if not _PLATFORM_ID.fullmatch(self.platform):
            raise ValueError("invalid_platform")

    def matches_channel_kind(self, channel_kind: str) -> bool:
        return channel_kind in (f"ext_{self.platform}_dm", f"ext_{self.platform}_group")

    @property
    def binding_id(self) -> str:
        return f"@host:{self.platform}"


class PlatformMessage(TypedDict):
    """Normalized platform event; the shared ingress validates all values before use."""
    platform: str
    chat_type: Literal["dm", "group"]
    external_chat_id: str
    sender_id: str
    sender_name: str
    external_message_id: str
    text: str
    mentioned: bool
    attachments: NotRequired[list[PlatformAttachment]]
    quoted_message_id: NotRequired[str]


@dataclass(frozen=True)
class PlatformDescriptor:
    id: str
    source: PlatformSource
    name: str
    description: str
    mark: str
    capabilities: tuple[str, ...] = ("text",)

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.id):
            raise ValueError("invalid_adapter_id")

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "platform": self.source.platform, "name": self.name,
                "description": self.description, "mark": self.mark,
                "capabilities": list(self.capabilities)}


class PlatformAdapter(Protocol):
    async def snapshot(self) -> dict[str, Any]: ...
    async def start(self) -> dict[str, Any]: ...
    async def stop(self) -> dict[str, Any]: ...
    async def restore_connection(self) -> None: ...
    async def close(self) -> None: ...


@runtime_checkable
class GenerationAwarePlatformAdapter(Protocol):
    """Optional explicit restore contract that checks lifecycle intent after awaits."""

    lifecycle_generation: int

    async def restore_connection_for_generation(self, *, expected_generation: int) -> None: ...


class PlatformStateEvents:
    """Payload-free invalidations on the owning event loop; subscribers reread safe state."""

    def __init__(self) -> None:
        self._listeners: set[Callable[[], None]] = set()

    def subscribe_changes(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(callback)
        return lambda: self._listeners.discard(callback)

    def notify_changed(self) -> None:
        for callback in tuple(self._listeners):
            try:
                callback()
            except Exception:
                logger.warning("Platform state listener failed", exc_info=False)


class PlatformAdapterRegistry(PlatformStateEvents):
    """One registry owns discovery and lifecycle. No transport-specific branching.

    Only host code registers implementations, not plugins or console payloads.
    Public summaries are allowlisted: raw snapshots may contain private config.
    """

    def __init__(self, *, timeout: float = 5.0):
        super().__init__()
        self._unsubscribers: list[Callable[[], None]] = []
        self._entries: dict[str, tuple[PlatformDescriptor, PlatformAdapter]] = {}
        self._timeout = timeout
        self._closed = False
        self._generations: dict[str, int] = {}
        self._initial_generations: dict[str, tuple[int, int | None]] = {}

    def register(self, descriptor: PlatformDescriptor, adapter: PlatformAdapter) -> None:
        if self._closed:
            raise RuntimeError("platform_registry_closed")
        if descriptor.id in self._entries or any(
            d.source.platform == descriptor.source.platform for d, _ in self._entries.values()
        ):
            raise ValueError("duplicate_platform_adapter")
        self._entries[descriptor.id] = (descriptor, adapter)
        self._initial_generations[descriptor.id] = (0, getattr(adapter, "lifecycle_generation", None))
        subscribe = getattr(adapter, "subscribe_changes", None)
        if callable(subscribe):
            self._unsubscribers.append(subscribe(self.notify_changed))
        self.notify_changed()

    def notify_enabled_changed(self) -> None:
        """Notify parked adapters on the owning loop; a changed predicate is not an event.

        Prefer the adapter's enabled-event subscription; retain wake() for legacy
        adapters. Do not start adapters or alter saved intent.
        """
        if self._closed:
            return
        for _descriptor, adapter in self._entries.values():
            wake = getattr(adapter, "notify_enabled_changed", None)
            if not callable(wake):
                wake = getattr(adapter, "wake", None)
            if callable(wake):
                try:
                    wake()
                except Exception:
                    logger.warning("Platform switch notification failed", exc_info=False)
        self.notify_changed()

    @property
    def closed(self) -> bool:
        return self._closed

    def get(self, adapter_id: str) -> PlatformAdapter:
        return self._entries[adapter_id][1]

    def source_for_channel_kind(self, channel_kind: str) -> PlatformSource | None:
        """Resolve only exact registered native channel kinds, not an ext_ prefix."""
        for descriptor, _adapter in self._entries.values():
            source = descriptor.source
            if source.matches_channel_kind(channel_kind):
                return source
        return None

    async def _summary(self, descriptor: PlatformDescriptor, adapter: PlatformAdapter) -> dict[str, Any]:
        result = descriptor.public()
        try:
            snapshot = await asyncio.wait_for(adapter.snapshot(), timeout=self._timeout)
            state = snapshot.get("state")
            if state not in _STATES or type(snapshot.get("configured")) is not bool:
                raise ValueError("invalid_platform_status")
            result.update(state=state, configured=snapshot["configured"], status_error=False)
        except Exception:
            # A broken platform must not hide others or expose exception/credential bodies.
            result.update(state="unknown", configured=False, status_error=True)
        return result

    async def snapshot(self, adapter_id: str) -> dict[str, Any]:
        return await self._summary(*self._entries[adapter_id])

    async def snapshots(self) -> list[dict[str, Any]]:
        return list(await asyncio.gather(*(self._summary(*entry) for entry in self._entries.values())))

    async def control(self, adapter_id: str, action: str) -> dict[str, Any]:
        if action not in {"start", "stop"}:
            raise ValueError("invalid_platform_action")
        adapter = self.get(adapter_id)
        if self._closed:
            raise RuntimeError("platform_registry_closed")
        self._generations[adapter_id] = self._generations.get(adapter_id, 0) + 1
        try:
            await asyncio.wait_for(getattr(adapter, action)(), timeout=15)
        finally:
            self.notify_changed()
        return await self.snapshot(adapter_id)

    def initial_lifecycle_generations(self) -> dict[str, tuple[int, int | None]]:
        """Cold restore is allowed only if no lifecycle intent changed since registration."""
        return dict(self._initial_generations)

    def lifecycle_generations(self) -> dict[str, tuple[int, int | None]]:
        return {key: (self._generations.get(key, 0), getattr(adapter, "lifecycle_generation", None))
                for key, (_, adapter) in self._entries.items()}

    async def _lifecycle(self, method: str, ids: tuple[str, ...], *, generations=None) -> None:
        async def run(adapter_id: str) -> None:
            try:
                adapter = self.get(adapter_id)
                restore = getattr(adapter, method)
                kwargs = {}
                if generations is not None:
                    expected = generations.get(adapter_id)
                    if expected is None or self.lifecycle_generations().get(adapter_id) != expected:
                        return
                    if (method == "restore_connection" and expected[1] is not None
                            and isinstance(adapter, GenerationAwarePlatformAdapter)):
                        restore = adapter.restore_connection_for_generation
                        kwargs["expected_generation"] = expected[1]
                await asyncio.wait_for(restore(**kwargs), timeout=15)
            except Exception as exc:
                logger.warning("Platform lifecycle failed: adapter=%s operation=%s type=%s",
                               adapter_id, method, type(exc).__name__)
        await asyncio.gather(*(run(adapter_id) for adapter_id in ids))

    async def restore_connections(self, adapter_ids: tuple[str, ...] | None = None, *, generations=None) -> None:
        if not self._closed:
            await self._lifecycle("restore_connection", tuple(self._entries) if adapter_ids is None else adapter_ids,
                                  generations=generations)

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.notify_changed()
            try:
                await self._lifecycle("close", tuple(self._entries))
            finally:
                for unsubscribe in self._unsubscribers:
                    unsubscribe()
                self._unsubscribers.clear()


@dataclass(frozen=True)
class PlatformDefinition:
    descriptor: PlatformDescriptor
    create: Callable[..., PlatformAdapter]
    should_restore: Callable[[Callable[[], Path]], Awaitable[bool]]


def build_platform_registry(root: Callable[[], Path], bridge: Any, *, definitions: tuple[PlatformDefinition, ...] = (), enabled: Callable[[], bool] | None = None) -> PlatformAdapterRegistry:
    registry = PlatformAdapterRegistry()
    for definition in definitions:
        registry.register(definition.descriptor, definition.create(root, bridge, enabled=enabled))
    return registry


async def configured_platform_ids(root: Callable[[], Path], *, definitions: tuple[PlatformDefinition, ...] = ()) -> tuple[str, ...]:
    """Cold startup probe: reading the catalog must not build the host or connect."""
    ids = []
    for definition in definitions:
        try:
            if await asyncio.wait_for(definition.should_restore(root), timeout=5):
                ids.append(definition.descriptor.id)
        except Exception as exc:
            logger.warning("Platform startup probe failed: adapter=%s type=%s",
                           definition.descriptor.id, type(exc).__name__)
    return tuple(ids)
