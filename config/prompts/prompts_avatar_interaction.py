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

"""
Avatar-interaction prompt templates and payload normalizers.

Used when the frontend reports a tool-based avatar interaction
(lollipop / fist / hammer / rps, plus "tap" for plain clicks on the model)
— these helpers validate the payload,
localize event facts, and compose the model instruction + memory note
that drive the runtime reaction.
"""

from __future__ import annotations

import json
import re

# Why config._runtime: ``config`` (L0) must not import from ``utils`` (L1) —
# enforced by scripts/check_module_layering.py. Higher layers register the
# concrete language/tokenize helpers at app startup; we read them via
# resolvers that fall back gracefully when nothing is bound.
from config._runtime import (
    resolve_global_language,
    truncate_to_tokens,
)
from config.prompts._locale import normalize_prompt_locale
from config.prompts.avatar_interaction_contract import (
    AVATAR_INTERACTION_ROUND_GESTURES as _AVATAR_INTERACTION_ROUND_GESTURES,
    normalize_avatar_interaction_intensity as _normalize_avatar_interaction_intensity,
    resolve_avatar_interaction_round_result as _resolve_avatar_interaction_round_result,
    LOCAL_AVATAR_TOOL_ID_PATTERN as _LOCAL_AVATAR_TOOL_ID_PATTERN,
)


_LOCAL_AVATAR_TOOL_MEMORY_TEMPLATES = {
    "zh": "[{master}用自定义道具“{name}”与你互动]",
    "zh-TW": "[{master}用自訂道具「{name}」與你互動]",
    "en": "[{master} interacted with you using the custom tool “{name}”]",
    "ja": "[{master}がカスタム道具「{name}」であなたと交流した]",
    "ko": "[{master}이 사용자 지정 도구 “{name}”로 너와 상호작용했다]",
    "ru": "[{master} взаимодействовал с тобой пользовательским предметом «{name}»]",
    "es": "[{master} interactuó contigo usando la herramienta personalizada «{name}»]",
    "pt": "[{master} interagiu com você usando a ferramenta personalizada “{name}”]",
}

