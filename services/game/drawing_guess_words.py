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

"""Framework-free Drawing Guess word bank, guess matching, cycle pools, and round state.

Sunk out of ``main_routers/game_router/_drawing_guess_words.py`` and
``main_routers/game_router/drawing_guess.py`` (Slice 2). Contains only pure
domain logic and route-identity/session-state helpers without web or upper-layer
imports.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import random
import re
import time
from typing import Any, Callable, Iterable
import unicodedata

from config.prompts.prompts_drawing_guess import DRAWING_GUESS_WORD_DATA
from utils.game_route_state import (
    _get_active_game_route_state,
    game_route_identity_mismatch_reason,
)

SUPPORTED_LOCALES = ("en", "ja", "ko", "zh-CN", "zh-TW", "ru", "pt", "es")
ROUND_GUESS_SECONDS = 5 * 60
ROUND_DRAW_SECONDS = 5 * 60
ROUND_AI_GUESS_SECONDS = 5 * 60
MAX_AI_GUESS_ATTEMPTS = 3
USER_DRAW_OPTION_COUNT = 3
WORD_DEDUP_POOL_SIZE = 30
WORD_DEDUP_ROLLOVER_REMAINING = 6
SESSION_TTL_SECONDS = 60 * 60
SESSION_CLEANUP_INTERVAL_SECONDS = 5 * 60
_SESSION_LOCK_KEY = "_request_lock"
_AI_DRAWING_REVIEW_KEY = "_ai_drawing_review"
_USER_GUESS_TRANSITION_LOCALE_KEY = "_user_guess_transition_locale"
_USER_GUESS_TRANSITION_ROUND_KEY = "_user_guess_transition_round_id"
_AI_GUESS_TRANSITION_LOCALE_KEY = "_ai_guess_transition_locale"
_AI_GUESS_TRANSITION_ROUND_KEY = "_ai_guess_transition_round_id"
_LIVE_IDLE_PHASES = frozenset({
    "user_guessing",
    "word_picking",
    "user_drawing",
    "summary",
    "final_summary",
})
_LIVE_BUSY_KEY = "_drawing_guess_live_busy"


@dataclass(frozen=True)
class DrawingGuessWord:
    """Immutable localized word entry for the Drawing Guess word bank."""

    id: str
    category: str
    labels: dict[str, str]


WORDS: tuple[DrawingGuessWord, ...] = tuple(
    DrawingGuessWord(word_id, category, dict(labels))
    for word_id, category, labels in DRAWING_GUESS_WORD_DATA
)
_WORD_BY_ID: dict[str, DrawingGuessWord] = {word.id: word for word in WORDS}
_WORD_IDS: tuple[str, ...] = tuple(word.id for word in WORDS)

_drawing_guess_sessions: dict[str, dict[str, Any]] = {}

_WORD_EXTRA_ALIASES: dict[str, tuple[str, ...]] = {
    "apple": (
        "red apple", "green apple", "\u82f9\u679c", "\u860b\u679c", "\u82f9\u679c\u513f",
        "\u308a\u3093\u3054", "\u30ea\u30f3\u30b4", "\uc0ac\uacfc", "manzana", "maca",
    ),
    "banana": (
        "plantain", "\u9999\u8549", "\u9999\u8549\u513f", "\u30d0\u30ca\u30ca", "\ubc14\ub098\ub098",
        "platano", "banana",
    ),
    "cat": (
        "kitty", "kitten", "feline", "\u732b", "\u8c93", "\u732b\u54aa", "\u8c93\u54aa", "\u5c0f\u732b",
        "\u55b5\u661f\u4eba", "\u306d\u3053", "\u30cd\u30b3", "\u732b\u3061\u3083\u3093",
        "\uace0\uc591\uc774", "gato", "gata",
    ),
    "dog": (
        "puppy", "doggo", "canine", "\u72d7", "\u72ac", "\u72d7\u72d7", "\u5c0f\u72d7",
        "\u72d7\u5b50", "\u3044\u306c", "\u30a4\u30cc", "\uac15\uc544\uc9c0", "perro", "perrito",
    ),
    "fish": (
        "fishes", "goldfish", "\u9c7c", "\u9b5a", "\u5c0f\u9c7c", "\u5c0f\u9b5a",
        "\u9c7c\u513f", "\u9b5a\u5152", "\u9b5a\u4ed4", "\u3055\u304b\u306a", "\u30b5\u30ab\u30ca",
        "\ubb3c\uace0\uae30", "pez", "peixe",
    ),
    "bird": (
        "avian", "\u9e1f", "\u9ce5", "\u5c0f\u9e1f", "\u5c0f\u9ce5", "\u9e1f\u513f", "\u9ce5\u5152",
        "\u3068\u308a", "\u30c8\u30ea", "\uc0c8", "pajaro", "passaro",
    ),
    "rabbit": (
        "bunny", "hare", "bunnie", "\u5154", "\u5154\u5b50", "\u5c0f\u5154\u5b50",
        "\u5154\u5154", "\u3046\u3055\u304e", "\u30a6\u30b5\u30ae",
        "\ud1a0\ub07c", "conejo", "coelho",
    ),
    "turtle": (
        "tortoise", "terrapin", "sea turtle", "\u4e4c\u9f9f", "\u70cf\u9f9c", "\u9f9f",
        "\u9f9c", "\u6d77\u9f9f", "\u304b\u3081", "\u30ab\u30e1", "\uac70\ubd81\uc774",
        "tartaruga", "tortuga",
    ),
    "flower": (
        "blossom", "bloom", "\u82b1", "\u82b1\u6735", "\u5c0f\u82b1", "\u304a\u82b1",
        "\u306f\u306a", "\u30cf\u30ca", "\uaf43", "flor",
    ),
    "tree": (
        "trees", "big tree", "\u6811", "\u6a39", "\u6811\u6728", "\u6a39\u6728",
        "\u5927\u6811", "\u6728", "\u304d", "\u30ad", "\ub098\ubb34", "arbol", "arvore",
    ),
    "sun": (
        "sunshine", "\u592a\u9633", "\u592a\u967d", "\u65e5\u5934", "\u65e5\u982d",
        "\u65e5", "\u304a\u65e5\u69d8", "\u305f\u3044\u3088\u3046", "\ud574", "sol",
    ),
    "moon": (
        "luna", "crescent", "crescent moon", "\u6708", "\u6708\u4eae", "\u6708\u7403",
        "\u6708\u7259", "\u304a\u6708\u69d8", "\u3064\u304d", "\ub2ec", "lua",
    ),
    "star": (
        "stars", "star shape", "\u661f", "\u661f\u661f", "\u661f\u5f62", "\u661f\u661f\u513f",
        "\u661f\u306e\u5f62", "\u307b\u3057", "\ubcc4", "estrella", "estrela",
    ),
    "cloud": (
        "clouds", "\u4e91", "\u96f2", "\u4e91\u6735", "\u96f2\u6735", "\u767d\u4e91",
        "\u767d\u96f2", "\u304f\u3082", "\uad6c\ub984", "nube", "nuvem",
    ),
    "umbrella": (
        "brolly", "parasol", "\u4f1e", "\u5098", "\u96e8\u4f1e", "\u96e8\u5098",
        "\u304b\u3055", "\uc6b0\uc0b0", "paraguas", "guarda chuva",
    ),
    "cup": (
        "mug", "teacup", "glass", "\u676f", "\u676f\u5b50", "\u6c34\u676f",
        "\u8336\u676f", "\u9a6c\u514b\u676f", "\u99ac\u514b\u676f", "\u30b3\u30c3\u30d7", "\ucef5", "taza", "copo",
    ),
    "book": (
        "novel", "notebook", "storybook", "\u4e66", "\u66f8", "\u4e66\u672c",
        "\u66f8\u672c", "\u672c\u5b50", "\u672c", "\u307b\u3093", "\ucc45", "libro", "livro",
    ),
    "chair": (
        "seat", "stool", "\u6905", "\u6905\u5b50", "\u51f3\u5b50", "\u3044\u3059",
        "\uc758\uc790", "silla", "cadeira",
    ),
    "bed": (
        "bedstead", "\u5e8a", "\u5e8a\u94fa", "\u5e8a\u92ea", "\u30d9\u30c3\u30c9",
        "\uce68\ub300", "cama",
    ),
    "clock": (
        "watch", "timer", "alarm clock", "\u949f", "\u9418", "\u65f6\u949f",
        "\u6642\u9418", "\u949f\u8868", "\u9418\u9336", "\u95f9\u949f", "\u9b27\u9418", "\u6642\u8a08",
        "\uc2dc\uacc4", "reloj", "relogio",
    ),
    "key": (
        "keys", "\u94a5\u5319", "\u9470\u5319", "\u94a5", "\u9375", "\u304b\u304e",
        "\uc5f4\uc1e0", "llave", "chave",
    ),
    "phone": (
        "telephone", "cellphone", "cell phone", "mobile phone", "smart phone",
        "smartphone", "mobile", "\u624b\u673a", "\u624b\u6a5f", "\u7535\u8bdd",
        "\u96fb\u8a71", "\u667a\u80fd\u624b\u673a", "\u30b9\u30de\u30db", "\ud734\ub300\ud3f0",
        "telefono", "celular",
    ),
    "car": (
        "automobile", "auto", "sedan", "\u8f66", "\u8eca", "\u6c7d\u8f66",
        "\u6c7d\u8eca", "\u5c0f\u6c7d\u8f66", "\u8f7f\u8f66", "\u8f66\u5b50", "\u8eca\u5b50",
        "\u304f\u308b\u307e", "\uc790\ub3d9\ucc28", "coche", "carro",
    ),
    "bus": (
        "coach", "shuttle", "\u516c\u4ea4", "\u516c\u4ea4\u8f66", "\u516c\u5171\u6c7d\u8f66",
        "\u516c\u5171\u6c7d\u8eca", "\u5df4\u58eb", "\u5927\u5df4", "\u30d0\u30b9", "\ubc84\uc2a4", "autobus", "onibus",
    ),
    "bicycle": (
        "bike", "cycle", "pushbike", "\u81ea\u884c\u8f66", "\u81ea\u884c\u8eca",
        "\u5355\u8f66", "\u55ae\u8eca", "\u811a\u8e0f\u8f66", "\u8173\u8e0f\u8eca",
        "\u81ea\u8ee2\u8eca", "\uc790\uc804\uac70", "bicicleta",
    ),
    "boat": (
        "ship", "sailboat", "vessel", "\u8239", "\u5c0f\u8239", "\u8f6e\u8239",
        "\u8f2a\u8239", "\u8239\u8236", "\u3075\u306d", "\ubc30", "barco",
    ),
    "train": (
        "railway", "locomotive", "\u706b\u8f66", "\u706b\u8eca", "\u5217\u8f66",
        "\u5217\u8eca", "\u52a8\u8f66", "\u52d5\u8eca", "\u7535\u8f66", "\u96fb\u8eca", "\u3067\u3093\u3057\u3083",
        "\uae30\ucc28", "tren", "trem",
    ),
    "airplane": (
        "plane", "aircraft", "jet", "\u98de\u673a", "\u98db\u6a5f", "\u98de\u884c\u673a",
        "\u98db\u884c\u6a5f", "\u98db\u884c\u6a5f", "\u3072\u3053\u3046\u304d", "\ube44\ud589\uae30",
        "avion", "aviao",
    ),
    "house": (
        "home", "cottage", "\u623f\u5b50", "\u623f\u5c4b", "\u5bb6", "\u5c4b\u5b50",
        "\u5c0f\u5c4b", "\u3044\u3048", "\uc9d1", "casa",
    ),
    "door": (
        "gate", "entrance", "\u95e8", "\u9580", "\u5927\u95e8", "\u5927\u9580",
        "\u95e8\u53e3", "\u9580\u53e3", "\u6237", "\u6236", "\u30c9\u30a2", "\ubb38", "puerta", "porta",
    ),
    "hat": (
        "cap", "beanie", "\u5e3d", "\u5e3d\u5b50", "\u5c0f\u5e3d\u5b50",
        "\u307c\u3046\u3057", "\ubaa8\uc790", "sombrero", "chapeu",
    ),
    "shoe": (
        "shoes", "sneaker", "sneakers", "boot", "boots", "\u978b", "\u978b\u5b50",
        "\u8fd0\u52a8\u978b", "\u904b\u52d5\u978b", "\u9774\u5b50", "\u304f\u3064",
        "\uc2e0\ubc1c", "zapato", "sapato",
    ),
    "cake": (
        "cupcake", "birthday cake", "\u86cb\u7cd5", "\u751f\u65e5\u86cb\u7cd5",
        "\u7cd5\u70b9", "\u7cd5\u9ede", "\u30b1\u30fc\u30ad", "\ucf00\uc774\ud06c", "pastel", "bolo",
    ),
    "pizza": (
        "\u62ab\u8428", "\u62ab\u85a9", "\u6bd4\u8428", "\u30d4\u30b6", "\ud53c\uc790", "pizza",
    ),
    "ice_cream": (
        "icecream", "ice-cream", "gelato", "soft serve", "popsicle",
        "\u51b0\u6dc7\u6dcb", "\u51b0\u6fc0\u51cc", "\u51b0\u68cd", "\u96ea\u7cd5",
        "\u30a2\u30a4\u30b9", "\u30a2\u30a4\u30b9\u30af\u30ea\u30fc\u30e0",
        "\uc544\uc774\uc2a4\ud06c\ub9bc", "helado", "sorvete",
    ),
    "toothbrush": (
        "tooth brush", "\u7259\u5237", "\u6b6f\u30d6\u30e9\u30b7", "\uce6b\uc194",
        "cepillo dental", "cepillo de dientes", "escova de dentes",
    ),
    "guitar": (
        "acoustic guitar", "electric guitar", "\u5409\u4ed6", "\u30ae\u30bf\u30fc",
        "\uae30\ud0c0", "guitarra", "violao",
    ),
    "ball": (
        "balls", "football", "soccer ball", "basketball", "\u7403", "\u76ae\u7403",
        "\u5706\u7403", "\u5713\u7403", "\u30dc\u30fc\u30eb", "\uacf5", "pelota", "bola",
    ),
    "kite": (
        "kites", "\u98ce\u7b5d", "\u98a8\u7b8f", "\u7eb8\u9e22", "\u7d19\u9cf6",
        "\u51e7", "\u305f\u3053", "\uc5f0", "cometa", "pipa",
    ),
    "heart": (
        "love", "heart shape", "\u5fc3", "\u5fc3\u5f62", "\u7231\u5fc3", "\u611b\u5fc3",
        "\u7ea2\u5fc3", "\u7d05\u5fc3", "\u30cf\u30fc\u30c8", "\ud558\ud2b8",
        "corazon", "coracao",
    ),
    "table": (
        "desk", "dining table", "coffee table", "\u684c", "\u684c\u5b50", "\u9910\u684c",
        "\u66f8\u684c", "\u4e66\u684c", "\u30c6\u30fc\u30d6\u30eb", "\ud0c1\uc790",
        "mesa", "stol",
    ),
    "lamp": (
        "desk lamp", "night lamp", "\u706f", "\u53f0\u706f", "\u6aaf\u71c8", "\u5c0f\u706f", "\u5c0f\u71c8",
        "\u30e9\u30f3\u30d7", "\ub7a8\ud504", "lampara", "lampada", "luminaria",
    ),
    "spoon": (
        "spoons", "soup spoon", "\u52fa", "\u52fa\u5b50", "\u6c64\u5319", "\u6e6f\u5319",
        "\u30b9\u30d7\u30fc\u30f3", "\uc22b\uac00\ub77d", "cuchara", "colher", "lozhka",
    ),
    "fork": (
        "forks", "\u53c9", "\u53c9\u5b50", "\u9910\u53c9", "\u30d5\u30a9\u30fc\u30af",
        "\ud3ec\ud06c", "tenedor", "garfo", "vilka",
    ),
    "bottle": (
        "water bottle", "plastic bottle", "\u74f6", "\u74f6\u5b50", "\u6c34\u74f6",
        "\u98f2\u6599\u74f6", "\u996e\u6599\u74f6", "\u30dc\u30c8\u30eb", "\ubcd1",
        "botella", "garrafa", "butylka",
    ),
    "backpack": (
        "bag", "school bag", "rucksack", "\u5305", "\u80cc\u5305", "\u4e66\u5305",
        "\u66f8\u5305", "\u30ea\u30e5\u30c3\u30af", "\ubc30\ub0ad", "mochila", "ryukzak",
    ),
    "scissors": (
        "scissor", "shears", "\u526a", "\u526a\u5200", "\u526a\u5b50", "\u306f\u3055\u307f",
        "\u30cf\u30b5\u30df", "\uac00\uc704", "tijeras", "tesoura", "nozhnitsy",
    ),
    "pencil": (
        "pencils", "\u94c5\u7b14", "\u925b\u7b46", "\u6728\u94c5\u7b14", "\u6728\u925b\u7b46",
        "\u3048\u3093\u3074\u3064", "\u925b\u7b46", "\uc5f0\ud544", "lapiz", "lapis",
        "karandash",
    ),
    "camera": (
        "photo camera", "\u76f8\u673a", "\u76f8\u6a5f", "\u7167\u76f8\u673a", "\u7167\u76f8\u6a5f",
        "\u30ab\u30e1\u30e9", "\uce74\uba54\ub77c", "camara", "camera", "kamera",
    ),
    "television": (
        "tv", "tele", "\u7535\u89c6", "\u96fb\u8996", "\u7535\u89c6\u673a", "\u96fb\u8996\u6a5f",
        "\u30c6\u30ec\u30d3", "\ud154\ub808\ube44\uc804", "television", "televisión",
        "televisao", "televisão", "televizor",
    ),
    "computer": (
        "pc", "laptop", "desktop", "\u7535\u8111", "\u96fb\u8166", "\u8ba1\u7b97\u673a",
        "\u8a08\u7b97\u6a5f", "\u7b14\u8bb0\u672c\u7535\u8111", "\u7b46\u8a18\u578b\u96fb\u8166",
        "\u30d1\u30bd\u30b3\u30f3", "\u30b3\u30f3\u30d4\u30e5\u30fc\u30bf\u30fc",
        "\ucef4\ud4e8\ud130", "computadora", "computador", "kompyuter",
    ),
    "shirt": (
        "tshirt", "t-shirt", "tee", "\u886c\u886b", "\u896f\u886b", "\u4e0a\u8863",
        "\u77ed\u8896", "\u30b7\u30e3\u30c4", "\uc154\uce20", "camisa", "rubashka",
    ),
    "pants": (
        "trousers", "jeans", "\u88e4", "\u88e4\u5b50", "\u957f\u88e4", "\u9577\u8932",
        "\u725b\u4ed4\u88e4", "\u725b\u4ed4\u8932", "\u30ba\u30dc\u30f3", "\ubc14\uc9c0", "pantalones", "calca",
    ),
    "sock": (
        "socks", "\u889c", "\u889c\u5b50", "\u896a\u5b50", "\u77ed\u889c", "\u77ed\u896a", "\u9774\u4e0b",
        "\u304f\u3064\u3057\u305f", "\uc591\ub9d0", "calcetin", "calcetines", "meia",
    ),
    "glasses": (
        "eyeglasses", "spectacles", "\u773c\u955c", "\u773c\u93e1", "\u773c\u955c\u513f",
        "\u773c\u93e1\u5152", "\u3081\u304c\u306d", "\u773c\u93e1", "\uc548\uacbd",
        "gafas", "lentes", "oculos", "óculos",
    ),
    "candle": (
        "candles", "\u8721\u70db", "\u881f\u71ed", "\u8721", "\u881f", "\u308d\u3046\u305d\u304f",
        "\u30ed\u30a6\u30bd\u30af", "\uc591\ucd08", "vela", "svecha",
    ),
    "broom": (
        "sweeper", "\u626b\u5e1a", "\u6383\u5e1a", "\u626b\u628a", "\u6383\u628a",
        "\u307b\u3046\u304d", "\u30db\u30a6\u30ad", "\ube57\uc790\ub8e8", "escoba",
        "vassoura", "metla",
    ),
    "bucket": (
        "pail", "\u6876", "\u6c34\u6876", "\u5851\u6599\u6876", "\u30d0\u30b1\u30c4",
        "\uc591\ub3d9\uc774", "cubo", "balde", "vedro",
    ),
    "ladder": (
        "step ladder", "\u68af", "\u68af\u5b50", "\u722c\u68af", "\u306f\u3057\u3054",
        "\u30cf\u30b7\u30b4", "\uc0ac\ub2e4\ub9ac", "escalera", "escada", "lestnica",
    ),
    "bridge": (
        "overpass", "\u6865", "\u6a4b", "\u6865\u6881", "\u6a4b\u6a11", "\u5927\u6865",
        "\u5927\u6a4b", "\u306f\u3057", "\u6a4b", "\ub2e4\ub9ac", "puente", "ponte", "most",
    ),
}

_TEXT_NORMALIZER_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_HAN_INNER_SPACE_RE = re.compile(
    r"(?<=[\u3400-\u9fff\uf900-\ufaff])\s+(?=[\u3400-\u9fff\uf900-\ufaff])"
)
# Allowlist descriptive prefixes 小/大/白/老 (small/big/white/old): little kitten, white rabbit, and big turtle are valid guesses.
# Dangerous single-character compound prefixes in the vocabulary are 火/列/动/单/電/公/月 (train differs from car; moon differs from ball),
# disjoint from descriptive prefixes; hot dog remains blocked via 热. Recheck this disjointness when changing vocabulary.
_CJK_ALIAS_PREFIX_CHARS = frozenset("是像猜画畫答为為只条條个個张張小大白老")
# Allow only sentence-final particles, which may directly follow an answer (e.g. 是猫啦/猫哦); do not relax
# all CJK compound boundaries. Recheck them together with the dangerous compounds above when updating vocabulary.
_CJK_ALIAS_SUFFIX_CHARS = frozenset("吗嗎吧呢呀啊喵嘛么麼啦哦呗唄哟喲")
_CJK_ALIAS_NEGATION_RE = re.compile(
    r"(?:不是|并非|並非|不像(?:是)?|不叫|非|"
    r"不(?:觉得|覺得|认为|認為)(?:它|牠|这|這|这个|這個|那|那个|那個)?"
    r"(?:东西|東西)?是?)"
    r"(?:一?[只隻个個条條]|这[个個只隻]|這[個只隻]|那[个個只隻])?$"
)
_SPACED_ALIAS_NEGATION_RE = re.compile(
    r"(?:"
    r"(?:\bnot|\bis\s+not|\b(?:it|this|that)\s+s\s+not|\bisn['’]?t|\bisnt|\bне|"
    r"\bno(?:\s+es)?|\bn[aã]o(?:\s+[eé])?)\s+"
    r"|\b(?:do\s+not|don\s+t|does\s+not|doesn\s+t|did\s+not|didn\s+t)\s+"
    r"(?:think|believe|feel)\s+"
    r"(?:(?:it|this|that)\s+)?(?:(?:is|s)\s+)?"
    r")"
    r"(?:(?:a|an|the|this|that|um|uma|o|este|esta|esse|essa|"
    r"un|una|el|la|ese|esa)\s+)?$",
    re.IGNORECASE,
)
_ALIAS_NEGATION_SUFFIXES = (
    "じゃない", "じゃなかった", "じゃありません",
    "ではない", "ではなかった", "ではありません",
    "이 아니야", "가 아니야", "은 아니야", "는 아니야", "도 아니야", "아니야",
    "이 아니에요", "가 아니에요", "은 아니에요", "는 아니에요", "도 아니에요", "아니에요",
    "이 아니라", "가 아니라", "은 아니라", "는 아니라", "도 아니라", "아니라",
    "이 아니고", "가 아니고", "은 아니고", "는 아니고", "도 아니고", "아니고",
    "이 아니다", "가 아니다", "은 아니다", "는 아니다", "도 아니다", "아니다",
    "이 아닙니다", "가 아닙니다", "은 아닙니다", "는 아닙니다", "도 아닙니다", "아닙니다",
    "이 아닌데", "가 아닌데", "은 아닌데", "는 아닌데", "도 아닌데", "아닌데",
    "이 아닌", "가 아닌", "은 아닌", "는 아닌", "도 아닌", "아닌",
    "지 않아", "지는 않아", "지도 않아",
    "지 않다", "지는 않다", "지도 않다",
    "지 않는다", "지는 않는다", "지도 않는다",
    "지 않습니다", "지는 않습니다", "지도 않습니다",
    "지 않은데", "지는 않은데", "지도 않은데",
)
_KOREAN_AFFIRMATIVE_QUESTION_SUFFIXES = frozenset(
    unicodedata.normalize("NFKD", f"{particle}아닌가{honorific}")
    for particle in ("", "이", "가", "은", "는", "도")
    for honorific in ("", "요")
)
_USER_GUESS_INTENT_RE = re.compile(
    r"(?:"
    r"\b(?:i\s+guess|my\s+guess|is\s+(?:it|this|that)|could\s+it\s+be|maybe\s+(?:it'?s|this\s+is)|looks?\s+like|answer\s+is)\b"
    r"|\b(?:mi\s+respuesta|la\s+respuesta)\s+es\b"
    r"|\b(?:minha\s+resposta|a\s+resposta|meu\s+palpite)\s+[eé]\b"
    r"|\b(?:мой\s+ответ|моя\s+догадка)(?:\s+это)?\b"
    r"|我猜|猜(?:是|这个|這個)|是不是|应该是|應該是|大概是|难道是|難道是|答案是"
    r"|答え|かな|같아|아닌가(?:요)?|정답|palpite|será|parece|creo\s+que"
    r")",
    re.IGNORECASE,
)
_AI_RETRY_HINT_RE = re.compile(
    r"(?:"
    r"\b(?:hint|clue|guess\s+again|try\s+again|one\s+more|it(?:'s|\s+is)\s+(?:a|an|the|yellow|red|blue|green|round|curved|small|big|long|short|not)|it\s+has|looks?\s+like|color)\b"
    r"|提示|线索|線索|再猜|再试|再試|再想|它是|牠是|这个是|這個是|画的是|畫的是|有点像|有點像|颜色|顏色|用来|用來|拿来|拿來|用途|是.{1,24}用的|不是.*(?:是|像|有|颜色|顏色)|不对.*(?:是|像|有|颜色|顏色)"
    r")",
    re.IGNORECASE,
)
# Common score announcements in all supported locales. This is a conservative
# backstop, not a semantic judge: reserve these phrases for scored events,
# including when a chat reply quotes or negates them. Prompts handle paraphrases.
_USER_GUESS_SUCCESS_LINE_RE = re.compile(
    r"猜[对對中]|答[对對]|正解|当た(?:り|った)|當た(?:り|った)"
    r"|정답|맞혔|맞췄"
    r"|\byou\s+(?:guessed\s+(?:it\s+)?(?:right|correctly)|got\s+it|nailed\s+it)\b"
    r"|\byour\s+(?:guess|answer)\s+is\s+(?:right|correct)\b"
    r"|\b(?:ты|вы)\s+(?:угадал[аи]?|прав[аы]?)\b"
    r"|\b(?:acertaste|adivinaste|acertou|adivinhou)\b",
    re.IGNORECASE,
)


def _normalize_locale(value: Any) -> str:
    """Normalize a locale string to one of ``SUPPORTED_LOCALES``, defaulting to ``en``."""
    raw = str(value or "").strip()
    lowered = raw.lower().replace("_", "-")
    if lowered in {"zh", "zh-cn", "zh-hans"}:
        return "zh-CN"
    if lowered in {"zh-tw", "zh-hant", "zh-hk"}:
        return "zh-TW"
    for locale in SUPPORTED_LOCALES:
        if lowered == locale.lower() or lowered.startswith(f"{locale.lower()}-"):
            return locale
    return "en"


def _session_key(character_name: str, session_id: str) -> str:
    """Build the canonical Drawing Guess session dictionary key."""
    return f"{character_name}:{session_id}"


def _word_label(word: DrawingGuessWord, locale: str) -> str:
    """Return the localized display label for ``word``, falling back to English."""
    return word.labels.get(locale) or word.labels["en"]


def _word_public(word: DrawingGuessWord, locale: str) -> dict[str, Any]:
    """Return the public API payload dictionary for ``word`` in ``locale``."""
    return {
        "id": word.id,
        "label": _word_label(word, locale),
        "category": word.category,
    }


def _word_aliases(word: DrawingGuessWord) -> set[str]:
    """Return all accepted guess and leak-detection aliases for ``word``."""
    aliases = {word.id, word.id.replace("_", " ")}
    for label in word.labels.values():
        aliases.add(label)
    aliases.update(_WORD_EXTRA_ALIASES.get(word.id, ()))
    if word.id == "ice_cream":
        aliases.update({"icecream", "ice-cream", "冰激凌"})
    if word.id == "bicycle":
        aliases.update({"bike", "单车", "單車"})
    if word.id == "phone":
        aliases.update({"mobile", "smartphone", "电话", "電話"})
    return aliases


def _collapse_han_spaces(text: str) -> str:
    """Collapse ASR whitespace inserted between adjacent Han characters."""
    return _HAN_INNER_SPACE_RE.sub("", text)


def _fold_guess_text(value: Any) -> str:
    """NFKC/NFKD casefold ``value`` and strip combining diacritics."""
    text = unicodedata.normalize("NFKC", str(value or "").strip()).casefold()
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )


def _normalize_guess_text(value: Any) -> str:
    """Remove punctuation and whitespace from folded guess text."""
    return _TEXT_NORMALIZER_RE.sub("", _fold_guess_text(value))


def _spaced_guess_text(value: Any) -> str:
    """Replace punctuation runs with single spaces in folded guess text."""
    return _TEXT_NORMALIZER_RE.sub(" ", _fold_guess_text(value)).strip()


def _cjk_boundary_ok(text: str, start: int, end: int) -> bool:
    """Check whether a CJK alias slice respects compound-word prefix/suffix boundaries."""
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    before_ok = (
        not before
        or not _CJK_CHAR_RE.fullmatch(before)
        or before in _CJK_ALIAS_PREFIX_CHARS
    )
    after_ok = (
        not after
        or not _CJK_CHAR_RE.fullmatch(after)
        or after in _CJK_ALIAS_SUFFIX_CHARS
    )
    return before_ok and after_ok


def _alias_is_negated(text: str, start: int, end: int) -> bool:
    """Return whether the alias occurrence at ``[start:end]`` is negated in ``text``."""
    prefix = text[:start]
    suffix = text[end:].lstrip()
    compact_suffix = re.sub(r"\s+", "", suffix)
    korean_affirmative_question = compact_suffix.rstrip("?？!！.") in (
        _KOREAN_AFFIRMATIVE_QUESTION_SUFFIXES
    )
    return bool(
        _CJK_ALIAS_NEGATION_RE.search(prefix)
        or _SPACED_ALIAS_NEGATION_RE.search(prefix)
        or (
            not korean_affirmative_question
            and any(
                compact_suffix.startswith(re.sub(r"\s+", "", _fold_guess_text(marker)))
                for marker in _ALIAS_NEGATION_SUFFIXES
            )
        )
    )


def _contains_alias_with_guess_boundary(text: Any, alias: Any) -> bool:
    """Match an affirmative guess alias respecting script word boundaries and negation."""
    normalized_text = _normalize_guess_text(text)
    normalized_alias = _normalize_guess_text(alias)
    if not normalized_text or not normalized_alias:
        return False
    if normalized_text == normalized_alias:
        return True

    folded_alias = _collapse_han_spaces(_fold_guess_text(alias))
    if _CJK_CHAR_RE.search(folded_alias):
        folded_text = _collapse_han_spaces(_fold_guess_text(text))
        start = folded_text.find(folded_alias)
        while start >= 0:
            end = start + len(folded_alias)
            if _cjk_boundary_ok(folded_text, start, end) and not _alias_is_negated(
                folded_text, start, end
            ):
                return True
            start = folded_text.find(folded_alias, start + 1)
        return False

    spaced_alias = _spaced_guess_text(alias)
    if not spaced_alias:
        return False
    spaced_text = _spaced_guess_text(text)
    alias_pattern = re.compile(
        rf"(?<![a-z0-9Ѐ-ӿ]){re.escape(spaced_alias)}(?![a-z0-9Ѐ-ӿ])"
    )
    return any(
        not _alias_is_negated(spaced_text, match.start(), match.end())
        for match in alias_pattern.finditer(spaced_text)
    )


def _matches_word(
    text: Any,
    word: DrawingGuessWord,
    word_aliases_fn: Any = None,
) -> bool:
    """Return whether ``text`` affirmatively guesses ``word``."""
    if word_aliases_fn is None:
        word_aliases_fn = _word_aliases
    for alias in word_aliases_fn(word):
        if _contains_alias_with_guess_boundary(text, alias):
            return True
    return False


def _matches_exact_word_alias(
    text: Any,
    word: DrawingGuessWord,
    word_aliases_fn: Any = None,
) -> bool:
    """Return whether normalized ``text`` equals any alias of ``word``."""
    normalized_text = _normalize_guess_text(text)
    if not normalized_text:
        return False
    if word_aliases_fn is None:
        word_aliases_fn = _word_aliases
    return any(
        _normalize_guess_text(alias) == normalized_text for alias in word_aliases_fn(word)
    )


def _mentions_word_alias(
    text: Any,
    word: DrawingGuessWord,
    word_aliases_fn: Any = None,
) -> bool:
    """Return whether ``text`` contains any non-negated alias of ``word``."""
    if word_aliases_fn is None:
        word_aliases_fn = _word_aliases
    for alias in word_aliases_fn(word):
        if _contains_alias_with_guess_boundary(text, alias):
            return True
    return False


def _contains_alias_with_output_boundary(text: Any, alias: Any) -> bool:
    """Match an answer alias in model output without guess-intent negation exemptions."""
    folded_text = _collapse_han_spaces(_fold_guess_text(text))
    folded_alias = _collapse_han_spaces(_fold_guess_text(alias))
    if not folded_text or not folded_alias:
        return False
    if folded_text == folded_alias:
        return True

    if _CJK_CHAR_RE.search(folded_alias):
        han_count = len(_CJK_CHAR_RE.findall(folded_alias))
        start = folded_text.find(folded_alias)
        while start >= 0:
            end = start + len(folded_alias)
            if han_count > 1 or _cjk_boundary_ok(folded_text, start, end):
                return True
            start = folded_text.find(folded_alias, start + 1)
        return False

    spaced_alias = _spaced_guess_text(alias)
    if not spaced_alias:
        return False
    spaced_text = _spaced_guess_text(text)
    alias_pattern = re.compile(
        rf"(?<![a-z0-9Ѐ-ӿ]){re.escape(spaced_alias)}(?![a-z0-9Ѐ-ӿ])"
    )
    return alias_pattern.search(spaced_text) is not None


def _model_output_mentions_word(
    text: Any,
    word: DrawingGuessWord,
    word_aliases_fn: Any = None,
) -> bool:
    """Return whether model output ``text`` leaks any alias of ``word``."""
    if word_aliases_fn is None:
        word_aliases_fn = _word_aliases
    return any(
        _contains_alias_with_output_boundary(text, alias)
        for alias in word_aliases_fn(word)
    )


def _hidden_answer_for_model_output(session: dict[str, Any]) -> DrawingGuessWord | None:
    """Return the currently hidden answer word for the session's active phase."""
    phase = str(session.get("phase") or "")
    if phase in {"ai_drawing", "user_guessing"}:
        return _WORD_BY_ID.get(str(session.get("ai_word_id") or ""))
    if phase in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        return _WORD_BY_ID.get(str(session.get("user_word_id") or ""))
    return None


