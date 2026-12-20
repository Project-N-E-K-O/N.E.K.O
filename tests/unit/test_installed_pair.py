"""Public typed work commands, with a synthetic clock and originals."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import action_confirm, goal_pair, install_stage
from tests.unit.test_installed_stage import answer_stage_offer
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_installed_work import _say

ASK = "短篇和封面的阶段目标，按已结算的工时先做哪个？"
FOLLOW = "刚才短篇和封面的取舍想好了吗？"
ADOPT = "把这件作品的下一阶段定为目标"
BUDGET = "给这件作品的阶段目标分配10分钟有效工时"
CANCEL = "撤销这件作品的阶段目标"


@pytest.mark.parametrize(("ask", "follow"), [
    (ASK, FOLLOW),
    ("封面與短篇的目標，哪個更優先？", "剛才封面與短篇的取捨想好了嗎？"),
    ("Which should we do first, the story or the cover?", "Have you decided between the cover and the story?"),
    ("短編と表紙、どっちから始めようか？", "表紙と短編、どっちを先にするか決めた？"),
    ("표지랑 단편 중에 뭐부터 할까?", "단편이랑 표지 중에 뭐부터 할지 정했어?"),
    ("С чего начнём, с рассказа или с обложки?", "Уже решила, с чего начать, с обложки или с рассказа?"),
    ("¿Qué hacemos primero, la portada o el cuento?", "¿Ya decidiste qué hacer primero, el cuento o la portada?"),
    ("O que fazemos primeiro, a capa ou o conto?", "Já decidiu o que fazer primeiro, o conto ou a capa?"),
])
def test_only_whole_comparisons(ask, follow):
    assert goal_pair.classify(ask) == "ask"
    assert goal_pair.classify(follow) == "follow"
    assert goal_pair.classify(f"「{ask}」") is None
    assert goal_pair.classify(ask + " " + CANCEL) is None


@pytest.mark.asyncio
async def test_adopt_both_compare_at_rest_and_cancel(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, life = open_role()
    owner.manager.session = object()
    owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    install_stage.install(owner)

    async def ask(text):
        read = _say(owner, text)
        await answer_stage_offer(owner)
        await owner.component("stage").settle()
        await life.settle()
        return json.loads(read())["role_observation"]

    try:
        _say(owner, "/neko work")
        _say(owner, "/neko journal")
        await life.settle()
        assert (await ask(ADOPT))["project_request"] == "applied"
        assert (await ask(BUDGET))["remaining_s"] == 600
        assert (await ask(ASK))["stage_comparison"] == "need_two_adopted_drafts"
        now[0] += 40
        _say(owner, "/neko cover")
        await life.settle()
        assert (await ask(ADOPT))["project_request"] == "applied"
        assert (await ask(BUDGET))["remaining_s"] == 600
        now[0] += 80
        _say(owner, "/neko rest")
        await life.desk._pending
        await life.settle()
        selected = life.work
        now[0] += 25
        result = await ask(ASK)
        assert result["stage_comparison"] == "ready"
        assert result["least_work_to_next_target"] == "cover"
        assert result["journal"] == {"target": 2, "work_needed_s": 860, "budget_remaining_s": 560, "shortfall_s": 300}
        assert result["cover"] == {"target": 2, "work_needed_s": 820, "budget_remaining_s": 520, "shortfall_s": 300}
        assert life.work is selected and life.pending_seconds() == 0
        assert selected.id not in repr(result)
        assert selected.content not in repr(result)
        assert (await ask("短篇的阶段目标是什么？"))["journal"] == result["journal"]
        assert await ask(FOLLOW) == result
        assert (await ask(CANCEL))["project_request"] == "applied"
        assert (await ask(FOLLOW))["stage_comparison"] == "unverified"
        assert (await ask(ASK))["stage_comparison"] == "need_two_adopted_drafts"
        assert (await ask(ADOPT))["project_request"] == "applied"
        read = _say(owner, ASK)
        assert json.loads(read())["role_observation"]["stage_comparison"] == "ready"
        peer = HobbyLedger(*life.identity, create=False)
        assert peer.change_stage_goal(life.work.goal, cancel=True)
        assert json.loads(read())["role_observation"] == {"stage_comparison": "unverified"}
    finally:
        await owner.aclose()
