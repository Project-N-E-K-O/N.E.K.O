"""Settled stage arithmetic and project wording, in the original eight locales."""

_TIME_UNITS = {
    "zh": ("分钟", "秒"), "zh-TW": ("分鐘", "秒"), "en": (" min", " s"), "ja": ("分", "秒"),
    "ko": ("분", "초"), "ru": (" мин", " с"), "es": (" min", " s"), "pt": (" min", " s"),
}


def _duration(language: str, seconds: int) -> str:
    minute, second = _TIME_UNITS[language]
    return f"{seconds}{second}" if seconds % 60 else f"{seconds // 60}{minute}"


# All durations are frozen at the same settlement, including the interval cap.
_INTERVAL_CAP = {
    "zh": "工时上限{}（含未结算工时，非倒计时）。",
    "zh-TW": "工時上限{}（含未結算工時，非倒數計時）。",
    "en": "Cap {} includes unposted work, not time left. ",
    "ja": "上限{}は未集計作業を含み、残り時間ではない。",
    "ko": "상한 {}에는 미정산 작업도 포함되며 남은 시간이 아니야. ",
    "ru": "Лимит {} включает неучтённую работу и не означает оставшееся время. ",
    "es": "El límite de {} incluye trabajo sin contabilizar y no indica tiempo restante. ",
    "pt": "O limite de {} inclui trabalho não contabilizado e não indica o tempo restante. ",
}


_STAGE_TOTALS = {
    "zh": ("还需{}，", "剩{}。", "未设阶段预算。"),
    "zh-TW": ("還需{}，", "剩{}。", "未設階段預算。"),
    "en": ("{} of work needed, ", "{} left in the stage budget. ", "no stage budget set. "),
    "ja": ("残りの作業は{}、", "工程の予算は残り{}。", "工程の予算は未設定。"),
    "ko": ("남은 작업은 {}, ", "단계 배정 시간은 {} 남았어. ", "단계 배정 시간은 미정이야. "),
    "ru": ("нужно ещё {}, ", "на этап осталось {}. ", "лимит этапа не задан. "),
    "es": ("faltaban {} de trabajo, ", "quedaban {} asignados a la etapa. ", "sin tiempo asignado a la etapa. "),
    "pt": ("faltavam {} de trabalho, ", "restavam {} reservados para a etapa. ", "sem tempo reservado para a etapa. "),
}


_STAGE_RESULT = {
    "zh": ("上次结算，", "本阶段预算不够，差{}。", "本阶段预算够。", "休息不计工时。", "本时段工时上限还差{}。", "本时段上限可覆盖。", "勿推断延期或重置。"),
    "zh-TW": ("上次結算，", "本階段預算不夠，差{}。", "本階段預算夠。", "休息不計工時。", "本時段工時上限還差{}。", "本時段上限可涵蓋。", "勿推斷延期或重設。"),
    "en": ("At last check, ", "stage budget short by {}. ", "stage budget covers it. ", "Rest earns no credit. ", "Interval cap short by {}. ", "Interval cap could cover it. ", "Assume no extension or reset."),
    "ja": ("前回集計時、", "この工程の予算は{}不足。", "この工程の予算は十分。", "休憩は工数外。", "この枠の上限でも{}不足。", "この枠の上限なら足りる。", "延長やリセットは仮定しない。"),
    "ko": ("지난 집계 기준 ", "이 단계의 배정 시간이 {} 부족해. ", "이 단계의 배정 시간은 충분해. ", "휴식은 작업 시간에 안 들어가. ", "이 구간은 최대치로도 {} 부족해. ", "이 구간의 최대치면 가능해. ", "연장이나 초기화를 가정하지 마."),
    "ru": ("По последнему учёту ", "этапу не хватает {}. ", "бюджета этапа хватает. ", "Отдых не засчитывается. ", "Даже при максимуме за период не хватает {}. ", "Максимума за период может хватить. ", "Не предполагай продление или сброс."),
    "es": ("Al último recuento ", "faltaban {} de tiempo asignado a la etapa. ", "bastaba el tiempo asignado a la etapa. ", "El descanso no suma. ", "Incluso al máximo del tramo faltan {}. ", "El máximo del tramo podría bastar. ", "No supongas prórrogas ni reinicios."),
    "pt": ("Na última contagem ", "faltavam {} no tempo reservado à etapa. ", "o tempo reservado à etapa bastava. ", "O descanso não conta. ", "Mesmo no limite do período faltam {}. ", "O limite do período pode bastar. ", "Não presuma prorrogação nem reinício."),
}


