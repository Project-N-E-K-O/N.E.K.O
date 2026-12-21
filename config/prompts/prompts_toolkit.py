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

"""The unified ``toolkit`` tool: description sections and result notes.

The description is assembled by ``main_logic.toolkit.registry`` from the
shared preamble plus one section per registered component, so a component
that is not registered contributes nothing. Every table carries all eight
prompt locales. The identifiers (``component``, ``action``, the component and
action names, the ``status`` codes) stay as they are in every language.
"""

from config.prompts._locale import normalize_prompt_locale

TOOLKIT_TOOL_NAME = "toolkit"

# Said once, before the component sections.
TOOLKIT_PREAMBLE = {
    "zh": "你自己就能办的事，component 和 action 一次填全。只在用户这一轮要你做时调用。",
    "zh-TW": "你自己就能辦的事，component 和 action 一次填全。只在使用者這一輪要你做時呼叫。",
    "en": "Things you can do yourself; give component and action in one call. Call it only when the user asks for it in this turn.",
    "ja": "あなた自身でできること。component と action を一度に指定する。ユーザーがこのターンで頼んだときだけ呼ぶ。",
    "ko": "네가 직접 할 수 있는 일. component와 action을 한 번에 채운다. 사용자가 이번 턴에 요청할 때만 호출한다.",
    "ru": "То, что ты можешь сделать ⟦сама|сам⟧; укажи component и action в одном вызове. Вызывай, только если пользователь просит об этом в этой реплике.",
    "es": "Cosas que puedes hacer tú ⟦misma|mismo⟧; indica component y action en una sola llamada. Llámala solo cuando el usuario lo pida en este turno.",
    "pt": "Coisas que você ⟦mesma|mesmo⟧ pode fazer; informe component e action numa só chamada. Chame apenas quando o usuário pedir neste turno.",
}

