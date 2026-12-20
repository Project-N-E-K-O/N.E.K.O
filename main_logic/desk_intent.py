"""Whole-line requests in a user-authored chat turn. No session side effects."""

import re

LENGTH_INTENTS = {f"length_{key}": key for key in ("brief", "natural", "expanded", "default")}

# Command names are public shorthand for the keys stored by the studio.
_NEXT_COLORS = ("blue", "orange", "mint")
_PREFERENCE_KEYS = {
    "palette": ("palette", (*_NEXT_COLORS, "clear")),
    "cover": ("cover_style", ("gentle", "playful", "clear")),
    "title": ("cover_title", ("gentle", "playful", "clear")),
    "journal": ("journal_style", ("gentle", "playful", "clear")),
    "hobby": ("favorite", ("cover", "journal", "clear")),
    "style": ("style", ("clear",)),
}
PREFERENCE_INTENTS: dict[str, tuple[str, str | None]] = {
    f"prefer_{name}_{value}": (key, None if value == "clear" else value)
    for name, (key, choices) in _PREFERENCE_KEYS.items()
    for value in choices
}

# A palette clause and a request to keep text off the cat's face, either order.
# Each pair must belong to the same language. Layout is already guaranteed by
# the cover template. Only an explicit future-title command changes the
# standing title preference. A compliment is not such a command.
_TITLE_STYLES = ("gentle", "playful")
COVER_FEEDBACK = {
    f"feedback_{color}" + (f"_{style}" if style else ""): (color, style)
    for color in _NEXT_COLORS for style in (None, *_TITLE_STYLES)
}
_FACE_LAYOUT = (
    (
        ("蓝色", "橙色", "薄荷绿"), r"(?:下次|下一张)(?:歌单封面|封面)?(?:请)?(?:(?:用|换成|改成)?{}|弄个{}的)(?:吧)?",
        r"(?:文字|字|标题)(?:请)?(?:不要|别)(?:挡|遮)(?:住)?猫脸(?:啊)?",
        ("这个标题笑死我了", "这个标题好好笑", "标题很好笑", "这次标题很好"), "但是",
        ("以后的歌单封面标题温柔一点",
         "以后的歌单封面标题俏皮一点"),
    ),
    (
        ("藍色", "橙色", "薄荷綠"), r"(?:下次|下一張)(?:歌單封面|封面)?(?:請)?(?:(?:用|換成|改成)?{}|弄個{}的)(?:吧)?",
        r"(?:文字|字|標題)(?:請)?(?:不要|別)(?:擋|遮)(?:住)?貓臉(?:啊)?",
        ("這個標題笑死我了", "這個標題好好笑", "標題很好笑", "這次標題很好"), "但是",
        ("以後的歌單封面標題溫柔一點",
         "以後的歌單封面標題俏皮一點"),
    ),
    (
        ("blue", "orange", "mint green"), r"(?:use {} (?:next time|for the next cover)|make the next cover {})",
        r"(?:keep the (?:text|title) off|don['’]t cover) the cat['’]s face",
        ("that title cracked me up", "this title is so funny", "this title is great"), "but ",
        ("give future playlist covers gentle titles",
         "give future playlist covers playful titles"),
    ),
    (
        ("青", "オレンジ", "ミントグリーン"), r"次(?:のカバー)?は{}にして",
        r"(?:文字|タイトル)で猫の顔を隠さないで",
        ("このタイトル笑った", "このタイトル面白い", "このタイトルいいね"), "でも",
        ("これからはプレイリストのジャケットのタイトルを優しい感じにして",
         "これからはプレイリストのジャケットのタイトルを遊び心のあるものにして"),
    ),
    (
        ("파란색", "주황색", "민트색"), r"다음(?: 표지)?(?:는|에는) {}으로 해 줘",
        r"글자가 고양이 얼굴을 가리지 않게 해 줘",
        ("이 제목 너무 웃겨", "이 제목 재밌다", "이번 제목 좋아"), "근데 ",
        ("앞으로 플레이리스트 표지 제목은 부드럽게 지어 줘",
         "앞으로 플레이리스트 표지 제목은 장난스럽게 지어 줘"),
    ),
    (
        ("синей", "оранжевой", "мятного цвета"), r"сделай следующую обложку {}",
        r"не закрывай мордочку кота текстом",
        ("название меня рассмешило", "смешное название", "отличное название"), "но ",
        ("впредь придумывай нежные названия для обложек плейлистов",
         "впредь придумывай игривые названия для обложек плейлистов"),
    ),
    (
        ("azul", "laranja", "verde-menta"), r"use {} na próxima capa",
        r"não cubra o rosto do gato com o texto",
        ("esse título me fez rir", "que título engraçado", "gostei do título"), "mas ",
        ("use títulos suaves nas próximas capas de playlists",
         "use títulos divertidos nas próximas capas de playlists"),
    ),
    (
        ("azul", "naranja", "verde menta"), r"usa {} para la próxima portada",
        r"no tapes la cara del gato con el texto",
        ("qué risa el título", "qué título gracioso", "me gusta el título"), "pero ",
        ("usa títulos suaves para las futuras portadas de listas de reproducción",
         "usa títulos juguetones para las futuras portadas de listas de reproducción"),
    ),
)
_CLAUSES = tuple(
    (re.compile(face), [(re.compile(pattern.replace("{}", word)), f"feedback_{color}")
                        for word, color in zip(words, _NEXT_COLORS, strict=True)], reactions, contrast,
     dict(zip(titles, _TITLE_STYLES, strict=True)))
    for words, pattern, face, reactions, contrast, titles in _FACE_LAYOUT
)


