"""Contracts for the WebSocket registry, scanner and checked-in TS types."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from textwrap import dedent, indent

import pytest

from config.ws_events import WsEventType
from scripts.check_ws_events import ROOT, SCHEMA, TYPES, check, read_registry, render_types, validate_event
from scripts.ws_event_scan import may_send, scan_source


REGISTRY = read_registry(ROOT / SCHEMA)
SOURCE = Path("services/example.py")


def _events(source: str, *, path: Path = SOURCE):
    return scan_source(path, dedent(source))


def test_every_declared_event_round_trips_without_enum_or_payload_coercion():
    for event in WsEventType:
        fields = dict.fromkeys(event.required_fields)
        assert REGISTRY["WsEventType"][event.value] == event.required_fields
        body = event.frame(**fields, extra={"type": "not_a_wire_event"})
        assert type(body["type"]) is str
        assert json.loads(json.dumps(body)) == {
            "type": event.value, **fields, "extra": {"type": "not_a_wire_event"},
        }
    with pytest.raises(ValueError, match="speech_id"):
        WsEventType.AUDIO_CHUNK.frame()
    with pytest.raises(ValueError, match="owns its type"):
        WsEventType.PONG.frame(type="other")


def test_checked_in_types_are_current_and_all_application_protocols_have_producers():
    assert (ROOT / TYPES).read_text(encoding="utf-8") == render_types(REGISTRY)
    assert check(ROOT) == []


@pytest.mark.parametrize("source", [
    'ws.send_json({"type": "new_wire_value"})',
    'await socket.send_text(json.dumps({"type": "new_wire_value"}))',
    'await socket.send_text(\'{"type":"new_wire_value"}\')',
    'await websocket.send({"type": "websocket.send", "text": json.dumps({"type": "new_wire_value"})})',
    'await getattr(ws, "send_json")(data=dict(type="new_wire_value"))',
    'ws.send_frame({**{"type": "new_wire_value"}})',
    'await self._send_to_socket_if_new(sock, {"type": "new_wire_value"}, [])',
    'await self.host.send_frame(WsEventType.NEW_WIRE_VALUE.frame())',
    'await self._get_dialogue_output().send_turn_end(data, desktop_payload={"type": "new_wire_value"})',
    'payload = {"type": "new_wire_value"}; await ws.send_json(payload.copy())',
    'first = {}; second = first; second["type"] = "new_wire_value"; await ws.send_json(first)',
    'payload = {}; payload.update(type="new_wire_value"); await ws.send_json(payload)',
    'payload = {}; payload |= {"type": "new_wire_value"}; await ws.send_json(payload)',
    'self.latest = dict(type="new_wire_value"); self._post_display(dict(self.latest))',
    'tag = "type"; name = "new_wire_value"; ws.send_json({tag: name})',
    'build = WsEventType.NEW_WIRE_VALUE.frame; ws.send_json(build())',
    'build = lambda tag: {"type": tag}; ws.send_json(build("new_wire_value"))',
    """
    from json import dumps as encode
    tag = "new_wire_value"
    frame: dict = {"type": tag}
    msg = frame
    text = encode(msg)
    alias = websocket.send_text
    write = alias
    await write(text)
    """,
    """
    async def emit(frame):
        data = json.dumps(frame)
        await ws.send_text(data)

    def make(tag):
        return {"type": tag}

    await emit(make("new_wire_value"))
    """,
    """
    async def publish():
        async def deliver():
            await ws.send_json(payload)
        payload = {"type": "new_wire_value"}
        await deliver()
    """,
    """
    async def send(ws, payload):
        await ws.send_json(payload)
    frame = {}
    frame["type"] = "new_wire_value"
    await send(ws, frame)
    frame["type"] = "not_sent"
    """,
])
def test_unregistered_event_is_flagged_at_the_wire_boundary(source):
    events = _events(source)
    assert {event.name for event in events} == {"new_wire_value"}
    for event in events:
        assert "WS_UNKNOWN_TYPE WsEventType.new_wire_value" in validate_event(REGISTRY, SOURCE, event)


@pytest.mark.parametrize(("name", "source"), [
    ("session_started", """
        await host._fail_closed_voice_route(
            "text_session_active",
            operation_generation=generation,
            voice_owner_notice=(
                {"type": "session_started", "input_mode": "text"}
                if input_mode == "text" else None
            ),
        )
    """),
    ("visit_state_change", """
        def bind_replay_frames(self):
            frames: list[dict] = []
            metadata = []
            metadata.append({"type": "not_a_wire_frame"})
            if self.ready:
                frame = {"type": "visit_state_change", "visit_id": self.id,
                         "action": "invite_ready", "metadata": metadata}
                frames.append(frame)
            return frames

        def replay_for_bind(self):
            for frame in self.bind_replay_frames():
                self._post_display(frame)
    """),
])
def test_voice_owner_notice_and_visit_replay_detect_wire_name_drift(name, source):
    assert may_send(source.encode())
    assert {event.name for event in _events(source)} == {name}
    changed = source.replace(f'"{name}"', '"new_wire_value"')
    (event,) = _events(changed)
    assert "WS_UNKNOWN_TYPE WsEventType.new_wire_value" in validate_event(REGISTRY, SOURCE, event)


@pytest.mark.parametrize("source", [
    'for frame in [{"type": "new_wire_value"}]: await ws.send_json(frame)',
    """
    frames = []
    match mode:
        case _ if frames.append(1): pass
        case _:
            for row in frames: ws.send_json({"type": "new_wire_value"})
    """,
    """
    frames = []
    try:
        frames.append(1)
        raise ValueError
    except ValueError:
        for row in frames: ws.send_json({"type": "new_wire_value"})
    """,
    'frames = [{"type": "new_wire_value"}]; [ws.send_json(row) for row in frames]',
    """
    frames = []
    def emit():
        [ws.send_json({"type": "new_wire_value"}) for _ in frames]
    frames.append(0)
    emit()
    """,
    """
    frames = []
    for _ in (0, 1):
        [ws.send_json({"type": "new_wire_value"}) for unused in frames]
        frames.append(0)
    """,
    'frames = (dict(type="new_wire_value"),); await ws.send_text(json.dumps(frames[0]))',
    'frames = [{"type": "new_wire_value"}]; index = -1; await ws.send_json(frames[index])',
    """
    frames = []
    alias = frames
    alias.append({"type": "new_wire_value"})
    for frame in frames:
        await ws.send_json(frame.copy())
    """,
    """
    def emit(payload):
        ws.send_json(payload)
    batch = [{"type": "new_wire_value"}]
    for item in batch:
        emit(item)
    """,
    """
    def make():
        frames = [{"type": "new_wire_value"}]
        try:
            return frames[0]
        finally:
            frames.clear()
    ws.send_json(make())
    """,
    """
    frames = [1]
    try:
        operation()
        frames.clear()
    finally:
        for row in frames: ws.send_json({"type": "new_wire_value"})
    """,
])
def test_batch_discriminator_reaches_the_existing_wire_guard(source):
    assert may_send(source.encode())
    (event,) = _events(source)
    assert "WS_UNKNOWN_TYPE WsEventType.new_wire_value" in validate_event(REGISTRY, SOURCE, event)


@pytest.mark.parametrize("send", [
    "for frame in batch: await ws.send_json(frame)",
    "await ws.send_text(json.dumps(batch[1]))",
])
def test_batch_members_have_independent_required_keys(send):
    events = _events(
        'batch = [{"type": "audio_chunk", "speech_id": "ok"},\n'
        '         {"type": "audio_chunk"}]\n' + send
    )
    issues = [error for event in events if (error := validate_event(REGISTRY, SOURCE, event))]
    assert issues == ["services/example.py:2 WS_FIELDS audio_chunk missing speech_id"]


def test_batch_selection_does_not_promote_unsent_or_nested_records():
    events = _events("""
        batch = [{"type": "not_selected"}, {"type": "chat_blocks", "blocks": [{"type": "text"}]}]
        await ws.send_json(batch[1])
        await ws.send_json([{"type": "not_an_envelope"}])
        elsewhere = []
        elsewhere.append({"type": "not_sent"})
        payload = {"type": "shadowed"}
        for payload in [{"type": "audio_done"}]:
            payload["speech_id"] = current_id
            await ws.send_json(payload)
        for payload in opaque_stream:
            await ws.send_json(payload)
        batch.append({"type": "after_send"})
    """)
    assert {e.name for e in events} == {"chat_blocks", "audio_done"}
    assert all(validate_event(REGISTRY, SOURCE, e) is None for e in events)


@pytest.mark.parametrize("patch", [
    'frames[0]["speech_id"] = current_id',
    'frames[0].update(speech_id=current_id)',
    'element = frames[0]; element["speech_id"] = current_id',
])
def test_batch_updates_to_a_selected_mapping_count_before_delivery(patch):
    source = 'frames = [{"type": "audio_chunk"}]\n' + patch + '\nws.send_json(frames[0])'
    (event,) = _events(source)
    assert validate_event(REGISTRY, SOURCE, event) is None
    (missing,) = _events(source.replace("speech_id", "wrong_key"))
    assert "WS_FIELDS audio_chunk missing speech_id" in validate_event(REGISTRY, SOURCE, missing)


@pytest.mark.parametrize("fill", [
    "rows.insert(0, row)",
    "rows += [row]",
    "populate(rows)",
    "populate_named(target=rows)",
])
def test_list_may_be_filled_before_a_loop_with_an_independent_frame(fill):
    events = _events(f"""
        def populate(items):
            items.append(row)
        rows = []
        {fill}
        for r in rows:
            ws.send_json({{"type": "bad_in_body"}})
    """)
    (event,) = events
    assert "WS_UNKNOWN_TYPE WsEventType.bad_in_body" in validate_event(REGISTRY, SOURCE, event)


def test_reading_or_serializing_a_list_preserves_fixed_slots_and_empty_loops():
    events = _events("""
        def emit(rows):
            for frame in rows:
                ws.send_json(frame)
        empty = []
        emit(empty)
        for unused in empty:
            ws.send_json({"type": "unreachable"})
        frames = [{"type": "audio_chunk"}]
        encoded = json.dumps(frames)
        reorder(copy.copy(frames))
        ws.send_json(frames)
        ws.send_json(frames[0])
    """)
    (event,) = events
    assert "WS_FIELDS audio_chunk missing speech_id" in validate_event(REGISTRY, SOURCE, event)


def test_uncertain_positions_keep_later_writes_and_bound_large_repetitions():
    events = _events("""
        frames = [{"type": "pong"}, {"type": "pong"}]
        reorder(frames)
        frames[0] = {"type": "after_reorder"}
        for row in frames:
            ws.send_json(row)
        batch = []
        batch.insert(i, {"type": "only_item"})
        batch.sort(key=rank)
        ws.send_json(batch[0])
        repeated = [{"type": "repeated"}]
        repeated *= 999999999999999999999
        for row in repeated:
            ws.send_json(row)
    """)
    assert {event.name for event in events} == {"pong", "after_reorder", "only_item", "repeated"}


def test_insert_and_in_place_extension_update_the_selected_slot():
    events = _events("""
        frames = [{"type": "audio_chunk"}]
        alias = frames
        alias.insert(0, {"type": "pong"})
        ws.send_json(frames[0])
        frames += [{"type": "new_wire_value"}]
        ws.send_json(frames[-1])
        frames *= 0
        for unused in frames:
            ws.send_json({"type": "never_sent"})
    """)
    assert {e.name for e in events} == {"pong", "new_wire_value"}


@pytest.mark.parametrize("edit", [
    "frames.remove(frames[0])",
    "frames.sort(key=rank)",
    "reorder(frames)",
    "transport.reorder(batch=frames)",
    "frames *= repeat_count",
])
def test_opaque_list_changes_do_not_presume_a_fixed_index(edit):
    events = _events(f"""
        frames = [{{"type": "audio_chunk"}}, {{"type": "pong"}}]
        {edit}
        ws.send_json(frames[0])
        frames.clear()
        frames.append({{"type": "restored"}})
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"restored"}


