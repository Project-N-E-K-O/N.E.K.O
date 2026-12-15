"""Read-only character projection for non-desktop dialogue entrances."""
from collections.abc import Awaitable, Callable

from config.prompts.character_dialogue import build_character_dialogue_prompt
from config.prompts.prompts_sys import normalize_sys_prompt_locale

CharacterPersonaProvider = Callable[[str, str | None], Awaitable[str]]


async def configured_character_persona(name: str, language: str | None = None) -> str:
    # Lazy import: merely building a host must not read or repair character files.
    from utils.config_manager import get_config_manager
    from utils.language_utils import get_global_language_full

    prompt = await get_config_manager(migrate=False).aget_dialogue_character_prompt(name)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("character_persona_unavailable")
    language = language or get_global_language_full()
    # No owner profile is exposed here. Resolve only the two known template
    # placeholders; JSON braces and user-authored examples remain literal.
    owner_label = "主人" if normalize_sys_prompt_locale(language) in {"zh", "zh-TW"} else "the owner"
    prompt = prompt.replace("{MASTER_NAME}", owner_label).replace("{LANLAN_NAME}", name)
    return build_character_dialogue_prompt(
        name, prompt, language=language, task_mode="unavailable",
    )