# TODO: Restore distinct body-part wording only after touch-zone detection is
# reliable across model types, poses, and framing. The current bounds-ratio
# heuristic can misidentify parts, so prompts and memory notes use action facts
# only, without body-part descriptions or redundant generic contact sentences.
# Keep touch_zone detection and contract validation unchanged for future use.
# Follow-up: https://github.com/Project-N-E-K-O/N.E.K.O/issues/3512
_AVATAR_INTERACTION_REACTION_PROFILES = {
    "zh": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor}刚刚把棒棒糖递到你嘴边，你吃了第一口。",
                },
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor}刚刚又把同一支棒棒糖递到你嘴边，你吃了第二口。",
                },
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor}刚刚把棒棒糖一口接一口递到你嘴边，你连续吃了几口。",
                },
                "burst": {
                    "reaction_focus": "{actor}刚刚短时间内连续把棒棒糖递到你嘴边，你吃了好几口。",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor}刚刚用猫爪轻轻碰了你一下。",
                },
                "rapid": {
                    "reaction_focus": "{actor}刚刚用猫爪连续轻轻碰了你几下。",
                },
                "reward_drop": {
                    "reaction_focus": "{actor}刚刚用猫爪轻轻碰你时掉出了奖励。",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor}刚刚用猫爪连续轻轻碰了你几下时掉出了奖励。",
                },
            },
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor}刚刚用锤子敲中了你一次。",
                },
                "rapid": {
                    "reaction_focus": "{actor}刚刚短时间内又用锤子敲中了你一次。",
                },
                "burst": {
                    "reaction_focus": "{actor}刚刚用锤子连续快速敲中了你好几次。",
                },
                "easter_egg": {
                    "reaction_focus": "{actor}刚刚用放大彩蛋锤敲中了你一次。",
                },
            },
        },
    },
    "en": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor} just brought the lollipop to your mouth, and you took the first bite.",
                },
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor} just brought the same lollipop to your mouth again, and you took a second bite.",
                },
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor} just kept bringing the lollipop to your mouth, and you took several bites in a row.",
                },
                "burst": {
                    "reaction_focus": "{actor} just brought the lollipop to your mouth several times in quick succession, and you took several bites.",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor} just lightly touched you once with the cat paw.",
                },
                "rapid": {
                    "reaction_focus": "{actor} just lightly touched you several times with the cat paw.",
                },
                "reward_drop": {
                    "reaction_focus": "{actor} just lightly touched you with the cat paw, and a reward dropped.",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor} just lightly touched you several times with the cat paw, and a reward dropped.",
                },
            },
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor} just hit you once with the hammer.",
                },
                "rapid": {
                    "reaction_focus": "{actor} just hit you again with the hammer within a short time.",
                },
                "burst": {
                    "reaction_focus": "{actor} just hit you several times quickly with the hammer.",
                },
                "easter_egg": {
                    "reaction_focus": "{actor} just hit you once with the enlarged easter-egg hammer.",
                },
            },
        },
    },
    "zh-TW": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor}剛剛把棒棒糖遞到你嘴邊，你吃了第一口。",
                },
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor}剛剛又把同一支棒棒糖遞到你嘴邊，你吃了第二口。",
                },
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor}剛剛把棒棒糖一口接一口遞到你嘴邊，你連續吃了幾口。",
                },
                "burst": {
                    "reaction_focus": "{actor}剛剛短時間內連續把棒棒糖遞到你嘴邊，你吃了好幾口。",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor}剛剛用貓爪輕輕碰了你一下。",
                },
                "rapid": {
                    "reaction_focus": "{actor}剛剛用貓爪連續輕輕碰了你幾下。",
                },
                "reward_drop": {
                    "reaction_focus": "{actor}剛剛用貓爪輕輕碰你時掉出了獎勵。",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor}剛剛用貓爪連續輕輕碰了你幾下時掉出了獎勵。",
                },
            },
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor}剛剛用槌子敲中了你一次。",
                },
                "rapid": {
                    "reaction_focus": "{actor}剛剛短時間內又用槌子敲中了你一次。",
                },
                "burst": {
                    "reaction_focus": "{actor}剛剛用槌子連續快速敲中了你好幾次。",
                },
                "easter_egg": {
                    "reaction_focus": "{actor}剛剛用放大彩蛋槌敲中了你一次。",
                },
            },
        },
    },
    "ja": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor}が今、ペロペロキャンディをあなたの口元に差し出し、あなたが最初の一口を食べた。",
                },
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor}が今、同じペロペロキャンディをもう一度あなたの口元に差し出し、あなたが二口目を食べた。",
                },
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor}が今、ペロペロキャンディを続けてあなたの口元に差し出し、あなたが何口か続けて食べている。",
                },
                "burst": {
                    "reaction_focus": "{actor}が今、短い間にペロペロキャンディを何度もあなたの口元に差し出し、あなたが何口も食べた。",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor}が今、猫の肉球で一度だけ軽く触れた。",
                },
                "rapid": {
                    "reaction_focus": "{actor}が今、猫の肉球で何度か続けて軽く触れた。",
                },
                "reward_drop": {
                    "reaction_focus": "{actor}が今、猫の肉球で軽く触れた時に報酬が落ちた。",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor}が今、猫の肉球で何度か続けて軽く触れた時に報酬が落ちた。",
                },
            },
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor}が今、ハンマーで一度当てた。",
                },
                "rapid": {
                    "reaction_focus": "{actor}が今、短時間でもう一度ハンマーを当てた。",
                },
                "burst": {
                    "reaction_focus": "{actor}が今、ハンマーを何度も続けて当てた。",
                },
                "easter_egg": {
                    "reaction_focus": "{actor}が今、拡大イースターエッグのハンマーを一度当てた。",
                },
            },
        },
    },
    "ko": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor} 방금 막대사탕을 네 입가에 내밀었고, 너는 첫 한입을 먹었다.",
                },
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor} 방금 같은 막대사탕을 다시 네 입가에 내밀었고, 너는 두 번째 한입을 먹었다.",
                },
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor} 방금 막대사탕을 한입씩 계속 네 입가에 내밀었고, 너는 몇 입 연달아 먹었다.",
                },
                "burst": {
                    "reaction_focus": "{actor} 방금 짧은 시간 안에 막대사탕을 여러 번 네 입가에 내밀었고, 너는 여러 입 빠르게 먹었다.",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor} 방금 고양이 발로 한 번 가볍게 건드렸다.",
                },
                "rapid": {
                    "reaction_focus": "{actor} 방금 고양이 발로 여러 번 가볍게 건드렸다.",
                },
                "reward_drop": {
                    "reaction_focus": "{actor} 방금 고양이 발로 가볍게 건드렸을 때 보상이 떨어졌다.",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor} 방금 고양이 발로 여러 번 가볍게 건드렸을 때 보상이 떨어졌다.",
                },
            },
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor} 방금 망치로 한 번 맞혔다.",
                },
                "rapid": {
                    "reaction_focus": "{actor} 방금 짧은 시간 안에 망치로 다시 한 번 맞혔다.",
                },
                "burst": {
                    "reaction_focus": "{actor} 방금 망치로 여러 번 빠르게 맞혔다.",
                },
                "easter_egg": {
                    "reaction_focus": "{actor} 방금 확대 이스터에그 망치로 한 번 맞혔다.",
                },
            },
        },
    },
    "ru": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor} подносит леденец к твоему рту, и ты съедаешь первый кусочек.",
                },
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor} снова подносит тот же леденец к твоему рту, и ты съедаешь второй кусочек.",
                },
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor} продолжает подносить леденец к твоему рту, и ты съедаешь несколько кусочков подряд.",
                },
                "burst": {
                    "reaction_focus": "{actor} быстро несколько раз подносит леденец к твоему рту, и ты съедаешь несколько кусочков.",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor} только что один раз легко коснулся тебя кошачьей лапкой.",
                },
                "rapid": {
                    "reaction_focus": "{actor} только что несколько раз легко коснулся тебя кошачьей лапкой.",
                },
                "reward_drop": {
                    "reaction_focus": "{actor} только что легко коснулся тебя кошачьей лапкой, и выпала награда.",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor} только что несколько раз легко коснулся тебя кошачьей лапкой, и выпала награда.",
                },
            },
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor} только что один раз попал по тебе молотком.",
                },
                "rapid": {
                    "reaction_focus": "{actor} только что снова попал по тебе молотком за короткое время.",
                },
                "burst": {
                    "reaction_focus": "{actor} только что быстро попал по тебе молотком несколько раз подряд.",
                },
                "easter_egg": {
                    "reaction_focus": "{actor} только что один раз попал по тебе увеличенным пасхальным молотком.",
                },
            },
        },
    },
    "es": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor} acaba de acercarte la piruleta a la boca, y diste el primer bocado.",
                }
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor} acaba de acercarte otra vez la misma piruleta a la boca, y diste un segundo bocado.",
                }
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor} acaba de acercarte la piruleta a la boca varias veces seguidas, y diste varios bocados.",
                },
                "burst": {
                    "reaction_focus": "{actor} acaba de acercarte la piruleta a la boca varias veces en poco tiempo, y diste varios bocados rápidos.",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor} acaba de tocarte una vez con la patita de gato.",
                },
                "rapid": {
                    "reaction_focus": "{actor} acaba de tocarte varias veces con la patita de gato.",
                },
                "reward_drop": {
                    "reaction_focus": "{actor} acaba de tocarte con la patita de gato y cayó una recompensa.",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor} acaba de tocarte varias veces con la patita de gato y cayó una recompensa.",
                },
            }
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor} acaba de golpearte una vez con el martillo.",
                },
                "rapid": {
                    "reaction_focus": "{actor} acaba de volver a golpearte con el martillo en poco tiempo.",
                },
                "burst": {
                    "reaction_focus": "{actor} acaba de golpearte varias veces rápido con el martillo.",
                },
                "easter_egg": {
                    "reaction_focus": "{actor} acaba de golpearte una vez con el martillo easter egg ampliado.",
                },
            }
        },
    },
    "pt": {
        "lollipop": {
            "offer": {
                "normal": {
                    "reaction_focus": "{actor} acabou de aproximar o pirulito da sua boca, e você deu a primeira mordida.",
                }
            },
            "tease": {
                "normal": {
                    "reaction_focus": "{actor} acabou de aproximar o mesmo pirulito da sua boca outra vez, e você deu uma segunda mordida.",
                }
            },
            "tap_soft": {
                "rapid": {
                    "reaction_focus": "{actor} acabou de aproximar o pirulito da sua boca várias vezes seguidas, e você deu várias mordidas.",
                },
                "burst": {
                    "reaction_focus": "{actor} acabou de aproximar o pirulito da sua boca várias vezes em pouco tempo, e você deu várias mordidas rápidas.",
                },
            },
        },
        "fist": {
            "poke": {
                "normal": {
                    "reaction_focus": "{actor} acabou de tocar em você uma vez com a patinha de gato.",
                },
                "rapid": {
                    "reaction_focus": "{actor} acabou de tocar em você várias vezes com a patinha de gato.",
                },
                "reward_drop": {
                    "reaction_focus": "{actor} acabou de tocar em você com a patinha de gato e caiu uma recompensa.",
                },
                "reward_drop_rapid": {
                    "reaction_focus": "{actor} acabou de tocar em você várias vezes com a patinha de gato e caiu uma recompensa.",
                },
            }
        },
        "hammer": {
            "bonk": {
                "normal": {
                    "reaction_focus": "{actor} acabou de bater em você uma vez com o martelo.",
                },
                "rapid": {
                    "reaction_focus": "{actor} acabou de bater em você de novo com o martelo em pouco tempo.",
                },
                "burst": {
                    "reaction_focus": "{actor} acabou de bater em você várias vezes rapidamente com o martelo.",
                },
                "easter_egg": {
                    "reaction_focus": "{actor} acabou de bater em você uma vez com o martelo easter egg ampliado.",
                },
            }
        },
    },
}


