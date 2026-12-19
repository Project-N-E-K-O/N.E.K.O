"""Language-agnostic stage execution. The supplied decision is the model boundary."""

import json

import pytest

from main_logic.role_runtime import intent_stage
from tests.unit.test_installed_stage import (
    ADOPT_REQUEST, _stage, _start, project as project, work_clock as work_clock,
)
from tests.unit.test_installed_work import _say
from utils.locale_text import get_locale_text


@pytest.mark.asyncio
@pytest.mark.parametrize("locale,set_line,clear,read,compare", [
    ("zh-CN", "给这件作品的阶段目标分配90分钟有效工时", "撤销这件作品的阶段工时预算",
     "这件作品的阶段工时预算还剩多久？", "这件作品的阶段目标和工时预算怎么取舍？"),
    ("zh-TW", "把這件作品的階段工時預算重設為一個半小時", "取消這件作品的階段工時預算",
     "這件作品的階段工時預算還剩多少分鐘？", "這件作品剩下的工時怎麼安排才能達到階段目標？"),
    ("en", "Set the work time budget for this project's next stage to 90 minutes.",
     "Clear the work time budget for this project's next stage.",
     "How much work time is left for this project's next stage?",
     "How should we balance this project's stage goal and work time budget?"),
    ("ja", "この作品の次の段階の作業時間を90分に設定して。", "この作品の次の段階の作業時間の上限を取り消して",
     "この作品の次の段階の作業時間はあとどれくらい？", "この作品の段階目標と作業時間の兼ね合いをどう考えればいい？"),
    ("ko", "이 작품의 다음 단계 작업 시간을 90분으로 설정해 줘", "이 작품의 다음 단계 작업 시간 제한을 취소해 줘",
     "이 작품의 다음 단계 작업 시간이 얼마나 남았어?", "이 작품의 단계 목표와 작업 시간을 어떻게 조율할까?"),
    ("ru", "Выдели на следующий этап этой работы 90 минут рабочего времени.",
     "Отмени лимит рабочего времени на следующий этап этой работы.",
     "Сколько рабочего времени осталось на следующий этап этой работы?",
     "Как согласовать цель этапа этой работы с бюджетом рабочего времени?"),
    ("es", "Asigna 90 minutos de trabajo a la siguiente etapa de esta obra.",
     "Cancela el presupuesto de tiempo de trabajo para la siguiente etapa de esta obra.",
     "¿Cuánto tiempo de trabajo queda para la siguiente etapa de esta obra?",
     "¿Cómo equilibramos la meta de esta etapa y el tiempo de trabajo disponible para esta obra?"),
    ("pt", "Reserve 90 minutos de trabalho para a próxima etapa desta obra.",
     "Cancele o limite de tempo de trabalho da próxima etapa desta obra.",
     "Quanto tempo de trabalho resta para a próxima etapa desta obra?",
     "Como conciliar a meta desta etapa com o tempo de trabalho disponível para esta obra?"),
])
async def test_localized_stage_receipts(project, locale, set_line, clear, read, compare):
    owner, life, _ = project
    owner.manager.user_language = locale
    await _start(owner, ADOPT_REQUEST)
    draft = "story" if life.work.kind == "journal" else "cover"
    title = get_locale_text(locale, f"companionSession.album.{draft}", "")
    for phrase in (set_line, clear, read, compare):
        for indirect in (f"“{phrase}”", f"quote: {phrase}", f"{phrase}\n{phrase}"):
            turn = _say(owner, indirect).turn
            assert await intent_stage.capture(turn).apply(
                "stage_budget", {"op": "set", "minutes": 90}, "context"
            ) is None
            assert life.work.budget.minutes is None

    decision = intent_stage.capture(_say(owner, set_line).turn)
    receipt = await decision.apply("stage_budget", {"op": "set", "minutes": 90}, "request")
    assert title in receipt and "90" in receipt
    assert life.work.budget.minutes == 90
    for phrase in (read, compare):
        offer = intent_stage.capture(_say(owner, phrase).turn)
        result = await offer.apply("stage_read", {"kind": "current"}, "request")
        assert title in result and "90" in result
    await _stage(owner, (clear, "stage_budget", {"op": "clear"}))
    assert life.work.goal.pending and life.work.budget.minutes is None


