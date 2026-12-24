# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Default character, avatar, lighting, and localized profile configuration."""

from copy import deepcopy
from types import MappingProxyType

from .prompts.prompts_chara import (
    get_character_prompt,
    is_default_prompt as is_default_prompt,
    character_prompt,
)
from .application import logger

CONFIG_FILES = [
    'characters.json',
    'core_config.json',
    'user_preferences.json',
    'voice_storage.json',
    'workshop_config.json',
]

# What config/characters/<locale>.json shipped before its current text, by position. Save recovery
# rebuilds the earlier seed from this to recognize a profile nobody edited. When a seed changes,
# record the replaced value here.
_EARLIER_SEED_VALUES = {
    "zh-CN": {
        ("主人", "档案名"): "碳基生物",
        ("猫娘", "YUI", "行为特点", 0): "喜欢待在碳基生物身边",
        ("猫娘", "YUI", "一句话台词"): "哼，盯着碳基生物别乱来的，当然只有本喵啦~",
    },
    "zh-TW": {
        ("主人", "档案名"): "碳基生物",
        ("猫娘", "YUI", "行為特點", 0): "喜歡待在碳基生物身邊",
        ("猫娘", "YUI", "一句話台詞"): "哼，盯著碳基生物別亂來的，當然只有本喵啦~",
    },
    "en": {
        ("主人", "档案名"): "Carbon-Based Lifeform",
        ("猫娘", "YUI", "Behavioral Traits", 0): "Loves staying close to Carbon-Based Lifeform",
        ("猫娘", "YUI", "Signature Line"): "Hmph, obviously this kitty has to keep an eye on Carbon-Based Lifeform, meow~",
    },
    "ja": {
        ("主人", "档案名"): "炭素生物",
        ("猫娘", "YUI", "種族"): "猫娘",
        ("猫娘", "YUI", "行動特徴", 0): "炭素生物のそばにいるのが好き",
        ("猫娘", "YUI", "行動特徴", 2): "猫娘の好奇心で、周りを観察するのが好き",
        ("猫娘", "YUI", "一言セリフ"): "ふん、炭素生物が変なことしないよう見てるのは本にゃんだけにゃん〜",
    },
    "ko": {
        ("主人", "档案名"): "탄소 생물",
        ("猫娘", "YUI", "행동 특징", 0): "탄소 생물 곁에 있는 걸 좋아함",
        ("猫娘", "YUI", "대사 한마디"): "흥, 탄소 생물이 딴짓하지 않게 지켜보는 건 당연히 이 냥이다냥~",
    },
    "ru": {
        ("主人", "档案名"): "Углеродная форма жизни",
        ("猫娘", "YUI", "Особенности поведения", 0): "Не отходит от Углеродной формы жизни, хоть и делает вид, что это случайность",
        ("猫娘", "YUI", "Коронная фраза"): "Хмф, следить, чтобы эта Углеродная форма жизни не натворила глупостей, конечно, должна я, мяу~",
    },
    "es": {
        ("主人", "档案名"): "Forma de Vida Basada en Carbono",
        ("猫娘", "YUI", "Rasgos de Comportamiento", 0): "Le encanta estar cerca de la Forma de Vida Basada en Carbono",
        ("猫娘", "YUI", "Frase Característica"): "Hmf, está claro que esta gatita tiene que vigilar a la Forma de Vida Basada en Carbono, miau~",
    },
    "pt": {
        ("主人", "档案名"): "Forma de Vida Baseada em Carbono",
        ("猫娘", "YUI", "Traços de Comportamento", 0): "Adora ficar perto da Forma de Vida Baseada em Carbono",
        ("猫娘", "YUI", "Frase Característica"): "Hmf, é claro que esta gatinha precisa ficar de olho na Forma de Vida Baseada em Carbono, miau~",
    },
}


def get_earlier_seed_characters(locale: str, seed: dict) -> dict | None:
    """Rebuild the seed an earlier release shipped for ``locale``, or None when there is none."""
    values = _EARLIER_SEED_VALUES.get(locale)
    if not values:
        return None
    earlier = deepcopy(seed)
    try:
        for path, value in values.items():
            target = earlier
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
    except (KeyError, IndexError, TypeError):
        # Not the bundled seed this table describes.
        return None
    return earlier


# Fallback for an existing profile with a missing or damaged user entry. New installs are seeded
# from config/characters/<locale>.json, so changing the names here would rename existing users.
DEFAULT_MASTER_TEMPLATE = {
    "档案名": "哥哥",
    "性别": "男",
    "昵称": "哥哥",
}