def _guard_hidden_answer_model_line(
    line: Any,
    *,
    session: dict[str, Any],
    allow_answer_reveal: bool = False,
    answer: DrawingGuessWord | None = None,
    hidden_answer_for_model_output_fn: Any = None,
    model_output_mentions_word_fn: Any = None,
    word_aliases_fn: Any = None,
) -> tuple[str, bool]:
    """Return ``("", True)`` when a non-public model line leaks a hidden answer."""
    safe_line = str(line or "").strip()
    if hidden_answer_for_model_output_fn is None:
        hidden_answer_for_model_output_fn = _hidden_answer_for_model_output
    if model_output_mentions_word_fn is None:
        model_output_mentions_word_fn = lambda t, w: _model_output_mentions_word(t, w, word_aliases_fn=word_aliases_fn)
    hidden_answer = answer or hidden_answer_for_model_output_fn(session)
    if (
        not safe_line
        or allow_answer_reveal
        or hidden_answer is None
        or not model_output_mentions_word_fn(safe_line, hidden_answer)
    ):
        return safe_line, False
    return "", True


def _has_user_guess_intent(text: str) -> bool:
    """Return whether ``text`` carries explicit guess-intent phrasing."""
    return bool(_USER_GUESS_INTENT_RE.search(_collapse_han_spaces(str(text or ""))))


