"""Resolve the shipped Yui template without inferring authorship from names or fragments."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from config.character_defaults import CHARACTER_NICKNAME_FIELD_KEYS, get_character_nickname
from config.prompts.prompts_chara import detect_default_prompt_info
from services.chat_sync.profile_protocol import RESERVED_PROFILE_FIELD_KEYS
from utils.config_manager import get_reserved
from utils.config_manager.persona_payload import _is_default_yui_character

# SHA-256 of the complete released mobile archives, including the older language rule.
MOBILE_ARCHIVES = frozenset((
    "197b60bed6133028e719894d5915f7607779c02906caf8deb7f5443cd31f9b84",
    "621b067807cc7551c45af5a5b25f7d328a301606daf6bf305e7034c868a7cfd4",
    "5bed7c0217fab0dd365bc8acfb88bcc2cd627730d62d93f5ec021c22000465d7",
    "3bb8b51e8aa659a2b2c9e1159fa7b2faee3aaad52be6c3bd1dd9214abf314e82",
    "5c160e12fd8407ef3fa1a29e6fe6e20fc35239212489e78136926ac452bd05da",
    "83c44c850b53513ba070dccc39ea3b17381164266d47ef7acbb317bde1c2eed0",
    "785cb6d6b09e0fbd10e21c8fa3140a5af4a534e3602be858a54c42df74271dec",
    "aae43d969b9cfb89f4cb4d73bbe2f859497899e9ad2ee0547e43ee59d1087a0d",
    "eca991eacd36a8e1263524d26ee58df6aa61eb51c94b69cf10e83ad749a1922b",
    "929db2901e3dcd3db7c62076a91f153ae62023c96e8d5b62d98b5c45b8af22c1",
))


def _ordinary(raw):
    return {k: v for k, v in raw.items() if not k.startswith("_") and k not in RESERVED_PROFILE_FIELD_KEYS and k not in ("档案名", "昵称")}


@lru_cache(maxsize=1)
def _release_cards():
    """Load immutable release assets only. No user directory participates in matching."""
    root = Path(__file__).resolve().parents[2] / "config" / "characters"
    return tuple(_ordinary(json.loads(path.read_text(encoding="utf-8"))["猫娘"]["YUI"]) for path in sorted(root.glob("*.json")))


def native_fields(raw):
    """Structured lists are portable only for the exact release card, which can restore their types."""
    fields = _ordinary(raw)
    for seed in _release_cards():
        if fields.keys() != seed.keys():
            continue
        result = []
        for key, released in seed.items():
            value = fields[key]
            if key in CHARACTER_NICKNAME_FIELD_KEYS and isinstance(value, str):
                pass  # The local nickname is editable even when all character traits are factory values.
            elif isinstance(released, list) and value in (released, "\n".join(released), ",".join(released)):
                value = "\n".join(released)  # Older textareas saved lists with Array.toString().
            elif value != released:
                break
            result.append({"key": key, "value": value})
        else:
            return result
    return None


def portable_default(profile):
    """A typed reference never overrides a custom prompt or an edited identity field."""
    text = profile["systemPrompt"]
    if hashlib.sha256(text.encode("utf-8")).hexdigest() in MOBILE_ARCHIVES:
        return not profile["fields"]
    if text and not detect_default_prompt_info(text):
        return False
    if not profile["fields"]:
        return bool(text or profile.get("templateId") == "builtin:yui")
    fields = {field["key"]: field["value"] for field in profile["fields"]}
    normalized = native_fields(fields)
    return normalized is not None and len(normalized) == len(fields)


def runtime_base_version(profile):
    """An empty frame uses the received selector even when the archive fields are authored."""
    frame = detect_default_prompt_info(profile["systemPrompt"])
    # Notes and an active preset do not change which recognized default the selector requests.
    if profile.get("defaultPromptVersion") and (not profile["systemPrompt"] or frame or portable_default(profile)):
        return profile["defaultPromptVersion"]
    if (not profile["systemPrompt"] and profile["persona"] is None and profile["fields"]
            and portable_default(profile)):
        # Historical classic projections omitted the v2 frame when the full factory fields were present.
        return "v2"
    return frame[0] if frame else None


def _known_slot(name, raw, *, complete_factory=False):
    # Existing workshop cards already record their origin independently of their current model.
    if get_reserved(raw, "character_origin", "source") == "steam_workshop":
        return False
    identity = get_reserved(raw, "builtin_yui_identity")
    if isinstance(identity, bool):
        return identity
    if identity == "factory_fields":
        return complete_factory  # A renamed, flattened factory card can relay versions while the full card matches.
    if get_reserved(raw, "synced_yui_template"):
        return True
    if not _is_default_yui_character(name, raw):
        return False
    # Old cloud imports flattened every ordinary field to text and removed the top-level
    # release settings. A matching nickname/model alone cannot authorize replacing Notes.
    return (complete_factory
            or any(isinstance(value, list) and raw.get(key) == value
                   for seed in _release_cards() for key, value in seed.items()))


def remember_native_identity(name, raw):
    """Pin an already verified native slot before rename or replacement changes its evidence."""
    from utils.config_manager import set_reserved
    reference = get_reserved(raw, "synced_yui_reference")
    if isinstance(reference, dict) and reference.get("separate"):
        return
    if _known_slot(name, raw):
        set_reserved(raw, "builtin_yui_identity", True)
    elif native_identity(name, raw):
        # Full text equivalence is sufficient for relaying, but never for replacing authored Notes.
        set_reserved(raw, "builtin_yui_identity", "factory_fields")


def native_identity(name, raw):
    """A matching card must also belong to the built-in slot or a previously verified binding."""
    return (not get_reserved(raw, "synced_yui_reference")
            and native_fields(raw) is not None
            and _known_slot(name, raw, complete_factory=True))


def _base_hash(prompt, fields):
    return hashlib.sha256(json.dumps([prompt, fields], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def remember_reference(raw, profile, *, separate=False):
    """A separate role can relay an approved template without becoming the built-in desktop role."""
    from utils.config_manager import delete_reserved, set_reserved
    previous = get_reserved(raw, "synced_yui_reference")
    was_imported = isinstance(previous, dict) and previous.get("separate") is True
    typed = profile.get("schemaVersion") == 2
    reference = {"separate": True} if was_imported or separate else {}
    # Carry the accepted selector on custom cards only while their authored base is unchanged.
    if typed:
        reference.update(version=profile["defaultPromptVersion"],
                         base_hash=_base_hash(profile["systemPrompt"], profile["fields"]))
    if reference:
        set_reserved(raw, "synced_yui_reference", reference)
    else:
        delete_reserved(raw, "synced_yui_reference")


def project_reference(raw, raw_prompt, profile):
    """Only the unchanged static definition may carry the previously accepted selector."""
    ref = get_reserved(raw, "synced_yui_reference")
    if (isinstance(ref, dict) and ref.get("version") in ("v1", "v2")
            and ref.get("base_hash") == _base_hash(raw_prompt, profile["fields"])):
        return {**profile, "schemaVersion": 2, "templateId": "builtin:yui",
                "defaultPromptVersion": ref["version"], "systemPrompt": raw_prompt}
    return profile


def apply_native_nickname(raw, profile):
    """Give the local editor one nickname field while the accepted snapshot retains exact wire values."""
    key = next((alias for alias in CHARACTER_NICKNAME_FIELD_KEYS if alias != "昵称" and alias in raw), "昵称")
    aliases = {field["key"]: field["value"] for field in profile["fields"] if field["key"] in CHARACTER_NICKNAME_FIELD_KEYS}
    nickname = get_character_nickname({"昵称": profile["nickname"], **aliases})
    raw.pop("昵称", None)
    raw[key] = nickname
    return {key: nickname}


def wire_nickname(raw):
    """Keep explicit wire values; restored native slots may have only a localized nickname."""
    if "昵称" in raw:
        return raw["昵称"]
    if get_reserved(raw, "builtin_yui_identity") is True or get_reserved(raw, "synced_yui_template"):
        return get_character_nickname(raw)
    return ""


def project(name, raw, prompt, persona):
    """Preserve an accepted legacy head until the local default version actually changes."""
    fields = native_fields(raw)
    if not native_identity(name, raw) or (prompt and not detect_default_prompt_info(prompt)):
        return None
    version = get_reserved(raw, "persona_prompt_version", default="v2")
    if version not in ("v1", "v2"):
        return None
    saved = get_reserved(raw, "synced_yui_template")
    profile = {"schemaVersion": 1, "name": name, "nickname": wire_nickname(raw), "systemPrompt": "",
               "fields": fields, "persona": persona}
    if isinstance(saved, dict) and saved.get("version") in ("v1", "v2") and isinstance(saved.get("profile"), dict):
        from services.chat_sync.profile_protocol import encode_character_profile
        source = saved["profile"]
        encode_character_profile(source)
        profile.update(fields=source["fields"], nickname=source["nickname"])
        # Relay distinct accepted aliases byte-for-byte until the user edits a local nickname.
        previous_names = {"昵称": source["nickname"], **saved.get("native_nicknames", {})}
        for key, old in previous_names.items():
            if isinstance(raw.get(key), str) and raw[key] != old:
                profile["nickname"] = raw[key]
                profile["fields"] = [{**field, "value": raw[key]} if field["key"] in CHARACTER_NICKNAME_FIELD_KEYS
                                     else field for field in profile["fields"]]
                break
        if saved["version"] == version:
            profile["systemPrompt"] = source["systemPrompt"]
            if source["schemaVersion"] == 1:
                return profile
    return {**profile, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": version}


def recovery_available(name, raw):
    """Old cards may retain authored fields even when their base prompt is empty."""
    from utils.config_manager.persona_payload import _has_custom_system_prompt
    reference = get_reserved(raw, "synced_yui_reference")
    if isinstance(reference, dict) and reference.get("separate"):
        return False
    return (_known_slot(name, raw)
            and (bool(reference) or _has_custom_system_prompt(raw) or native_fields(raw) is None))


def _release_locale(language):
    return language if language in ("zh-CN", "zh-TW", "en", "ja", "ko", "es", "pt", "ru") else "zh-CN"


def recovery_preview(name, raw):
    """Only a confirmation matching the entire current card may replace its authored definition."""
    if not recovery_available(name, raw) or get_reserved(raw, "persona_override") is not None:
        return None
    settings = list(_ordinary(raw).items())
    # An authored field may itself be called systemPrompt. Show both values before replacing them.
    settings.append(("systemPrompt", get_reserved(raw, "system_prompt", default="", legacy_keys=("system_prompt",))))
    from utils.language_utils import get_global_language_full
    locale = _release_locale(get_global_language_full())
    # The confirmation covers both what will be replaced and the language of its replacement.
    snapshot = json.dumps([raw, locale], ensure_ascii=False, sort_keys=True).encode()
    return {"proof": hashlib.sha256(snapshot).hexdigest(), "locale": locale, "version": get_reserved(raw, "persona_prompt_version") or "v2",
            "text": "\n".join(f"{key}: {value}" for key, value in settings)}


def restore_native(raw, language):
    """Restore the local release card without replacing the role, assets, voice or nickname."""
    from utils.config_manager import delete_reserved, set_reserved
    root = Path(__file__).resolve().parents[2] / "config" / "characters"
    locale = _release_locale(language)
    seed = json.loads((root / f"{locale}.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    # Resolve the displayed nickname before the release card replaces any localized aliases.
    nickname = get_character_nickname(raw)
    raw.pop("昵称", None)  # The canonical field must not shadow the restored locale’s editable alias.
    for key in _ordinary(raw):
        raw.pop(key)
    release_fields = _ordinary(seed)
    raw.update(release_fields)
    for key in seed.keys() & set(CHARACTER_NICKNAME_FIELD_KEYS):
        raw[key] = nickname
    # Use release order across locales, including the localized nickname in its original position.
    raw.pop("_field_order", None)
    set_reserved(raw, "field_order", [key for key in seed if key in release_fields or key in CHARACTER_NICKNAME_FIELD_KEYS])
    raw.pop("system_prompt", None)
    set_reserved(raw, "system_prompt", "")
    version = get_reserved(raw, "persona_prompt_version")
    set_reserved(raw, "persona_prompt_version", version if version in ("v1", "v2") else "v2")
    # The explicit recovery proves this slot even when neither display name still says Yui.
    set_reserved(raw, "builtin_yui_identity", True)
    delete_reserved(raw, "synced_yui_template")
    delete_reserved(raw, "synced_yui_reference")