# Default Live2D model name (directory/file stem without extension).
# DEFAULT_CHARACTER_TEMPLATE.live2d.model_path and the 'no Live2D model configured' fallback in main_routers/characters_router.py
# share this constant to prevent drift. Adding/replacing the default
# model requires changing only this location.
DEFAULT_LIVE2D_MODEL_NAME = "yui-lolita"
DEFAULT_LIVE2D_MODEL_PATH = f"{DEFAULT_LIVE2D_MODEL_NAME}/{DEFAULT_LIVE2D_MODEL_NAME}.model3.json"

# Bundled built-in Live2D models (assets/<name>.tar.gz → static/<name>/). Character-card export/
# Workshop uploads use this set to recognize models that are not user imports and need not be packaged.
BUILTIN_LIVE2D_MODEL_NAMES = ("yui-lolita", "yui-origin", "yui-sister")

DEFAULT_CHARACTER_TEMPLATE = {
    "test": {
        "性别": "女",
        "年龄": 15,
        "昵称": "T酱, 小T",
        "_reserved": {
            "voice_id": "",
            "system_prompt": character_prompt,
            "avatar": {
                "model_type": "live2d",
                "asset_source": "local",
                "asset_source_id": "",
                "live2d": {
                    "model_path": DEFAULT_LIVE2D_MODEL_PATH,
                },
                "vrm": {
                    "model_path": "",
                    "animation": None,
                    "idle_animation": [],
                    "lighting": None,
                },
                "mmd": {
                    "model_path": "",
                    "animation": None,
                    "idle_animation": [],
                },
            },
        },
    }
}

_DEFAULT_VRM_LIGHTING_MUTABLE = {
    # Keep synchronized with frontend vrm-core.js defaultLighting
    "ambient": 0.83,  # HemisphereLight intensity
    "main": 1.91,     # Key-light intensity
    "fill": 0.0,      # Fill-light intensity (disabled in simplified mode)
    "rim": 0.0,       # Rim-light intensity (disabled in simplified mode; handled internally by MToon)
    "top": 0.0,       # Top-light intensity (disabled in simplified mode)
    "bottom": 0.0,    # Bottom-light intensity (disabled in simplified mode)
    "exposure": 1.1,  # Exposure
    "toneMapping": 7, # Tone-mapping type (7 = NeutralToneMapping)
    "outlineWidthScale": 1.0, # Outline-width multiplier
}

DEFAULT_VRM_LIGHTING = MappingProxyType(_DEFAULT_VRM_LIGHTING_MUTABLE)

VRM_LIGHTING_RANGES = {
    'ambient': (0, 1.0),
    'main': (0, 2.5),
    'fill': (0, 1.0),
    'rim': (0, 1.5),
    'top': (0, 1.0),
    'bottom': (0, 0.5),
    'exposure': (-10.0, 10.0),
    'toneMapping': (0, 7),
    'outlineWidthScale': (0, 3.0),
}


def get_default_vrm_lighting() -> dict[str, float]:
    """Get a copy of the default VRM lighting config"""
    return dict(DEFAULT_VRM_LIGHTING)


# ─── MMD defaults ───
_DEFAULT_MMD_LIGHTING_MUTABLE = {
    "ambientIntensity": 3.0,
    "ambientColor": "#aaaaaa",
    "directionalIntensity": 2.0,
    "directionalColor": "#ffffff",
}

DEFAULT_MMD_LIGHTING = MappingProxyType(_DEFAULT_MMD_LIGHTING_MUTABLE)

MMD_LIGHTING_RANGES = {
    "ambientIntensity": (0, 10.0),
    "directionalIntensity": (0, 10.0),
}

_DEFAULT_MMD_RENDERING_MUTABLE = {
    "toneMapping": 7,
    "exposure": 1.0,
    "outline": True,
    "pixelRatio": 0,
}

DEFAULT_MMD_RENDERING = MappingProxyType(_DEFAULT_MMD_RENDERING_MUTABLE)

MMD_RENDERING_RANGES = {
    "toneMapping": (0, 7),
    "exposure": (0, 5.0),
    "pixelRatio": (0, 2.0),
}

_DEFAULT_MMD_PHYSICS_MUTABLE = {
    "enabled": True,
    "strength": 1.0,
}

DEFAULT_MMD_PHYSICS = MappingProxyType(_DEFAULT_MMD_PHYSICS_MUTABLE)

MMD_PHYSICS_RANGES = {
    "strength": (0.1, 2.0),
}