# RPS uses the same direct-event prompt responsibility as the other avatar tools:
# preserve the already-validated interaction facts and let the current persona,
# relationship, and conversation context determine the natural reaction.
_AVATAR_INTERACTION_RPS_PROMPT_PROFILES = {
    "zh": {
        "template": "{actor}刚刚和{avatar}玩了一局猜拳。{actor}出{user_gesture}，{avatar}出{avatar_gesture}，本局{result}。请结合当前人格、关系和对话语境，像刚玩完这一局一样自然接话，不必先复述胜负。",
        "gestures": {"rock": "石头", "scissors": "剪刀", "paper": "布"},
        "results": {
            "user_win": "{actor}赢、{avatar}输",
            "avatar_win": "{avatar}赢、{actor}输",
            "draw": "平手",
        },
    },
    "zh-TW": {
        "template": "{actor}剛剛和{avatar}玩了一局猜拳。{actor}出{user_gesture}，{avatar}出{avatar_gesture}，這局{result}。請結合目前的人格、關係和對話脈絡，像剛玩完這一局一樣自然接話，不必先重述勝負。",
        "gestures": {"rock": "石頭", "scissors": "剪刀", "paper": "布"},
        "results": {
            "user_win": "{actor}贏、{avatar}輸",
            "avatar_win": "{avatar}贏、{actor}輸",
            "draw": "平手",
        },
    },
    "en": {
        "template": "{actor} and {avatar} just played a round of rock-paper-scissors. {actor} chose {user_gesture}, {avatar} chose {avatar_gesture}, and {result}. Respond naturally as if the round had just ended, in keeping with the current personality, relationship, and conversation context, without first restating the outcome.",
        "gestures": {"rock": "rock", "scissors": "scissors", "paper": "paper"},
        "results": {
            "user_win": "{actor} won while {avatar} lost",
            "avatar_win": "{avatar} won while {actor} lost",
            "draw": "the round was a draw",
        },
    },
    "ja": {
        "template": "{actor}と{avatar}が今、じゃんけんを一回しました。{actor}は{user_gesture}を、{avatar}は{avatar_gesture}を出し、{result}。現在の人格、関係、会話の流れを保ち、じゃんけんを終えた直後のように自然に言葉を返してください。最初に勝敗を言い直す必要はありません。",
        "gestures": {"rock": "グー", "scissors": "チョキ", "paper": "パー"},
        "results": {
            "user_win": "{actor}の勝ち、{avatar}の負けでした",
            "avatar_win": "{avatar}の勝ち、{actor}の負けでした",
            "draw": "あいこでした",
        },
    },
    "ko": {
        "template": "방금 {actor} 낸 손은 {user_gesture}, {avatar}의 손은 {avatar_gesture}로 가위바위보 한 판이 끝났고, {result}. 현재 성격과 관계, 대화 맥락을 이어 방금 판을 마친 것처럼 자연스럽게 말해라. 먼저 승패를 되풀이할 필요는 없다.",
        "gestures": {"rock": "바위", "scissors": "가위", "paper": "보"},
        "results": {
            "user_win": "{avatar}는 이번 판에서 졌다",
            "avatar_win": "{avatar}는 이번 판에서 이겼다",
            "draw": "이번 판은 비겼다",
        },
    },
    "ru": {
        "template": "{actor} и {avatar} только что сыграли один раунд в «камень, ножницы, бумага». Ход {actor}: {user_gesture}; ход {avatar}: {avatar_gesture}; {result}. Сохраняя нынешний характер, отношения и контекст разговора, ответь естественно, как сразу после раунда. Не нужно сначала повторять его исход.",
        "gestures": {"rock": "камень", "scissors": "ножницы", "paper": "бумага"},
        "results": {
            "user_win": "победитель — {actor}, проигравшая сторона — {avatar}",
            "avatar_win": "победитель — {avatar}, проигравшая сторона — {actor}",
            "draw": "получилась ничья",
        },
    },
    "es": {
        "template": "{actor} y {avatar} acaban de jugar una ronda de piedra, papel o tijera. {actor} sacó {user_gesture} y {avatar} sacó {avatar_gesture}; {result}. Mantén la personalidad, la relación y el contexto de la conversación actuales, y responde con naturalidad como justo después de la ronda, sin empezar por repetir el resultado.",
        "gestures": {"rock": "piedra", "scissors": "tijera", "paper": "papel"},
        "results": {
            "user_win": "ganó {actor} y perdió {avatar}",
            "avatar_win": "ganó {avatar} y perdió {actor}",
            "draw": "la ronda terminó en empate",
        },
    },
    "pt": {
        "template": "{actor} e {avatar} acabaram de jogar uma rodada de pedra, papel e tesoura. {actor} jogou {user_gesture} e {avatar} jogou {avatar_gesture}; {result}. Mantenha a personalidade, a relação e o contexto atuais da conversa, e responda naturalmente como logo após a rodada, sem começar repetindo o resultado.",
        "gestures": {"rock": "pedra", "scissors": "tesoura", "paper": "papel"},
        "results": {
            "user_win": "{actor} venceu e {avatar} perdeu",
            "avatar_win": "{avatar} venceu e {actor} perdeu",
            "draw": "a rodada terminou empatada",
        },
    },
}