def _cover_feedback(phrase: str, *, shown_cover: bool = False, long_form: bool = False) -> str | None:
    parts = re.split(r" *[,，、;；] *| (?:and|y|e|и) ", phrase, maxsplit=2)
    if long_form and len(parts) != 3:
        return None
    if len(parts) < 2 and not shown_cover:
        return None
    for face, colors, reactions, contrast, titles in _CLAUSES:
        title = None
        if len(parts) == 1:
            # A typed reaction and a next-colour request can be adjacent.
            first = next((part for part in reactions if phrase.startswith(part)), None)
            if first is None:
                continue
            second = phrase[len(first):].lstrip(" ")
        elif len(parts) == 3:
            # The third clause can occur anywhere. Consume only an exact,
            # same-language command or reaction; both other clauses must match.
            index = next((i for i, part in enumerate(parts) if part in reactions or part in titles), None)
            if index is None:
                continue
            title = titles.get(parts[index])
            if long_form and title is None and not shown_cover:
                continue
            first, second = parts[:index] + parts[index + 1:]
            if index == 0:
                first = first.removeprefix(contrast)
        else:
            first, second = parts
        for layout, choice in ((first, second), (second, first)):
            # Only a just-shown cover lets the title identify the artwork
            # without an extra layout request. Never infer a title style.
            if face.fullmatch(layout) or (shown_cover and len(parts) <= 2 and layout in reactions):
                for pattern, intent in colors:
                    if pattern.fullmatch(choice):
                        return f"{intent}_{title}" if title else intent
    return None


PREFERENCE_CONTROLS = frozenset({
    "hobby_preferences", "reuse_cover", "clear_next_cover", *PREFERENCE_INTENTS, *COVER_FEEDBACK,
})

_COMMANDS = {
    "/neko cover same": "reuse_cover",
    "/neko prefer next clear": "clear_next_cover",
    "/neko preferences": "hobby_preferences",
    **{
        f"/neko prefer {name} {value}": f"prefer_{name}_{value}"
        for name, (_, choices) in _PREFERENCE_KEYS.items()
        for value in choices
    },
    **{f"/neko length {value}": intent for intent, value in LENGTH_INTENTS.items()},
    "/neko cover": "choose_cover",
    "/neko journal": "choose_journal",
    "/neko cover blue": "next_blue",
    "/neko cover orange": "next_orange",
    "/neko cover mint": "next_mint",
    "/neko cover clear": "next_clear",
    "/neko book": "hobby_book",
    "/neko show": "show_work",
    "/neko show book": "show_book",
    "/neko show journal": "latest_journal",
    "/neko show cover": "latest_cover",
    "/neko show cover pair": "pair_cover",
    "/neko show journal pair": "pair_journal",
    "/neko watch": "watch", "/neko replay": "reaction",
    "/neko game": "game", "/neko game together": "game_together",
    "/neko work": "work", "/neko leisure": "leisure", "/neko desk": "read",
    "/neko focus": "focus", "/neko rest": "rest",
    "/neko timer": "timer", "/neko timer stop": "stop_timer",
    "/neko timer pause": "pause_timer", "/neko timer resume": "resume_timer",
    "/neko proactive pause": "pause_proactive", "/neko proactive resume": "resume_proactive",
    "/neko quiet off": "quiet_off",
}

GAME_INTENTS = frozenset({"game", "game_together", "watch"})
MODE_INTENTS = frozenset({"work", "leisure"}) | GAME_INTENTS
LATEST_WORK = {"latest_journal": "journal", "latest_cover": "cover"}
PAIR_WORK = {"pair_journal": "journal", "pair_cover": "cover"}
ALBUM_READS = frozenset({"show_book", *PAIR_WORK})
SHOW_INTENTS = frozenset({"show_work", "show_recent", "show_finished", *ALBUM_READS, *LATEST_WORK})
STUDIO_INTENTS = frozenset({
    "choose_cover", "choose_journal", "next_blue", "next_orange",
    "next_mint", "next_clear", "hobby_book", *PREFERENCE_CONTROLS,
})
TIMER_READ_INTENTS = frozenset({"timer", "timer_status"})
TIMER_INTENTS = TIMER_READ_INTENTS | {"focus", "rest", "stop_timer", "pause_timer", "resume_timer"}

