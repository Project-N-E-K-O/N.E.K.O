"""Causal, chronological playback. All captions and time samples are synthetic."""

import pytest

from main_logic.media_session import Cue, Evidence, MediaSession

pytestmark = pytest.mark.unit


class Player:
    def __init__(self):
        self.now = 0.0
        self.position = 8.0
        self.rate = 1.0
        self.session = MediaSession(clock=lambda: self.now)
        self.owner = self.session.share(captions=True, position_s=self.position)

    def at(self, target, *, gap=None, rate=None):
        while target - self.position > self.rate * 0.75:
            self.at(self.position + self.rate * 0.5)
        self.now += (target - self.position) / self.rate
        self.position = target
        self.rate = self.rate if rate is None else rate
        assert self.session.progress(self.owner, target, rate=self.rate, gap_until_s=gap)

    def pair(self, *, start=8.0, text="其实这篇论文没获奖", end=True):
        self.at(start)
        setup = self.session.cue(self.owner, "a", "这篇论文得奖了", start_s=start, end_s=start + 1)
        self.at(start + 1)
        result = self.session.cue(
            self.owner, "b", text, start_s=start + 1, end_s=start + 2 if end else None,
        )
        assert setup and result
        return setup, result

    def replay(self):
        self.owner = self.session.seek(self.owner, 8.0)
        self.position = 8.0


def test_unplayed_and_expired_cues_never_enter_evidence():
    p = Player()
    s, owner = p.session, p.owner
    assert not s.cue(owner, "later", "unseen", start_s=10, end_s=11)
    assert not s.cue(owner, "past", "missed", start_s=4, end_s=7)
    assert not s.read(owner)
    setup, result = p.pair()
    fake = Cue(setup.key, setup.text, setup.start_s, setup.end_s)
    assert not s.prepare(owner, fake, result, until_s=12)
    assert not s.prepare(owner, setup, result, keyword="没写过", until_s=12)
    assert not s.prepare(owner, setup, result, until_s=8.5)
    assert not s.prepare(owner, result, setup, until_s=12)
    assert not s.prepare(owner, result, result, until_s=12)
    assert s.prepare(owner, setup, result, until_s=12)


@pytest.mark.parametrize(("ending", "word"), [("其实没获奖", "没"), ("真的获奖了", "真的")])
def test_matching_reveal_only_after_actual_word(ending, word):
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(text=ending)
    ticket = s.prepare(owner, setup, result, keyword=word, until_s=12)
    p.at(9.5, gap=12)
    assert not s.ready(owner, ticket)
    assert not s.end(owner, result)
    assert not s.heard(owner, ticket, "掌声")
    assert not s.ready(owner, ticket, voice_s=0.5)
    assert s.heard(owner, ticket, word)
    assert s.ready(owner, ticket, voice_s=0.5)
    assert s.claim(owner, ticket, voice_s=0.5)
    assert not s.claim(owner, ticket)
    assert s.receipt(owner, ticket)
    assert not s.receipt(owner, ticket)


def test_unaligned_keyword_waits_until_end_and_gap_is_independent():
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), keyword="没", until_s=12)
    p.at(9.99, gap=11.5)
    assert not s.ready(owner, ticket)
    p.at(10)
    assert s.ready(owner, ticket)
    assert not s.ready(owner, ticket, voice_s=0.1)
    assert s.claim(owner, ticket) and s.receipt(owner, ticket)


def test_unknown_end_requires_observed_disappearance():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(end=False)
    ticket = s.prepare(owner, setup, result, until_s=15)
    p.at(11.25, gap=14)
    assert not s.ready(owner, ticket)
    assert not s.end(owner, setup)
    assert s.end(owner, result) and s.ready(owner, ticket, voice_s=1.25)
    p.at(13)
    assert s.end(owner, result)
    p.at(13.8)
    assert not s.ready(owner, ticket)


def test_wall_clock_cannot_reveal_or_resurrect_a_frozen_position():
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=14)
    p.now += 0.9
    assert not s.ready(owner, ticket)
    s.progress(owner, 9)
    p.now += 0.2
    assert not s.ready(owner, ticket)
    assert not s.heard(owner, ticket, "没")
    assert not s.progress(owner, 10, gap_until_s=12)
    assert not s.ready(owner, ticket)


