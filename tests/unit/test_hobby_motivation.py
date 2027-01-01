"""Replay only real inputs to the local studio policy. No clock, files or model."""

import json
from dataclasses import asdict
from datetime import date, timedelta
from hashlib import sha256

import pytest

from main_logic.hobby_motivation import FEEDBACK_WINDOW, Motivation, can_restart, choose, credit, feedback, from_dict

pytestmark = pytest.mark.unit
OWNER = sha256(b"studio").hexdigest()
DAY = date(2026, 12, 29)
TOMORROW = DAY + timedelta(days=1)


def finish(state, kind, day=DAY):
    return credit(state, kind=kind, day=day, seconds=2700, complete=True)


def test_same_seed_can_follow_personal_interest_disposition_or_earned_practice():
    state = Motivation()
    for kind, mood in (("cover", "playful"), ("journal", "restful")):
        chosen = choose(state, day=DAY, owner=OWNER, interest=kind)
        assert (chosen.kind, chosen.reason) == (kind, "interest")
        transient = choose(state, day=DAY, owner=OWNER, disposition=mood)
        assert (transient.kind, transient.reason) == (kind, "disposition")
        trained = finish(chosen.state, kind)
        assert trained.mood == "hopeful" and trained.next is None
        assert trained.cover_feedback == trained.journal_feedback == 0
        assert trained.practice(kind) > state.practice(kind)
        assert choose(trained, day=TOMORROW, owner=OWNER, requested=kind).kind == kind


def test_first_completion_can_draw_a_close_choice_toward_practice_but_not_force_it():
    changed = 0
    for index in range(24):
        owner = sha256(f"practice-{index}".encode()).hexdigest()
        cover, story = (
            choose(finish(Motivation(), kind), day=TOMORROW, owner=owner)
            for kind in ("cover", "journal")
        )
        if cover.kind != story.kind:
            assert (cover.kind, story.kind) == ("cover", "journal")
            assert cover.reason == story.reason == "practice"
            changed += 1
    assert 0 < changed < 24


def test_replacing_one_reaction_preserves_the_other_works_and_personal_interest():
    start = choose(Motivation(), day=DAY, owner=OWNER, interest="journal").state
    liked = feedback(start, kind="journal", day=DAY, recent=("encourage",), reaction="encourage")
    assert liked.mood == "hopeful" and liked.practice("journal") == 0
    assert feedback(liked, kind="journal", day=DAY, recent=("encourage",), reaction="encourage") == liked
    corrected = feedback(liked, kind="journal", day=DAY, recent=("redirect",), reaction="redirect")
    assert corrected.mood == "discouraged" and corrected.journal_feedback == -1
    assert feedback(corrected, kind="journal", day=TOMORROW, recent=()) == start
    two = feedback(liked, kind="journal", day=DAY, recent=("encourage", "encourage"))
    assert two.journal_feedback == 2
    assert choose(two, day=TOMORROW, owner=OWNER, requested="cover").kind == "cover"
    assert feedback(two, kind="journal", day=DAY, recent=("encourage",), reaction="encourage") == liked


def test_current_feeling_fades_with_progress_or_time_but_the_recent_signal_stays():
    state = choose(Motivation(), day=DAY, owner=OWNER, interest="cover").state
    # The user revisits an older piece. Its latest response and the longer
    # trend can legitimately have opposite signs.
    state = feedback(state, kind="cover", day=DAY, recent=("encourage", "encourage", "redirect"), reaction="redirect")
    assert state.mood == "discouraged" and state.cover_feedback == 1
    assert state.mood_on(TOMORROW) == state.mood_on(DAY + timedelta(days=35)) == "steady"
    assert state.mood_on(DAY) == "discouraged"  # reading a later view did not mutate the book
    nearly = credit(state, kind="cover", day=DAY, seconds=899.5, complete=False)
    assert nearly.mood == "discouraged"
    recovered = credit(from_dict(asdict(nearly)), kind="cover", day=DAY, seconds=0.5, complete=False)
    assert recovered.mood == "steady" and recovered.cover_feedback == 1
    assert recovered.cover_seconds == 900 and recovered.practice("cover") > 0
    reopened = choose(state, day=TOMORROW, active="cover", owner=OWNER)
    assert reopened.state.mood == "steady" and reopened.state.cover_feedback == 1