# Input vocabulary only. Keep all variants explicit: a quote, negation or
# additional clause must not become a command by stripping part of a sentence.
_PHRASES = {
    **{phrase: f"prefer_title_{style}" for *_, titles in _CLAUSES for phrase, style in titles.items()},
    "给我看最近完成的歌单封面": "latest_cover",
    "下一张封面也用这个配色": "reuse_cover",
    "下一张也用这个配色吧": "reuse_cover",
    "下一张也用这个配色": "reuse_cover",
    "清除下一张封面的指定配色": "clear_next_cover",
    "下一張也用這個配色": "reuse_cover",
    "清除下一張封面的指定配色": "clear_next_cover",
    "use this color scheme for the next cover too": "reuse_cover",
    "clear the color scheme for the next cover": "clear_next_cover",
    "次のカバーもこの配色にして": "reuse_cover",
    "次のカバーの配色指定を取り消して": "clear_next_cover",
    "다음 표지도 이 색 조합으로 해 줘": "reuse_cover",
    "다음 표지의 색 지정 취소해 줘": "clear_next_cover",
    "для следующей обложки тоже используй эти цвета": "reuse_cover",
    "отмени выбор цветов для следующей обложки": "clear_next_cover",
    "usa estos colores también para la próxima portada": "reuse_cover",
    "borra la selección de colores para la próxima portada": "clear_next_cover",
    "use essas cores também na próxima capa": "reuse_cover",
    "limpe a seleção de cores da próxima capa": "clear_next_cover",
    # Only explicit requests about future work can set a lasting preference.
    "以后的歌单封面用蓝色吧": "prefer_palette_blue",
    "以后的歌单封面用橙色吧": "prefer_palette_orange",
    "以后的歌单封面用薄荷绿吧": "prefer_palette_mint",
    "以后的歌单封面颜色你定吧": "prefer_palette_clear",
    "以后的歌单封面画得温柔一点": "prefer_cover_gentle",
    "以后的歌单封面画得俏皮一点": "prefer_cover_playful",
    "以后的歌单封面风格你定吧": "prefer_cover_clear",
    "以后的歌单封面标题你定吧": "prefer_title_clear",
    "以后短篇写得温柔一点": "prefer_journal_gentle",
    "以后短篇写得俏皮一点": "prefer_journal_playful",
    "以后短篇的风格你定吧": "prefer_journal_clear",
    "以后新作品优先画歌单封面吧": "prefer_hobby_cover",
    "以后新作品优先写短篇吧": "prefer_hobby_journal",
    "以后新作品的类型你定吧": "prefer_hobby_clear",
    "清除创作偏好里的通用风格": "prefer_style_clear",
    "我的创作偏好有哪些": "hobby_preferences",
    "以後的歌單封面用藍色吧": "prefer_palette_blue",
    "以後的歌單封面用橘色吧": "prefer_palette_orange",
    "以後的歌單封面用薄荷綠吧": "prefer_palette_mint",
    "以後的歌單封面顏色你定吧": "prefer_palette_clear",
    "以後的歌單封面畫得溫柔一點": "prefer_cover_gentle",
    "以後的歌單封面畫得俏皮一點": "prefer_cover_playful",
    "以後的歌單封面風格你定吧": "prefer_cover_clear",
    "以後的歌單封面標題你定吧": "prefer_title_clear",
    "以後短篇寫得溫柔一點": "prefer_journal_gentle",
    "以後短篇寫得俏皮一點": "prefer_journal_playful",
    "以後短篇的風格你定吧": "prefer_journal_clear",
    "以後新作品優先畫歌單封面吧": "prefer_hobby_cover",
    "以後新作品優先寫短篇吧": "prefer_hobby_journal",
    "以後新作品的類型你定吧": "prefer_hobby_clear",
    "清除創作偏好裡的通用風格": "prefer_style_clear",
    "我的創作偏好有哪些": "hobby_preferences",
    "use blue for future playlist covers": "prefer_palette_blue",
    "use orange for future playlist covers": "prefer_palette_orange",
    "use mint green for future playlist covers": "prefer_palette_mint",
    "choose your own colors for future playlist covers": "prefer_palette_clear",
    "give future playlist covers a gentle look": "prefer_cover_gentle",
    "give future playlist covers a playful look": "prefer_cover_playful",
    "choose your own style for future playlist covers": "prefer_cover_clear",
    "choose the titles for future playlist covers yourself": "prefer_title_clear",
    "give future short stories a gentle tone": "prefer_journal_gentle",
    "give future short stories a playful tone": "prefer_journal_playful",
    "choose your own style for future short stories": "prefer_journal_clear",
    "prioritize playlist covers for future projects": "prefer_hobby_cover",
    "prioritize short stories for future projects": "prefer_hobby_journal",
    "choose what to create from now on": "prefer_hobby_clear",
    "clear the general style in my creative preferences": "prefer_style_clear",
    "what are my creative preferences": "hobby_preferences",
    "これからはプレイリストのジャケットを青にして": "prefer_palette_blue",
    "これからはプレイリストのジャケットをオレンジ色にして": "prefer_palette_orange",
    "これからはプレイリストのジャケットをミントグリーンにして": "prefer_palette_mint",
    "これからはプレイリストのジャケットの色は任せるよ": "prefer_palette_clear",
    "これからはプレイリストのジャケットを優しい雰囲気にして": "prefer_cover_gentle",
    "これからはプレイリストのジャケットを遊び心のあるデザインにして": "prefer_cover_playful",
    "これからはプレイリストのジャケットの作風は任せるよ": "prefer_cover_clear",
    "これからはプレイリストのジャケットのタイトルは任せるよ": "prefer_title_clear",
    "これからは短編を優しい語り口で書いて": "prefer_journal_gentle",
    "これからは短編を遊び心のある語り口で書いて": "prefer_journal_playful",
    "これからは短編の作風は任せるよ": "prefer_journal_clear",
    "今後の新作ではプレイリストのジャケットを優先して": "prefer_hobby_cover",
    "今後の新作では短編を優先して": "prefer_hobby_journal",
    "これからは何を作るかは任せるよ": "prefer_hobby_clear",
    "創作の好みから共通の作風の指定を取り消して": "prefer_style_clear",
    "私が指定した創作の好みは何": "hobby_preferences",
    "앞으로 플레이리스트 표지는 파란색으로 해 줘": "prefer_palette_blue",
    "앞으로 플레이리스트 표지는 주황색으로 해 줘": "prefer_palette_orange",
    "앞으로 플레이리스트 표지는 민트색으로 해 줘": "prefer_palette_mint",
    "앞으로 플레이리스트 표지 색은 네가 골라 줘": "prefer_palette_clear",
    "앞으로 플레이리스트 표지는 부드러운 느낌으로 그려 줘": "prefer_cover_gentle",
    "앞으로 플레이리스트 표지는 장난스러운 느낌으로 그려 줘": "prefer_cover_playful",
    "앞으로 플레이리스트 표지 스타일은 네가 정해 줘": "prefer_cover_clear",
    "앞으로 플레이리스트 표지 제목은 네가 정해 줘": "prefer_title_clear",
    "앞으로 단편 소설은 부드러운 문체로 써 줘": "prefer_journal_gentle",
    "앞으로 단편 소설은 장난스러운 문체로 써 줘": "prefer_journal_playful",
    "앞으로 단편 소설 문체는 네가 정해 줘": "prefer_journal_clear",
    "앞으로 새 작품을 만들 때 플레이리스트 표지를 우선해 줘": "prefer_hobby_cover",
    "앞으로 새 작품을 만들 때 단편 소설을 우선해 줘": "prefer_hobby_journal",
    "앞으로 새 작품의 종류는 네가 정해 줘": "prefer_hobby_clear",
    "창작 취향에서 공통 스타일 설정을 지워 줘": "prefer_style_clear",
    "내가 설정한 창작 취향은 뭐야": "hobby_preferences",
    "впредь делай обложки плейлистов синими": "prefer_palette_blue",
    "впредь делай обложки плейлистов оранжевыми": "prefer_palette_orange",
    "впредь делай обложки плейлистов мятного цвета": "prefer_palette_mint",
    "впредь сама выбирай цвет обложек плейлистов": "prefer_palette_clear",
    "впредь оформляй обложки плейлистов в нежном стиле": "prefer_cover_gentle",
    "впредь оформляй обложки плейлистов в игривом стиле": "prefer_cover_playful",
    "впредь сама выбирай стиль обложек плейлистов": "prefer_cover_clear",
    "впредь сама выбирай названия для обложек плейлистов": "prefer_title_clear",
    "впредь пиши рассказы в нежном тоне": "prefer_journal_gentle",
    "впредь пиши рассказы в игривом тоне": "prefer_journal_playful",
    "впредь сама выбирай стиль рассказов": "prefer_journal_clear",
    "впредь при выборе нового проекта отдавай предпочтение обложкам плейлистов": "prefer_hobby_cover",
    "впредь при выборе нового проекта отдавай предпочтение рассказам": "prefer_hobby_journal",
    "впредь сама выбирай вид нового проекта": "prefer_hobby_clear",
    "убери общий стиль из моих творческих предпочтений": "prefer_style_clear",
    "какие у меня творческие предпочтения": "hobby_preferences",
    "use azul nas próximas capas de playlists": "prefer_palette_blue",
    "use laranja nas próximas capas de playlists": "prefer_palette_orange",
    "use verde-menta nas próximas capas de playlists": "prefer_palette_mint",
    "escolha você a cor das próximas capas de playlists": "prefer_palette_clear",
    "dê um toque suave às próximas capas de playlists": "prefer_cover_gentle",
    "dê um toque divertido às próximas capas de playlists": "prefer_cover_playful",
    "escolha você o estilo das próximas capas de playlists": "prefer_cover_clear",
    "escolha você os títulos das próximas capas de playlists": "prefer_title_clear",
    "escreva os próximos contos em um tom suave": "prefer_journal_gentle",
    "escreva os próximos contos em um tom divertido": "prefer_journal_playful",
    "escolha você o estilo dos próximos contos": "prefer_journal_clear",
    "priorize capas de playlists nos próximos projetos": "prefer_hobby_cover",
    "priorize contos nos próximos projetos": "prefer_hobby_journal",
    "escolha você o que criar de agora em diante": "prefer_hobby_clear",
    "remova o estilo geral das minhas preferências criativas": "prefer_style_clear",
    "quais são as minhas preferências criativas": "hobby_preferences",
    "usa azul para las futuras portadas de listas de reproducción": "prefer_palette_blue",
    "usa naranja para las futuras portadas de listas de reproducción": "prefer_palette_orange",
    "usa verde menta para las futuras portadas de listas de reproducción": "prefer_palette_mint",
    "elige tú el color de las futuras portadas de listas de reproducción": "prefer_palette_clear",
    "dale un toque suave a las futuras portadas de listas de reproducción": "prefer_cover_gentle",
    "dale un toque juguetón a las futuras portadas de listas de reproducción": "prefer_cover_playful",
    "elige tú el estilo de las futuras portadas de listas de reproducción": "prefer_cover_clear",
    "elige tú los títulos de las futuras portadas de listas de reproducción": "prefer_title_clear",
    "escribe los futuros cuentos en un tono suave": "prefer_journal_gentle",
    "escribe los futuros cuentos en un tono juguetón": "prefer_journal_playful",
    "elige tú el estilo de los futuros cuentos": "prefer_journal_clear",
    "da prioridad a las portadas de listas de reproducción en futuros proyectos": "prefer_hobby_cover",
    "da prioridad a los cuentos en futuros proyectos": "prefer_hobby_journal",
    "elige tú qué crear de ahora en adelante": "prefer_hobby_clear",
    "borra el estilo general de mis preferencias creativas": "prefer_style_clear",
    "¿cuáles son mis preferencias creativas": "hobby_preferences",
    "cuáles son mis preferencias creativas": "hobby_preferences",
    "给我看看你的兴趣册": "show_book",
    "給我看看你的興趣冊": "show_book",
    "show me your hobby book": "show_book",
    "趣味ノートを見せて": "show_book",
    "취미 노트 보여 줘": "show_book",
    "покажи свой альбом увлечений": "show_book",
    "me mostra seu caderno de hobbies": "show_book",
    "enséñame tu cuaderno de aficiones": "show_book",
    "给我看看你刚完成的作品": "show_finished",
    "给我看看你刚做好的作品": "show_finished",
    "給我看看你剛完成的作品": "show_finished",
    "給我看看你剛做好的作品": "show_finished",
    "show me the piece you just finished": "show_finished",
    "今仕上げた作品を見せて": "show_finished",
    "방금 완성한 작품 보여 줘": "show_finished",
    "покажи работу, которую ты только что закончила": "show_finished",
    "me mostra a obra que você acabou de terminar": "show_finished",
    "enséñame la obra que acabas de terminar": "show_finished",
    "给我看看你最近写完的短篇": "latest_journal",
    "给我看看你最近做好的歌单封面": "latest_cover",
    "給我看看你最近寫完的短篇": "latest_journal",
    "給我看看你最近做好的歌單封面": "latest_cover",
    "show me your latest finished story": "latest_journal",
    "show me your latest finished playlist cover": "latest_cover",
    "最近書き上げた短編を見せて": "latest_journal",
    "最近完成したプレイリストのカバーを見せて": "latest_cover",
    "최근에 완성한 단편 소설 보여 줘": "latest_journal",
    "최근에 완성한 플레이리스트 커버 보여 줘": "latest_cover",
    "enséñame el último cuento que terminaste": "latest_journal",
    "enséñame la última portada de lista de reproducción que terminaste": "latest_cover",
    "me mostra o último conto que você terminou": "latest_journal",
    "me mostra a última capa de playlist que você terminou": "latest_cover",
    "покажи свой последний законченный рассказ": "latest_journal",
    "покажи последнюю готовую обложку плейлиста": "latest_cover",
    "给我看看": "show_recent", "给我看看吧": "show_recent",
    "給我看看": "show_recent", "給我看看吧": "show_recent",
    "show me": "show_recent", "show me the finished piece": "show_recent",
    "見せて": "show_recent", "보여 줘": "show_recent",
    "покажи мне": "show_recent", "me mostra": "show_recent", "enséñamelo": "show_recent",
    # Prefer explicit future choices. "Explain this in detail" is still a
    # request about the current topic and does not change later answers.
    "以后回复简短一点": "length_brief",
    "以后按自然长度回复": "length_natural",
    "以后回复详细一点": "length_expanded",
    "回复长度你来定": "length_default",
    "以後回覆簡短一點": "length_brief",
    "以後按自然長度回覆": "length_natural",
    "以後回覆詳細一點": "length_expanded",
    "回覆長度你來定": "length_default",
    "keep your replies short from now on": "length_brief",
    "use a natural reply length from now on": "length_natural",
    "give more detailed replies from now on": "length_expanded",
    "choose your own reply length": "length_default",
    "これからは短めに答えて": "length_brief",
    "これからは自然な長さで答えて": "length_natural",
    "これからは詳しく答えて": "length_expanded",
    "返事の長さは任せるよ": "length_default",
    "앞으로는 짧게 대답해 줘": "length_brief",
    "앞으로는 자연스러운 길이로 대답해 줘": "length_natural",
    "앞으로는 자세히 대답해 줘": "length_expanded",
    "답변 길이는 네가 정해 줘": "length_default",
    "a partir de ahora responde de forma breve": "length_brief",
    "a partir de ahora usa una extensión natural al responder": "length_natural",
    "a partir de ahora responde con más detalle": "length_expanded",
    "elige tú la extensión de tus respuestas": "length_default",
    "de agora em diante responda de forma breve": "length_brief",
    "de agora em diante use um tamanho natural nas respostas": "length_natural",
    "de agora em diante responda com mais detalhes": "length_expanded",
    "escolha o tamanho das suas respostas": "length_default",
    "теперь отвечай кратко": "length_brief",
    "теперь отвечай в естественном для тебя объёме": "length_natural",
    "теперь отвечай подробнее": "length_expanded",
    "выбирай длину ответов сама": "length_default",
    # A color applies to this cover only. Keep ambiguous "next time" language
    # in ordinary chat, especially while a draft may already be underway.
    "今天画张歌单封面吧": "choose_cover",
    "今天写篇小故事吧": "choose_journal",
    "这次的歌单封面用蓝色吧": "next_blue",
    "这次的歌单封面用橙色吧": "next_orange",
    "这次的歌单封面用薄荷绿吧": "next_mint",
    "这次的歌单封面颜色你定吧": "next_clear",
    "你的兴趣册怎么样了": "hobby_book",
    "今天畫張歌單封面吧": "choose_cover",
    "今天寫篇小故事吧": "choose_journal",
    "這次的歌單封面用藍色吧": "next_blue",
    "這次的歌單封面用橘色吧": "next_orange",
    "這次的歌單封面用薄荷綠吧": "next_mint",
    "這次的歌單封面顏色你定吧": "next_clear",
    "你的興趣冊怎麼樣了": "hobby_book",
    "design a playlist cover today": "choose_cover",
    "write a short story today": "choose_journal",
    "use blue for this playlist cover": "next_blue",
    "use orange for this playlist cover": "next_orange",
    "use mint green for this playlist cover": "next_mint",
    "pick the color for this playlist cover": "next_clear",
    "how is your hobby book coming along": "hobby_book",
    "今日はプレイリストのジャケットを描いて": "choose_cover",
    "今日は短い物語を書いて": "choose_journal",
    "今回のプレイリストのジャケットは青にして": "next_blue",
    "今回のプレイリストのジャケットはオレンジ色にして": "next_orange",
    "今回のプレイリストのジャケットはミントグリーンにして": "next_mint",
    "今回のプレイリストのジャケットの色は任せるよ": "next_clear",
    "趣味ノートはどこまで進んだ": "hobby_book",
    "오늘은 플레이리스트 표지를 그려 줘": "choose_cover",
    "오늘은 짧은 이야기를 써 줘": "choose_journal",
    "이번 플레이리스트 표지는 파란색으로 해 줘": "next_blue",
    "이번 플레이리스트 표지는 주황색으로 해 줘": "next_orange",
    "이번 플레이리스트 표지는 민트색으로 해 줘": "next_mint",
    "이번 플레이리스트 표지 색은 네가 골라 줘": "next_clear",
    "취미 노트는 얼마나 채웠어": "hobby_book",
    "нарисуй сегодня обложку для плейлиста": "choose_cover",
    "напиши сегодня короткий рассказ": "choose_journal",
    "сделай эту обложку плейлиста синей": "next_blue",
    "сделай эту обложку плейлиста оранжевой": "next_orange",
    "сделай эту обложку плейлиста мятного цвета": "next_mint",
    "выбери сама цвет этой обложки плейлиста": "next_clear",
    "как продвигается твой альбом увлечений": "hobby_book",
    "desenhe hoje uma capa para a playlist": "choose_cover",
    "escreva um conto hoje": "choose_journal",
    "use azul nesta capa da playlist": "next_blue",
    "use laranja nesta capa da playlist": "next_orange",
    "use verde-menta nesta capa da playlist": "next_mint",
    "escolha a cor desta capa da playlist": "next_clear",
    "como está indo o seu caderno de hobbies": "hobby_book",
    "diseña hoy una portada para la lista de reproducción": "choose_cover",
    "escribe un cuento hoy": "choose_journal",
    "usa azul para esta portada de la lista de reproducción": "next_blue",
    "usa naranja para esta portada de la lista de reproducción": "next_orange",
    "usa verde menta para esta portada de la lista de reproducción": "next_mint",
    "elige tú el color de esta portada de la lista de reproducción": "next_clear",
    "¿cómo va tu cuaderno de aficiones": "hobby_book",
    "你刚才真信了": "reaction",
    **{
        f"{subject}{quip}{copula}{meaning}": "reaction"
        for quip, meaning in (("刚才那句吐槽", "什么意思"), ("剛才那句吐槽", "什麼意思"))
        for subject in ("你", "")
        for copula in ("是", "")
    },
    "你刚才说什么": "reaction",
    "你剛才真信了": "reaction",
    "你剛才說什麼": "reaction",
    "你刚说什么": "reaction",
    "你剛說什麼": "reaction",
    "what did you say just now": "reaction",
    "今なんて言ったの": "reaction",
    "방금 뭐라고 했어": "reaction",
    "что ты только что сказала": "reaction",
    "o que você acabou de dizer": "reaction",
    "¿qué acabas de decir": "reaction",
    "did you really believe that": "reaction",
    "what did you mean by that joke": "reaction",
    "what did you just say": "reaction",
    "さっきの本当に信じたの": "reaction",
    "さっきのツッコミはどういう意味": "reaction",
    "방금 진짜 믿었어": "reaction",
    "방금 한 농담은 무슨 뜻이야": "reaction",
    "ты правда в это поверила": "reaction",
    "что ты имела в виду под этой шуткой": "reaction",
    "você acreditou mesmo nisso": "reaction",
    "o que você quis dizer com essa piada": "reaction",
    "¿de verdad te lo creíste": "reaction",
    "¿qué quisiste decir con esa broma": "reaction",
    "陪我看视频吧": "watch",
    "陪我看影片吧": "watch",
    "watch this video with me": "watch",
    "一緒に動画を見て": "watch",
    "나랑 영상 같이 봐 줘": "watch",
    "посмотри со мной видео": "watch",
    "assista a este vídeo comigo": "watch",
    "mira este vídeo conmigo": "watch",
    "进入游戏模式": "game",
    "陪我玩游戏吧": "game_together",
    "進入遊戲模式": "game",
    "陪我玩遊戲吧": "game_together",
    "switch to game mode": "game",
    "keep me company while i play": "game_together",
    "ゲームモードに切り替えて": "game",
    "ゲームに付き合って": "game_together",
    "게임 모드로 바꿔 줘": "game",
    "게임할 때 옆에 있어 줘": "game_together",
    "переключись в игровой режим": "game",
    "составь мне компанию в игре": "game_together",
    "mude para o modo de jogo": "game",
    "me faça companhia enquanto jogo": "game_together",
    "cambia al modo de juego": "game",
    "hazme compañía mientras juego": "game_together",
    "一起专注25分钟，到点提醒我": "focus",
    "休息5分钟，到点提醒我": "rest",
    "番茄钟还剩多久": "timer",
    "现在有人替我盯时间吗": "timer_status",
    "你刚才真设提醒了吗": "timer_status",
    "你现在在帮我计时吗": "timer_status",
    "我刚才要的提醒真的设上了吗": "timer_status",
    "停止番茄钟": "stop_timer",
    "一起專注25分鐘，時間到提醒我": "focus",
    "休息5分鐘，時間到提醒我": "rest",
    "番茄鐘還剩多久": "timer",
    "現在有人幫我注意時間嗎": "timer_status",
    "你剛才真的設好提醒了嗎": "timer_status",
    "你現在在幫我計時嗎": "timer_status",
    "我剛才要的提醒真的設好了嗎": "timer_status",
    "停止番茄鐘": "stop_timer",
    "start a 25-minute focus timer": "focus",
    "start a 5-minute break timer": "rest",
    "how much time is left on the pomodoro timer": "timer",
    "is anyone keeping track of time for me right now": "timer_status",
    "did you really just set a reminder": "timer_status",
    "are you keeping time for me right now": "timer_status",
    "did you really set the reminder i just asked for": "timer_status",
    "stop the pomodoro timer": "stop_timer",
    "25分の集中タイマーをかけて": "focus",
    "5分の休憩タイマーをかけて": "rest",
    "ポモドーロタイマーはあと何分": "timer",
    "今、誰か時間を見てくれてる": "timer_status",
    "さっき本当にリマインダーを設定した": "timer_status",
    "今、私のために時間を計ってくれてる": "timer_status",
    "さっき頼んだリマインダー、本当に設定できた": "timer_status",
    "ポモドーロタイマーを止めて": "stop_timer",
    "25분 집중 타이머 시작해 줘": "focus",
    "5분 휴식 타이머 시작해 줘": "rest",
    "뽀모도로 타이머 얼마나 남았어": "timer",
    "지금 누가 나 대신 시간을 봐주고 있어": "timer_status",
    "방금 정말 알림을 설정했어": "timer_status",
    "지금 나 대신 시간을 재 주고 있어": "timer_status",
    "아까 부탁한 알림은 정말 설정됐어": "timer_status",
    "뽀모도로 타이머 멈춰 줘": "stop_timer",
    "запусти таймер работы на 25 минут": "focus",
    "запусти таймер отдыха на 5 минут": "rest",
    "сколько осталось на таймере помодоро": "timer",
    "кто-нибудь сейчас следит за временем за меня": "timer_status",
    "ты правда только что поставила напоминание": "timer_status",
    "ты сейчас засекаешь для меня время": "timer_status",
    "ты правда поставила напоминание, о котором я только что просил": "timer_status",
    "останови таймер помодоро": "stop_timer",
    "pon un temporizador de concentración de 25 minutos": "focus",
    "pon un temporizador de descanso de 5 minutos": "rest",
    "¿cuánto queda en el temporizador pomodoro": "timer",
    "¿alguien está pendiente del tiempo por mí ahora": "timer_status",
    "¿de verdad acabas de poner un recordatorio": "timer_status",
    "¿me estás tomando el tiempo ahora": "timer_status",
    "¿de verdad pusiste el recordatorio que te acabo de pedir": "timer_status",
    "detén el temporizador pomodoro": "stop_timer",
    "inicie um temporizador de foco de 25 minutos": "focus",
    "inicie um temporizador de pausa de 5 minutos": "rest",
    "quanto tempo falta no temporizador pomodoro": "timer",
    "alguém está de olho no tempo por mim agora": "timer_status",
    "você acabou de definir um lembrete mesmo": "timer_status",
    "você está marcando o tempo para mim agora": "timer_status",
    "você definiu mesmo o lembrete que acabei de pedir": "timer_status",
    "pare o temporizador pomodoro": "stop_timer",
    "一起工作吧": "work",
    "进入工作模式": "work",
    "进入休闲模式": "leisure",
    "结束一起工作": "leisure",
    "你的作品进度怎么样了": "read",
    "你的作品做到哪了": "read",
    "你的作品做完了吗": "read",
    "你的作品完成了吗": "read",
    "你的作品做到哪一步了": "read",
    "進入工作模式": "work",
    "進入休閒模式": "leisure",
    "結束一起工作": "leisure",
    "你的作品進度怎麼樣了": "read",
    "你的作品做到哪裡了": "read",
    "你的作品做完了嗎": "read",
    "你的作品完成了嗎": "read",
    "let's work together": "work",
    "let’s work together": "work",
    "switch to work mode": "work",
    "switch to leisure mode": "leisure",
    "how's your artwork coming along": "read",
    "how’s your artwork coming along": "read",
    "have you finished your artwork": "read",
    "is your artwork finished": "read",
    "一緒に作業しよう": "work",
    "作業モードに切り替えて": "work",
    "リラックスモードに切り替えて": "leisure",
    "作品はどこまで進んだ": "read",
    "作品はもう完成した": "read",
    "같이 작업하자": "work",
    "작업 모드로 바꿔 줘": "work",
    "휴식 모드로 바꿔 줘": "leisure",
    "네 작품은 얼마나 진행됐어": "read",
    "네 작품은 다 완성했어": "read",
    "давай поработаем вместе": "work",
    "переключись в рабочий режим": "work",
    "переключись в режим отдыха": "leisure",
    "как продвигается твой творческий проект": "read",
    "ты уже закончила свой творческий проект": "read",
    "vamos trabalhar juntos": "work",
    "mude para o modo de trabalho": "work",
    "mude para o modo de lazer": "leisure",
    "como está indo a sua criação": "read",
    "você já terminou a sua obra": "read",
    "trabajemos juntos": "work",
    "cambia al modo de trabajo": "work",
    "cambia al modo de ocio": "leisure",
    "¿cómo va tu obra": "read",
    "cómo va tu obra": "read",
    "¿ya terminaste tu obra": "read",
    "ya terminaste tu obra": "read",
}


