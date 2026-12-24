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

"""Prompt templates and AI-facing semantic helpers for user-sent chat stickers.

Only LLM prompts, AI-facing sticker descriptions, and conversation/memory
persistence templates live here. Frontend UI labels belong in
``static/locales/*.json``.
"""

from __future__ import annotations

import re
from typing import Iterable, Mapping

from config._runtime import resolve_global_language, truncate_to_tokens
from config.prompts._locale import normalize_prompt_locale

STICKER_LABEL_MAX_CHARS = 6  # Strictly < 7 characters.
STICKER_DESCRIPTION_MAX_CHARS = 200
STICKER_TURN_MAX_TOKENS = 420
STICKER_MEMORY_MAX_TOKENS = 180
STICKER_VISION_USER_PROMPT_MAX_TOKENS = 320  # Fits each fixed JSON example even when counting UTF-8 bytes.

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
_WHITESPACE_RE = re.compile(r"\s+")

# Vision model system prompt: asks for strict JSON with a <7-char label and a
# complete semantic description so the companion AI understands the sticker even
# on text-only models.
STICKER_VISION_SYSTEM_PROMPT = (
    "======以下为 sticker description rules======\n"
    "You analyze chat stickers/memes uploaded by a user so an AI companion can "
    "understand them accurately during conversation without re-sending the image.\n"
    "Respond ONLY with a single JSON object containing exactly two string keys:\n"
    '- "label": an ultra-short concise tag strictly under 7 characters (1 to 6 characters max, '
    "no surrounding quotes or brackets), capturing the core emotion or gag.\n"
    '- "description": a complete, vivid, natural description (20 to 160 characters) of the '
    "visual subject, expression, posture, any visible text/caption on the sticker, and the "
    "conversational tone/intent.\n"
    "Do not wrap the JSON in explanations or extra keys.\n"
    "======以上为 sticker description rules======"
)

STICKER_VISION_USER_PROMPTS: dict[str, str] = {
    "zh": (
        "请用简体中文分析这张表情包，返回严格 JSON："
        '{"label": "不超过6个字的极简标签", "description": "完整描述画面主体、神态动作、图中文字与聊天语气"}。'
    ),
    "zh-TW": (
        "請用繁體中文分析這張表情貼圖，返回嚴格 JSON："
        '{"label": "不超過6個字的極簡標籤", "description": "完整描述畫面主體、神態動作、圖中文字與聊天語氣"}。'
    ),
    "en": (
        "Analyze this chat sticker in English and return strict JSON: "
        '{"label": "ultra-short tag (max 6 chars)", "description": "full description of subject, expression, visible text, and conversational tone"}.'
    ),
    "ja": (
        "このスタンプを日本語で分析し、厳密なJSONで返してください："
        '{"label": "6文字以内の短いタグ", "description": "絵柄・表情・文字・会話でのニュアンスの詳しい説明"}。'
    ),
    "ko": (
        "이 스티커를 한국어로 분석해 엄격한 JSON으로 반환하세요: "
        '{"label": "6자 이내 짧은 태그", "description": "그림 주체, 표정, 문구, 대화 속 의도의 상세 설명"}.'
    ),
    "ru": (
        "Опиши этот стикер на русском и верни строгий JSON: "
        '{"label": "короткий тег до 6 символов", "description": "полное описание сюжета, эмоции, надписи и тона"}.'
    ),
    "es": (
        "Analiza este sticker en español y devuelve JSON estricto: "
        '{"label": "etiqueta corta (máx. 6 caracteres)", "description": "descripción completa de la escena, expresión, texto visible y tono"}.'
    ),
    "pt": (
        "Analise esta figurinha em português e retorne JSON estrito: "
        '{"label": "tag curta (máx. 6 caracteres)", "description": "descrição completa do desenho, expressão, texto visível e tom"}.'
    ),
}