def _require_rps_round_facts(payload: dict) -> tuple[str, str, str]:
    user_gesture = str(payload.get("user_gesture") or "").strip().lower()
    avatar_gesture = str(payload.get("avatar_gesture") or "").strip().lower()
    round_result = str(payload.get("round_result") or "").strip().lower()
    expected_result = _resolve_avatar_interaction_round_result(
        user_gesture, avatar_gesture
    )
    if (
        user_gesture not in _AVATAR_INTERACTION_ROUND_GESTURES
        or avatar_gesture not in _AVATAR_INTERACTION_ROUND_GESTURES
        or not expected_result
        or round_result != expected_result
    ):
        raise ValueError("Invalid rps round facts")
    return user_gesture, avatar_gesture, round_result


def _require_avatar_interaction_facts(tool_id: str, action_id: str, payload: dict) -> str:
    intensity = _normalize_avatar_interaction_intensity(
        tool_id, action_id, payload.get("intensity")
    )
    if intensity is None:
        raise ValueError(
            f"Invalid avatar interaction intensity for {tool_id}/{action_id}"
        )
    if tool_id == "hammer" and (payload.get("easter_egg") is True) != (
        intensity == "easter_egg"
    ):
        raise ValueError("Hammer easter_egg flag must match intensity")
    return intensity