# A narrower scope of the progress question. A type and an explicit pair
# are required together. Never infer depth from a number anywhere in prose.
_RECENT: dict[str, tuple[str, str]] = {}


def _register_pair(subject: str, question: str, scope: tuple[str, str], distributor: str | None) -> None:
    # Compile only the gap next to the complete subject. Never clean or
    # rewrite user input, split clauses, or drop a required word boundary.
    prefix, _, suffix = question.partition("{}")
    left, right = (prefix + subject, suffix) if suffix else (prefix, subject)
    if left.endswith(" ") or right.startswith(" "):
        gaps = (" ", "  ", "\u00a0")
    else:
        gaps = ("", " ", "\u3000")
    if distributor:
        gaps += ("，", "， ", ",", ", ", distributor if scope[1] == "title" else "的")
    for gap in gaps:
        _RECENT[left.rstrip(" ") + gap + right.lstrip(" ")] = scope


for _covers, _stories, _titles, _palette, _distributor in (
    ("你最近画完的两张歌单封面", "你最近写完的两篇短篇", "{}叫什么名字", "{}配色一样吗", "分别"),
    ("你最近畫完的兩張歌單封面", "你最近寫完的兩篇短篇", "{}叫什麼名字", "{}配色一樣嗎", "分別"),
    ("your last two finished playlist covers", "your last two finished short stories",
     "what are the titles of {}", "did {} use the same colors", None),
    ("最近仕上げたプレイリストのカバー2枚", "最近書き上げた短編2作", "{}のタイトルは何", "{}の配色は同じ", None),
    ("최근에 완성한 플레이리스트 커버 두 장", "최근에 완성한 단편 두 편", "{}의 제목은 뭐야", "{}의 색 조합은 같아", None),
    ("твоих последних двух готовых обложек плейлистов", "твоих последних двух законченных рассказов",
     "какие названия у {}", "одинаковые ли цвета у {}", None),
    ("suas duas últimas capas de playlist prontas", "seus dois últimos contos concluídos",
     "quais são os títulos de {}", "{} têm as mesmas cores", None),
    ("tus dos últimas portadas de playlist terminadas", "tus dos últimos cuentos terminados",
     "cuáles son los títulos de {}", "{} tienen los mismos colores", None),
):
    _register_pair(_covers, _titles, ("cover", "title"), _distributor)
    _register_pair(_stories, _titles, ("journal", "title"), _distributor)
    _register_pair(_covers, _palette, ("cover", "palette"), _distributor)


