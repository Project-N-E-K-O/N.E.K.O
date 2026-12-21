"""Local feedback for optional conversation. No classification or persistence."""

import re

PACE_WINDOW_SECONDS = 90

# Accept short, first-hand remarks. Don't classify a quote, command, denial
# or an unrelated long object (a film, a story, etc.) as feedback.
_DIRECT = re.compile(
    r"(?:我[觉覺]得)?[你妳](?:今天|最近|[刚剛]才|[刚剛]{1,2}|[这這]次|主[動动]|的|一直){0,4}|"
    r"(?:i think )?(?:you|your) |あなた(?:の|は)?|君の|(?:너는|네|당신의) |"
    r"tú |tu |tus |(?=interrumpes )|você |sua |suas |ты |твой |твои |твоя ",
    re.I,
)
_AMBIGUOUS = re.compile(
    r"""["'“”‘’「」『』«»<>／/={}:\x60？?：]|"""
    r"如果|假[如设設]|[别別]人|[转轉]述|翻[译譯]|[他她]的|[但可]是|[开開]玩笑|"
    r"[吗嗎]|才怪|这句话|這句話|"
    r"仮に|なら|가정|"
    r"\b(?:if|but|quote|translate|si|pero|se|mas|если|но)\b",
    re.I,
)
# A negated complaint is not feedback. A personal state can be negative
# without saying anything about how often the companion should talk.
_FEEDBACK_NEGATION = re.compile(
    r"不[是会會嫌算]|并不|並不|[没沒][有嫌]|[不没沒]太|ない|아니|않|"
    r"\b(?:not|never|no|nunca|não|не)\b",
    re.I,
)
_FREQUENCY = re.compile(
    r"(?:搭[话話]|插[话話]|打[断斷]|打[扰擾]|找我|接[话話]?|[说說][话話]|[话話])"
    r"(?:我|的|得|有[点點]|也|又|[实實]在|次数|次數|次|了){0,4}(?:太|太[过過]|好|真|有[點点])"
    r"(?:多|[频頻]繁|[频頻]密|勤|密)|太(?:[频頻]繁|常)[地的]?(?:搭|插|打[断斷扰擾]|找我)|"
    r"\b(?:talk|interrupt|chime in|speak up|message me|keep interrupting)(?: me)? (?:way )?too (?:often|much)\b|"
    r"(?:話しかけ|割り込み)すぎ(?:る|ます|です)?|"
    r"너무 자주 (?:말을 걸(?:어요?|다)?|끼어(?:들어요?|든다)?)|"
    r"interrumpes demasiado|interrompe demais|слишком часто (?:перебиваешь|пишешь)",
    re.I,
)
_LENGTH = re.compile(
    r"(?:回[复覆答應应]|答[案复覆]|[说說]得?|每句[话話]?|一句[话話]?|句子|消息)"
    r"(?:的|得|也|都|又|[实實]在|有[点點]){0,4}(?:太|好|有[点點]|真)[长長]|"
    r"\b(?:repl(?:y|ies)|answers?|responses?|messages?)(?: are| is)? (?:way )?too (?:long|verbose)\b|"
    r"(?:返事|返信|回答)[はがも]?長すぎ(?:る|ます|です)?|"
    r"(?:답변|대답|답장)[이가은는]? 너무 길(?:어요?|다)?|"
    r"respuestas? (?:es |son )?demasiado largas?|respostas? (?:são |é )?muito longas?|"
    r"ответ слишком длин(?:ный|ен)|ответы слишком длинны(?:е)?",
    re.I,
)


_JOIN = re.compile(r"(?:了|啦)?(?:[，、,] ?| (?:and|и|e|y) |而且|还|還)")


def _signals(text: str) -> dict[str, str]:
    """Bind the predicate to the addressee, never a word later in a report."""
    head = _DIRECT.match(text)
    if not head:
        return {}
    start = head.end()
    signals = {}
    for _ in range(2):
        match = _FREQUENCY.match(text, start) or _LENGTH.match(text, start)
        if not match:
            return {}
        signals["less" if match.re is _FREQUENCY else "short"] = match.group()
        join = _JOIN.match(text, match.end())
        if not join:
            return signals if text[match.end():].rstrip("了啦。.!！") == "" else {}
        start = join.end()
        subject = _DIRECT.match(text, start)
        if subject:
            start = subject.end()
    return {}


# Increasing either frequency or length costs attention. Require the entire
# request, never just approval, reported speech, a denial, or a partial quote.
_PREFERENCES = {
    "active": (
        "希望你主动多找我聊天", "希望你主動多找我聊天", "i'd like you to start chats more often",
        "もっと話しかけてほしい", "먼저 말을 더 자주 걸어 줘", "хочу, чтобы ты чаще начинала разговор",
        "quero que você puxe conversa mais vezes", "quiero que inicies conversaciones más a menudo",
    ),
    "expanded": (
        "希望你回复得详细一点", "希望你回覆得詳細一點", "i'd like more detailed replies",
        "もっと詳しく答えてほしい", "좀 더 자세히 답해 줘", "хочу более подробные ответы",
        "quero respostas mais detalhadas", "quiero respuestas más detalladas",
    ),
    "less_expanded": (
        "希望你少主动找我但回复详细一点", "希望你少主動找我但回覆詳細一點",
        "i want fewer interruptions but more detailed replies",
        "話しかける回数は減らして返事は詳しくしてほしい", "말은 덜 걸고 답은 더 자세히 해 줘",
        "реже начинай разговор, но отвечай подробнее",
        "puxe menos conversa, mas responda com mais detalhes",
        "inicia menos conversaciones, pero responde con más detalle",
    ),
}
_PREFERENCE_FOR = {text: kind for kind, phrases in _PREFERENCES.items() for text in phrases}