# In memory-note templates, refer to people only with the {master} placeholder; _build_avatar_interaction_memory_meta
# expands it during formatting to the caller-provided master_name. Do not put literal forms such as "主人 / Your master /
# ご主人さま / 주인 / Хозяин" in templates; this is a core project value that opposes objectifying AI.
# tests/unit/test_avatar_interaction_memory_contract.py already guards against forbidden terms.
_AVATAR_INTERACTION_MEMORY_NOTE_TEMPLATES = {
    "zh": {
        "lollipop": {
            "offer": "[{master}喂了你一口棒棒糖]",
            "tease": "[{master}又喂了你一口棒棒糖]",
            "tap_soft": "[{master}连续拿棒棒糖喂你]",
        },
        "fist": {
            "poke": "[{master}用猫爪轻轻碰了你]",
            "rapid": "[{master}用猫爪连续轻轻碰了你几下]",
        },
        "hammer": {
            "bonk": "[{master}用锤子敲了你一下]",
            "rapid": "[{master}连续用锤子敲了你好几下]",
            "easter_egg": "[{master}用放大彩蛋锤敲了你一下]",
        },
        "rps": {
            "user_win": "[和{master}猜拳，输了]",
            "avatar_win": "[和{master}猜拳，赢了]",
            "draw": "[和{master}猜拳，平手]",
        },
    },
    "en": {
        "lollipop": {
            "offer": "[{master} fed you a bite of lollipop]",
            "tease": "[{master} fed you another bite of lollipop]",
            "tap_soft": "[{master} kept feeding you the lollipop]",
        },
        "fist": {
            "poke": "[{master} lightly touched you with the cat paw]",
            "rapid": "[{master} lightly touched you several times with the cat paw]",
        },
        "hammer": {
            "bonk": "[{master} bonked you once with a hammer]",
            "rapid": "[{master} bonked you several times with a hammer]",
            "easter_egg": "[{master} hit you once with the enlarged easter-egg hammer]",
        },
        "rps": {
            "user_win": "[Lost to {master} at rock-paper-scissors]",
            "avatar_win": "[Beat {master} at rock-paper-scissors]",
            "draw": "[Drew with {master} at rock-paper-scissors]",
        },
    },
    "zh-TW": {
        "lollipop": {
            "offer": "[{master}餵了你一口棒棒糖]",
            "tease": "[{master}又餵了你一口棒棒糖]",
            "tap_soft": "[{master}連續拿棒棒糖餵你]",
        },
        "fist": {
            "poke": "[{master}用貓爪輕輕碰了你]",
            "rapid": "[{master}用貓爪連續輕輕碰了你幾下]",
        },
        "hammer": {
            "bonk": "[{master}用槌子敲了你一下]",
            "rapid": "[{master}連續用槌子敲了你好幾下]",
            "easter_egg": "[{master}用放大彩蛋槌敲了你一下]",
        },
        "rps": {
            "user_win": "[和{master}猜拳，輸了]",
            "avatar_win": "[和{master}猜拳，贏了]",
            "draw": "[和{master}猜拳，平手]",
        },
    },
    "ja": {
        "lollipop": {
            "offer": "[{master}があなたにペロペロキャンディをひとくち食べさせた]",
            "tease": "[{master}があなたにもうひとくちペロペロキャンディを食べさせた]",
            "tap_soft": "[{master}がペロペロキャンディを続けて食べさせた]",
        },
        "fist": {
            "poke": "[{master}が猫の手であなたにそっと触れた]",
            "rapid": "[{master}が猫の手であなたに続けて軽く触れた]",
        },
        "hammer": {
            "bonk": "[{master}がハンマーであなたを一度叩いた]",
            "rapid": "[{master}がハンマーであなたを何度か続けて叩いた]",
            "easter_egg": "[{master}が拡大イースターエッグのハンマーであなたを一度叩いた]",
        },
        "rps": {
            "user_win": "[{master}とのじゃんけんに負けた]",
            "avatar_win": "[{master}とのじゃんけんに勝った]",
            "draw": "[{master}とのじゃんけんはあいこだった]",
        },
    },
    "ko": {
        # The Korean subject particle 이/가 depends on the final syllable of a name; master_name is arbitrary
        # text (it may be Chinese, English, or digits), so gender/coda cannot be determined statically. Use "이" consistently in this file. memory_note is
        # an event log read by an LLM, not user-facing text; the LLM can understand minor grammatical flaws.
        "lollipop": {
            "offer": "[{master}이 너에게 막대사탕을 한입 먹여 줬다]",
            "tease": "[{master}이 너에게 막대사탕을 한입 더 먹여 줬다]",
            "tap_soft": "[{master}이 막대사탕을 계속 먹여 줬다]",
        },
        "fist": {
            "poke": "[{master}이 고양이 발로 너를 살짝 건드렸다]",
            "rapid": "[{master}이 고양이 발로 너를 여러 번 연달아 건드렸다]",
        },
        "hammer": {
            "bonk": "[{master}이 망치로 너를 한 번 쳤다]",
            "rapid": "[{master}이 망치로 너를 여러 번 연달아 쳤다]",
            "easter_egg": "[{master}이 확대 이스터에그 망치로 너를 한 번 쳤다]",
        },
        "rps": {
            "user_win": "[{master} 상대 가위바위보에서 짐]",
            "avatar_win": "[{master} 상대 가위바위보에서 이김]",
            "draw": "[{master} 상대 가위바위보에서 비김]",
        },
    },
    "ru": {
        # Russian past tense varies by the subject's gender (дал / дала). master_name is arbitrary, so gender cannot be determined
        # statically; use the masculine default throughout this file. As above, minor grammar flaws are acceptable in an LLM-facing event log.
        "lollipop": {
            "offer": "[{master} дал тебе кусочек леденца]",
            "tease": "[{master} дал тебе ещё кусочек леденца]",
            "tap_soft": "[{master} продолжал кормить тебя леденцом]",
        },
        "fist": {
            "poke": "[{master} слегка коснулся тебя кошачьей лапкой]",
            "rapid": "[{master} несколько раз подряд слегка коснулся тебя кошачьей лапкой]",
        },
        "hammer": {
            "bonk": "[{master} один раз стукнул тебя молотком]",
            "rapid": "[{master} несколько раз подряд стукнул тебя молотком]",
            "easter_egg": "[{master} один раз стукнул тебя увеличенным пасхальным молотком]",
        },
        "rps": {
            "user_win": "[Проигрыш {master} в игре «камень, ножницы, бумага»]",
            "avatar_win": "[Победа над {master} в игре «камень, ножницы, бумага»]",
            "draw": "[Ничья с {master} в игре «камень, ножницы, бумага»]",
        },
    },
    "es": {
        "lollipop": {
            "offer": "[{master} te dio un bocado de piruleta]",
            "tease": "[{master} te dio otro bocado de piruleta]",
            "tap_soft": "[{master} siguió dándote la piruleta]",
        },
        "fist": {
            "poke": "[{master} te tocó suavemente con la pata de gato]",
            "rapid": "[{master} te tocó suavemente varias veces con la pata de gato]",
        },
        "hammer": {
            "bonk": "[{master} te dio un golpe con un martillo]",
            "rapid": "[{master} te golpeó varias veces seguidas con un martillo]",
            "easter_egg": "[{master} te dio un golpe con el martillo de easter egg ampliado]",
        },
        "rps": {
            "user_win": "[Perdiste contra {master} a piedra, papel o tijera]",
            "avatar_win": "[Ganaste a {master} a piedra, papel o tijera]",
            "draw": "[Empataste con {master} a piedra, papel o tijera]",
        },
    },
    "pt": {
        "lollipop": {
            "offer": "[{master} te deu uma mordida de pirulito]",
            "tease": "[{master} te deu outra mordida de pirulito]",
            "tap_soft": "[{master} continuou te dando o pirulito]",
        },
        "fist": {
            "poke": "[{master} tocou você de leve com a patinha de gato]",
            "rapid": "[{master} tocou você de leve várias vezes com a patinha de gato]",
        },
        "hammer": {
            "bonk": "[{master} bateu em você uma vez com um martelo]",
            "rapid": "[{master} bateu em você várias vezes seguidas com um martelo]",
            "easter_egg": "[{master} bateu em você uma vez com o martelo de easter egg ampliado]",
        },
        "rps": {
            "user_win": "[Perdeu para {master} no jogo de pedra, papel e tesoura]",
            "avatar_win": "[Venceu {master} no jogo de pedra, papel e tesoura]",
            "draw": "[Empatou com {master} no jogo de pedra, papel e tesoura]",
        },
    },
}

