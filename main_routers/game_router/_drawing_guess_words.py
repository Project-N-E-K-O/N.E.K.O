"""Drawing Guess word aliases, guess matching, word cycle pools, and session helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING
import re
import unicodedata
from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    import asyncio
    from typing import Any, Iterable
    from fastapi import Request
    from .drawing_guess import DrawingGuessWord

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


def _normalize_locale(value: Any) -> str:
    from . import drawing_guess as _dg
    raw = str(value or "").strip()
    lowered = raw.lower().replace("_", "-")
    if lowered in {"zh", "zh-cn", "zh-hans"}:
        return "zh-CN"
    if lowered in {"zh-tw", "zh-hant", "zh-hk"}:
        return "zh-TW"
    for locale in _dg.SUPPORTED_LOCALES:
        if lowered == locale.lower() or lowered.startswith(f"{locale.lower()}-"):
            return locale
    return "en"


def _session_key(lanlan_name: str, session_id: str) -> str:
    return f"{lanlan_name}:{session_id}"


def _resolve_round_locale(data: dict[str, Any], session: dict[str, Any] | None = None) -> str:
    from . import drawing_guess as _dg
    from .char_info import (
        _extract_request_language_full,
        _extract_request_render_language_full,
        _resolve_game_prompt_locale,
    )

    session = session or {}
    request_locale = _extract_request_language_full(data)
    render_locale = _extract_request_render_language_full(data)
    # Legacy follow-up requests may omit both fields. Preserve their round's
    # language; new SDK requests use the shared explicit-preference/UI policy.
    if not request_locale and not render_locale and session.get("locale") in _dg.SUPPORTED_LOCALES:
        return session["locale"]
    return _dg._normalize_locale(_resolve_game_prompt_locale(
        str(data.get("lanlan_name") or session.get("lanlan_name") or ""),
        data,
        absorb_request_language=False,
    ))


async def _session_cleanup_loop() -> None:
    from . import drawing_guess as _dg
    while True:
        await _dg.asyncio.sleep(_dg.SESSION_CLEANUP_INTERVAL_SECONDS)
        try:
            _dg._cleanup_sessions()
        except Exception as exc:
            _dg.logger.warning("drawing_guess session cleanup failed: %s", exc)


def _word_label(word: DrawingGuessWord, locale: str) -> str:
    return word.labels.get(locale) or word.labels["en"]


def _word_hint(word: DrawingGuessWord, locale: str) -> str:
    category_hint = {
        "en": {
            "food": "It is something you can eat.",
            "animal": "It is a living thing.",
            "nature": "You can find it in nature or the sky.",
            "object": "It is an everyday object.",
            "vehicle": "It helps people move around.",
            "place": "It is a place or a building.",
            "shape": "It is a simple shape or symbol.",
        },
        "zh-CN": {
            "food": "这是可以吃的东西。",
            "animal": "这是一个活物。",
            "nature": "它和自然或天空有关。",
            "object": "这是日常会见到的物品。",
            "vehicle": "它能帮助人移动。",
            "place": "它是一个地点或建筑。",
            "shape": "它是一个简单形状或符号。",
        },
        "zh-TW": {
            "food": "這是可以吃的東西。",
            "animal": "這是一種活物。",
            "nature": "它和自然或天空有關。",
            "object": "這是日常會見到的物品。",
            "vehicle": "它能幫助人移動。",
            "place": "它是一個地點或建築。",
            "shape": "它是一個簡單形狀或符號。",
        },
        "ja": {
            "food": "食べられるものです。",
            "animal": "生きものです。",
            "nature": "自然や空に関係があります。",
            "object": "日常で見かけるものです。",
            "vehicle": "人が移動する時に使います。",
            "place": "場所か建物です。",
            "shape": "シンプルな形か記号です。",
        },
        "ko": {
            "food": "먹을 수 있는 것입니다.",
            "animal": "살아 있는 것입니다.",
            "nature": "자연이나 하늘과 관련이 있습니다.",
            "object": "일상에서 볼 수 있는 물건입니다.",
            "vehicle": "사람이 이동할 때 쓰입니다.",
            "place": "장소나 건물입니다.",
            "shape": "간단한 모양이나 기호입니다.",
        },
        "ru": {
            "food": "Это можно есть.",
            "animal": "Это живое существо.",
            "nature": "Это связано с природой или небом.",
            "object": "Это повседневный предмет.",
            "vehicle": "Это помогает людям перемещаться.",
            "place": "Это место или здание.",
            "shape": "Это простая форма или символ.",
        },
        "pt": {
            "food": "É algo que dá para comer.",
            "animal": "É um ser vivo.",
            "nature": "Tem relação com a natureza ou o céu.",
            "object": "É um objeto do dia a dia.",
            "vehicle": "Ajuda as pessoas a se moverem.",
            "place": "É um lugar ou construção.",
            "shape": "É uma forma ou símbolo simples.",
        },
        "es": {
            "food": "Es algo que se puede comer.",
            "animal": "Es un ser vivo.",
            "nature": "Tiene relación con la naturaleza o el cielo.",
            "object": "Es un objeto cotidiano.",
            "vehicle": "Ayuda a la gente a moverse.",
            "place": "Es un lugar o edificio.",
            "shape": "Es una forma o símbolo simple.",
        },
    }
    return category_hint.get(locale, category_hint["en"]).get(word.category, category_hint.get(locale, category_hint["en"])["object"])


def _word_public(word: DrawingGuessWord, locale: str) -> dict[str, Any]:
    from . import drawing_guess as _dg
    return {
        "id": word.id,
        "label": _dg._word_label(word, locale),
        "hint": _dg._word_hint(word, locale),
        "category": word.category,
    }


def _word_aliases(word: DrawingGuessWord) -> set[str]:
    from . import drawing_guess as _dg
    aliases = {word.id, word.id.replace("_", " ")}
    for label in word.labels.values():
        aliases.add(label)
    aliases.update(_dg._WORD_EXTRA_ALIASES.get(word.id, ()))
    if word.id == "ice_cream":
        aliases.update({"icecream", "ice-cream", "冰激凌"})
    if word.id == "bicycle":
        aliases.update({"bike", "单车", "單車"})
    if word.id == "phone":
        aliases.update({"mobile", "smartphone", "电话", "電話"})
    return aliases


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


def _collapse_han_spaces(text: str) -> str:
    # ASR may insert whitespace between every Han character. Join only those
    # gaps, keeping punctuation and Latin/Cyrillic/Korean word separators intact.
    # Negation and compound-word boundaries must see the same joined text.
    from . import drawing_guess as _dg
    return _dg._HAN_INNER_SPACE_RE.sub("", text)


def _fold_guess_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "").strip()).casefold()
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )


def _normalize_guess_text(value: Any) -> str:
    from . import drawing_guess as _dg
    return _dg._TEXT_NORMALIZER_RE.sub("", _dg._fold_guess_text(value))


def _spaced_guess_text(value: Any) -> str:
    from . import drawing_guess as _dg
    return _dg._TEXT_NORMALIZER_RE.sub(" ", _dg._fold_guess_text(value)).strip()


def _cjk_boundary_ok(text: str, start: int, end: int) -> bool:
    from . import drawing_guess as _dg
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    before_ok = not before or not _dg._CJK_CHAR_RE.fullmatch(before) or before in _dg._CJK_ALIAS_PREFIX_CHARS
    after_ok = not after or not _dg._CJK_CHAR_RE.fullmatch(after) or after in _dg._CJK_ALIAS_SUFFIX_CHARS
    return before_ok and after_ok


def _alias_is_negated(text: str, start: int, end: int) -> bool:
    from . import drawing_guess as _dg
    prefix = text[:start]
    suffix = text[end:].lstrip()
    compact_suffix = re.sub(r"\s+", "", suffix)
    korean_affirmative_question = compact_suffix.rstrip("?？!！.") in (
        _dg._KOREAN_AFFIRMATIVE_QUESTION_SUFFIXES
    )
    return bool(
        _dg._CJK_ALIAS_NEGATION_RE.search(prefix)
        or _dg._SPACED_ALIAS_NEGATION_RE.search(prefix)
        or (
            not korean_affirmative_question
            and any(
                compact_suffix.startswith(re.sub(r"\s+", "", _dg._fold_guess_text(marker)))
                for marker in _dg._ALIAS_NEGATION_SUFFIXES
            )
        )
    )


def _contains_alias_with_guess_boundary(text: Any, alias: Any) -> bool:
    from . import drawing_guess as _dg
    normalized_text = _dg._normalize_guess_text(text)
    normalized_alias = _dg._normalize_guess_text(alias)
    if not normalized_text or not normalized_alias:
        return False
    if normalized_text == normalized_alias:
        return True

    folded_alias = _dg._collapse_han_spaces(_dg._fold_guess_text(alias))
    if _dg._CJK_CHAR_RE.search(folded_alias):
        folded_text = _dg._collapse_han_spaces(_dg._fold_guess_text(text))
        start = folded_text.find(folded_alias)
        while start >= 0:
            end = start + len(folded_alias)
            if _dg._cjk_boundary_ok(folded_text, start, end) and not _dg._alias_is_negated(folded_text, start, end):
                return True
            start = folded_text.find(folded_alias, start + 1)
        return False

    spaced_alias = _dg._spaced_guess_text(alias)
    if not spaced_alias:
        return False
    spaced_text = _dg._spaced_guess_text(text)
    # Include Cyrillic in word characters: Russian, like Latin scripts, separates words with spaces; кот must not match inside скот.
    # Kana/Hangul are agglutinative (particles attach directly to stems); blanket boundaries block valid guesses,
    # so leave particle allowlists for a separate follow-up.
    alias_pattern = re.compile(
        rf"(?<![a-z0-9Ѐ-ӿ]){re.escape(spaced_alias)}(?![a-z0-9Ѐ-ӿ])"
    )
    return any(
        not _dg._alias_is_negated(spaced_text, match.start(), match.end())
        for match in alias_pattern.finditer(spaced_text)
    )


def _matches_word(text: Any, word: DrawingGuessWord) -> bool:
    from . import drawing_guess as _dg
    for alias in _dg._word_aliases(word):
        if _dg._contains_alias_with_guess_boundary(text, alias):
            return True
    return False


def _matches_exact_word_alias(text: Any, word: DrawingGuessWord) -> bool:
    from . import drawing_guess as _dg
    normalized_text = _dg._normalize_guess_text(text)
    if not normalized_text:
        return False
    return any(_dg._normalize_guess_text(alias) == normalized_text for alias in _dg._word_aliases(word))


def _mentions_word_alias(text: Any, word: DrawingGuessWord) -> bool:
    from . import drawing_guess as _dg
    for alias in _dg._word_aliases(word):
        if _dg._contains_alias_with_guess_boundary(text, alias):
            return True
    return False


def _contains_alias_with_output_boundary(text: Any, alias: Any) -> bool:
    """Match an answer alias in model output without guess-intent semantics.

    Guess matching deliberately ignores negated candidates (``not a cat`` is
    not a cat guess).  Output filtering has the opposite security property:
    even a negated answer names the hidden answer and therefore leaks it.
    Keep Latin/Cyrillic token boundaries so short aliases such as ``car`` and
    ``sol`` do not match inside unrelated words.  CJK aliases retain the
    existing single-Han-character boundary protection (a one-character alias
    must not match inside a longer Han word); multi-character Han, kana, and
    Hangul names are matched conservatively because those scripts commonly
    attach particles without whitespace.
    """
    from . import drawing_guess as _dg
    folded_text = _dg._collapse_han_spaces(_dg._fold_guess_text(text))
    folded_alias = _dg._collapse_han_spaces(_dg._fold_guess_text(alias))
    if not folded_text or not folded_alias:
        return False
    if folded_text == folded_alias:
        return True

    if _dg._CJK_CHAR_RE.search(folded_alias):
        han_count = len(_dg._CJK_CHAR_RE.findall(folded_alias))
        start = folded_text.find(folded_alias)
        while start >= 0:
            end = start + len(folded_alias)
            if han_count > 1 or _dg._cjk_boundary_ok(folded_text, start, end):
                return True
            start = folded_text.find(folded_alias, start + 1)
        return False

    spaced_alias = _dg._spaced_guess_text(alias)
    if not spaced_alias:
        return False
    spaced_text = _dg._spaced_guess_text(text)
    alias_pattern = re.compile(
        rf"(?<![a-z0-9Ѐ-ӿ]){re.escape(spaced_alias)}(?![a-z0-9Ѐ-ӿ])"
    )
    return alias_pattern.search(spaced_text) is not None


def _model_output_mentions_word(text: Any, word: DrawingGuessWord) -> bool:
    from . import drawing_guess as _dg
    return any(
        _dg._contains_alias_with_output_boundary(text, alias)
        for alias in _dg._word_aliases(word)
    )


def _hidden_answer_for_model_output(session: dict[str, Any]) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg
    phase = str(session.get("phase") or "")
    if phase in {"ai_drawing", "user_guessing"}:
        return _dg._WORD_BY_ID.get(str(session.get("ai_word_id") or ""))
    if phase in {"user_drawing", "ai_guessing", "ai_guess_feedback"}:
        return _dg._WORD_BY_ID.get(str(session.get("user_word_id") or ""))
    return None


def _guard_hidden_answer_model_line(
    line: Any,
    *,
    session: dict[str, Any],
    allow_answer_reveal: bool = False,
    answer: DrawingGuessWord | None = None,
) -> tuple[str, bool]:
    """Return ``("", True)`` when a non-public model line leaks an answer."""
    from . import drawing_guess as _dg
    safe_line = str(line or "").strip()
    hidden_answer = answer or _dg._hidden_answer_for_model_output(session)
    if (
        not safe_line
        or allow_answer_reveal
        or hidden_answer is None
        or not _dg._model_output_mentions_word(safe_line, hidden_answer)
    ):
        return safe_line, False
    return "", True


def _has_user_guess_intent(text: str) -> bool:
    from . import drawing_guess as _dg
    return bool(_dg._USER_GUESS_INTENT_RE.search(_dg._collapse_han_spaces(str(text or ""))))


def _has_unscored_user_guess_success(line: str, session: dict[str, Any]) -> bool:
    # The authoritative correct-guess path changes phase before generating its
    # reply. While user_guessing remains active, neither chat nor hints may
    # announce success; rejecting a line never changes score or game phase.
    from . import drawing_guess as _dg
    return session.get("phase") == "user_guessing" and bool(
        _dg._USER_GUESS_SUCCESS_LINE_RE.search(
            _dg._collapse_han_spaces(unicodedata.normalize("NFKC", line))
        )
    )


def _looks_like_compact_word_guess(text: str) -> bool:
    from . import drawing_guess as _dg
    value = str(text or "").strip()
    normalized = _dg._normalize_guess_text(value)
    if not normalized or len(normalized) > 24:
        return False
    return any(marker in value for marker in ("是", "吧", "吗", "嗎", "?", "？"))


def _extract_user_guess_word(text: str) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg
    for word in _dg.WORDS:
        if _dg._matches_exact_word_alias(text, word):
            return word
    if not _dg._has_user_guess_intent(text) and not _dg._looks_like_compact_word_guess(text):
        return None
    for word in _dg.WORDS:
        if _dg._mentions_word_alias(text, word):
            return word
    return None


def _extract_explicit_classifier_guess(user_text: str, guess_text: Any) -> DrawingGuessWord | None:
    from . import drawing_guess as _dg
    candidate = _dg._extract_user_guess_word(str(guess_text or ""))
    if candidate is None:
        return None
    return candidate if _dg._mentions_word_alias(user_text, candidate) else None


def _is_hint_request_legacy(text: str) -> bool:
    lowered = text.lower()
    return any(token in lowered for token in ("提示", "hint", "ヒント", "힌트", "подсказ", "pista", "dica"))


def _is_hint_request(text: str) -> bool:
    lowered = text.lower()
    return any(token in lowered for token in (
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
    ))


def _is_direct_answer_request(text: str) -> bool:
    from . import drawing_guess as _dg
    lowered = _dg._fold_guess_text(text)
    if not lowered:
        return False
    return any(_dg._fold_guess_text(token) in lowered for token in (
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
    ))


def _is_ai_retry_hint(text: str) -> bool:
    from . import drawing_guess as _dg
    value = str(text or "").strip()
    if not value:
        return False
    return _dg._is_hint_request(value) or bool(_dg._AI_RETRY_HINT_RE.search(value))


def _cleanup_sessions(now: float | None = None) -> None:
    from . import drawing_guess as _dg
    now = _dg.time.time() if now is None else now
    expired = [
        key for key, value in _dg._drawing_guess_sessions.items()
        if now - float(value.get("last_activity") or 0) > _dg.SESSION_TTL_SECONDS
    ]
    for key in expired:
        _dg._drawing_guess_sessions.pop(key, None)


def _touch(session: dict[str, Any]) -> None:
    from . import drawing_guess as _dg
    session["last_activity"] = _dg.time.time()


def _get_session_lock(session: dict[str, Any]) -> asyncio.Lock:
    from . import drawing_guess as _dg
    lock = session.get(_dg._SESSION_LOCK_KEY)
    if not isinstance(lock, _dg.asyncio.Lock):
        lock = _dg.asyncio.Lock()
        session[_dg._SESSION_LOCK_KEY] = lock
    return lock


async def _acquire_session_lock(session: dict[str, Any], locale: str) -> tuple[asyncio.Lock | None, dict[str, Any] | None]:
    from . import drawing_guess as _dg
    lock = _dg._get_session_lock(session)
    if lock.locked():
        return None, {
            "ok": False,
            "reason": "session_busy",
            "state": _dg._public_round_state(session, locale),
        }
    await lock.acquire()
    return lock, None


def _unique_valid_word_ids(value: Any) -> list[str]:
    from . import drawing_guess as _dg
    seen: set[str] = set()
    result: list[str] = []
    for raw in value or []:
        word_id = str(raw or "")
        if word_id in _dg._WORD_BY_ID and word_id not in seen:
            seen.add(word_id)
            result.append(word_id)
    return result


def _shuffled_word_ids(word_ids: Iterable[str]) -> list[str]:
    from . import drawing_guess as _dg
    result = _dg._unique_valid_word_ids(word_ids)
    _dg.random.shuffle(result)
    return result


def _new_word_cycle_state() -> dict[str, Any]:
    from . import drawing_guess as _dg
    shuffled_word_ids = _dg._shuffled_word_ids(_dg._WORD_IDS)
    pool1 = shuffled_word_ids[:_dg.WORD_DEDUP_POOL_SIZE]
    pool2 = shuffled_word_ids[_dg.WORD_DEDUP_POOL_SIZE:]
    return {
        "pool1": pool1,
        "pool2": pool2,
        "active_pool": "pool1",
        "remaining_ids": list(pool1),
    }


def _activate_word_cycle_pool(state: dict[str, Any], pool_name: str) -> None:
    from . import drawing_guess as _dg
    normalized_pool = "pool1" if pool_name == "pool1" else "pool2"
    state["active_pool"] = normalized_pool
    state["remaining_ids"] = _dg._shuffled_word_ids(state.get(normalized_pool) or [])


def _reset_word_cycle_state(state: dict[str, Any]) -> None:
    from . import drawing_guess as _dg
    state.clear()
    state.update(_dg._new_word_cycle_state())


def _normalize_word_cycle_state(value: Any) -> dict[str, Any]:
    from . import drawing_guess as _dg
    if not isinstance(value, dict):
        return _dg._new_word_cycle_state()
    state: dict[str, Any] = {
        "pool1": _dg._unique_valid_word_ids(value.get("pool1")),
        "pool2": _dg._unique_valid_word_ids(value.get("pool2")),
        "active_pool": None,
        "remaining_ids": [],
    }
    if (
        not state["pool1"]
        or not state["pool2"]
        or set(state["pool1"]) & set(state["pool2"])
        or set(state["pool1"]) | set(state["pool2"]) != set(_dg._WORD_IDS)
    ):
        return _dg._new_word_cycle_state()
    active_pool = value.get("active_pool")
    if active_pool in {"pool1", "pool2"}:
        state["active_pool"] = active_pool
        active_set = set(state[active_pool])
        state["remaining_ids"] = [
            word_id
            for word_id in _dg._unique_valid_word_ids(value.get("remaining_ids"))
            if word_id in active_set
        ]
    else:
        _dg._activate_word_cycle_pool(state, "pool1")
    return state


def _rollover_word_cycle_pool_if_needed(state: dict[str, Any]) -> None:
    from . import drawing_guess as _dg
    active_pool = state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _dg._reset_word_cycle_state(state)
        return
    other_pool = "pool1" if active_pool == "pool2" else "pool2"
    active_ids = _dg._unique_valid_word_ids(state.get(active_pool))
    other_ids = _dg._unique_valid_word_ids(state.get(other_pool))
    remaining = [
        word_id
        for word_id in _dg._unique_valid_word_ids(state.get("remaining_ids"))
        if word_id in set(active_ids)
    ]
    if not active_ids or not other_ids:
        _dg._reset_word_cycle_state(state)
        return
    if len(remaining) > _dg.WORD_DEDUP_ROLLOVER_REMAINING:
        state["remaining_ids"] = remaining
        return

    remaining_set = set(remaining)
    consumed_ids = [word_id for word_id in active_ids if word_id not in remaining_set]
    state[active_pool] = consumed_ids
    state[other_pool] = _dg._shuffled_word_ids([*other_ids, *remaining])
    _dg._activate_word_cycle_pool(state, other_pool)


def _peek_word_ids_from_cycle(
    state: dict[str, Any],
    count: int,
    *,
    excluded_ids: Iterable[str] = (),
) -> list[str]:
    from . import drawing_guess as _dg
    target_count = max(0, int(count or 0))
    if target_count <= 0:
        return []
    _dg._rollover_word_cycle_pool_if_needed(state)
    active_pool = state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _dg._reset_word_cycle_state(state)
        active_pool = state["active_pool"]
    excluded = {str(word_id) for word_id in excluded_ids}
    available = [
        word_id
        for word_id in _dg._unique_valid_word_ids(state.get("remaining_ids"))
        if word_id not in excluded
    ]
    if len(available) >= target_count:
        return _dg.random.sample(available, target_count)

    fallback = [
        word_id
        for word_id in _dg._WORD_IDS
        if word_id not in excluded and word_id not in set(available)
    ]
    _dg.random.shuffle(fallback)
    return [*available, *fallback[: target_count - len(available)]]


def _exclude_word_id_from_cycle(state: dict[str, Any], word_id: str) -> None:
    from . import drawing_guess as _dg
    normalized_word_id = str(word_id or "")
    if normalized_word_id not in _dg._WORD_BY_ID:
        return
    active_pool = state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _dg._reset_word_cycle_state(state)
        active_pool = state["active_pool"]
    remaining = _dg._unique_valid_word_ids(state.get("remaining_ids"))
    if normalized_word_id in remaining:
        state["remaining_ids"] = [item for item in remaining if item != normalized_word_id]
        _dg._rollover_word_cycle_pool_if_needed(state)


def _draw_word_ids_from_cycle(state: dict[str, Any], count: int) -> list[str]:
    from . import drawing_guess as _dg
    selected: list[str] = []
    target_count = max(0, int(count or 0))
    while len(selected) < target_count:
        active_pool = state.get("active_pool")
        if active_pool in {"pool1", "pool2"}:
            if not state.get("pool1") or not state.get("pool2"):
                _dg._reset_word_cycle_state(state)
                continue
            remaining = _dg._unique_valid_word_ids(state.get("remaining_ids"))
            if not remaining:
                _dg._rollover_word_cycle_pool_if_needed(state)
                continue
            word_id = remaining.pop(0)
            state["remaining_ids"] = remaining
            selected.append(word_id)
            _dg._rollover_word_cycle_pool_if_needed(state)
            continue

        _dg._reset_word_cycle_state(state)
    return selected


def _draw_words_from_cycle(state: dict[str, Any], count: int) -> list[DrawingGuessWord]:
    from . import drawing_guess as _dg
    return [_dg._WORD_BY_ID[word_id] for word_id in _dg._draw_word_ids_from_cycle(state, count)]


def _pick_user_word_options(
    cycle_state: dict[str, Any],
    *,
    excluded_ids: Iterable[str] = (),
) -> list[DrawingGuessWord]:
    from . import drawing_guess as _dg
    return [
        _dg._WORD_BY_ID[word_id]
        for word_id in _dg._peek_word_ids_from_cycle(
            cycle_state,
            _dg.USER_DRAW_OPTION_COUNT,
            excluded_ids=excluded_ids,
        )
    ]


def _pick_round_words(cycle_state: dict[str, Any]) -> tuple[DrawingGuessWord, list[DrawingGuessWord]]:
    from . import drawing_guess as _dg
    ai_word = _dg._draw_words_from_cycle(cycle_state, 1)[0]
    return ai_word, _dg._pick_user_word_options(cycle_state, excluded_ids={ai_word.id})


def _validate_drawing_guess_mutation(
    request: Request,
    data: dict[str, Any],
) -> JSONResponse | None:
    """Reject unauthenticated/cross-site requests and non-JSON Content-Type."""
    from ..system_router._shared import _validate_local_mutation_request

    raw_ct = request.headers.get("content-type", "")
    if raw_ct and raw_ct.split(";", 1)[0].strip().lower() != "application/json":
        return JSONResponse(
            {"ok": False, "reason": "unsupported_media_type"},
            status_code=415,
        )
    return _validate_local_mutation_request(
        request,
        payload=data,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )


async def _payload(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _require_session(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    from . import drawing_guess as _dg
    lanlan_name = str(data.get("lanlan_name") or "").strip()
    session_id = str(data.get("session_id") or "").strip()
    if not lanlan_name:
        return None, "missing_lanlan_name"
    if not session_id:
        return None, "missing_session_id"
    session = _dg._drawing_guess_sessions.get(_dg._session_key(lanlan_name, session_id))
    if session is None:
        return None, "session_not_found"
    identity_error = _dg._drawing_guess_session_identity_error(data, session)
    if identity_error:
        return None, identity_error
    client_round_token = data.get("client_round_token")
    session_round_token = session.get("client_round_token")
    if session_round_token is not None:
        if client_round_token is None or str(client_round_token) != str(session_round_token):
            return None, "stale_round_flow"
    _dg._touch(session)
    return session, None


def _drawing_guess_route_identity_error(
    data: dict[str, Any],
    session: dict[str, Any] | None = None,
) -> str | None:
    """Validate a direct round request against its session and active route.

    Legacy sessions have no SDK generation and continue to work without an
    active lifecycle route, matching the pre-SDK standalone-page behaviour.
    Once either the round session or active route owns an SDK generation, the
    caller must present that exact generation and the route must still exist.
    """
    from . import drawing_guess as _dg
    lanlan_name = str(data.get("lanlan_name") or "").strip()
    session_id = str(data.get("session_id") or "").strip()
    requested_generation = str(data.get("sdk_route_instance_id") or "").strip()

    bound_generation = ""
    if isinstance(session, dict):
        bound_generation = str(session.get("_sdk_route_instance_id") or "").strip()
        mismatch = _dg.game_route_identity_mismatch_reason(
            expected_session_id=session.get("session_id"),
            expected_sdk_route_instance_id=bound_generation,
            actual_session_id=session_id,
            actual_sdk_route_instance_id=requested_generation,
        )
        if mismatch:
            return mismatch

    route_state = (
        _dg._get_active_game_route_state(lanlan_name, "drawing_guess")
        if lanlan_name
        else None
    )
    if isinstance(route_state, dict):
        return _dg.game_route_identity_mismatch_reason(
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
) -> str | None:
    """Revalidate a captured session, including replacement while awaiting a lock."""
    from . import drawing_guess as _dg
    identity_error = _dg._drawing_guess_route_identity_error(data, session)
    if identity_error:
        return identity_error
    lanlan_name = str(session.get("lanlan_name") or data.get("lanlan_name") or "").strip()
    session_id = str(session.get("session_id") or data.get("session_id") or "").strip()
    if _dg._drawing_guess_sessions.get(_dg._session_key(lanlan_name, session_id)) is not session:
        if str(session.get("_sdk_route_instance_id") or data.get("sdk_route_instance_id") or "").strip():
            return "route_instance_id_mismatch"
        return "stale_round_flow"
    return None


def _sdk_bound_drawing_guess_session_is_current(session: dict[str, Any]) -> bool:
    """Return whether an SDK-bound round session still owns the active route."""
    from . import drawing_guess as _dg
    generation = str(session.get("_sdk_route_instance_id") or "").strip()
    if not generation:
        return True
    identity_data = {
        "lanlan_name": session.get("lanlan_name"),
        "session_id": session.get("session_id"),
        "sdk_route_instance_id": generation,
    }
    return _dg._drawing_guess_session_identity_error(identity_data, session) is None


def _score_payload(session: dict[str, Any]) -> dict[str, int]:
    return {
        "user": int(session.get("user_score") or 0),
        "neko": int(session.get("ai_score") or 0),
    }


def _public_word_cycle_state(session: dict[str, Any]) -> dict[str, Any]:
    from . import drawing_guess as _dg
    cycle_state = _dg._normalize_word_cycle_state(session.get("word_cycle"))
    session["word_cycle"] = cycle_state
    active_pool = cycle_state.get("active_pool")
    if active_pool not in {"pool1", "pool2"}:
        _dg._activate_word_cycle_pool(cycle_state, "pool1")
        active_pool = cycle_state["active_pool"]

    active_remaining = _dg._unique_valid_word_ids(cycle_state.get("remaining_ids"))
    pools: dict[str, dict[str, Any]] = {}
    for pool_name in ("pool1", "pool2"):
        pool_ids = _dg._unique_valid_word_ids(cycle_state.get(pool_name))
        if pool_name == active_pool:
            remaining_count = len([word_id for word_id in active_remaining if word_id in set(pool_ids)])
        else:
            remaining_count = len(pool_ids)
        pools[pool_name] = {
            "remaining_count": remaining_count,
            "locked": pool_name != active_pool,
        }

    return {
        "active_pool": active_pool,
        "pools": pools,
        "request_locked": _dg._get_session_lock(session).locked(),
        "rollover_remaining": _dg.WORD_DEDUP_ROLLOVER_REMAINING,
    }


def _public_round_state(session: dict[str, Any], locale: str) -> dict[str, Any]:
    from . import drawing_guess as _dg
    drawing_review = session.get(_dg._AI_DRAWING_REVIEW_KEY)
    public_drawing_review = None
    if isinstance(drawing_review, dict) and drawing_review.get("round_id") == session.get("round_id"):
        public_drawing_review = {
            "pending": bool(drawing_review.get("pending")),
            "status": str(drawing_review.get("status") or "pending"),
        }
    return {
        "round_id": session.get("round_id"),
        "client_round_token": session.get("client_round_token"),
        "phase": session.get("phase"),
        "scores": _dg._score_payload(session),
        "timers": {
            "guess_seconds": _dg.ROUND_GUESS_SECONDS,
            "draw_seconds": _dg.ROUND_DRAW_SECONDS,
            "ai_guess_seconds": _dg.ROUND_AI_GUESS_SECONDS,
            "max_ai_guess_attempts": _dg.MAX_AI_GUESS_ATTEMPTS,
        },
        "ai_guess_attempts": int(session.get("ai_guess_attempts") or 0),
        "ai_drawing_review": public_drawing_review,
        "word_cycle": _dg._public_word_cycle_state(session),
        "user_draw_answer": (
            _dg._word_public(_dg._WORD_BY_ID[str(session["user_word_id"])], locale)
            if session.get("user_word_id") and session.get("phase") in {"user_drawing", "ai_guessing", "ai_guess_feedback", "summary"}
            else None
        ),
    }


def _sync_active_route_state(session: dict[str, Any], locale: str) -> None:
    from . import drawing_guess as _dg
    lanlan_name = str(session.get("lanlan_name") or "")
    session_id = str(session.get("session_id") or "")
    if _dg._drawing_guess_sessions.get(_dg._session_key(lanlan_name, session_id)) is not session:
        return
    state = _dg._get_active_game_route_state(lanlan_name, "drawing_guess") if lanlan_name else None
    if not isinstance(state, dict):
        return
    if _dg.game_route_identity_mismatch_reason(
        expected_session_id=state.get("session_id"),
        expected_sdk_route_instance_id=state.get("_sdk_route_instance_id"),
        actual_session_id=session_id,
        actual_sdk_route_instance_id=session.get("_sdk_route_instance_id"),
    ):
        return
    state["last_state"] = _dg._public_round_state(session, locale)
    state["client_round_token"] = session.get("client_round_token")
    state["i18n_language"] = locale
    state["last_activity"] = _dg.time.time()


def _ensure_user_word_options(session: dict[str, Any]) -> list[str]:
    from . import drawing_guess as _dg
    option_ids = [
        str(word_id)
        for word_id in (session.get("user_word_options") or [])
        if str(word_id) in _dg._WORD_BY_ID and str(word_id) != str(session.get("ai_word_id") or "")
    ]
    if len(option_ids) >= _dg.USER_DRAW_OPTION_COUNT:
        return option_ids[:_dg.USER_DRAW_OPTION_COUNT]

    cycle_state = _dg._normalize_word_cycle_state(session.get("word_cycle"))
    session["word_cycle"] = cycle_state
    options = _dg._pick_user_word_options(cycle_state, excluded_ids={str(session.get("ai_word_id") or "")})
    option_ids = [word.id for word in options]
    session["user_word_options"] = option_ids
    return option_ids


def _user_word_options_public(session: dict[str, Any], locale: str) -> list[dict[str, str]]:
    from . import drawing_guess as _dg
    return [_dg._word_public(_dg._WORD_BY_ID[word_id], locale) for word_id in _dg._ensure_user_word_options(session)]