def test_finishing_a_piece_can_restore_confidence_before_a_full_stage():
    state = credit(Motivation(), kind="cover", seconds=2650, complete=False, day=DAY)
    state = feedback(state, kind="cover", day=DAY, recent=("redirect",), reaction="redirect")
    done = credit(state, kind="cover", day=DAY, seconds=50, complete=True)
    assert done.mood == "hopeful" and done.cover_feedback == -1
    corrected = feedback(done, kind="cover", day=DAY, recent=("redirect",), reaction="redirect")
    assert corrected.mood == "discouraged"
    assert feedback(corrected, kind="cover", day=DAY, recent=(), reaction=None).mood == "hopeful"
    assert done.mood_on(TOMORROW) == "steady"


def test_recent_reactions_can_reverse_a_long_earlier_trend_without_erasing_practice():
    state = finish(Motivation(), "cover")
    ratings = []
    evidence = []
    for reaction in ["encourage"] * 20 + ["redirect"] * 10:
        ratings.append(reaction)
        state = feedback(state, kind="cover", recent=tuple(ratings[-FEEDBACK_WINDOW:]), day=DAY)
        evidence.append(state.cover_feedback)
    assert evidence[19] == FEEDBACK_WINDOW and evidence[-1] == -FEEDBACK_WINDOW
    assert evidence[19:] == sorted(evidence[19:], reverse=True)
    assert state.cover_seconds == 2700 and state.cover_completed == 1
    assert choose(state, day=TOMORROW, owner=OWNER, disposition="restful").kind == "journal"


def test_support_can_only_tip_a_borderline_rest_and_cannot_pause_a_protected_draft():
    def visit(energy, reaction, **overrides):
        state = feedback(Motivation(energy=energy), kind="cover", day=DAY, recent=(reaction,) if reaction else ())
        args = dict(day=DAY, owner=OWNER, active="cover", autonomous=True)
        decision = choose(state, **(args | overrides))
        assert decision.state.energy == energy
        return decision.action

    assert visit(34, None) == "rest"
    assert visit(34, "encourage") == "resume"
    assert visit(36, None) == "resume"
    assert visit(36, "redirect") == "rest"
    assert visit(36, "redirect", protected=True) == "resume"
    assert visit(36, "redirect", autonomous=False) == "resume"
    assert visit(90, "redirect") == "resume"
    assert visit(5, "encourage") == "rest"
    assert visit(5, "redirect", requested="cover") == "resume"


def test_partial_saves_do_not_change_energy_growth_or_completion():
    state = choose(Motivation(), day=DAY, owner=OWNER, interest="cover").state
    split = state
    for seconds in (0.000001, 0.124999, 17.5, 882.375, 900):
        split = credit(split, kind="cover", day=DAY, seconds=seconds, complete=False)
        split = from_dict(json.loads(json.dumps(asdict(split))))
    split = credit(split, kind="cover", day=DAY, seconds=900, complete=True)
    assert split == finish(state, "cover")
    assert split.cover_completed == 1 and split.streak == 1
    assert credit(split, kind="cover", day=TOMORROW, seconds=0, complete=True) == split
    away = choose(split, day=DAY + timedelta(days=90), owner=OWNER).state
    assert away.energy == 100 and away.cover_seconds == 2700 and away.journal_seconds == 0
    assert away.cover_completed == 1 and away.cover_feedback == 0


def test_a_save_at_midnight_does_not_mint_a_second_rest():
    start = choose(Motivation(), day=DAY, owner=OWNER, interest="cover").state
    whole = credit(start, kind="cover", day=TOMORROW, seconds=90, complete=False)
    split = credit(start, kind="cover", day=DAY, seconds=80, complete=False)
    split = credit(split, kind="cover", day=TOMORROW, seconds=10, complete=False)
    assert split == whole and whole.energy == 99
    assert choose(whole, day=TOMORROW, owner=OWNER, active="cover").state.energy == 99
    state = credit(whole, kind="cover", day=TOMORROW, seconds=2610, complete=True)
    next_day = TOMORROW + timedelta(days=1)
    resumed = choose(state, day=next_day, owner=OWNER)
    assert resumed.state.energy == 94
    assert choose(resumed.state, day=next_day, owner=OWNER, active="cover").state.energy == 94


def test_a_month_of_unprompted_work_grows_both_skills_with_occasional_rest():
    state = Motivation()
    starts, rests = [], []
    for offset in range(30):
        day = DAY + timedelta(days=offset)
        pick = choose(state, day=day, owner=OWNER)
        if pick.action == "rest":
            assert pick.kind is None and pick.state.mood == "tired"
            assert choose(pick.state, day=day, owner=OWNER) == pick
            assert pick.state.cover_seconds == state.cover_seconds
            rests.append(offset)
            state = pick.state
        else:
            starts.append(pick.kind)
            state = finish(pick.state, pick.kind, day)
        assert 0 <= state.energy <= 100
        state = from_dict(asdict(state))
    assert 0 < len(rests) <= 3 and all(b - a >= 4 for a, b in zip(rests, rests[1:]))
    assert state.cover_completed > 0 and state.journal_completed > 0
    assert state.cover_seconds + state.journal_seconds == len(starts) * 2700
    assert state.cover_feedback == state.journal_feedback == 0


