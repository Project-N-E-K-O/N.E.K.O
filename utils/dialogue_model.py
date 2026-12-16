"""Main character text-model configuration, without a desktop session or context."""

from __future__ import annotations

from typing import Any


async def configured_character_model() -> dict[str, Any] | None:
    """Read the same conversation tier/snapshot as the desktop Offline VLM path.

    Do not use agent presets, plugin slots, or a fallback task model. No desktop
    history, TTS, websocket callbacks, or owner memory are instantiated here.
    Credentials are transient: callers must persist only model identity metadata.
    """
    from utils.config_manager import get_config_manager

    manager = get_config_manager(migrate=False)
    await manager.aensure_region_resolved()
    snapshot = await manager.aget_core_config()
    config = await manager.aget_model_api_config("conversation", core_config=snapshot)
    if not config or not config.get("model") or not config.get("base_url"):
        return None
    result = {
        key: config.get(key)
        for key in ("model", "base_url", "api_key", "provider_type", "api_protocol")
    }
    # Optional host-configured context size belongs to local admission, not
    # the provider factory. Never infer a large window from a model name.
    if "context_window" in config:
        result["context_window"] = config["context_window"]
    return result