_DEFAULT_MMD_CURSOR_FOLLOW_MUTABLE = {
    "enabled": True,
    "headYaw": 30,
    "headPitch": 20,
    "smoothSpeed": 3.0,
}

DEFAULT_MMD_CURSOR_FOLLOW = MappingProxyType(_DEFAULT_MMD_CURSOR_FOLLOW_MUTABLE)

MMD_CURSOR_FOLLOW_RANGES = {
    "headYaw": (10, 50),
    "headPitch": (5, 30),
    "smoothSpeed": (1.0, 8.0),
}


def get_default_mmd_settings() -> dict:
    """Get a copy of the default MMD settings"""
    return {
        "lighting": dict(DEFAULT_MMD_LIGHTING),
        "rendering": dict(DEFAULT_MMD_RENDERING),
        "physics": dict(DEFAULT_MMD_PHYSICS),
        "cursor_follow": dict(DEFAULT_MMD_CURSOR_FOLLOW),
    }

DEFAULT_CHARACTERS_CONFIG = {
    "主人": deepcopy(DEFAULT_MASTER_TEMPLATE),
    "猫娘": deepcopy(DEFAULT_CHARACTER_TEMPLATE),
    "当前猫娘": next(iter(DEFAULT_CHARACTER_TEMPLATE.keys()), "")
}


# Content-value translation maps (translate values only; retain Chinese keys because internal code depends on them)
_VALUE_TRANSLATIONS = {
    'en': {
        '哥哥': 'Brother',
        '男': 'Male',
        '女': 'Female',
        'T酱, 小T': 'T-chan, Little T',
    },
    'ja': {
        '哥哥': 'お兄ちゃん',
        '男': '男性',
        '女': '女性',
        'T酱, 小T': 'Tちゃん, 小T',
    },
    'zh-TW': {
        '哥哥': '哥哥',
        '男': '男',
        '女': '女',
        'T酱, 小T': 'T醬, 小T',
    },
    'ru': {
        '哥哥': 'Братик',
        '男': 'Мужской',
        '女': 'Женский',
        'T酱, 小T': 'Тян-тян, малышка Т',
    },
    'es': {
        '哥哥': 'Hermano',
        '男': 'Masculino',
        '女': 'Femenino',
        'T酱, 小T': 'T-chan, Pequeña T',
    },
    'pt': {
        '哥哥': 'Irmão',
        '男': 'Masculino',
        '女': 'Feminino',
        'T酱, 小T': 'T-chan, Pequena T',
    },
    'ko': {
        '哥哥': '오빠',
        '男': '남성',
        '女': '여성',
        'T酱, 小T': 'T짱, 꼬마 T',
    },
    # zh and zh-CN use original Chinese values without translation
}


CHARACTER_NICKNAME_FIELD_KEYS = (
    "昵称",
    "暱稱",
    "Nickname",
    "ニックネーム",
    "닉네임",
    "Прозвище",
    "Apodo",
    "Apelido",
)

CHARACTER_GENDER_FIELD_KEYS = (
    "性别",
    "性別",
    "Gender",
    "성별",
    "Пол",
    "Género",
    "Gênero",
)


def get_character_field_value(payload: object, keys: tuple[str, ...]) -> str:
    """Return the first non-empty localized character field value."""
    if not isinstance(payload, dict):
        return ""
    for key in keys:
        val = payload.get(key)
        if val is not None:
            text = str(val).strip()
            if text:
                return text
    folded: dict[str, str] = {}
    for k, v in payload.items():
        if v is not None:
            text = str(v).strip()
            if text:
                folded.setdefault(str(k).casefold(), text)
    for key in keys:
        val = folded.get(key.casefold())
        if val:
            return val
    return ""


def get_character_nickname(payload: object) -> str:
    """Read localized nickname from a master or neko profile dict."""
    return get_character_field_value(payload, CHARACTER_NICKNAME_FIELD_KEYS)


def get_character_gender(payload: object) -> str:
    """Read localized gender from a master or neko profile dict."""
    return get_character_field_value(payload, CHARACTER_GENDER_FIELD_KEYS)


def get_character_gender_kind(payload: object) -> str:
    """Return ``"male"`` / ``"female"`` when the gender field is exactly a shipped value, else ``""``.

    Only the values the localized default profiles write are recognized; free
    text a user typed instead is never interpreted.
    """
    value = get_character_gender(payload).casefold()
    if not value:
        return ""
    for source, kind in (("男", "male"), ("女", "female")):
        shipped = {source, *(table[source] for table in _VALUE_TRANSLATIONS.values())}
        if value in {item.casefold() for item in shipped}:
            return kind
    return ""