def _has_unscored_user_guess_success(line: str, session: dict[str, Any]) -> bool:
    """Return whether a chat/hint line claims success while ``user_guessing`` is active."""
    return session.get("phase") == "user_guessing" and bool(
        _USER_GUESS_SUCCESS_LINE_RE.search(
            _collapse_han_spaces(unicodedata.normalize("NFKC", line))
        )
    )


def _looks_like_compact_word_guess(text: str) -> bool:
    """Return whether short text looks like a terse Chinese/question guess."""
    value = str(text or "").strip()
    normalized = _normalize_guess_text(value)
    if not normalized or len(normalized) > 24:
        return False
    return any(marker in value for marker in ("是", "吧", "吗", "嗎", "?", "？"))


def _extract_user_guess_word(
    text: str,
    matches_exact_word_alias_fn: Any = None,
    mentions_word_alias_fn: Any = None,
    word_aliases_fn: Any = None,
) -> DrawingGuessWord | None:
    """Extract a matching bank word from a direct or intent-framed user guess."""
    if matches_exact_word_alias_fn is None:
        matches_exact_word_alias_fn = lambda t, w: _matches_exact_word_alias(t, w, word_aliases_fn=word_aliases_fn)
    if mentions_word_alias_fn is None:
        mentions_word_alias_fn = lambda t, w: _mentions_word_alias(t, w, word_aliases_fn=word_aliases_fn)
    for word in WORDS:
        if matches_exact_word_alias_fn(text, word):
            return word
    if not _has_user_guess_intent(text) and not _looks_like_compact_word_guess(text):
        return None
    for word in WORDS:
        if mentions_word_alias_fn(text, word):
            return word
    return None