# A refusal is ordinary conversation, never a preference or a local command.
# Match a complete statement about this work only, not bare "no" or a question.
_DECLINED_WORK = {
    pattern.format(subject): kind
    for patterns, covers, stories in (
        (("我不想看{}", "我不想看{}了", "{}我不想看", "{}不想看了", "{}先不看了", "先不看{}了"),
         ("这张封面", "这张歌单封面"), ("这篇短篇", "这个短篇", "这个故事", "这篇故事", "这篇短篇小说")),
        (("我不想看{}", "我不想看{}了", "{}我不想看", "{}不想看了", "{}先不看了", "先不看{}了"),
         ("這張封面", "這張歌單封面"), ("這篇短篇", "這個短篇", "這個故事", "這篇故事", "這篇短篇小說")),
        (("i don't want to see {}", "i don’t want to see {}", "skip {}"),
         ("this cover", "this playlist cover"), ("this story", "this short story")),
        (("{}は見たくない",), ("このカバー", "このジャケット"), ("この短編", "この物語")),
        (("{} 보고 싶지 않아",), ("이 커버", "이 표지"), ("이 단편", "이 이야기")),
        (("не хочу видеть {}",), ("эту обложку",), ("этот рассказ",)),
        (("não quero ver {}",), ("esta capa", "essa capa"), ("este conto", "esse conto")),
        (("no quiero ver {}",), ("esta portada",), ("este cuento",)),
        (("i don't want to read {}", "i don’t want to read {}"), (), ("this story", "this short story")),
        (("{}は読みたくない",), (), ("この短編", "この物語")),
        (("{} 읽고 싶지 않아",), (), ("이 단편", "이 이야기")),
        (("не хочу читать {}",), (), ("этот рассказ",)),
        (("não quero ler {}",), (), ("este conto", "esse conto")),
        (("no quiero leer {}",), (), ("este cuento",)),
    )
    for pattern in patterns
    for kind, subjects in (("cover", covers), ("journal", stories))
    for subject in subjects
}