def test_stationary_rate_changes_count_played_segments_without_refreshing_progress():
    p = Player()
    s = p.session
    owner = s.share(captions=True)
    p.now += 0.75
    assert s.progress(owner, 0, rate=16)
    assert not s.progress(owner, 8)

    owner = s.share(captions=True, rate=2)
    p.now += 0.5
    assert s.progress(owner, 0, rate=0.5)
    p.now += 0.25
    assert s.progress(owner, 1.125)
    p.now += 0.9
    assert s.progress(owner, 1.125, rate=4)
    p.now += 0.2
    assert not s.progress(owner, 1.5)


def test_ended_edit_retires_only_the_changed_current_evidence():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair()
    ticket = s.prepare(owner, setup, result, keyword="没", until_s=13)
    assert s.heard(owner, ticket, "没")
    p.at(10)
    assert not s.cue(owner, "earlier", "旧台词", start_s=5, end_s=7)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10)
    assert s.ready(owner, ticket)
    assert not s.cue(owner, result.key, "其实获奖了", start_s=9, end_s=10)
    assert not s.claim(owner, ticket)
    assert result not in s.read(owner)


def test_shortened_to_current_position_retires_the_visible_line():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair()
    ticket = s.prepare(owner, setup, result, keyword="没", until_s=13)
    p.at(9.5)
    assert s.heard(owner, ticket, "没") and s.ready(owner, ticket)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=9.5)
    assert not s.ready(owner, ticket) and not s.claim(owner, ticket)
    assert result not in s.read(owner)


@pytest.mark.parametrize("middle_start, reported_at", [(10.9, 10.9), (11.1, 12)])
def test_skipping_a_new_middle_line_breaks_the_exchange(middle_start, reported_at):
    p = Player()
    s, owner = p.session, p.owner
    first = s.cue(owner, "a", "问题", start_s=8, end_s=11)
    p.at(reported_at)
    assert not s.cue(owner, "b", "中间另有一句", start_s=middle_start, end_s=12)
    p.at(12)
    last = s.cue(owner, "c", "新话题", start_s=12, end_s=14)
    assert last and s.read(owner) == (last,)
    assert not s.prepare(owner, first, last, until_s=16)
    p.at(14)
    reply = s.cue(owner, "d", "新回答", start_s=14, end_s=15)
    assert s.prepare(owner, last, reply, until_s=17)


def test_late_end_of_unchanged_caption_preserves_claim_and_history():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(end=False)
    ticket = s.prepare(owner, setup, result, keyword="没", until_s=13)
    p.at(9.75)
    assert s.heard(owner, ticket, "没") and s.claim(owner, ticket)
    p.at(10.5)
    for _ in range(2):
        assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10)
    assert s.read(owner) == (setup, result)
    assert s.receipt(owner, ticket) and not s.receipt(owner, ticket)
    p.replay()
    assert not s.prepare(p.owner, *p.pair(end=False), until_s=13)


@pytest.mark.parametrize("next_start, allowed", [(9.75, False), (10, True)])
def test_late_end_bounds_the_next_exchange(next_start, allowed):
    p = Player()
    s, owner = p.session, p.owner
    _, result = p.pair(end=False)
    p.at(10.5)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10)
    following = s.cue(owner, "c", "下一句", start_s=next_start, end_s=12)
    assert bool(following) is allowed
    if allowed:
        assert s.prepare(owner, result, following, until_s=14)
    else:
        assert not s.read(owner)


def test_correcting_a_late_end_retires_the_previous_claim():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(end=False)
    ticket = s.prepare(owner, setup, result, keyword="没", until_s=13)
    p.at(9.75)
    assert s.heard(owner, ticket, "没") and s.claim(owner, ticket)
    p.at(10.5)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10)
    assert s.pending(owner, ticket)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10.25)
    assert not s.receipt(owner, ticket) and not s.read(owner)


