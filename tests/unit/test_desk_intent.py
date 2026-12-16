"""Desk intents match explicit chat turns, not mentions of an activity."""

import pytest

from main_logic.desk_intent import COVER_FEEDBACK, PREFERENCE_INTENTS, STUDIO_INTENTS, declined_work, decode, parse


@pytest.mark.parametrize("phrase, color", [
    ("这个标题笑死我了，但是字别挡住猫脸啊，下次弄个蓝色的", "blue"),
    ("這個標題笑死我了，但是字別擋住貓臉啊，下次弄個藍色的", "blue"),
    ("That title cracked me up, but keep the title off the cat's face and use orange next time.", "orange"),
    ("このタイトル笑った、でも文字で猫の顔を隠さないで、次は青にして", "blue"),
    ("이 제목 너무 웃겨, 근데 글자가 고양이 얼굴을 가리지 않게 해 줘, 다음 표지는 민트색으로 해 줘", "mint"),
    ("Название меня рассмешило, но не закрывай мордочку кота текстом, сделай следующую обложку синей", "blue"),
    ("Esse título me fez rir, mas não cubra o rosto do gato com o texto e use azul na próxima capa", "blue"),
    ("Qué risa el título, no tapes la cara del gato con el texto, usa azul para la próxima portada", "blue"),
    ("下次蓝色，字不要挡住猫脸", "blue"), ("标题别挡住猫脸，下一张封面用橙色吧", "orange"), ("下次用薄荷绿，文字别遮住猫脸。", "mint"),
    ("下一張用藍色，字不要擋住貓臉", "blue"),
    ("Use orange next time and keep the title off the cat's face.", "orange"),
    ("文字で猫の顔を隠さないで、次のカバーは青にして", "blue"),
    ("다음 표지는 민트색으로 해 줘, 글자가 고양이 얼굴을 가리지 않게 해 줘", "mint"),
    ("Сделай следующую обложку синей, не закрывай мордочку кота текстом", "blue"),
    ("Use laranja na próxima capa e não cubra o rosto do gato com o texto", "orange"),
    ("Usa verde menta para la próxima portada y no tapes la cara del gato con el texto", "mint"),
])
def test_next_cover_with_layout(phrase, color):
    assert parse(phrase) == f"feedback_{color}"


@pytest.mark.parametrize("phrase", [
    "这个标题笑死我了", "这个标题笑死我了，下次弄个蓝色的", "这个标题笑死我了，但是字别挡住猫脸啊",
    "这个标题笑死我了，但是字别挡住猫脸啊，下次弄个蓝色的？",
    "她说这个标题笑死我了，但是字别挡住猫脸啊，下次弄个蓝色的",
    "这个标题笑死我了，但是字别挡住猫脸啊，下次弄个蓝色的，再发给他",
    "这个标题笑死我了，但是字别挡住猫脸啊，下次别弄个蓝色的",
    "这个标题笑死我了，但是字别挡住猫脸啊，下次弄个蓝色的或橙色的",
    "这个标题笑死我了，keep the title off the cat's face and use blue next time",
    '“下次蓝色，字不要挡住猫脸”', "下次蓝色，字不要挡住猫脸？", "她说下次蓝色，字不要挡住猫脸",
    "下次蓝色，字不要挡住猫脸，然后发给别人", "不要下次蓝色，字不要挡住猫脸",
    "下次蓝色", "字不要挡住猫脸", "这次蓝色，字不要挡住猫脸", "下次蓝色或橙色，字不要挡住猫脸",
    "下次蓝色，字不要挡住猫脸，下一张再用橙色", "下次蓝色\n字不要挡住猫脸",
])
def test_no_partial_feedback(phrase):
    assert parse(phrase) is None


@pytest.mark.parametrize("text", [
    "陪我看视频吧", "陪我看影片吧", "Watch this video with me", "一緒に動画を見て",
    "나랑 영상 같이 봐 줘", "Посмотри со мной видео", "Assista a este vídeo comigo",
    "Mira este vídeo conmigo", "/neko watch",
])
def test_watch_invitation_does_not_launch_a_game(text):
    from main_logic.proactive_chat.mini_game_invite import _match_mini_game_invite_keyword

    assert parse(text) == "watch"
    assert _match_mini_game_invite_keyword(text) is None
    for decorated in (f'"{text}"', text + "?", text + "？", text + "\n", "不要" + text):
        assert parse(decorated) is None


