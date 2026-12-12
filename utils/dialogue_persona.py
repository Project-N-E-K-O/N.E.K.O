"""Read-only character projection for non-desktop dialogue entrances."""
from collections.abc import Awaitable, Callable

from config.prompts.character_dialogue import build_character_dialogue_prompt

CharacterPersonaProvider = Callable[[str, str | None], Awaitable[str]]


async def configured_character_persona(name: str, language: str | None = None) -> str:
    # Lazy import: merely building a host must not read or repair character files.
    from utils.config_manager import get_config_manager
    from utils.language_utils import get_global_language_full

    prompt = await get_config_manager().aget_dialogue_character_prompt(name)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("character_persona_unavailable")
    return build_character_dialogue_prompt(
        name, prompt, language=language or get_global_language_full(), task_mode="unavailable",
    )