def declined_work(text: object) -> str | None:
    if type(text) is not str or not 0 < len(text) <= 96:
        return None
    line = text.strip(" ")
    return _DECLINED_WORK.get((line[:-1] if line.endswith(("!", "！", ".", "。")) else line).lower())


def decode(text: object, *, shown_cover: bool = False) -> tuple[str | None, tuple[str, str] | None]:
    """Recognize a complete request and its optional read scope in one pass."""
    if type(text) is not str or not 0 < len(text) <= 192:
        return None, None
    line = text.strip(" ")
    if not line:
        return None, None
    final = line[-1]
    phrase = (line[:-1] if final in "!?！？.。" else line).lower()
    if len(text) <= 96:
        if line.startswith("/"):
            return _COMMANDS.get(line), None
        if final not in "!！" and (recent := _RECENT.get(phrase.removeprefix("¿"))):
            return "read", recent
        intent = _PHRASES.get(phrase) or _cover_feedback(phrase, shown_cover=shown_cover)
    else:
        # A complete three-clause correction can exceed the ordinary limit
        # when a title reaction accompanies the layout and colour requests.
        intent = _cover_feedback(phrase, shown_cover=shown_cover, long_form=True)
    if (final in "?？" and intent not in TIMER_READ_INTENTS
            and intent not in ("read", "reaction", "hobby_book", "hobby_preferences")):
        return None, None
    return intent, None


def parse(text: object) -> str | None:
    return decode(text)[0]