def get_shipped_gender_values(language: str) -> tuple[str, str]:
    """The ``(male, female)`` words the default cards of a full locale code are written with."""
    table = _VALUE_TRANSLATIONS.get(language) or {}
    return table.get("男", "男"), table.get("女", "女")


def resolve_master_display_name(master_basic_config: object, fallback_name: str = "") -> str:
    """Resolve the user's preferred display name across all localized profile schemas."""
    nickname = get_character_nickname(master_basic_config)
    if nickname:
        first_nickname = nickname.split(",")[0].split("，")[0].strip()
        if first_nickname:
            return first_nickname
    if isinstance(master_basic_config, dict):
        profile_name = str(master_basic_config.get("档案名", "") or "").strip()
        if profile_name:
            return profile_name
    return str(fallback_name or "").strip()


def get_localized_default_characters(language: str | None = None) -> dict:
    """
    Get the localized default character configuration.

    Translates content values based on the Steam language setting.
    Note: legacy key names remain unchanged because internal code depends on them.
    Only used when characters.json is created for the first time.

    Args:
        language: Language code ('en', 'ja', 'zh', 'zh-CN', 'zh-TW').
                  If None, fetched from Steam or defaults to 'zh-CN'.

    Returns:
        Localized copy of DEFAULT_CHARACTERS_CONFIG
    """
    # Get the language code
    if language is None:
        try:
            # Forwarded via config._runtime → utils.language_utils
            # (DI registered in app/runtime_bindings.py). When unbound (e.g.
            # cold tooling), resolve_steam_language returns None and we
            # default to zh-CN, matching the prior except branch.
            from config._runtime import resolve_steam_language, normalize_language_code
            steam_lang = resolve_steam_language()
            language = normalize_language_code(steam_lang, format='full') if steam_lang else 'zh-CN'
        except Exception as e:
            logger.warning(f"获取 Steam 语言失败: {e}，使用默认中文")
            language = 'zh-CN'

    # Get the translation map
    value_trans = _VALUE_TRANSLATIONS.get(language)

    # Try prefix matching
    if value_trans is None:
        lang_lower = language.lower()
        if lang_lower.startswith('zh'):
            if 'tw' in lang_lower:
                value_trans = _VALUE_TRANSLATIONS.get('zh-TW')
            # Simplified Chinese requires no translation
        elif lang_lower.startswith('ja'):
            value_trans = _VALUE_TRANSLATIONS.get('ja')
        elif lang_lower.startswith('en'):
            value_trans = _VALUE_TRANSLATIONS.get('en')
        elif lang_lower.startswith('ru'):
            value_trans = _VALUE_TRANSLATIONS.get('ru')
        elif lang_lower.startswith('es'):
            value_trans = _VALUE_TRANSLATIONS.get('es')
        elif lang_lower.startswith('pt'):
            value_trans = _VALUE_TRANSLATIONS.get('pt')
        elif lang_lower.startswith('ko'):
            value_trans = _VALUE_TRANSLATIONS.get('ko')

    # Even when display fields need no translation (simplified Chinese, etc.), localize system_prompt
    if value_trans is None:
        result = deepcopy(DEFAULT_CHARACTERS_CONFIG)
        for char_config in result.get('猫娘', {}).values():
            reserved = char_config.get('_reserved')
            if isinstance(reserved, dict) and 'system_prompt' in reserved:
                reserved['system_prompt'] = get_character_prompt(language)
        return result

    def translate_value(val):
        """Translate a value (only string types are translated)"""
        if isinstance(val, str):
            return value_trans.get(val, val)
        return val

    # Build localized configuration (retain keys, translate only values)
    result = {}

    # Localize the owner template
    master = deepcopy(DEFAULT_MASTER_TEMPLATE)
    localized_master = {}
    for key, value in master.items():
        localized_master[key] = translate_value(value)
    result['主人'] = localized_master

    # Localize the neko template
    catgirl_data = deepcopy(DEFAULT_CHARACTER_TEMPLATE)
    localized_catgirl = {}
    for char_name, char_config in catgirl_data.items():
        localized_config = {}
        for key, value in char_config.items():
            localized_config[key] = translate_value(value)
        reserved = localized_config.get('_reserved')
        if isinstance(reserved, dict) and 'system_prompt' in reserved:
            reserved['system_prompt'] = get_character_prompt(language)
        localized_catgirl[char_name] = localized_config
    result['猫娘'] = localized_catgirl

    result['当前猫娘'] = next(iter(catgirl_data.keys()), "")

    return result