@pytest.mark.parametrize("story,cover", [
    ("给我看看你最近写完的短篇", "给我看看你最近做好的歌单封面"),
    ("給我看看你最近寫完的短篇", "給我看看你最近做好的歌單封面"),
    ("show me your latest finished story", "show me your latest finished playlist cover"),
    ("最近書き上げた短編を見せて", "最近完成したプレイリストのカバーを見せて"),
    ("최근에 완성한 단편 소설 보여 줘", "최근에 완성한 플레이리스트 커버 보여 줘"),
    ("enséñame el último cuento que terminaste", "enséñame la última portada de lista de reproducción que terminaste"),
    ("me mostra o último conto que você terminou", "me mostra a última capa de playlist que você terminou"),
    ("покажи свой последний законченный рассказ", "покажи последнюю готовую обложку плейлиста"),
    ("/neko show journal", "/neko show cover"),
])
def test_specific_completed_works_are_not_a_recent_share(story, cover):
    for line, intent in ((story, "latest_journal"), (cover, "latest_cover")):
        assert parse(line) == intent
        for ordinary in (f"「{line}」", f"不要{line}", f"{line} 吗", f"{line}\n", f"{line}?"):
            assert parse(ordinary) is None
    assert parse("给我看看") == "show_recent"
    assert parse("/neko show") == "show_work"


@pytest.mark.parametrize("question", [
    "你刚才那句吐槽是什么意思？", "刚才那句吐槽是什么意思？",
    "你刚才那句吐槽什么意思？", "刚才那句吐槽什么意思？",
    "你剛才那句吐槽是什麼意思？", "剛才那句吐槽是什麼意思？",
    "你剛才那句吐槽什麼意思？", "剛才那句吐槽什麼意思？",
    "你刚才真信了？", "Did you really believe that?",
    "さっきの本当に信じたの？", "방금 진짜 믿었어?", "Ты правда в это поверила?",
    "你刚说什么？", "你剛說什麼？", "What did you say just now?", "今なんて言ったの？",
    "방금 뭐라고 했어?", "Что ты только что сказала?", "O que você acabou de dizer?", "¿Qué acabas de decir?",
    "Você acreditou mesmo nisso?", "¿De verdad te lo creíste?", "/neko replay",
])
def test_ask_about_a_recent_reaction(question):
    assert parse(question) == "reaction"
    for quoted in (f"「{question}」", question + "\n", f"他说{question}", f"{question} 还有"):
        assert parse(quoted) is None


@pytest.mark.parametrize("mode,invitation", [
    ("进入游戏模式", "陪我玩游戏吧"),
    ("進入遊戲模式", "陪我玩遊戲吧"),
    ("Switch to game mode", "Keep me company while I play"),
    ("ゲームモードに切り替えて", "ゲームに付き合って"),
    ("게임 모드로 바꿔 줘", "게임할 때 옆에 있어 줘"),
    ("Переключись в игровой режим", "Составь мне компанию в игре"),
    ("Mude para o modo de jogo", "Me faça companhia enquanto jogo"),
    ("Cambia al modo de juego", "Hazme compañía mientras juego"),
    ("/neko game", "/neko game together"),
])
def test_game_mode_is_distinct_from_inviting_and_launching(mode, invitation):
    from main_logic.proactive_chat.mini_game_invite import _match_mini_game_invite_keyword

    for text, intent in ((mode, "game"), (invitation, "game_together")):
        assert parse(text) == intent
        assert _match_mini_game_invite_keyword(text) is None
        if not text.startswith("/"):
            assert parse(text + "！") == intent
        for decorated in (f'"{text}"', text + "?", text + "？", text + "\n", "不要" + text, text + " 等一等"):
            assert parse(decorated) is None