# One section per component, keyed by component name.
TOOLKIT_COMPONENT_SECTIONS = {
    "music": {
        "zh": (
            "music：play 点名放一首（填 song，知道歌手就填 artist；歌名歌手对得上才放，"
            "返回已交给播放器不等于已在放）；stop 停歌；status 只读当前播放和你的听歌表情，"
            "只在用户这句话谈到音乐或问你刚才的表情、动作时用，聊别的时回复里也别提歌。"
        ),
        "zh-TW": (
            "music：play 點名播一首（填 song，知道歌手就填 artist；歌名歌手對得上才播，"
            "回傳已交給播放器不等於已在播）；stop 停歌；status 唯讀目前播放和你的聽歌表情，"
            "只在使用者這句話談到音樂或問你剛才的表情、動作時用，聊別的時回覆裡也別提歌。"
        ),
        "en": (
            "music: play plays one named song (give song, and artist if known; it plays only when they match, "
            "and \"handed to the player\" does not mean it is playing yet); stop stops the music; status reads "
            "what is playing and your listening expression, only when the user's message is about music or asks "
            "about your recent expression or gestures; "
            "otherwise do not mention songs."
        ),
        "ja": (
            "music：play は指名した一曲を流す（song を必ず、分かれば artist も。曲名と歌手が一致したときだけ流し、"
            "プレイヤーに渡したは再生中という意味ではない）；stop は止める；status は再生中の曲とあなたの聴いている表情を"
            "読むだけで、ユーザーの発言が音楽の話か、さっきのあなたの表情や動きを聞いているときだけ使い、別の話題では曲に触れない。"
        ),
        "ko": (
            "music: play는 지정한 한 곡을 튼다(song 필수, 알면 artist도; 곡명과 가수가 맞을 때만 틀며 "
            "플레이어에 넘김은 재생 중이라는 뜻이 아님); stop은 멈춤; status는 지금 곡과 너의 감상 표정을 읽기만 하고, "
            "사용자 말이 음악 얘기이거나 방금 네 표정이나 동작을 물을 때만 쓰며 다른 주제면 곡을 언급하지 않는다."
        ),
        "ru": (
            "music: play включает одну названную песню (song обязательно, artist если знаешь; играет только при "
            "совпадении, «передано плееру» не значит, что уже играет); stop останавливает; status только читает, "
            "что играет, и твоё выражение при прослушивании, — только если пользователь говорит о музыке или "
            "спрашивает о твоём недавнем выражении или жестах; иначе "
            "не упоминай песни."
        ),
        "es": (
            "music: play pone una canción concreta (da song, y artist si lo sabes; solo suena si coinciden, y "
            "«entregada al reproductor» no significa que ya suene); stop la para; status solo lee lo que suena y "
            "tu expresión al escuchar, únicamente si el usuario habla de música o pregunta por tu expresión o gestos recientes; "
            "si no, no menciones canciones."
        ),
        "pt": (
            "music: play toca uma música específica (informe song, e artist se souber; só toca se coincidirem, e "
            "\"entregue ao player\" não quer dizer que já está tocando); stop para; status só lê o que está "
            "tocando e sua expressão ao ouvir, apenas quando o usuário fala de música ou pergunta pela sua expressão "
            "ou gestos recentes; senão, não mencione músicas."
        ),
    },
    "screen": {
        "zh": "screen：只读看屏幕/后台窗口（不依赖喵能力）。overview 取概览；window/region 看窗口或裁图。",
        "zh-TW": "screen：唯讀看螢幕/背景視窗（不依賴喵能力）。overview 取概覽；window/region 看視窗或裁圖。",
        "en": "screen: read-only view of screen/background windows (no NekoPower). overview gets view & windows; window/region follow up.",
        "ja": "screen：画面/背面窓を内蔵読取（にゃんパワー不要）。overviewで全体；window/regionで続行。",
        "ko": "screen: 화면·백그라운드 창 내장 읽기(냥파워 불필요). overview로 개요; window/region 후속 조회.",
        "ru": "screen: чтение экрана и фоновых окон (встроено, без NekoPower). overview — обзор и окна; window/region — далее.",
        "es": "screen: lectura de pantalla y ventanas en segundo plano (sin NekoPower). overview da vista y ventanas; window/region siguen.",
        "pt": "screen: leitura da tela e janelas em segundo plano (sem NekoPower). overview dá visão e janelas; window/region continuam.",
    },
}

# Descriptions of the parameters a registered action takes, keyed by
# parameter name. ``component`` and ``action`` carry only their enums.
TOOLKIT_PARAM_DESCRIPTIONS = {
    "song": {
        "zh": "歌名（play）", "zh-TW": "歌名（play）", "en": "Song title (play)", "ja": "曲名（play）",
        "ko": "곡명(play)", "ru": "Название песни (play)", "es": "Título (play)", "pt": "Título (play)",
    },
    "artist": {
        "zh": "歌手（play，可选）", "zh-TW": "歌手（play，可選）", "en": "Artist (play, optional)",
        "ja": "歌手（play、任意）", "ko": "가수(play, 선택)", "ru": "Исполнитель (play, необязательно)",
        "es": "Artista (play, opcional)", "pt": "Artista (play, opcional)",
    },
    "snapshot_id": {
        "zh": "上次ID（window/region）", "zh-TW": "上次ID（window/region）",
        "en": "Snapshot ID (window/region)", "ja": "画像ID（window/region）",
        "ko": "스냅샷 ID(window/region)", "ru": "ID снимка (window/region)",
        "es": "ID captura (window/region)", "pt": "ID captura (window/region)",
    },
    "window_id": {
        "zh": "窗口ID（window）", "zh-TW": "視窗ID（window）",
        "en": "Window ID (window)", "ja": "窓ID（window）",
        "ko": "창 ID(window)", "ru": "ID окна (window)",
        "es": "ID ventana (window)", "pt": "ID janela (window)",
    },
    "region": {
        "zh": "[左,上,右,下]0..1（region）", "zh-TW": "[左,上,右,下]0..1（region）",
        "en": "[l,t,r,b] 0..1 (region)", "ja": "[左,上,右,下]0..1（region）",
        "ko": "[좌,상,우,하]0..1(region)", "ru": "[l,t,r,b] 0..1 (region)",
        "es": "[l,t,r,b] 0..1 (region)", "pt": "[l,t,r,b] 0..1 (region)",
    },
}