def test_same_feedback_moves_both_groups_without_imposing_one_rotation():
    def late_choices(owner, reaction):
        state = Motivation()
        votes = []
        late = []
        for offset in range(90):
            day = DAY + timedelta(days=offset)
            pick = choose(state, day=day, owner=owner)
            state = pick.state
            if pick.kind is None:
                continue
            state = finish(state, pick.kind, day)
            if reaction and pick.kind == "cover" and len(votes) < FEEDBACK_WINDOW:
                votes.append(reaction)
                state = feedback(state, day=day, kind="cover", recent=tuple(votes), reaction=reaction)
            if offset >= 45:
                late.append(pick.kind)
        return late.count("cover") / len(late)

    owners = [sha256(f"cohort-{index}".encode()).hexdigest() for index in range(24)]
    groups = [[owner for owner in owners if int(owner[:2], 16) % 2 == group] for group in (0, 1)]
    counts = {}
    for group, roles in enumerate(groups):
        for signal in ("redirect", None, "encourage"):
            shares = [late_choices(owner, signal) for owner in roles]
            assert len(set(shares)) > 1
            counts[group, signal] = sum(shares) / len(shares)
        assert counts[group, "redirect"] < counts[group, None] < counts[group, "encourage"]
    for signal in ("redirect", None, "encourage"):
        assert counts[0, signal] > counts[1, signal]


def test_explicit_selection_ends_rest_without_a_free_energy_refill():
    tired = Motivation()
    for _ in range(3):
        tired = finish(tired, "cover")
    pause = choose(tired, day=TOMORROW, owner=OWNER)
    assert pause.action == "rest" and pause.state.next == "rest"
    selected = choose(pause.state, day=TOMORROW, owner=OWNER, requested="journal")
    assert selected.kind == selected.state.next == "journal"
    assert selected.state.energy == pause.state.energy
    exhausted = finish(selected.state, "journal", TOMORROW)
    assert choose(exhausted, day=TOMORROW + timedelta(days=1), owner=OWNER).action != "rest"


def test_change_has_hysteresis_and_shelving_needs_repeated_feedback_on_early_self_started_work():
    state = choose(Motivation(), day=DAY, owner=OWNER, interest="cover").state
    state = credit(state, kind="cover", seconds=300, complete=False, day=DAY)

    def visit(s, **overrides):
        inputs = dict(day=TOMORROW, active="cover", seconds=300, autonomous=True, owner=OWNER,
                      disposition="restful", active_feedback=s.latest_reaction)
        return choose(s, **(inputs | overrides))

    assert visit(state).action == "resume"
    once = feedback(state, day=DAY, kind="cover", recent=("redirect",), reaction="redirect")
    assert visit(once, day=DAY).state == once
    changed = visit(once)
    assert (changed.action, changed.kind) == ("switch", "journal")
    twice = feedback(once, day=DAY, kind="cover", recent=("redirect", "redirect"), reaction="redirect")
    shelved = visit(twice)
    assert (shelved.action, shelved.kind, shelved.state.next) == ("shelve", "journal", "journal")
    assert visit(twice, seconds=1000).action == "switch"
    assert visit(twice, seconds=1800).action == "resume"
    assert visit(twice, protected=True).action == "resume"
    assert visit(twice, autonomous=False).action == "resume"
    assert visit(twice, active_feedback=None).action == "resume"
    assert visit(twice, available=("cover",)).action == "resume"
    assert visit(twice, requested="cover").action == "resume"
    assert visit(shelved.state, day=TOMORROW + timedelta(days=1)).action == "resume"
    assert visit(shelved.state, requested="cover").kind == "cover"


