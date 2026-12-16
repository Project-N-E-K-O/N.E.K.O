"""Explicit, whole-utterance project goal commands."""

from __future__ import annotations

# Complete utterances only. A bare "yes", quotation, transcript or compound
# instruction is never a decision. The user names both the work and the step.
# The old “accept this step” variant requires the preceding projected proposal.
# Without that workflow only a self-contained, explicit command can set a goal.
_ADOPT = {
    "把这件作品的下一阶段定为目标",
    "把這件作品的下一階段定為目標",
    "set the next stage as the goal for this project",
    "この作品の次の段階を目標にして",
    "이 작품의 다음 단계를 목표로 정해 줘",
    "поставь цель перейти к следующему этапу этой работы",
    "fija como meta la siguiente etapa de esta obra",
    "defina a próxima etapa desta obra como meta",
}
_CANCEL = {
    "撤销这件作品的阶段目标", "取消这件作品的阶段目标", "撤銷這件作品的階段目標",
    "cancel the stage goal for this project", "この作品の段階目標を取り消して",
    "이 작품의 단계 목표를 취소해 줘", "отмени цель этапа этой работы",
    "cancela la meta de etapa de esta obra", "cancele a meta de etapa desta obra",
}
_READ = {
    "这件作品上次定的目标是什么，最后做得怎么样", "這件作品上次定的目標是什麼，最後做得怎麼樣",
    "what was the last goal for this project and how did it go",
    "この作品の前回の目標は何で、結果はどうだった",
    "이 작품의 지난 목표는 뭐였고 결과는 어땠어",
    "какую цель мы ставили для этой работы в прошлый раз и как всё прошло",
    "cuál fue el último objetivo de este proyecto y cómo nos fue",
    "qual foi a última meta deste projeto e como nos saímos",
    "这件作品上次定的目标是什么", "这件作品的阶段目标是什么", "這件作品上次定的目標是什麼",
    "what is the stage goal for this project", "この作品の段階目標は何",
    "이 작품의 단계 목표는 뭐야", "какая цель этапа этой работы",
    "cuál es la meta de etapa de esta obra", "qual é a meta de etapa desta obra",
}


def action(text: str) -> str | None:
    if type(text) is not str or not 0 < len(text) <= 512:
        return None
    phrase = text.strip(" ").casefold().removesuffix("。").removesuffix(".")
    if phrase in _ADOPT:
        return "adopt"
    if phrase in _CANCEL:
        return "cancel"
    if phrase.removeprefix("¿").rstrip("?？") in _READ:
        return "read"
    return None