# Built-in 5 universal white cat stickers: rich AI-facing descriptions per locale.
# Frontend display labels live in static/locales/*.json under labelKey.
BUILTIN_STICKER_AI_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "zh": {
        "builtin-cat-happy": "一只闭着眼睛开心大笑、脸颊泛红、周围飘着粉色小花的白色小猫，表达特别高兴、雀跃和满满好心情。",
        "builtin-cat-calm": "一只瞪着圆圆大眼睛、面无表情静静凝视的白色小猫，带着淡淡的淡定、沉默围观或无语盯着的意味。",
        "builtin-cat-angry": "一只皱紧眉头、头顶冒出红十字怒气符号和蒸汽的白色小猫，表达气鼓鼓、有点不服气或撒娇式生闷气。",
        "builtin-cat-sad": "一只眼眶含泪、头顶笼罩阴影线的白色小猫，可怜巴巴地表达委屈、失落、求安慰的情绪。",
        "builtin-cat-surprise": "一只瞳孔缩小、张大嘴巴、旁边冒出感叹号和问号的白色小猫，表达吓了一跳、意外震惊或突然愣住。",
    },
    "zh-TW": {
        "builtin-cat-happy": "一隻閉著眼睛開心大笑、臉頰泛紅、周圍飄著粉色小花的白色小貓，表達特別高興、雀躍與滿滿好心情。",
        "builtin-cat-calm": "一隻睜著圓圓大眼睛、面無表情靜靜凝視的白色小貓，帶著淡淡的淡定、沉默圍觀或無言盯著的意味。",
        "builtin-cat-angry": "一隻皺緊眉頭、頭頂冒出怒氣符號與蒸汽的白色小貓，表達氣鼓鼓、有點不服氣或撒嬌式生悶氣。",
        "builtin-cat-sad": "一隻眼眶含淚、頭頂籠罩陰影線的白色小貓，可憐巴巴地表達委屈、失落、求安慰的情緒。",
        "builtin-cat-surprise": "一隻瞳孔縮小、張大嘴巴、旁邊冒出驚嘆號與問號的白色小貓，表達嚇了一跳、意外震驚或突然愣住。",
    },
    "en": {
        "builtin-cat-happy": "A cute white cat laughing with tightly shut happy eyes, rosy cheeks, and pink flowers floating around, expressing pure joy and excitement.",
        "builtin-cat-calm": "A white cat with big round eyes staring blankly ahead, conveying calm deadpan silence or quiet speechless observation.",
        "builtin-cat-angry": "A frowning white cat with cartoon anger marks and puffs of steam above its head, expressing grumpy annoyance or playful pouting.",
        "builtin-cat-sad": "A teary-eyed white cat with gloomy gloom-lines overhead, looking pitiful, sulking, and asking for comfort.",
        "builtin-cat-surprise": "A wide-eyed, open-mouthed white cat with exclamation and question marks popping beside it, showing sudden shock or startled disbelief.",
    },
    "ja": {
        "builtin-cat-happy": "目をぎゅっと閉じて嬉しそうに笑い、周りにピンクの花が舞う白猫のスタンプ。とても嬉しい・ご機嫌な気持ちを表す。",
        "builtin-cat-calm": "まん丸な目でじっと無表情に見つめる白猫のスタンプ。落ち着いている様子や、静かに見つめる・言葉にならない空気を表す。",
        "builtin-cat-angry": "眉をひそめて頭から怒りマークと湯気を出している白猫のスタンプ。ぷんぷん怒っている、または拗ねた気持ちを表す。",
        "builtin-cat-sad": "目に涙をためて頭の上にどんより線が出ている白猫のスタンプ。しょんぼりして慰めてほしい気持ちを表す。",
        "builtin-cat-surprise": "目を見開いて口を開け、横に「?!」が飛び出している白猫のスタンプ。びっくり・予想外で驚いた気持ちを表す。",
    },
    "ko": {
        "builtin-cat-happy": "눈을 꼭 감고 환하게 웃으며 주위에 분홍 꽃이 흩날리는 하얀 고양이 스티커로, 무척 기쁘고 들뜬 마음을 전한다.",
        "builtin-cat-calm": "동그란 눈으로 무표정하게 가만히 바라보는 하얀 고양이 스티커로, 담담함이나 말없이 지켜보는 느낌을 전한다.",
        "builtin-cat-angry": "미간을 찌푸리고 머리 위로 화난 표시와 김이 솟는 하얀 고양이 스티커로, 뾰로통하거나 토라진 기분을 전한다.",
        "builtin-cat-sad": "눈물이 그렁그렁하고 머리 위에 우울한 선이 드리워진 하얀 고양이 스티커로, 서운하고 위로받고 싶은 마음을 전한다.",
        "builtin-cat-surprise": "눈이 커지고 입을 벌린 채 옆에 느낌표와 물음표가 뜬 하얀 고양이 스티커로, 깜짝 놀라거나 당황한 기분을 전한다.",
    },
    "ru": {
        "builtin-cat-happy": "Милый белый котёнок с радостно зажмуренными глазами, румянцем и розовыми цветочками вокруг — выражает искреннюю радость и восторг.",
        "builtin-cat-calm": "Белый котёнок с большими круглыми глазами, спокойно и невозмутимо смотрящий вперёд — выражает спокойное молчание или немое наблюдение.",
        "builtin-cat-angry": "Нахмуренный белый котёнок со значками злости и паром над головой — выражает ворчливое недовольство или шутливую обиду.",
        "builtin-cat-sad": "Белый котёнок со слезами на глазах и мрачными линиями над головой — выражает обиду, грусть и желание утешения.",
        "builtin-cat-surprise": "Удивлённый белый котёнок с широко раскрытыми глазами и знаками «?!» рядом — выражает внезапный испуг или сильное удивление.",
    },
    "es": {
        "builtin-cat-happy": "Un gatito blanco sonriendo con los ojos cerrados de felicidad, mejillas sonrojadas y florecitas rosas alrededor, expresando alegría pura.",
        "builtin-cat-calm": "Un gatito blanco de ojos redondos mirando fijamente sin expresión, transmitiendo calma impasible o observación silenciosa.",
        "builtin-cat-angry": "Un gatito blanco con el ceño fruncido, marcas de enfado y vapor sobre la cabeza, expresando enojo juguetón o puchero.",
        "builtin-cat-sad": "Un gatito blanco con ojos llorosos y líneas sombrías encima, mostrando tristeza, pena y ganas de consuelo.",
        "builtin-cat-surprise": "Un gatito blanco boquiabierto con signos de exclamación e interrogación al lado, expresando sobresalto o asombro repentino.",
    },
    "pt": {
        "builtin-cat-happy": "Um gatinho branco sorrindo de olhos fechados, bochechas rosadas e florzinhas rosas ao redor, expressando alegria e empolgação.",
        "builtin-cat-calm": "Um gatinho branco de olhos redondos olhando fixamente sem expressão, transmitindo calma serena ou silêncio observador.",
        "builtin-cat-angry": "Um gatinho branco franzindo a testa com símbolos de raiva e vapor saindo da cabeça, expressando birra ou irritação fofa.",
        "builtin-cat-sad": "Um gatinho branco com olhos marejados e linhas sombrias acima da cabeça, demonstrando tristeza e pedido de carinho.",
        "builtin-cat-surprise": "Um gatinho branco assustado de boca aberta com sinais de exclamação e interrogação ao lado, mostrando susto ou surpresa repentina.",
    },
}