# "tap": no tool in hand, the user clicks the model itself several times in a row
# (static/avatar/avatar-click-shake.js). The frontend hard-codes the expression for each
# level, and each line states the feeling that matches it so the spoken reply fits the face:
# normal = 2nd click / happy, rapid = 3rd click / shy and puzzled (surprised),
# angry = 4th click / annoyed (angry, followed by a 30s no-feedback cooldown).
# Kept as one table per locale and merged into the two tables above, so all three
# levels of every language can be read and checked together.
_AVATAR_TAP_TEXTS = {
    "zh": {
        "reaction_focus": {
            "normal": "{actor}戳了戳你，你有点开心。",
            "rapid": "{actor}又连着戳了你几下，你有点害羞，也有点疑惑。",
            "angry": "{actor}一直戳个不停，你被戳烦了。",
        },
        "memory": {
            "poke": "[{master}戳了戳你]",
            "rapid": "[{master}连着戳了你几下]",
            "angry": "[{master}戳个不停，把你戳烦了]",
        },
    },
    "zh-TW": {
        "reaction_focus": {
            "normal": "{actor}戳了戳你，你有點開心。",
            "rapid": "{actor}又連著戳了你幾下，你有點害羞，也有點疑惑。",
            "angry": "{actor}一直戳個不停，你被戳煩了。",
        },
        "memory": {
            "poke": "[{master}戳了戳你]",
            "rapid": "[{master}連著戳了你幾下]",
            "angry": "[{master}戳個不停，把你戳煩了]",
        },
    },
    "en": {
        "reaction_focus": {
            "normal": "{actor} poked you, and it made you a little happy.",
            "rapid": "{actor} poked you a few more times, leaving you a bit shy and puzzled.",
            "angry": "{actor} kept poking you nonstop, and now you're annoyed.",
        },
        "memory": {
            "poke": "[{master} poked you]",
            "rapid": "[{master} poked you a few times in a row]",
            "angry": "[{master} kept poking you until you got annoyed]",
        },
    },
    "ja": {
        "reaction_focus": {
            "normal": "{actor}がつんつんとつついてきて、少し嬉しい。",
            "rapid": "{actor}が続けて何度かつついてきて、少し照れくさくて、不思議に思っている。",
            "angry": "{actor}がしつこくつつき続けてきて、イライラしてきた。",
        },
        "memory": {
            "poke": "[{master}があなたをつついた]",
            "rapid": "[{master}があなたを何度か続けてつついた]",
            "angry": "[{master}がしつこくつついてきて、イライラした]",
        },
    },
    "ko": {
        "reaction_focus": {
            "normal": "{actor} 너를 콕 찔러서 조금 기분이 좋다.",
            "rapid": "{actor} 너를 연달아 몇 번 더 찔러서 조금 부끄럽고 의아하다.",
            "angry": "{actor} 쉬지 않고 계속 찔러 대서 짜증이 났다.",
        },
        "memory": {
            "poke": "[{master}이 너를 콕 찔렀다]",
            "rapid": "[{master}이 너를 연달아 몇 번 찔렀다]",
            "angry": "[{master}이 계속 찔러 대서 짜증이 났다]",
        },
    },
    "ru": {
        "reaction_focus": {
            "normal": "{actor} ткнул тебя пальцем, и тебе немного приятно.",
            "rapid": "{actor} ещё несколько раз подряд ткнул тебя, тебе немного неловко и непонятно, в чём дело.",
            "angry": "{actor} без конца тычет в тебя, и это уже раздражает.",
        },
        "memory": {
            "poke": "[{master} ткнул тебя]",
            "rapid": "[{master} несколько раз подряд ткнул тебя]",
            "angry": "[{master} без конца тыкал тебя, и это тебя раздражало]",
        },
    },
    "es": {
        "reaction_focus": {
            "normal": "{actor} te dio un toquecito y eso te alegró un poco.",
            "rapid": "{actor} te dio varios toquecitos seguidos; te da un poco de vergüenza y no entiendes por qué.",
            "angry": "{actor} no para de picarte y ya te está fastidiando.",
        },
        "memory": {
            "poke": "[{master} te dio un toquecito]",
            "rapid": "[{master} te dio varios toquecitos seguidos]",
            "angry": "[{master} te picó sin parar hasta fastidiarte]",
        },
    },
    "pt": {
        "reaction_focus": {
            "normal": "{actor} te cutucou, e isso te deixou um pouco feliz.",
            "rapid": "{actor} te cutucou mais algumas vezes seguidas; você sente um pouco de vergonha e não entende o motivo.",
            "angry": "{actor} não para de te cutucar, e isso já está te irritando.",
        },
        "memory": {
            "poke": "[{master} te cutucou]",
            "rapid": "[{master} te cutucou várias vezes seguidas]",
            "angry": "[{master} te cutucou sem parar até te irritar]",
        },
    },
}
for _tap_locale, _tap_texts in _AVATAR_TAP_TEXTS.items():
    _AVATAR_INTERACTION_REACTION_PROFILES.setdefault(_tap_locale, {})["tap"] = {
        "poke": {
            intensity: {"reaction_focus": text}
            for intensity, text in _tap_texts["reaction_focus"].items()
        },
    }
    _AVATAR_INTERACTION_MEMORY_NOTE_TEMPLATES.setdefault(_tap_locale, {})["tap"] = dict(
        _tap_texts["memory"]
    )
del _tap_locale, _tap_texts