def _extract_explicit_classifier_guess(
    user_text: str, guess_text: Any,
    word_aliases_fn: Any = None,
    extract_user_guess_word_fn: Any = None,
    mentions_word_alias_fn: Any = None,
) -> DrawingGuessWord | None:
    """Validate a classifier-extracted guess word against the player's actual utterance."""
    if extract_user_guess_word_fn is None:
        extract_user_guess_word_fn = lambda text: _extract_user_guess_word(text, word_aliases_fn=word_aliases_fn)
    if mentions_word_alias_fn is None:
        mentions_word_alias_fn = lambda t, w: _mentions_word_alias(t, w, word_aliases_fn=word_aliases_fn)
    candidate = extract_user_guess_word_fn(str(guess_text or ""))
    if candidate is None:
        return None
    return candidate if mentions_word_alias_fn(user_text, candidate) else None


def _is_hint_request_legacy(text: str) -> bool:
    """Legacy substring check for player hint requests."""
    lowered = text.lower()
    return any(
        token in lowered
        for token in ("提示", "hint", "ヒント", "힌트", "подсказ", "pista", "dica")
    )


def _is_hint_request(text: str) -> bool:
    """Return whether ``text`` asks the drawer for a hint or clue."""
    lowered = text.lower()
    return any(
        token in lowered
        for token in (
            "提示",
            "线索",
            "線索",
            "hint",
            "clue",
            "ヒント",
            "힌트",
            "подсказ",
            "pista",
            "dica",
        )
    )