# Model-facing notes beside each result ``status``. ``{name}`` / ``{artist}``
# are the track the player was handed; ``{actions}`` lists valid actions.
TOOLKIT_RESULT_NOTES = {
    "handed_to_player": {
        "zh": "已把《{name}》（{artist}）交给播放器。开没开播以播放器回执为准，别说已经在放。",
        "zh-TW": "已把《{name}》（{artist}）交給播放器。有沒有開播以播放器回報為準，別說已經在播。",
        "en": "Handed \"{name}\" by {artist} to the player. Whether it starts is up to the player's report; do not say it is playing.",
        "ja": "「{name}」（{artist}）をプレイヤーに渡した。再生が始まったかはプレイヤーの報告次第なので、もう流れているとは言わない。",
        "ko": "「{name}」({artist})을 플레이어에 넘겼다. 재생 시작 여부는 플레이어 보고에 따르니, 이미 나온다고 말하지 마라.",
        "ru": "«{name}» ({artist}) передана плееру. Начнётся ли она, покажет отчёт плеера; не говори, что уже играет.",
        "es": "«{name}» de {artist} entregada al reproductor. Si empieza o no lo dirá el reproductor; no digas que ya suena.",
        "pt": "\"{name}\" de {artist} entregue ao player. Se começa ou não, o player é quem informa; não diga que já está tocando.",
    },
    # The same, when neither the track nor the request names an artist.
    "handed_to_player_no_artist": {
        "zh": "已把《{name}》交给播放器。开没开播以播放器回执为准，别说已经在放。",
        "zh-TW": "已把《{name}》交給播放器。有沒有開播以播放器回報為準，別說已經在播。",
        "en": "Handed \"{name}\" to the player. Whether it starts is up to the player's report; do not say it is playing.",
        "ja": "「{name}」をプレイヤーに渡した。再生が始まったかはプレイヤーの報告次第なので、もう流れているとは言わない。",
        "ko": "「{name}」을 플레이어에 넘겼다. 재생 시작 여부는 플레이어 보고에 따르니, 이미 나온다고 말하지 마라.",
        "ru": "«{name}» передана плееру. Начнётся ли она, покажет отчёт плеера; не говори, что уже играет.",
        "es": "«{name}» entregada al reproductor. Si empieza o no lo dirá el reproductor; no digas que ya suena.",
        "pt": "\"{name}\" entregue ao player. Se começa ou não, o player é quem informa; não diga que já está tocando.",
    },
    "stopped": {
        "zh": "已让播放器停下。", "zh-TW": "已讓播放器停下。", "en": "Told the player to stop.",
        "ja": "プレイヤーに停止を伝えた。", "ko": "플레이어에 정지를 전달했다.", "ru": "Плееру передана команда остановиться.",
        "es": "Se pidió al reproductor que pare.", "pt": "O player recebeu o pedido de parar.",
    },
    # The stop still reached the page: a player that never reports (the
    # jukebox on its own player) may have been playing and is stopped too.
    "nothing_playing": {
        "zh": "已发出停止；这边没有正在放歌的记录。", "zh-TW": "已發出停止；這邊沒有正在播歌的紀錄。",
        "en": "Sent the stop; no song was known to be playing.",
        "ja": "停止を送った。再生中の曲は把握していなかった。", "ko": "정지를 보냈다. 재생 중으로 알려진 곡은 없었다.",
        "ru": "Команда остановки отправлена; сведений об играющей песне не было.",
        "es": "Se envió la orden de parar; no constaba ninguna canción sonando.",
        "pt": "O pedido de parar foi enviado; não havia registro de música tocando.",
    },
    "not_found": {
        "zh": "没找到歌名和歌手都对得上的歌，没有播放。",
        "zh-TW": "沒找到歌名和歌手都對得上的歌，沒有播放。",
        "en": "No song matching that title and artist was found; nothing was played.",
        "ja": "曲名と歌手が一致する曲が見つからず、再生していない。",
        "ko": "곡명과 가수가 맞는 곡을 찾지 못해 재생하지 않았다.",
        "ru": "Песня с таким названием и исполнителем не найдена; ничего не включено.",
        "es": "No se encontró una canción con ese título y artista; no se reprodujo nada.",
        "pt": "Nenhuma música com esse título e artista foi encontrada; nada foi tocado.",
    },
    "unavailable": {
        "zh": "音乐服务暂时用不了，没有播放。", "zh-TW": "音樂服務暫時無法使用，沒有播放。",
        "en": "The music service is unavailable right now; nothing was played.",
        "ja": "音楽サービスが今使えず、再生していない。", "ko": "음악 서비스를 지금 쓸 수 없어 재생하지 않았다.",
        "ru": "Музыкальный сервис сейчас недоступен; ничего не включено.",
        "es": "El servicio de música no está disponible ahora; no se reprodujo nada.",
        "pt": "O serviço de música está indisponível agora; nada foi tocado.",
    },
    "no_player": {
        "zh": "播放器没有连上，什么也没做。", "zh-TW": "播放器沒有連上，什麼也沒做。",
        "en": "The player is not connected; nothing was done.",
        "ja": "プレイヤーにつながっておらず、何もしていない。", "ko": "플레이어가 연결되어 있지 않아 아무것도 하지 않았다.",
        "ru": "Плеер не подключён; ничего не сделано.", "es": "El reproductor no está conectado; no se hizo nada.",
        "pt": "O player não está conectado; nada foi feito.",
    },
    "not_user_turn": {
        "zh": "只有用户在这一轮要你做时才能用，这次没有执行。",
        "zh-TW": "只有使用者在這一輪要你做時才能用，這次沒有執行。",
        "en": "Only usable when the user asks in this turn; nothing was done.",
        "ja": "ユーザーがこのターンで頼んだときだけ使える。今回は実行していない。",
        "ko": "사용자가 이번 턴에 요청할 때만 쓸 수 있다. 이번에는 실행하지 않았다.",
        "ru": "Можно только по просьбе пользователя в этой реплике; ничего не сделано.",
        "es": "Solo se puede usar cuando el usuario lo pide en este turno; no se hizo nada.",
        "pt": "Só pode ser usada quando o usuário pede neste turno; nada foi feito.",
    },
    "stale": {
        "zh": "用户已经说了新的话，这次没有执行。", "zh-TW": "使用者已經說了新的話，這次沒有執行。",
        "en": "The user has already said something new; nothing was done.",
        "ja": "ユーザーがもう新しく話したので、今回は実行していない。", "ko": "사용자가 이미 새로 말해서 이번에는 실행하지 않았다.",
        "ru": "Пользователь уже сказал что-то новое; ничего не сделано.",
        "es": "El usuario ya dijo algo nuevo; no se hizo nada.", "pt": "O usuário já disse algo novo; nada foi feito.",
    },
    "invalid_request": {
        "zh": "参数不对，没有执行。可用的组合：{actions}。",
        "zh-TW": "參數不對，沒有執行。可用的組合：{actions}。",
        "en": "Invalid arguments; nothing was done. Valid combinations: {actions}.",
        "ja": "引数が正しくなく、実行していない。使える組み合わせ：{actions}。",
        "ko": "인자가 올바르지 않아 실행하지 않았다. 가능한 조합: {actions}.",
        "ru": "Неверные аргументы; ничего не сделано. Допустимо: {actions}.",
        "es": "Argumentos no válidos; no se hizo nada. Combinaciones válidas: {actions}.",
        "pt": "Argumentos inválidos; nada foi feito. Combinações válidas: {actions}.",
    },
}