# Neutral fallback labels only for AI prompt/memory formatting when a sticker
# carries no user-authored label (never used as frontend UI strings).
BUILTIN_STICKER_DEFAULT_LABELS: dict[str, dict[str, str]] = {
    "zh": {
        "builtin-cat-happy": "开心转圈",
        "builtin-cat-calm": "淡定看着",
        "builtin-cat-angry": "气鼓鼓",
        "builtin-cat-sad": "委屈巴巴",
        "builtin-cat-surprise": "吓一跳",
    },
    "zh-TW": {
        "builtin-cat-happy": "開心轉圈",
        "builtin-cat-calm": "淡定看著",
        "builtin-cat-angry": "氣鼓鼓",
        "builtin-cat-sad": "委屈巴巴",
        "builtin-cat-surprise": "嚇一跳",
    },
    "en": {
        "builtin-cat-happy": "Happy",
        "builtin-cat-calm": "Stare",
        "builtin-cat-angry": "Grumpy",
        "builtin-cat-sad": "Sad",
        "builtin-cat-surprise": "Shock!",
    },
    "ja": {
        "builtin-cat-happy": "うれしい",
        "builtin-cat-calm": "じーっ",
        "builtin-cat-angry": "ぷんぷん",
        "builtin-cat-sad": "しょんぼり",
        "builtin-cat-surprise": "びっくり",
    },
    "ko": {
        "builtin-cat-happy": "신남",
        "builtin-cat-calm": "멀뚱",
        "builtin-cat-angry": "삐짐",
        "builtin-cat-sad": "시무룩",
        "builtin-cat-surprise": "깜짝",
    },
    "ru": {
        "builtin-cat-happy": "Рад",
        "builtin-cat-calm": "Тихо",
        "builtin-cat-angry": "Злюсь",
        "builtin-cat-sad": "Грусть",
        "builtin-cat-surprise": "Ого!",
    },
    "es": {
        "builtin-cat-happy": "Feliz",
        "builtin-cat-calm": "Calma",
        "builtin-cat-angry": "Enojo",
        "builtin-cat-sad": "Triste",
        "builtin-cat-surprise": "¡Eh?!",
    },
    "pt": {
        "builtin-cat-happy": "Feliz",
        "builtin-cat-calm": "Calmo",
        "builtin-cat-angry": "Bravo",
        "builtin-cat-sad": "Triste",
        "builtin-cat-surprise": "Ué?!",
    },
}