def test_late_end_does_not_restart_the_reaction_window():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(end=False)
    ticket = s.prepare(owner, setup, result, until_s=14, max_age_s=1)
    p.at(10)
    assert s.end(owner, result) and s.claim(owner, ticket)
    p.at(10.5)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10)
    assert s.ready(owner, ticket)
    p.at(11)
    assert not s.receipt(owner, ticket)


def test_ended_history_does_not_break_a_later_exchange():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(end=False)
    ticket = s.prepare(owner, setup, result, keyword="没", until_s=13)
    p.at(10.5)
    assert s.heard(owner, ticket, "没")
    assert not s.cue(owner, setup.key, setup.text, start_s=8, end_s=9)
    assert not s.cue(owner, "older", "更早的字幕", start_s=7, end_s=8)
    assert s.read(owner) == (setup, result) and s.ready(owner, ticket)
    assert not s.cue(owner, result.key, "获奖了", start_s=9, end_s=10)
    assert not s.claim(owner, ticket)


def test_late_end_metadata_alone_does_not_reveal_a_line():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(end=False)
    ticket = s.prepare(owner, setup, result, until_s=13)
    p.at(10.5)
    assert not s.cue(owner, result.key, result.text, start_s=9, end_s=10)
    p.at(10.75)
    assert s.pending(owner, ticket) and not s.ready(owner, ticket)
    assert s.end(owner, result) and s.ready(owner, ticket)


@pytest.mark.parametrize("first_end, allowed", [(11, False), (9, True), (None, True)])
def test_known_overlap_is_not_an_exchange(first_end, allowed):
    p = Player()
    s, owner = p.session, p.owner
    first = s.cue(owner, "a", "前句", start_s=8, end_s=first_end)
    p.at(9)
    second = s.cue(owner, "b", "后句", start_s=9, end_s=10)
    assert bool(second) is allowed
    if allowed:
        ticket = s.prepare(owner, first, second, until_s=12)
        p.at(10)
        assert s.claim(owner, ticket)


@pytest.mark.parametrize("at, wait", [(9.6, 0), (9, 0.6), (9, 1.1)])
def test_retiming_cannot_rescue_expired_unrevealed_work(at, wait):
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=12 if wait > 1 else 9.5)
    p.at(at)
    p.now += wait
    assert s.retime_native(owner, ticket, 12.5) is ticket
    assert not s.pending(owner, ticket)
    assert not s.claim(owner, ticket)


@pytest.mark.parametrize("rate, wait", [(2, 0), (16, 0.75)])
def test_unrevealed_native_cue_can_retime_while_the_old_window_is_open(rate, wait):
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=12.5)
    p.now += wait
    p.at(9, rate=rate)
    until = 10 + 2.5 * rate
    updated = s.retime_native(owner, ticket, until)
    assert updated is not ticket and not s.pending(owner, ticket)
    assert s.retime_native(owner, ticket, until) is ticket
    p.at(10)
    assert s.claim(owner, updated)


def test_two_x_one_second_wall_gap_reduced_by_preparation_once():
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=13)
    p.at(10, gap=12, rate=2)
    assert s.ready(owner, ticket, voice_s=0.8)
    p.at(11.2, gap=12)
    assert not s.claim(owner, ticket, voice_s=0.8)
    # A smaller reaction still fits. Do not subtract preparation twice.
    assert s.ready(owner, ticket, voice_s=0.2)
    p.now += 0.2
    assert not s.ready(owner, ticket, voice_s=0.2)
    assert s.claim(owner, ticket) and s.receipt(owner, ticket)


def test_new_rate_and_actual_clip_length_rechecked_even_without_new_caption():
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=11.3)
    p.at(10, gap=14)
    assert s.ready(owner, ticket, voice_s=1)
    p.at(10, gap=14, rate=2)
    assert not s.claim(owner, ticket, voice_s=1)
    assert s.claim(owner, ticket, voice_s=0.45)
    assert s.receipt(owner, ticket)