def test_unknown_order_retains_loop_members_and_readers_keep_known_slots():
    events = _events("""
        frames = [{"type": "unknown_before_sort"}, {"type": "pong"}]
        count = len(frames)
        view = sorted(frames, key=rank)
        ws.send_json(frames[1])
        frames.sort(key=rank)
        for frame in frames:
            ws.send_json(frame)
        check = [{"type": "audio_chunk"}]
        inspect = tuple(check)
        ws.send_json(check[0])
    """)
    assert {event.name for event in events} == {"unknown_before_sort", "pong", "audio_chunk"}


@pytest.mark.parametrize("patch", [
    "frames[i]['speech_id'] = value",
    "frames[i].update(speech_id=value)",
])
def test_dynamic_mapping_patch_can_supply_a_field_without_hiding_the_type(patch):
    source = 'frames = [{"type": "audio_chunk"}]\n' + patch + '\nws.send_json(frames[0])'
    (event,) = _events(source)
    assert event.name == "audio_chunk"
    assert validate_event(REGISTRY, SOURCE, event) is None
    (missing,) = _events(source.replace("speech_id", "other_key"))
    assert "WS_FIELDS audio_chunk missing speech_id" in validate_event(REGISTRY, SOURCE, missing)


def test_list_assignment_reads_the_previous_member_on_its_right_hand_side():
    events = _events("""
        frames = [{"type": "new_wire_value"}]
        frames[0] = dict(frames[0], extra=1)
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"new_wire_value"}


def test_batch_factory_defined_later_uses_the_return_as_the_cutoff():
    events = _events("""
        def publish():
            for frame in build():
                ws.send_json(frame)

        def build():
            rows = [{"type": "stale"}]
            rows[0] = {"type": "pong"}
            rows.append({"type": "new_wire_value"})
            return rows

        publish()
    """)
    assert {event.name for event in events} == {"pong", "new_wire_value"}


def test_break_paths_keep_other_bindings_and_do_not_run_the_same_loop_else():
    events = _events("""
        frame = {"type": "pong"}
        for item in records:
            if stop:
                frame = {"type": "new_wire_value"}
                break
            frame = {"type": "overwritten"}
        else:
            frame = {"type": "audio_chunk"}
        ws.send_json(frame)
    """)
    assert {event.name for event in events} == {"new_wire_value", "audio_chunk"}
    assert sorted(e.name for e in events if validate_event(REGISTRY, SOURCE, e)) == ["audio_chunk", "new_wire_value"]


def test_conditional_break_preserves_the_pre_loop_binding_when_no_row_arrives():
    events = _events("""
        frame = {"type": "pong"}
        for item in records:
            if stop:
                frame = {"type": "new_wire_value"}
                break
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"pong", "new_wire_value"}


