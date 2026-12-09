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

"""The two task tools of the main dialogue model: dispatch and query.

Their definitions are sent with every request of a session that has NekoPower
switched on, so every word here is paid for on every turn. The opening
sentence of such a session (``SESSION_INIT_PROMPT_AGENT``) plus these two
definitions stay within a fixed budget in Chinese; the test
``tests/unit/test_task_tools_budget.py`` holds them to it.

``dispatch_task`` takes one sentence and no identifier: which task a sentence
is about is worked out by the task brain (``nekopower/host/task_brain.py``).
``query_tasks`` accepts an optional short ``id`` (printed in multi-item or
truncated lists) to inspect a single task's full details without listing others.
"""

DISPATCH_TOOL_NAME = "dispatch_task"
QUERY_TOOL_NAME = "query_tasks"

DISPATCH_TOOL_DESCRIPTION = {
    'zh': '把对话之外要动手的事交给任务系统去办（查资料、看状态也算；你本来就知道的直接答）；补充、改主意、叫停、转达用户的回答也用它。',
    'zh-TW': '把對話以外要動手的事交給任務系統去辦（查資料、看狀態也算；你本來就知道的直接答）；補充、改主意、叫停、轉達使用者的回答也用它。',
    'en': "Hand what is to be done outside the conversation to the task system (looking something up or checking a state counts; what you already know, answer yourself); also use it to add to a task, change it, stop it, or pass on the user's answer.",
    'ja': '会話の外で実際に手を動かす用件（調べ物・状態確認も含む。既知なら自分で答える）をタスクシステムに任せます。追加、変更、中止、ユーザーの回答の伝達にも使います。',
    'ko': '대화 밖에서 실제로 해야 하는 일(자료 찾기, 상태 확인 포함, 이미 아는 것은 직접 답하기)을 작업 시스템에 맡깁니다. 추가, 변경, 중지, 사용자의 답 전달에도 씁니다.',
    'ru': 'Передать системе задач то, что нужно сделать вне диалога (в том числе найти что-то или проверить состояние; что и так знаете, отвечайте сами); также для дополнения, изменения, остановки задачи и передачи ответа пользователя.',
    'es': 'Encarga al sistema de tareas lo que haya que hacer fuera de la conversación (buscar algo o comprobar un estado también cuenta; lo que ya sabes, respóndelo tú); úsala también para añadir, cambiar, parar una tarea o transmitir la respuesta del usuario.',
    'pt': 'Encarrega o sistema de tarefas do que precisar ser feito fora da conversa (procurar algo ou ver um estado também conta; o que já sabe, responda); use também para acrescentar, mudar, parar uma tarefa ou repassar a resposta do usuário.',
}

DISPATCH_TOOL_TASK_DESCRIPTION = {
    'zh': '单项任务及其原交付要求。',
    'zh-TW': '單項任務及其原交付要求。',
    'en': 'One task; keep its delivery wording.',
    'ja': '一件の用件と納品条件。',
    'ko': '한 작업과 원래 전달 조건.',
    'ru': 'Одна задача с условиями сдачи.',
    'es': 'Una tarea con su entrega solicitada.',
    'pt': 'Uma tarefa com sua entrega pedida.',
}

QUERY_TOOL_DESCRIPTION = {
    'zh': '问任务系统在办什么、办得怎样、某事能不能办。',
    'zh-TW': '問任務系統在辦什麼、辦得怎樣、某事能不能辦。',
    'en': 'Ask the task system what is under way, how a task is going, or whether something can be done.',
    'ja': 'タスクシステムに、いま何を進めているか、進み具合、ある用件ができるかを尋ねます。',
    'ko': '작업 시스템에 지금 무엇을 하는지, 어떻게 되어 가는지, 어떤 일을 할 수 있는지 묻습니다.',
    'ru': 'Спросить систему задач, что выполняется, как идёт задача и можно ли что-то сделать.',
    'es': 'Pregunta al sistema de tareas qué está en marcha, cómo va una tarea o si algo se puede hacer.',
    'pt': 'Pergunta ao sistema de tarefas o que está em andamento, como vai uma tarefa ou se algo pode ser feito.',
}

QUERY_TOOL_QUESTION_DESCRIPTION = {
    'zh': '想问什么；留空列出在办的事。',
    'zh-TW': '想問什麼；留空列出在辦的事。',
    'en': 'What to ask; empty lists what is under way.',
    'ja': '尋ねたいこと。空なら進行中の用件を一覧します。',
    'ko': '묻고 싶은 것. 비우면 진행 중인 일을 나열합니다.',
    'ru': 'Вопрос; пусто — список того, что выполняется.',
    'es': 'Qué preguntar; vacío lista lo que está en marcha.',
    'pt': 'O que perguntar; vazio lista o que está em andamento.',
}

QUERY_TOOL_ID_DESCRIPTION = {
    'zh': '可选：短 ID，查详情。',
    'zh-TW': '可選：短 ID，查詳情。',
    'en': 'Optional short ID for details.',
    'ja': '任意。詳細用の短い ID。',
    'ko': '선택. 상세용 짧은 ID.',
    'ru': 'Необяз.: короткий ID задачи.',
    'es': 'Opcional: ID corto de tarea.',
    'pt': 'Opcional: ID curto da tarefa.',
}