def toolkit_prompt_locale(language) -> str:
    """The dict key of ``language`` in the tables above."""
    return normalize_prompt_locale(language, simplified="zh")


# Notes with a variant for a value that came back empty: (status, value) -> variant.
_EMPTY_VALUE_VARIANTS = {("handed_to_player", "artist"): "handed_to_player_no_artist"}


def toolkit_result_note(status: str, language, **values) -> str:
    """The localized note for ``status``; "" for an unknown status."""
    for (variant_of, key), variant in _EMPTY_VALUE_VARIANTS.items():
        if status == variant_of and not str(values.get(key) or "").strip():
            status = variant
            break
    table = TOOLKIT_RESULT_NOTES.get(status)
    if not table:
        return ""
    template = table[toolkit_prompt_locale(language)]
    try:
        return template.format(**values)
    except (KeyError, IndexError):
        return template


# ---------------------------------------------------------------------------
# Post-turn check of what she can do herself (the "builtin" scope)
# ---------------------------------------------------------------------------

# Zero-token gate (``utils.turn_check.looks_like_builtin_request``): with
# NekoPower off, a turn whose words match none of these is never judged.
# Matched case-insensitively against the user's words and her reply. A cue
# that also fires on unrelated chat only costs one small-model call.
TOOLKIT_TURN_CHECK_CUES = {
    "zh": (
        r"(放|来)(一)?首|想听|放一下|换成|放(点|個|个)?(歌|音乐)|(放|播)不了|播放|听歌|首歌|歌曲|音乐|(停|关)(掉|一下)?(歌|音乐)|别放了|(换|切)(一)?首|什么歌",
    ),
    "zh-TW": (
        r"(播|放|來)(一)?首|想聽|(放|播)一下|換成|(放|播)(點|個)?(歌|音樂)|(放|播)不了|播放|聽歌|首歌|歌曲|音樂|(停|關)(掉|一下)?(歌|音樂)|別(放|播)了|換(一)?首|什麼歌",
    ),
    "en": (
        r"\b(songs?|music|tracks?|tunes?|playlist)\b",
        r"\bplay(s|ing)?\b",
        r"\bput on\b",
    ),
    "ja": (
        r"曲|音楽|歌|流して|かけて|聞かせて|聴かせて|再生|止めて",
    ),
    "ko": (
        r"노래|음악|곡|틀어|들려|재생|꺼\s?줘",
    ),
    "ru": (
        r"песн|музык|трек|включи|поставь|выключи|сыграй|игра(ет|ют)",
    ),
    "es": (
        r"canci[oó]n|m[uú]sica|\bpon(me|er)?\b|reproduc",
    ),
    "pt": (
        r"m[uú]sica|can[cç][aã]o|\btoca(r)?\b|\bp[oõ]e\b|reproduz",
    ),
}