# A concern can arrive without a timer message. Report the current interval
# explicitly, without treating the work budget as a countdown.
_WORRY_REST = {
    "zh": "正在休息，不计工时。",
    "zh-TW": "正在休息，不計工時。",
    "en": "On break, no credit. ",
    "ja": "休憩中。工数には含まれない。",
    "ko": "지금은 휴식 중이라 작업 시간에 포함되지 않아. ",
    "ru": "Сейчас отдых, учёта нет. ",
    "es": "Ahora en pausa, sin sumar tiempo. ",
    "pt": "Agora em pausa, sem contar tempo. ",
}


# Needed work rounds up and the remaining allowance rounds down. A
# one-second difference may be real or merely rounding. Neither the raw
# fractional values nor a new estimate belong in the expression context.
_ROUNDED_BUDGET_GAP = {
    "zh": "预算账面差1秒，可能是取整。", "zh-TW": "預算帳面差1秒，可能是取整。",
    "en": "the 1 s budget gap may be rounding. ", "ja": "予算の差1秒は丸め誤差の可能性あり。",
    "ko": "예산 차이 1초는 반올림 오차일 수 있어. ", "ru": "разница в бюджете в 1 с может быть из-за округления. ",
    "es": "la diferencia de 1 s puede deberse al redondeo. ",
    "pt": "a diferença de 1 s pode ser arredondamento. ",
}


def stage_time_result(language: str, settled: dict, *, totals=True, display=False) -> str:
    """Report the same local arithmetic to both expression routes."""
    start, short, enough, pause, limited, possible, boundary = _STAGE_RESULT[language]
    # The initial proposal already supplies both amounts through time_signal.
    total = ""
    if totals:
        needed, balance, unallocated = _STAGE_TOTALS[language]
        total = needed.format(_duration(language, settled["work_needed_s"]))
        left = settled["stage_balance_s"]
        total += unallocated if left is None else balance.format(_duration(language, left))
    budget_gap = settled.get("stage_shortfall_s")
    interval_gap = settled.get("interval_shortfall_s")
    budget = ""
    if settled.get("possible_rounding"):
        budget = _ROUNDED_BUDGET_GAP[language]
    elif budget_gap is not None:
        budget = short.format(_duration(language, budget_gap)) if budget_gap else enough
    interval = ""
    if interval_gap is not None:
        if totals:
            interval = _INTERVAL_CAP[language].format(_duration(language, settled["interval_limit_s"]))
        interval += limited.format(_duration(language, interval_gap)) if interval_gap else possible
    elif "timer" in settled:
        interval = pause if totals else _WORRY_REST[language]
    return start + total + budget + interval + ("" if display else boundary)


_COMPARE = {
    "zh": "剩余约 {left} 秒，一局预计 {minutes} 分钟。",
    "zh-TW": "剩餘約 {left} 秒，一局預計 {minutes} 分鐘。",
    "en": "About {left} seconds left. One round takes an estimated {minutes} min.",
    "ja": "残りは約 {left} 秒、1 試合の目安は {minutes} 分です。",
    "ko": "약 {left}초 남았어요. 한 판은 약 {minutes}분 걸려요.",
    "ru": "Осталось около {left} с. На партию нужно примерно {minutes} мин.",
    "es": "Quedan unos {left} s. Una partida dura unos {minutes} min.",
    "pt": "Restam cerca de {left} s. Uma rodada leva cerca de {minutes} min.",
}


def comparison_result(language, facts):
    return _COMPARE[language].format(left=facts["appointment_in_s"], minutes=facts["estimated_match_minutes"])


