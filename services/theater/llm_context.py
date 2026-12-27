"""Persona reading and prompt-text budget helpers for Numeric v2."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from config import get_character_gender, get_character_nickname
from utils.tokenize import truncate_to_tokens


# These are existing character-card fields, not a semantic classifier for arbitrary
# memories. Sharing the allowlist with Actor keeps card fallback and prompt
# projection aligned without importing real-world identity, powers or relationships.
THEATER_STYLE_PERSONA_FIELDS = frozenset({
    "自称", "性格", "核心特质", "核心特点", "口癖", "常用口癖",
    "说话风格", "语言风格", "表达风格", "语气",
})
THEATER_BEHAVIOR_PERSONA_FIELDS = frozenset({
    "行为特征", "行为特点", "爱好", "不喜欢", "雷点",
})
THEATER_PERSONA_FIELDS = THEATER_STYLE_PERSONA_FIELDS | THEATER_BEHAVIOR_PERSONA_FIELDS
# The actor's rule is to use the gender set on the card. It is projected as one line
# under this label, whatever the card calls the field, and never taken from memory:
# a remembered one may be older than the card.
THEATER_GENDER_FIELD = "性别"


class CharacterProfileReadError(RuntimeError):
    """The installed card for an already resolved binding could not be read."""


def theater_persona_field(line: str) -> tuple[str, str]:
    """Read explicit card labels only; never infer traits from the fact's wording."""
    value = str(line or "").strip()
    bracketed = re.match(r"^[【\[]\s*([^】\]]{1,64})\s*[】\]]\s*[:：]?\s*(.*)$", value, re.DOTALL)
    if bracketed:
        label, body = bracketed.groups()
    else:
        labelled = re.match(r"^([^:：\n]+)[:：]\s*(.*)$", value, re.DOTALL)
        if not labelled:
            return "", ""
        label, body = labelled.groups()
    return re.sub(r"[\s*`\\]+", "", label).casefold(), body.strip()


_THEATER_EXCLUDED_PERSONA_FIELDS = frozenset(
    {
        "外貌特征",
        "特殊能力",
        "居住地点",
        "pngtuber",
        "pngtuber_idle_image",
        "pngtuber_talking_image",
        "年龄",
        "档案名",
        "种族",
        "一句话台词",
    }
)


def truncate_prompt_value(value: Any, *, max_tokens: int, max_items: int = 8) -> Any:
    """Recursively bound dynamic text and collection sizes entering theater prompts."""  # noqa: DOCSTRING_CJK
    if isinstance(value, str):
        return truncate_to_tokens(value, max_tokens)
    if isinstance(value, dict):
        items = list(value.items())
        if len(items) > max_items:
            items = items[: max(0, max_items - 1)] + (items[-1:] if max_items else [])
        return {
            str(key): truncate_prompt_value(item, max_tokens=max_tokens, max_items=max_items)
            for key, item in items
        }
    if isinstance(value, list):
        return [
            truncate_prompt_value(item, max_tokens=max_tokens, max_items=max_items)
            for item in value[:max_items]
        ]
    if isinstance(value, tuple):
        return tuple(
            truncate_prompt_value(item, max_tokens=max_tokens, max_items=max_items)
            for item in value[:max_items]
        )
    return value


def _cast_persona_readable(
    config_manager: Any | None,
    name: str,
    *,
    characters: Any | None = None,
) -> bool:
    """Tell whether an installed character other than the current one may lend its persona."""

    try:
        from .numeric_v2_identity import numeric_v2_cast_enabled, numeric_v2_character_ids

        if not numeric_v2_cast_enabled(config_manager):
            return False
        if characters is not None:
            # A strict card read already opened one live snapshot; do not force an
            # authoritative roster migration (other old cards) just to list names.
            catgirls = characters.get("猫娘") if isinstance(characters, dict) else None
            return isinstance(catgirls, dict) and name in catgirls
        return name in numeric_v2_character_ids(config_manager)
    except Exception:  # noqa: BLE001
        return False


def _strict_character_snapshot(config_manager: Any | None) -> dict[str, Any]:
    """Open the persisted characters file for a strict read.

    ``load_characters`` may serve a process cache from a stat signature and then
    migrate unrelated legacy cards; an authoritative bound card read must prove
    the file can actually be opened without requiring the whole roster to be
    writable. Test doubles without a config path keep the loader fallback.
    """

    get_config_path = getattr(config_manager, "get_config_path", None)
    if callable(get_config_path):
        path = get_config_path("characters.json")
        if path is not None:
            with open(path, "r", encoding="utf-8") as stream:
                characters = json.load(stream)
            if not isinstance(characters, dict):
                raise ValueError("character_config_not_authoritative")
            return characters
    characters = config_manager.load_characters(require_authoritative=True)
    if not isinstance(characters, dict):
        raise ValueError("character_config_not_authoritative")
    return characters


def _bound_card_by_character_id(characters: dict[str, Any], character_id: str) -> tuple[str, Any] | None:
    """Locate exactly one card by immutable id in the same snapshot used to read it."""

    from utils.config_manager import get_reserved, normalize_character_id

    wanted = normalize_character_id(character_id)
    if not wanted:
        return None
    catgirls = characters.get("猫娘")
    if not isinstance(catgirls, dict):
        return None
    matches: list[tuple[str, Any]] = []
    for candidate_name, profile in catgirls.items():
        if not isinstance(profile, dict):
            continue
        found = normalize_character_id(get_reserved(profile, "character_id", default=""))
        if found == wanted:
            matches.append((str(candidate_name), profile))
    if len(matches) != 1:
        return None
    return matches[0]