# Who the follow-up notice is from, as her context shows it.
TOOLKIT_SOURCE_NAME = {
    "zh": "自己的工具", "zh-TW": "自己的工具", "en": "Own tools", "ja": "自分の道具",
    "ko": "내 도구", "ru": "Свои инструменты", "es": "Herramientas propias", "pt": "Ferramentas próprias",
}

# What wakes her after a turn the judge put in the "builtin" scope. She sees
# the conversation, so the request itself is not repeated here.
#   can_do:     she said she could not do it; she can.
#   not_called: she agreed to do it but called no tool.
#   not_done:   she said it was done, but no call of this turn did it.
TOOLKIT_FOLLOWUP_TEXTS = {
    "zh": {
        "can_do": "刚才用户要你办的事，你说做不到，其实你可以用 toolkit 工具自己办。现在就调用它去办，再自然地告诉用户。",
        "not_called": "刚才你答应了用户，但没有调用 toolkit 工具，这件事其实还没办。现在就调用它去办，再自然地告诉用户。",
        "not_done": "刚才你说事情已经办好了，但这一轮没有一次 toolkit 调用办成它。现在调用它去办；办不了就如实告诉用户。",
    },
    "zh-TW": {
        "can_do": "剛才使用者要你辦的事，你說做不到，其實你可以用 toolkit 工具自己辦。現在就呼叫它去辦，再自然地告訴使用者。",
        "not_called": "剛才你答應了使用者，但沒有呼叫 toolkit 工具，這件事其實還沒辦。現在就呼叫它去辦，再自然地告訴使用者。",
        "not_done": "剛才你說事情已經辦好了，但這一輪沒有一次 toolkit 呼叫辦成它。現在呼叫它去辦；辦不了就如實告訴使用者。",
    },
    "en": {
        "can_do": "You just told the user you could not do what they asked, but you can do it yourself with the toolkit tool. Call it now, then tell the user naturally.",
        "not_called": "You just agreed to the user's request but did not call the toolkit tool, so it has not been done. Call it now, then tell the user naturally.",
        "not_done": "You just said it was done, but no toolkit call in that turn did it. Call it now; if it cannot be done, tell the user honestly.",
    },
    "ja": {
        "can_do": "さっきユーザーに頼まれたことを「できない」と言ったけど、実は toolkit ツールで自分でできる。今すぐ呼び出してやって、自然にユーザーに伝えて。",
        "not_called": "さっきユーザーの頼みを引き受けたけど、toolkit ツールを呼んでいないので、まだやっていない。今すぐ呼び出してやって、自然にユーザーに伝えて。",
        "not_done": "さっき「済んだ」と言ったけど、そのターンの toolkit 呼び出しでは済んでいない。今呼び出してやって。できなければ正直にユーザーに伝えて。",
    },
    "ko": {
        "can_do": "방금 사용자가 부탁한 일을 못 한다고 했지만, 사실 toolkit 도구로 직접 할 수 있어. 지금 바로 호출해서 하고, 자연스럽게 사용자에게 알려 줘.",
        "not_called": "방금 사용자의 부탁을 들어주겠다고 했지만 toolkit 도구를 호출하지 않아서 아직 안 됐어. 지금 바로 호출해서 하고, 자연스럽게 사용자에게 알려 줘.",
        "not_done": "방금 다 했다고 했지만, 그 턴의 toolkit 호출로는 되지 않았어. 지금 호출해서 하고, 안 되면 사용자에게 솔직하게 말해 줘.",
    },
    "ru": {
        "can_do": "Ты только что ⟦сказала|сказал⟧ пользователю, что не можешь выполнить его просьбу, но можешь сделать это ⟦сама|сам⟧ через инструмент toolkit. Вызови его сейчас и естественно сообщи пользователю.",
        "not_called": "Ты ⟦согласилась|согласился⟧ выполнить просьбу пользователя, но не ⟦вызвала|вызвал⟧ инструмент toolkit, так что ничего не сделано. Вызови его сейчас и естественно сообщи пользователю.",
        "not_done": "Ты ⟦сказала|сказал⟧, что всё сделано, но ни один вызов toolkit в той реплике этого не сделал. Вызови его сейчас; если не получится, честно скажи пользователю.",
    },
    "es": {
        "can_do": "Acabas de decirle al usuario que no podías hacer lo que pidió, pero puedes hacerlo tú ⟦misma|mismo⟧ con la herramienta toolkit. Llámala ahora y díselo al usuario con naturalidad.",
        "not_called": "Aceptaste lo que pidió el usuario pero no llamaste a la herramienta toolkit, así que no se ha hecho. Llámala ahora y díselo al usuario con naturalidad.",
        "not_done": "Dijiste que ya estaba hecho, pero ninguna llamada a toolkit en ese turno lo hizo. Llámala ahora; si no se puede, díselo al usuario con sinceridad.",
    },
    "pt": {
        "can_do": "Você acabou de dizer ao usuário que não podia fazer o que ele pediu, mas pode fazer isso ⟦sozinha|sozinho⟧ com a ferramenta toolkit. Chame-a agora e conte ao usuário com naturalidade.",
        "not_called": "Você aceitou o pedido do usuário mas não chamou a ferramenta toolkit, então nada foi feito. Chame-a agora e conte ao usuário com naturalidade.",
        "not_done": "Você disse que já estava feito, mas nenhuma chamada do toolkit naquele turno fez isso. Chame-a agora; se não der, diga ao usuário com sinceridade.",
    },
}
