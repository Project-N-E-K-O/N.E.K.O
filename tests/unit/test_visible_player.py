"""One selected caption track, no future timing or trusted voice gap."""

import asyncio
from types import SimpleNamespace

import pytest

from main_logic.role_runtime import runtime, resources
from main_logic.role_runtime.viewing_branch import ViewingBranch
from main_logic.watch_together import caption_reader
from main_logic.watch_together.caption_activity import ReadingBudget
from main_logic.watch_together.visible_player import VisiblePlayer

pytestmark = pytest.mark.asyncio


@pytest.fixture
def player(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    p = SimpleNamespace(
        now=0.0, seq=0, selected=True, analysis=True, calls=[], budget=ReadingBudget(4),
        release=asyncio.Event(), waiting=asyncio.Event(), stopped=asyncio.Event(),
    )
    p.manager = SimpleNamespace(
        session=SimpleNamespace(), _can_release_proactive=lambda: True, lanlan_name="K",
        character_basic_config={"K": {"_reserved": {"character_uid": "a" * 32}}},
    )
    owner = runtime.get_runtime(p.manager)
    owner.component("work").select("game", invited=True)
    p.host = VisiblePlayer(
        p.manager, current=lambda: p.selected and p.analysis, budget=p.budget,
        cfg={"model": "offline"}, persona="", character="K", language="zh", clock=lambda: p.now,
        branch=ViewingBranch(p.manager),
    )

    async def review(**kw):
        if not kw["before_request"]():
            return None
        p.calls.append(kw["lines"])
        p.waiting.set()
        try:
            await p.release.wait()
        finally:
            p.stopped.set()
        return {"setup": 0, "line": "说好的只吃一碗呢？"}

    monkeypatch.setattr(caption_reader, "review", review)

    def send(position=0, cue=None, kind="frame", **kwargs):
        p.seq += 1
        p.now += 0.25
        p.host.observe(dict(
            {"position": position, "kind": kind, "seq": p.seq, "rate": 1, "cue": cue}, **kwargs,
        ))

    p.send = send
    p.a = {"key": "1", "text": "真的只吃一碗", "start": 0, "end": 0.5}
    p.b = {"key": "2", "text": "结果又添了三碗", "start": 0.5, "end": 1}
    yield p
    p.host.close()
    owner.revoke()


async def pair(p, *, wait=False):
    if not wait:
        p.release.set()
    p.send(0, p.a, "resume")
    p.send(0.25, p.a)
    p.send(0.5, p.b)
    await asyncio.wait_for(p.waiting.wait(), 1)
    await asyncio.sleep(0)


@pytest.mark.parametrize("hold", [True, False, 1, None, "true"])
async def test_stationary_pause_is_explicit_and_never_preserves_pending_text(player, hold):
    await pair(player)
    assert player.host.prepared
    player.send(kind="pause", hold=hold)
    assert player.host.closed is (hold is not True)
    assert not player.host.prepared and player.host.read() is None
    assert player.budget.discarded == 1


@pytest.mark.parametrize("position, expected", [(1.25, True), (1.5, False)])
async def test_before_request_reserves_real_time_at_double_speed(player, monkeypatch, position, expected):
    p = player
    admitted = []

    async def review(**kw):
        # Setup has yielded until the old reader has only (3.5-position)/2
        # seconds left, minus local queue delay. Do not read a future cue.
        p.send(position, rate=2)
        p.now += .73
        admitted.append(kw["before_request"]())

    monkeypatch.setattr(caption_reader, "review", review)
    p.send(0, p.a, "resume", rate=2)
    p.send(.5, p.b, rate=2)
    await p.host._reader._task
    assert admitted == [expected]
    assert p.budget.attempts == int(expected)
    assert p.budget.short_window == int(not expected)


@pytest.mark.parametrize("change", ["same-exchange", "revised-question", "later-scene"])
async def test_recreated_native_cues_after_seek(player, change):
    p = player
    await pair(p)
    p.send(1)
    item = p.host.read()
    assert item and p.host.claim(item) and p.host.receipt(item)
    p.send(kind="pause")
    # A seek rebuilds both cue objects. A small timestamp shift alone is
    # not a new exchange, while a new question can change the same reply.
    start = {"same-exchange": .005, "revised-question": 0, "later-scene": 10}[change]
    a = dict(p.a, key="3", start=start, end=start + .5)
    b = dict(p.b, key="4", start=start + .5, end=start + 1)
    if change == "revised-question":
        a["text"] = "不是说一口都不吃吗？"
    p.send(start, a, "resume", rate=2)
    p.send(start + .5, b, rate=2)
    if p.host._reader._task:
        await p.host._reader._task
    assert p.host.read() is None
    p.send(start + 1, rate=2)
    another = change != "same-exchange"
    assert not p.host.closed and (p.host.read() is not None) == another
    assert len(p.calls) == p.budget.attempts == 1 + int(another)


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("end", [.875, 1.25])
async def test_sent_retime_reuses_one_request_until_actual_end(player, prepared, end):
    p = player
    await pair(p, wait=not prepared)
    reader = p.host._reader
    old_task, old_item = reader._task, reader._reaction
    revised = dict(p.b, end=end)
    p.send(.75, revised)
    p.release.set()
    if old_task:
        await asyncio.gather(old_task, return_exceptions=True)
    assert p.host.read() is None
    if end > 1:
        p.send(1, revised)
        assert p.host.read() is None
    p.send(end)
    item = p.host.read()
    assert item and item.evidence.result.end_s == end
    if old_item:
        assert not p.host.claim(old_item)
    assert p.host.claim(item) and p.host.receipt(item)
    assert p.budget.presented == p.budget.prepared == 1
    assert p.budget.reviews == p.budget.attempts == len(p.calls) == 1


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("boundary", ["expired", "interrupted", "words"])
async def test_sent_retime_does_not_revive_obsolete_request(player, prepared, boundary):
    p = player
    await pair(p, wait=not prepared)
    old_task = p.host._reader._task
    if boundary == "expired":
        p.now += 2  # The old playback lease lapsed before the correction.
    elif boundary == "interrupted":
        p.host.interrupt()
    revised = dict(p.b, end=1.25)
    p.send(.75, revised)
    if boundary == "words":
        p.send(.875, dict(revised, text="其实就吃了半碗"))
    p.release.set()
    if old_task:
        await asyncio.gather(old_task, return_exceptions=True)
    p.send(1.25)
    assert not p.host.read() and not p.budget.presented
    assert p.budget.reviews == p.budget.attempts == len(p.calls) == 1


async def test_actual_reveal_claim_receipt_and_replay(player):
    p = player
    await pair(p)
    p.send(0.75, p.b)
    assert p.calls == [(p.a["text"], p.b["text"])] and p.host.read() is None
    p.send(1)
    item = p.host.read()
    assert item and p.budget.presented == 0
    assert not p.host.receipt(item)
    assert p.host.claim(item) and not p.host.claim(item)
    assert p.host.receipt(item) and not p.host.receipt(item)
    p.send(kind="pause")
    await pair(p)
    p.send(1)
    assert p.host.read() is None and p.budget.presented == p.budget.attempts == 1


@pytest.mark.parametrize("change", [
    "pause", "revoke", "seek", "closed", "hidden", "withdraw", "session", "quiet", "user",
    "stale", "changed", "order", "ended_early", "next", "future", "metadata", "bad_clock",
])
async def test_abandon_even_while_reviewing(player, change):
    p = player
    await pair(p, wait=True)
    if change in ("pause", "revoke"):
        p.send(kind=change)
    elif change == "seek":
        p.send(12, kind="resume")
    elif change == "closed":
        p.host.close()
    elif change == "hidden":
        p.selected = False
    elif change == "withdraw":
        p.analysis = False
    elif change == "session":
        p.manager.session = SimpleNamespace()
    elif change == "quiet":
        p.manager._role_runtime.component("work").control("quiet", True)
    elif change == "user":
        p.manager.last_user_engagement_time = 1
    elif change == "stale":
        p.now += 10
    elif change == "changed":
        p.send(0.75, {**p.b, "text": "其实一口没吃"})
    elif change == "order":
        p.send(0.75, p.b, seq=p.seq + 2)
    elif change == "ended_early":
        p.send(0.75)
    elif change == "next":
        p.send(1, {"key": "3", "text": "散场", "start": 1, "end": 2})
    elif change == "future":
        p.send(0.75, {**p.b, "start": 1})
    elif change == "metadata":
        p.send(0.75, p.b, gap=10)
    elif change == "bad_clock":
        p.send(0.75, p.b, rate=float("nan"))
    p.release.set()
    await asyncio.wait_for(p.stopped.wait(), 1)
    p.send(1)
    assert p.host.read() is None and p.budget.presented == 0
    assert p.budget.attempts == 1


@pytest.mark.parametrize("attribute", ["analysis", "selected"])
async def test_denied_first_frame_or_before_dispatch_never_calls_reader(player, attribute):
    p = player
    p.send(0, p.a, "resume")
    p.send(0.5, p.b)
    setattr(p, attribute, False)
    await asyncio.sleep(0)
    assert not p.calls
    p.send(1)
    setattr(p, attribute, True)
    p.send(0, p.a, "resume")
    p.send(0.5, p.b)
    await asyncio.sleep(0)
    assert not p.calls and not p.budget.attempts


@pytest.mark.parametrize("rate", [1, 2])
async def test_replacement_uses_rate_of_first_advancing_sample(player, rate):
    p = player
    await pair(p, wait=True)
    p.send(0.75, p.b)
    changed = {"key": "3", "text": "结果又添了五碗", "start": 1, "end": 2}
    p.send(1, changed)
    await asyncio.wait_for(p.stopped.wait(), 1)
    await asyncio.sleep(0)
    p.release.set()
    p.send(1.25, changed, rate=rate)
    await asyncio.sleep(0)
    assert len(p.calls) == 2 and p.calls[1][-1] == changed["text"]


async def test_paired_reveal_uses_bodies_for_scripts_and_keeps_speakers():
    from main_logic.watch_together.caption_text import paired_reveal

    question = "冠军是谁？\nWho won?"
    lead = "Mira: 冠军是……\nMira: The winner is..."
    answer = "Mira: 小乔。\nMira: Qiao."
    assert paired_reveal(question, lead, answer)
    assert not paired_reveal(question, lead, answer.replace("Mira", "Anna", 1))
    assert not paired_reveal(question, lead, "\n".join(reversed(answer.splitlines())))


async def test_replaced_subtitle_is_not_a_setup(player):
    p = player
    p.send(0, {**p.a, "end": 2}, "resume")
    p.send(0.5, {**p.b, "start": 0, "end": 2})
    await asyncio.sleep(0)
    assert not p.calls


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("before, after", [(1, 2), (.5, 2), (2, 1)])
@pytest.mark.parametrize("boundary", ["in-time", "expired", "seek", "backward", "gap-speed"])
async def test_native_speed_change_before_reveal_keeps_one_wall_window(player, prepared, before, after, boundary):
    p = player

    def frame(pos, wall, speed, cue=None, kind="frame"):
        p.now = wall - .25  # send() advances the fixture clock by a quarter second.
        p.send(pos, cue, kind, rate=speed)

    frame(0, 0, before, p.a, "resume")
    frame(.25, .25 / before, before, p.a)
    frame(.5, .5 / before, before, p.b)
    await asyncio.wait_for(p.waiting.wait(), 1)
    if prepared:
        p.release.set()
        await asyncio.sleep(0)
        assert p.host.prepared and not p.host.read()
    frame(.75, .75 / before, after, p.b)
    assert p.host.read() is None
    reveal = .75 / before + .25 / after
    frame(1, reveal, after)
    for i in range(1, 7):
        frame(1 + after * i / 8, reveal + i / 8, after)
    if boundary == "expired":
        for i in range(7, 11):
            frame(1 + after * i / 8, reveal + i / 8, after)
    elif boundary == "seek":
        frame(12, reveal + .875, after, kind="resume")
    elif boundary == "backward":
        frame(.25, reveal + .875, after)
    elif boundary == "gap-speed":
        frame(1 + after * .875, reveal + .875, before)
    p.release.set()
    await asyncio.wait_for(p.stopped.wait(), 1)
    await asyncio.sleep(0)
    assert len(p.calls) == p.budget.attempts == 1
    item = p.host.read()
    if boundary == "in-time":
        assert item and item.evidence.until_s == 1 + after * 1.25
        assert p.host.claim(item) and p.host.receipt(item)
    else:
        assert not item
    p.host.close()


async def test_slowing_playback_cannot_extend_time_since_reveal(player):
    p = player
    await pair(p)
    p.send(.75, p.b, rate=0.5)  # Change during the cue, before the reveal.
    p.send(1, rate=0.5)
    assert p.host.read() is not None
    for i in range(1, 7):
        p.send(1 + i / 8, rate=0.5)
    assert p.host.read() is None
    assert not p.host.prepared
    assert p.budget.expired == p.budget.discarded == 1
    p.host.close()
    assert p.budget.discarded == 1


async def test_consent_lost_at_dispatch_retires_old_context(player):
    p = player
    p.send(0, p.a, "resume")
    p.send(0.5, p.b)
    p.analysis = False
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    p.analysis = True
    p.send(1, {"key": "3", "text": "结果又吃了两碗", "start": 1, "end": 2})
    await asyncio.sleep(0)
    assert not p.calls and not p.budget.attempts


@pytest.mark.parametrize("signal", ["vad", "native", "independent", "reply"])
async def test_never_retry_a_caption_first_seen_while_busy(player, signal):
    p = player
    p.send(0, p.a, "resume")
    session = p.manager.session
    p.manager._asr_route_mode = "independent" if signal == "independent" else "native"
    session._client_vad_active = signal == "vad"
    session._voice_handoff_input_open = signal == "native"
    session._voice_handoff_input_generation = session._connection_generation = 1
    session._response_arbiter = SimpleNamespace(is_busy=signal == "reply")
    p.manager._independent_asr_user_turn_active = lambda: signal == "independent"
    p.send(0.5, p.b)
    session._client_vad_active = session._response_arbiter.is_busy = False
    session._connection_generation = 2
    p.manager._independent_asr_user_turn_active = lambda: False
    p.manager.session._user_recent_activity_time = 1
    p.send(0.75, p.b)
    await asyncio.sleep(0)
    assert not p.calls
    p.send(1, {"key": "3", "text": "结果又添了三碗", "start": 1, "end": 2})
    p.release.set()
    await asyncio.wait_for(p.stopped.wait(), 1)
    assert p.budget.attempts == 1


@pytest.mark.parametrize("setup,ending,transition", [
    ("窗外下雨", "桌边放着一本书", "end"),
    ("我不饿", "再来两碗", "end"),
    ("我不饿", "再来两碗。", "punctuated"),
    ("我不饿", "再来两碗", "edited"),
    ("我不饿", "再来两碗", "third"),
    ("我不饿", "嗯", "end"),
    ("选哪个", "左", "end"),
    ("选哪个", "左边", "end"),
    ("选哪个？", "左。", "end"),
    ("左", "右边。", "end"),
    ("A", "B", "end"),
])
async def test_short_exchange_gets_one_paced_opportunity(player, monkeypatch, setup, ending, transition):
    p = player

    async def abstain(**kw):
        assert kw["before_request"]()
        p.calls.append(kw["lines"])
        kw["job"]["caption_outcome"] = "abstained"

    monkeypatch.setattr(caption_reader, "review", abstain)
    expected = (setup, ending)
    p.send(0, dict(p.a, text=setup), "resume")
    p.send(.5, dict(p.b, text="再来一碗" if transition == "edited" else ending))
    await asyncio.sleep(0)
    p.send(.75, dict(p.b, text=ending))
    await asyncio.sleep(0)
    assert p.calls == ([expected] if transition == "punctuated" else [])
    if transition == "third":
        # A new line took the place of the gap. Do not queue the old pair.
        expected += ("顺便打包",)
        p.send(1, dict(key="3", start=1, end=1.5, text=expected[-1]))
        await asyncio.sleep(0)
        p.send(1.5)
    else:
        p.send(1)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert p.calls == [expected] and not p.budget.available(context=True)
    p.send(1.625 if transition == "third" else 1.125)
    await asyncio.sleep(0)
    assert p.budget.attempts == p.budget.abstained == 1
    assert p.host.read() is None and not p.budget.presented


@pytest.mark.parametrize("boundary", [
    "no_end", "early", "interrupted", "expired", "paced", "repeated", "punctuation", "same_letter",
])
async def test_normal_end_cannot_restore_ineligible_short_exchanges(player, boundary):
    p = player
    p.release.set()
    if boundary == "paced":
        assert p.budget.spend(context=True)
    ending = {"repeated": "我不饿", "punctuation": "……", "same_letter": "左"}.get(boundary, "再来两碗")
    p.send(0, dict(p.a, text="左" if boundary == "same_letter" else "我不饿"), "resume")
    p.send(.5, dict(p.b, text=ending))
    await asyncio.sleep(0)
    if boundary == "interrupted":
        p.host.interrupt()
    if boundary == "early":
        p.send(.75)
        assert p.host.closed
    elif boundary != "no_end":
        p.send(1)
        if boundary == "expired":
            # Playback moves on before a prepared request can be dispatched.
            for pos in (1.5, 2, 2.25):
                p.send(pos)
            assert not p.host.closed
    await asyncio.sleep(0)
    assert not p.calls and p.budget.attempts == int(boundary == "paced")
    assert not p.host.read()


@pytest.mark.parametrize("ending, count, outcome", [
    ("左", 2, "read"), ("B?", 3, "read"), ("左边", 2, "read"),
    ("左", 2, "interrupted"), ("左", 3, "paced"), ("左", 2, "early"),
    ("左", 2, "expired"), ("左", 3, "no_setup"),
])
async def test_deferred_caption_split_across_native_ids(player, ending, count, outcome):
    p = player
    p.release.set()
    setup = ending if outcome == "no_setup" else "选哪个"
    p.send(0, dict(p.a, text=setup), "resume")
    for i in range(count):
        start = .5 + i * .5
        p.send(start, dict(key=str(i + 2), start=start, end=start + .5, text=ending))
        await asyncio.sleep(0)
        assert not p.calls and not p.budget.attempts

    if outcome == "interrupted":
        p.host.interrupt()
    if outcome == "paced":
        assert p.budget.spend(context=True)
    end = start + .5
    if outcome == "early":
        p.send(end - .25)
        assert p.host.closed
    else:
        p.send(end)
        if outcome == "expired":
            for offset in (.5, 1, 1.25):
                p.send(end + offset)
        await asyncio.sleep(0)
        if outcome != "expired":
            p.send(end + .125)
        await asyncio.sleep(0)
    if outcome == "read":
        assert len(p.calls) == 1
        assert p.calls[0][0] == setup and p.calls[0][-1] == ending
        assert not p.budget.available(context=True)
        assert p.host.read()
    else:
        assert not p.calls and p.host.read() is None
    assert p.budget.attempts == int(outcome in {"read", "paced"})


@pytest.mark.parametrize("case", ["untouched", "extended", "third_copy", "changed", "interrupted", "paced", "abstained"])
async def test_duration_adjustment_keeps_the_same_native_answer(player, monkeypatch, case):
    p = player

    async def abstain(**kw):
        assert kw["before_request"]()
        p.calls.append(kw["lines"])
        kw["job"]["caption_outcome"] = "abstained"

    monkeypatch.setattr(caption_reader, "review", abstain)
    if case == "paced":
        assert p.budget.spend(context=True)
    text = "左边。" if case == "abstained" else "左边"
    answer = dict(p.b, text=text)
    p.send(0, dict(p.a, text="选哪个"), "resume")
    p.send(.5, answer)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    previously_sent = int(case == "abstained")
    assert len(p.calls) == previously_sent
    end = 1 if case == "untouched" else 1.25
    p.send(.75, dict(answer, end=end))
    copy = dict(answer, key="3", start=end, end=end + .5)
    p.send(end, copy)
    await asyncio.sleep(0)
    assert len(p.calls) == previously_sent
    if case == "third_copy":
        p.send(end + .125, dict(copy, end=end + .75))
        copy = dict(copy, key="4", start=end + .75, end=end + 1.25)
        p.send(copy["start"], copy)
    elif case == "interrupted":
        p.host.interrupt()
    elif case == "changed":
        copy = dict(copy, text="右边")
        p.send(end + .25, copy)
    await asyncio.sleep(0)
    assert len(p.calls) == previously_sent
    p.send(copy["end"])
    await asyncio.sleep(0)
    p.send(copy["end"] + .125)
    await asyncio.sleep(0)
    assert len(p.calls) == int(case not in {"interrupted", "paced"})
    if p.calls:
        assert p.calls[0][-1] == copy["text"]
        assert not p.budget.available(context=True)
    assert p.budget.attempts == len(p.calls) + int(case == "paced")


async def test_edited_fragment_can_qualify_as_one_character_at_its_end(player):
    p = player
    p.release.set()
    p.send(0, dict(p.a, text="选哪个"), "resume")
    p.send(.5, dict(p.b, text="……"))
    p.send(.75, dict(p.b, text="左"))
    assert p.budget.attempts == 0
    p.send(1)
    await asyncio.sleep(0)
    assert p.calls == [("选哪个", "左")]
    assert not p.budget.available(context=True)


@pytest.mark.parametrize("revision", ["stable", "updated", "paced", "punctuation"])
async def test_single_character_on_third_cue_waits_for_actual_end(player, revision):
    p = player
    p.release.set()
    paced = revision == "paced"
    if paced:
        assert p.budget.spend(context=True)
    p.send(0, dict(p.a, text="分岔到了"), "resume")
    p.send(.5, dict(p.b, text="选哪个"))
    answer = dict(key="3", start=1, end=1.5, text="？？" if revision == "punctuation" else "左")
    p.send(1, answer)
    await asyncio.sleep(0)
    if revision == "updated":
        answer = dict(answer, text="右")
    p.send(1.125, answer)
    p.send(1.25, answer)
    await asyncio.sleep(0)
    assert not p.calls and p.budget.attempts == int(paced)
    p.send(1.5)
    await asyncio.sleep(0)
    p.send(1.625)
    await asyncio.sleep(0)
    eligible = revision in {"stable", "updated"}
    expected = ("分岔到了", "选哪个", answer["text"])
    assert p.calls == ([expected] if eligible else [])
    assert p.budget.attempts == int(eligible) + int(paced)
    assert p.budget.available(context=True) is (revision == "punctuation")


@pytest.mark.parametrize("first", ["他说这回只吃一碗", "这回只吃一碗？"])
@pytest.mark.parametrize("confirm", ["stable", "gap"])
async def test_edited_native_payoff_reads_only_the_final_words(player, first, confirm):
    p = player
    p.release.set()
    partial = {**p.b, "text": "呃"}
    p.send(0, {**p.a, "text": first}, "resume")
    p.send(0.5, partial)
    await asyncio.sleep(0)
    # A lone character can still be growing, even after a question.
    # Don't spend on the first fragment or the changing number.
    p.send(0.625, {**p.b, "text": "结果又添了两碗"})
    await asyncio.sleep(0)
    p.send(0.75, p.b)
    p.send(0.75, p.b)
    await asyncio.sleep(0)
    assert p.budget.attempts == 0 and not p.host.read()
    if confirm == "stable":
        p.send(0.875, p.b)
        await asyncio.sleep(0)
        assert p.budget.attempts == 1 and p.host.read() is None
    p.send(1)
    await asyncio.sleep(0)
    item = p.host.read()
    assert p.calls == [(first, p.b["text"])]
    assert item and p.host.claim(item) and p.host.receipt(item)
    p.send(1.125)
    assert not p.host.read() and p.budget.presented == p.budget.attempts == 1

@pytest.mark.parametrize("pending", [True, False])
async def test_adjacent_native_copy_never_renews_a_pending_or_prepared_verdict(player, pending):
    p = player
    await pair(p, wait=pending)
    old = p.host._reader._reaction
    assert (old is None) == pending
    p.send(.75, p.b)
    repeated = dict(p.b, key="3", start=1, end=1.5)
    p.send(1, repeated)
    assert not p.host.prepared
    if pending:
        await asyncio.wait_for(p.stopped.wait(), .5)
        p.release.set()
        p.send(1.25, repeated)
        p.send(1.5, dict(repeated, key="4", start=1.5, end=2, text="结果今天全店免单？"))
    await asyncio.sleep(0)
    assert len(p.calls) == p.budget.attempts == 2
    if old is not None:
        assert p.host.prepared and not p.host.claim(old)
    assert p.budget.presented == 0
    p.host.close()


async def test_unmodified_fragments_leave_burst_for_the_next_reveal(player, monkeypatch):
    p = player
    p.budget.limit = 360

    async def abstain(**kw):
        assert kw["before_request"]()
        p.calls.append(kw["lines"])
        kw["job"]["caption_outcome"] = "abstained"

    monkeypatch.setattr(caption_reader, "review", abstain)
    p.send(0, p.a, "resume")
    for i in range(72):
        start = .5 + i * .25
        p.send(start, dict(p.b, key=str(i + 2), start=start, end=start + .25))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert not p.host.closed
    assert p.budget.attempts == 1 and p.budget.suppressed == 0
    payoff = dict(key="74", text="结果今天全店免单？", start=18.5, end=19)
    p.send(18.5, payoff)
    await asyncio.sleep(0)
    assert p.calls[-1][-1] == payoff["text"] and p.budget.attempts == 2
    # Folding a repeated line doesn't let its original ID return out of order.
    p.send(19, dict(p.b, key="72", start=19, end=19.5))
    assert p.host.closed


@pytest.mark.parametrize("setup,ending", [
    ("我不饿。", "再来两碗。"),
    ("我一口甜的都不碰。", "老板，来块提拉米苏。"),
    ("Keine Tiere im Haus.", "Hier wohnt jetzt ein Hund."),
])
async def test_complete_exchange_reaches_review_without_textual_overlap(player, setup, ending):
    p = player
    p.a["text"], p.b["text"] = setup, ending
    await pair(p)
    assert p.calls == [(setup, ending)]
    assert p.budget.attempts == 1
    assert not p.host.read()  # Still visible. A model verdict cannot preempt the reveal.
    p.send(1)
    assert p.host.read()


@pytest.mark.parametrize("ending", ["这次轮到谁？", "Ваш выход?", "一切照常……", "あと少し..."])
async def test_ending_shape_cannot_veto_a_paced_window_or_force_a_reaction(player, monkeypatch, ending):
    p = player

    async def abstain(**kw):
        assert kw["before_request"]()
        p.calls.append(kw["lines"])
        kw["job"]["caption_outcome"] = "abstained"

    monkeypatch.setattr(caption_reader, "review", abstain)
    p.send(0, dict(p.a, text="钟摆停下"), "resume")
    p.send(.5, dict(p.b, text="花落无声"))
    p.send(1, dict(key="3", start=1, end=1.5, text=ending))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert p.calls == [("钟摆停下", "花落无声", ending)]
    assert not p.budget.available(context=True)
    assert p.budget.available() and p.budget.attempts == 1
    p.send(1.5)
    assert not p.host.read() and not p.budget.presented


async def test_dense_unpunctuated_cues_get_bounded_review_and_leave_room_for_a_question(player, monkeypatch):
    p = player
    p.budget.limit = 360

    async def abstain(**kw):
        assert kw["before_request"]()
        p.calls.append(kw["lines"])
        kw["job"]["caption_outcome"] = "abstained"

    monkeypatch.setattr(caption_reader, "review", abstain)
    for i in range(40):
        text = chr(0x4e80 + i * 2) + chr(0x4e81 + i * 2)
        p.send(i / 4, dict(key=str(i), text=text, start=i / 4, end=(i + 1) / 4),
               "resume" if not i else "frame")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert not p.host.closed
    assert p.budget.attempts == len(p.calls) == 1
    p.send(10, dict(key="40", start=10, end=10.5, text="在哪儿？"))
    await asyncio.sleep(0)
    p.send(10.5, dict(key="41", start=10.5, end=11, text="门外。"))
    await asyncio.sleep(0)
    assert len(p.calls) == p.budget.attempts == 2
    assert p.calls[-1][-1] == "门外。"
    assert not p.host.prepared



async def test_context_and_highlights_share_spend_across_a_burst_and_window(monkeypatch):
    from main_logic.watch_together import caption_activity

    now = 0.0
    monkeypatch.setattr(caption_activity, "time", SimpleNamespace(monotonic=lambda: now))
    budget = ReadingBudget(360)
    # Preflight is a read, including when the player later closes before dispatch.
    assert budget.available(context=True) and budget.available(context=True)
    assert budget.attempts == 0
    assert budget.spend(context=True) and budget.spend()
    assert not budget.spend()
    now = 2
    assert budget.available() and not budget.available(context=True)
    now = 599.99
    assert not budget.spend(context=True)
    now = 600
    assert budget.spend(context=True)
    assert budget.attempts == 3

    small = ReadingBudget(1)
    assert small.spend(context=True)
    assert not small.available() and not small.available(context=True)
    now += 3600
    assert small.spend()
    assert not small.spend(context=True)


@pytest.mark.parametrize("limit,count", [(0, 0), (1, 1), (2, 1), (8, 2), (12, 4), (18, 6), (360, 6)])
async def test_paced_reviews_are_part_of_the_existing_rolling_budget(monkeypatch, limit, count):
    from main_logic.watch_together import caption_activity

    now = 0
    monkeypatch.setattr(caption_activity, "time", SimpleNamespace(monotonic=lambda: now))
    budget = ReadingBudget(limit)
    # One opportunity every second. No timer or future quota is reserved.
    spent = []
    for now in range(3600):
        if budget.spend(context=True):
            spent.append(now)
    assert len(spent) == budget.attempts == count
    if count:
        assert spent == list(range(0, 3600, 3600 // count))
    assert budget.available() is (limit > count)


async def test_rebinding_to_a_lower_limit_keeps_prior_context_attempts(monkeypatch):
    from main_logic.watch_together import caption_activity

    now = 0
    monkeypatch.setattr(caption_activity, "time", SimpleNamespace(monotonic=lambda: now))
    budget = ReadingBudget(360)
    assert budget.spend(context=True)
    now = 600
    budget.limit = 3
    assert not budget.spend(context=True) and budget.spend()
    now = 3600
    assert budget.spend(context=True)


@pytest.mark.parametrize("veto", ["preflight", "reserve", "no_dispatch", "sent", "interrupted"])
async def test_only_an_unsent_native_context_can_review_a_fresh_edit(player, monkeypatch, veto):
    p = player
    p.release.set()
    original = caption_reader.review
    reader = None

    async def initial(**kw):
        if veto == "reserve":
            # The first version cannot leave enough time for display.
            with monkeypatch.context() as local:
                local.setattr(reader, "_reserve", 8)
                assert not kw["before_request"]()
        elif veto == "sent":
            assert kw["before_request"]()
        elif veto == "preflight":
            pytest.fail("preflight should prevent model preparation")

    monkeypatch.setattr(caption_reader, "review", initial)
    if veto == "preflight":
        monkeypatch.setattr(resources.inference_budget, "preflight_external", lambda *_: "busy")
    p.send(0, dict(p.a, text="纸箱放好了。"), "resume")
    reader = p.host._reader
    first = dict(p.b, text="门铃响了。")
    p.send(0.5, first)
    await reader._task
    assert p.budget.attempts == int(veto == "sent")
    if veto == "preflight":
        monkeypatch.delattr(resources.inference_budget, "preflight_external")
    monkeypatch.setattr(caption_reader, "review", original)

    # Advancing with no revision must not retry the first version.
    p.send(0.6, first)
    if veto == "interrupted":
        p.manager.last_user_engagement_time = 1
    revised = dict(first, text="结果送来一只猫。")
    p.send(0.7, revised)
    await asyncio.sleep(0)
    assert not p.calls
    p.send(0.8, revised)
    await asyncio.sleep(0)
    p.send(0.9, revised)
    await asyncio.sleep(0)
    if veto in ("sent", "interrupted"):
        assert not p.calls
    else:
        assert p.calls == [("纸箱放好了。", revised["text"])]
    assert p.budget.attempts == int(veto != "interrupted")


@pytest.mark.parametrize("duration", [.5, 1.5, 2])
@pytest.mark.parametrize("gap", [0, .25, .5])
@pytest.mark.parametrize("question,lead,answer", [
    ("盒里是什么？", "我想想……", "一个南瓜。"),
    ("Who won?", "The winner is...", "A pumpkin."),
])
async def test_native_suspense_waits_for_the_reveal(player, duration, gap, question, lead, answer):
    p = player
    p.release.set()
    reveal = duration + 1 + gap
    cues = [
        dict(key="1", text=question, start=0, end=duration),
        dict(key="2", text=lead, start=duration, end=duration + 1),
        dict(key="3", text=answer, start=reveal, end=reveal + 1),
    ]
    for tick in range(int((reveal + 1) * 4)):
        pos = tick / 4
        cue = next((c for c in cues if c["start"] <= pos < c["end"]), None)
        p.send(pos, cue, "frame" if tick else "resume")
        await asyncio.sleep(0)
        assert not p.host.read()
    p.send(reveal + 1)
    assert p.calls == [(question, lead, answer)]
    assert p.budget.attempts == p.budget.reviews == 1 and p.budget.available(context=True)
    item = p.host.read()
    assert item and p.host.claim(item) and p.host.receipt(item)


def _timed_frames(p, rate):
    def frame(pos, cue=None):
        p.now = pos / rate - .25
        p.send(pos, cue, "frame" if pos else "resume", rate=rate)
    return frame


@pytest.mark.parametrize("copies,retime,rate", [
    (1, False, 1), (2, False, 1), (3, False, 1), (2, True, 1), (2, False, .5),
])
async def test_split_lead_waits_for_the_same_reveal(player, monkeypatch, copies, retime, rate):
    p = player

    async def abstain(**kw):
        assert kw["before_request"]()
        p.calls.append(kw["lines"])
        kw["job"]["caption_outcome"] = "abstained"

    monkeypatch.setattr(caption_reader, "review", abstain)
    question, lead, answer = "盒里是什么？", "我想想……", "一个南瓜。"
    frame = _timed_frames(p, rate)
    for tick in range(6):
        frame(tick / 4, dict(p.a, text=question, end=1.5))
    for index in range(copies):
        start = 1.5 + .5 * index
        cue = dict(key=str(index + 2), text=lead, start=start, end=start + .5)
        frame(start, cue)
        if retime and index == copies - 1:
            cue["end"] += .25
        frame(start + .25, cue)
        await asyncio.sleep(0)
    frame(cue["end"])
    await asyncio.sleep(0)
    if rate == .5:
        frame(cue["end"] + .25)
    await asyncio.sleep(0)
    reveal = cue["end"] + (.5 if rate == .5 else .25)
    frame(reveal, dict(key="5", text=answer, start=reveal, end=reveal + 1))
    await asyncio.sleep(0)
    assert p.calls == [(question, lead, answer)]
    assert p.budget.reviews == p.budget.attempts == 1 and p.budget.available(context=True)


@pytest.mark.parametrize("change", ["edited", "separate", "prepared"])
async def test_full_history_preserved_without_a_silent_continuation(player, change):
    p = player
    p.release.set()
    question = dict(p.a, text="盒里是什么？")
    first = dict(p.b, text="我想想……" if change != "prepared" else "OK")
    p.send(0, question, "resume")
    p.send(.5, first)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    if change == "prepared":
        assert p.host.prepared and p.calls == [(question["text"], first["text"])]
    if change == "separate":
        p.send(1)
    start = 1.25 if change == "separate" else 1
    other = dict(first, key="3", start=start, end=start + .5)
    p.send(start, other)
    if change == "edited":
        other = dict(other, text="一个南瓜。")
        p.send(1.125, other)
        p.send(1.25, other)
    await asyncio.sleep(0)
    if change == "prepared":
        # A new reading, if admitted, must not inherit the earlier question's priority.
        if len(p.calls) == 1:
            return
        assert not p.budget.available(context=True)
    assert p.calls[-1] == (question["text"], first["text"], other["text"])


@pytest.mark.parametrize("copies,outcome", [
    (1, "silence"), (1, "interrupted"), (1, "late"), (2, "silence"), (3, "silence"),
    (2, "interrupted"), (2, "late"), (2, "slow"),
])
async def test_unfinished_answer_keeps_only_the_original_window(player, copies, outcome):
    p = player
    p.release.set()
    question = dict(p.a, text="是哪一件？")
    lead = dict(p.b, text="就是这件……")
    frame = _timed_frames(p, .5 if outcome == "slow" else 1)
    frame(0, question)
    frame(.25, question)
    for index in range(copies):
        start = .5 + .5 * index
        piece = dict(lead, key=str(index + 2), start=start, end=start + .5)
        frame(start, piece)
        frame(start + .25, piece)
    end = start + .5
    for pos in (end, end + .25, end + .5):
        frame(pos)
        await asyncio.sleep(0)
        assert not p.calls
    if outcome == "interrupted":
        p.host.interrupt()
    # One second later the original deadline leaves less than the display reserve.
    frame(end + (1 if outcome == "late" else .75))
    await asyncio.sleep(0)
    frame(end + 1)
    await asyncio.sleep(0)
    ordinary = outcome == "silence"
    assert p.calls == ([(question["text"], lead["text"])] if ordinary else [])
    assert p.budget.attempts == int(ordinary)
    assert p.budget.available(context=True) is not ordinary
    item = p.host.read()
    assert bool(item) is ordinary
    if ordinary:
        assert item.evidence.result.key == piece["key"]
        assert p.host.claim(item) and p.host.receipt(item) and not p.host.receipt(item)


@pytest.mark.parametrize("question,unfinished,answer,priority", [
    ("盒里是什么？", "我想想……", "原来是南瓜。\nIt was a pumpkin.", True),
    ("谁来了？\nWho called?", "这位是……\nThis is...", "王琳。\nLin.", True),
    ("谁来了？\nWho called?", "这位是……\nThis is...", "Lin.\n王琳。", False),
])
async def test_parallel_subtitle_alignment_only_affects_priority(player, question, unfinished, answer, priority):
    p = player
    p.release.set()
    p.send(0, dict(p.a, text=question), "resume")
    p.send(0.5, dict(p.b, text=unfinished))
    await asyncio.sleep(0)
    assert not p.calls
    p.send(1, dict(key="3", start=1, end=1.5, text=answer))
    await asyncio.sleep(0)
    assert p.calls == [(question, unfinished, answer)]
    assert p.budget.attempts == 1
    assert p.budget.available(context=True) is priority


@pytest.mark.parametrize("first_text", ["门铃响了。", "结果门铃响了。"])
@pytest.mark.parametrize("boundary", [
    "advance", "gap", "another_edit", "interrupt", "spent", "pause", "seek", "speech", "expired", "retired",
])
async def test_native_edit_during_preparation_needs_a_fresh_observation(player, monkeypatch, first_text, boundary):
    p = player
    preparing, release = asyncio.Event(), asyncio.Event()
    builds = []

    async def review(**kw):
        builds.append(kw["lines"])
        if len(builds) == 1:
            if boundary == "spent" and kw["before_request"]():
                p.calls.append(kw["lines"])
            preparing.set()
            await release.wait()
        if kw["before_request"]():
            p.calls.append(kw["lines"])
            return {"setup": 0, "line": "盒子里还有客人！"}
        return None

    monkeypatch.setattr(caption_reader, "review", review)
    setup = dict(p.a, text="纸箱放好了。")
    first = dict(p.b, text=first_text)
    revised = dict(first, text="结果送来一只猫。")
    p.send(0, setup, "resume")
    p.send(.5, first)
    old = p.host._reader._task
    await asyncio.wait_for(preparing.wait(), 1)
    try:
        p.send(.6, revised)
        p.send(.7, revised)
        if boundary == "another_edit":
            revised = dict(revised, text="原来是两只猫！")
            p.send(.75, revised)
            p.send(.8, revised)
        if boundary == "interrupt":
            p.host.interrupt()
        elif boundary == "pause":
            p.send(kind="pause")
        elif boundary == "seek":
            p.send(12, kind="resume")
        elif boundary == "speech":
            p.manager.session._client_vad_active = True
            p.send(.8, revised)
            p.manager.session._client_vad_active = False
        elif boundary == "expired":
            for step in range(7):
                p.send(1 + step / 4)
        elif boundary == "retired":
            p.manager._role_runtime.revoke()
        await asyncio.sleep(0)
        assert len(builds) == 1 and p.budget.attempts == int(boundary == "spent")
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)

    assert not p.budget._busy
    assert len(builds) == 1  # Releasing the shared slot cannot initiate a new reading.
    if boundary == "expired":
        p.send(2.75)
    elif boundary == "seek":
        p.send(12.25)
    elif boundary != "pause":
        if boundary != "gap":
            p.send(.9, revised)
            await asyncio.sleep(0)
        p.send(1)
    await asyncio.sleep(0)
    if boundary in {"advance", "gap", "another_edit"}:
        assert p.calls == [(setup["text"], revised["text"])]
        assert p.host.read() and len(builds) == 2
    else:
        assert p.calls == ([(setup["text"], first["text"])] if boundary == "spent" else [])
        assert not p.host.read() and len(builds) == 1
    assert p.budget.attempts == len(p.calls)


@pytest.mark.parametrize("first_text", ["门铃响了。", "结果门铃响了。"])
@pytest.mark.parametrize("timing", ["advance_before_release", "advance_after_release", "ended", "stale"])
async def test_duration_only_edit_preserves_one_preparation(player, monkeypatch, first_text, timing):
    p = player
    preparing = asyncio.Event()

    async def prepare(**kw):
        preparing.set()
        await p.release.wait()
        if kw["before_request"]():
            p.calls.append(kw["lines"])
            return {"setup": 0, "line": "盒子里还有客人！"}
        return None

    monkeypatch.setattr(caption_reader, "review", prepare)
    setup = dict(p.a, text="纸箱放好了。")
    first = dict(p.b, text=first_text)
    revised = dict(first, end=1.125)
    p.send(0, setup, "resume")
    p.send(.5, first)
    old = p.host._reader._task
    await asyncio.wait_for(preparing.wait(), 1)
    try:
        if timing == "stale":
            p.now += 2  # Playback lease has already lapsed.
        p.send(.6, revised)
        if timing == "advance_before_release":
            p.send(.7, revised)
        elif timing == "ended":
            p.send(revised["end"])
    finally:
        p.release.set()
        await asyncio.gather(old, return_exceptions=True)

    assert p.budget.reviews == 1 and not p.budget._busy
    if timing == "stale":
        assert p.host.closed and not p.calls and not p.budget.attempts
        return
    # No new observation needed to dispatch the same text on its existing task.
    assert p.calls == [(setup["text"], first_text)]
    if timing != "ended":
        p.send(1, revised)
        assert not p.host.read()
        p.send(revised["end"])
    item = p.host.read()
    assert item and item.evidence.result.end_s == revised["end"]
    assert p.budget.reviews == p.budget.attempts == 1


@pytest.mark.parametrize("outcome", ["local", "preflight", "unsent", "denied", "sent"])
async def test_duration_only_edit_never_restarts_a_skipped_or_decided_read(player, monkeypatch, outcome):
    p = player
    decisions = []
    p.send(0, dict(p.a, text="纸箱放好了。"), "resume")
    reader = p.host._reader

    async def initial(**kw):
        if outcome == "unsent":
            return
        decisions.append(kw["before_request"]())
        await p.release.wait()  # Still cleaning up after the dispatch decision.

    first = dict(p.b, text="门铃响了。")
    with monkeypatch.context() as local:
        local.setattr(caption_reader, "review", initial)
        if outcome == "local":
            local.setattr(ReadingBudget, "available", lambda self, *, context=False: not context)
        elif outcome == "preflight":
            local.setattr(resources.inference_budget, "preflight_external", lambda *_: "busy")
        elif outcome == "denied":
            local.setattr(reader, "_reserve", 8)
        p.send(.5, first)
        old = reader._task
        await asyncio.sleep(0)
        assert decisions == ({"denied": [False], "sent": [True]}.get(outcome, []))
        if outcome == "unsent":
            await old  # Finished preparing with no request.
    reviews = p.budget.reviews
    revised = dict(first, end=1.125)
    p.send(.6, revised)
    p.release.set()
    if old is not None:
        await asyncio.gather(old, return_exceptions=True)
    p.send(.75, revised)
    await asyncio.sleep(0)
    p.send(revised["end"])
    await asyncio.sleep(0)
    assert not p.calls and not p.host.prepared
    assert p.budget.reviews == reviews and p.budget.attempts == int(outcome == "sent")


@pytest.mark.parametrize("boundary, revised", [
    (case, edited)
    for case in (
        "end", "end_during_cleanup", "advance_during_cleanup", "no_observation",
        "early", "speed_change", "expired", "interrupted", "paused", "spent", "spent_advance", "context",
    )
    for edited in (False, True)
] + [(case, True) for case in ("advance", "stalled", "new_start", "new_cue", "dispatched")])
async def test_highlight_after_context_cleanup_needs_a_live_player_observation(
    player, monkeypatch, boundary, revised,
):
    p = player
    spent = boundary in {"spent", "spent_advance"}
    original = caption_reader.review
    preparing, retiring, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    p.release.set()

    async def review(**kw):
        if preparing.is_set():
            return await original(**kw)
        if spent:
            kw["before_request"]()
        preparing.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            retiring.set()
            await release.wait()
            raise
        return None

    monkeypatch.setattr(caption_reader, "review", review)
    p.send(0, dict(p.a, text="纸箱放好了。"), "resume")
    p.send(.5, dict(p.b, text="门铃响了。"))
    await asyncio.wait_for(preparing.wait(), 1)
    old = p.host._reader._task
    plain, highlight = "小狗跑过来。", "结果送来一只猫。"
    text, alternate = (plain, highlight) if boundary == "context" else (highlight, plain)
    replacement = dict(key="3", text=text, start=1, end=1.5)
    other = dict(key="4", text="原来是隔壁的。", start=1.5, end=2)
    try:
        p.send(1, dict(replacement, text=alternate) if revised else replacement)
        await asyncio.wait_for(retiring.wait(), 1)
        if revised:
            p.send(1.125, replacement)
        if boundary == "new_start":
            p.send(1.25, dict(replacement, start=1.125))
            assert p.host.closed
        elif boundary == "new_cue":
            p.send(1.5, other)
        elif boundary == "advance_during_cleanup":
            p.send(1.25, replacement)
        elif boundary in {"end_during_cleanup", "expired"}:
            p.send(1.5)
            if boundary == "expired":
                # Keep observing playback. The display window alone should expire.
                for step in range(1, 6):
                    p.send(1.5 + step / 10)
        elif boundary == "interrupted":
            p.host.interrupt()
        elif boundary == "paused":
            p.send(kind="pause")
        assert p.budget._busy and not p.calls
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)

    await asyncio.sleep(0)
    assert not p.budget._busy and not p.calls
    assert p.budget.attempts == int(spent)
    if boundary == "early":
        p.send(1.25)
        assert p.host.closed
    elif boundary == "speed_change":
        p.send(1.5, rate=2)
        p.send(1.75, rate=2)
    elif boundary == "expired":
        p.send(2.1)
        assert not p.host.closed
    elif boundary == "stalled":
        p.send(1.125, replacement)  # Same position as the edit.
    elif boundary == "new_cue":
        p.send(1.75, other)
        p.send(2)
    elif boundary in {"advance", "spent_advance", "dispatched"}:
        p.send(1.25, replacement)
        await asyncio.sleep(0)
        assert len(p.calls) == 1
        if boundary == "dispatched":
            # A second edit cannot reuse the now-spent replacement.
            correction = dict(replacement, text="结果送来三只猫。")
            p.send(1.3, correction)
            p.send(1.375, correction)
            await asyncio.sleep(0)
        p.send(1.5)
    elif boundary in {"end_during_cleanup", "advance_during_cleanup"}:
        # A duplicate position is not new playback evidence after cleanup.
        if boundary == "end_during_cleanup":
            p.send(1.5)
        else:
            p.send(1.25, replacement)
        await asyncio.sleep(0)
        assert not p.calls and not p.budget.attempts
        p.send(1.75 if boundary == "end_during_cleanup" else 1.5)
    elif boundary not in {"no_observation", "paused", "new_start"}:
        p.send(1.5)
    await asyncio.sleep(0)
    sent = boundary in {"end", "end_during_cleanup", "advance_during_cleanup", "advance", "spent_advance", "dispatched"}
    assert [lines[-1] for lines in p.calls] == ([text] if sent else [])
    assert p.budget.attempts == int(sent) + int(spent)
    assert bool(p.host.read()) == (sent and boundary != "dispatched")