@pytest.mark.parametrize(
    "work,leisure,read",
    [
        ("一起工作吧！", "进入休闲模式。", "你的作品进度怎么样了？"),
        ("進入工作模式", "進入休閒模式", "你的作品做到哪裡了？"),
        (
            "Let’s work together!",
            "Switch to leisure mode.",
            "How's your artwork coming along?",
        ),
        (
            "一緒に作業しよう。",
            "リラックスモードに切り替えて",
            "作品はどこまで進んだ？",
        ),
        ("같이 작업하자", "휴식 모드로 바꿔 줘", "네 작품은 얼마나 진행됐어?"),
        (
            "Давай поработаем вместе",
            "Переключись в режим отдыха",
            "Как продвигается твой творческий проект?",
        ),
        (
            "Vamos trabalhar juntos",
            "Mude para o modo de lazer",
            "Como está indo a sua criação?",
        ),
        ("Trabajemos juntos", "Cambia al modo de ocio", "¿Cómo va tu obra?"),
        ("/neko work", "/neko leisure", "/neko desk"),
        (" 进入工作模式 ", "结束一起工作", "你的作品做到哪了？"),
    ],
)
def test_explicit_turns(work, leisure, read):
    assert parse(work) == "work"
    assert parse(leisure) == "leisure"
    assert parse(read) == "read"
    for turn in (work, leisure, read):
        assert parse(f'"{turn}"') is None
        assert parse(turn + "\n") is None
        assert parse(turn + " " + turn) is None


@pytest.mark.parametrize("question", [
    "你的作品做完了吗？", "你的作品完成了吗？", "你的作品做到哪一步了？",
    "你的作品做完了嗎？", "你的作品完成了嗎？",
    "Have you finished your artwork?", "Is your artwork finished?",
    "作品はもう完成した？", "네 작품은 다 완성했어?", "Ты уже закончила свой творческий проект?",
    "Você já terminou a sua obra?", "¿Ya terminaste tu obra?", "Ya terminaste tu obra?",
])
def test_only_whole_questions_about_finishing_the_current_piece(question):
    assert parse(question) == "read"
    assert parse(f'"{question}"') is None
    assert parse(question + " " + question) is None


@pytest.mark.parametrize(
    "text",
    [
        None,
        1,
        {},
        ["一起工作吧"],
        b"/neko desk",
        "",
        "   ",
        " " * 1024 + "一起工作吧",
        "你在干嘛？",
        "在画画吗？",
        "今天工作好累",
        "我想一起工作",
        "作品",
        "作品进度",
        "“一起工作吧”",
        "我昨天说了「进入工作模式」",
        "他们说一起工作吧！",
        "歌词：一起工作吧",
        "别进入工作模式",
        "什么意思？", "什麼意思？", "那句吐槽什么意思？",
        "他刚才那句吐槽是什么意思？", "別解釋剛才那句吐槽什麼意思",
        "不要解释刚才那句吐槽是什么意思",
        "刚才那句吐槽什么意思，顺便读进度？",
        "剛才那句吐槽什麼意思？順便進入休閒模式",
        "如果进入工作模式",
        "进入工作模式？",
        "一起工作吧？！",
        "进入工作模式！今天要画画",
        "一起工作吧\n进入休闲模式",
        "一起工作吧\u200b",
        "不要進入休閒模式",
        "Switch to work mode?",
        "Do not switch to leisure mode.",
        "Let's work together...",
        "Suppose I say let's work together",
        "一緒に作業しようかな",
        "같이 작업하자고 했어",
        "Не переключись в режим отдыха",
        "Não mude para o modo de lazer",
        "Si digo cambia al modo de ocio",
        "/neko",
        "/neko work?",
        "> /neko desk",
        "/neko desk\r",
        "\n/neko work",
        "/neko  leisure",
        "/neko work later",
        "/neko desk!",
    ],
)
def test_unrelated_text_stays_ordinary_chat(text):
    assert parse(text) is None