# When master_name is missing or empty, fall back to a localized neutral term; never fall back to "主人 / master / ご主人さま /
# 주인 / Хозяин" or other objectifying forms.
_AVATAR_INTERACTION_MEMORY_NOTE_MASTER_FALLBACK: dict[str, str] = {
    "zh": "对方",
    "zh-TW": "對方",
    "en": "they",
    "ja": "相手",
    "ko": "상대",
    "ru": "собеседник",
    "es": "esa persona",
    "pt": "a outra pessoa",
}
_AVATAR_INTERACTION_PROMPT_ACTOR_FALLBACK: dict[str, str] = {
    "zh": "对方",
    "zh-TW": "對方",
    "en": "The other person",
    "ja": "相手",
    "ko": "상대가",
    "ru": "Собеседник",
    "es": "Esa persona",
    "pt": "A outra pessoa",
}
def _avatar_interaction_locale(language: str | None) -> str:
    """Normalize a language code to an avatar-interaction prompt key.

    Deliberately no longer pre-normalizes through
    ``config._runtime.normalize_language_code``: that forwarder returns its
    input unchanged while unbound, which made Steam codes resolve differently
    in a bare import than in the running app ("tchinese" gave ``en`` in tests
    but ``zh-TW`` in production). ``normalize_prompt_locale`` is self-contained,
    so both agree.
    """
    raw_language = language or resolve_global_language()
    return normalize_prompt_locale(
        raw_language, default="en", simplified="zh", keep_traditional=True
    )


def _avatar_interaction_korean_subject_actor(name: str) -> str:
    """Return a Korean subject phrase for an arbitrary actor name.

    Hangul names can choose 이/가 exactly by final consonant. For latin names,
    use a small readability heuristic; other scripts stay unchanged.
    """  # noqa: DOCSTRING_CJK
    stripped = str(name or "").strip()
    if not stripped:
        return _AVATAR_INTERACTION_PROMPT_ACTOR_FALLBACK["ko"]

    last_char = stripped[-1]
    codepoint = ord(last_char)
    if 0xAC00 <= codepoint <= 0xD7A3:
        has_final_consonant = (codepoint - 0xAC00) % 28 != 0
        marker = "이" if has_final_consonant else "가"
    elif last_char.isascii() and last_char.isalpha():
        # Latin display names are common in config; this keeps simple names
        # readable without forcing every non-Hangul script into a Korean marker.
        marker = "가" if last_char.lower() in {"a", "e", "i", "o", "u", "y"} else "이"
    else:
        return stripped
    return f"{stripped}{marker}"


def _avatar_interaction_prompt_actor(locale: str, master_name: str) -> str:
    stripped = str(master_name or "").strip()
    if locale == "ko":
        return _avatar_interaction_korean_subject_actor(stripped)
    if stripped:
        return stripped
    fallback = _AVATAR_INTERACTION_PROMPT_ACTOR_FALLBACK
    return fallback.get(locale, fallback["en"])


def _sanitize_avatar_interaction_text_context(
    text: str, max_tokens: int | None = None
) -> str:
    # truncate_to_tokens forwarded via config._runtime (DI; see top of file)
    # — config (L0) must not import utils (L1) directly.
    if max_tokens is None:
        # Lazy import avoids config package load-order issues (this file is imported indirectly through the re-export at the end of config/__init__.py).
        #
        from config import AVATAR_INTERACTION_CONTEXT_MAX_TOKENS

        max_tokens = AVATAR_INTERACTION_CONTEXT_MAX_TOKENS

    raw_text = str(text or "")
    if not raw_text:
        return ""

    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = "".join(
        char if char.isprintable() or char in {"\n", "\t", " "} else " "
        for char in normalized
    )

    sanitized_lines: list[str] = []
    for line in normalized.split("\n"):
        without_prefix = re.sub(r"^\s*(?:[-*•]+|\d+[.)]|[A-Za-z][.)]|#+)\s*", "", line)
        collapsed = re.sub(r"\s+", " ", without_prefix).strip()
        if collapsed:
            sanitized_lines.append(collapsed)

    if not sanitized_lines:
        return ""

    cleaned = " / ".join(sanitized_lines)
    safe_max_tokens = max(1, int(max_tokens))
    cleaned = truncate_to_tokens(cleaned, safe_max_tokens).rstrip()
    if not cleaned:
        return ""

    # Keep the compatibility field safely bounded and stable for diagnostics.
    # The direct event-fact prompt does not consume this normalized draft.
    return json.dumps(cleaned, ensure_ascii=False)


def _build_avatar_interaction_instruction(
    language: str | None,
    character_name: str,
    master_name: str,
    payload: dict,
    local_record: dict | None = None,
) -> str:
    """Build one interaction instruction; local tools use the selected user text."""
    tool_id = payload["tool_id"]
    if _LOCAL_AVATAR_TOOL_ID_PATTERN.fullmatch(tool_id):
        if not local_record:
            raise ValueError("Missing local avatar tool record")
        _require_avatar_interaction_facts(tool_id, "interact", payload)
        return local_record["meaning"]
    locale = _avatar_interaction_locale(language)
    if tool_id == "rps":
        user_gesture, avatar_gesture, round_result = _require_rps_round_facts(payload)
        profile = _AVATAR_INTERACTION_RPS_PROMPT_PROFILES.get(
            locale, _AVATAR_INTERACTION_RPS_PROMPT_PROFILES["en"]
        )
        actor = _avatar_interaction_prompt_actor(locale, master_name)
        avatar = str(character_name or "").strip()
        result = str(profile["results"][round_result]).format(
            actor=actor, avatar=avatar
        )
        return str(profile["template"]).format(
            actor=actor,
            avatar=avatar,
            user_gesture=profile["gestures"][user_gesture],
            avatar_gesture=profile["gestures"][avatar_gesture],
            result=result,
        )
    action_id = str(payload.get("action_id") or "").strip().lower()
    intensity = _require_avatar_interaction_facts(tool_id, action_id, payload)

    action_profiles = (
        _AVATAR_INTERACTION_REACTION_PROFILES.get(
            locale, _AVATAR_INTERACTION_REACTION_PROFILES["en"]
        )
        .get(tool_id, {})
        .get(action_id, {})
    )
    if payload.get("reward_drop") and action_profiles.get("reward_drop"):
        reward_key = f"reward_drop_{intensity}"
        reaction_profile = (
            action_profiles.get(reward_key) or action_profiles["reward_drop"]
        )
    else:
        reaction_profile = action_profiles.get(intensity)
    if reaction_profile is None:
        raise ValueError(
            "Missing avatar interaction profile for "
            f"{locale}/{tool_id}/{action_id}/{intensity}"
        )

    actor = _avatar_interaction_prompt_actor(locale, master_name)
    return str(reaction_profile["reaction_focus"]).format(
        lanlan_name=character_name, master_name=actor, actor=actor
    )


