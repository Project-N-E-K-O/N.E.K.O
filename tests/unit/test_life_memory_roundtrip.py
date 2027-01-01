"""Originals, appointments and the printed story survive independent book opens."""

import base64
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from main_logic import hobby_archive, hobby_life, hobby_preview
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS, cover_title_pair
from main_logic.role_runtime import install_life, runtime
from main_logic.role_runtime.life_agenda import NamingEdit
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_stage import work_clock  # noqa: F401
from tests.unit.test_life_journey import _action, _frames, window  # noqa: F401

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 1)
NEXT = timedelta(days=1)
START = DAY + 12 * NEXT


def _credit(book, work, seconds, day):
    committed, gained = book.advance_interval(
        work.id, selection=work.selection, previous_seconds=work.seconds, seconds=seconds,
        event_id=f"{work.id}-{work.seconds}", credit_day=day, life=True,
    )
    assert gained == seconds
    return committed


def _name(book, cover, today, **fields):
    edit = NamingEdit(cover.id, book.read_agenda().revision, **fields)
    assert edit.apply(book, today=today, authorized=lambda: True)


def _old_profile(root, role):
    """A parked original, a jointly named cover, and a different cover promised tomorrow."""
    book = HobbyLedger(root, role)
    first = book.visit(DAY, choice="cover", life=True)
    first = _credit(book, first, WORK_SECONDS, DAY)
    assert hobby_life.react(book, first, book.read_life()[1].revision, "redirect",
                            day=DAY, authorized=lambda: True)
    early = book.visit(DAY + NEXT, life=True, interest="cover", disposition="playful")
    early = _credit(book, early, 300, DAY + NEXT)
    assert hobby_life.react(book, early, book.read_life()[1].revision, "redirect",
                            day=DAY + NEXT, authorized=lambda: True)
    other = book.visit(DAY + 2 * NEXT, life=True, interest="journal")
    assert other.kind == "journal" and book.read_life()[2] == ("cover",)
    _credit(book, other, WORK_SECONDS, DAY + 2 * NEXT)
    later = DAY + 9 * NEXT
    source = book.visit(later, life=True, interest="cover", disposition="playful")
    assert source.kind == "cover" and source.id != early.id
    assert hobby_archive.read((root, role), early.id).content == early.content
    _name(book, source, later, day=later + NEXT)
    finished = _credit(book, source, WORK_SECONDS, later)
    titles = cover_title_pair(finished.title)
    _name(book, source, later + NEXT, choice=1 - titles.index(finished.title))
    assert book.read(source.id).title != finished.title
    reserved = book.visit(START, choice="cover", life=True)
    _name(book, reserved, START, day=START + NEXT)
    assert book.read_agenda().latest_named.id == source.id
    assert book.read_agenda().naming_cover.id == reserved.id
    return book


def _original(book, work_id):
    # An older build only knows this row. Compare the bytes separately from
    # the displayed title, which is allowed to change.
    with book._db() as db:
        return tuple(db.execute("SELECT title,content FROM works WHERE id=?", (work_id,)).fetchone())


def _new_chapter(root, role):
    book = HobbyLedger(root, role, create=False)
    draft = book.visit(START, choice="journal", life=True)
    return _credit(book, draft, 900, START)


def _same_name_role(root, uid):
    manager = SimpleNamespace(
        lanlan_name="Lan", character_basic_config={"Lan": {"_reserved": {"character_uid": uid}}},
        _config_manager=SimpleNamespace(app_docs_dir=root),
    )
    return runtime.get_runtime(manager)


@pytest.mark.asyncio
async def test_same_name_roles_with_identically_named_covers_keep_their_own_pairs(tmp_path, monkeypatch):
    from main_logic import hobby_memories

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    roles = [_same_name_role(tmp_path, uid * 32) for uid in ("a", "b")]
    try:
        identities = [install_life.profile(owner) for owner in roles]
        assert identities[0] != identities[1]
        books = [_old_profile(*identity) for identity in identities]
        names = [book.read(book.read_agenda().latest_named.id) for book in books]
        assert names[0].title == names[1].title and names[0].id != names[1].id
        chapters = [_new_chapter(*identity) for identity in identities]
        for index, identity in enumerate(identities):
            story, cover = chapters[index], names[index]
            assert story.source.work_id == cover.id and story.source.title == cover.title
            assert hobby_memories.read_pair(identities[1 - index], story.id, story.source) is None
            assert hobby_memories.read_pair(identity, story.id, chapters[1 - index].source) is None

        _name(books[0], names[0], START, restore=True)
        assert books[1].read_agenda().latest_alias == names[1].title
    finally:
        for owner in roles:
            await owner.aclose()


