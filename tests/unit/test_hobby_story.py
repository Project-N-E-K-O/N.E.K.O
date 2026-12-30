"""A title changes what happens inside the story, including first editions."""

import pytest

from main_logic import hobby_chapters, hobby_ledger
from main_logic.hobby_story import render

pytestmark = pytest.mark.unit


def test_the_same_picture_can_leave_two_different_stories():
    _, base = hobby_ledger._journal(1, 4, False)
    journey = render(base, title="月台以南", stage=4)
    call = render(base, title="猫爪星球来电", stage=4)
    assert "薄荷叶擦过窗框" in journey and "薄荷叶擦过窗框" in call
    assert "贴在枕木" in journey and "听筒" in call.split("\n\n")[5]
    assert "星环缺了一截" in journey and "长出一根枕木" in journey
    assert "缠住了六颗星" in call and "一齐松了手" in call
    assert "电话" not in journey and "企鹅" not in call
    assert "九根竖线" not in journey and "两道波纹" not in journey


def test_the_marks_carry_this_story_and_a_change_of_direction_changes_the_outcome():
    _, base = hobby_ledger._journal(2, 4, True)
    options = dict(title="玻璃花房", stage=4)
    beat = render(base, **options, motif="bars")
    echo = render(base, **options, motif="waves", feedback="encourage")
    turned = render(base, **options, motif="waves", feedback="redirect")
    assert "旧铁盒" in beat and "九根竖线" in beat and "花苞" in beat
    assert "两道波纹" in echo and "回声" in echo and "花苞" in echo
    assert "两道波纹" in turned and "种子" in turned and "花苞" not in turned
    assert "薄荷叶" not in echo and "九根竖线" not in turned
    assert echo == render(base, **options, motif="waves", feedback="encourage")


@pytest.mark.parametrize("feedback", [None, "encourage", "redirect"])
def test_the_picture_itself_drives_the_encounter_even_without_an_ornament(feedback):
    # Hold the entire journal, its style and the response fixed. Each named
    # sleeve should do something different with precisely the same sound.
    _, base = hobby_ledger._journal(6, 2, True)
    endings = set()
    for titles, _ in hobby_ledger._ALBUMS + hobby_chapters.ALBUMS:
        for title in titles:
            story = render(base, title=title, stage=2, feedback=feedback)
            meeting = story.strip().split("\n\n")[-1]
            assert "白绒毛" in meeting
            assert "九根竖线" not in meeting and "两道波纹" not in meeting
            last = meeting.removesuffix("。").split("。")[-1]
            assert last not in endings, (title, last)
            endings.add(last)


def test_all_named_sleeves_advance_with_their_story_and_preserve_the_original_print():
    albums = hobby_ledger._ALBUMS + hobby_chapters.ALBUMS
    for titles, _ in albums:
        for title in titles:
            earlier = ""
            for stage in (1, 2, 3, 4):
                _, base = hobby_ledger._journal(1, stage, False)
                result = render(base, title=title, stage=stage)
                assert result.startswith(earlier)
                assert result.count(f"《{title}》") == 1
                assert result.startswith("# 月亮的零钱\n\n*窗边短篇 · 01*\n\n")
                assert all(p in result for p in base.split("\n\n"))
                earlier = result
            alternate = render(base, title=title, stage=4, feedback="redirect")
            assert alternate.split("\n\n")[-2] != result.split("\n\n")[-2]


def test_each_existing_story_lends_its_own_sound_in_either_style():
    sounds = set()
    for edition in range(1, len(hobby_ledger._JOURNALS) + 1):
        for playful in (True, False):
            _, base = hobby_ledger._journal(edition, 4, playful)
            result = render(base, title="纸船航线", stage=4)
            assert "地图折进了船底" in result and "通往岸边的蓝线" in result
            assert result.endswith(base.split("\n\n", 5)[-1])
            sounds.add(result.split("\n\n")[5])
    assert len(sounds) == len(hobby_ledger._JOURNALS)


def test_future_options_and_existing_inserts_do_not_rewrite_the_original():
    _, base = hobby_ledger._journal(4, 4, True)
    _, insert = hobby_ledger._journal(4, 4, True, album="玻璃花房")
    assert render(base, title="Unknown", stage=4) == base
    assert render(base, title="月台以南", stage=4, motif="unknown") == base
    assert render(base, title="月台以南", stage=4, feedback="unknown") == base
    assert render(insert, title="月台以南", stage=4) == insert