@pytest.mark.parametrize(
    "turns",
    [
        (
            "/neko cover",
            "/neko journal",
            "/neko cover blue",
            "/neko cover orange",
            "/neko cover mint",
            "/neko cover clear",
            "/neko book",
        ),
        (
            "今天画张歌单封面吧",
            "今天写篇小故事吧",
            "这次的歌单封面用蓝色吧",
            "这次的歌单封面用橙色吧",
            "这次的歌单封面用薄荷绿吧",
            "这次的歌单封面颜色你定吧",
            "你的兴趣册怎么样了？",
        ),
        (
            "今天畫張歌單封面吧",
            "今天寫篇小故事吧",
            "這次的歌單封面用藍色吧",
            "這次的歌單封面用橘色吧",
            "這次的歌單封面用薄荷綠吧",
            "這次的歌單封面顏色你定吧",
            "你的興趣冊怎麼樣了？",
        ),
        (
            "Design a playlist cover today",
            "Write a short story today",
            "Use blue for this playlist cover",
            "Use orange for this playlist cover",
            "Use mint green for this playlist cover",
            "Pick the color for this playlist cover",
            "How is your hobby book coming along?",
        ),
        (
            "今日はプレイリストのジャケットを描いて",
            "今日は短い物語を書いて",
            "今回のプレイリストのジャケットは青にして",
            "今回のプレイリストのジャケットはオレンジ色にして",
            "今回のプレイリストのジャケットはミントグリーンにして",
            "今回のプレイリストのジャケットの色は任せるよ",
            "趣味ノートはどこまで進んだ？",
        ),
        (
            "오늘은 플레이리스트 표지를 그려 줘",
            "오늘은 짧은 이야기를 써 줘",
            "이번 플레이리스트 표지는 파란색으로 해 줘",
            "이번 플레이리스트 표지는 주황색으로 해 줘",
            "이번 플레이리스트 표지는 민트색으로 해 줘",
            "이번 플레이리스트 표지 색은 네가 골라 줘",
            "취미 노트는 얼마나 채웠어?",
        ),
        (
            "Нарисуй сегодня обложку для плейлиста",
            "Напиши сегодня короткий рассказ",
            "Сделай эту обложку плейлиста синей",
            "Сделай эту обложку плейлиста оранжевой",
            "Сделай эту обложку плейлиста мятного цвета",
            "Выбери сама цвет этой обложки плейлиста",
            "Как продвигается твой альбом увлечений?",
        ),
        (
            "Desenhe hoje uma capa para a playlist",
            "Escreva um conto hoje",
            "Use azul nesta capa da playlist",
            "Use laranja nesta capa da playlist",
            "Use verde-menta nesta capa da playlist",
            "Escolha a cor desta capa da playlist",
            "Como está indo o seu caderno de hobbies?",
        ),
        (
            "Diseña hoy una portada para la lista de reproducción",
            "Escribe un cuento hoy",
            "Usa azul para esta portada de la lista de reproducción",
            "Usa naranja para esta portada de la lista de reproducción",
            "Usa verde menta para esta portada de la lista de reproducción",
            "Elige tú el color de esta portada de la lista de reproducción",
            "¿Cómo va tu cuaderno de aficiones?",
        ),
    ],
    ids=["commands", "zh-CN", "zh-TW", "en", "ja", "ko", "ru", "pt", "es"],
)
def test_studio_turns_use_only_whole_requests(turns):
    expected = (
        "choose_cover", "choose_journal", "next_blue", "next_orange",
        "next_mint", "next_clear", "hobby_book",
    )
    assert STUDIO_INTENTS == {
        *expected, *PREFERENCE_INTENTS, "hobby_preferences", "reuse_cover", "clear_next_cover",
        "feedback_blue", "feedback_mint", "feedback_orange",
        "feedback_blue_gentle", "feedback_mint_gentle", "feedback_orange_gentle",
        "feedback_blue_playful", "feedback_mint_playful", "feedback_orange_playful",
    }
    for text, intent in zip(turns, expected, strict=True):
        assert parse(text) == intent
        assert parse(f" {text} ") == intent
        for decorated in (f"「{text}」", f'"{text}"', text + "\n", text + " 还有", "别" + text):
            assert parse(decorated) is None
        if text.startswith("/") or intent != "hobby_book":
            assert parse(text + "?") is None
            assert parse(text + "？") is None
        if text.startswith("/"):
            assert parse(text + "!") is None
        elif intent == "hobby_book":
            assert parse(text[:-1]) == intent
        else:
            assert parse(text + "！") == intent