def _is_direct_answer_request(text: str) -> bool:
    """Return whether ``text`` asks to directly reveal the hidden answer or surrender."""
    lowered = _fold_guess_text(text)
    if not lowered:
        return False
    return any(
        _fold_guess_text(token) in lowered
        for token in (
            "答案是什么",
            "答案是啥",
            "告诉我答案",
            "告訴我答案",
            "直接告诉我",
            "直接告訴我",
            "公布答案",
            "揭晓答案",
            "揭曉答案",
            "不猜了",
            "what is the answer",
            "what's the answer",
            "tell me the answer",
            "give me the answer",
            "reveal the answer",
            "show the answer",
            "i give up",
            "答えを教えて",
            "正解を教えて",
            "정답 알려",
            "какой ответ",
            "скажи ответ",
            "покажи ответ",
            "раскрой ответ",
            "я сдаюсь",
            "сдаюсь",
            "qual e a resposta",
            "diga a resposta",
            "mostre a resposta",
            "revele a resposta",
            "eu desisto",
            "desisto",
            "cual es la respuesta",
            "dime la respuesta",
            "muestrame la respuesta",
            "revela la respuesta",
            "revelame la respuesta",
            "me rindo",
        )
    )


def _is_ai_retry_hint(text: str) -> bool:
    """Return whether ``text`` provides a hint or asks the AI to guess again."""
    value = str(text or "").strip()
    if not value:
        return False
    return _is_hint_request(value) or bool(_AI_RETRY_HINT_RE.search(value))


def _cleanup_sessions(
    now: float | None = None,
    *,
    sessions: dict[str, dict[str, Any]] | None = None,
    ttl_seconds: float = SESSION_TTL_SECONDS,
) -> None:
    """Evict Drawing Guess sessions inactive longer than ``ttl_seconds``."""
    store = _drawing_guess_sessions if sessions is None else sessions
    current_time = time.time() if now is None else now
    expired = [
        key
        for key, value in store.items()
        if current_time - float(value.get("last_activity") or 0) > ttl_seconds
    ]
    for key in expired:
        store.pop(key, None)