@pytest.mark.parametrize("change", [
    "pause", "seek", "backward", "jump", "new_video", "revoke",
    "user_speech", "dialogue", "explanation", "no_progress", "too_late",
])
def test_late_reaction_cannot_revive_after_a_boundary(change):
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=12)
    p.at(10, gap=12)
    assert s.claim(owner, ticket, voice_s=0.3)
    if change == "pause":
        paused = s.pause(owner)
        assert not s.progress(paused, 10)
        assert not s.cue(paused, "c", "advertisement", start_s=10)
        p.owner = s.seek(paused, 10)
    elif change == "seek":
        p.owner = s.seek(owner, 10)
    elif change == "backward":
        assert not s.progress(owner, 8)
        p.owner = s.seek(owner, 10)
    elif change == "jump":
        assert not s.progress(owner, 10.8)
    elif change == "new_video":
        p.owner = s.share(captions=True, position_s=10)
    elif change == "revoke":
        assert s.revoke(owner)
        assert not s.read(owner)
        p.owner = s.share(captions=True, position_s=10)
    elif change == "user_speech":
        s.user_speech(True)
        s.user_speech(False)
    elif change == "dialogue":
        s.dialogue(owner)
    elif change == "explanation":
        assert s.cue(owner, "c", "我解释一下", start_s=10)
    elif change == "no_progress":
        p.now += 1.1
    else:
        p.at(12)
    assert not s.ready(owner, ticket)
    assert not s.receipt(owner, ticket)
    assert not s.ready(p.owner, ticket)
    assert not s.claim(p.owner, ticket)


def test_rolling_text_is_one_versioned_cue_and_correction_retires_the_previous_read():
    p = Player()
    s, owner = p.session, p.owner
    setup, _ = p.pair(text="这篇", end=False)

    def roll(text):
        return s.cue(owner, "b", text, start_s=9, rolling=True)

    roll("这篇论文")
    partial = roll("论文最好")
    assert partial.text == "这篇论文最好"
    assert roll("论文最好") is partial
    first = s.prepare(owner, setup, partial, keyword="最好", until_s=14)
    assert s.heard(owner, first, "最好")
    corrected = roll("论文最差")
    assert corrected.text == "这篇论文最差"
    assert s.read(owner) == (setup, corrected)
    assert not s.ready(owner, first)
    assert not s.prepare(owner, setup, partial, until_s=14)
    second = s.prepare(owner, setup, corrected, keyword="最差", until_s=14)
    assert not s.heard(owner, first, "最好")
    assert s.heard(owner, second, "最差")
    p.at(11)
    assert roll("论文最差") is corrected and s.heard(owner, second, "最差")
    p.at(11.6)
    assert not s.ready(owner, second)


def test_only_a_real_presentation_receipt_suppresses_a_replay():
    p = Player()
    s = p.session
    for i in range(3):
        owner = p.owner
        setup, result = p.pair()
        ticket = s.prepare(owner, setup, result, until_s=12)
        p.at(10, gap=12)
        if i == 2:
            assert ticket is None
            break
        assert ticket and not s.receipt(owner, ticket)
        assert s.claim(owner, ticket)
        assert not s.receipt(owner, Evidence(setup, result, None, 12))
        if i == 1:
            assert s.receipt(owner, ticket)
        p.replay()
    p.owner = s.share(captions=True, position_s=8)
    p.position = 8
    assert s.prepare(p.owner, *p.pair(), until_s=12)


def test_independent_beats_can_all_land_and_context_stays_bounded():
    p = Player()
    s, owner = p.session, p.owner
    hits = 0
    for i in range(16):
        t = 8 + 2 * i
        p.at(t)
        setup = s.cue(owner, f"a{i}", "这次肯定能过", start_s=t)
        p.at(t + 0.5)
        result = s.cue(owner, f"b{i}", "又失败了", start_s=t + 0.5, end_s=t + 1)
        ticket = s.prepare(owner, setup, result, until_s=t + 2)
        p.at(t + 1, gap=t + 2)
        if s.claim(owner, ticket, voice_s=0.6):
            hits += s.receipt(owner, ticket)
        assert len(s.read(owner)) <= 8
    assert hits == 16


@pytest.mark.parametrize("bad", [True, -1, float("nan"), float("inf"), "2", 0, 1e307, 10**400])
def test_invalid_durations_and_rates_fail_closed(bad):
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=12)
    p.at(10, gap=12)
    assert not s.claim(owner, ticket, voice_s=bad)
    assert not s.progress(owner, 10, rate=bad)
    assert not s.ready(owner, ticket)


