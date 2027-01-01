"""Only an actual free cover can turn one recent story into a pair."""

from dataclasses import asdict, replace
from datetime import date, timedelta
from hashlib import sha256

import pytest

from main_logic import hobby_motivation as motivation
from main_logic.hobby_series_choice import RECENT_WORKS, choose

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 29)
TOMORROW = DAY + timedelta(days=1)
OWNER = sha256(("20" * 16).encode()).hexdigest()


def _finish_story(owner):
    start = motivation.choose(motivation.Motivation(), owner=owner, day=DAY)
    assert start.kind == "journal"
    return motivation.credit(start.state, kind=start.kind, seconds=2700, complete=True, day=DAY)


def _accepted(state, **changes):
    # Hold the work and mood fixed across roles, without sampling wall time
    # or depending on a particular drawing's random row identity.
    args = dict(day=TOMORROW, edition=1, gap=0, state=state, feedback=None)
    return {
        i for i in range(100)
        if choose(owner=sha256(str(i).encode()).hexdigest(), **(args | changes))
    }


def test_an_ordinary_story_can_lead_to_a_picture_without_a_request_or_rating():
    story = _finish_story(OWNER)
    decision = motivation.choose(story, owner=OWNER, day=TOMORROW)
    assert decision.action == "create" and decision.kind == "cover"
    before = asdict(decision.state)
    assert choose(owner=OWNER, state=decision.state, day=TOMORROW, edition=1, gap=0, feedback=None)
    assert asdict(decision.state) == before
    # A reopened book with identical facts cannot roll again just by waiting.
    restored = motivation.from_dict(before)
    assert choose(owner=OWNER, state=restored, day=TOMORROW + timedelta(days=180),
                  edition=1, gap=0, feedback=None)


def test_the_studio_owns_the_medium_and_the_break():
    story = _finish_story(OWNER)
    options = dict(day=TOMORROW, owner=OWNER)
    for decision in (
        motivation.choose(story, requested="cover", **options),
        motivation.choose(story, active="cover", protected=True, **options),
        motivation.choose(story, disposition="restful", **options),
        motivation.choose(replace(story, energy=0), **options),
    ):
        assert not _accepted(decision.state, feedback="encourage")


def test_a_story_can_return_after_another_piece_then_give_way_to_new_work():
    state = motivation.choose(_finish_story(OWNER), owner=OWNER, day=TOMORROW).state
    first = _accepted(state)
    later = _accepted(state, gap=1)
    back = _accepted(state, gap=RECENT_WORKS - 1)
    assert back < first < later
    assert not _accepted(state, gap=RECENT_WORKS, feedback="encourage")
    assert not _accepted(state, gap=-1)
    # The next slot can reverse the decision in either direction.
    other = _accepted(state, edition=2)
    assert first - other and other - first


def test_a_reaction_affects_close_choices_once_and_can_be_replaced_or_cleared():
    state = motivation.choose(_finish_story(OWNER), owner=OWNER, day=TOMORROW).state
    liked = motivation.feedback(state, day=TOMORROW, kind="journal", recent=("encourage",), reaction="encourage")
    changed = motivation.feedback(liked, day=TOMORROW, kind="journal", recent=("redirect",), reaction="redirect")
    cleared = motivation.feedback(changed, day=TOMORROW, kind="journal", recent=())
    quiet = _accepted(state)
    assert _accepted(changed) < quiet < _accepted(liked)
    assert _accepted(liked, feedback="encourage") == _accepted(state, feedback="encourage")
    assert not _accepted(changed, feedback="redirect")
    assert _accepted(cleared) == quiet
    # Even at the best interval, a positive reaction leaves some roles
    # inclined to make a stand-alone drawing.
    assert 0 < len(quiet) < len(_accepted(liked, gap=1, feedback="encourage")) < 100
