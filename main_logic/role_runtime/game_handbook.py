"""Public tutorial facts for explicit questions, preloaded off the chat path."""

from __future__ import annotations

import asyncio

from utils.locale_text import get_locale_text

from . import game_hint

# Complete questions only. Scope ambiguous ones (e.g. "how do I charge?")
# to the game that owns the input. Do not search quotes or other clauses.
_SOCCER = {
    "charge": (
        "怎么射门", "足球怎么射门", "怎么踢球", "怎么蓄力", "射门按哪个键", "怎么射门啊",
        "怎麼射門", "足球怎麼射門", "怎麼踢球", "怎麼蓄力", "足球遊戲裡要怎麼射門",
        "how do i shoot", "how do i shoot in soccer", "how do i kick the ball", "how do i charge",
        "どうやってシュートするの", "サッカーでシュートするにはどうすればいい",
        "슛은 어떻게 해요", "축구에서 슛은 어떻게 해요",
        "как ударить по мячу", "как в футболе пробить по воротам",
        "como chutar", "como faço para chutar a gol no futebol",
        "cómo disparo", "cómo disparo a portería en el fútbol",
    ),
    "reset": (
        "怎么复位", "足球怎么复位", "怎么把球复位", "复位按哪个键", "怎麼復位", "足球怎麼復位",
        "足球遊戲裡要怎麼讓球和雙方球員回到原位", "how do i reset the ball", "how do i reset",
        "how do i reset the ball and both players in soccer", "どうやってリセットするの",
        "サッカーでボールと両選手の位置をリセットするにはどうすればいい",
        "어떻게 초기화해요", "축구에서 공과 두 선수의 위치를 어떻게 초기화해요",
        "как вернуть мяч", "как в футболе вернуть мяч и обоих игроков на исходные позиции",
        "como reiniciar a posição", "como faço para voltar a bola e os dois jogadores às posições iniciais no futebol",
        "cómo reinicio la posición", "cómo devuelvo el balón y a los dos jugadores a sus posiciones iniciales en el fútbol",
    ),
}

_BADMINTON = {
    "charge": (
        "怎么挥拍", "羽毛球怎么挥拍", "怎么击球", "怎么蓄力", "挥拍按哪个键", "怎么挥拍啊",
        "怎麼揮拍", "羽毛球怎麼揮拍", "羽毛球遊戲裡要怎麼揮拍", "怎麼擊球", "怎麼蓄力",
        "how do i swing", "how do i swing my racket", "how do i swing my racket in badminton", "how do i charge",
        "どうやって打つの", "バドミントンでラケットを振るにはどうすればいい",
        "라켓은 어떻게 휘둘러요", "배드민턴에서 라켓은 어떻게 휘둘러요",
        "как ударить ракеткой", "как в бадминтоне сделать взмах ракеткой",
        "como rebater a peteca", "como faço para rebater a peteca no badminton",
        "cómo golpeo el volante", "cómo golpeo el volante con la raqueta en el bádminton",
    ),
    "aim": (
        "怎么瞄准", "怎么调整挥拍角度", "羽毛球怎么瞄准", "怎麼瞄準", "怎麼調整揮拍角度",
        "羽毛球遊戲裡要怎麼調整揮拍角度", "how do i aim", "how do i aim in badminton",
        "どうやって狙うの", "バドミントンでラケットの角度を調整するにはどうすればいい",
        "라켓 각도는 어떻게 조절해요", "배드민턴에서 라켓 각도는 어떻게 조절해요",
        "как прицелиться", "как в бадминтоне изменить угол ракетки",
        "como mirar", "como faço para mirar no badminton", "cómo apunto", "cómo apunto en el bádminton",
    ),
    "jump": (
        "怎么起跳", "怎么跳", "起跳按哪个键", "羽毛球怎么起跳", "怎麼起跳", "怎麼跳",
        "羽毛球遊戲裡要按哪個鍵才能起跳", "how do i jump", "how do i jump in badminton",
        "どうやってジャンプするの", "バドミントンでジャンプするにはどのキーを押せばいい",
        "어떻게 점프해요", "배드민턴에서 점프하려면 어떤 키를 눌러야 해요",
        "как прыгнуть", "как в бадминтоне прыгнуть", "como pular", "como faço para pular no badminton",
        "cómo salto", "cómo salto en el bádminton",
    ),
    "duel11": (
        "对拉怎么赢", "对拉几分赢", "几分算赢", "得几分能赢", "几分赢", "对拉模式几分赢",
        "對拉怎麼贏", "幾分算贏", "羽毛球的對拉模式要先拿幾分才會贏",
        "how many points to win", "how do i win in badminton duel mode",
        "何点先取で勝ち", "バドミントンのデュエルでは何点先取で勝ち",
        "몇 점을 먼저 따야 이겨요", "배드민턴 랠리 모드에서는 몇 점을 먼저 따야 이겨요",
        "сколько очков нужно для победы", "сколько очков нужно набрать, чтобы выиграть дуэль в бадминтоне",
        "quantos pontos para vencer", "quantos pontos preciso fazer para vencer no modo duelo do badminton",
        "cuántos puntos necesito para ganar", "cuántos puntos necesito para ganar en el modo duelo de bádminton",
    ),
}

# The shipped court shows this public rule before the start button. It
# establishes a focus without claiming a miss or interpreting a snapshot.
COURT_FOCUS = "airBasketball.ruleAim"