def _build_avatar_interaction_memory_meta(
    language: str | None, payload: dict, master_name: str,
    local_record: dict | None = None,
) -> dict:
    """Build the memory_note + dedupe metadata for an avatar interaction.

    ``master_name`` is required: templates only use the ``{master}`` placeholder to
    refer to "the person interacting with the AI"; objectifying literals like
    "主人 / Your master / ご主人さま / 주인 / Хозяин" are forbidden.
    When an empty string is passed in, falls back to the localized neutral word from
    ``_AVATAR_INTERACTION_MEMORY_NOTE_MASTER_FALLBACK`` (zh="对方", en="they", etc.),
    which likewise never degrades to an objectifying title.
    """  # noqa: DOCSTRING_CJK
    locale = _avatar_interaction_locale(language)
    templates = _AVATAR_INTERACTION_MEMORY_NOTE_TEMPLATES.get(locale, {})
    fallback = _AVATAR_INTERACTION_MEMORY_NOTE_MASTER_FALLBACK
    master = str(master_name or "").strip() or fallback.get(locale, fallback["en"])
    tool_id = str(payload.get("tool_id") or "").strip().lower()
    if _LOCAL_AVATAR_TOOL_ID_PATTERN.fullmatch(tool_id):
        if not local_record:
            raise ValueError("Missing local avatar tool record")
        _require_avatar_interaction_facts(tool_id, "interact", payload)
        safe_name = re.sub(r"\s+", " ", str(local_record["name"])).strip()
        memory_note = _LOCAL_AVATAR_TOOL_MEMORY_TEMPLATES.get(
            locale, _LOCAL_AVATAR_TOOL_MEMORY_TEMPLATES["en"]
        ).format(
            master=master,
            name=safe_name,
        )
        return {
            "memory_note": memory_note,
            "memory_dedupe_key": tool_id,
            "memory_dedupe_rank": 1,
        }
    if tool_id == "rps":
        _, _, round_result = _require_rps_round_facts(payload)
        memory_note = templates.get("rps", {}).get(round_result, "").format(
            master=master
        )
        return {
            "memory_note": memory_note,
            "memory_dedupe_key": "rps_round",
            "memory_dedupe_rank": 1,
        }
    action_id = str(payload.get("action_id") or "").strip().lower()
    intensity = _require_avatar_interaction_facts(tool_id, action_id, payload)

    memory_note = ""
    dedupe_key = tool_id or "avatar_interaction"
    dedupe_rank = 1

    if tool_id == "lollipop":
        dedupe_key = "lollipop_feed"
        if action_id == "tap_soft":
            memory_note = templates.get("lollipop", {}).get("tap_soft", "")
            dedupe_rank = 4 if intensity == "burst" else 3
        elif action_id == "tease":
            memory_note = templates.get("lollipop", {}).get("tease", "")
            dedupe_rank = 2
        else:
            memory_note = templates.get("lollipop", {}).get("offer", "")
            dedupe_rank = 1
    elif tool_id == "fist":
        dedupe_key = "fist_touch"
        if intensity in {"rapid", "burst"}:
            memory_note = templates.get("fist", {}).get(
                "rapid", templates.get("fist", {}).get("poke", "")
            )
            dedupe_rank = 3 if intensity == "burst" else 2
        else:
            memory_note = templates.get("fist", {}).get("poke", "")
            dedupe_rank = 1
    elif tool_id == "hammer":
        dedupe_key = "hammer_bonk"
        if intensity == "easter_egg":
            memory_note = templates.get("hammer", {}).get(
                "easter_egg", templates.get("hammer", {}).get("bonk", "")
            )
            dedupe_rank = 4
        elif intensity in {"rapid", "burst"}:
            memory_note = templates.get("hammer", {}).get(
                "rapid", templates.get("hammer", {}).get("bonk", "")
            )
            dedupe_rank = 3 if intensity == "burst" else 2
        else:
            memory_note = templates.get("hammer", {}).get("bonk", "")
            dedupe_rank = 1
    elif tool_id == "tap":
        dedupe_key = "avatar_tap"
        tap_templates = templates.get("tap", {})
        if intensity == "angry":
            memory_note = tap_templates.get("angry", tap_templates.get("poke", ""))
            dedupe_rank = 3
        elif intensity == "rapid":
            memory_note = tap_templates.get("rapid", tap_templates.get("poke", ""))
            dedupe_rank = 2
        else:
            memory_note = tap_templates.get("poke", "")
            dedupe_rank = 1
    else:
        memory_note = templates.get(tool_id, {}).get(action_id, "")

    formatted_note = str(memory_note or "").strip()
    if formatted_note and "{master}" in formatted_note:
        formatted_note = formatted_note.format(master=master)
    return {
        "memory_note": formatted_note,
        "memory_dedupe_key": dedupe_key,
        "memory_dedupe_rank": dedupe_rank,
    }