def test_shorter_suffix_can_remove_a_negation_and_must_replace_the_version():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(text="不是冠军", end=False)
    ticket = s.prepare(owner, setup, result, keyword="不", until_s=11)
    assert s.heard(owner, ticket, "不")
    assert s.ready(owner, ticket)
    corrected = s.cue(owner, "b", "是冠军", start_s=9, rolling=True)
    assert corrected.text == "是冠军"
    assert not s.ready(owner, ticket) and not s.claim(owner, ticket)


def test_retiming_the_same_caption_on_replay_does_not_repeat_the_joke():
    p = Player()
    s = p.session
    ticket = s.prepare(p.owner, *p.pair(), until_s=12)
    p.at(10)
    assert s.claim(p.owner, ticket) and s.receipt(p.owner, ticket)
    p.replay()
    assert s.prepare(p.owner, *p.pair(start=8.005), until_s=12) is None


def test_claim_cannot_silently_downgrade_to_text_at_playout():
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(), until_s=14)
    p.at(10, gap=12)
    assert s.claim(owner, ticket, voice_s=1.2)
    p.at(10.4, gap=12, rate=2)
    assert not s.ready(owner, ticket)
    assert not s.receipt(owner, ticket)


def test_cut_or_overlapping_speaker_cannot_reopen_a_claim():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair()
    ticket = s.prepare(owner, setup, result, until_s=12)
    p.at(10, gap=12)
    assert s.ready(owner, ticket)
    assert not s.cue(owner, "overlap", "同时插话", start_s=8.8, end_s=11)
    assert not s.ready(owner, ticket)
    next_owner = s.seek(owner, 10)
    next_result = s.cue(next_owner, "b", "另一部戏", start_s=10)
    assert s.read(next_owner) == (next_result,)
    assert s.prepare(next_owner, setup, next_result, until_s=14) is None


def test_repeated_keyword_cannot_disambiguate_its_own_reveal():
    p = Player()
    s, owner = p.session, p.owner
    ticket = s.prepare(owner, *p.pair(text="没想到，没获奖"), keyword="没", until_s=14)
    assert ticket
    assert not s.heard(owner, ticket, "没")
    assert not s.ready(owner, ticket)
    p.at(10)
    assert s.ready(owner, ticket)


def test_beat_can_choose_a_longer_or_shorter_shelf_life():
    for age, expected in [(0.5, False), (4, True)]:
        p = Player()
        s, owner = p.session, p.owner
        ticket = s.prepare(owner, *p.pair(), until_s=20, max_age_s=age)
        p.at(10, gap=15)
        assert not s.claim(owner, ticket, voice_s=4)
        p.at(12.75, gap=15)
        assert s.ready(owner, ticket, voice_s=0.7) is expected


def test_oversize_correction_cannot_remove_a_prefix_or_leave_previous_ticket_live():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair(text="不" + "他" * 509 + "参加", end=False)
    ticket = s.prepare(owner, setup, result, keyword="参加", until_s=11)
    assert s.heard(owner, ticket, "参加")
    assert not s.cue(owner, "b", "参加决赛", start_s=9, rolling=True)
    assert not s.ready(owner, ticket)
    assert not s.read(owner)


def test_already_expired_pair_cannot_create_new_work():
    p = Player()
    s, owner = p.session, p.owner
    setup, result = p.pair()
    p.at(10)
    p.at(11)
    assert s.prepare(owner, setup, result, until_s=15, max_age_s=0.5) is None
    p.now += 1.2
    assert s.prepare(owner, setup, result, until_s=15) is None


def test_speaking_across_video_change_keeps_new_beat_quiet():
    p = Player()
    s = p.session
    s.user_speech(True)
    p.owner = s.share(captions=True, position_s=8)
    setup, result = p.pair()
    assert not s.prepare(p.owner, setup, result, until_s=12)
    s.user_speech(False)
    assert not s.prepare(p.owner, setup, result, until_s=12)