# Tool results the main server produces by itself, when the task system
# could not be asked. They must not read as an acceptance.
# The request went out and no answer came back in time: the task brain may
# have taken it all the same. Saying "not handed over" here would have her
# dispatch it again.
TASK_TOOL_UNCERTAIN = {
    'zh': '任务系统还没回话，不确定这件事有没有交出去。不要说已经在办，也不要重新派发；稍后用查询确认。',
    'zh-TW': '任務系統還沒回話，不確定這件事有沒有交出去。不要說已經在辦，也不要重新派發；稍後用查詢確認。',
    'en': 'The task system has not answered yet, so it is not known whether this was handed over. Do not say it is under way and do not dispatch it again; check with a query in a moment.',
    'ja': 'タスクシステムからまだ応答がなく、この用件を渡せたかどうか分かりません。進めているとは言わず、もう一度任せることもせず、少ししてから照会で確かめてください。',
    'ko': '작업 시스템이 아직 응답하지 않아 이 일이 넘어갔는지 알 수 없습니다. 진행 중이라고 말하지 말고 다시 맡기지도 말고, 잠시 뒤 조회로 확인하세요.',
    'ru': 'Система задач пока не ответила, поэтому неизвестно, было ли это передано. Не говорите, что это выполняется, и не поручайте повторно; чуть позже проверьте запросом.',
    'es': 'El sistema de tareas aún no ha respondido, así que no se sabe si esto se entregó. No digas que está en marcha ni lo encargues de nuevo; compruébalo con una consulta en un momento.',
    'pt': 'O sistema de tarefas ainda não respondeu, então não se sabe se isto foi entregue. Não diga que está em andamento nem encarregue de novo; confira com uma consulta daqui a pouco.',
}

TASK_TOOL_UNREACHABLE = {
    'zh': '任务系统没有回应，这件事没有交出去。不要说已经在办。',
    'zh-TW': '任務系統沒有回應，這件事沒有交出去。不要說已經在辦。',
    'en': 'The task system did not respond; this was not handed over. Do not say it is under way.',
    'ja': 'タスクシステムから応答がなく、この用件は渡せていません。進めているとは言わないでください。',
    'ko': '작업 시스템이 응답하지 않아 이 일은 넘기지 못했습니다. 진행 중이라고 말하지 마세요.',
    'ru': 'Система задач не ответила; это не было передано. Не говорите, что это выполняется.',
    'es': 'El sistema de tareas no respondió; esto no se entregó. No digas que está en marcha.',
    'pt': 'O sistema de tarefas não respondeu; isto não foi entregue. Não diga que está em andamento.',
}

TASK_TOOL_QUERY_UNREACHABLE = {
    'zh': '任务系统没有回应，现在查不到。',
    'zh-TW': '任務系統沒有回應，現在查不到。',
    'en': 'The task system did not respond; nothing can be looked up right now.',
    'ja': 'タスクシステムから応答がなく、いまは確認できません。',
    'ko': '작업 시스템이 응답하지 않아 지금은 확인할 수 없습니다.',
    'ru': 'Система задач не ответила; сейчас ничего узнать нельзя.',
    'es': 'El sistema de tareas no respondió; ahora no se puede consultar.',
    'pt': 'O sistema de tarefas não respondeu; agora não dá para consultar.',
}

# A fixed command that the user can send when semantic verification is
# unavailable or unsure. The assistant's tool arguments never count as this command.
TASK_TOOL_CONFIRM_COMMANDS = {
    "zh": ("确认派发", "确认停止"),
    "zh-TW": ("確認派發", "確認停止"),
    "en": ("Confirm dispatch", "Confirm stop"),
    "ja": ("依頼を確認", "停止を確認"),
    "ko": ("작업 확인", "중지 확인"),
    "ru": ("Подтверждаю запуск", "Подтверждаю остановку"),
    "es": ("Confirmo encargar", "Confirmo detener"),
    "pt": ("Confirmo despachar", "Confirmo parar"),
}


TASK_TOOL_NEEDS_CONFIRMATION = {
    "zh": "还没有执行。请用户明确回复「确认派发：要办的事和目标」或「确认停止：任务编号」。",
    "zh-TW": "還沒有執行。請使用者明確回覆「確認派發：要辦的事和目標」或「確認停止：任務編號」。",
    "en": "Nothing was executed. Ask the user to reply with ‘Confirm dispatch: action and target’ or ‘Confirm stop: task ID’.",
    "ja": "まだ実行していません。ユーザーに「依頼を確認：操作と対象」または「停止を確認：タスクID」と返信するよう伝えてください。",
    "ko": "아직 실행하지 않았습니다. 사용자에게 ‘작업 확인: 작업 및 대상’ 또는 ‘중지 확인: 작업 ID’로 답해 달라고 하세요.",
    "ru": "Действие не выполнено. Попросите ответить «Подтверждаю запуск: действие и цель» или «Подтверждаю остановку: ID задачи».",
    "es": "Todavía no se ha ejecutado nada. Pide que responda «Confirmo encargar: acción y objetivo» o «Confirmo detener: ID de tarea».",
    "pt": "Nada foi executado. Peça para responder «Confirmo despachar: ação e alvo» ou «Confirmo parar: ID da tarefa».",
}


TASK_TOOL_EMPTY = {
    'zh': '没有说要办什么。',
    'zh-TW': '沒有說要辦什麼。',
    'en': 'Nothing was said about what to do.',
    'ja': '何をするかが書かれていません。',
    'ko': '무엇을 할지 말하지 않았습니다.',
    'ru': 'Не сказано, что нужно сделать.',
    'es': 'No se dijo qué hay que hacer.',
    'pt': 'Não foi dito o que fazer.',
}