STICKER_TURN_SINGLE_TEMPLATES: dict[str, str] = {
    "zh": "[对方发来一张表情包（{label}）：{description}]",
    "zh-TW": "[對方發來一張表情貼圖（{label}）：{description}]",
    "en": "[The other person sent a chat sticker ({label}): {description}]",
    "ja": "[相手がスタンプ（{label}）を送ってきた：{description}]",
    "ko": "[상대가 스티커({label})를 보냈다: {description}]",
    "ru": "[Собеседник отправил стикер ({label}): {description}]",
    "es": "[La otra persona envió un sticker ({label}): {description}]",
    "pt": "[A outra pessoa enviou uma figurinha ({label}): {description}]",
}

STICKER_TURN_BATCH_TEMPLATES: dict[str, str] = {
    "zh": "[对方连续发来 {count} 张表情包：{items}]",
    "zh-TW": "[對方連續發來 {count} 張表情貼圖：{items}]",
    "en": "[The other person sent {count} chat stickers in a row: {items}]",
    "ja": "[相手がスタンプを {count} 枚続けて送ってきた：{items}]",
    "ko": "[상대가 스티커 {count}장을 연달아 보냈다: {items}]",
    "ru": "[Собеседник отправил подряд {count} стикера(ов): {items}]",
    "es": "[La otra persona envió {count} stickers seguidos: {items}]",
    "pt": "[A outra pessoa enviou {count} figurinhas seguidas: {items}]",
}

STICKER_MEMORY_SINGLE_TEMPLATES: dict[str, str] = {
    "zh": "[发送了表情包：{label}]",
    "zh-TW": "[發送了表情貼圖：{label}]",
    "en": "[Sent a sticker: {label}]",
    "ja": "[スタンプを送信：{label}]",
    "ko": "[스티커 전송: {label}]",
    "ru": "[Отправлен стикер: {label}]",
    "es": "[Envió un sticker: {label}]",
    "pt": "[Enviou uma figurinha: {label}]",
}

STICKER_MEMORY_BATCH_TEMPLATES: dict[str, str] = {
    "zh": "[连续发送了表情包：{labels}]",
    "zh-TW": "[連續發送了表情貼圖：{labels}]",
    "en": "[Sent stickers: {labels}]",
    "ja": "[スタンプを連続送信：{labels}]",
    "ko": "[스티커 연속 전송: {labels}]",
    "ru": "[Отправлены стикеры: {labels}]",
    "es": "[Envió stickers: {labels}]",
    "pt": "[Enviou figurinhas: {labels}]",
}

STICKER_FALLBACK_LABEL: dict[str, str] = {
    "zh": "贴纸",
    "zh-TW": "貼圖",
    "en": "Emote",
    "ja": "スタンプ",
    "ko": "스티커",
    "ru": "Стикер",
    "es": "Emote",
    "pt": "Emote",
}

STICKER_ITEM_JOINERS: dict[str, str] = {
    "zh": "；",
    "zh-TW": "；",
    "en": "; ",
    "ja": "／",
    "ko": "; ",
    "ru": "; ",
    "es": "; ",
    "pt": "; ",
}

STICKER_LABEL_JOINERS: dict[str, str] = {
    "zh": "、",
    "zh-TW": "、",
    "en": ", ",
    "ja": "・",
    "ko": ", ",
    "ru": ", ",
    "es": ", ",
    "pt": ", ",
}


