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
    'zh': '派发外部工作，或查询没有现成工具可查的资料及状态。也用于补充、修改、叫停任务或转达用户答复。',
    'zh-TW': '派發外部工作，或查詢沒有現成工具可查的資料及狀態。也用於補充、修改、停止任務或轉達使用者的答覆。',
    'en': "Delegate outside work, or lookups and status checks without a matching tool. Also use this to add to, change, or stop a task, or pass along the user's answer.",
    'ja': '外部作業や、適切なツールがない調べ物・状態確認を任せます。タスクの追加、変更、中止、ユーザーの回答の伝達にも使います。',
    'ko': '외부 작업이나 바로 조회할 도구가 없는 정보·상태 확인을 맡깁니다. 작업 보완, 변경, 중지 및 사용자의 답 전달에도 씁니다.',
    'ru': 'Поручайте внешнюю работу, а также поиск сведений и проверку статуса без подходящего инструмента. Используйте для дополнения, изменения, остановки задачи или передачи ответа пользователя.',
    'es': 'Encarga trabajo externo, o búsquedas y comprobaciones de estado sin una herramienta adecuada. Sirve también para añadir, cambiar o parar una tarea, o transmitir la respuesta del usuario.',
    'pt': 'Delegue trabalho externo, ou buscas e verificações de status sem ferramenta adequada. Use também para acrescentar, mudar ou parar uma tarefa ou repassar a resposta do usuário.',
}

DISPATCH_TOOL_TASK_DESCRIPTION = {
    'zh': '一句话说清要办什么。',
    'zh-TW': '一句話說清楚要辦什麼。',
    'en': 'One sentence saying what to do.',
    'ja': '何をするかを一文で。',
    'ko': '무엇을 할지 한 문장으로.',
    'ru': 'Одно предложение: что сделать.',
    'es': 'Una frase que diga qué hacer.',
    'pt': 'Uma frase dizendo o que fazer.',
}

QUERY_TOOL_DESCRIPTION = {
    'zh': '查任务系统的任务及进度，或问它能不能办某事。',
    'zh-TW': '查任務系統的任務及進度，或問它能不能辦某件事。',
    'en': "Check the task system's own tasks or ask whether it can handle a request.",
    'ja': 'タスクシステム内の仕事や進捗を確認し、用件を引き受けられるかを尋ねます。',
    'ko': '작업 시스템의 작업과 진행 상황을 조회하거나, 어떤 일을 할 수 있는지 묻습니다.',
    'ru': 'Проверьте задачи и ход их выполнения в системе задач или спросите, может ли она выполнить поручение.',
    'es': 'Consulta las tareas del sistema y su avance, o pregunta si puede encargarse de algo.',
    'pt': 'Consulte as tarefas do sistema e o andamento, ou pergunte se ele pode cuidar de algo.',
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
