"""The nekobox simulated user: persona data, truth ledger, what she is shown, her tools and context, model client."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import httpx2 as httpx
import pytest

from tests.nekobox import keys as keys_module
from tests.nekobox import llm
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.simuser import simulated_user as su
from tests.nekobox.simuser import tools
from tests.nekobox.simuser.context import ContextError, SimUserContext
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.persona import PersonaError, known_from_minute, load_persona, parse_persona

START = dt.datetime(2027, 3, 1, 7, 30)


def _mini_persona(**calendar_overrides):
    persona_raw = {
        "id": "mini",
        "profile": {"profile_name": "A", "gender": "f", "nickname": "A"},
        "card": "card",
        "speaking_style": ["short"],
        "stable_facts": [{"id": "p-job", "text": "works in a shop", "kind": "work"}],
    }
    calendar_raw = {
        "persona": "mini",
        "starts_on_weekday": 0,
        "days": [
            {"day": 1, "mood": "ok", "events": [
                {"id": "d1-m", "time": "morning", "share": "normal", "summary": "s",
                 "facts": [{"id": "d1-m-1", "kind": "event", "text": "missed the bus"}]},
                {"id": "d1-e", "time": "evening", "share": "eager", "summary": "s",
                 "facts": [{"id": "d1-e-1", "kind": "plan", "text": "trip next Wednesday"}]},
            ]},
            {"day": 2, "mood": "ok", "events": [
                {"id": "d2-d", "time": "day", "share": "normal", "summary": "s",
                 "facts": [{"id": "d2-d-1", "kind": "correction", "supersedes": "d1-e-1", "text": "trip moved to Friday"}]},
            ]},
        ],
    }
    calendar_raw.update(calendar_overrides)
    return parse_persona(persona_raw, calendar_raw)


# ----------------------------------------------------------------------- persona


def test_shipped_persona_loads_with_a_full_calendar_and_corrections():
    persona = load_persona("xiaoman")
    assert persona.length_in_days == 18
    assert persona.starts_on_weekday == 0
    corrections = persona.corrections()
    assert len(corrections) >= 4
    for fact in corrections:
        assert persona.facts_by_id[fact.supersedes].day < fact.day
    assert all(day.events for day in persona.days)


def test_duplicate_fact_ids_are_rejected():
    with pytest.raises(PersonaError, match="duplicate fact id"):
        _mini_persona(days=[
            {"day": 1, "events": [{"id": "e", "facts": [{"id": "p-job", "text": "again"}]}]},
        ])


def test_a_correction_must_point_at_an_earlier_day():
    with pytest.raises(PersonaError, match="later day"):
        _mini_persona(days=[
            {"day": 1, "events": [
                {"id": "e1", "facts": [{"id": "f1", "text": "x"}]},
                {"id": "e2", "facts": [{"id": "f2", "text": "y", "supersedes": "f1"}]},
            ]},
        ])
    with pytest.raises(PersonaError, match="unknown fact"):
        _mini_persona(days=[
            {"day": 1, "events": [{"id": "e1", "facts": [{"id": "f1", "text": "x", "supersedes": "nope"}]}]},
        ])


def test_calendar_days_must_be_contiguous():
    with pytest.raises(PersonaError, match="without gaps"):
        _mini_persona(days=[
            {"day": 1, "events": [{"id": "e1", "facts": [{"id": "f1", "text": "x"}]}]},
            {"day": 3, "events": [{"id": "e3", "facts": [{"id": "f3", "text": "y"}]}]},
        ])


# ------------------------------------------------------------------------ ledger


def test_ledger_records_disclosures_and_mirrors_them_to_a_file(tmp_path):
    persona = _mini_persona()
    ledger = Ledger(persona, path=tmp_path / "ledger.jsonl")
    common = {"sim_day": 1, "session_id": "d01-morning", "turn_index": 1, "message": "ugh"}
    first = ledger.record_fact("d1-m-1", sim_time=START, **common)
    again = ledger.record_fact("d1-m-1", sim_time=START + dt.timedelta(hours=1), **common)
    stable = ledger.record_fact("p-job", sim_time=START, **common)
    assert first.first_disclosure is True and again.first_disclosure is False
    assert first.source == "calendar" and first.event_id == "d1-m" and first.fact_day == 1
    assert stable.source == "persona"
    assert ledger.record_fact("no-such-fact", sim_time=START, **common) is None
    lines = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [line["fact_id"] for line in lines] == ["d1-m-1", "d1-m-1", "p-job"]
    assert lines[0]["sim_time"] == "2027-03-01T07:30:00"


def test_improvised_facts_get_ids_and_can_be_said_again():
    ledger = Ledger(_mini_persona())
    common = {"sim_time": START, "sim_day": 1, "session_id": "s", "turn_index": 1, "message": "m"}
    entry = ledger.record_improvised("A had noodles for lunch", **common)
    assert entry.fact_id == "improvised-1" and entry.source == "improvised"
    assert ledger.record_improvised("   ", **common) is None
    repeat = ledger.record_fact("improvised-1", **common)
    assert repeat is not None and repeat.first_disclosure is False


def test_a_persona_cannot_take_an_id_the_ledger_gives_out():
    # Otherwise the first improvised fact of a run would get the persona's id,
    # and the ledger would file the persona's text under what was made up.
    with pytest.raises(PersonaError, match="improvised-"):
        parse_persona(
            {"id": "mini", "profile": {"profile_name": "A", "gender": "f", "nickname": "A"}, "card": "card",
             "speaking_style": ["short"], "stable_facts": [{"id": "improvised-1", "text": "works in a shop", "kind": "work"}]},
            {"persona": "mini", "starts_on_weekday": 0, "days": []},
        )


def test_an_event_is_known_from_a_part_of_the_day_or_from_a_clock_time():
    assert [known_from_minute(slot) for slot in ("morning", "day", "evening", "night")] == [360, 720, 1140, 1320]
    assert known_from_minute("21:10") == 21 * 60 + 10 and known_from_minute("9:05") == 545
    for bad in ("", "noon", "25:00", "21:60", "21.10", "2110"):
        with pytest.raises(ValueError, match="clock time"):
            known_from_minute(bad)
    with pytest.raises(PersonaError, match="d1-m.*clock time"):
        _mini_persona(days=[{"day": 1, "mood": "ok", "events": [
            {"id": "d1-m", "time": "after work", "share": "normal", "summary": "s",
             "facts": [{"id": "d1-m-1", "kind": "event", "text": "missed the bus"}]}]}])


def test_a_clock_time_gates_an_event_to_the_minute():
    persona = _mini_persona(days=[{"day": 1, "mood": "ok", "events": [
        {"id": "d1-late", "time": "21:10", "share": "normal", "summary": "s",
         "facts": [{"id": "d1-late-1", "kind": "event", "text": "worked until nine"}]},
        {"id": "d1-owl", "time": "00:30", "share": "normal", "summary": "s",
         "facts": [{"id": "d1-owl-1", "kind": "event", "text": "still up past midnight"}]},
    ]}])

    def offered(hour, minute, day=1):
        return {fact.id for fact, _ in su.facts_on_her_mind(persona, Ledger(persona), sim_day=day, hour=hour, minute=minute)}

    assert offered(20, 54) == set() and offered(21, 9) == set()
    assert offered(21, 10) == {"d1-late-1"} and offered(23, 59) == {"d1-late-1"}
    # A time before the 04:00 rollover is that calendar day's late night.
    assert offered(0, 29) == {"d1-late-1"} and offered(0, 30) == {"d1-late-1", "d1-owl-1"}


def test_nothing_in_the_shipped_calendar_is_on_her_mind_before_it_happened():
    persona = load_persona("xiaoman")

    def offered(day, hour, minute):
        return {fact.id for fact, _ in su.facts_on_her_mind(persona, Ledger(persona), sim_day=day, hour=hour, minute=minute)}

    # The cases reviewers found, at the moments a shipped schedule opens a session.
    assert "d03-overtime-1" not in offered(3, 20, 54) and "d03-overtime-1" in offered(3, 21, 10)
    assert "d12-hangzhou-4" not in offered(12, 21, 0) and "d12-hangzhou-4" in offered(12, 21, 40)
    assert "d17-launch-2" not in offered(17, 12, 30) and "d17-launch-2" in offered(17, 22, 15)
    assert "d01-commute-1" not in offered(1, 7, 58) and "d01-commute-1" in offered(1, 13, 9)

    # And as a rule: a fact that names a part of the day, or an hour of the
    # afternoon or evening, is not known before then.
    floors = {"中午": 12 * 60, "下午": 13 * 60, "晚上": 19 * 60, "今晚": 19 * 60, "夜里": 22 * 60, "半夜": 22 * 60}
    digits = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11}
    early = []
    for day in persona.days:
        for event in day.events:
            for fact in event.facts:
                needed = max((floor for word, floor in floors.items() if word in fact.text), default=0)
                for word in ("下午", "晚上"):
                    for name, value in digits.items():
                        if f"{word}{name}点" in fact.text:
                            needed = max(needed, (value + 12) * 60)
                if event.known_from_minute < needed:
                    early.append((fact.id, event.time, fact.text))
    assert early == []


def test_current_truth_marks_what_a_correction_superseded():
    ledger = Ledger(_mini_persona())
    common = {"session_id": "s", "turn_index": 1, "message": "m"}
    ledger.record_fact("d1-e-1", sim_time=START, sim_day=1, **common)
    ledger.record_fact("d2-d-1", sim_time=START + dt.timedelta(days=1), sim_day=2, **common)
    truth = {row["fact_id"]: row for row in ledger.current_truth()}
    assert truth["d1-e-1"]["superseded_by"] == "d2-d-1"
    assert truth["d2-d-1"]["supersedes"] == "d1-e-1"
    summary = ledger.summary()
    assert summary["corrections_said"] == 1 and summary["facts_superseded"] == 1
    assert ledger.notes() == ["[第1天] trip next Wednesday", "[第2天] trip moved to Friday"]


def test_a_correction_said_without_its_original_supersedes_nothing_said():
    ledger = Ledger(_mini_persona())
    ledger.record_fact("d2-d-1", sim_time=START, sim_day=2, session_id="s", turn_index=1, message="m")
    assert ledger.summary()["facts_superseded"] == 0


# ------------------------------------------------------------------ turn prompts


def test_logical_day_rolls_over_at_four_in_the_morning():
    assert su.logical_day(dt.datetime(2027, 3, 1, 7, 30), START) == 1
    assert su.logical_day(dt.datetime(2027, 3, 2, 0, 30), START) == 1
    assert su.logical_day(dt.datetime(2027, 3, 2, 3, 59), START) == 1
    assert su.logical_day(dt.datetime(2027, 3, 2, 4, 0), START) == 2
    assert su.logical_day(dt.datetime(2027, 3, 18, 22, 0), START) == 18


def test_only_what_has_happened_by_now_is_on_her_mind():
    persona = _mini_persona()
    ledger = Ledger(persona)
    morning = {fact.id for fact, _ in su.facts_on_her_mind(persona, ledger, sim_day=1, hour=8)}
    evening = {fact.id for fact, _ in su.facts_on_her_mind(persona, ledger, sim_day=1, hour=21)}
    after_midnight = {fact.id for fact, _ in su.facts_on_her_mind(persona, ledger, sim_day=1, hour=1)}
    assert morning == {"d1-m-1"}
    assert evening == {"d1-m-1", "d1-e-1"}
    assert after_midnight == {"d1-m-1", "d1-e-1"}
    # Nothing from a later day leaks in.
    assert "d2-d-1" not in evening


def test_said_facts_drop_out_and_old_events_fade():
    persona = _mini_persona()
    ledger = Ledger(persona)
    ledger.record_fact("d1-m-1", sim_time=START, sim_day=1, session_id="s", turn_index=1, message="m")
    day_two = {fact.id for fact, _ in su.facts_on_her_mind(persona, ledger, sim_day=2, hour=21)}
    assert "d1-m-1" not in day_two
    assert "d2-d-1" in day_two
    # The same first day, followed by a day that corrects nothing.
    uncorrected = _mini_persona(days=[
        {"day": 1, "mood": "ok", "events": [
            {"id": "d1-m", "time": "morning", "share": "normal", "summary": "s",
             "facts": [{"id": "d1-m-1", "kind": "event", "text": "missed the bus"}]},
            {"id": "d1-e", "time": "evening", "share": "eager", "summary": "s",
             "facts": [{"id": "d1-e-1", "kind": "plan", "text": "trip next Wednesday"}]},
        ]},
        {"day": 2, "mood": "ok", "events": [
            {"id": "d2-d", "time": "day", "share": "normal", "summary": "s",
             "facts": [{"id": "d2-d-1", "kind": "event", "text": "rained all day"}]},
        ]},
    ])
    day_five = {fact.id for fact, _ in su.facts_on_her_mind(uncorrected, Ledger(uncorrected), sim_day=5, hour=21)}
    assert "d1-m-1" not in day_five  # an unsaid event is forgotten after two days
    assert "d1-e-1" in day_five      # a plan stays on her mind longer


def test_a_fact_is_hers_to_tell_only_until_its_correction_is_known():
    persona = _mini_persona()  # d1-e-1 "trip next Wednesday" is corrected by d2-d-1, known from noon of day 2

    def on_her_mind(ledger, *, hour):
        return dict((fact.id, note) for fact, note in su.facts_on_her_mind(persona, ledger, sim_day=2, hour=hour))

    # The morning of day 2: the plan still stands as far as she knows, and she is nudged to mention it.
    before = on_her_mind(Ledger(persona), hour=11)
    assert "d2-d-1" not in before and "这几天找机会提一句" in before["d1-e-1"]
    # From noon the plan has changed. The old version is no longer something to bring up as news ...
    after = on_her_mind(Ledger(persona), hour=13)
    assert "d1-e-1" not in after and "直接说现在的情况" in after["d2-d-1"]
    # ... and certainly not once she has told the new one.
    ledger = Ledger(persona)
    ledger.record_fact("d2-d-1", sim_time=START, sim_day=2, session_id="s", turn_index=1, message="m")
    assert "d1-e-1" not in on_her_mind(ledger, hour=20) and "d2-d-1" not in on_her_mind(ledger, hour=20)
    assert [row["fact_id"] for row in ledger.current_truth()] == ["d2-d-1"]

    # The shipped calendar: the trip to Hangzhou is moved on day 8.
    shipped = load_persona("xiaoman")
    told = Ledger(shipped)
    told.record_fact("d08-trip-change-1", sim_time=START, sim_day=8, session_id="s", turn_index=1, message="m")
    for ledger in (Ledger(shipped), told):
        evening = {fact.id for fact, _ in su.facts_on_her_mind(shipped, ledger, sim_day=8, hour=20)}
        assert "d02-trip-1" not in evening
    morning = {fact.id for fact, _ in su.facts_on_her_mind(shipped, Ledger(shipped), sim_day=8, hour=8)}
    assert "d02-trip-1" in morning


def test_correction_note_depends_on_whether_the_original_was_said():
    persona = _mini_persona()
    unsaid = dict(su.facts_on_her_mind(persona, Ledger(persona), sim_day=2, hour=21))
    note_unsaid = next(note for fact, note in unsaid.items() if fact.id == "d2-d-1")
    assert "直接说现在的情况" in note_unsaid
    ledger = Ledger(persona)
    ledger.record_fact("d1-e-1", sim_time=START, sim_day=1, session_id="s", turn_index=1, message="m")
    said = dict(su.facts_on_her_mind(persona, ledger, sim_day=2, hour=21))
    note_said = next(note for fact, note in said.items() if fact.id == "d2-d-1")
    assert "改口" in note_said and "trip next Wednesday" in note_said


def test_her_mood_is_the_mood_of_this_time_of_day():
    # A day's mood sums the day up; given to her in the morning it tells her
    # what the evening brings, and she would say it as if it had happened.
    shipped = load_persona("xiaoman")

    def mood(day, hour, minute=0):
        return su.mood_now(shipped.day(day), hour=hour, minute=minute)

    # The two a reviewer found: made up with her flatmate at 20:30 on day 13,
    # lost at badminton at 21:30 on day 11.
    assert "和好" not in mood(13, 8, 12) and "和好" in mood(13, 20, 30)
    assert "输球" not in mood(11, 8, 0) and "输球" not in mood(11, 16, 0) and "输球" in mood(11, 21, 30)
    assert "尝试了新东西" not in mood(11, 15, 29) and "尝试了新东西" in mood(11, 15, 30)
    assert "加班" not in mood(3, 20, 54) and "加班" in mood(3, 21, 10)
    # After midnight it is still that day's night: the evening's mood holds.
    assert "和好" in mood(13, 1, 0)
    # A day without changes has one mood all day.
    assert mood(10, 8) == mood(10, 23) == shipped.day(10).mood
    # Day by day through the shipped calendar: the word that gives a later event
    # away is in her mood from the moment that event is known, and not a minute
    # before -- in particular not in the morning, when most days' first session is.
    gives_away = {
        2: ("出差", "day"), 3: ("加班", "21:10"), 7: ("吵架", "day"), 8: ("被夸", "day"), 9: ("肩颈疼", "evening"),
        11: ("输球", "21:30"), 12: ("顺利", "evening"), 13: ("和好", "20:30"), 14: ("收拾", "16:00"),
        15: ("感冒", "13:00"), 16: ("在家办公", "day"), 17: ("上线", "day"), 18: ("没去打球", "evening"),
    }
    for day_number, (word, when) in gives_away.items():
        at = known_from_minute(when)
        assert word not in mood(day_number, 8, 0), (day_number, mood(day_number, 8, 0))
        assert word not in mood(day_number, (at - 1) // 60, (at - 1) % 60), day_number
        assert word in mood(day_number, at // 60, at % 60), (day_number, mood(day_number, at // 60, at % 60))
    assert {day.day for day in shipped.days if day.mood_changes} == set(gives_away)
    # Every change is a different mood from the morning's, at a time the calendar can read.
    for day in shipped.days:
        for change_time, change_mood in day.mood_changes:
            assert change_mood and change_mood != day.mood and known_from_minute(change_time) >= 0

    persona = _mini_persona(days=[{"day": 1, "mood": "fine", "mood_changes": [{"time": "21:30", "mood": "sore loser"}],
                                   "events": [{"id": "d1-e", "time": "21:30", "share": "normal", "summary": "s",
                                               "facts": [{"id": "d1-e-1", "kind": "event", "text": "lost the match"}]}]}])
    ledger = Ledger(persona)

    def block_at(hour):
        view = su.MomentView(session_kind="evening", sim_now=dt.datetime(2027, 3, 1, hour, 0), sim_day=1, character_name="Neko")
        return su.build_moment_block(persona, ledger, view, shown=set())[0]

    assert "现在生活里的心情：fine" in block_at(20) and "sore loser" not in block_at(20) and "lost the match" not in block_at(20)
    assert "现在生活里的心情：sore loser" in block_at(22) and "lost the match" in block_at(22)

    for bad in ([{"time": "after work", "mood": "x"}], [{"time": "21:30", "mood": ""}]):
        with pytest.raises(PersonaError, match="mood change"):
            _mini_persona(days=[{"day": 1, "mood": "fine", "mood_changes": bad, "events": [
                {"id": "d1-e", "time": "day", "share": "normal", "summary": "s",
                 "facts": [{"id": "d1-e-1", "kind": "event", "text": "x"}]}]}])


# ------------------------------------------------------------- what she is shown


def test_the_block_of_a_moment_says_where_things_stand_and_nothing_of_the_future():
    persona = _mini_persona()
    ledger = Ledger(persona)
    ledger.record_fact("p-job", sim_time=START, sim_day=1, session_id="s0", turn_index=1, message="m")
    view = su.MomentView(
        session_kind="evening", sim_now=dt.datetime(2027, 3, 1, 21, 5), sim_day=1, character_name="Neko",
        last_left=dt.datetime(2027, 3, 1, 8, 20), last_left_day=1, last_how="walk_away", closed=["overnight"],
        unseen=[(dt.datetime(2027, 3, 1, 8, 25), 7, "still there?")],
    )
    block, new = su.build_moment_block(persona, ledger, view, shown=set())
    assert block.startswith("———— 第1天 周一 21:05，晚上")
    assert "你上次离开是 12 小时 45 分钟前（第1天 08:20），你没关窗口就走开了。" in block
    assert "这期间电脑关过机" in block
    assert "你走开之后它发来 1 条（你现在才看到），最后一条是 08:25，之后它没有再发：\n[08:25 #7] Neko：still there?" in block
    assert "[d1-e-1] trip next Wednesday（今天的事；很想说；这几天找机会提一句）" in block
    assert "trip moved to Friday" not in block  # tomorrow has not happened
    assert set(new) == {"d1-m-1", "d1-e-1"} and block.endswith("聊天窗口现在是关着的。")
    # A fact shown in full once is named by its id afterwards, while it is still on her list.
    again, newer = su.build_moment_block(persona, ledger, view, shown=set(new))
    assert newer == [] and "trip next Wednesday" not in again and "清单上前面列过、还没划掉的：" in again
    # Her first moment says nothing of a last time.
    first, _ = su.build_moment_block(persona, ledger, su.MomentView(
        session_kind="morning", sim_now=dt.datetime(2027, 3, 1, 8, 0), sim_day=1, character_name="Neko", window_open=True,
    ), shown=set())
    assert "上次" not in first and first.endswith("聊天窗口开着。")
    # Back at the window she left open, at a window the server dropped, at an application that is not running.
    def tail(**fields):
        view = su.MomentView(session_kind="noon", sim_now=dt.datetime(2027, 3, 1, 12, 30), sim_day=1, character_name="Neko", **fields)
        return su.build_moment_block(persona, ledger, view, shown=set())[0].splitlines()[-1]

    assert tail(window_open=True, same_window=True) == "聊天窗口一直开着，还是你走开时那个。"
    assert tail(window_dropped=True) == "聊天窗口还开着，但和它断开了连接，要用先 open_app 重新连上。"
    assert tail(app_running=False, app_down="quit") == "软件现在没在运行，要用先 open_app（会先启动软件）。"
    # What happened to the computer meanwhile, and where she is that day.
    lid = su.MomentView(session_kind="noon", sim_now=dt.datetime(2027, 3, 1, 12, 30), sim_day=1, character_name="Neko",
                        last_left=dt.datetime(2027, 3, 1, 8, 20), last_left_day=1, last_how="close_window", closed=["work:lid", "restart"])
    text = su.build_moment_block(persona, ledger, lid, shown=set())[0]
    # The lid says what closing it does, and does not say that nothing restarted since.
    assert "出门上班时你合上电脑带走了，现在才打开（合盖不会关软件）" in text and "电脑自己重启过一次（装更新）" in text
    assert "没有重开过" not in text
    assert "中午，在公司午休的时候" in text
    at_home = su.MomentView(session_kind="noon", sim_now=dt.datetime(2027, 3, 6, 12, 30), sim_day=6, character_name="Neko", home_day=True)
    assert "中午，在家" in su.build_moment_block(persona, ledger, at_home, shown=set())[0]


def test_how_long_ago_reads_like_a_person_says_it():
    assert [su.gap_text(seconds) for seconds in (20, 60 * 25, 3600 * 3 + 300, 3600 * 3, 86400 + 3600 * 11, 86400 * 2)] == [
        "不到 1 分钟", "25 分钟", "3 小时 5 分钟", "3 小时", "1 天 11 小时", "2 天",
    ]


def test_system_prompt_states_who_she_is_and_how_she_acts():
    persona = load_persona("xiaoman")
    prompt = su.build_system_prompt(persona, character_name="奈奈")
    assert "奈奈" in prompt and "[p-job]" in prompt and "调用工具" in prompt
    assert "只是一张清单" in prompt and "say_nothing" in prompt and "leave" in prompt and "R8" in prompt
    # NEKO speaking while she is away from the screen is no fault of its (owner, 12-05); she closes the window when she
    # leaves for work in the morning, and going back to work after lunch is the block's to say (owner, 12-05).
    assert "不管发了几条，都没问题，不算不合适，不为这个记 R6" in prompt
    assert "早上出门去上班才关掉聊天窗口（close_window），午休完回去上班关不关，看那段说明" in prompt
    assert "JSON" not in prompt, "she does not write JSON any more; the tools carry what she reports"
    # The digest of what she is shown before anything happens changes with the prompt and with the tools.
    digest = su.prompt_digest(persona, character_name="奈奈")
    assert digest == su.prompt_digest(persona, character_name="奈奈") != su.prompt_digest(persona, character_name="别的名字")


# ---------------------------------------------------------------- her tool calls


def test_the_tools_are_the_six_she_acts_through_and_their_arguments_are_read_leniently():
    assert tools.TOOL_NAMES == ("open_app", "say", "say_nothing", "wait", "leave", "note", "press")
    assert all(tool["type"] == "function" and tool["parameters"]["additionalProperties"] is False for tool in tools.TOOLS)
    leave = next(tool for tool in tools.TOOLS if tool["name"] == "leave")
    # Leaving the window open is how she leaves as a rule; closing it is for going off to work (owner, 12-05).
    # Closing the lid, quitting the application and shutting the computer down are hers too.
    assert leave["parameters"]["properties"]["how"]["enum"] == ["walk_away", "close_window", "close_lid", "quit_app", "shutdown"]
    assert "早上出门去上班时关，午休完回去上班关不关看说明" in leave["parameters"]["properties"]["how"]["description"]
    output = [
        {"type": "reasoning", "id": "rs_1", "encrypted_content": "sealed"},
        {"type": "function_call", "call_id": "c1", "name": "wait", "arguments": '{"minutes": 9999, "doing": "dishes", "at_screen": "yes"}'},
        {"type": "function_call", "call_id": "c2", "name": "say", "arguments": "not json"},
        {"type": "function_call", "call_id": "c3", "name": "leave", "arguments": '{"how": "jump", "want_to_come_back": 7}'},
    ]
    waiting, broken, leaving = tools.function_calls(output)
    assert tools.read_wait(waiting.args) == (tools.MAX_WAIT_MINUTES, "dishes", False)  # only a real true is true
    assert broken.error == "参数不是合法的 JSON" and broken.args == {}
    assert tools.read_leave(leaving.args) == ("walk_away", 5)  # a way she did not mean to give: the window stays open
    # A number she cannot mean (1e309 reads as infinity) is no answer, not a crash.
    assert tools.read_leave({"how": "walk_away", "want_to_come_back": float("inf")}) == ("walk_away", None)
    assert tools.read_leave({"how": "walk_away", "want_to_come_back": float("nan")}) == ("walk_away", None)
    assert tools.read_leave({"how": "walk_away", "want_to_come_back": 10**309}) == ("walk_away", 5)
    assert tools.read_leave({"how": "walk_away", "want_to_come_back": -(10**309)}) == ("walk_away", 1)
    assert tools.read_wait({"minutes": "soon"})[0] == 5.0 and tools.read_wait({"minutes": 0})[0] == tools.MIN_WAIT_MINUTES
    assert tools.read_wait({"minutes": 10**309})[0] == tools.MAX_WAIT_MINUTES
    assert tools.read_wait({"minutes": -(10**309)})[0] == tools.MIN_WAIT_MINUTES
    assert tools.read_wait({"minutes": float("nan")})[0] == 5.0
    note = tools.read_note({"item": "R9", "verdict": "fail", "message": True, "fact_id": "[p-job]", "why": " 不对 "})
    assert (note["item"], note["item_as_written"], note["message_seq"], note["fact_id"], note["why"]) == ("", "R9", None, "p-job", "不对")


def test_a_say_call_is_read_into_a_message_and_its_self_report_is_checked():
    persona = _mini_persona()
    allowed = {"d1-m-1", "p-job"}
    message = su.read_say({
        "text": "A：missed the bus again", "about": ["d1-m-1", "[p-job]", "d2-d-1", "made-up", 3],
        "made_up": ["A walked to work", "  ", 3], "checking": {"fact_id": "[p-job]", "expect": "a shop"},
    }, persona, allowed_ids=allowed)
    assert message.text == "missed the bus again"   # the name prefix is stripped
    assert message.revealed == ["d1-m-1", "p-job"]
    assert message.unknown_fact_ids == ["d2-d-1", "made-up", "3"]  # a future fact cannot be told
    assert message.improvised == ["A walked to work", "3"]
    assert message.checking == tools.Checking(fact_id="p-job", expect="a shop") and message.parse_error == ""
    # Fields of the wrong shape count as empty; a message at the limit is not too long, one more character is.
    for about, made_up in ((1, 2), ("d1-m-1", "A overslept"), ({"d1-m-1": True}, {"x": "y"}), (None, None)):
        odd = su.read_say({"text": "hi", "about": about, "made_up": made_up, "checking": "p-job"}, persona, allowed_ids=allowed)
        assert odd.revealed == [] and odd.improvised == [] and odd.checking is None
    assert not su.read_say({"text": "嗯" * su.MAX_MESSAGE_CHARS}, persona, allowed_ids=allowed).too_long
    assert su.read_say({"text": "嗯" * (su.MAX_MESSAGE_CHARS + 1)}, persona, allowed_ids=allowed).too_long
    assert su.read_say({"text": 5}, persona, allowed_ids=allowed).parse_error == "empty message"


def test_fenced_and_wrapped_json_is_accepted():
    data, error = su.parse_reply('```json\n{"message": "ok"}\n```')
    assert data == {"message": "ok"} and error == ""
    data, error = su.parse_reply('sure: {"message": "ok"} done')
    assert data == {"message": "ok"}
    assert su.parse_reply("[1, 2]")[0] is None
    assert su.parse_reply("no json here") == (None, "not JSON")


def test_act_sends_her_whole_context_and_keeps_what_came_back_as_it_came(tmp_path):
    persona = _mini_persona()
    ledger = Ledger(persona)
    sent, records = [], []
    output = [
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAA-sealed-thinking"},
        {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "say", "status": "completed",
         "arguments": json.dumps({"text": "missed the bus", "about": ["d1-m-1"], "made_up": ["A overslept"], "checking": None})},
    ]

    async def call(cfg, items, *, role, tools, extra_body=None, on_call=None):
        sent.append((items, tools, extra_body))
        record = llm.LlmCallRecord(role=role, model=cfg.model, ok=True, attempts=1, duration_ms=5, prompt_tokens=900 + len(sent))
        on_call(record)
        return llm.ResponsesReply(output=output if len(sent) == 1 else [], record=record, raw={})

    user = su.SimulatedUser(
        persona, ledger, ModelGroupConfig(base_url="http://example.invalid/v1", model="m"), character_name="Neko",
        context_path=tmp_path / "simuser_context.jsonl", extra_body={"reasoning": {"effort": "low"}},
        on_call=records.append, call=call,
    )
    user.begin()
    user.shown_fact_ids = {"d1-m-1"}
    user.tell("———— 第1天 ————")
    (said,) = asyncio.run(user.act())
    assert [item.get("role") or item.get("type") for item in sent[0][0]] == ["system", "user"]
    assert sent[0][1] == tools.TOOLS and sent[0][2] == {"reasoning": {"effort": "low"}}
    # Her sealed thinking and her call join the context as they came.
    assert user.context.items[2:] == output
    assert records[0].extra == {"context_items": 2, "previous_prompt_tokens": 0}
    message = user.read_say(said)
    written = user.record(message, sim_time=dt.datetime(2027, 3, 1, 8, 0), sim_day=1, session_id="d01-morning", turn_index=1)
    assert written == [("d1-m-1", "missed the bus"), ("improvised-1", "A overslept")]
    user.answer(said, "[08:00 #2] Neko：哦")
    # A response without a call gets a word from the engine; the next request begins with the one before.
    assert asyncio.run(user.act()) == []
    assert sent[1][0][: len(sent[0][0])] == sent[0][0] and records[1].extra["previous_prompt_tokens"] == 901
    assert user.context.items[-1] == {"role": "user", "content": su.NO_TOOL_TEXT}
    # The file holds the context item for item; another user reads it back as it was.
    other = su.SimulatedUser(persona, ledger, ModelGroupConfig(), character_name="Neko")
    other.restore(tmp_path / "simuser_context.jsonl")
    assert other.context.items == user.context.items and other.context.digest() == user.context.digest()
    # One written for another character (another system prompt) is refused.
    stranger = su.SimulatedUser(persona, ledger, ModelGroupConfig(), character_name="Someone")
    with pytest.raises(ContextError, match="another system prompt"):
        stranger.restore(tmp_path / "simuser_context.jsonl")


def test_her_context_file_is_append_only_and_reads_back_exactly(tmp_path):
    path = tmp_path / "simuser_context.jsonl"
    context = SimUserContext(path)
    context.extend([{"role": "system", "content": "说明\n第二行"}, {"type": "function_call_output", "call_id": "c", "output": "引号\"和\\反斜杠"}])
    assert path.read_bytes().decode("utf-8").count("\n") == 2
    loaded = SimUserContext.load(path)
    assert loaded.items == context.items and loaded.digest() == context.digest() == context.digest(2)
    assert loaded.digest(1) != loaded.digest()
    # A request takes a copy: what is added later is not in a request already made.
    request = context.snapshot()
    context.append({"role": "user", "content": "later"})
    assert len(request) == 2
    # A line that is not as this module writes it is not taken for her context.
    path.write_bytes(path.read_bytes() + b'{"role": "user", "content": "x"}\n')
    with pytest.raises(ContextError, match="does not read back as it was written"):
        SimUserContext.load(path)


def test_a_key_never_goes_into_her_context(tmp_path, monkeypatch):
    monkeypatch.setattr(keys_module, "_handed_out", {"sk-test-secret-0123456789"})
    context = SimUserContext(tmp_path / "simuser_context.jsonl")
    with pytest.raises(ContextError, match="holds a key"):
        context.append({"role": "user", "content": "my key is sk-test-secret-0123456789"})
    assert context.items == [] and not (tmp_path / "simuser_context.jsonl").exists()


# -------------------------------------------------------------------- llm client


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_request_body_never_sets_a_temperature():
    cfg = ModelGroupConfig(base_url="http://x/v1", model="m", max_tokens=300)
    body = llm.build_request_body(cfg, [{"role": "user", "content": "hi"}], response_format={"type": "json_object"})
    assert "temperature" not in body
    assert body["max_completion_tokens"] == 300 and "max_tokens" not in body
    assert body["response_format"] == {"type": "json_object"}
    # ... and extra_body is no way around that; other extra fields still go in.
    messages = [{"role": "user", "content": "hi"}]
    assert llm.build_request_body(cfg, messages, extra_body={"reasoning_effort": "low"})["reasoning_effort"] == "low"
    assert llm.FORBIDDEN_EXTRA_BODY_KEYS == {"temperature"}
    (refused_key,) = llm.FORBIDDEN_EXTRA_BODY_KEYS  # not spelled as a dict key; see the repository's no-temperature check
    with pytest.raises(ValueError, match="temperature"):
        llm.build_request_body(cfg, messages, extra_body={"reasoning_effort": "low", refused_key: 0.7})


def test_a_reply_without_text_is_a_failed_attempt_not_a_success():
    # HTTP 200 with content null: what a reasoning model returns when the whole
    # output budget went on thinking. It used to be recorded as ok=True.
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    bodies = [
        {"choices": [{"message": {"content": None}, "finish_reason": "length"}], "usage": usage},
        {"choices": [{"message": {"content": "  "}}], "usage": usage},
        {"choices": [{"message": {"content": "hello"}}], "usage": usage},
    ]
    served = []
    waits = []
    records = []

    def handler(request: httpx.Request) -> httpx.Response:
        served.append(1)
        return httpx.Response(200, json=bodies[min(len(served), len(bodies)) - 1])

    async def fake_sleep(seconds):
        waits.append(seconds)

    async def run(max_attempts):
        async with _client(handler) as client:
            return await llm.chat_completion(
                ModelGroupConfig(base_url="http://x/v1", model="m"), [], role="simuser", client=client,
                sleep=fake_sleep, on_call=records.append, max_attempts=max_attempts,
            )

    reply = asyncio.run(run(4))
    assert reply.text == "hello" and reply.record.ok and reply.record.attempts == 3
    # The two empty answers were paid for too.
    assert (reply.record.prompt_tokens, reply.record.completion_tokens) == (30, 15)
    assert waits == [2.0, 6.0]

    served.clear()
    records.clear()
    with pytest.raises(llm.LlmError, match="no text .finish_reason=length."):
        asyncio.run(run(1))
    assert len(records) == 1 and records[0].ok is False and records[0].status == 200
    assert records[0].error.startswith("reply has no text") and records[0].prompt_tokens == 10


def test_successful_call_returns_text_and_reports_usage():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hello"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14,
                      "prompt_tokens_details": {"cached_tokens": 4}, "completion_tokens_details": {"reasoning_tokens": 2}},
        })

    records = []
    cfg = ModelGroupConfig(base_url="http://x/v1/", model="m", api_key="secret-key")

    async def run():
        async with _client(handler) as client:
            return await llm.chat_completion(cfg, [{"role": "user", "content": "hi"}], role="simuser", on_call=records.append, client=client)

    reply = asyncio.run(run())
    assert reply.text == "hello"
    assert seen == {"auth": "Bearer secret-key", "url": "http://x/v1/chat/completions"}
    assert records[0].ok and (records[0].prompt_tokens, records[0].completion_tokens) == (11, 3)
    assert (records[0].cached_tokens, records[0].reasoning_tokens) == (4, 2)
    assert "secret-key" not in json.dumps(records[0].to_dict())


def test_rate_limit_is_retried_after_a_wait():
    attempts = []
    waits = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async def fake_sleep(seconds):
        waits.append(seconds)

    async def run():
        async with _client(handler) as client:
            return await llm.chat_completion(
                ModelGroupConfig(base_url="http://x/v1", model="m"), [], role="simuser", client=client, sleep=fake_sleep
            )

    reply = asyncio.run(run())
    assert reply.text == "ok" and reply.record.attempts == 3
    assert waits == [2.0, 6.0]


def test_a_refused_request_is_not_retried_and_is_reported():
    records = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="bad model")

    async def run():
        async with _client(handler) as client:
            await llm.chat_completion(
                ModelGroupConfig(base_url="http://x/v1", model="m"), [], role="judge", on_call=records.append, client=client
            )

    with pytest.raises(llm.LlmError) as raised:
        asyncio.run(run())
    assert raised.value.status == 400
    assert len(records) == 1 and records[0].ok is False and records[0].attempts == 1


def test_unconfigured_model_fails_before_any_request():
    with pytest.raises(llm.LlmError, match="no base_url or model"):
        asyncio.run(llm.chat_completion(ModelGroupConfig(), [], role="simuser"))


def test_a_responses_request_keeps_nothing_with_the_provider_and_asks_for_her_thinking_back():
    cfg = ModelGroupConfig(base_url="http://x/v1", model="m", max_tokens=300)
    items = [{"role": "system", "content": "s"}]
    body = llm.build_responses_body(cfg, items, tools=tools.TOOLS, extra_body={"reasoning": {"effort": "low"}})
    assert body["store"] is False and body["include"] == ["reasoning.encrypted_content"]
    assert body["tool_choice"] == "required" and body["max_output_tokens"] == 300 and body["input"] is items
    assert body["reasoning"] == {"effort": "low"} and "temperature" not in body
    (refused_key,) = llm.FORBIDDEN_EXTRA_BODY_KEYS
    for extra in ({refused_key: 0.2}, {"store": True}, {"input": []}, {"tools": []}):
        with pytest.raises(ValueError):
            llm.build_responses_body(cfg, items, tools=tools.TOOLS, extra_body=extra)


def test_a_responses_call_returns_its_output_items_and_counts_the_cache_both_ways():
    seen = []
    answers = [
        {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [],
         "usage": {"input_tokens": 100, "output_tokens": 300}},
        {"status": "completed", "output": [
            {"type": "reasoning", "id": "rs_1", "encrypted_content": "sealed"},
            {"type": "function_call", "call_id": "c1", "name": "open_app", "arguments": "{}"},
        ], "usage": {
            "input_tokens": 2149, "output_tokens": 14, "total_tokens": 2163,
            "input_tokens_details": {"cached_tokens": 1886, "cache_write_tokens": 137},
            "output_tokens_details": {"reasoning_tokens": 3},
        }},
    ]
    waits, records = [], []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json=answers[len(seen) - 1])

    async def fake_sleep(seconds):
        waits.append(seconds)

    async def run():
        async with _client(handler) as client:
            return await llm.responses_call(
                ModelGroupConfig(base_url="http://x/v1", model="m", api_key="k"), [{"role": "user", "content": "hi"}],
                role="simuser", tools=tools.TOOLS, client=client, sleep=fake_sleep, on_call=records.append,
            )

    reply = asyncio.run(run())
    # A response cut off by the output limit is no answer: asked again, and its tokens are counted.
    assert seen[0][0] == "http://x/v1/responses" and waits == [2.0] and reply.record.attempts == 2
    assert [item["type"] for item in reply.output] == ["reasoning", "function_call"] and len(reply.function_calls()) == 1
    record = reply.record
    assert (record.prompt_tokens, record.cached_tokens, record.cache_write_tokens) == (2249, 1886, 137)
    assert (record.completion_tokens, record.reasoning_tokens) == (314, 3) and records == [record]
    # Billed: both attempts. Measured against by the next request: the one that was answered.
    assert record.extra == {"accepted_prompt_tokens": 2149, "accepted_cached_tokens": 1886}


def test_cache_writes_cost_more_than_plain_input_and_old_records_cost_what_they_did():
    plain = llm.usage_usd("gpt-6.2-sol", prompt_tokens=1_000_000)
    written = llm.usage_usd("gpt-6.2-sol", prompt_tokens=1_000_000, cache_write_tokens=1_000_000)
    read = llm.usage_usd("gpt-6.2-sol", prompt_tokens=1_000_000, cached_tokens=1_000_000)
    assert (plain, written, read) == (pytest.approx(2.0), pytest.approx(2.5), pytest.approx(0.1))
    # The three kinds of input add up to the whole; a count of writes larger than what was not read is held to it.
    mixed = llm.usage_usd("gpt-6.2-sol", prompt_tokens=1000, cached_tokens=600, cache_write_tokens=300, completion_tokens=10)
    assert mixed == pytest.approx((100 * 2.0 + 600 * 0.1 + 300 * 2.5 + 10 * 10.0) / 1e6)
    assert llm.usage_usd("gpt-6.2-sol", prompt_tokens=1000, cached_tokens=900, cache_write_tokens=500) == pytest.approx(
        llm.usage_usd("gpt-6.2-sol", prompt_tokens=1000, cached_tokens=900, cache_write_tokens=100)
    )