def _touch(session: dict[str, Any], *, now: float | None = None) -> None:
    """Update ``session['last_activity']`` to the current timestamp."""
    session["last_activity"] = time.time() if now is None else now


def _get_session_lock(
    session: dict[str, Any],
    *,
    lock_cls: type[asyncio.Lock] = asyncio.Lock,
) -> asyncio.Lock:
    """Return or create the per-session ``asyncio.Lock``."""
    lock = session.get(_SESSION_LOCK_KEY)
    if not isinstance(lock, lock_cls):
        lock = lock_cls()
        session[_SESSION_LOCK_KEY] = lock
    return lock


async def _acquire_session_lock(
    session: dict[str, Any],
    locale: str,
    *,
    get_lock_fn: Callable[[dict[str, Any]], asyncio.Lock] | None = None,
    public_round_state_fn: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
) -> tuple[asyncio.Lock | None, dict[str, Any] | None]:
    """Try acquiring the per-session lock immediately, returning a busy payload if held."""
    lock_getter = get_lock_fn or _get_session_lock
    round_state_builder = public_round_state_fn or _public_round_state
    lock = lock_getter(session)
    if lock.locked():
        return None, {
            "ok": False,
            "reason": "session_busy",
            "state": round_state_builder(session, locale),
        }
    await lock.acquire()
    return lock, None


def _unique_valid_word_ids(value: Any) -> list[str]:
    """Deduplicate an iterable of word IDs while filtering to valid bank entries."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in value or []:
        word_id = str(raw or "")
        if word_id in _WORD_BY_ID and word_id not in seen:
            seen.add(word_id)
            result.append(word_id)
    return result


def _shuffled_word_ids(word_ids: Iterable[str], *, rng: Any = random) -> list[str]:
    """Return a newly shuffled list of valid unique word IDs."""
    result = _unique_valid_word_ids(word_ids)
    rng.shuffle(result)
    return result


def _new_word_cycle_state(*, rng: Any = random) -> dict[str, Any]:
    """Partition the word bank into two non-overlapping anti-repeat pools."""
    shuffled_word_ids = _shuffled_word_ids(_WORD_IDS, rng=rng)
    pool1 = shuffled_word_ids[:WORD_DEDUP_POOL_SIZE]
    pool2 = shuffled_word_ids[WORD_DEDUP_POOL_SIZE:]
    return {
        "pool1": pool1,
        "pool2": pool2,
        "active_pool": "pool1",
        "remaining_ids": list(pool1),
    }


def _activate_word_cycle_pool(
    state: dict[str, Any], pool_name: str, *, rng: Any = random
) -> None:
    """Activate ``pool1`` or ``pool2`` and reshuffle its remaining queue."""
    normalized_pool = "pool1" if pool_name == "pool1" else "pool2"
    state["active_pool"] = normalized_pool
    state["remaining_ids"] = _shuffled_word_ids(state.get(normalized_pool) or [], rng=rng)


def _reset_word_cycle_state(state: dict[str, Any], *, rng: Any = random) -> None:
    """Rebuild ``state`` in-place from a fresh two-pool partition."""
    state.clear()
    state.update(_new_word_cycle_state(rng=rng))


def _normalize_word_cycle_state(value: Any, *, rng: Any = random) -> dict[str, Any]:
    """Validate or repair a persisted two-pool word-cycle state dictionary."""
    if not isinstance(value, dict):
        return _new_word_cycle_state(rng=rng)
    state: dict[str, Any] = {
        "pool1": _unique_valid_word_ids(value.get("pool1")),
        "pool2": _unique_valid_word_ids(value.get("pool2")),
        "active_pool": None,
        "remaining_ids": [],
    }
    if (
        not state["pool1"]
        or not state["pool2"]
        or set(state["pool1"]) & set(state["pool2"])
        or set(state["pool1"]) | set(state["pool2"]) != set(_WORD_IDS)
    ):
        return _new_word_cycle_state(rng=rng)
    active_pool = value.get("active_pool")
    if active_pool in {"pool1", "pool2"}:
        state["active_pool"] = active_pool
        active_set = set(state[active_pool])
        state["remaining_ids"] = [
            word_id
            for word_id in _unique_valid_word_ids(value.get("remaining_ids"))
            if word_id in active_set
        ]
    else:
        _activate_word_cycle_pool(state, "pool1", rng=rng)
    return state


def _rollover_word_cycle_pool_if_needed(
    state: dict[str, Any], *, rng: Any = random
) -> None:
    """Switch active word pools once remaining entries fall to the rollover threshold."""
    active_pool = state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _reset_word_cycle_state(state, rng=rng)
        return
    other_pool = "pool1" if active_pool == "pool2" else "pool2"
    active_ids = _unique_valid_word_ids(state.get(active_pool))
    other_ids = _unique_valid_word_ids(state.get(other_pool))
    remaining = [
        word_id
        for word_id in _unique_valid_word_ids(state.get("remaining_ids"))
        if word_id in set(active_ids)
    ]
    if not active_ids or not other_ids:
        _reset_word_cycle_state(state, rng=rng)
        return
    if len(remaining) > WORD_DEDUP_ROLLOVER_REMAINING:
        state["remaining_ids"] = remaining
        return

    remaining_set = set(remaining)
    consumed_ids = [word_id for word_id in active_ids if word_id not in remaining_set]
    state[active_pool] = consumed_ids
    state[other_pool] = _shuffled_word_ids([*other_ids, *remaining], rng=rng)
    _activate_word_cycle_pool(state, other_pool, rng=rng)


def _peek_word_ids_from_cycle(
    state: dict[str, Any],
    count: int,
    *,
    excluded_ids: Iterable[str] = (),
    rng: Any = random,
) -> list[str]:
    """Sample ``count`` candidate word IDs from the active cycle pool without consuming."""
    target_count = max(0, int(count or 0))
    if target_count <= 0:
        return []
    _rollover_word_cycle_pool_if_needed(state, rng=rng)
    active_pool = state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _reset_word_cycle_state(state, rng=rng)
    excluded = {str(word_id) for word_id in excluded_ids}
    available = [
        word_id
        for word_id in _unique_valid_word_ids(state.get("remaining_ids"))
        if word_id not in excluded
    ]
    if len(available) >= target_count:
        return rng.sample(available, target_count)

    fallback = [
        word_id
        for word_id in _WORD_IDS
        if word_id not in excluded and word_id not in set(available)
    ]
    rng.shuffle(fallback)
    return [*available, *fallback[: target_count - len(available)]]


def _exclude_word_id_from_cycle(
    state: dict[str, Any], word_id: str, *, rng: Any = random
) -> None:
    """Remove a chosen ``word_id`` from ``remaining_ids`` and roll over if needed."""
    normalized_word_id = str(word_id or "")
    if normalized_word_id not in _WORD_BY_ID:
        return
    active_pool = state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _reset_word_cycle_state(state, rng=rng)
    remaining = _unique_valid_word_ids(state.get("remaining_ids"))
    if normalized_word_id in remaining:
        state["remaining_ids"] = [
            item for item in remaining if item != normalized_word_id
        ]
        _rollover_word_cycle_pool_if_needed(state, rng=rng)


def _draw_word_ids_from_cycle(
    state: dict[str, Any], count: int, *, rng: Any = random
) -> list[str]:
    """Pop ``count`` word IDs from the active cycle pool."""
    selected: list[str] = []
    target_count = max(0, int(count or 0))
    while len(selected) < target_count:
        active_pool = state.get("active_pool")
        if active_pool in {"pool1", "pool2"}:
            if not state.get("pool1") or not state.get("pool2"):
                _reset_word_cycle_state(state, rng=rng)
                continue
            remaining = _unique_valid_word_ids(state.get("remaining_ids"))
            if not remaining:
                _rollover_word_cycle_pool_if_needed(state, rng=rng)
                continue
            word_id = remaining.pop(0)
            state["remaining_ids"] = remaining
            selected.append(word_id)
            _rollover_word_cycle_pool_if_needed(state, rng=rng)
            continue

        _reset_word_cycle_state(state, rng=rng)
    return selected


def _draw_words_from_cycle(
    state: dict[str, Any], count: int, *, rng: Any = random
) -> list[DrawingGuessWord]:
    """Pop ``count`` ``DrawingGuessWord`` entries from the active cycle pool."""
    return [_WORD_BY_ID[word_id] for word_id in _draw_word_ids_from_cycle(state, count, rng=rng)]


def _pick_user_word_options(
    cycle_state: dict[str, Any],
    *,
    excluded_ids: Iterable[str] = (),
    rng: Any = random,
) -> list[DrawingGuessWord]:
    """Select ``USER_DRAW_OPTION_COUNT`` candidate draw cards for the player."""
    return [
        _WORD_BY_ID[word_id]
        for word_id in _peek_word_ids_from_cycle(
            cycle_state,
            USER_DRAW_OPTION_COUNT,
            excluded_ids=excluded_ids,
            rng=rng,
        )
    ]


def _pick_round_words(
    cycle_state: dict[str, Any], *, rng: Any = random
) -> tuple[DrawingGuessWord, list[DrawingGuessWord]]:
    """Draw the AI's word and pick disjoint player word options for a new round."""
    ai_word = _draw_words_from_cycle(cycle_state, 1, rng=rng)[0]
    return ai_word, _pick_user_word_options(
        cycle_state, excluded_ids={ai_word.id}, rng=rng
    )