@pytest.mark.parametrize("reader", ["len", "json.dumps", "len if check else tuple"])
def test_known_reader_aliases_do_not_invalidate_list_slots(reader):
    events = _events(f"""
        frames = [{{"type": "new_wire_value"}}]
        read = {reader}
        inspect = read
        inspect(frames)
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"new_wire_value"}


@pytest.mark.parametrize(("params", "argument"), [("*rows", "frames"), ("**rows", "out=frames")])
def test_unused_variadic_arguments_preserve_fixed_slots(params, argument):
    events = _events(f"""
        def noop({params}): pass
        frames = [{{"type": "new_wire_value"}}]
        noop({argument})
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_reader_alias_with_an_opaque_alternative_cannot_guarantee_a_slot():
    events = _events("""
        frames = [{"type": "unused"}, {"type": "pong"}]
        inspect = len if check else reorder
        inspect(frames)
        ws.send_json(frames[0])
    """)
    assert not events


@pytest.mark.parametrize("call", ["pass", "if reset: discard()"])
def test_captured_mutation_occurs_only_on_the_path_that_calls_the_helper(call):
    events = _events(f"""
        frames = [{{"type": "pong"}}]
        def discard():
            frames.clear()
        {call}
        for row in frames:
            ws.send_json({{"type": "new_wire_value"}})
            ws.send_json(row)
    """)
    assert {event.name for event in events} == {"pong", "new_wire_value"}


@pytest.mark.parametrize("scope", ["", "def publish():\n"])
def test_captured_list_rebinding_preserves_the_old_alias(scope):
    source = dedent("""
        frames = [{"type": "old_alias"}]
        previous = frames
        def discard():
            frames.clear()
        frames = [{"type": "ordinary_business_record"}]
        discard()
        for row in frames:
            ws.send_json(row)
        for row in previous:
            ws.send_json(row)
    """)
    events = _events(scope + (indent(source, "    ") if scope else source))
    assert {event.name for event in events} == {"old_alias"}


def test_captured_list_rebinding_uses_the_receivers_own_name():
    events = _events("""
        frames = [{"type": "old_alias"}]
        previous = frames
        def discard():
            previous.clear()
        frames = [{"type": "new_wire_value"}]
        discard()
        for row in frames:
            ws.send_json(row)
        for row in previous:
            ws.send_json(row)
    """)
    assert {event.name for event in events} == {"new_wire_value"}


def test_captured_mutations_follow_each_call_in_order():
    events = _events("""
        def publish():
            frames = [{"type": "before"}]
            def drain():
                for row in frames:
                    ws.send_json(row)
                frames.clear()
            def push(kind):
                frames.append({"type": kind})

            drain()
            for row in frames:
                ws.send_json({"type": "already_drained"})
            push("after")
            drain()
            push("too_late")
    """)
    assert {event.name for event in events} == {"before", "after"}


def test_captured_mutations_before_a_send_apply_within_that_call():
    events = _events("""
        frames = [{"type": "not_sent"}]
        def replace():
            frames.clear()
            frames.append({"type": "inside"})
            for row in frames:
                ws.send_json(row)
        replace()
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"inside"}


@pytest.mark.parametrize("edit", ["frames.extend(extra)", "frames += extra"])
def test_extend_joins_known_alternatives_without_losing_per_row_fields(edit):
    events = _events(f"""
        frames = []
        extra = [{{"type": "audio_chunk"}}] if check else [{{"type": "new_wire_value"}}]
        {edit}
        for row in frames:
            ws.send_json(row)
    """)
    assert sorted(event.name for event in events if validate_event(REGISTRY, SOURCE, event)) == [
        "audio_chunk", "new_wire_value",
    ]


def test_extended_factory_returns_preserve_each_invocations_arguments():
    events = _events("""
        def make(kind):
            if check:
                return [{"type": kind}]
            return [{"type": "pong"}]
        unused = make("ordinary_business_record")
        frames = []
        frames.extend(make("new_wire_value"))
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"new_wire_value", "pong"}


@pytest.mark.parametrize("exit_code", ["break", "if stop: break\nelse: break"])
def test_only_the_first_row_can_reach_a_send_before_guaranteed_break(exit_code):
    source = 'frames = [{"type": "pong"}, {"type": "ordinary_business_record"}]\n'
    source += 'for row in frames:\n    ws.send_json(row)\n    ' + exit_code.replace("\n", "\n    ")
    assert {event.name for event in _events(source)} == {"pong"}


@pytest.mark.parametrize("manager", ["with lock", "async with lock"])
def test_context_manager_preserves_loop_exits(manager):
    events = _events(f"""
        async def emit(ws, lock):
            for row in [{{"type": "first"}}, {{"type": "second"}}]:
                {manager}:
                    break
            await ws.send_json(row)
            for item in (1,):
                {manager}:
                    continue
                await ws.send_json({{"type": "not_sent"}})
            else:
                await ws.send_json({{"type": "exhausted"}})
    """)
    assert {e.name for e in events} == {"first", "exhausted"}


def test_conditional_break_or_continue_can_reach_later_rows():
    events = _events("""
        for row in [{"type": "pong"}, {"type": "at_conditional_break"}]:
            ws.send_json(row)
            if stop:
                break
        for other in [{"type": "pong"}, {"type": "after_continue"}]:
            if skip:
                continue
            ws.send_json(other)
            break
    """)
    assert {e.name for e in events} == {"pong", "at_conditional_break", "after_continue"}


@pytest.mark.parametrize("patch", [
    'frames[0]["speech_id"] = "ok"',
    'frames[0].update(speech_id="ok")',
    'row = frames[0]; row["speech_id"] = "ok"',
])
def test_factory_member_patches_are_local_to_the_returned_batch(patch):
    events = _events(f"""
        def make_frames(kind):
            return [{{"type": kind}}]
        frames = make_frames("audio_chunk")
        other = make_frames("audio_chunk")
        {patch}
        ws.send_json(frames[0])
        ws.send_json(other[0])
    """)
    assert sorted(e.fields == frozenset({"type", "speech_id"}) for e in events) == [False, True]


def test_no_argument_factory_patch_is_not_retroactive_or_shared():
    events = _events("""
        def emit():
            frames = make_frames()
            ws.send_json(frames[0])
            frames[0].update(speech_id="ok")
            ws.send_json(frames[0])
            ws.send_json(make_frames()[0])

        def make_frames():
            return [{"type": "audio_chunk"}]
    """)
    assert {e.fields for e in events} == {frozenset({"type"}), frozenset({"type", "speech_id"})}


def test_local_helper_that_writes_its_list_argument_is_not_a_reader():
    events = _events("""
        frames = [{"type": "ordinary_business_record"}]
        def inspect(values):
            values.clear()
        inspect(frames)
        for row in frames:
            ws.send_json(row)
    """)
    assert not events


@pytest.mark.parametrize("write", [
    'alias[0] = {"type": "pong"}',
    'alias[0]["type"] = "pong"',
])
def test_factory_batch_replacement_discards_the_unsent_tag(write):
    events = _events(f"""
        def make(kind):
            return [{{"type": kind}}]
        frames = make("ordinary_business_record")
        alias = frames
        {write}
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"pong"}


def test_factory_updates_crossing_a_helper_observe_each_call_time():
    events = _events("""
        def make(kind):
            return [{"type": kind}]
        def emit(rows):
            ws.send_json(rows[0])
        frames = make("audio_chunk")
        emit(frames)
        frames[0].update(speech_id="ok")
        emit(frames)
    """)
    assert {e.fields for e in events} == {frozenset({"type"}), frozenset({"type", "speech_id"})}


@pytest.mark.parametrize(("write", "expected"), [
    ('frames[0].setdefault("type", "pong")', {"new_wire_value"}),
    ('for item in stream: frames[0]["type"] = "pong"', {"new_wire_value", "pong"}),
    ('for item in [1]: frames[0]["type"] = "pong"', {"pong"}),
    ('frames[0].update(type="pong")', {"pong"}),
])
def test_only_definite_writes_replace_a_returned_tags_original_value(write, expected):
    events = _events(f"""
        def make():
            return [{{"type": "new_wire_value"}}]
        frames = make()
        {write}
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == expected


@pytest.mark.parametrize(("batch", "prior"), [
    ("make()", "pass"),
    ("[{}]", 'frames[0]["type"] = "pong"'),
])
def test_setdefault_does_not_add_an_unused_fallback_tag(batch, prior):
    events = _events(f"""
        def make():
            return [{{"type": "pong"}}]
        frames = {batch}
        {prior}
        frames[0].setdefault("type", "ordinary_business_record")
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == {"pong"}


@pytest.mark.parametrize("guard", ["if stop: break", "if skip: continue", "pass"])
def test_early_exit_preserves_the_batch_at_that_point(guard):
    events = _events(f"""
        frames = []
        for item in [1]:
            frames.append({{"type": "at_exit"}})
            {guard}
            frames.clear()
        for frame in frames:
            ws.send_json(frame)
            ws.send_json({{"type": "independent"}})
    """)
    assert {e.name for e in events} == (set() if guard == "pass" else {"at_exit", "independent"})


def test_break_skips_the_loop_else_list_mutation():
    events = _events("""
        frames = [{"type": "at_break"}]
        for item in [1]:
            if stop:
                break
            frames.append({"type": "cleared_on_exhaustion"})
        else:
            frames.clear()
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"at_break"}


def test_a_possibly_empty_loop_cannot_unconditionally_clear_a_batch():
    events = _events("""
        frames = [{"type": "before_loop"}]
        for row in stream:
            frames.clear()
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"before_loop"}


def test_alias_after_exhaustion_uses_the_last_row_without_changing_body_sends():
    events = _events("""
        for row in [{"type": "ordinary_business_record"}, {"type": "pong"}]:
            frame = row
            final = frame
        ws.send_json(final)
        for other in [{"type": "first"}, {"type": "last"}]:
            current = other
            ws.send_json(current)
    """)
    assert {e.name for e in events} == {"pong", "first", "last"}


@pytest.mark.parametrize("contents", ["[]", '[{"type": "new_wire_value"}]'])
@pytest.mark.parametrize("extend", ["frames.extend(extra)", "frames += extra"])
def test_unresolved_extensions_keep_known_rows_and_the_unknown_length(contents, extend):
    events = _events(f"""
        frames = []
        extra = {contents} if flag else incoming
        {extend}
        for row in frames:
            ws.send_json({{"type": "independent"}})
            ws.send_json(row)
    """)
    expected = {"independent"} if contents == "[]" else {"independent", "new_wire_value"}
    assert {e.name for e in events} == expected


@pytest.mark.parametrize("first", [True, False])
def test_helper_definition_order_does_not_change_batch_edits(first):
    helper = dedent("""
        def discard(rows):
            rows.clear()
    """)
    caller = dedent("""
        def publish():
            frames = [{"type": "ordinary_business_record"}]
            clear = discard
            clear(frames)
            for row in frames:
                ws.send_json(row)
                ws.send_json({"type": "never_sent"})
            frames.append({"type": "pong"})
            ws.send_json(frames[0])
    """)
    events = _events((helper + caller if first else caller + helper) + "\npublish()")
    assert {e.name for e in events} == {"pong"}


def test_continue_ends_only_that_iteration_and_preserves_loop_else():
    events = _events("""
        frames = [0]
        for item in (0,):
            continue
            frames.clear()
            ws.send_json({"type": "unreachable"})
        else:
            ws.send_json({"type": "exhausted"})
        for unused in frames:
            ws.send_json({"type": "new_wire_value"})
    """)
    assert {e.name for e in events} == {"exhausted", "new_wire_value"}


@pytest.mark.parametrize("items", ["(0, 1)", "records", "range(1000000000000)"])
def test_repeated_loop_edits_do_not_prove_a_batch_empty_after_one_pop(items):
    events = _events(f"""
        frames = []
        for unused in {items}:
            frames.append({{"type": "still_present"}})
        frames.pop()
        for row in frames:
            ws.send_json(row)
            ws.send_json({{"type": "new_wire_value"}})
    """)
    assert {event.name for event in events} == {"still_present", "new_wire_value"}


def test_unknown_iteration_count_keeps_the_zero_iteration_slot():
    events = _events("""
        frames = [{"type": "before_loop"}]
        for row in stream:
            frames.clear()
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"before_loop"}


def test_a_known_number_of_appends_can_also_be_exhausted():
    events = _events("""
        frames = []
        for unused in (0, 1):
            frames.append(0)
        frames.pop()
        frames.pop()
        for unused in frames:
            ws.send_json({"type": "unreachable"})
    """)
    assert not events


@pytest.mark.parametrize(("patch", "expected"), [
    ('frames[0]["type"] = "pong"', {"pong"}),
    ('if change: frames[0].update(type="pong")', {"ordinary_business_record", "pong"}),
])
def test_direct_batch_tag_patches_observe_the_same_certainty_as_factories(patch, expected):
    events = _events(f"""
        frames = [{{"type": "ordinary_business_record"}}]
        {patch}
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == expected


@pytest.mark.parametrize(("patch", "expected"), [
    ('row["type"] = "pong"', {"pong"}),
    ('row.update(type="pong")', {"pong"}),
    ('if change: row.update(type="pong")', {"original", "pong"}),
    ('(row if keep else {}).update(type="pong")', {"original", "pong"}),
])
def test_current_row_observes_only_definite_type_overwrites(patch, expected):
    events = _events(f"""
        frames = [{{"type": "original"}}]
        for row in frames:
            {patch}
            ws.send_json(row)
    """)
    assert {e.name for e in events} == expected


@pytest.mark.parametrize("spread", [
    '[*[{"type": "new_wire_value"}]]',
    '[*incoming, *extra]',
    '(*extra, *incoming)',
])
def test_list_and_tuple_spreads_preserve_known_envelopes_only(spread):
    events = _events(f"""
        extra = [{{"type": "new_wire_value", "data": [{{"type": "nested"}}]}}]
        frames = {spread}
        extra.append({{"type": "after_copy"}})
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {event.name for event in events} == {"new_wire_value"}


def test_repeated_tuple_spreads_share_snapshots_and_keep_loop_candidates():
    source = 't0 = ({"type": "new_wire_value"},)\n'
    for i in range(20):
        source += f't{i+1} = (*t{i}, *t{i})\n'
    events = _events(source + 'for row in t20: ws.send_json(row)')
    assert {event.name for event in events} == {"new_wire_value"}


def test_captured_extension_reads_the_source_at_the_invocation_and_local_edit():
    events = _events("""
        extra = []
        frames = []
        def fill():
            extra.append({"type": "inside_before"})
            frames.extend(extra)
            extra.append({"type": "inside_after"})
        extra.append({"type": "caller_before"})
        fill()
        extra.append({"type": "caller_after"})
        for row in frames:
            ws.send_json(row)
            ws.send_json({"type": "new_wire_value"})
    """)
    assert {e.name for e in events} == {"caller_before", "inside_before", "new_wire_value"}


@pytest.mark.parametrize("prepare", ["extra.append(0)", "extra = [0]"])
def test_captured_extension_does_not_prune_the_loop_body_at_definition_time(prepare):
    events = _events(f"""
        extra = []
        frames = []
        def fill():
            frames.extend(extra)
        {prepare}
        fill()
        for unused in frames:
            ws.send_json({{"type": "new_wire_value"}})
    """)
    assert {event.name for event in events} == {"new_wire_value"}


@pytest.mark.parametrize("call", [
    "fill(frames, frames)",
    "fill(first=alias, second=frames)",
    "fill(second=frames, first=alias)",
])
def test_aliased_parameters_share_one_ordered_list_history(call):
    events = _events(f"""
        def fill(first, second):
            second.clear()
            first.append({{"type": "new_wire_value"}})
        frames = [{{"type": "discarded"}}]
        alias = frames
        {call}
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_aliased_parameter_edits_follow_each_branch_in_source_order():
    events = _events("""
        def fill(first, second):
            if flag:
                second.clear()
                first.append({"type": "left"})
            else:
                first.clear()
                second.append({"type": "right"})
        frames = [{"type": "discarded"}]
        fill(frames, frames)
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"left", "right"}


def test_distinct_parameters_keep_separate_lists_and_aliases_can_be_cleared_last():
    events = _events("""
        def reset(a, b):
            b.append({"type": "transient"})
            a.clear()
        left = [{"type": "discarded"}]
        right = [{"type": "kept"}]
        reset(left, left)
        for item in left:
            ws.send_json(item)
        reset(left, right)
        ws.send_json(right[0])
    """)
    assert {e.name for e in events} == {"kept"}


def test_replay_factory_validates_the_returned_rows_with_their_final_updates():
    events = _events("""
        def bind_replay_frames():
            frames = [{"type": "pong"}, {"type": "audio_chunk"}]
            frames[0]["type"] = "new_wire_value"
            frames[1].update(speech_id="ok")
            return frames
            frames[0]["type"] = "never_sent"
    """)
    assert {e.name for e in events} == {"new_wire_value", "audio_chunk"}
    assert [e.name for e in events if validate_event(REGISTRY, SOURCE, e)] == ["new_wire_value"]


@pytest.mark.parametrize("write", ['target["type"] = "pong"', 'target.update(type="pong")'])
def test_conditional_row_alias_can_leave_the_original_discriminator(write):
    events = _events(f"""
        frame = {{"type": "new_wire_value"}}
        frames = [frame]
        other = [{{}}]
        target = frames[0] if condition else other[0]
        {write}
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"new_wire_value", "pong"}


@pytest.mark.parametrize("final", [False, True])
def test_tag_candidates_start_at_the_last_definite_overwrite(final):
    source = dedent("""
        frames = [{"type": "ordinary_business_record"}]
        alias = frames[0]
        alias["type"] = "pong"
        if change:
            frames[0]["type"] = "new_wire_value"
    """)
    if final:
        source += 'alias["type"] = "audio_chunk"\n'
    events = _events(source + "ws.send_json(frames[0])")
    assert {e.name for e in events} == ({"audio_chunk"} if final else {"pong", "new_wire_value"})


@pytest.mark.parametrize("body", [
    pytest.param("while ready: break\nelse: frames.clear()", id="break-skips-else"),
    pytest.param("try:\n    if stop: raise ValueError\n    frames.clear()\nexcept ValueError: pass", id="early-raise"),
    pytest.param('match mode:\n    case "discard": frames.clear()\n    case _: pass', id="match-keeps-other-arm"),
    pytest.param("added = [frames.append(i) for i in (2, 3)]\nframes.pop(0)\nframes.pop(0)", id="repeat-before-pop"),
    pytest.param("frames = []\n[frames.append(0) for frames in (frames,)]", id="comprehension-alias"),
    pytest.param("frames = []\n[frames.append(0) for _ in (0, 1)]\nframes.pop()", id="two-appends"),
    pytest.param("frames = []\nmatch None:\n    case _ if frames.append(0): pass\n    case _: frames.append(0)\nframes.pop()",
                 id="failed-guard-and-fallback"),
    pytest.param("frames = []\nmatch None:\n    case None if frames.append(0): pass\n    case _: frames.append(0)\nframes.pop()",
                 id="matched-singleton-guard-and-fallback"),
    pytest.param("frames = []\nmatch mode:\n    case 1 if frames.append(0): pass\n    case _: frames.append(0)\nframes.pop()",
                 id="optional-guard-and-fallback"),
    pytest.param("match mode:\n    case 1 if frames.clear(): pass\n    case _: pass", id="skipped-guard-keeps-rows"),
    pytest.param("frames = []\ndef fill(*rows): rows[0].append(1)\nfill(frames)", id="varargs"),
    pytest.param("frames = []\ndef fill(**rows): rows['out'].append(1)\nfill(out=frames)", id="kwargs"),
    pytest.param("def discard():\n    frames.clear()\n    yield None\npending = discard()", id="unconsumed-generator"),
    pytest.param("0 > 1 > frames.clear()", id="skipped-comparator"),
    pytest.param("assert condition, frames.clear()", id="skipped-assert-message"),
    pytest.param("class Options: frames = []", id="class-local-binding"),
    pytest.param("def skip(fn): return lambda rows: None\n@skip\ndef discard(rows): rows.clear()\ndiscard(frames)",
                 id="skipped-decorated-argument"),
    pytest.param("from functools import lru_cache\n@lru_cache(maxsize=None)\ndef discard(): frames.clear()\n"
                 "discard()\nframes.append(1)\ndiscard()", id="cached-helper"),
    pytest.param("frames = []\ndef get_frames(): return frames\nget_frames().append(1)", id="returned-list"),
    pytest.param("frames = []\ndef get_frames(): return frames\nalias = get_frames()\nalias.append(1)",
                 id="returned-list-alias"),
    pytest.param("frames = []\nholder = [frames]\ndef fill(rows): rows.append(1)\nfill(holder[0])",
                 id="selected-argument"),
    pytest.param("frames = [1, 2]\nfor row in frames: frames.pop()", id="shrinking-iterable"),
    pytest.param("frames = []\nholder = [frames]\nholder[0].append(1)", id="selected-receiver"),
    pytest.param("frames = []\nholder = [frames]\nholder[0] += [1]", id="selected-in-place-add"),
    pytest.param("frames = []\nholder = (frames,)\n(alias,) = holder\nalias.append(1)", id="tuple-unpack"),
    pytest.param("frames = []\nholder = [None]\nholder[0] = frames\n[alias] = holder\nalias.append(1)",
                 id="list-unpack-after-replacement"),
    pytest.param("holder = [frames]\ndef discard(): holder[0].clear()\nholder[0] = []\ndiscard()",
                 id="captured-receiver-replaced-before-call"),
    pytest.param(
        "frames = []\nmatch mode:\n" + "    case _ if False: frames.append(0)\n" * 16
        + "    case _ if frames.append(0): pass\n    case _: frames.append(0)\nframes.pop()",
        id="guard-and-fallback-past-budget",
    ),
])
def test_control_flow_can_leave_rows_for_a_later_send(body):
    events = _events(f'frames = [1]\n{body}\nfor row in frames: ws.send_json({{"type": "new_wire_value"}})')
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize("fill", [
    'for out, _ in targets: out.append({"type": "new_wire_value"})',
    '[out.append({"type": "new_wire_value"}) for out, _ in targets]',
])
def test_unpacking_a_shared_output_column_keeps_the_list_alias(fill):
    events = _events(f"""
        frames = []
        targets = ((frames, 0), (frames, 1))
        {fill}
        for row in frames:
            ws.send_json(row)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_selected_augmented_add_reads_the_receiver_before_the_rhs_replaces_its_slot():
    events = _events("""
        frames = []
        holder = [frames]
        holder[0] += (holder.clear() or holder.append([]) or [{"type": "new_wire_value"}])
        for row in frames: ws.send_json(row)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize(("initial", "edit"), [
    ("[1]", "holder[-1] *= 0"),
    ("[1]", "class Options: holder[0].clear()"),
    ("[]", "holder[0] = []\nholder[0] += [1]"),
    ("[1]", "(alias,) = holder\nholder[0] = []\nalias.clear()"),
])
def test_in_place_edits_only_affect_the_selected_list(initial, edit):
    source = f"frames = {initial}\nholder = [frames]\n{edit}\n"
    assert not _events(source + 'for row in frames: ws.send_json({"type": "not_sent"})')


@pytest.mark.parametrize("prefix", ["", "if enabled: "])
@pytest.mark.parametrize("message", [
    'frames.append({"type": "new_wire_value"})',
    '(frames := [{"type": "new_wire_value"}])',
])
def test_assertion_message_edits_reach_the_handler_only(prefix, message):
    events = _events(f"""
        frames = []
        try:
            {prefix}assert ready, {message}
            for row in frames: ws.send_json({{"type": "not_sent"}})
        except AssertionError:
            for row in frames: ws.send_json(row)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_wildcard_guard_writes_reach_the_following_case():
    events = _events("""
        frames = [{"type": "ordinary_business_record"}]
        match mode:
            case _ if frames.clear():
                pass
            case _:
                frames.append({"type": "pong"})
        for row in frames:
            ws.send_json(row)
    """)
    assert {e.name for e in events} == {"pong"}


@pytest.mark.parametrize(("cleanup", "expected"), [("frames.clear()", set()), ("frames = []", {"original"})])
def test_factory_finally_can_mutate_but_not_rebind_the_returned_list(cleanup, expected):
    events = _events(f"""
        def make():
            frames = [{{"type": "original"}}]
            try:
                return frames
            finally:
                {cleanup}
        for row in make():
            ws.send_json(row)
    """)
    assert {e.name for e in events} == expected


@pytest.mark.parametrize("guard", ["suppress", "contextlib.suppress"])
def test_suppressed_return_keeps_the_following_send(guard):
    events = _events(f"""
        import contextlib
        from contextlib import suppress
        async def emit(ws, data, key):
            payload = {{"type": "new_wire_value"}}
            with {guard}(KeyError):
                return data[key]
            await ws.send_json(payload)
    """)
    (event,) = events
    assert "WS_UNKNOWN_TYPE WsEventType.new_wire_value" in validate_event(REGISTRY, SOURCE, event)


def test_finally_retains_named_frame_when_try_and_handler_both_return():
    events = _events("""
        async def emit(ws):
            done = {"type": "new_wire_value"}
            try:
                return await run()
            except Exception:
                return None
            finally:
                await ws.send_json(done)
            await ws.send_json({"type": "not_sent"})
    """)
    (event,) = events
    assert "WS_UNKNOWN_TYPE WsEventType.new_wire_value" in validate_event(REGISTRY, SOURCE, event)


@pytest.mark.parametrize(("final", "after", "expected"), [
    ("ws.send_json(done)", "pass", {"returning", "continuing"}),
    ("pass", "ws.send_json(done)", {"continuing"}),
])
def test_finally_sees_returning_bindings_without_leaking_them_to_the_continuation(final, after, expected):
    events = _events(f"""
        def emit():
            try:
                run()
                done = {{"type": "returning"}}
                return
            except Exception:
                done = {{"type": "continuing"}}
            finally:
                {final}
            {after}
    """)
    assert {e.name for e in events} == expected


def test_replay_factory_returns_the_interrupted_batch_from_its_handler():
    events = _events("""
        def bind_replay_frames():
            frames = [{"type": "new_wire_value"}]
            try:
                if stop: raise ValueError
                frames.clear()
            except ValueError:
                return frames
            return []
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize("body", ["pass", "rows.clear()"])
def test_explicit_appends_survive_the_helper_replay_budget(body):
    source = f"def visit(rows): {body}\nframes = []\n" + "visit(frames)\n" * 257
    source += 'frames.append({"type": "new_wire_value"})\nfor row in frames: ws.send_json(row)'
    assert {e.name for e in _events(source)} == {"new_wire_value"}


@pytest.mark.parametrize("guard", ["", "if change: "])
def test_function_defined_in_a_loop_has_its_own_branch_scope(guard):
    events = _events(f"""
        frames = [{{"type": "old"}}]
        for unused in (1,):
            def retag():
                {guard}frames[0]["type"] = "pong"
            retag()
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == ({"old", "pong"} if guard else {"pong"})


def test_later_iterations_can_send_rows_appended_after_the_first_send():
    events = _events("""
        frames = [{"type": "first"}]
        for row in ({"type": "second"}, {"type": "not_sent"}):
            ws.send_json(frames[-1])
            frames.append(row)
    """)
    assert {e.name for e in events} == {"first", "second"}


@pytest.mark.parametrize(("argument", "expected"), [("", "default"), ("frames", "explicit")])
def test_omitted_argument_mutates_the_original_default_batch(argument, expected):
    events = _events(f"""
        frames = []
        def fill(target=frames):
            target.append(1)
        original = frames
        frames = []
        fill({argument})
        for row in original: ws.send_json({{"type": "default"}})
        for row in frames: ws.send_json({{"type": "explicit"}})
    """)
    assert {e.name for e in events} == {expected}


def test_unconditional_return_only_sends_the_first_row():
    events = _events("""
        def deliver():
            for frame in [{"type": "pong"}, {"type": "unreachable"}]:
                ws.send_json(frame)
                return
        deliver()
    """)
    assert {e.name for e in events} == {"pong"}


def test_creating_a_coroutine_does_not_yet_clear_a_captured_batch():
    events = _events("""
        async def deliver():
            frames = [1]
            async def discard():
                frames.clear()
            pending = discard()
            for row in frames:
                ws.send_json({"type": "before_await"})
            await pending
            for row in frames:
                ws.send_json({"type": "after_await"})
    """)
    assert {e.name for e in events} == {"before_await"}


def test_tuple_concatenation_rebinds_only_the_target():
    events = _events("""
        frames = ()
        previous = frames
        frames += (1,)
        for row in frames:
            ws.send_json({"type": "new_wire_value"})
        for row in previous:
            ws.send_json({"type": "unreachable"})
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize("loop", ["while condition", "async for row in stream"])
def test_unmodeled_loop_keeps_the_incoming_batch_when_it_may_not_run(loop):
    events = _events(f"""
        async def publish():
            frames = [{{"type": "before_loop"}}]
            {loop}:
                frames.clear()
            for item in frames:
                ws.send_json({{"type": "independent"}})
                ws.send_json(item)
    """)
    assert {e.name for e in events} == {"before_loop", "independent"}


@pytest.mark.parametrize("source, append", [
    ('[{"type": "ordinary_business_record"}, {"type": "pong"}]', "row"),
    ('["ordinary_business_record", "pong"]', '{"type": row}'),
])
def test_repeated_list_edits_bind_the_current_row_before_index_selection(source, append):
    events = _events(f"""
        frames = []
        for row in {source}:
            frames.append({append})
        frames.pop(0)
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == {"pong"}


@pytest.mark.parametrize("first", ["pong", "new_wire_value"])
def test_loop_exit_discriminators_expand_to_their_actual_values(first):
    events = _events(f"""
        kind = "pong"
        for kind in ["{first}", "pong"]:
            if stop:
                break
        ws.send_json({{"type": kind}})
    """)
    assert {e.name for e in events} == {"pong", first}


@pytest.mark.parametrize(("call", "expected"), [
    ("pass", {"new_wire_value"}),
    ("retag()", {"pong"}),
    ("if change: retag()", {"new_wire_value", "pong"}),
])
@pytest.mark.parametrize("target", ["frames[0]", "row"])
def test_captured_member_change_takes_effect_at_the_helper_call(call, expected, target):
    events = _events(f"""
        frame = {{"type": "new_wire_value"}}
        frames = [frame]
        row = frames[0]
        def retag():
            {target}["type"] = "pong"
        {call}
        ws.send_json(frame)
        retag()
    """)
    assert {e.name for e in events} == expected


@pytest.mark.parametrize(("before", "expected"), [
    ("pass", {"new_wire_value"}),
    ("forward()", {"pong"}),
    ("if change: forward()", {"new_wire_value", "pong"}),
])
def test_captured_patches_follow_forwarding_calls_not_definitions(before, expected):
    events = _events(f"""
        frame = {{"type": "new_wire_value"}}
        frames = [frame]
        def forward():
            retag()
        def retag():
            frames[0]["type"] = "pong"
        {before}
        ws.send_json(frame)
        forward()
    """)
    assert {e.name for e in events} == expected


@pytest.mark.parametrize(("helper", "edit"), [
    ("retag", 'frames[0].setdefault("type", "unused_default")'),
    ("setdefault", 'frames[0]["type"] = "pong"'),
])
def test_forwarding_preserves_the_operation_independently_of_the_helper_name(helper, edit):
    events = _events(f"""
        frames = [{{"type": "pong"}}]
        def {helper}():
            {edit}
        def forward():
            {helper}()
        forward()
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == {"pong"}


def test_late_helper_cannot_retag_a_frame_sent_before_its_outer_call():
    events = _events("""
        frame = {"type": "new_wire_value"}
        frames = [frame]
        def forward():
            retag()
        ws.send_json(frame)
        def retag():
            frames[0]["type"] = "pong"
        forward()
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize(("initial", "edit", "expected"), [
    ("[]", "frames.append(frame)", "pong"),
    ("[frame]", "frames[0] = {}", "new_wire_value"),
])
def test_forwarded_patch_targets_the_row_selected_at_the_call(initial, edit, expected):
    events = _events(f"""
        frame = {{"type": "new_wire_value"}}
        frames = {initial}
        def retag():
            frames[0]["type"] = "pong"
        def forward():
            retag()
        {edit}
        forward()
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {expected}


@pytest.mark.parametrize(("expression", "can_send"), [
    ("ready and frames.clear()", True),
    ("ready or frames.clear()", True),
    ("frames.clear() if ready else None", True),
    ("None if ready else frames.clear()", True),
    ("(frames.clear() for _ in (1,))", True),
    ("(0 for _ in (frames.clear(),))", False),
    ("True and frames.clear()", False),
    ("[1].pop() or frames.clear()", True),
    ("other.clear() or frames.clear()", True),
    ("(True and [1].clear()) or frames.clear()", False),
    ("False or frames.clear()", False),
    ("0 < 1 < (frames.clear() or 2)", False),
    ("0 == 1 < (frames.clear() or 2)", True),
    ("a < 1 < 2 < (frames.clear() or 3)", True),
    ("1 <= 1 != 2 < (frames.clear() or 3)", False),
    ("False and frames.clear()", True),
    ("True or frames.clear()", True),
    ("frames.clear() if True else None", False),
    ("frames.clear() if False else None", True),
    ("None if False else frames.clear()", False),
    ("None if True else frames.clear()", True),
    ("lambda: frames.clear()", True),
    ("(lambda: frames.clear())()", False),
    ("lambda ignored=frames.clear(): None", False),
    ("[frames.clear() for frames in ([],)]", True),
    ("[frames.clear() for frames in (frames,)]", False),
    ("[frames.clear() for _ in ()]", True),
    ("{frames.clear() for _ in ()}", True),
    ("{i: frames.clear() for i in ()}", True),
    ("[frames.clear() for i in (0,) if False]", True),
    ("{frames.clear() for i in (0,) if False}", True),
    ("{i: frames.clear() for i in (0,) if False}", True),
    ("[i for i in (frames.clear(),)]", False),
    ("{i for i in (frames.clear(),)}", False),
    ("{i: 1 for i in (frames.clear(),)}", False),
])
def test_skipped_or_lazy_expression_only_prunes_on_a_definite_clear(expression, can_send):
    events = _events(f"""
        frames = [1]
        pending = {expression}
        for row in frames:
            ws.send_json({{"type": "new_wire_value"}})
    """)
    assert {e.name for e in events} == ({"new_wire_value"} if can_send else set())


@pytest.mark.parametrize("source", [
    """
    frames = [{"type": "ordinary_business_record"}]
    def discard():
        [frames.clear() for _ in frames]
    discard()
    """,
    """
    frames = []
    items = [0, 1]
    for _ in (0, 1):
        [frames.append({"type": "ordinary_business_record"}) for item in items]
    for _ in (0, 1, 2, 3):
        frames.pop()
    """,
])
def test_deferred_comprehension_edits_use_the_iterable_at_execution(source):
    assert not _events(dedent(source) + "\nfor row in frames: ws.send_json(row)")


@pytest.mark.parametrize(("consumer", "sent"), [
    ("list(discard())", False), ("tuple(discard())", False),
    ("list = lambda items: items; list(discard())", True), ("iter(discard())", True),
])
def test_only_known_materializers_consume_generator_edits(consumer, sent):
    events = _events(f"""
        frames = [{{"type": "ordinary_business_record"}}]
        def discard():
            frames.clear()
            yield None
        {consumer}
        for row in frames: ws.send_json(row)
    """)
    assert bool(events) is sent


@pytest.mark.parametrize("after", ["", "holder[0] = []"])
def test_captured_slot_is_read_when_the_helper_runs(after):
    events = _events(f"""
        frames = [{{"type": "ordinary_business_record"}}]
        holder = [frames]
        def discard():
            holder[0].clear()
        discard()
        {after}
        for row in frames: ws.send_json(row)
    """)
    assert not events


@pytest.mark.parametrize("body", [
    'for _ in (0, 1): list(pending); frames.append({"type": "new_wire_value"})',
    '[(tuple(pending), frames.append({"type": "new_wire_value"})) for _ in (0, 1)]',
])
def test_repeated_materialization_consumes_a_shared_generator_once(body):
    events = _events(f"""
        frames = []
        def discard():
            frames.clear()
            yield None
        pending = discard()
        {body}
        ws.send_json(frames[1])
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize(("exit_path", "after", "expected"), [
    ("return", "pass", {"new_wire_value"}),
    ("pass", "frames.pop()", set()),
])
def test_conditional_generator_consumption_tracks_the_surviving_rows(exit_path, after, expected):
    events = _events(f"""
        def emit(flag):
            frames = []
            def fill():
                frames.append({{"type": "new_wire_value"}})
                yield 0
            pending = fill()
            if flag:
                list(pending)
                {exit_path}
            list(pending)
            {after}
            for row in frames: ws.send_json(row)
    """)
    assert {e.name for e in events} == expected


def test_advancing_a_generator_once_does_not_repeat_its_prefix_at_materialization():
    events = _events("""
        frames = [{"type": "not_sent"}]
        def discard():
            frames.clear()
            yield None
        pending = discard()
        next(pending)
        frames.append({"type": "new_wire_value"})
        list(pending)
        for row in frames: ws.send_json(row)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_lambda_reads_and_mutations_apply_at_calls():
    events = _events("""
        frames = [{"type": "first"}]
        selected = lambda: frames[0]
        clear = lambda: frames.clear()
        ws.send_json(selected())
        for row in frames: ws.send_json({"type": "before"})
        clear()
        for row in frames: ws.send_json({"type": "after"})
    """)
    assert {e.name for e in events} == {"first", "before"}


def test_returning_arm_keeps_its_local_reads_but_not_its_rows_after_the_branch():
    events = _events("""
        def deliver(stop):
            frames = []
            if stop:
                frames.append({"type": "not_sent"})
                frames.append({"type": "early"})
                ws.send_json(frames[-1])
                return
            frames.append({"type": "pong"})
            for frame in frames:
                ws.send_json(frame)
        deliver(stop)
    """)
    assert {e.name for e in events} == {"early", "pong"}


def test_tuple_concatenation_repeats_before_index_selection():
    events = _events("""
        frames = ()
        for unused in (0, 1, 2):
            frames += ({"type": "new_wire_value"},)
        ws.send_json(frames[1])
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize(("driver", "expected"), [
    ("retag(); emit(frame)", {"new_wire_value"}),
    ("emit(frame); retag()", {"pong"}),
    ("emit(frame); retag(); emit(frame)", {"pong", "new_wire_value"}),
])
def test_sender_uses_the_argument_as_updated_at_each_call(driver, expected):
    events = _events(f"""
        frame = {{"type": "pong"}}
        frames = [frame]
        def retag():
            frames[0]["type"] = "new_wire_value"
        def emit(row):
            ws.send_json(row)
        {driver}
    """)
    assert {e.name for e in events} == expected


@pytest.mark.parametrize(("driver", "expected"), [
    ("retag(); emit()", {"new_wire_value"}),
    ("emit(); retag()", {"pong"}),
    ("emit(); retag(); emit()", {"pong", "new_wire_value"}),
    ("retag(); forward()", {"new_wire_value"}),
])
def test_a_sender_observes_prior_calls_on_its_delivery_path(driver, expected):
    events = _events(f"""
        frame = {{"type": "pong"}}
        frames = [frame]
        def retag():
            frames[0]["type"] = "new_wire_value"
        def emit():
            ws.send_json(frame)
        def forward():
            emit()
        {driver}
    """)
    assert {event.name for event in events} == expected


@pytest.mark.parametrize("schedule", [
    'asyncio.create_task(emit(frame))',
    'await asyncio.gather(emit(frame))',
])
def test_scheduled_coroutines_keep_their_wire_arguments(schedule):
    events = _events(f"""
        async def emit(row):
            await ws.send_json(row)
        async def start():
            frame = {{"type": "new_wire_value"}}
            {schedule}
    """)
    assert {event.name for event in events} == {"new_wire_value"}


@pytest.mark.parametrize("scheduler", ["create_task", "ensure_future", "gather"])
def test_scheduled_coroutines_keep_batch_members(scheduler):
    events = _events(f"""
        async def emit(batch):
            for frame in batch:
                await ws.send_json(frame)
        async def start():
            await asyncio.{scheduler}(emit([{{"type": "new_wire_value"}}]))
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize("exit_kind", ["break", "continue"])
def test_finally_replaces_the_batch_before_leaving_the_iteration(exit_kind):
    events = _events(f"""
        frames = [{{"type": "old"}}]
        for _ in (1,):
            try:
                {exit_kind}
            finally:
                frames.clear()
                frames.append({{"type": "new_wire_value"}})
        for row in frames:
            ws.send_json(row)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize("exit_kind", ["break", "continue"])
def test_finally_updates_survive_loop_exit(exit_kind):
    events = _events(f"""
        frame = {{"type": "pong"}}
        for _ in [0]:
            try:
                {exit_kind}
            finally:
                frame = {{"type": "new_wire_value"}}
        ws.send_json(frame)
    """)
    assert {event.name for event in events} == {"new_wire_value"}


@pytest.mark.parametrize(("setup", "write"), [
    ("frames = [frame]", 'frames[0].update(type="pong")'),
    ("holder = (frame,); (alias,) = holder", 'alias["type"] = "pong"'),
])
def test_an_uncalled_helper_cannot_patch_a_captured_member(setup, write):
    events = _events(f"""
        frame = {{"type": "new_wire_value"}}
        {setup}
        def retag():
            {write}
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_captured_member_change_also_precedes_a_send_within_the_same_call():
    events = _events("""
        frames = [{"type": "ordinary_business_record"}]
        def publish():
            frames[0]["type"] = "pong"
            ws.send_json(frames[0])
        if flag:
            publish()
    """)
    assert {e.name for e in events} == {"pong"}


def test_replayed_slots_keep_subsequent_member_edits():
    events = _events("""
        frames = []
        for tag in ["pong", "other"]:
            frames.append({"type": tag})
        frames[0]["type"] = "new_wire_value"
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == {"new_wire_value"}


def test_bound_list_methods_use_the_original_receiver_and_call_time():
    events = _events("""
        frames = []
        add = frames.append
        reset = frames.clear
        add({"type": "discarded"})
        reset()
        alias = add
        alias({"type": "new_wire_value"})
        for row in frames:
            ws.send_json(row)
            ws.send_json({"type": "independent"})
        frames = [{"type": "pong"}]
        reset()
        ws.send_json(frames[0])
    """)
    assert {e.name for e in events} == {"new_wire_value", "independent", "pong"}


def test_batch_membership_follows_edits_and_stops_at_the_selection():
    events = _events("""
        batch = [{"type": "removed"}]
        batch.pop()
        batch.extend([{"type": "old"}, {"type": "not_selected"}])
        batch[0] = {"type": "pong"}
        selected = batch[0]
        batch[0] = {"type": "too_late"}
        await ws.send_json(selected)
        batch.clear()
        batch.append({"type": "audio_done", "speech_id": "ok"})
        for _, item in enumerate(batch):
            await ws.send_json(item)
    """)
    assert {e.name for e in events} == {"pong", "audio_done"}
    assert all(validate_event(REGISTRY, SOURCE, e) is None for e in events)


def test_batch_uses_only_the_selected_row_and_discriminator_at_send_time():
    events = _events("""
        kinds = ("unsent", "pong")
        frames = [{"type": "removed"}, {"type": "not_selected"}, {"type": kinds[-1]}]
        del frames[0]
        frames.reverse()
        chosen = frames[0]; frames[0] = {"type": "after_selection"}
        await ws.send_json(chosen)
        for name in ["new_wire_value"]:
            await ws.send_json({"type": name})
    """)
    assert {e.name for e in events} == {"pong", "new_wire_value"}


def test_batch_does_not_read_earlier_or_later_members_of_an_extended_list():
    events = _events("""
        frames = []
        extra = [{"type": "removed"}]
        extra.clear()
        extra.append({"type": "new_wire_value"})
        frames.extend(extra)
        extra.append({"type": "not_copied"})
        for frame in frames:
            await websocket.send_text(json.dumps(frame))
    """)
    assert {e.name for e in events} == {"new_wire_value"}


@pytest.mark.parametrize("delivery", [
    "for frame in batch: ws.send_json(frame)",
    "ws.send_json(batch[0])",
])
def test_batch_helper_sees_each_call_site_without_later_edits(delivery):
    events = _events(f"""
        def emit(batch):
            {delivery}

        def publish():
            batch = [{{"type": "cleared"}}]
            batch.clear()
            batch.append({{"type": "new_wire_value"}})
            emit(batch)
            batch[0] = {{"type": "audio_chunk"}}
            emit(batch=batch)
            batch.append({{"type": "not_sent"}})
            batch[0] = {{"type": "also_not_sent"}}

        def unrelated():
            batch = [{{"type": "other_scope"}}]
    """)
    assert {e.name for e in events} == {"new_wire_value", "audio_chunk"}
    assert {validate_event(REGISTRY, SOURCE, e).split()[1] for e in events} == {"WS_UNKNOWN_TYPE", "WS_FIELDS"}


def test_forwarded_batch_uses_the_outer_call_time_for_both_members_and_fields():
    events = _events("""
        def emit(batch):
            for row in batch:
                ws.send_json(row)

        def forward(items):
            emit(items)

        rows = []
        item = {"type": "audio_chunk"}
        rows.append(item)
        item["speech_id"] = current_id
        forward(rows)
        item["type"] = "not_sent"
        rows.append({"type": "not_sent_either"})
    """)
    (event,) = events
    assert event.name == "audio_chunk"
    assert validate_event(REGISTRY, SOURCE, event) is None


def test_recursive_batch_forwarding_terminates_and_ignores_post_call_append():
    events = _events("""
        def emit(rows, depth):
            if depth:
                return emit(rows, depth - 1)
            for row in rows:
                ws.send_json(row)

        frames = [{"type": "pong"}]
        frames.extend(frames)
        emit(frames, 2); frames.append({"type": "not_sent"})
    """)
    assert {event.name for event in events} == {"pong"}


@pytest.mark.parametrize(("write", "send"), [
    ('frame["speech_id"] = sid', "frame"),
    ("last.update(speech_id=sid)", "frames[0]"),
])
def test_local_loop_target_keeps_field_updates_after_exit(write, send):
    source = f"""
        async def emit(ws, sid):
            frames = [{{"type": "audio_chunk"}}]
            for frame in frames:
                last = frame
            {write}
            await ws.send_json({send})
    """
    (event,) = _events(source)
    assert event.name == "audio_chunk"
    assert validate_event(REGISTRY, SOURCE, event) is None
    (missing,) = _events(source.replace("speech_id", "other_key"))
    assert "WS_FIELDS audio_chunk missing speech_id" in validate_event(REGISTRY, SOURCE, missing)


def test_batch_loop_exit_keeps_only_last_or_previous_binding():
    events = _events("""
        for frame in [{"type": "not_sent"}, {"type": "pong"}]:
            pass
        ws.send_json(frame)
        frame = {"type": "new_wire_value"}
        for frame in []:
            pass
        ws.send_json(frame)
    """)
    assert {event.name for event in events} == {"pong", "new_wire_value"}


@pytest.mark.parametrize("edit", [
    "frames.clear()",
    "frames.pop()",
    "del frames[0]",
    'frames[0] = {"type": "pong"}',
])
def test_conditional_batch_edit_does_not_erase_the_other_path(edit):
    events = _events(f"""
        frames = [{{"type": "unknown_before_edit"}}]
        if reset:
            {edit}
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {e.name for e in events} == (
        {"unknown_before_edit", "pong"} if "pong" in edit else {"unknown_before_edit"}
    )
    assert any("WS_UNKNOWN_TYPE" in (validate_event(REGISTRY, SOURCE, e) or "") for e in events)


def test_conditional_batch_slots_preserve_both_arms_without_leaking_other_rows():
    events = _events("""
        frames = [{"type": "overwritten"}, {"type": "not_selected"}]
        alias = frames
        if primary:
            alias[0] = {"type": "audio_done"}
        else:
            frames[0] = {"type": "audio_done", "speech_id": "ok"}
        ws.send_json(frames[0])
    """)
    assert {event.name for event in events} == {"audio_done"}
    assert sorted((validate_event(REGISTRY, SOURCE, e) or "") for e in events) == [
        "", "services/example.py:5 WS_FIELDS audio_done missing speech_id",
    ]


def test_batch_edits_are_path_local_and_unconditional_edits_still_win():
    events = _events("""
        frames = [{"type": "cleared_on_both_paths"}]
        if reset:
            frames.clear()
            for frame in frames:
                ws.send_json(frame)
        else:
            frames.clear()
            frames.append({"type": "pong"})
        for frame in frames:
            ws.send_json(frame)
        if more:
            frames.append({"type": "never_sent"})
        frames.clear()
        for frame in frames:
            ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"pong"}


def test_many_conditional_overwrites_merge_per_slot():
    source = 'frames = [{"type": "pong"}]\n'
    for index in range(48):
        source += f'if choice_{index}: frames[0] = {{"type": "variant_{index}"}}\n'
    events = _events(source + "ws.send_json(frames[0])")
    assert {event.name for event in events} == {"pong", *(f"variant_{i}" for i in range(48))}


def test_possibly_empty_loop_preserves_the_incoming_binding():
    events = _events("""
        frame = {"type": "unknown_before_loop"}
        for frame in opaque_stream:
            pass
        ws.send_json(frame)
    """)
    (event,) = events
    assert "WS_UNKNOWN_TYPE WsEventType.unknown_before_loop" in validate_event(REGISTRY, SOURCE, event)


def test_conditional_clear_can_leave_loop_target_unchanged():
    events = _events("""
        frame = {"type": "unknown_before_loop"}
        frames = [{"type": "pong"}]
        if reset:
            frames.clear()
        for frame in frames:
            pass
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"pong", "unknown_before_loop"}


def test_break_preserves_possible_exit_values_without_the_prior_binding():
    events = _events("""
        frame = {"type": "overwritten"}
        for frame in [{"type": "unknown_at_break"}, {"type": "pong"}]:
            if stop:
                break
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"unknown_at_break", "pong"}


def test_direct_break_keeps_only_the_first_row_and_skips_loop_else():
    events = _events("""
        for frame in [{"type": "pong"}, {"type": "not_reached"}]:
            break
        else:
            frame = {"type": "not_reached_either"}
        ws.send_json(frame)
    """)
    assert {e.name for e in events} == {"pong"}


def test_inner_break_and_loop_else_do_not_change_an_outer_loop_exit():
    events = _events("""
        for frame in [{"type": "not_sent"}, {"type": "pong"}]:
            if debug:
                for unused in records:
                    break
        ws.send_json(frame)
        for other in messages:
            if cancel:
                other = {"type": "at_break"}
                break
                other = {"type": "unreachable"}
        else:
            other = {"type": "completed"}
        ws.send_json(other)
        for old in [{"type": "deleted"}]:
            del old
        ws.send_json(old)
    """)
    assert {e.name for e in events} == {"pong", "at_break", "completed"}


def test_batch_helper_uses_the_last_slot_only_after_exhaustion():
    events = _events("""
        def last(batch):
            for row in batch:
                pass
            ws.send_json(row)
        last([{"type": "not_sent"}, {"type": "pong"}])
    """)
    assert {event.name for event in events} == {"pong"}


def test_conditional_rebind_and_clear_do_not_retain_dead_members():
    events = _events("""
        batch = [{"type": "not_sent"}]
        if replace:
            batch = []
        else:
            batch.clear()
        for frame in batch:
            ws.send_json(frame)
    """)
    assert events == set()


def test_repeated_batch_extension_checks_rows_without_expanding_every_copy():
    source = 'batch0 = [{"type": "retained"}]\n'
    for i in range(12):
        source += f"batch{i+1} = []\nbatch{i+1}.extend(batch{i})\nbatch{i+1}.extend(batch{i})\n"
    events = _events(source + "for frame in batch12: ws.send_json(frame)")
    assert {event.name for event in events} == {"retained"}


def test_old_or_breaking_mapping_cannot_borrow_speech_id_from_another_exit():
    events = _events("""
        frame = {"type": "audio_chunk"}
        for frame in opaque_stream:
            pass
        ws.send_json(frame)
        for frame in [{"type": "audio_done"}, {"type": "audio_done", "speech_id": "ok"}]:
            if stop:
                break
        ws.send_json(frame)
    """)
    assert sorted(e.name for e in events if validate_event(REGISTRY, SOURCE, e)) == ["audio_chunk", "audio_done"]


@pytest.mark.parametrize("payload", ['{"type": "new_wire_value"}', "frame"])
def test_captured_batch_uses_its_contents_at_invocation(payload):
    events = _events(f"""
        def publish():
            frames = []
            def emit():
                for frame in frames:
                    ws.send_json({payload})
            frames.append({{"type": "new_wire_value"}})
            emit()
            frames.append({{"type": "after_send"}})
    """)
    (event,) = events
    assert "WS_UNKNOWN_TYPE WsEventType.new_wire_value" in validate_event(REGISTRY, SOURCE, event)


@pytest.mark.parametrize(("selection", "item"), [
    ('for one, two in frames: ws.send_json({"type": "new_wire_value"})', '(1, 2)'),
    ('ws.send_json(frames[0])', '{"type": "new_wire_value"}'),
])
def test_captured_batch_supports_unpacking_and_indexed_sends(selection, item):
    events = _events(f"""
        frames = []
        def emit():
            {selection}
        frames.append({item})
        emit()
        frames.clear()
    """)
    assert {event.name for event in events} == {"new_wire_value"}


def test_captured_batches_that_are_empty_at_every_call_do_not_send():
    events = _events("""
        frames = [{"type": "cleared"}]
        def emit():
            for frame in frames:
                ws.send_json({"type": "unreachable"})
                ws.send_json(frame)
        frames.clear()
        emit()
        frames.append({"type": "too_late"})
    """)
    assert not events


def test_captured_batch_uses_each_call_instead_of_the_last_edit():
    events = _events("""
        frames = []
        def emit():
            for frame in frames:
                ws.send_json(frame)
        frames.append({"type": "audio_chunk"})
        emit()
        frames[0] = {"type": "pong"}
        emit()
        frames.append({"type": "too_late"})
    """)
    assert {e.name for e in events} == {"audio_chunk", "pong"}
    assert [e.name for e in events if validate_event(REGISTRY, SOURCE, e)] == ["audio_chunk"]


@pytest.mark.parametrize("send", [
    'for frame in make_frames("pong"): ws.send_json(frame)',
    'sent = make_frames("pong"); ws.send_text(json.dumps(sent[0]))',
    'sent = []; sent.extend(make_frames("pong")); ws.send_json(sent[0])',
])
def test_batch_factory_only_uses_the_call_whose_rows_reach_the_socket(send):
    events = _events(f"""
        def make_frames(kind):
            return [{{"type": kind}}]
        internal = make_frames("ordinary_business_record")
        {send}
    """)
    assert {event.name for event in events} == {"pong"}


def test_forwarded_batch_factory_retains_distinct_calls_and_missing_fields():
    events = _events("""
        def make_frames(kind):
            frames = []
            frames.append(dict(type=kind))
            return frames

        def emit(batch):
            for item in batch:
                ws.send_json(item)

        internal = make_frames("ordinary_business_record")
        emit(make_frames("pong"))
        emit(make_frames("audio_chunk"))
        emit(make_frames("new_wire_value"))
    """)
    assert {event.name for event in events} == {"pong", "audio_chunk", "new_wire_value"}
    assert {issue.split()[1] for e in events if (issue := validate_event(REGISTRY, SOURCE, e))} == {
        "WS_FIELDS", "WS_UNKNOWN_TYPE",
    }


def test_conditional_origins_and_discriminator_aliases_survive_the_branch_merge():
    events = _events("""
        if full:
            payload = {"type": "audio_done"}
        else:
            tag = "audio_chunk" if first else "unexpected"
            payload = dict(type=tag)
        await ws.send_json(payload)
    """)
    assert {e.name for e in events} == {"audio_done", "audio_chunk", "unexpected"}


def test_frames_are_top_level_only_and_external_traffic_is_out_of_scope():
    events = _events("""
        unrelated = {"type": "not_an_event"}
        payload = {"type": "ordinary_result"}
        payload = {
            "type": "chat_blocks", "blocks": [{"type": "text"}],
            "metadata": json.dumps({"type": "serialized_data"}),
        }
        await ws.send_json(payload)
        payload.update(type="changed_after_send")
        await post("/api/elsewhere", json={"type": "http_body"})
        async with websockets.connect(url) as ws:
            await ws.send(json.dumps({"type": "upstream_event"}))
        await push_sock.send_json({"type": "zmq_topic"})
    """)
    assert {event.name for event in events} == {"chat_blocks"}


def test_direct_imports_follow_only_the_sent_factories_without_executing_them(tmp_path):
    services = tmp_path / "services"
    services.mkdir()
    (services / "frames.py").write_text(dedent("""
        raise RuntimeError("scanner must never import a payload source")
        TAG = "known_constant"
        FIXED = {"type": "fixed_frame"}
        def make():
            value = {"type": "from_helper"}
            return value
        def not_delivered():
            return {"type": "business_record"}
    """), encoding="utf-8")
    events = scan_source(SOURCE, dedent("""
        from .frames import make as build, TAG
        import services.frames as frames
        result = frames.not_delivered()
        ws.send_json({"type": TAG})
        ws.send_json(frames.FIXED)
        outgoing = build()
        ws.send_text(json.dumps(outgoing))
    """), root=tmp_path)
    assert {e.name for e in events} == {"known_constant", "fixed_frame", "from_helper"}
    assert next(e for e in events if e.name == "from_helper").source == Path("services/frames.py")


def test_local_factory_only_contributes_calls_reaching_a_socket():
    events = _events("""
        def build(kind):
            return {"type": kind}
        internal = build("not_a_frame")
        await socket.send_json(build("pong"))
    """)
    assert {e.name for e in events} == {"pong"}


def test_static_frame_shape_and_unresolved_discriminator_fail_without_running_application_code():
    events = _events("""
        from config.ws_events import WsEventType as Wire
        await ws.send_json(Wire.AUDIO_CHUNK.frame(incorrect_key="id"))
        await ws.send_json({"type": compute_at_runtime()})
        await ws.send_json(passthrough)
    """)
    issues = {validate_event(REGISTRY, SOURCE, event).split()[1] for event in events}
    assert issues == {"WS_FIELDS", "WS_DYNAMIC_TYPE"}


@pytest.mark.parametrize("source", [
    'ws.send_json({"type": "response_discarded", "will_retry": False})',
    'payload = dict(type="response_discarded", will_retry=True); ws.send_json(payload)',
    'payload = {"type": "response_discarded", "will_retry": retry}; payload["id"] = 1; ws.send_json(payload)',
    'payload = {}; payload.update(type="response_discarded"); payload["will_retry"] = retry; ws.send_json(payload)',
    'ws.send_json({"type": "response_discarded"} | {"will_retry": retry})',
    'ws.send_text(json.dumps({"type": "response_discarded", "will_retry": retry}))',
    'ws.send_text(\'{"type":"response_discarded","will_retry":false}\')',
])
def test_literal_envelopes_require_the_registered_keys(source):
    (valid,) = _events(source)
    assert validate_event(REGISTRY, SOURCE, valid) is None
    (changed,) = _events(source.replace("will_retry", "wi1l_retry"))
    assert "WS_FIELDS response_discarded missing will_retry" in validate_event(REGISTRY, SOURCE, changed)


def test_partial_mappings_are_not_treated_as_complete_envelopes():
    events = _events("""
        payload = {"type": "audio_chunk"}
        payload["speech_id"] = key
        ws.send_json(payload)
        ws.send_json({"type": "audio_done", **dynamic})
        ws.send_json(dict({"type": "audio_done"}, speech_id=key))
        ws.send_json({"type": "audio_chunk"} | metadata)
        ws.send_json({"type": "new_wire_value", **metadata})
    """)
    assert len(events) == 5
    errors = [validate_event(REGISTRY, SOURCE, e) for e in events]
    assert [e.split(" ", 1)[1] for e in errors if e] == ["WS_UNKNOWN_TYPE WsEventType.new_wire_value"]


def test_only_main_dispatch_branches_count_as_action_handlers(tmp_path):
    # Keep both the gate and the read-only path alive while deleting handlers.
    schema = tmp_path / SCHEMA
    types = tmp_path / TYPES
    router = tmp_path / "main_routers/websocket_router.py"
    for path in (schema, types, router):
        path.parent.mkdir(parents=True)
    schema.write_text(dedent("""
        class WsEventType(StrEnum):
            PONG = "pong"
        class WsAction(StrEnum):
            BROWSER_PAIRING = "browser_pairing"
            PING = "ping"
            STREAM_DATA = "stream_data"
            NEW_ACTION = "new_action"
    """), encoding="utf-8")
    types.write_text(render_types(read_registry(schema)), encoding="utf-8")
    source = dedent("""
        def log_request(message):
            if message.get("action") == "new_action":
                record()

        async def websocket_endpoint(websocket):
            while True:
                message = await read()
                if readonly:
                    if message.get("action") == "ping":
                        await websocket.send_json({"type": "pong"})
                    continue
                action = message.get("action")
                if action in ("stream_data", "browser_pairing"):
                    observe()
                if action == "browser_pairing":
                    pair()
                    continue
                if action == "stream_data":
                    stream()
                elif action in ("ping", "new_action"):
                    respond()
                else:
                    reject()
    """)
    router.write_text(source, encoding="utf-8")
    assert check(tmp_path) == []
    for expr, missing in (
        ('action == "browser_pairing"', "browser_pairing"),
        ('action == "stream_data"', "stream_data"),
        ('action in ("ping", "new_action")', "new_action, ping"),
    ):
        router.write_text(source.replace(expr, "False"), encoding="utf-8")
        assert check(tmp_path) == [f"{SCHEMA.as_posix()} WS_UNOBSERVED WsAction: {missing}"]
    router.write_text(source.replace("new_action", "bad_action", 1), encoding="utf-8")
    assert any("WS_UNKNOWN_TYPE WsAction.bad_action" in error for error in check(tmp_path))


def test_action_and_auxiliary_protocols_do_not_grant_chat_event_names():
    action = _events("""
        cmd = message.get("action")
        if cmd in {"ping", "new_action"}:
            await websocket.send_json({"type": "pong"})
    """, path=Path("main_routers/websocket_router.py"))
    assert {(event.protocol, event.name) for event in action} == {
        ("WsAction", "ping"), ("WsAction", "new_action"), ("WsEventType", "pong"),
    }
    for name in ("frame_ack", "credentials", "start_session", "session.update"):
        (wrong,) = _events(f'ws.send_json({{"type": "{name}"}})')
        assert "WS_UNKNOWN_TYPE" in validate_event(REGISTRY, SOURCE, wrong)


@pytest.mark.parametrize("declaration", [
    'A = "a"\n    A = "a"',
    'BAD = "other_name"',
    'TAG = "tag", "type"',
    'TAG = "tag", "field", "field"',
])
def test_invalid_wire_declarations_are_rejected(tmp_path, declaration):
    source = tmp_path / "ws_events.py"
    source.write_text(
        f'class WsEventType(StrEnum):\n    {declaration}\nclass WsAction(StrEnum):\n    B = "b"\n',
        encoding="utf-8",
    )
    ast.parse(source.read_text(encoding="utf-8"))
    with pytest.raises(ValueError):
        read_registry(source)
