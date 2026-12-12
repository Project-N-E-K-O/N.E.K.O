"""Host-only model routing for registered native platform dialogue sessions.

The channel binding and transport owner are checked from the ledger, never from
message fields. Keep this outside plugin model-slot resolution: conversation is
not a new plugin-selectable tier. The existing runtime remains the bounded executor.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from nekopower.host.ledger import Ledger, Session, SESSION_KIND_DIALOGUE
from nekopower.host.platform_adapters import PlatformAdapterRegistry
from nekopower.host.role_models import Choice, is_free_key, model_ident

logger = logging.getLogger(__name__)
CHARACTER_MODEL_TIER = "conversation"


def unavailable_character_model() -> Choice:
    return Choice(
        slot="",
        agent=False,
        name="",
        ident="",
        free=False,
        config=None,
        tier=CHARACTER_MODEL_TIER,
    )


class PlatformDialogueModels:
    def __init__(
        self,
        ledger: Ledger,
        registry: PlatformAdapterRegistry,
        provider: Callable[[], Awaitable[dict[str, Any] | None]],
    ) -> None:
        self._ledger = ledger
        self._registry = registry
        self._provider = provider

    async def choice(self, session: Session) -> Choice | None:
        """None means ordinary routing; an empty Choice means fail closed.

        Explicit user session overrides remain in force. Otherwise native defaults
        follow the main character model each turn, including old Messenger sessions.
        Persisted conversation sessions never silently fall back to the task model
        when a platform is removed, disabled, or rebound to a plugin.
        """
        if session.kind != SESSION_KIND_DIALOGUE or session.model_set:
            return None
        # PROMPT-INTEGRATION: core.model. Source and model choice are host-owned;
        # persona/context continue to be assembled by core.character + scoped policy.
        binding = await self._ledger.get_channel_binding_by_session(session.id)
        choice = await self.choice_for_channel(binding.channel_kind if binding else "")
        if choice is None and session.model_tier == CHARACTER_MODEL_TIER:
            return unavailable_character_model()
        return choice

    async def choice_for_channel(self, channel_kind: str) -> Choice | None:
        """Probe the same host-owned route before a dialogue session exists."""
        source = self._registry.source_for_channel_kind(channel_kind)
        native = False
        if source is not None:

            def owned(conn):
                return (
                    conn.execute(
                        "SELECT 1 FROM plugin_platform_bindings "
                        "WHERE platform = ? AND plugin_id = ? AND enabled = 1",
                        (source.platform, source.binding_id),
                    ).fetchone()
                    is not None
                )

            native = await self._ledger.run(owned)
        if not native:
            return None
        return await character_model_choice(self._provider)


async def character_model_choice(provider) -> Choice:
    """Resolve the bounded host character configuration for hot and cold probes."""
    try:
        raw = await provider()
        if (
            not raw
            or not raw.get("model")
            or not str(raw.get("base_url") or "")
            .lower()
            .startswith(("http://", "https://"))
        ):
            return unavailable_character_model()
        # Allowlist transport fields; never inherit plugin fallback_model or
        # provider-defined unbounded limits into the character route.
        config = {
            key: raw[key]
            for key in (
                "model",
                "base_url",
                "api_key",
                "provider_type",
                "api_protocol",
                "supports_images",
            )
            if key in raw
        }
        return Choice(
            slot="",
            agent=False,
            name=str(config["model"]),
            ident=model_ident(config["base_url"], config["model"]),
            free=is_free_key(config.get("api_key")),
            config=config,
            tier=CHARACTER_MODEL_TIER,
        )
    except Exception as exc:  # cancellation propagates; never log credential-bearing exception text
        logger.warning(
            "Character model configuration unavailable (exc_type=%s)",
            type(exc).__name__,
        )
        return unavailable_character_model()