def _drawing_guess_route_identity_error(
    data: dict[str, Any],
    session: dict[str, Any] | None = None,
    *,
    get_active_route_state_fn: Callable[[str, str], Any] = _get_active_game_route_state,
    mismatch_reason_fn: Callable[..., str | None] = game_route_identity_mismatch_reason,
) -> str | None:
    """Validate a direct round request against its session and active route."""
    character_name = str(data.get("lanlan_name") or "").strip()
    session_id = str(data.get("session_id") or "").strip()
    requested_generation = str(data.get("sdk_route_instance_id") or "").strip()

    bound_generation = ""
    if isinstance(session, dict):
        bound_generation = str(session.get("_sdk_route_instance_id") or "").strip()
        mismatch = mismatch_reason_fn(
            expected_session_id=session.get("session_id"),
            expected_sdk_route_instance_id=bound_generation,
            actual_session_id=session_id,
            actual_sdk_route_instance_id=requested_generation,
        )
        if mismatch:
            return mismatch

    route_state = (
        get_active_route_state_fn(character_name, "drawing_guess")
        if character_name
        else None
    )
    if isinstance(route_state, dict):
        return mismatch_reason_fn(
            expected_session_id=route_state.get("session_id"),
            expected_sdk_route_instance_id=route_state.get("_sdk_route_instance_id"),
            actual_session_id=session_id,
            actual_sdk_route_instance_id=requested_generation,
        )
    if bound_generation or requested_generation:
        return "route_instance_id_mismatch"
    return None


def _drawing_guess_session_identity_error(
    data: dict[str, Any],
    session: dict[str, Any],
    *,
    sessions: dict[str, dict[str, Any]] | None = None,
    route_identity_error_fn: Callable[[dict[str, Any], dict[str, Any] | None], str | None] | None = None,
) -> str | None:
    """Revalidate a captured session, including replacement while awaiting a lock."""
    check_route_identity = route_identity_error_fn or _drawing_guess_route_identity_error
    identity_error = check_route_identity(data, session)
    if identity_error:
        return identity_error
    store = _drawing_guess_sessions if sessions is None else sessions
    character_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "").strip()
    session_id = str(session.get("session_id") or data.get("session_id") or "").strip()
    if store.get(_session_key(character_name, session_id)) is not session:
        if str(
            session.get("_sdk_route_instance_id")
            or data.get("sdk_route_instance_id")
            or ""
        ).strip():
            return "route_instance_id_mismatch"
        return "stale_round_flow"
    return None


def _sdk_bound_drawing_guess_session_is_current(
    session: dict[str, Any],
    *,
    session_identity_error_fn: Callable[[dict[str, Any], dict[str, Any]], str | None] | None = None,
) -> bool:
    """Return whether an SDK-bound round session still owns the active route."""
    generation = str(session.get("_sdk_route_instance_id") or "").strip()
    if not generation:
        return True
    check_session_identity = (
        session_identity_error_fn or _drawing_guess_session_identity_error
    )
    identity_data = {
        "lanlan_name": session.get("lanlan_name"),
        "session_id": session.get("session_id"),
        "sdk_route_instance_id": generation,
    }
    return check_session_identity(identity_data, session) is None