def test_continuation_preserves_the_printed_name_and_a_different_appointment(tmp_path):
    from main_logic import hobby_memories

    identity = tmp_path, "a" * 32
    book = _old_profile(*identity)
    agenda = book.read_agenda()
    saved = book.read(agenda.latest_named.id)
    original = _original(book, saved.id)
    (archived,), more = hobby_archive.page(identity)
    assert not more and archived.title == saved.title and archived.id != saved.id
    parked = hobby_archive.read(identity, archived.id)
    story = _new_chapter(*identity)
    assert _original(book, story.id)[1] != story.content
    _name(book, saved, START + NEXT, restore=True)
    assert book.read(saved.id).title == original[0] != saved.title
    assert book.read(story.id).content == story.content

    resumed = HobbyLedger(*identity, create=False)
    continued = _credit(resumed, resumed.read(), 900, START + NEXT)
    assert continued.id == story.id and continued.source == story.source
    assert hobby_preview.read_current_view(identity)["work"]["content"] == continued.content
    done = _credit(resumed, continued, 900, START + NEXT)
    assert done.complete and done.seconds == WORK_SECONDS
    following = resumed.visit(START + NEXT, choice="journal", life=True)
    assert following.id != done.id and following.source is None
    printed, source = hobby_memories.read_pair(identity, None, None)
    assert (printed.id, printed.content) == (done.id, done.content)
    assert (source.id, source.title, source.content) == (saved.id, saved.title, saved.content)
    assert _original(resumed, saved.id) == original
    assert hobby_archive.read(identity, archived.id) == parked
    assert resumed.read_agenda().naming_cover == agenda.naming_cover
    assert resumed.read_agenda().naming_day == START + NEXT


def test_withdrawal_before_the_story_leaves_no_source_even_with_matching_archive(tmp_path):
    from main_logic import hobby_memories

    identity = tmp_path, "c" * 32
    book = _old_profile(*identity)
    named = book.read(book.read_agenda().latest_named.id)
    assert hobby_archive.page(identity)[0][0].title == named.title
    _name(book, named, START, restore=True)
    story = _new_chapter(*identity)
    assert story.source is None and story.content == _original(book, story.id)[1]
    assert hobby_memories.read_pair(identity, None, None) is None
    assert book.read_agenda().naming_day == START + NEXT


def test_missing_cover_keeps_story_readable_without_substituting_a_same_title_draft(tmp_path):
    from main_logic import hobby_memories

    identity = tmp_path, "d" * 32
    book = _old_profile(*identity)
    story = _new_chapter(*identity)
    archive = hobby_archive.page(identity)[0][0]
    assert archive.title == story.source.title and archive.id != story.source.work_id
    # Simulate a partial restore in this synthetic ledger only.
    with book._db(write=True) as db:
        db.execute("DELETE FROM works WHERE id=?", (story.source.work_id,))
    assert hobby_memories.read_pair(identity, story.id, story.source) is None
    assert hobby_preview.read_current_view(identity)["work"]["content"] == story.content
    assert book.read(story.id).content == story.content
    assert hobby_archive.read(identity, archive.id).seconds == 300


@pytest.mark.asyncio
async def test_rest_reopens_the_same_half_written_story_and_its_cover(window, work_clock):
    start = datetime.combine(work_clock.day, time(8)).timestamp()

    def wall():
        return start + work_clock.seconds

    async with window() as (owner, studio):
        studio.wall_time = wall
        await _action(owner, "choose_cover")
        await _action(owner, "reserve")
        work_clock.day += NEXT
        work_clock.seconds += 86400
        names = (await _action(owner, "sync"))["choices"]
        await _action(owner, "choose", choice=1 - names.index(studio.work.title))
        # Earn fatigue through ordinary work. Leave a newer, unrelated cover
        # on the shelf, so reopening cannot just pick the most recent cover.
        for kind, seconds in (("cover", 2700), ("cover", 2700), ("cover", 1470), ("journal", 1200)):
            await _action(owner, "choose_" + kind)
            assert (await _action(owner, "work"))["working"]
            work_clock.seconds += seconds
            await _action(owner, "leisure")
        book = HobbyLedger(*studio.identity, create=False)
        draft = book.read()
        cover = book.read(book.read_agenda().latest_named.id)
        assert draft.seconds == 1200 and draft.source.work_id == cover.id
        assert draft.source.title == cover.title and cover.complete
        work_clock.day += NEXT
        work_clock.seconds = 2 * 86400
        assert (await _action(owner, "work"))["activity"]["state"] == "resting"
        due = book.read_life()[0].rest_until
        assert due > wall() and not studio.working

    work_clock.seconds += due - wall() - 60
    async with window() as (owner, studio):
        studio.wall_time = wall
        assert (await _action(owner, "work"))["activity"]["state"] == "resting"
        assert book.read_life()[0].rest_until == due
        work_clock.seconds += 60
        studio._rest_wake._run()
        await wait_until(lambda: _frames(owner)[-1]["working"])
        assert studio._rest_wake is None
        resumed = book.read()
        assert resumed.id == draft.id and resumed.source == draft.source
        assert resumed.content == draft.content and resumed.seconds == 1200
        work_clock.seconds += 600
        view = await _action(owner, "leisure")
        current = book.read()
        assert current.id == draft.id and current.seconds == 1800 and current.stage == draft.stage + 1
        assert current.source == draft.source and book.read_life()[0].journal_seconds == 1800
        with book._db() as db:
            pair, = db.execute("SELECT story_id,cover_id FROM hobby_memories")
            assert tuple(pair) == (draft.id, cover.id)
        reply = await _action(owner, "show_source", memory_request="reopened", work_key=view["work"]["key"])
        article = reply["article"]
        assert article["text"] == current.content != draft.content
        assert article["source_title"] == cover.title
        assert base64.b64decode(article["source_image"].split(",")[1]).decode() == cover.content
        owner.manager.session.stream_text.assert_not_awaited()