_AIR_BASKETBALL = {
    "ruleAim": (
        "给个投篮提示", "投篮轻提示", "給個投籃提示", "投籃輕提示", "a shooting hint", "give me a shooting hint",
        "シュートのヒント", "슛 힌트 주세요", "подскажи как бросать", "uma dica de arremesso", "una pista para lanzar",
    ),
    "gestureHint": (
        "怎么投篮", "篮球怎么投篮", "怎么投篮啊", "怎麼投籃", "籃球怎麼投籃", "how do i shoot", "how do i shoot in basketball",
        "どうやってシュートするの", "슛은 어떻게 해요", "как бросить мяч", "como arremessar", "cómo lanzo el balón",
    ),
    "shotFocusLow": (
        "投篮体力不够怎么办", "投籃體力不夠怎麼辦", "what if i lack stamina to shoot",
        "シュートする体力が足りないときは", "슛할 체력이 부족하면 어떻게 해요",
        "что делать если не хватает сил для броска", "como arremessar sem energia", "cómo lanzo sin energía",
    ),
}

_PAGES = {
    game: {game_hint.normalize(question): topic for topic, questions in topics.items() for question in questions}
    for game, topics in (("soccer", _SOCCER), ("badminton", _BADMINTON), ("air-basketball", _AIR_BASKETBALL))
}


# Whole requests for the first playable action. A quoted question or a
# request for an old note is never a request for the public steps.
_GUIDE = {
    "给我攻略", "给个攻略", "给我个攻略", "这个游戏怎么玩", "怎么操作",
    "給我攻略", "給個攻略", "給我個攻略", "這個遊戲怎麼玩", "怎麼操作",
    "how do i play", "how do i play this game", "show me the controls",
    "遊び方を教えて", "조작법 알려줘", "как играть", "como jogar", "cómo se juega",
}


def _source(game: str, topic: str) -> str:
    if game == "air-basketball":
        return f"airBasketball.{topic}"
    return f"{game}.startTutorial.{topic}"


# Use only an independently bounded shooting clause. Changed translations
# fall back to the standalone first-shot tip, with its own source label.
_SHOT_END = {  # noqa: I18N_NOT_IN_CONFIG  # Parser anchors only. Copy comes from the locale bundle.
    "zh-CN": "投篮；", "zh-TW": "投籃；", "ja": "投げよう。", "ko": "던지세요.",
    "en": "middle;", "es": "central;", "pt": "central;", "ru": "центре;",
}


def _shot_clause(language: str, text: str) -> str:
    end = _SHOT_END.get(language)
    if not end:
        return ""
    first, separator, rest = text.partition(end[-1])
    if not separator or not rest.strip() or not first.endswith(end[:-1]):
        return ""
    if any(mark in first for mark in "。.;；!?！？\n"):
        return ""
    return first.strip()



# Shared static text only. Never keep a player, page or role in these tables.
_READY: dict[str, dict[str, str]] = {}
_PENDING: dict[str, asyncio.Future] = {}


def _load(language: str) -> dict[str, str]:
    pages = {}
    for game, questions in _PAGES.items():
        for topic in set(questions.values()):
            key = _source(game, topic)
            text = get_locale_text(language, key, "")
            if key == "airBasketball.gestureHint":
                text = _shot_clause(language, text)
                if not text:
                    key = "airBasketball.shotFirstHint"
                    text = get_locale_text(language, key, "")
            if text and len(text) <= 160 and "{{" not in text:
                pages[key] = text
    return pages


def prime(language: str) -> None:
    """Warm the public handbook in one worker, without stalling a chat turn."""
    if language not in _SHOT_END or language in _READY or language in _PENDING:
        return
    try:
        future = asyncio.get_running_loop().run_in_executor(None, _load, language)
    except RuntimeError:
        return
    _PENDING[language] = future

    def publish(done):
        if _PENDING.get(language) is not done:
            return
        _PENDING.pop(language)
        if not done.cancelled() and done.exception() is None and done.result():
            _READY[language] = done.result()

    future.add_done_callback(publish)


def page(game: str, mode: str | None, language: str, line: str) -> dict | None:
    if game not in _PAGES or not 0 < len(line) <= 96:
        return None
    phrase = game_hint.normalize(line)
    if game_hint.light(phrase):
        topic = "light"
    elif phrase in _GUIDE:
        topic = "gestureHint" if game == "air-basketball" else "charge"
    else:
        topic = _PAGES[game].get(phrase)
    return resolve(game, mode, language, topic)


def topics(game, mode):
    return {t for t in _PAGES.get(game, {}).values() if t != "duel11" or mode == "duel"}


def resolve(game, mode, language, topic):
    """Resolve a topic solely against this game’s locally shipped pages."""
    if topic == "light" and game in _PAGES:
        if game != "air-basketball":
            return game_hint.charge_topic(_source(game, "charge"))
        topic = "ruleAim"
    if topic not in topics(game, mode):
        return None
    pages = _READY.get(language)
    if pages is None:
        prime(language)
        return None
    key = _source(game, topic)
    if key == "airBasketball.gestureHint" and key not in pages:
        key = "airBasketball.shotFirstHint"
    if key not in pages:
        return None
    fact = {"source": key, "text": pages[key]}
    if key == COURT_FOCUS:
        fact["topic_only"] = (
            "Give one playful nudge about these two visible factors. "
            "No controls, steps, or claims about how the player performed."
        )
    return fact