def _require_session(
    data: dict[str, Any],
    *,
    sessions: dict[str, dict[str, Any]] | None = None,
    session_identity_error_fn: Callable[[dict[str, Any], dict[str, Any]], str | None] | None = None,
    touch_fn: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Look up, validate, and touch a Drawing Guess round session."""
    character_name = str(data.get("lanlan_name") or "").strip()
    session_id = str(data.get("session_id") or "").strip()
    if not character_name:
        return None, "missing_lanlan_name"
    if not session_id:
        return None, "missing_session_id"
    store = _drawing_guess_sessions if sessions is None else sessions
    session = store.get(_session_key(character_name, session_id))
    if session is None:
        return None, "session_not_found"
    check_session_identity = (
        session_identity_error_fn or _drawing_guess_session_identity_error
    )
    identity_error = check_session_identity(data, session)
    if identity_error:
        return None, identity_error
    client_round_token = data.get("client_round_token")
    session_round_token = session.get("client_round_token")
    if session_round_token is not None:
        if client_round_token is None or str(client_round_token) != str(
            session_round_token
        ):
            return None, "stale_round_flow"
    (touch_fn or _touch)(session)
    return session, None


def _score_payload(session: dict[str, Any]) -> dict[str, int]:
    """Return the normalized score dictionary for ``session``."""
    return {
        "user": int(session.get("user_score") or 0),
        "neko": int(session.get("ai_score") or 0),
    }


def _public_word_cycle_state(
    session: dict[str, Any],
    *,
    get_lock_fn: Callable[[dict[str, Any]], asyncio.Lock] | None = None,
    rng: Any = random,
) -> dict[str, Any]:
    """Serialize the session's two-pool anti-repeat word cycle state for clients."""
    cycle_state = _normalize_word_cycle_state(session.get("word_cycle"), rng=rng)
    session["word_cycle"] = cycle_state
    active_pool = cycle_state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _activate_word_cycle_pool(cycle_state, "pool1", rng=rng)
        active_pool = cycle_state["active_pool"]

    active_remaining = _unique_valid_word_ids(cycle_state.get("remaining_ids"))
    pools: dict[str, dict[str, Any]] = {}
    for pool_name in ("pool1", "pool2"):
        pool_ids = _unique_valid_word_ids(cycle_state.get(pool_name))
        if pool_name == active_pool:
            remaining_count = len(
                [word_id for word_id in active_remaining if word_id in set(pool_ids)]
            )
        else:
            remaining_count = len(pool_ids)
        pools[pool_name] = {
            "remaining_count": remaining_count,
            "locked": pool_name != active_pool,
        }

    lock_getter = get_lock_fn or _get_session_lock
    return {
        "active_pool": active_pool,
        "pools": pools,
        "request_locked": lock_getter(session).locked(),
        "rollover_remaining": WORD_DEDUP_ROLLOVER_REMAINING,
    }


def _public_round_state(
    session: dict[str, Any],
    locale: str,
    *,
    get_lock_fn: Callable[[dict[str, Any]], asyncio.Lock] | None = None,
    rng: Any = random,
) -> dict[str, Any]:
    """Serialize public round metadata, scores, timers, and word-cycle status."""
    drawing_review = session.get(_AI_DRAWING_REVIEW_KEY)
    public_drawing_review = None
    if isinstance(drawing_review, dict) and drawing_review.get("round_id") == session.get(
        "round_id"
    ):
        public_drawing_review = {
            "pending": bool(drawing_review.get("pending")),
            "status": str(drawing_review.get("status") or "pending"),
        }
    return {
        "round_id": session.get("round_id"),
        "client_round_token": session.get("client_round_token"),
        "phase": session.get("phase"),
        "scores": _score_payload(session),
        "timers": {
            "guess_seconds": ROUND_GUESS_SECONDS,
            "draw_seconds": ROUND_DRAW_SECONDS,
            "ai_guess_seconds": ROUND_AI_GUESS_SECONDS,
            "max_ai_guess_attempts": MAX_AI_GUESS_ATTEMPTS,
        },
        "ai_guess_attempts": int(session.get("ai_guess_attempts") or 0),
        "ai_drawing_review": public_drawing_review,
        "word_cycle": _public_word_cycle_state(session, get_lock_fn=get_lock_fn, rng=rng),
        "user_draw_answer": (
            _word_public(_WORD_BY_ID[str(session["user_word_id"])], locale)
            if session.get("user_word_id")
            and session.get("phase")
            in {"user_drawing", "ai_guessing", "ai_guess_feedback", "summary"}
            else None
        ),
    }


def _ensure_user_word_options(
    session: dict[str, Any], *, rng: Any = random
) -> list[str]:
    """Ensure ``session`` holds ``USER_DRAW_OPTION_COUNT`` valid player draw cards."""
    option_ids = [
        str(word_id)
        for word_id in (session.get("user_word_options") or [])
        if str(word_id) in _WORD_BY_ID
        and str(word_id) != str(session.get("ai_word_id") or "")
    ]
    if len(option_ids) >= USER_DRAW_OPTION_COUNT:
        return option_ids[:USER_DRAW_OPTION_COUNT]

    cycle_state = _normalize_word_cycle_state(session.get("word_cycle"), rng=rng)
    session["word_cycle"] = cycle_state
    options = _pick_user_word_options(
        cycle_state, excluded_ids={str(session.get("ai_word_id") or "")}, rng=rng
    )
    option_ids = [word.id for word in options]
    session["user_word_options"] = option_ids
    return option_ids


def _user_word_options_public(
    session: dict[str, Any], locale: str, *, rng: Any = random
) -> list[dict[str, str]]:
    """Return localized public payloads for the player's draw word choices."""
    return [
        _word_public(_WORD_BY_ID[word_id], locale)
        for word_id in _ensure_user_word_options(session, rng=rng)
    ]


def _choose_word_for_session(
    data: dict[str, Any],
    session: dict[str, Any],
    locale: str,
    *,
    public_round_state_fn: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    ensure_options_fn: Callable[[dict[str, Any]], list[str]] | None = None,
    options_public_fn: Callable[[dict[str, Any], str], list[dict[str, str]]] | None = None,
    sync_active_route_state_fn: Callable[[dict[str, Any], str], None] | None = None,
    rng: Any = random,
) -> dict[str, Any]:
    """Transition ``word_picking`` into ``user_drawing`` for a validated player choice."""
    round_state_fn = public_round_state_fn or _public_round_state
    ensure_opts = ensure_options_fn or (lambda s: _ensure_user_word_options(s, rng=rng))
    public_opts = options_public_fn or (
        lambda s, loc: _user_word_options_public(s, loc, rng=rng)
    )

    if session.get("phase") != "word_picking":
        return {
            "ok": False,
            "reason": "not_word_picking",
            "state": round_state_fn(session, locale),
        }

    word_id = str(data.get("word_id") or "").strip()
    option_ids = ensure_opts(session)
    if word_id not in option_ids:
        return {
            "ok": False,
            "reason": "invalid_word_choice",
            "user_draw_options": public_opts(session, locale),
            "state": round_state_fn(session, locale),
        }

    session["user_word_id"] = word_id
    cycle_state = _normalize_word_cycle_state(session.get("word_cycle"), rng=rng)
    _exclude_word_id_from_cycle(cycle_state, word_id, rng=rng)
    session["word_cycle"] = cycle_state
    session["phase"] = "user_drawing"
    if callable(sync_active_route_state_fn):
        sync_active_route_state_fn(session, locale)
    answer = _WORD_BY_ID[word_id]
    return {
        "ok": True,
        "phase": session["phase"],
        "user_draw_answer": _word_public(answer, locale),
        "draw_seconds": ROUND_DRAW_SECONDS,
        "state": round_state_fn(session, locale),
    }


def _store_user_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> None:
    """Cache the latest ``user_guessing -> word_picking`` transition payload."""
    session["user_guess_transition_result"] = result
    session[_USER_GUESS_TRANSITION_LOCALE_KEY] = _normalize_locale(locale)
    session[_USER_GUESS_TRANSITION_ROUND_KEY] = str(session.get("round_id") or "")


def _user_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    *,
    localized_line_fn: Callable[[str, str], str],
    public_round_state_fn: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    options_public_fn: Callable[[dict[str, Any], str], list[dict[str, str]]] | None = None,
) -> dict[str, Any] | None:
    """Recover or re-localize the ``user_guessing -> word_picking`` transition result."""
    round_state_fn = public_round_state_fn or _public_round_state
    public_opts = options_public_fn or _user_word_options_public

    cached = session.get("user_guess_transition_result")
    round_id = str(session.get("round_id") or "")
    cache_is_current = (
        isinstance(cached, dict)
        and bool(round_id)
        and str(session.get(_USER_GUESS_TRANSITION_ROUND_KEY) or "") == round_id
    )
    normalized_locale = _normalize_locale(locale)
    if (
        cache_is_current
        and session.get(_USER_GUESS_TRANSITION_LOCALE_KEY) == normalized_locale
    ):
        return cached

    answer_id = str(session.get("ai_word_id") or "")
    if answer_id not in _WORD_BY_ID:
        return None
    user_draw_options = public_opts(session, normalized_locale)
    if not user_draw_options:
        return None

    cached_result = cached if cache_is_current else None
    correct = (
        bool(cached_result.get("correct"))
        if isinstance(cached_result, dict) and "correct" in cached_result
        else bool(int(session.get("user_score") or 0))
    )
    result = (
        dict(cached_result)
        if isinstance(cached_result, dict)
        else {
            "ok": True,
            "handled": True,
            "kind": "guess" if correct else "user_guess_recovery",
            "correct": correct,
        }
    )
    result.update({
        "phase": "word_picking",
        "message": localized_line_fn(
            normalized_locale,
            "user_correct" if correct else "guess_timeout",
        ),
        "message_source": "fallback",
        "answer": _word_public(_WORD_BY_ID[answer_id], normalized_locale),
        "user_draw_options": user_draw_options,
        "draw_seconds": ROUND_DRAW_SECONDS,
        "state": round_state_fn(session, normalized_locale),
    })
    return result


def _store_ai_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
) -> None:
    """Cache the latest ``ai_guessing -> summary`` transition payload."""
    session["ai_guess_transition_result"] = result
    session[_AI_GUESS_TRANSITION_LOCALE_KEY] = _normalize_locale(locale)
    session[_AI_GUESS_TRANSITION_ROUND_KEY] = str(session.get("round_id") or "")


def _ai_guess_transition_result(
    session: dict[str, Any],
    locale: str,
    *,
    localized_line_fn: Callable[[str, str], str],
    summary_evaluation_fallback_fn: Callable[..., str],
    public_round_state_fn: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Recover or re-localize the ``ai_guessing -> summary`` transition result."""
    round_state_fn = public_round_state_fn or _public_round_state

    cached = session.get("ai_guess_transition_result")
    round_id = str(session.get("round_id") or "")
    cache_is_current = (
        isinstance(cached, dict)
        and bool(round_id)
        and str(session.get(_AI_GUESS_TRANSITION_ROUND_KEY) or "") == round_id
    )
    normalized_locale = _normalize_locale(locale)
    if (
        cache_is_current
        and session.get(_AI_GUESS_TRANSITION_LOCALE_KEY) == normalized_locale
    ):
        return cached

    cached_result = cached if cache_is_current else None
    correct = bool(session.get("last_ai_guess_correct"))
    result = (
        dict(cached_result)
        if isinstance(cached_result, dict)
        else {
            "ok": True,
            "kind": "ai_guess_recovery",
        }
    )
    result.update({
        "phase": "summary",
        "message": localized_line_fn(
            normalized_locale,
            "ai_correct" if correct else "ai_wrong",
        ),
        "message_source": "fallback",
        "evaluation": summary_evaluation_fallback_fn(
            normalized_locale,
            correct=correct,
        ),
        "evaluation_source": "fallback",
        "state": round_state_fn(session, normalized_locale),
    })

    answer_id = str(session.get("user_word_id") or "")
    if answer_id in _WORD_BY_ID:
        result["answer"] = _word_public(_WORD_BY_ID[answer_id], normalized_locale)
    else:
        result.pop("answer", None)

    if result.get("kind") == "ai_guess" or "guess" in result:
        guess_id = str(session.get("last_ai_guess_word_id") or "")
        if not guess_id and isinstance(result.get("guess"), dict):
            guess_id = str(result["guess"].get("id") or "")
        if guess_id in _WORD_BY_ID:
            result["guess"] = _word_public(_WORD_BY_ID[guess_id], normalized_locale)
        else:
            result.pop("guess", None)
    return result


normalize_drawing_guess_locale = _normalize_locale
matches_drawing_guess_word = _matches_word
extract_drawing_guess_word = _extract_user_guess_word
guard_drawing_guess_hidden_answer = _guard_hidden_answer_model_line
new_drawing_guess_word_cycle = _new_word_cycle_state
pick_drawing_guess_round_words = _pick_round_words