def requested_pace(text: str) -> str | None:
    if type(text) is not str or not 4 <= len(text) <= 64:
        return None
    return _PREFERENCE_FOR.get((text[:-1] if text[-1] in "。.!！" else text).casefold())


def _complaint(text: str) -> dict[str, str]:
    if (type(text) is not str or not 4 <= len(text) <= 120 or not text.isprintable()
            or text != " ".join(text.split()) or _AMBIGUOUS.search(text) or _FEEDBACK_NEGATION.search(text)):
        return {}
    return _signals(text)


# A direct, temporary request, not an evaluation to infer or a persistent
# setting. Questions and quoted, qualified or compound remarks stay in chat.
_BRIEF_REQUESTS = frozenset({
    "说短点", "说短一点", "說短點", "說短一點",
    "keep it brief", "keep it short", "短く答えて", "짧게 답해 줘",
    "ответь покороче", "responda mais curto", "responde más breve",
})


# A complete local request about new leisure openings. Never infer a mute
# from an evaluation, an unavailable user, or a bare "resume".
_PACE_REQUESTS = {
    "不要更频繁": "decline", "不要更頻繁": "decline",
    "don't start chats more often": "decline", "話しかける回数を増やさないで": "decline",
    "더 자주 말 걸지 마": "decline", "не начинай разговор чаще": "decline",
    "não puxe conversa mais vezes": "decline", "no inicies conversaciones más a menudo": "decline",
    "先别打扰我": "less", "先别主动找我": "less", "可以主动找我了": "resume",
    "先別打擾我": "less", "先別主動找我": "less", "可以主動找我了": "resume",
    "please don't interrupt me for now": "less", "you can talk to me again": "resume",
    "今は話しかけないで": "less", "もう話しかけていいよ": "resume",
    "지금은 말 걸지 마": "less", "이제 말 걸어도 돼": "resume",
    "пока не отвлекай меня": "less", "можешь снова заговаривать со мной": "resume",
    "por enquanto não me interrompa": "less", "já pode puxar conversa de novo": "resume",
    "por ahora no me interrumpas": "less", "ya puedes volver a hablarme": "resume",
    "先别出声": "less", "恢复主动聊天": "resume",
    "先別出聲": "less", "恢復主動聊天": "resume",
    "please stay quiet for now": "less", "you can start chatting again": "resume",
    "今は静かにして": "less", "また話しかけていいよ": "resume",
    "지금은 조용히 해 줘": "less", "다시 먼저 말 걸어도 돼": "resume",
    "пока помолчи": "less", "можешь снова начинать разговор": "resume",
    "fique em silêncio por enquanto": "less", "pode voltar a puxar conversa": "resume",
    "guarda silencio por ahora": "less", "puedes volver a iniciar la conversación": "resume",
}


def _pace_request(text):
    if type(text) is not str or not 0 < len(text) <= 48:
        return None
    line = text[:-1] if text[-1] in "。.!！" else text
    return _PACE_REQUESTS.get(line.casefold())


def _brief_request(text):
    return type(text) is str and len(text) <= 48 and text.strip().casefold().rstrip("。.!！") in _BRIEF_REQUESTS


def correction(text):
    """Decode existing leisure feedback without consuming a turn or changing state."""
    pace = _pace_request(text)
    request = requested_pace(text)
    axes = _complaint(text)
    level = length = None
    if request == "less_expanded" or "less" in axes:
        level = "quiet"
    elif request == "active":
        level = "active"
    if _brief_request(text) or "short" in axes:
        length = "brief"
    elif request in ("expanded", "less_expanded"):
        length = "expanded"
    return (pace, level, length) if pace or level or length else None


class Feedback:
    """Independent local corrections. Explicit pause survives a new preferred pace."""

    def __init__(self):
        self.level = self.length = None
        # Store starts directly: (start + window) - window can round above start.
        self.level_from = self.length_from = self.pause_from = 0.0
        self.level_until = self.length_until = self.pause_until = 0.0

    def accept(self, text, now):
        change = correction(text)
        if change is None:
            return False
        self.apply(change, now)
        return True

    def apply(self, change, now):
        pace, level, length = change
        if pace == "resume":
            self.pause_from = self.pause_until = 0.0
            if self.level == "quiet":
                self.clear_level()
        elif pace == "less":
            self.pause_from, self.pause_until = now, now + PACE_WINDOW_SECONDS
        elif pace == "decline" and self.current(now)[0] != "quiet":
            level = "steady"
        if level:
            self.level, self.level_from, self.level_until = level, now, now + PACE_WINDOW_SECONDS
        if length:
            self.length, self.length_from, self.length_until = length, now, now + PACE_WINDOW_SECONDS

    def clear_level(self):
        self.level = None
        self.level_from = self.level_until = 0.0

    def clear_length(self):
        self.length = None
        self.length_from = self.length_until = 0.0

    def quiet_until(self, now):
        """Wake only on the final release, never for changes to reply length."""
        until = self.pause_until if self.pause_from <= now < self.pause_until else None
        if self.level == "quiet" and self.level_from <= now < self.level_until:
            return self.level_until if until is None else max(until, self.level_until)
        return until

    def current(self, now):
        level = self.level if self.level_from <= now < self.level_until else None
        return (
            "quiet" if self.quiet_until(now) is not None else level,
            self.length if self.length_from <= now < self.length_until else None,
        )