def resolve_sticker_prompt_locale(language: str | None = None) -> str:
    """Normalize a locale string to one of the 8 supported prompt locale keys."""
    raw = language if isinstance(language, str) and language.strip() else resolve_global_language()
    norm = normalize_prompt_locale(raw)
    if norm in STICKER_TURN_SINGLE_TEMPLATES:
        return norm
    return "en"


def _clean_text(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = _SURROGATE_RE.sub("", raw)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def clean_stored_sticker_label(raw: object) -> str:
    """Enforce text safety and length without stripping literal brackets again."""
    return _clean_text(raw)[:STICKER_LABEL_MAX_CHARS].strip()


def normalize_sticker_label(raw: object, *, fallback: str = "") -> str:
    """Normalize a sticker label and enforce strictly < 7 characters (max 6)."""
    cleaned = _clean_text(raw).strip("\"'“”‘’「」【】[]()")
    if not cleaned:
        cleaned = _clean_text(fallback).strip("\"'“”‘’「」【】[]()")
    if not cleaned:
        return ""
    return cleaned[:STICKER_LABEL_MAX_CHARS].strip()


def normalize_sticker_description(raw: object, *, fallback: str = "") -> str:
    """Normalize a sticker's full AI-facing description (max 200 characters)."""
    cleaned = _clean_text(raw)
    if not cleaned:
        cleaned = _clean_text(fallback)
    if not cleaned:
        return ""
    return cleaned[:STICKER_DESCRIPTION_MAX_CHARS].strip()


def get_sticker_vision_user_prompt(language: str | None = None) -> str:
    """Return the token-bounded user prompt for automatic sticker vision analysis."""
    loc = resolve_sticker_prompt_locale(language)
    prompt = STICKER_VISION_USER_PROMPTS.get(loc) or STICKER_VISION_USER_PROMPTS["en"]
    return truncate_to_tokens(prompt, STICKER_VISION_USER_PROMPT_MAX_TOKENS)


def get_builtin_sticker_ai_description(sticker_id: str, language: str | None = None) -> str:
    """Return the localized AI-facing description for a built-in cat sticker."""
    loc = resolve_sticker_prompt_locale(language)
    table = BUILTIN_STICKER_AI_DESCRIPTIONS.get(loc) or BUILTIN_STICKER_AI_DESCRIPTIONS["en"]
    return table.get(sticker_id) or BUILTIN_STICKER_AI_DESCRIPTIONS["en"].get(sticker_id, "")


def get_builtin_sticker_default_label(sticker_id: str, language: str | None = None) -> str:
    """Return the localized <7-char default label for AI/memory formatting."""
    loc = resolve_sticker_prompt_locale(language)
    table = BUILTIN_STICKER_DEFAULT_LABELS.get(loc) or BUILTIN_STICKER_DEFAULT_LABELS["en"]
    raw = table.get(sticker_id) or BUILTIN_STICKER_DEFAULT_LABELS["en"].get(sticker_id, "")
    return normalize_sticker_label(raw)


def get_sticker_fallback_label(language: str | None = None) -> str:
    """Return a localized <7-char fallback label when no label is available."""
    loc = resolve_sticker_prompt_locale(language)
    return normalize_sticker_label(
        STICKER_FALLBACK_LABEL.get(loc, STICKER_FALLBACK_LABEL["en"])
    ) or "Emote"


def build_sticker_turn_text(
    items: Iterable[Mapping[str, object]],
    *,
    language: str | None = None,
) -> tuple[str, str]:
    """Build ``(prompt_text, memory_text)`` for one or more user-sent stickers.

    ``prompt_text`` includes every sticker's full description so the AI sees
    complete visual/emotional context. ``memory_text`` stores concise short
    labels only (never raw image data).
    """
    loc = resolve_sticker_prompt_locale(language)
    default_label = normalize_sticker_label(
        STICKER_FALLBACK_LABEL.get(loc, STICKER_FALLBACK_LABEL["en"])
    ) or "Sticker"

    normalized: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        label = normalize_sticker_label(item.get("label"), fallback=default_label) or default_label
        description = normalize_sticker_description(item.get("description"), fallback=label) or label
        normalized.append((label, description))

    if not normalized:
        return "", ""

    if len(normalized) == 1:
        label, description = normalized[0]
        prompt_tpl = STICKER_TURN_SINGLE_TEMPLATES.get(loc, STICKER_TURN_SINGLE_TEMPLATES["en"])
        mem_tpl = STICKER_MEMORY_SINGLE_TEMPLATES.get(loc, STICKER_MEMORY_SINGLE_TEMPLATES["en"])
        prompt_text = prompt_tpl.format(label=label, description=description)
        memory_text = mem_tpl.format(label=label)
    else:
        item_joiner = STICKER_ITEM_JOINERS.get(loc, "; ")
        label_joiner = STICKER_LABEL_JOINERS.get(loc, ", ")
        labels = [label for label, _ in normalized]
        prompt_tpl = STICKER_TURN_BATCH_TEMPLATES.get(loc, STICKER_TURN_BATCH_TEMPLATES["en"])
        mem_tpl = STICKER_MEMORY_BATCH_TEMPLATES.get(loc, STICKER_MEMORY_BATCH_TEMPLATES["en"])

        full_mem = mem_tpl.format(labels=label_joiner.join(labels))
        if truncate_to_tokens(full_mem, STICKER_MEMORY_MAX_TOKENS) == full_mem:
            memory_text = full_mem
        else:
            # Build complete entries one by one while reserving budget for the
            # closing delimiter and explicit omitted count (+N).
            kept_labels: list[str] = []
            best_mem = ""
            total_labels = len(labels)
            for idx, label in enumerate(labels):
                next_kept = kept_labels + [label]
                omitted = total_labels - (idx + 1)
                suffix = f" (+{omitted})" if omitted > 0 else ""
                candidate_mem = mem_tpl.format(labels=label_joiner.join(next_kept) + suffix)
                if truncate_to_tokens(candidate_mem, STICKER_MEMORY_MAX_TOKENS) == candidate_mem:
                    kept_labels = next_kept
                    best_mem = candidate_mem
                else:
                    break
            memory_text = best_mem or mem_tpl.format(labels=f"+{total_labels}")

        def _render_batch(desc_token_cap: int | None) -> str:
            parts: list[str] = []
            for idx, (label, desc) in enumerate(normalized, start=1):
                if desc_token_cap == 0 or not desc or desc == label:
                    parts.append(f"({idx}) {label}")
                    continue
                shown_desc = (
                    desc
                    if desc_token_cap is None
                    else truncate_to_tokens(desc, desc_token_cap).strip()
                )
                if shown_desc:
                    parts.append(f"({idx}) {label}: {shown_desc}")
                else:
                    parts.append(f"({idx}) {label}")
            return prompt_tpl.format(count=len(normalized), items=item_joiner.join(parts))

        prompt_text = _render_batch(None)
        if truncate_to_tokens(prompt_text, STICKER_TURN_MAX_TOKENS) != prompt_text:
            # Fairly allocate description budget across all stickers so large batches
            # preserve every sticker's short label + meaning instead of dropping the tail.
            # Comparing original `desc == label` (never truncated `shown_desc`) keeps
            # candidate text length strictly prefix-monotonic in `desc_token_cap`.
            labels_only = _render_batch(0)
            if truncate_to_tokens(labels_only, STICKER_TURN_MAX_TOKENS) == labels_only:
                lo, hi = 0, STICKER_TURN_MAX_TOKENS
                best_cap = 0
                best_prompt = labels_only
                while lo <= hi:
                    mid = (lo + hi) // 2
                    candidate = _render_batch(mid)
                    if truncate_to_tokens(candidate, STICKER_TURN_MAX_TOKENS) == candidate:
                        best_cap = mid
                        best_prompt = candidate
                        lo = mid + 1
                    else:
                        hi = mid - 1
                # Guard against rare 1-token BPE boundary non-monotonicity right above best_cap.
                for probe in range(best_cap + 1, min(STICKER_TURN_MAX_TOKENS, best_cap + 3) + 1):
                    candidate = _render_batch(probe)
                    if truncate_to_tokens(candidate, STICKER_TURN_MAX_TOKENS) == candidate:
                        best_prompt = candidate
                prompt_text = best_prompt
            else:
                prompt_text = labels_only

    return (
        truncate_to_tokens(prompt_text, STICKER_TURN_MAX_TOKENS),
        truncate_to_tokens(memory_text, STICKER_MEMORY_MAX_TOKENS),
    )
