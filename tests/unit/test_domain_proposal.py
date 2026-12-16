"""Local hobby evidence goes through the same role kernel as the built-in domains."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from main_logic.role_runtime import expression, resources, runtime, settings, supervisor
from main_logic.role_runtime.deliberation import INSTRUCTION, MessageReasoner
from main_logic.role_runtime.issues import Issue
from tests.unit.test_role_supervisor import collect, create as create, reply, say

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
QUESTION = "这两张歌单哪张更适合现在的心情？"
FOLLOW = "刚才的建议呢？"


def _choice():
    return Issue(
        "hobby", "playlist_choice", ("listening", 1), QUESTION,
        (("mood", 1, "安静"), ("choices", 1, "钢琴或爵士")), current=lambda: True,
    )


@pytest.mark.parametrize("first", ["expression", "specialist", "brainstem"])
async def test_domain_proposal_becomes_the_follow_up_subject_once(create, monkeypatch, first):
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    owner, host, reason = create()
    issue = _choice()
    supervisor.register(owner, "playlist", lambda turn: issue if turn.text == QUESTION else None)
    items = []
    for source in dict.fromkeys((first, "expression", "specialist", "brainstem")):
        if source == "expression":
            items.append(supervisor.propose(owner, issue))
        else:
            items.append(supervisor.offer(owner, issue, source=source))
    item = items[0]
    assert item is not None and all(other is item for other in items)
    assert item.sources == {"expression", "specialist", "brainstem"}
    assert supervisor.propose(owner, issue) is item
    assert item.proposed is (first == "expression")
    reason.assert_not_called()
    await collect(host)
    assert item.status == "ready"
    follow = say(owner, FOLLOW)
    assert follow is not None and json.loads(follow())["advice"]["suggestion"] == "Wait"
    assert host.last is item
    assert json.loads(say(owner, QUESTION)())["advice"]["conditions"] == "Same deadline"
    assert host.last is item and follow() is None
    assert say(owner, "别分析了。") is None
    assert say(owner, FOLLOW) is None
    assert supervisor.propose(owner, issue) is None
    assert supervisor.offer(owner, issue, source="brainstem") is None
    reason.assert_awaited_once_with(QUESTION, {"mood": "安静", "choices": "钢琴或爵士"})
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1


async def test_disabled_proposal_does_not_disable_a_registered_question(create):
    owner, host, reason = create()
    issue = _choice()
    supervisor.register(owner, "playlist", lambda turn: issue if turn.text == QUESTION else None)
    assert supervisor.propose(owner, issue) is None
    assert say(owner, FOLLOW) is None
    reason.assert_not_called()
    read = say(owner, QUESTION)
    assert json.loads(read())["role_observation"] == {"mood": "安静", "choices": "钢琴或爵士"}
    await collect(host)
    assert json.loads(read())["advice"]["suggestion"] == "Wait"
    reason.assert_awaited_once()


async def test_mismatched_or_stale_proposal_cannot_rebind_a_registered_question(create, monkeypatch):
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    owner, host, reason = create()
    revision = 1
    issue = replace(_choice(), current=lambda: revision == 1)
    supervisor.register(owner, "playlist", lambda turn: issue if turn.text == QUESTION else None)
    read = say(owner, QUESTION)
    original = host.last
    await collect(host)
    assert json.loads(read())["advice"]["suggestion"] == "Wait"
    other = replace(issue, question="这两张歌单哪张更适合跳舞？")
    assert supervisor.propose(owner, other) is None
    assert host.last is original and host.valid(original)
    revision += 1
    assert read() is None and supervisor.propose(owner, issue) is None
    assert say(owner, FOLLOW) is None
    assert host.read(original) is None
    reason.assert_awaited_once()


@pytest.mark.usefixtures("create")
async def test_registered_policy_is_local_to_one_role_and_preserves_raw_evidence(monkeypatch):
    facts = {"mood": "安静", "choices": "钢琴或爵士"}
    instruction = "Compare both playlists.\n" + INSTRUCTION
    projected = {"summary": "安静：钢琴或爵士"}
    seen = []
    partial = {"mood": facts["mood"]}
    citations = iter((facts, partial, partial))

    async def answer(system, data):
        seen.append((system, json.loads(data)))
        return reply("", next(citations))

    monkeypatch.setattr(settings, "configured_reasoner", lambda: MessageReasoner(answer))
    policy = supervisor.Policy(
        instruction=lambda _: instruction,
        require_all=True,
        project=lambda issue, values: {"summary": values["mood"] + "：" + values["choices"]},
    )
    # Reopening the same character must not revive a previous registration.
    for rule, status in ((policy, "ready"), (policy, "invalid_advice"), (None, "ready")):
        manager = SimpleNamespace(name="A")
        manager._role_runtime = owner = runtime.RoleRuntime(manager, "A")
        try:
            expression.install(owner)
            host = supervisor.install(owner)
            supervisor.register(
                owner, "playlist_choice", lambda turn: _choice() if turn.text == QUESTION else None,
                **({"policy": rule} if rule else {}),
            )
            read = say(owner, QUESTION)
            await collect(host)
            assert host.last.status == status
            payload = json.loads(read())
            assert payload["role_observation"] == (projected if rule else facts)
            assert ("advice" in payload) == (status == "ready")
        finally:
            await owner.aclose()

    assert [system for system, _ in seen] == [instruction, instruction, INSTRUCTION]
    assert [body for _, body in seen] == [{"question": QUESTION, "facts": facts}] * 3
