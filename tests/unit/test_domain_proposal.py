"""Local hobby evidence goes through the same role kernel as the built-in domains."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from main_logic.role_runtime import expression, resources, runtime, settings, supervisor
from main_logic.role_runtime.deliberation import INSTRUCTION, MessageReasoner
from main_logic.role_runtime.issues import Issue
from tests.unit.test_role_supervisor import collect, create as create, decide, reply, say

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
QUESTION = "这两张歌单哪张更适合现在的心情？"
FOLLOW = "/neko advice"


def _choice():
    return Issue(
        "hobby", "playlist_choice", ("listening", 1), QUESTION,
        (("mood", 1, "安静"), ("choices", 1, "钢琴或爵士")), current=lambda: True,
    )


async def test_installed_observer_shares_one_review_with_the_explicit_question(create):
    issue = _choice()
    removers = []

    def install_playlist(host):
        def observe(source):
            return host.offer(issue, source=source)

        removers.append(supervisor.register(
            host.owner, issue.purpose, lambda turn: issue if turn.text == QUESTION else None,
            policy=supervisor.Policy(observe=observe),
        ))

    owner, host, reason = create(domains=(install_playlist,))
    assert supervisor.install(owner, domains=(install_playlist,)) is host
    remove, = removers
    assert host.observe("unknown", source="brainstem") is None
    item = host.observe(issue.purpose, source="brainstem")
    assert item is not None and host.observe(issue.purpose, source="specialist") is item
    assert host.last is None
    read = say(owner, QUESTION)
    assert host.last is item and item.sources == {"expression", "specialist", "brainstem"}
    await collect(host)
    assert json.loads(read())["advice"]["suggestion"] == "Wait"
    remove()
    assert read() is None and host.observe(issue.purpose, source="specialist") is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("ready", [True, False])
async def test_transcript_claims_matching_domain_review_once(create, ready):
    owner, host, reason = create()
    issue = _choice()
    resolved = []

    def resolve(turn):
        resolved.append(turn.text)
        return issue if turn.text == QUESTION else None

    supervisor.register(owner, "playlist", resolve)
    item = supervisor.offer(owner, issue, source="specialist")
    assert item is not None and host.last is None
    if ready:
        await collect(host)
        assert item.status == "ready"

    readers = []
    expression.observe_voice(owner.manager, QUESTION, on_role_advice=readers.append)
    read, = readers
    assert read() is None and resolved == []
    await asyncio.sleep(0)
    assert host.last is item and item.sources == {"specialist", "expression"}
    assert resolved == [QUESTION]
    await collect(host)
    assert json.loads(read())["advice"]["suggestion"] == "Wait"
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
    reason.assert_awaited_once()


@pytest.mark.parametrize("change", ["same", "different_binding", "session", "facts"])
async def test_early_transcript_match_is_reused_only_for_its_subject(create, change):
    owner, host, reason = create(domains=())
    original = owner.manager.session = object()
    issue = _choice()
    current = issue
    voice_matches = []

    def resolve(turn):
        if turn.source == "voice":
            voice_matches.append(turn.text)
        if turn.text == QUESTION:
            return issue
        if turn.text == "再说说依据" and host.follows(current):
            return supervisor.Question(current, advice=False)
        return None

    supervisor.register(owner, issue.purpose, resolve)
    supervisor.register(owner, "alternative", lambda turn: issue if turn.text == "另一项" else None)
    say(owner, QUESTION)
    await collect(host)
    item = host.last
    if change == "session":
        owner.manager.session = object()
    readers = []
    voice = "另一项" if change == "different_binding" else QUESTION
    expression.observe_voice(owner.manager, voice, on_role_advice=readers.append)
    assert host._valid_request(SimpleNamespace(purpose=issue.purpose, intent_revision=item.serial))
    if change == "facts":
        current = replace(issue, facts=(("mood", 2, "轻快"),))
    owner.manager.session = original
    read = say(owner, "再说说依据")
    if change == "same":
        assert read and json.loads(read())["role_observation"]["mood"] == "安静"
    else:
        assert read is None
    await asyncio.sleep(0)
    assert readers[0]() is None and voice_matches == [voice]
    reason.assert_awaited_once()


async def test_voice_follow_up_cannot_reopen_a_removed_review(create):
    owner, host, reason = create(domains=())
    issue = _choice()
    remove = supervisor.register(owner, issue.purpose, lambda turn: issue if turn.text == QUESTION else None)
    assert say(owner, QUESTION)
    item = host.last
    readers = []
    expression.observe_voice(owner.manager, FOLLOW, on_role_advice=readers.append)
    assert host._valid_request(SimpleNamespace(purpose=issue.purpose, intent_revision=item.serial))
    remove()
    await asyncio.sleep(0)
    await collect(host)
    assert readers[0]() is None and host.last is None
    reason.assert_not_called()


@pytest.mark.parametrize("input_kind", ["bare", "native", "unrelated"])
async def test_unclaimed_domain_review_never_starts_after_other_input(create, input_kind):
    owner, host, reason = create()
    issue = _choice()
    supervisor.register(owner, "playlist", lambda turn: issue if turn.text == QUESTION else None)
    item = supervisor.offer(owner, issue, source="specialist")
    assert item is not None

    readers = []
    if input_kind == "bare":
        runtime.interrupt(owner.manager)
    elif input_kind == "native":
        expression.observe_voice(owner.manager, QUESTION)
    else:
        expression.observe_voice(owner.manager, "换个话题吧", on_role_advice=readers.append)
    await asyncio.sleep(0)
    assert host.last is None and host.read(item) is None
    assert all(read() is None for read in readers)
    await collect(host)
    reason.assert_not_called()
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 0


async def test_facts_transcript_keeps_the_queued_domain_review_without_promoting_it(create):
    owner, host, reason = create()
    issue = _choice()
    supervisor.register(owner, "playlist", lambda turn: supervisor.Question(issue, advice=False))
    item = supervisor.offer(owner, issue, source="specialist")
    readers = []
    expression.observe_voice(owner.manager, "歌单里有什么？", on_role_advice=readers.append)
    await asyncio.sleep(0)
    await collect(host)
    assert host.last is item and item.sources == {"specialist"}
    assert host.read(item)["suggestion"] == "Wait"
    read, = readers
    assert "advice" not in json.loads(read())
    reason.assert_awaited_once()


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
    await decide(owner, "别分析了。", "review_withdraw")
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


@pytest.mark.parametrize("name", ["playlist_choice", "playlist"])
@pytest.mark.parametrize("custom", [False, True])
async def test_unregister_retires_the_resolved_question_and_its_follow_up(create, name, custom):
    owner, host, reason = create()
    issue = _choice()
    remove = supervisor.register(
        owner, name, lambda turn: issue if turn.text == QUESTION else None,
        **({"policy": supervisor.Policy(require_all=True)} if custom else {}),
    )
    read = say(owner, QUESTION)
    item = host.last
    await collect(host)
    assert json.loads(read())["advice"]["suggestion"] == "Wait"
    follow = say(owner, FOLLOW)
    assert json.loads(follow())["advice"]["suggestion"] == "Wait"

    remove()
    assert follow() is None
    assert host.last is None and host.read(item) is None
    assert say(owner, FOLLOW) is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("registered", ["unrelated", "same_default", "custom"])
async def test_unregister_does_not_drop_an_independent_offer(create, registered):
    owner, host, reason = create()
    issue = _choice()
    name = issue.purpose if registered == "same_default" else "playlist"
    remove = supervisor.register(owner, name, lambda turn: None)
    if registered == "custom":
        supervisor.register(owner, issue.purpose, lambda turn: None, policy=supervisor.Policy(require_all=True))
    item = supervisor.offer(owner, issue, source="specialist")
    await collect(host)
    remove()
    assert host.read(item)["suggestion"] == "Wait"
    assert supervisor.offer(owner, issue, source="brainstem") is item
    assert host.last is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("policy", [supervisor.Policy(), supervisor.Policy(require_all=True)])
async def test_unregister_does_not_decline_the_issue_or_remove_another_registration(create, policy):
    owner, host, reason = create()
    issue = _choice()

    def resolve(turn):
        return issue if turn.text == QUESTION else None

    old_remove = supervisor.register(owner, issue.purpose, resolve, policy=policy)
    old = supervisor.offer(owner, issue, source="specialist")
    await collect(host)
    assert host.read(old) is not None
    old_remove()
    assert host.read(old) is None

    new_remove = supervisor.register(owner, issue.purpose, resolve, policy=policy)
    current = supervisor.offer(owner, issue, source="brainstem")
    assert current is not None and current is not old
    old_remove()
    assert say(owner, QUESTION) and host.last is current
    await collect(host)
    assert host.read(current)["suggestion"] == "Wait"
    new_remove()
    assert host.read(current) is None
    assert reason.await_count == 2


@pytest.mark.parametrize("prior", ["none", "pending", "ready"])
async def test_facts_only_question_never_starts_a_review_but_keeps_the_subject(create, prior):
    owner, host, reason = create(domains=())
    issue = replace(_choice(), facts=(("minutes", 1, "10"),))

    def resolve(turn):
        if turn.text == "还剩几分钟？":
            return supervisor.Question(issue, advice=False)
        if turn.text == "那具体怎么安排？":
            return host.last_question(issue.purpose)
        return None

    supervisor.register(owner, issue.purpose, resolve)
    existing = None
    if prior != "none":
        existing = host.offer(issue, source="specialist")
        if prior == "ready":
            await collect(host)

    read = say(owner, "还剩几分钟？")
    await collect(host)
    assert host.last is existing
    assert reason.await_count == int(existing is not None)
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == reason.await_count
    assert host.last_question(issue.purpose) is issue
    assert host.last_question("unrelated") is None
    assert json.loads(read())["role_observation"] == {"minutes": "10"}
    assert "advice" not in json.loads(read())
    strategy = say(owner, "那具体怎么安排？")
    await collect(host)
    reason.assert_awaited_once()
    assert json.loads(strategy())["advice"]["suggestion"] == "Wait"
    assert json.loads(say(owner, FOLLOW)())["advice"]["suggestion"] == "Wait"


@pytest.mark.parametrize("change", ["registration", "version", "topic", "reload", "session"])
async def test_facts_only_subject_expires_without_a_review(create, change):
    owner, host, reason = create(domains=())
    live = True
    owner.manager.session = object()
    issue = replace(_choice(), current=lambda: live)

    def resolve(turn):
        if turn.text == QUESTION:
            return supervisor.Question(issue, advice=False)
        return None

    remove = supervisor.register(owner, issue.purpose, resolve)
    read = say(owner, QUESTION)
    assert read() and host.last is None
    if change == "registration":
        remove()
        supervisor.register(owner, issue.purpose, resolve)
    elif change == "version":
        live = False
    elif change == "topic":
        await decide(owner, "换个话题吧", "review_withdraw")
    elif change == "reload":
        owner.manager._reload_generation = owner.reload_generation + 1
    else:
        owner.manager.session = object()
    assert read() is None and host.last_question(issue.purpose) is None
    await collect(host)
    reason.assert_not_called()


async def test_expired_review_does_not_block_fresh_facts_for_the_same_key(create, monkeypatch):
    owner, host, reason = create(domains=())
    old = _choice()
    now = old._start
    monkeypatch.setattr("main_logic.role_runtime.issues.monotonic", lambda: now)
    previous = host.offer(old, source="specialist")
    await collect(host)
    reason.assert_awaited_once()

    now += old.ttl + 1
    assert not host.valid(previous)
    fresh = replace(old, _start=now, facts=(("minutes", 1, "8"),))
    supervisor.register(owner, fresh.purpose, lambda _: supervisor.Question(fresh, advice=False))
    read = say(owner, "还剩几分钟？")
    await collect(host)
    assert json.loads(read())["role_observation"] == {"minutes": "8"}
    assert host.last_question(fresh.purpose) is fresh
    assert host.last is None
    now += fresh.ttl + 1
    assert read() is None and host.last_question(fresh.purpose) is None
    reason.assert_awaited_once()
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
