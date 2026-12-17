"""Distinguish a live score question from a reference to a completed round."""

import re

_QUESTIONS = frozenset({
    "刚才那局发生了什么", "刚才那局比分是多少", "刚才那局我们打得怎么样",
    "剛才那局發生了什麼", "剛才那局比分是多少", "剛才那局我們打得怎麼樣",
    "what happened in the last round", "what was the score in the last round",
    "さっきの試合はどうだった", "さっきの試合のスコアは",
    "방금 판은 어땠어", "방금 판 점수는 몇 점이었어",
    "что произошло в прошлом раунде", "какой был счёт в прошлом раунде",
    "¿qué pasó en la última ronda", "¿cuál fue el marcador de la última ronda",
    "o que aconteceu na última rodada", "qual foi o placar da última rodada",
})


# Ordinary chat cannot stand in for a live scoreboard. Match only a
# whole question about our current round, never a comparison or a score
# the player supplied. A live game handles its own question and snapshot.
_LIVE_SCORE = re.compile(
    r"(?:我[们們])?(?:[现現]在|目前|[当當]前)?(?:[这這]一?局|本局)(?:[现現]在|目前)?的?(?:比分(?:是多少|多少|是几比几|是幾比幾)|[几幾]比[几幾])"
    r"|what(?: is|'s|’s) the score (?:in|for) (?:this|our current|the current) round(?: right now)?"
    r"|今の試合のスコアは|이번 판 지금 점수는|какой счёт в этом раунде"
    r"|qual (?:é )?o placar desta rodada|¿?cuál es el marcador de esta ronda"
)


def asks_current_score(text: str) -> bool:
    if type(text) is not str or not 0 < len(text) <= 120:
        return False
    return _LIVE_SCORE.fullmatch(text.strip().casefold().removesuffix("?").removesuffix("？")) is not None


def asks_last_round(text: str) -> bool:
    if type(text) is not str or len(text) > 120:
        return False
    phrase = text.strip().casefold()
    if phrase.endswith(("?", "？")):
        phrase = phrase[:-1]
    # Only Spanish entries register an opening mark. Allow keyboards that omit it.
    return phrase in _QUESTIONS or f"¿{phrase}" in _QUESTIONS or asks_round_inspiration(text)


# A question about *which moment* of a particular recent game would
# suit a fictional work. Never strip clauses, infer a project or start one.
_MOMENT = r"(?:哪一?幕|哪[个個](?:瞬[间間]|片段))"
_ROUND = r"(?:[刚剛]才那局|上一局|上局|[刚剛]才我[们們](?:一起)?打的那局)"
_ART = r"(?:[画畫]成?(?:歌[单單])?封面|[写寫]成短篇(?:小[说說])?)"
_SCENE = re.compile(
    rf"(?:你[觉覺]得)?{_ROUND}[里裡中]?[，,]? *(?:你[觉覺]得)?{_MOMENT}(?:最)?[适適]合{_ART}呢?"
    rf"|(?:要是|如果)?把{_ROUND}{_ART}[，,]? *你[会會](?:挑|[选選]){_MOMENT}"
    r"|(?:which|what) (?:moment|scene) (?:from|in) (?:our|the) last round would (?:you (?:draw|use) (?:as|for)|make) (?:a |the )?(?:cover|short story)"
    r"|さっきの試合のどの場面が(?:表紙|短編)に向いて(?:いる|る)(?:と思う)?"
    r"|방금 (?:판|경기)에서 어떤 장면이 (?:표지|단편)에 (?:가장 )?잘 어울려"
    r"|какой момент (?:из )?прошлого раунда (?:лучше всего )?подойдёт для (?:обложки|рассказа)"
    r"|¿?qué (?:momento|escena) de la última ronda (?:elegirías|usarías) para (?:una portada|un cuento)"
    r"|(?:que|qual) (?:momento|cena) da última rodada você (?:escolheria|usaria) para (?:uma capa|um conto)"
)


def asks_round_inspiration(text: object) -> bool:
    if type(text) is not str or not 0 < len(text) <= 120:
        return False
    phrase = text.strip().casefold()
    if phrase.endswith(("?", "？")):
        phrase = phrase[:-1]
    return _SCENE.fullmatch(phrase) is not None