def _load_character_profile(
    config_manager: Any | None,
    character_name: str,
    *,
    require_card: bool = False,
    character_id: str = "",
) -> str:
    """Read the bound card first, then compatible persona-memory supplements.

    The live card must not wait for background memory synchronization. It wins
    for the same explicit field, while the existing memory file can supplement
    other traits. This is read-only and never creates or synchronizes persona data.
    ``require_card`` is for a binding already resolved by character id: a failed
    card read must stop generation instead of looking like a confirmed card with
    no persona fields.
    """  # noqa: DOCSTRING_CJK
    root = getattr(config_manager, "app_docs_dir", None) if config_manager is not None else None

    def unavailable() -> str:
        if require_card:
            raise CharacterProfileReadError("character_profile_read_failed")
        return ""

    if not character_name and not (require_card and character_id):
        return unavailable()
    name = str(character_name).strip()
    if not name and not (require_card and character_id):
        return unavailable()
    try:
        if require_card:
            # Strict mode opens the persisted file instead of accepting a stat-clean
            # process cache or requiring unrelated cards to migrate/write back.
            characters = _strict_character_snapshot(config_manager)
        else:
            characters = config_manager.load_characters()
    except Exception as exc:
        if require_card:
            raise CharacterProfileReadError("character_profile_read_failed") from exc
        return ""
    if require_card and character_id:
        # Resolve the id and pick the card from one snapshot. The supplied display
        # name may be stale after a rename or already reused by a successor.
        bound = _bound_card_by_character_id(characters, character_id)
        if bound is None:
            return unavailable()
        name = bound[0]
    catgirls = characters.get("猫娘") if isinstance(characters, dict) else None
    current_name = str(characters.get("当前猫娘") or "").strip() if isinstance(characters, dict) else ""
    if not isinstance(catgirls, dict) or name not in catgirls:
        return unavailable()
    # Request parameters must not read other nekos' personas. A name other than the current
    # character is readable only for an installed character while the casting switch is on.
    if name != current_name and not _cast_persona_readable(
        config_manager, name, characters=characters if require_card else None
    ):
        return unavailable()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        return ""
    lines: list[str] = []
    card_fields: set[str] = set()
    card = catgirls[name]
    if isinstance(card, dict):
        # On one line: a line of its own inside the value would read as another card field.
        gender = " ".join(get_character_gender(card).split())
        if gender:
            lines.append(f"{THEATER_GENDER_FIELD}: {gender}")
        for field, value in card.items():
            if field not in THEATER_PERSONA_FIELDS:
                continue
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                value = "、".join(item.strip() for item in value if item.strip())
            if isinstance(value, str) and value.strip():
                lines.append(f"{field}: {value.strip()}")
                card_fields.add(field)
    if not root:
        return "\n\n".join(lines)
    try:
        memory_root = (Path(root) / "memory").resolve()
        path = (memory_root / name / "persona.json").resolve()
    except (OSError, RuntimeError):
        return "\n\n".join(lines)
    if not path.is_relative_to(memory_root):
        return "\n\n".join(lines)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return "\n\n".join(lines)
    for section_name in ("neko", "relationship"):
        section = payload.get(section_name) if isinstance(payload, dict) else None
        if not isinstance(section, dict):
            continue
        facts = section.get("facts")
        if not isinstance(facts, list):
            continue
        for fact in facts:
            text = str(fact.get("text") or "").strip() if isinstance(fact, dict) else ""
            if not text or _theater_persona_field_excluded(text):
                continue
            field, _ = theater_persona_field(text)
            if field in card_fields or (field and field not in THEATER_PERSONA_FIELDS):
                continue
            # Unlabelled character facts retain the legacy expressive fallback.
            # Unlabelled relationship history is not a personality or story fact.
            if not field and section_name != "neko":
                continue
            lines.append(text)
    # Blank lines preserve fact ownership: a multiline card value stays one
    # labelled fact, while a legacy unlabelled supplement cannot inherit the
    # previous card field's behavioral scope.
    profile = "\n\n".join(dict.fromkeys(lines))
    # Actor packs complete facts and complete turns; do not truncate text inside persona facts here.
    return profile


def _load_player_address(
    config_manager: Any | None,
    *,
    characters: Any | None = None,
) -> str:
    """Read the current neko's structured form of address for the player."""  # noqa: DOCSTRING_CJK
    # Callers that already hold a characters snapshot pass it in, so one
    # request does not pay a second stat + deepcopy of the whole config.
    if characters is None:
        if config_manager is None:
            return ""
        try:
            characters = config_manager.load_characters()
        except Exception:
            return ""
    master = characters.get("主人") if isinstance(characters, dict) else None
    if not isinstance(master, dict):
        return ""
    nickname = get_character_nickname(master)
    if nickname:
        return nickname
    profile_name = str(master.get("档案名") or "").strip()
    if profile_name:
        return profile_name
    return ""


def _theater_persona_field_excluded(text: str) -> bool:
    """Filter only by persona field labels, without guessing content from body keywords."""  # noqa: DOCSTRING_CJK
    value = str(text or "").strip()
    bracketed = re.match(r"^[【\[]\s*([^】\]]{1,64})\s*[】\]]", value)
    labelled = re.match(r"^([^:：\n]{1,64})\s*[:：]", value)
    match = bracketed or labelled
    if match is None:
        return False
    field_name = re.sub(r"[\s*`\\]+", "", match.group(1)).casefold()
    return field_name in _THEATER_EXCLUDED_PERSONA_FIELDS
