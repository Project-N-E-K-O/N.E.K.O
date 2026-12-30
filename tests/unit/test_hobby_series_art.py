"""A linked printing changes the picture, never the v1 manuscript or its title."""

from dataclasses import replace
from datetime import date
from xml.etree import ElementTree as ET

import pytest

from main_logic import hobby_ledger as ledger
from main_logic import hobby_series_art as art
from main_logic.hobby_memories import Source
from main_logic.hobby_series import Link

pytestmark = pytest.mark.unit


def _story(edition, *, playful=False, source=None):
    title, text = ledger._journal(edition, 4, playful)
    work = ledger.Work("a" * 32, "journal", title, ledger.WORK_SECONDS, date(2026, 12, 29), text, 1)
    return ledger.journal_print(None, replace(work, source=source), edition) if source else work


def _link(story, edition, cover=4):
    return Link(
        story.id, story.title, edition, "b" * 32, ledger._cover(cover, 1, False, "blue")[0], cover,
        art.subject(story), story.source.motif if story.source else None,
    )


def _shapes(svg):
    """Compare geometry independently of names, colour, markup and file size."""
    return tuple(path.attrib["d"] for path in ET.fromstring(svg).findall(".//{*}path"))


def test_frozen_penguin_resolution_changes_the_prop_and_the_return_ticket():
    # The thirteenth story is not by itself a penguin story.
    assert art.subject(_story(13)) is None
    source = Source("c" * 32, "月台以南", 2, motif="bars", original_title="猫爪星球来电")
    original = _story(13, source=source)
    detour = _story(13, source=replace(source, feedback="redirect"))
    ticket, lodging = _link(original, 13), _link(detour, 13)
    assert "枕木" in original.content and "回程票" in art.ending(ticket)
    assert "六枚星星贴纸" in detour.content and "第六颗星" in art.ending(lodging)
    _, base = ledger._cover(4, 4, False, "mint")
    printed = art.render(base, 4, ticket)
    case = art.render(base, 4, lodging)
    assert _shapes(printed) != _shapes(case)
    assert ledger._ORNAMENTS["bars"] in printed and ledger._ORNAMENTS["bars"] not in case
    waves = _link(_story(13, source=replace(source, motif="waves")), 13)
    assert ledger._ORNAMENTS["waves"] in art.render(base, 4, waves)


def test_verified_printings_beyond_the_first_three_have_their_own_illustrations():
    _, base = ledger._cover(4, 4, False, "blue")
    seen = {}
    for edition in range(1, len(ledger._JOURNALS) + 1):
        plain = _story(edition)
        plate = art.subject(plain)
        assert art.subject(_story(edition, playful=True)) == plate
        assert art.subject(_story(edition + len(ledger._JOURNALS))) == plate
        if plate is not None:
            link = _link(plain, edition)
            assert art.ending(link)
            seen[edition] = _shapes(art.render(base, 4, link))
    assert {1, 2, 3, 31, 39, 43, 45} <= seen.keys()
    assert len(set(seen.values())) == len(seen)
    assert art.subject(replace(_story(1), seconds=ledger.WORK_SECONDS - 1)) is None
    assert art.subject(replace(_story(1), kind="cover")) is None
    assert art.subject(replace(_story(1), title="月亮的零钱续篇")) is None


@pytest.mark.parametrize("edition", [1, 2, 3, 4, 12, 24, 49])
def test_all_four_stages_keep_the_print_choices_and_the_v1_reverse_side(edition):
    link = _link(_story(1), 1, edition)
    stages = []
    for stage in (1, 2, 3, 4):
        title, base = ledger._cover(edition, stage, True, "orange", "waves", expression=False)
        printed = art.render(base, stage, link)
        assert printed != base and ledger._ORNAMENTS["waves"] in printed
        assert len(printed.encode()) <= 32_768
        assert all(tag not in printed for tag in ("<script", "href=", "<image"))
        assert ledger.matches_template("cover", title, base, stage, edition, displayed=True)
        assert not ledger.matches_template("cover", title, printed, stage, edition, displayed=True)
        assert art.render(printed, stage, link) == printed
        svg = ET.fromstring(printed)
        assert svg.attrib == ET.fromstring(base).attrib
        assert svg[0].text == title
        assert [node.text for node in svg.findall(".//{*}text")] == [
            node.text for node in ET.fromstring(base).findall(".//{*}text")
        ]
        if stage >= 2:
            assert all(color in printed for color in ledger._PALETTES["orange"])
        if stage == 4 and edition >= ledger.FIRST_EXPANDED_EDITION:
            back = '<g transform="translate(696 0)">'
            assert back in printed and printed.partition(back)[2] == base.partition(back)[2]
        stages.append(printed)
    assert len(set(stages)) == 4


def test_future_plate_and_unfamiliar_layout_keep_the_original_bytes():
    link = _link(_story(2), 2)
    _, base = ledger._cover(4, 3, False, "blue")
    for unknown in (replace(link, version=2), replace(link, subject="unknown")):
        assert not art.ending(unknown)
        assert art.render(base, 3, unknown) == base
    assert art.render("<svg></svg>", 3, link) == "<svg></svg>"
    assert art.render(base, 5, link) == base