STAGE_TIME_QUESTION = {
    "zh": "只按上次结算结果比较可选做法。预算不足可拆分或推迟。休息不计工时，阶段余额不变。不设期限、不改计划、不执行、不承诺。",
    "zh-TW": "只按上次結算結果比較可選做法。預算不足可拆分或延後。休息不計工時，階段餘額不變。不設期限、不改計畫、不執行、不承諾。",
    "en": "Compare options using the settled totals. If short, suggest splitting or deferring. Rest earns zero work credit and leaves the stage balance unchanged. No deadlines, changes, actions or promises.",
    "ja": "前回の集計結果をもとに選択肢を比較する。不足時は分割や延期を提案。休憩中は作業も予算消費も進まない。期限の設定、変更、実行、約束は禁止。",
    "ko": "집계 결과로 선택지만 비교해. 부족하면 나누거나 미루자고 제안해. 휴식 중에는 작업량과 단계 잔여 시간이 변하지 않아. 기한 설정, 변경, 실행, 약속은 하지 마.",
    "ru": "Сравни варианты по готовому расчёту. При нехватке предложи разделить или отложить. Во время отдыха работа и остаток этапа не меняются. Без сроков, изменений, действий и обещаний.",
    "es": "Compara opciones según el cálculo. Si falta tiempo, sugiere dividir o aplazar. El descanso no suma trabajo ni gasta el saldo de la etapa. Sin plazos, cambios, acciones ni promesas.",
    "pt": "Compare as opções pelo cálculo pronto. Se faltar tempo, sugira dividir ou adiar. O descanso não soma trabalho nem consome o saldo da etapa. Sem prazos, mudanças, ações ou promessas.",
}


TIME_SIGNAL = {
    "zh": "上次结算，本阶段工时预算剩{budget}，还需{needed}。仅当用户担心工时不足、比较有用且未拒绝时，在回复末尾附一次 {marker} 请求私下比较。不解释符号、不改计划、不承诺。",
    "zh-TW": "上次結算，本階段工時預算剩{budget}，還需{needed}。僅當使用者擔心工時不足、比較有用且未拒絕時，在回覆末尾附一次 {marker} 請求私下比較。不解釋符號、不改計畫、不承諾。",
    "en": "At last check this stage had {budget} of work time left and needed {needed}. Only if the user worries about time, comparison helps and they haven't declined, append {marker} once to request a private comparison. Don't explain the mark, change plans or promise.",
    "ja": "前回集計時、この工程の作業枠は残り{budget}、必要な作業はあと{needed}。時間不足を心配し、比較が役立ち、拒否されていない時だけ、返答末尾に {marker} を一度付けて内部比較を依頼。記号の説明、計画変更、約束はしない。",
    "ko": "지난 집계 때 이 단계에 배정된 시간은 {budget} 남았고 필요한 작업 시간은 {needed}로 기록됐어. 시간 부족을 걱정하고 비교가 유용하며 거절하지 않았다면 답변 끝에 {marker} 한 번으로 내부 비교를 요청해. 기호 설명, 계획 변경, 약속은 하지 마.",
    "ru": "При последнем учёте на этап оставалось {budget} из плана, требовалось {needed}. Только при тревоге о нехватке времени, если сравнение полезно и нет отказа, добавь {marker} один раз в конце для внутреннего сравнения. Не объясняй знак, не меняй план и не обещай.",
    "es": "Al último recuento quedaban {budget} de trabajo asignado a la etapa y se necesitaban {needed}. Solo si preocupa el tiempo, comparar ayuda y no hay rechazo, añade {marker} una vez al final para comparar en privado. No expliques el signo, cambies el plan ni prometas.",
    "pt": "Na última contagem restavam {budget} de trabalho alocado à etapa e eram necessários {needed}. Só se o usuário temer falta de tempo, comparar ajudar e não houver recusa, inclua {marker} uma vez no fim para comparar em privado. Não explique o sinal, mude o plano nem prometa.",
}


def time_signal(language: str, marker: str, *, budget_s: int, needed_s: int) -> str:
    """Keep both settled work durations exact, even within the final minute."""
    return TIME_SIGNAL[language].format(
        marker=marker, budget=_duration(language, budget_s), needed=_duration(language, needed_s),
    )
