"""The nekobox simulated user: persona data, truth ledger, turn prompts, model client."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import httpx
import pytest

from tests.nekobox import llm
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.simuser import simulated_user as su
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

    def prompt_at(hour):
        context = su.TurnContext(session_id="s", session_kind="evening", sim_now=dt.datetime(2027, 3, 1, hour, 0), sim_day=1,
                                 turn_index=1, planned_turns=3, character_name="Neko")
        return su.build_turn_prompt(persona, ledger, context, [])[0]

    assert "现在的心情：fine" in prompt_at(20) and "sore loser" not in prompt_at(20) and "lost the match" not in prompt_at(20)
    assert "现在的心情：sore loser" in prompt_at(22) and "lost the match" in prompt_at(22)

    for bad in ([{"time": "after work", "mood": "x"}], [{"time": "21:30", "mood": ""}]):
        with pytest.raises(PersonaError, match="mood change"):
            _mini_persona(days=[{"day": 1, "mood": "fine", "mood_changes": bad, "events": [
                {"id": "d1-e", "time": "day", "share": "normal", "summary": "s",
                 "facts": [{"id": "d1-e-1", "kind": "event", "text": "x"}]}]}])


def test_turn_prompt_carries_time_notes_and_dialogue_but_no_future():
    persona = _mini_persona()
    ledger = Ledger(persona)
    ledger.record_fact("p-job", sim_time=START, sim_day=1, session_id="s0", turn_index=1, message="m")
    context = su.TurnContext(
        session_id="d01-evening", session_kind="evening", sim_now=dt.datetime(2027, 3, 1, 21, 5), sim_day=1,
        turn_index=2, planned_turns=6, character_name="Neko", trigger="chat",
    )
    dialogue = [
        {"role": "user", "text": "hi", "session_id": "d01-evening", "sim_label": "day 1 evening"},
        {"role": "assistant", "text": "hello", "session_id": "d01-evening", "sim_label": "day 1 evening"},
    ]
    prompt, offered = su.build_turn_prompt(persona, ledger, context, dialogue)
    assert offered == {"d1-m-1", "d1-e-1"}
    assert "2027-03-01 21:05 周一" in prompt
    assert "[d1-e-1] trip next Wednesday" in prompt
    assert "works in a shop" in prompt          # her notes of what she already said
    assert "Neko：hello" in prompt and "你：hi" in prompt
    assert "trip moved to Friday" not in prompt  # tomorrow has not happened


def test_system_prompt_states_the_role_and_output_contract():
    prompt = su.build_system_prompt(load_persona("xiaoman"), character_name="奈奈")
    assert "奈奈" in prompt and "JSON" in prompt
    assert '"revealed"' in prompt and '"improvised"' in prompt and '"end_session"' in prompt
    assert "[p-job]" in prompt


# -------------------------------------------------------------- reply handling


def test_reply_is_parsed_and_the_self_report_is_checked():
    persona = _mini_persona()
    ledger = Ledger(persona)
    raw = json.dumps({
        "message": "A：missed the bus again",
        "revealed": ["d1-m-1", "[p-job]", "d2-d-1", "made-up"],
        "improvised": ["A walked to work", "  ", 3],
        "end_session": True,
    })
    message = su.interpret_reply(raw, persona, ledger, offered_ids={"d1-m-1"})
    assert message.text == "missed the bus again"   # the name prefix is stripped
    assert message.revealed == ["d1-m-1", "p-job"]  # offered now, or a stable fact
    assert message.unknown_fact_ids == ["d2-d-1", "made-up"]  # a future fact cannot be revealed
    assert message.improvised == ["A walked to work"]
    assert message.end_session is True and message.parse_error == ""


def test_fenced_and_wrapped_json_is_accepted():
    data, error = su.parse_reply('```json\n{"message": "ok"}\n```')
    assert data == {"message": "ok"} and error == ""
    data, error = su.parse_reply('sure: {"message": "ok"} done')
    assert data == {"message": "ok"}
    assert su.parse_reply("[1, 2]")[0] is None
    assert su.parse_reply("no json here") == (None, "not JSON")


def test_unparseable_output_still_yields_a_message_without_a_self_report():
    persona = _mini_persona()
    message = su.interpret_reply("just text, no json", persona, Ledger(persona), offered_ids=set())
    assert message.text == "just text, no json"
    assert message.revealed == [] and message.parse_error == "not JSON"


def test_next_message_calls_the_model_and_record_writes_the_ledger(monkeypatch):
    persona = _mini_persona()
    ledger = Ledger(persona)
    calls = []

    async def fake_chat_completion(cfg, messages, **kwargs):
        calls.append((cfg, messages, kwargs))
        record = llm.LlmCallRecord(role="simuser", model=cfg.model, ok=True, attempts=1, duration_ms=5, prompt_tokens=100, completion_tokens=9)
        text = json.dumps({"message": "missed the bus", "revealed": ["d1-m-1"], "improvised": ["A overslept"], "end_session": False})
        return llm.LlmReply(text=text, record=record, raw={})

    monkeypatch.setattr(su, "chat_completion", fake_chat_completion)
    model = ModelGroupConfig(base_url="http://example.invalid/v1", model="m", api_key="k")
    user = su.SimulatedUser(persona, ledger, model)
    context = su.TurnContext(
        session_id="d01-morning", session_kind="morning", sim_now=dt.datetime(2027, 3, 1, 8, 0), sim_day=1,
        turn_index=1, planned_turns=4, character_name="Neko", trigger="open",
    )
    message = asyncio.run(user.next_message(context, []))
    assert message.text == "missed the bus" and message.record.prompt_tokens == 100
    _cfg, messages, kwargs = calls[0]
    assert [item["role"] for item in messages] == ["system", "user"]
    assert kwargs["response_format"] == {"type": "json_object"} and kwargs["role"] == "simuser"
    assert user.record(message, context) == 2
    assert {entry.fact_id for entry in ledger.entries} == {"d1-m-1", "improvised-1"}
    assert ledger.entries[0].sim_time == "2027-03-01T08:00:00" and ledger.entries[0].message == "missed the bus"


def test_a_self_report_of_the_wrong_shape_counts_as_no_self_report():
    # The model was asked for lists. A number, a string or an object in their
    # place must not stop the run -- and must not be walked character by character.
    persona = _mini_persona()
    for revealed, improvised in ((1, 2), ("d1-m-1", "A overslept"), ({"d1-m-1": True}, {"x": "y"}), (None, None)):
        raw = json.dumps({"message": "hi", "revealed": revealed, "improvised": improvised})
        message = su.interpret_reply(raw, persona, Ledger(persona), offered_ids={"d1-m-1"})
        assert message.text == "hi" and message.parse_error == ""
        assert message.revealed == [] and message.improvised == [] and message.unknown_fact_ids == []


def _scripted_user(monkeypatch, replies):
    """A SimulatedUser whose model answers with ``replies`` in turn; returns (user, calls, context)."""
    persona = _mini_persona()
    calls = []

    async def fake_chat_completion(cfg, messages, **kwargs):
        calls.append(messages)
        record = llm.LlmCallRecord(role="simuser", model=cfg.model, ok=True, attempts=1, duration_ms=5)
        return llm.LlmReply(text=replies[len(calls) - 1], record=record, raw={})

    monkeypatch.setattr(su, "chat_completion", fake_chat_completion)
    user = su.SimulatedUser(persona, Ledger(persona), ModelGroupConfig(base_url="http://example.invalid/v1", model="m"))
    context = su.TurnContext(
        session_id="d01-morning", session_kind="morning", sim_now=dt.datetime(2027, 3, 1, 8, 0), sim_day=1,
        turn_index=1, planned_turns=4, character_name="Neko", trigger="open",
    )
    return user, calls, context


def test_an_overlong_message_is_asked_for_again_not_cut(monkeypatch):
    # The fact is disclosed past the 200th character. Cut there, NEKO would
    # never get it while the ledger says she was told.
    long_text = "嗯" * su.MAX_MESSAGE_CHARS + "，对了今天没赶上公交"
    overlong = json.dumps({"message": long_text, "revealed": ["d1-m-1"]}, ensure_ascii=False)
    short = json.dumps({"message": "今天没赶上公交", "revealed": ["d1-m-1"]}, ensure_ascii=False)
    user, calls, context = _scripted_user(monkeypatch, [overlong, short])
    message = asyncio.run(user.next_message(context, []))
    assert message.text == "今天没赶上公交" and message.revealed == ["d1-m-1"]
    assert len(calls) == 2
    # The second request shows the model its overlong answer and says what was wrong.
    assert [item["role"] for item in calls[1]] == ["system", "user", "assistant", "user"]
    assert calls[1][2]["content"] == overlong and str(su.MAX_MESSAGE_CHARS) in calls[1][3]["content"]
    assert user.record(message, context) == 1 and user.ledger.entries[0].message == "今天没赶上公交"


def test_two_overlong_messages_in_a_row_fail_the_turn_and_write_nothing(monkeypatch):
    overlong = json.dumps({"message": "嗯" * (su.MAX_MESSAGE_CHARS + 1), "revealed": ["d1-m-1"]}, ensure_ascii=False)
    user, calls, context = _scripted_user(monkeypatch, [overlong, overlong])
    with pytest.raises(llm.LlmError, match="twice"):
        asyncio.run(user.next_message(context, []))
    assert len(calls) == 2 and user.ledger.entries == []


def test_a_message_at_the_limit_goes_out_whole_in_one_call(monkeypatch):
    exact = json.dumps({"message": "嗯" * su.MAX_MESSAGE_CHARS}, ensure_ascii=False)
    user, calls, context = _scripted_user(monkeypatch, [exact])
    assert len(asyncio.run(user.next_message(context, [])).text) == su.MAX_MESSAGE_CHARS
    assert len(calls) == 1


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