@pytest.mark.asyncio
@pytest.mark.parametrize("text,minutes", [
    ("这件作品的下一阶段只给你半小时工时", 30),
    ("这件作品的下一阶段只给你半个小时工时。", 30),
    ("給這件作品的階段目標分配３０分鐘工時。", 30),
    ("把这件作品的阶段工时预算重设为两小时", 120),
    ("请把这件作品的下一阶段有效工时预算改成 1 小时 30 分钟", 90),
    ("把这件作品的阶段工时预算设为一小时三十分钟", 90),
    ("给这件作品的下一阶段分配九十九分钟工时", 99),
    ("给这件作品的下一阶段分配一分钟工时", 1),
    ("请给这件作品的阶段目标分配1440分钟有效工时", 1440),
    ("把这件作品的阶段工时预算设为24小时", 1440),
    ("把这件作品的阶段工时预算设为二十三小时五十九分钟", 1439),
    ("Reset the work time budget for this project's next stage to 2 hours", 120),
    ("この作品の次の段階の作業時間を2時間に再設定して", 120),
    ("이 작품의 다음 단계 작업 시간을 2시간으로 다시 설정해 줘", 120),
    ("Заново выдели на следующий этап этой работы 2 часа рабочего времени", 120),
    ("Reasigna 2 horas de trabajo a la siguiente etapa de esta obra", 120),
    ("Realoque 2 horas de trabalho para a próxima etapa desta obra", 120),
])
async def test_explicit_normalized_duration(project, text, minutes):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST)
    result = await _stage(owner, (text, "stage_budget", {"op": "set", "minutes": minutes}))
    assert json.loads(result())["role_observation"]["remaining_s"] == minutes * 60
    assert life.work.budget.minutes == minutes


@pytest.mark.parametrize("duration", [
    "0分钟", "0001分钟", "零分钟", "-1分钟", "+1分钟", "1.5小时", "五六分钟", "几十分钟",
    "1小时60分钟", "1小时0分钟", "半小时30分钟", "24小时1分钟", "25小时", "1441分钟", "二十五个半小时",
    "两三小时", "一两小时", "一十十分钟", "每周1小时", "30分钟左右", "约30分钟", "1e2分钟", "1小时\n",
])
def test_unparsed_durations_never_authorize_a_write(duration):
    assert not intent_stage._valid("stage_budget", {"op": "set", "minutes": duration})


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "给你半小时工时", "这件作品的下一阶段只给你半小时", "今天工作两小时",
    "撤销这件作品的阶段目标", "取消预算", "把这件作品的阶段工时预算设为明天", "这件作品的阶段目标来得及吗",
    "开始计时30分钟", "给这件作品开个半小时番茄钟", "半个小时后提醒我", "只剩半小时了，怎么办",
    "她说把这件作品的阶段工时预算设为30分钟", "如果有空就给这件作品的阶段目标分配90分钟有效工时",
    "不要撤销这件作品的阶段工时预算", "把这件作品的阶段工时预算改成30分钟，好吗",
    "给这件作品的下一阶段分配半小时工时，不够就续", "给这件作品的下一阶段分配半小时工时并开始计时",
    "把这件作品的阶段工时预算设为30分钟\n", "这件作品的阶段目标和工时预算怎么取舍？另外取消它",
    "Set a 30 minute timer", "Reset the work time budget for this project's next stage to 25 hours",
    "Do not clear the work time budget for this project's next stage",
    "この作品の次の段階の作業時間を30分に設定してから自動延長して",
    "이 작품의 다음 단계 작업 시간을 0분으로 설정해 줘",
    "Выдели на следующий этап этой работы 1441 минуту рабочего времени",
    "Asigna 2 horas de trabajo a la siguiente etapa de esta obra cada día",
    "Se puder, reserve 30 minutos de trabalho para a próxima etapa desta obra",
])
async def test_words_without_an_explicit_decision_cannot_change_the_ledger(project, text):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST)
    before = life.work.budget
    _say(owner, text)
    await life.settle()
    assert life.work.budget == before


def test_whole_minute_domain_and_narrow_withdrawal():
    for minutes in range(1, 1441):
        assert intent_stage._valid("stage_budget", {"op": "set", "minutes": minutes})
    for bad in (0, -1, 1441, 1.1, True, None, "5"):
        assert not intent_stage._valid("stage_budget", {"op": "set", "minutes": bad})
    assert intent_stage._valid("stage_budget", {"op": "clear"})
    for args in ({}, {"op": "set"}, {"op": "cancel"}, {"op": "clear", "minutes": 5},
                 {"op": "set", "minutes": 30, "repeat": "weekly"}):
        assert not intent_stage._valid("stage_budget", args)
    assert not intent_stage._valid("stage_cancel", {"op": "clear"})
    assert not intent_stage._valid("stage_read", {"kind": "unknown"})
    assert not intent_stage._valid("stage_compare", {})