@pytest.mark.parametrize(("shade", "color"), [("蓝色", "blue"), ("橙色", "orange"), ("薄荷绿", "mint")])
@pytest.mark.parametrize(("tone", "style"), [("温柔", "gentle"), ("俏皮", "playful")])
def test_qualified_feedback_keeps_both_scopes_and_requires_a_whole_request(shade, color, tone, style):
    correction = f"下次{shade}，字别挡猫脸"
    instruction = f"以后的歌单封面标题{tone}一点"
    text = f"{correction}，{instruction}"
    intent = f"feedback_{color}_{style}"
    assert parse(text) == intent
    assert COVER_FEEDBACK[intent] == (color, style)
    assert parse(f"「{text}」") is None
    assert parse(text + "？") is None
    assert parse(f"{correction}，这个标题笑死我了") == f"feedback_{color}"
    assert COVER_FEEDBACK[f"feedback_{color}"] == (color, None)


@pytest.mark.parametrize(
    "text",
    [
        "下次的歌单封面用蓝色吧",
        "下次的歌单封面颜色你定吧",
        "下一张歌单封面用薄荷绿吧",
        "下次的歌單封面用橘色吧",
        "这次的歌单封面不要用蓝色吧",
        "这次的歌单封面用橙色吧，还是蓝色？",
        "我说的是「今天写篇小故事吧」",
        "她问你的兴趣册怎么样了？",
        "Use blue for the next playlist cover",
        "次回のプレイリストのジャケットは青にして",
        "다음 플레이리스트 표지는 주황색으로 해 줘",
        "Сделай следующую обложку плейлиста синей",
        "Use azul na próxima capa da playlist",
        "Usa azul para la próxima portada de la lista de reproducción",
        "/neko cover next blue",
        "/neko  cover",
        "/neko cover clear blue",
        "/neko journal\n/neko book",
    ],
)
def test_studio_does_not_guess_what_to_change(text):
    assert parse(text) is None


@pytest.mark.parametrize("text", [
    "你最近画完的两张歌单封面配色一样吗？",
    "你最近畫完的兩張歌單封面配色一樣嗎？",
    "Did your last two finished playlist covers use the same colors?",
    "最近仕上げたプレイリストのカバー2枚の配色は同じ？",
    "최근에 완성한 플레이리스트 커버 두 장의 색 조합은 같아?",
    "Одинаковые ли цвета у твоих последних двух готовых обложек плейлистов?",
    "Suas duas últimas capas de playlist prontas têm as mesmas cores?",
    "¿Tus dos últimas portadas de playlist terminadas tienen los mismos colores?",
])
def test_pair_is_a_scoped_progress_read_only(text):
    assert parse(text) == "read"
    assert decode(text) == ("read", ("cover", "palette"))
    assert parse(f'"{text}"') is None
    assert parse(text + " /neko desk") is None


@pytest.mark.parametrize(("cover", "story"), [
    ("我不想看这张歌单封面了。", "这篇故事先不看了"),
    ("這張封面我不想看", "我不想看這個故事"),
    ("I don't want to see this cover.", "I don’t want to read this story."),
    ("このジャケットは見たくない", "この短編は読みたくない"),
    ("이 표지 보고 싶지 않아", "이 단편 읽고 싶지 않아"),
    ("Не хочу видеть эту обложку", "Не хочу читать этот рассказ"),
    ("Não quero ver essa capa", "Não quero ler esse conto"),
    ("No quiero ver esta portada", "No quiero leer este cuento"),
])
def test_work_decline_stays_a_chat_turn(cover, story):
    for text, kind in ((cover, "cover"), (story, "journal")):
        assert declined_work(text) == kind
        assert parse(text) is None
        assert declined_work(text + "?") is None