def test_shelving_leaves_a_reclaim_window_then_allows_a_new_piece_without_a_chain_of_abandonments():
    state = Motivation(cover_feedback=-2, journal_feedback=-2)
    pick = choose(state, day=DAY, active="cover", seconds=300, autonomous=True,
                  owner=OWNER, disposition="restful", active_feedback="redirect")
    assert pick.action == "shelve"
    state = from_dict(asdict(pick.state))
    for index in range(7):
        assert not can_restart(state, kind="cover", day=DAY + timedelta(days=index))
    manual = choose(state, day=TOMORROW, active="journal", other="cover", requested="cover", owner=OWNER)
    assert (manual.action, manual.kind) == ("resume", "cover")
    later = DAY + timedelta(days=7)
    assert can_restart(state, kind="cover", day=later)
    intervening = choose(state, day=later, active="journal", seconds=300, autonomous=True,
                         owner=OWNER, disposition="playful", active_feedback="redirect")
    assert intervening.action != "shelve"  # no finished piece since the first one was set aside
    done = finish(finish(state, "journal"), "journal", TOMORROW)
    restarted = choose(done, day=later, owner=OWNER, interest="cover")
    assert (restarted.kind, restarted.action) == ("cover", "create")
    # The writer confirms the prior original was archived in the same transaction.
    saved = from_dict({**asdict(restarted.state), "reason": "fresh_start"})
    assert saved.reason == "fresh_start" and saved.cover_feedback == -2
    new_piece = choose(saved, day=later + timedelta(days=1), owner=OWNER,
                       active="cover", seconds=300, autonomous=True)
    assert new_piece.action != "shelve"  # negative reactions belonged to older covers


def test_shelved_directions_stay_off_the_automatic_shelf():
    assert choose(Motivation(), day=DAY, owner=OWNER, available=("journal",)).kind == "journal"
    assert choose(Motivation(), day=DAY, owner=OWNER, other="journal").action == "resume"
    assert choose(Motivation(), day=DAY, owner=OWNER, available=()).kind is None


def test_an_unrated_first_draft_needs_a_real_second_attempt_before_being_set_aside():
    original = "a" * 32
    state = Motivation()
    for offset in range(3):
        day = DAY + timedelta(days=offset)
        cover = choose(state, day=day, owner=OWNER, disposition="playful", interest="cover")
        assert cover.kind == "cover"
        state = finish(cover.state, "cover", day)
    start = DAY + timedelta(days=3)
    state = choose(state, day=start, owner=OWNER, disposition="restful", interest="journal").state
    assert state.next == "journal"
    state = credit(state, kind="journal", seconds=300, day=start, complete=False)

    def reconsider(state, day, **overrides):
        facts = dict(active="journal", active_id=original, seconds=state.journal_seconds,
                     autonomous=True, interest="cover", disposition="playful")
        return choose(state, day=day, owner=OWNER, **(facts | overrides))

    departure = start + timedelta(days=1)
    first = reconsider(state, departure)
    assert first.action == "switch" and first.kind == "cover"
    returned = departure + timedelta(days=1)
    later = departure + timedelta(days=7)
    other_done = finish(first.state, "cover", departure)
    back = choose(from_dict(asdict(other_done)), day=returned, owner=OWNER, other="journal")
    assert back.action == "resume" and back.kind == "journal"
    assert reconsider(back.state, later + timedelta(days=90)).action != "shelve"
    brief = credit(back.state, kind="journal", day=returned, seconds=89.999999, complete=False)
    assert reconsider(brief, later).action != "shelve"
    tried = credit(back.state, kind="journal", day=returned, seconds=90, complete=False)
    tried = from_dict(asdict(tried))
    assert tried.cover_feedback == tried.journal_feedback == 0
    assert reconsider(tried, later).action == "shelve"
    assert reconsider(tried, later, active_id="b" * 32).action != "shelve"
    assert reconsider(tried, later, active_feedback="encourage").action != "shelve"
    assert reconsider(tried, later, protected=True).action == "resume"
    assert reconsider(tried, later, autonomous=False).action == "resume"
    assert reconsider(tried, later, requested="journal").action == "resume"
    claimed = reconsider(tried, returned, requested="journal")
    assert claimed.state.left_id is None and reconsider(claimed.state, later).action != "shelve"
    assert reconsider(tried, later, disposition="restful", interest="journal").action == "resume"
    assert reconsider(tried, returned + timedelta(days=1)).action == "resume"
    no_completion = credit(first.state, kind="journal", day=returned, seconds=90, complete=False)
    assert reconsider(no_completion, later).action != "shelve"


@pytest.mark.parametrize("bad", [
    None, [], {"energy": float("inf")}, {"energy": 101}, {"last_rest": -1}, {"decision": "delete"},
    {"cover_seconds": True}, {"next": "unverified"}, {"cover_completed": -1}, {"journal_feedback": 1.5},
    {"left_id": "a" * 32, "last_change": 1, "left_seconds": 300},
])
def test_unusable_persistent_values_are_rejected(bad):
    with pytest.raises(ValueError):
        from_dict(bad)
