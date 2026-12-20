"""Phase-2 pieces around the stack under test: recorded replies, the simulated desktop, the free route, ports, the clock journal.

No stack is started and no product module is imported: where a piece reaches
into the product at run time, it is given stand-in modules here, and a
separate test reads the product's source to see that the names it reaches
for are still there.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import threading
import time
import types

import httpx2 as httpx
import pytest

from tests.fake_clock import patch_module_clock
from tests.nekobox import filelock, paths, records, runctl
from tests.nekobox.clock.sim_clock import SimClock
from tests.nekobox.config import CONTENT_REGIONS, FREE_ROUTES, RunConfigError, load_run_config, parse_run_config
from tests.nekobox.frontend.proactive import ProactiveTimer
from tests.nekobox.stack import desktop, instrument, isolation, process, provision

CHAT_URL = "https://www.example.invalid/text/v1/chat/completions"


# ----------------------------------------------------------- recorded model calls


def _recorded(directory):
    bodies = [json.loads(line) for line in (directory / instrument.LLM_CALLS_FILE).read_bytes().decode("utf-8").splitlines()]
    index = [json.loads(line) for line in (directory / instrument.LLM_CALLS_INDEX_FILE).read_bytes().decode("utf-8").splitlines()]
    return bodies, index


def test_a_model_call_is_recorded_with_its_reply_its_call_type_and_its_simulated_time(tmp_path, monkeypatch):
    # The product's own label for a call, as its token tracker keeps it.
    import contextvars

    label = contextvars.ContextVar("label", default="unknown")
    module = types.ModuleType("utils.token_tracker.call_context")
    module._current_call_type = label
    monkeypatch.setitem(sys.modules, "utils.token_tracker.call_context", module)
    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True, boot=3)
    body = json.dumps({"model": "free-model", "messages": [{"role": "user", "content": "早"}]}).encode()
    label.set("conversation")
    token = tracker.begin("POST", CHAT_URL, body)
    label.set("something later")  # the label is read when the call starts
    tracker.end(token, status=200, reply={"text": "早。", "finish_reason": "stop", "usage": {"prompt_tokens": 7}})
    bodies, index = _recorded(tmp_path)
    call = bodies[0]
    assert call["call_type"] == "conversation" and call["boot"] == 3 and call["status"] == 200
    assert call["request"]["messages"][0]["content"] == "早" and call["response"]["text"] == "早。"
    assert call["sim_time"] == index[0]["sim_time"] and "T" in call["sim_time"]
    assert index[0]["call_type"] == "conversation" and index[0]["reply_chars"] == 2 and index[0]["seq"] == call["seq"]
    # The index says where the body is; reading by number goes straight there.
    raw = (tmp_path / instrument.LLM_CALLS_FILE).read_bytes()
    assert json.loads(raw[index[0]["offset"]: index[0]["offset"] + index[0]["length"]]) == call
    # Usage found in the reply goes to the outbound-call log as before.
    assert tracker.calls_since(0)["calls"][0]["usage"] == {"prompt_tokens": 7}
    assert tracker.calls_since(0)["calls"][0]["call_type"] == "conversation"

    # Without the product's module the label is simply unknown.
    monkeypatch.delitem(sys.modules, "utils.token_tracker.call_context")
    token = tracker.begin("POST", CHAT_URL, body)
    tracker.end(token, error="ConnectError: refused")
    bodies, index = _recorded(tmp_path)
    assert bodies[1]["call_type"] == "unknown" and bodies[1]["response"] is None and bodies[1]["error"].startswith("ConnectError")
    assert index[1]["error"] is True and index[1]["reply_chars"] == 0


def test_an_error_the_provider_sends_inside_a_200_reply_is_a_failed_call(tmp_path):
    # A provider may answer 200 and say what went wrong in the stream itself. Such a call failed,
    # and whoever asks for the failed calls of a run has to be shown it.
    record = tmp_path / "run" / "record"
    record.mkdir(parents=True)
    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(record), record_prompts=True, boot=1)
    body = json.dumps({"model": "free-model", "messages": [{"role": "user", "content": "早"}]}).encode()
    said_no = instrument.reply_from_stream(b'data: {"error": {"message": "upstream failed"}}\n\n')
    assert said_no == {"text": "", "error": {"message": "upstream failed"}}
    for reply in ({"text": "早。", "finish_reason": "stop"}, said_no):
        tracker.end(tracker.begin("POST", CHAT_URL, body), status=200, reply=reply)
    bodies, index = _recorded(record)
    assert [row["error"] for row in index] == [False, True] and [row["status"] for row in index] == [200, 200]
    assert bodies[1]["error"] is None and bodies[1]["response"]["error"] == {"message": "upstream failed"}
    failed = records.llm_calls(tmp_path / "run", only_failed=True)
    assert failed["total"] == 1 and failed["calls"][0]["seq"] == index[1]["seq"]


def test_call_numbers_go_on_from_one_start_of_the_stack_to_the_next(tmp_path):
    body = json.dumps({"model": "m", "messages": []}).encode()
    first = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True, boot=1)
    for _ in range(3):
        first.end(first.begin("POST", CHAT_URL, body), status=200)
    first._prompt_file.close()
    first._index_file.close()
    # The next boot reads the last number on file, whatever base it was handed.
    second = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True, boot=2, seq_base=1)
    second.end(second.begin("POST", CHAT_URL, body), status=200)
    _bodies, index = _recorded(tmp_path)
    assert [(row["boot"], row["seq"]) for row in index] == [(1, 1), (1, 2), (1, 3), (2, 4)]
    # A base ahead of the file (calls that were not model calls) is kept.
    third = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True, boot=3, seq_base=40)
    assert third.begin("GET", "https://www.example.invalid/x") == 41
    assert instrument._last_recorded_seq(str(tmp_path / "absent.jsonl")) == 0
    # Calls are written when they finish: the highest number need not be on the last line.
    out_of_order = tmp_path / "out_of_order.jsonl"
    out_of_order.write_bytes(b'{"seq": 100}\n{"seq": 102}\n{"seq": 101}\n{"seq": 10')
    assert instrument._last_recorded_seq(str(out_of_order)) == 102


def test_a_streamed_reply_is_put_together_from_its_events():
    events = [
        {"choices": [{"delta": {"role": "assistant", "content": ""}}]},
        {"choices": [{"delta": {"content": "哼，"}}]},
        {"choices": [{"delta": {"reasoning_content": "想一下"}}]},
        {"choices": [{"delta": {"content": "又跑了。"}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "look", "arguments": "{\"a\""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 5}},
    ]
    raw = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events) + "data: [DONE]\n\n"
    reply = instrument.reply_from_stream(raw.encode("utf-8"))
    assert reply == {
        "text": "哼，又跑了。", "reasoning": "想一下", "finish_reason": "stop",
        "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        "tool_calls": [{"name": "look", "arguments": "{\"a\": 1}"}],
    }
    assert instrument.reply_from_stream(b"") is None
    assert instrument.reply_from_stream(raw.encode("utf-8"), truncated=True)["capture_truncated"] is True
    # A body that is not an event stream after all: an error object, or plain text.
    assert instrument.reply_from_stream(b'{"error": {"message": "quota"}}') == {"error": {"message": "quota"}}
    assert instrument.reply_from_stream(b"<html>bad gateway</html>") == {"raw": "<html>bad gateway</html>"}


def test_a_plain_reply_is_read_from_its_json():
    data = {"choices": [{"message": {"content": "好的", "tool_calls": [{"id": "c1"}]}, "finish_reason": "tool_calls"}], "usage": {"total_tokens": 9}}
    assert instrument.reply_from_json(data) == {
        "text": "好的", "tool_calls": [{"id": "c1"}], "finish_reason": "tool_calls", "usage": {"total_tokens": 9},
    }
    assert instrument.reply_from_json({"error": "nope"}) == {"error": "nope"}
    assert instrument.reply_from_json([1, 2]) is None and instrument.reply_from_json({}) is None


def _typed_events(events) -> bytes:
    # As the two formats below send them: the kind of each event on a line of its own before its data.
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events
    ).encode("utf-8")


def test_a_streamed_reply_is_read_in_the_other_two_formats_the_product_speaks():
    # The recorder keeps calls to /messages and /responses too. Read as chat completions, every
    # one of their events is passed over, and a full answer is on record as an empty one.
    read = {
        "text": "哼，又跑了。", "reasoning": "想一下", "usage": {"input_tokens": 30, "output_tokens": 9},
        "tool_calls": [{"name": "look", "arguments": "{\"a\": 1}"}],
    }
    # Anthropic messages: the events the product's own client takes its answer from.
    messages = [
        {"type": "message_start", "message": {"role": "assistant", "usage": {"input_tokens": 30, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "想一下"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
        {"type": "ping"},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "哼，"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "又跑了。"}},
        {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "t1", "name": "look", "input": {}}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": "{\"a\""}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": ": 1}"}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 9}},
        {"type": "message_stop"},
    ]
    assert instrument.reply_from_stream(_typed_events(messages)) == {**read, "finish_reason": "tool_use"}
    busy = [{"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}]
    assert instrument.reply_from_stream(_typed_events(busy)) == {"text": "", "error": {"type": "overloaded_error", "message": "busy"}}

    # Responses: the text in deltas, and the whole answer once more in the event that ends it.
    whole = {
        "id": "r1", "status": "completed", "error": None, "usage": {"input_tokens": 30, "output_tokens": 9},
        "output": [
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "想一下"}]},
            {"type": "message", "content": [{"type": "output_text", "text": "哼，又跑了。"}]},
            {"type": "function_call", "name": "look", "arguments": "{\"a\": 1}", "call_id": "c1"},
        ],
    }
    responses = [
        {"type": "response.created", "response": {"id": "r1", "status": "in_progress"}},
        {"type": "response.reasoning_summary_text.delta", "output_index": 0, "delta": "想一下"},
        {"type": "response.output_text.delta", "output_index": 1, "delta": "哼，"},
        {"type": "response.output_text.delta", "output_index": 1, "delta": "又跑了。"},
        {"type": "response.output_item.added", "output_index": 2, "item": {"type": "function_call", "name": "look", "arguments": ""}},
        {"type": "response.function_call_arguments.delta", "output_index": 2, "delta": "{\"a\""},
        {"type": "response.function_call_arguments.delta", "output_index": 2, "delta": ": 1}"},
        {"type": "response.completed", "response": whole},
    ]
    assert instrument.reply_from_stream(_typed_events(responses)) == {**read, "finish_reason": "completed"}
    # Cut off before its last event, what the deltas brought is still there.
    assert instrument.reply_from_stream(_typed_events(responses[:-1]), truncated=True) == {
        "text": "哼，又跑了。", "reasoning": "想一下", "tool_calls": [{"name": "look", "arguments": "{\"a\": 1}"}],
        "capture_truncated": True,
    }
    # The last event alone says as much, and is where the product reads the function calls from.
    assert instrument.reply_from_stream(_typed_events(responses[-1:])) == {**read, "finish_reason": "completed"}
    # Pieces with nothing in them do not stand in for the answer: the last event still fills it in.
    hollow = [
        {"type": "response.output_text.delta", "output_index": 1, "delta": ""},
        {"type": "response.reasoning_summary_text.delta", "output_index": 0, "delta": ""},
        responses[-1],
    ]
    assert instrument.reply_from_stream(_typed_events(hollow)) == {**read, "finish_reason": "completed"}
    failed = [{"type": "response.failed", "response": {"status": "failed", "error": {"code": "server_error", "message": "boom"}}}]
    assert instrument.reply_from_stream(_typed_events(failed)) == {
        "text": "", "finish_reason": "failed", "error": {"code": "server_error", "message": "boom"},
    }
    refused = [{"type": "error", "code": "rate_limit_exceeded", "message": "slow down", "sequence_number": 3}]
    assert instrument.reply_from_stream(_typed_events(refused)) == {
        "text": "", "error": {"code": "rate_limit_exceeded", "message": "slow down"},
    }

    # Events in a format nobody here knows are kept as they came and said to be unread: an answer
    # that could not be read is not on record as an answer that said nothing.
    unread = instrument.reply_from_stream(_typed_events([{"type": "words", "said": "你好"}]))
    assert unread["undecoded"] is True and "你好" in unread["raw"] and unread["text"] == ""
    assert "undecoded" not in instrument.reply_from_stream(_typed_events(messages))
    # What counts is whether an answer, or the end of one, was read; not whether an event looked
    # familiar. A count of tokens beside words nobody could read is still an unread reply ...
    counted = instrument.reply_from_stream(_typed_events([{"type": "words", "said": "你好"}, {"type": "tally", "usage": {"total_tokens": 7}}]))
    assert counted["undecoded"] is True and counted["usage"] == {"total_tokens": 7} and "你好" in counted["raw"]
    # ... and so is a Responses stream that opens as usual and then brings a kind of content not known here,
    opened = {"type": "response.created", "response": {"id": "r2", "status": "in_progress"}}
    spoken = instrument.reply_from_stream(_typed_events([opened, {"type": "response.audio.delta", "delta": "UklGRg=="}]))
    assert spoken["undecoded"] is True and "response.audio.delta" in spoken["raw"]
    # or an Anthropic one that only ever starts.
    only_started = instrument.reply_from_stream(_typed_events(messages[:1] + [{"type": "ping"}]))
    assert only_started["undecoded"] is True and only_started["usage"] == {"input_tokens": 30, "output_tokens": 1}
    # An answer that ended with nothing in it was read all the same, and is not marked.
    nothing_said = [opened, {"type": "response.completed", "response": {"status": "completed", "output": []}}]
    assert instrument.reply_from_stream(_typed_events(nothing_said)) == {"text": "", "finish_reason": "completed"}
    assert instrument.reply_from_stream(_typed_events([{"type": "message_stop"}])) == {"text": ""}
    # An event whose kind is not even a word is passed over like any other that is not known.
    assert instrument.reply_from_stream(_typed_events([{"type": ["text", "delta"], "said": "你好"}]))["undecoded"] is True
    # The same holds for chat completions. A stream opens by naming the role, with no words yet;
    # cut off there, or going on in events nobody here can read, it is no answer read.
    role = {"choices": [{"delta": {"role": "assistant", "content": ""}}]}

    def chat(events) -> bytes:
        return "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events).encode("utf-8")

    for cut_short in ([role], [{"choices": [{"delta": {"role": "assistant"}}]}, {"choices": [{"delta": {"audio": {"data": "UklGRg=="}}}]}]):
        unread = instrument.reply_from_stream(chat(cut_short))
        assert unread["undecoded"] is True and unread["text"] == "" and '"role": "assistant"' in unread["raw"]
    # Ended without a word, it was read; and so is a tool call with no text beside it.
    assert instrument.reply_from_stream(chat([role, {"choices": [{"delta": {}, "finish_reason": "stop"}]}])) == {
        "text": "", "finish_reason": "stop",
    }
    called = instrument.reply_from_stream(chat([role, {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "look"}}]}}]}]))
    assert called == {"text": "", "tool_calls": [{"name": "look", "arguments": ""}]}
    # In the other two formats as well, a piece with nothing in it is no part of an answer.
    opened_only = messages[:1] + [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}]
    assert instrument.reply_from_stream(_typed_events(opened_only))["undecoded"] is True
    assert instrument.reply_from_stream(_typed_events([{"type": "response.output_text.delta", "delta": ""}]))["undecoded"] is True


def test_a_reply_that_cannot_be_read_never_fails_the_call_it_was_read_for(monkeypatch):
    # The reply is put together while the product's own response is being closed. Whatever goes
    # wrong in the reading stays in the record; the close ends as it would have without a recorder.
    capture = instrument._StreamCapture()
    capture.add(b"data: {}\n\n")

    def broken(raw, *, truncated=False):
        raise TypeError("unhashable type: 'list'")

    monkeypatch.setattr(instrument, "reply_from_stream", broken)
    kept = capture.reply()
    assert kept["undecoded"] is True and kept["raw"].startswith("data: {}") and kept["read_error"].startswith("TypeError")


def test_what_is_kept_of_an_unread_reply_is_cut_with_the_mark_the_reader_knows():
    # Cut without a mark, most of a key standing right before the cut would be read out as it is:
    # the reader of the record takes such a piece away only where it sees the mark of a cut.
    from tests.nekobox import mcp_server

    page = ("<html>" + "x" * 1994 + "0123456789").encode("utf-8")
    kept = instrument.reply_from_stream(page)["raw"]
    assert kept == "<html>" + "x" * 1994 + "...<10 more chars>" and mcp_server._CUT_MARKS.search(kept)
    events = _typed_events([{"type": "words", "said": "y" * 3000}])
    unread = instrument.reply_from_stream(events)["raw"]
    assert len(unread) < 2100 and mcp_server._CUT_MARKS.search(unread) and unread.endswith(" more chars>")
    # Short enough to be kept whole: nothing is added.
    assert instrument.reply_from_stream(b"<html>bad gateway</html>") == {"raw": "<html>bad gateway</html>"}


def test_a_plain_reply_is_read_in_the_other_two_formats_the_product_speaks():
    message = {
        "type": "message", "role": "assistant", "stop_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 4},
        "content": [
            {"type": "thinking", "thinking": "想"}, {"type": "text", "text": "好的"},
            {"type": "tool_use", "id": "t1", "name": "look", "input": {"a": 1}},
        ],
    }
    assert instrument.reply_from_json(message) == {
        "text": "好的", "reasoning": "想", "finish_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 4},
        "tool_calls": [{"name": "look", "arguments": "{\"a\": 1}"}],
    }
    response = {
        "object": "response", "status": "completed", "error": None, "usage": {"total_tokens": 9},
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "好的"}, {"type": "refusal", "refusal": "，但不行"}]},
            {"type": "function_call", "name": "look", "arguments": "{}"},
        ],
    }
    assert instrument.reply_from_json(response) == {
        "text": "好的，但不行", "finish_reason": "completed", "usage": {"total_tokens": 9},
        "tool_calls": [{"name": "look", "arguments": "{}"}],
    }
    assert instrument.reply_from_json({"type": "error", "error": {"type": "overloaded_error"}}) == {"error": {"type": "overloaded_error"}}


def test_a_stack_does_not_start_in_a_run_directory_where_another_still_lives(tmp_path, monkeypatch):
    from tests.nekobox.stack import child_main

    # The stack holds a lock of its own for as long as its process lives. The orchestrator's lock
    # says nothing about it: a killed orchestrator lets go at once, its stack winds down after.
    run = tmp_path / "run"
    monkeypatch.setattr(child_main, "_real_sleep", lambda _seconds: None)
    first = child_main._hold_stack(run)
    assert first.held and runctl.stack_holder(run)["pid"] == os.getpid()
    assert runctl.hold_stack(run) is None
    with pytest.raises(SystemExit, match=rf"another stack \(process {os.getpid()}\) is still running"):
        child_main._hold_stack(run)
    # The lock of a stack that has just ended may be a moment behind its process: tried again.
    waits = []
    monkeypatch.setattr(child_main, "_real_sleep", lambda _seconds: (waits.append(1), first.release()))
    second = child_main._hold_stack(run)
    assert second.held and len(waits) == 1
    second.release()
    freed = runctl.hold_stack(run)
    assert freed is not None
    freed.release()

    # With the lock had, the orchestrator that started this stack has to be there still. Killed
    # while the stack was coming up, it may have been followed by another that found the lock
    # free, put the run back and let go; a stack that started now would write into that run.
    with_its_orchestrator = child_main._hold_stack(run, os.getpid())
    assert with_its_orchestrator.held
    with_its_orchestrator.release()
    asked = []
    monkeypatch.setattr(child_main, "_is_there", lambda pid: bool(asked.append(pid)))
    with pytest.raises(SystemExit, match=r"orchestrator that started this stack \(process 424242\) is gone"):
        child_main._hold_stack(run, 424242)
    assert asked == [424242]
    # It let go on its way out: the run directory is free for the stack that belongs there.
    freed = runctl.hold_stack(run)
    assert freed is not None
    freed.release()


def test_a_picture_in_a_recorded_request_becomes_a_one_line_stub():
    picture = "data:image/jpeg;base64," + "A" * 60000
    shortened = instrument._truncate({"messages": [{"content": [{"image_url": {"url": picture}}, {"text": "看这张图"}]}]})
    stub = shortened["messages"][0]["content"][0]["image_url"]["url"]
    assert stub.startswith("<image/jpeg, 60023 base64 chars, sha256 ") and len(stub) < 80
    assert shortened["messages"][0]["content"][1] == {"text": "看这张图"}
    assert instrument._truncate("data:image/png;base64,AAAA") == "data:image/png;base64,AAAA"  # too short to be worth a stub


def _track_http_clients(tracker, monkeypatch):
    import httpx as legacy

    for backend in (httpx, legacy):
        for cls in (backend.AsyncClient, backend.Client):
            monkeypatch.setattr(cls, "send", cls.send)
    instrument._patch_httpx(tracker)


async def test_http_tracker_records_both_http_libraries_once(tmp_path, monkeypatch):
    import httpx as legacy

    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=False)
    _track_http_clients(tracker, monkeypatch)
    expected = []
    for backend in (httpx, legacy):
        url = f"https://example.invalid/{backend.__name__}"
        transport = backend.MockTransport(lambda request: backend.Response(200))
        async with backend.AsyncClient(transport=transport) as client:
            await client.get(url + "/async")
        with backend.Client(transport=transport) as client:
            client.get(url + "/sync")
        expected.extend([f"/{backend.__name__}/async", f"/{backend.__name__}/sync"])
    assert [call["path"] for call in tracker.calls_since(0)["calls"]] == expected
    assert tracker.busy_reason() == ""


async def test_the_caller_reads_a_streamed_body_unchanged_while_a_copy_is_recorded(tmp_path, monkeypatch):
    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True)
    _track_http_clients(tracker, monkeypatch)
    chunks = [b'data: {"choices": [{"delta": {"content": "A"}}]}\n\n', b'data: {"choices": [{"delta": {"content": "B"}}]}\n\n', b"data: [DONE]\n\n"]

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in chunks:
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())

    payload = {"model": "free-model", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        request = client.build_request("POST", CHAT_URL, json=payload)
        response = await client.send(request, stream=True)
        assert tracker.busy_reason() == "http"  # in flight until the body is closed
        read = b"".join([chunk async for chunk in response.aiter_bytes()])
        await response.aclose()
    assert read == b"".join(chunks) and tracker.busy_reason() == ""
    bodies, index = _recorded(tmp_path)
    assert bodies[0]["response"] == {"text": "AB"} and bodies[0]["stream"] is True and index[0]["reply_chars"] == 2

    # A plain JSON reply is recorded as well, and a call that is not a model call is not.
    def plain(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(plain)) as client:
        await client.post(CHAT_URL, json={"model": "free-mini-model", "messages": []})
        await client.get("https://www.example.invalid/search?q=x")
    bodies, _index = _recorded(tmp_path)
    assert len(bodies) == 2 and bodies[1]["response"] == {"text": "ok", "finish_reason": "stop"}
    assert len(tracker.calls_since(0)["calls"]) == 3


async def test_a_reply_read_in_chunks_larger_than_itself_is_recorded_whole(tmp_path, monkeypatch):
    # HTTPX closes a response when its raw stream runs out, and only then hands over what its
    # chunker still holds: all of the body, when the caller asked for chunks larger than it. A
    # reply put on record at that close would be empty. The call is ended when the reader is through.
    record = tmp_path / "run" / "record"
    record.mkdir(parents=True)
    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(record), record_prompts=True)
    _track_http_clients(tracker, monkeypatch)
    chunks = [b'data: {"choices": [{"delta": {"content": "A"}}]}\n\n', b'data: {"choices": [{"delta": {"content": "B"}}]}\n\n', b"data: [DONE]\n\n"]
    payload = {"model": "free-model", "stream": True, "messages": [{"role": "user", "content": "hi"}]}

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in chunks:
                yield chunk

    class SyncBody(httpx.SyncByteStream):
        def __iter__(self):
            yield from chunks

    def answer(body):
        return httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body()))

    async with httpx.AsyncClient(transport=answer(Body)) as client:
        for size in (None, 4096):
            response = await client.send(client.build_request("POST", CHAT_URL, json=payload), stream=True)
            assert b"".join([chunk async for chunk in response.aiter_bytes(size)]) == b"".join(chunks)
            # Read to its end, the call is over: nothing waits for a close the caller may be late with.
            assert tracker.busy_reason() == ""
            await response.aclose()
        response = await client.send(client.build_request("POST", CHAT_URL, json=payload), stream=True)
        assert len([line async for line in response.aiter_lines()]) == 6
        await response.aclose()
    with httpx.Client(transport=answer(SyncBody)) as client:
        for size in (None, 4096):
            response = client.send(client.build_request("POST", CHAT_URL, json=payload), stream=True)
            assert b"".join(response.iter_bytes(size)) == b"".join(chunks)
            assert tracker.busy_reason() == ""
            response.close()
    bodies, index = _recorded(record)
    assert [body["response"] for body in bodies] == [{"text": "AB"}] * 5
    assert [row["reply_chars"] for row in index] == [2] * 5 and len(tracker.calls_since(0)["calls"]) == 5


async def test_a_body_that_breaks_off_while_it_is_read_is_a_failed_call(tmp_path, monkeypatch):
    # The provider answers 200 and the body then breaks off: a read that timed out, a connection
    # that was reset. The caller gets the exception as it would without a recorder. The record
    # keeps it too, or the words that came before the break would read as a whole, good answer.
    record = tmp_path / "run" / "record"
    record.mkdir(parents=True)
    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(record), record_prompts=True)
    _track_http_clients(tracker, monkeypatch)
    first = b'data: {"choices": [{"delta": {"content": "A"}}]}\n\n'
    payload = {"model": "free-model", "stream": True, "messages": [{"role": "user", "content": "hi"}]}

    class TimesOut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield first
            raise httpx.ReadTimeout("the read timed out")

    class Whole(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield first
            yield b'data: {"choices": [{"delta": {"content": "B"}, "finish_reason": "stop"}]}\n\n'

    class IsReset(httpx.SyncByteStream):
        def __iter__(self):
            yield first
            raise httpx.ReadError("connection reset by peer")

    bodies_to_send = [TimesOut(), Whole()]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=bodies_to_send.pop(0)))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.send(client.build_request("POST", CHAT_URL, json=payload), stream=True)
        with pytest.raises(httpx.ReadTimeout):
            [chunk async for chunk in response.aiter_bytes()]
        await response.aclose()
        # A caller that stops reading before the end did not fail: nothing broke off.
        response = await client.send(client.build_request("POST", CHAT_URL, json=payload), stream=True)
        async for _chunk in response.aiter_bytes():
            break
        await response.aclose()
    reset = httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=IsReset()))
    with httpx.Client(transport=reset) as client:
        response = client.send(client.build_request("POST", CHAT_URL, json=payload), stream=True)
        with pytest.raises(httpx.ReadError):
            list(response.iter_bytes())
        response.close()
    bodies, index = _recorded(record)
    assert [body["status"] for body in bodies] == [200, 200, 200]
    assert bodies[0]["error"].startswith("ReadTimeout: the read timed out") and bodies[0]["response"]["text"] == "A"
    assert bodies[1]["error"] is None and bodies[1]["response"]["text"] == "A"
    assert bodies[2]["error"].startswith("ReadError: connection reset") and bodies[2]["response"]["text"] == "A"
    assert [row["error"] for row in index] == [True, False, True]
    failed = records.llm_calls(tmp_path / "run", only_failed=True)
    assert [call["seq"] for call in failed["calls"]] == [index[0]["seq"], index[2]["seq"]]


# ------------------------------------------------------------- simulated desktop


def test_the_simulated_desktop_answers_like_the_probes_it_replaces(tmp_path):
    sim = desktop.SimDesktop()
    assert sim.active_window_title() is None and sim.read_signals()[2:] == (None, None)
    with pytest.raises(RuntimeError, match="shows no picture"):
        sim.capture_screenshot()
    from PIL import Image

    picture = tmp_path / "screen.jpg"
    Image.new("RGB", (64, 36), (10, 120, 60)).save(picture, format="JPEG")
    sim.update({
        "window_title": "一个很长很长很长很长很长很长很长很长很长很长很长的窗口标题 - 浏览器", "process_name": "chrome.exe",
        "screenshot_path": str(picture), "gpu_utilization": 72.0, "attended": True, "touch": True,
    })
    idle, cpu, title, name = sim.read_signals()
    assert idle <= desktop.ATTENDED_IDLE_SECONDS and cpu == desktop.DEFAULT_CPU_PERCENT and name == "chrome.exe"
    # The product's own shapes: thirty characters and an ellipsis, or both forms on request.
    short = sim.active_window_title()
    assert short == title[:30] + "..." and sim.active_window_title(include_raw=True) == {"sanitized": short, "raw": title}
    assert sim.capture_screenshot().size == (64, 36)
    # Once she is away the idle time is the time since her last input.
    sim.last_input_epoch -= 900.0
    assert sim.idle_seconds() <= desktop.ATTENDED_IDLE_SECONDS
    sim.update({"attended": False})
    assert 899.0 <= sim.idle_seconds() <= 905.0
    sim.update({"window_title": None, "process_name": None, "screenshot_path": None, "gpu_utilization": None})
    assert sim.active_window_title() is None and sim.snapshot()["reads"] == 2
    with pytest.raises(ValueError, match="unknown desktop fields"):
        sim.update({"wallpaper": "x"})


def _fake_product(monkeypatch):
    """Stand-in modules where :func:`desktop.install` reaches into the product."""

    def module(name, **attributes):
        made = types.ModuleType(name)
        for key, value in attributes.items():
            setattr(made, key, value)
        monkeypatch.setitem(sys.modules, name, made)
        return made

    class Collector:
        def __init__(self):
            self._os_signals_available = False
            self.read = "the real machine"

        def _sync_read_all(self):
            return (1.0, 99.0, "REAL WINDOW", "real.exe")

        def _read_gpu_utilization(self):
            return 5.0

    def get_system_inactive_reason(*, voice_session_active=False):
        return "display_off"

    def get_active_window_title(include_raw=False):
        return "REAL WINDOW"

    def capture_desktop_screenshot(**_kwargs):
        return "REAL SCREEN"

    signals = module("main_logic.activity.system_signals", SystemSignalCollector=Collector, _singleton=None)
    presence = module("main_logic.activity.system_presence", get_system_inactive_reason=get_system_inactive_reason)
    module("main_logic.activity", system_signals=signals, system_presence=presence)
    module("main_logic", activity=sys.modules["main_logic.activity"])
    capture = module("utils.desktop_capture", capture_desktop_screenshot=capture_desktop_screenshot)
    context = module("utils.web_scraper.window_context", get_active_window_title=get_active_window_title)
    module("utils.web_scraper", window_context=context, get_active_window_title=get_active_window_title)
    module("utils", desktop_capture=capture, web_scraper=sys.modules["utils.web_scraper"])
    # Modules that took a copy of the function with ``from ... import``.
    router = module("main_routers.system_router.proactive_chat_flow", get_system_inactive_reason=get_system_inactive_reason)
    proactive = module("main_logic.core.proactive", capture_desktop_screenshot=capture_desktop_screenshot)
    return Collector, router, proactive, context


def test_installing_the_desktop_replaces_every_copy_of_every_probe(monkeypatch):
    collector_class, router, proactive, context = _fake_product(monkeypatch)
    sim = desktop.SimDesktop()
    sim.update({"window_title": "Stardew Valley", "process_name": "Stardew Valley.exe", "attended": True, "touch": True})
    replaced = desktop.install(sim)
    collector = collector_class()
    assert collector._os_signals_available is True
    assert collector._sync_read_all()[2:] == ("Stardew Valley", "Stardew Valley.exe") and collector._read_gpu_utilization() is None
    # The copies other modules hold are replaced too, not only the definitions.
    assert router.get_system_inactive_reason(voice_session_active=True) is None
    assert sys.modules["utils.web_scraper"].get_active_window_title() == "Stardew Valley"
    assert context.get_active_window_title(include_raw=True)["raw"] == "Stardew Valley"
    with pytest.raises(RuntimeError, match="shows no picture"):
        proactive.capture_desktop_screenshot()
    assert "main_routers.system_router.proactive_chat_flow.get_system_inactive_reason" in replaced
    assert "main_logic.core.proactive.capture_desktop_screenshot" in replaced


def test_a_probe_that_is_no_longer_there_stops_the_stack_instead_of_reading_the_real_machine(monkeypatch):
    _fake_product(monkeypatch)
    # The product renamed one of them: nothing in the process is that function any more.
    original = sys.modules["utils.web_scraper.window_context"].get_active_window_title

    def get_foreground_title(include_raw=False):
        return "REAL WINDOW"

    sys.modules["utils.web_scraper.window_context"].get_active_window_title = get_foreground_title
    for name in ("utils.web_scraper",):
        sys.modules[name].get_active_window_title = get_foreground_title
    assert desktop.replace_everywhere(original, lambda: None) == []
    # The other probes are found and replaced as ever. Only the window title's is nowhere to
    # be replaced, and the error has to be about that one: an install that forgot to look at
    # this probe would not be excused by another one failing.
    real_replace = desktop.replace_everywhere
    asked: list[str] = []

    def replace_everywhere(found, replacement):
        asked.append(getattr(found, "__name__", "?"))
        return [] if found is get_foreground_title else real_replace(found, replacement)

    monkeypatch.setattr(desktop, "replace_everywhere", replace_everywhere)
    with pytest.raises(RuntimeError, match="get_active_window_title was not found .* not in place"):
        desktop.install(desktop.SimDesktop())
    # The probe before it was dealt with for real, and the one after it was never reached.
    assert asked == ["get_system_inactive_reason", "get_foreground_title"]


#: A file shaped like the product's: names bound at module scope, in a try block, in a function, in a class.
PRODUCT_LIKE_SOURCE = chr(10).join([
    'import os',
    'try:',
    '    from somewhere import imported_hook',
    'except ImportError:',
    '    imported_hook = None',
    'FLAG: bool = False',
    'DECLARED_ONLY: bool',
    'def module_hook():',
    '    def nested():',
    '        pass',
    'class Collector:',
    '    def method_hook(self):',
    '        pass',
    '',
])


def _module_scope(tree: ast.Module):
    """The statements at module scope: the module's own, and those of the if/try/with blocks directly in it."""
    pending = list(tree.body)
    while pending:
        node = pending.pop(0)
        yield node
        if isinstance(node, (ast.If, ast.Try, ast.With)):
            for field in ("body", "orelse", "finalbody"):
                pending.extend(getattr(node, field, []))
            for handler in getattr(node, "handlers", []):
                pending.extend(handler.body)


def _bound(statements) -> set[str]:
    """The names these statements define: functions, classes, imports, assignments."""
    names: set[str] = set()
    for node in statements:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            # With a value only: "FLAG: bool" alone declares, it creates no attribute to reach for.
            names.add(node.target.id)
    return names


def _defines(relative: str, *names: str) -> set[str]:
    """Which of ``names`` the product file at ``relative`` defines where the sandbox reaches for them.

    A plain name has to be bound at module scope; ``Class.member`` has to be
    in the body of that class. A method that became a function of the module
    (or the other way round) is a rename as far as the sandbox is concerned:
    it replaces the one, and the product would call the other.
    """
    tree = ast.parse((paths.PROJECT_ROOT / relative).read_bytes().decode("utf-8"))
    module = list(_module_scope(tree))
    at_module_scope = _bound(module)
    classes = {node.name: node for node in module if isinstance(node, ast.ClassDef)}
    found = set()
    for name in names:
        owner, _, member = name.partition(".")
        if not member:
            if name in at_module_scope:
                found.add(name)
        elif owner in classes and member in _bound(classes[owner].body):
            found.add(name)
    return found


def test_a_hook_is_looked_for_where_it_is_bound_not_just_by_its_name(tmp_path, monkeypatch):
    source = PRODUCT_LIKE_SOURCE
    (tmp_path / "product.py").write_bytes(source.encode("utf-8"))
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    wanted = ("module_hook", "imported_hook", "FLAG", "Collector", "Collector.method_hook")
    assert _defines("product.py", *wanted) == set(wanted)
    # The same names in another place are not what the sandbox replaces.
    assert _defines("product.py", "method_hook", "nested", "Collector.module_hook", "Missing.method_hook") == set()
    # Neither is a name that is only declared: nothing is there at run time.
    assert _defines("product.py", "DECLARED_ONLY") == set()


def test_the_product_still_has_what_the_sandbox_replaces_at_run_time():
    """Fails when the product renames a hook; then ``stack/desktop.py`` or ``stack/isolation.py`` has to follow."""
    expected = {
        "main_logic/activity/system_signals.py": (
            "SystemSignalCollector", "SystemSignalCollector._sync_read_all", "SystemSignalCollector._read_gpu_utilization",
        ),
        "main_logic/activity/system_presence.py": ("get_system_inactive_reason",),
        "utils/web_scraper/window_context.py": ("get_active_window_title",),
        "utils/desktop_capture.py": ("capture_desktop_screenshot",),
        "config/application.py": (isolation.FREE_ROUTE_OVERRIDE,),
        "utils/config_manager/core_config.py": (isolation.FREE_ROUTE_OVERRIDE, "CoreConfigMixin._check_non_mainland"),
        "utils/token_tracker/call_context.py": ("_current_call_type",),
    }
    for relative, names in expected.items():
        assert _defines(relative, *names) == set(names), relative
    # The content-region switch is an environment variable the product reads itself.
    assert process.CONTENT_REGION_ENV in (paths.PROJECT_ROOT / "utils" / "language_utils.py").read_bytes().decode("utf-8")


# ------------------------------------------------------------------ free route


def test_the_free_route_is_forced_in_every_module_that_holds_a_copy(monkeypatch):
    def module(name, **attributes):
        made = types.ModuleType(name)
        for key, value in attributes.items():
            setattr(made, key, value)
        monkeypatch.setitem(sys.modules, name, made)
        return made

    application = module("config.application", GEOIP_FORCE_NON_MAINLAND=None)
    config = module("config", application=application, GEOIP_FORCE_NON_MAINLAND=None)
    core = module("utils.config_manager.core_config", GEOIP_FORCE_NON_MAINLAND=None)
    manager = module("utils.config_manager", core_config=core, GEOIP_FORCE_NON_MAINLAND=None)
    module("utils", config_manager=manager)
    assert isolation.force_free_route(None) == []
    assert core.GEOIP_FORCE_NON_MAINLAND is None  # "auto" leaves the product to decide
    changed = isolation.force_free_route(False)
    assert len(changed) == 4 and "utils.config_manager.core_config.GEOIP_FORCE_NON_MAINLAND" in changed
    assert (application.GEOIP_FORCE_NON_MAINLAND, config.GEOIP_FORCE_NON_MAINLAND, core.GEOIP_FORCE_NON_MAINLAND) == (False, False, False)
    isolation.force_free_route(True)
    assert core.GEOIP_FORCE_NON_MAINLAND is True and manager.GEOIP_FORCE_NON_MAINLAND is True
    # The module that decides lost the name: refuse, rather than quietly detect.
    del core.GEOIP_FORCE_NON_MAINLAND
    with pytest.raises(RuntimeError, match="cannot be forced"):
        isolation.force_free_route(False)


def test_the_route_and_the_content_region_are_run_configuration():
    assert FREE_ROUTES == {"auto": None, "mainland": False, "overseas": True}
    assert CONTENT_REGIONS == {"auto": None, "china": True, "other": False}
    for name in ("one_day", "eighteen_days"):
        config = load_run_config(name)
        assert (config.neko.free_route, config.neko.content_region) == ("mainland", "china"), name
    raw = {"name": "x", "start": "2027-03-01T07:30:00"}
    assert parse_run_config(raw).neko.free_route == "auto" and parse_run_config(raw).neko.content_region == "auto"
    with pytest.raises(RunConfigError, match="free_route"):
        parse_run_config({**raw, "neko": {"free_route": "domestic"}})
    with pytest.raises(RunConfigError, match="content_region"):
        parse_run_config({**raw, "neko": {"content_region": "cn"}})
    with pytest.raises(RunConfigError, match="away_days"):
        parse_run_config({**raw, "days": 3, "app_closed": {"away_days": [1]}})
    with pytest.raises(RunConfigError, match="max_requests_per_linger"):
        parse_run_config({**raw, "proactive": {"max_requests_per_linger": -1}})
    with pytest.raises(RunConfigError, match="wait lists"):
        parse_run_config({**raw, "resilience": {"no_reply_waits": []}})
    # A section may carry a note for the reader, like the file itself; any other unknown key is a mistake.
    assert parse_run_config({**raw, "proactive": {"_note": "为什么是这个数", "max_requests_per_linger": 12}}).proactive.max_requests_per_linger == 12
    with pytest.raises(RunConfigError, match="unknown key 'max_requests'"):
        parse_run_config({**raw, "proactive": {"max_requests": 12}})
    # Every stay of a window has an insurance of 40 requests (the sandbox's own stop comes long before);
    # the page's pace, with no cap at all, has to be asked for with a 0.
    assert load_run_config("eighteen_days").proactive.max_requests_per_linger == load_run_config("one_day").proactive.max_requests_per_linger == 40
    assert parse_run_config(raw).proactive.max_requests_per_linger == 40
    assert parse_run_config({**raw, "proactive": {"max_requests_per_linger": 0}}).proactive.max_requests_per_linger == 0
    # What a run writes down of its configuration reads back as the same configuration.
    shipped = load_run_config("eighteen_days")
    record = json.loads(json.dumps(shipped.to_record()))
    record.pop("source_path")
    again = parse_run_config(record)
    assert again.app_closed == shipped.app_closed and again.routine == shipped.routine and again.resilience == shipped.resilience


def test_the_childs_environment_carries_the_content_region_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_TEST_REAL_DATA_ROOTS", os.pathsep.join([str(tmp_path / "real")]))
    monkeypatch.setenv(process.CONTENT_REGION_ENV, "0")  # whatever the caller's shell says
    layout = provision.run_paths(tmp_path / "run")
    ports = load_run_config("one_day").ports.plan()
    from tests import real_data_write_guard

    monkeypatch.setattr(real_data_write_guard.core, "carry_into", lambda env: env)
    china = process.build_child_env(layout, ports, language="zh-CN", instance_id="i", china_region=True)
    other = process.build_child_env(layout, ports, language="zh-CN", instance_id="i", china_region=False)
    auto = process.build_child_env(layout, ports, language="zh-CN", instance_id="i", china_region=None)
    assert (china[process.CONTENT_REGION_ENV], other[process.CONTENT_REGION_ENV]) == ("1", "0")
    assert process.CONTENT_REGION_ENV not in auto  # left to the product, not to the caller's shell


# ----------------------------------------------------------------------- ports


def test_two_runs_started_together_do_not_get_the_same_ports(tmp_path, monkeypatch):
    # Which ports of this machine happen to be taken is not what is asked here.
    monkeypatch.setattr(process, "port_is_free", lambda port: 0 < port < 65536)
    plan_for = load_run_config("one_day").ports.plan
    first_plan, first = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    second_plan, second = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    assert first_plan["main"] == 39011 and second_plan["main"] == 39111
    # Every port of the plan is held, each under its own name.
    assert sorted(path.name for path in first.paths) == sorted(f"{port}.lock" for port in set(first_plan.values()))
    assert all(filelock.read_note(path)["pid"] == os.getpid() for path in first.paths)
    first.release()
    third_plan, third = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    assert third_plan["main"] == 39011
    for reservation in (second, third):
        reservation.release()
    third.release()  # releasing twice is harmless
    # What a run that is over leaves behind is files, not a hold: the block is free.
    assert (tmp_path / "39011.lock").is_file()
    plan, reservation = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    assert plan["main"] == 39011
    reservation.release()
    # A block whose ports something else is using is passed over, and not kept reserved.
    monkeypatch.setattr(process, "port_is_free", lambda port: not 39000 <= port < 39100)
    plan, reservation = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    assert plan["main"] == 39111
    passed_over = filelock.try_hold(tmp_path / "39011.lock")
    assert passed_over is not None
    passed_over.release()
    reservation.release()
    # Two bases a few numbers apart give plans that share ports. The second run does not get
    # a plan with a port the first one holds, though the first one's application may be closed
    # at that moment and all its ports free for the asking.
    monkeypatch.setattr(process, "port_is_free", lambda port: 0 < port < 65536)
    one_plan, one = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    shared = set(one_plan.values()) & set(plan_for(39001).values())
    assert shared, "the two plans are expected to overlap"
    other_plan, other = process.reserve_ports(plan_for, 39001, lock_dir=tmp_path)
    assert not set(one_plan.values()) & set(other_plan.values()) and other_plan["main"] == 39112
    # A port held by someone makes the whole plan unavailable, and none of its other ports stays held.
    third_plan, third_one = process.reserve_ports(plan_for, 39000, lock_dir=tmp_path)
    assert third_plan["main"] == 39211
    for reservation in (one, other, third_one):
        reservation.release()
    again_plan, again = process.reserve_ports(plan_for, 39001, lock_dir=tmp_path)
    assert again_plan["main"] == 39012
    again.release()
    monkeypatch.setattr(process, "port_is_free", lambda port: 0 < port < 65536)
    with pytest.raises(process.StackError, match="no free port block"):
        process.reserve_ports(plan_for, 70000, attempts=1, lock_dir=tmp_path)


def test_port_blocks_reserved_at_the_same_moment_are_all_different(tmp_path, monkeypatch):
    monkeypatch.setattr(process, "port_is_free", lambda port: 0 < port < 65536)
    plan_for = load_run_config("one_day").ports.plan
    together = threading.Barrier(6)
    taken: list = []

    def take() -> None:
        together.wait(timeout=10)
        taken.append(process.reserve_ports(plan_for, 39000, lock_dir=tmp_path))

    threads = [threading.Thread(target=take) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    try:
        assert sorted(plan["main"] for plan, _reservation in taken) == [39011 + 100 * number for number in range(6)]
    finally:
        for _plan, reservation in taken:
            reservation.release()


async def test_a_stack_that_would_not_die_is_not_forgotten(monkeypatch):
    class WillNotDie:
        pid = 4242
        returncode = None
        killed = 0

        def poll(self):
            return None

        def kill(self):
            self.killed += 1

    ticks = iter(range(0, 10_000, 5))
    patch_module_clock(monkeypatch, process, monotonic=lambda: next(ticks))
    stack = object.__new__(process.StackProcess)
    stack.process, stack._log_handle = WillNotDie(), None
    with pytest.raises(process.StackError, match="still running 15 s after it was killed"):
        await stack.kill()
    # The handle is kept: the stack still counts as there, and a second one is not started over it.
    assert stack.process is not None and stack.process.killed == 1

    class Dies(WillNotDie):
        def poll(self):
            return -9 if self.killed else None

        @property
        def returncode(self):
            return -9 if self.killed else None

    stack.process = Dies()
    assert await stack.kill() == -9 and stack.process is None


# ------------------------------------------------------------------ file locks


def _first_line(child: subprocess.Popen, *, within: float = 60.0) -> str:
    """The first line a child prints; empty when it prints none in time (stuck while starting, say)."""
    lines: list[str] = []
    reader = threading.Thread(target=lambda: lines.append(child.stdout.readline()), daemon=True)
    reader.start()
    reader.join(within)
    return lines[0].strip() if lines else ""


def test_a_lock_goes_to_one_holder_and_is_free_again_when_that_holder_is_gone(tmp_path):
    path = tmp_path / "locks" / "one.lock"
    first = filelock.try_hold(path, note={"who": "first"})
    assert first is not None and first.held and filelock.read_note(path) == {"who": "first"}
    # Refused, in this process as in any other, and the one refused writes nothing.
    assert filelock.try_hold(path, note={"who": "second"}) is None
    assert filelock.read_note(path) == {"who": "first"}
    first.release()
    first.release()
    assert not first.held
    # A holder that is killed gives nothing up itself. The lock is free all the same.
    code = (
        "import sys, time; from pathlib import Path; from tests.nekobox import filelock; "
        "lock = filelock.try_hold(Path(sys.argv[1]), note={'who': 'child'}); "
        "print('held' if lock else 'refused', flush=True); time.sleep(120)"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True, cwd=str(paths.PROJECT_ROOT)
    )
    try:
        assert _first_line(child) == "held"
        assert filelock.try_hold(path) is None and filelock.read_note(path) == {"who": "child"}
    finally:
        child.kill()
        child.wait(timeout=20)
        child.stdout.close()
    lock = None
    for _attempt in range(100):  # the operating system lets go of it a moment after the process
        lock = filelock.try_hold(path, note={"who": "after"})
        if lock is not None:
            break
        time.sleep(0.05)
    assert lock is not None and filelock.read_note(path) == {"who": "after"}
    lock.release()
    assert filelock.read_note(tmp_path / "absent.lock") == {}


def test_a_run_directory_has_one_orchestrator_at_a_time(tmp_path):
    run = tmp_path / "run"
    mine = runctl.hold_run(run)
    assert mine is not None and filelock.read_note(runctl.control_dir(run) / runctl.OWNER_LOCK_FILE)["pid"] == os.getpid()
    assert runctl.hold_run(run) is None
    mine.release()
    again = runctl.hold_run(run)
    assert again is not None
    again.release()


def test_an_orchestrator_this_process_started_is_seen_to_have_ended(tmp_path, monkeypatch):
    import psutil

    # What a parent sees of a child it has not collected yet: the pid still answers.
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)

    class Looks:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def status(self) -> str:
            return states.get(self.pid, psutil.STATUS_RUNNING)

        def exe(self) -> str:
            return "/usr/bin/python3.11"

        def name(self) -> str:
            return "python3.11"

    states: dict[int, str] = {}
    monkeypatch.setattr(psutil, "Process", Looks)
    monkeypatch.setattr(runctl, "_children", {})
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    runctl._children[child.pid] = child
    child.wait(timeout=30)
    run = tmp_path / "run"
    runctl.write_progress(run, {"state": "running", "pid": child.pid})
    assert runctl.read_progress(run)["state"] == "died" and child.pid not in runctl._children
    # Somebody else's child that has ended and was not collected is not at work either.
    runctl.write_progress(run, {"state": "running", "pid": 424242})
    assert runctl.read_progress(run)["state"] == "running"
    states[424242] = psutil.STATUS_ZOMBIE
    assert runctl.read_progress(run)["state"] == "died"


# --------------------------------------------------------------- clock journal


def test_shifts_of_an_earlier_start_of_the_stack_are_read_from_the_journal(tmp_path):
    journal = tmp_path / "record" / "clock_journal.txt"
    journal.parent.mkdir()
    # Boot 1: a shift of 1000 s from real time 100, 5000 s from 200. Then a line that cannot be read.
    journal.write_bytes(b"100.000 1000.000\n200.000 5000.000\ngarbage\n150.000 7.000\n")
    clock = SimClock()
    assert clock.attach_journal(journal) == 2  # the unreadable and the out-of-order line are left out
    clock._install_real = 10_000.0  # this boot began at real time 10000 ...
    clock._base_shift = 90_000.0    # ... with a shift of 90000 s
    clock._journal_pending.clear()
    # A file stamped while boot 1 ran is dated with boot 1's shift of that moment.
    assert clock.sim_time_of_real(150.0) == 1150.0 and clock.sim_time_of_real(250.0) == 5250.0
    assert clock.sim_time_of_real(50.0) == 1050.0      # before the first entry: the first shift
    assert clock.sim_time_of_real(10_500.0) == 100_500.0  # stamped by this boot
    # This boot's own shifts go to the same file, for the boot after it.
    clock._note_shift(10_000.0, 90_000.0)
    clock._note_shift(10_600.0, 93_600.0)
    clock.flush_journal()
    clock.flush_journal()  # nothing pending: nothing written
    lines = journal.read_bytes().decode("ascii").splitlines()
    assert lines[-2:] == ["10000.0 90000.0", "10600.0 93600.0"] and len(lines) == 6
    later = SimClock()
    assert later.attach_journal(journal) == 4
    # A boundary is written with all its digits. Rounded to milliseconds, a file stamped a
    # fraction of a millisecond before a jump would be dated with the shift after it.
    precise = tmp_path / "record" / "precise_journal.txt"
    writer = SimClock()
    writer.attach_journal(precise)
    writer._note_shift(100.0, 1000.0)
    writer._note_shift(100.0004, 90_000.0)
    writer.flush_journal()
    reader = SimClock()
    assert reader.attach_journal(precise) == 2
    reader._install_real = 10_000.0
    reader._base_shift = 0.0
    assert reader.sim_time_of_real(100.0001) == pytest.approx(1100.0001)
    assert reader.sim_time_of_real(100.0005) == pytest.approx(90_100.0005)
    with pytest.raises(RuntimeError, match="before installing"):
        clock.installed = True
        clock.attach_journal(journal)


# --------------------------------------------------------------- proactive timer


def test_the_proactive_timer_goes_to_a_fixed_interval_when_the_backend_says_so():
    import random

    timer = ProactiveTimer(15.0, random.Random(3))
    timer.next_delay()
    for _ in range(5):
        timer.request_sent(status=200, reason_code="CHAT_DELIVERED")
    assert timer.level == 5 and timer.fixed_mode is False
    # Only a real boolean changes the mode; a missing field leaves it as it was.
    timer.request_sent(status=200, reason_code="CHAT_DELIVERED", next_schedule_fixed_mode="true")
    assert timer.fixed_mode is False and timer.level == 6
    assert timer.request_sent(status=200, reason_code="CHAT_DELIVERED", next_schedule_fixed_mode=True) is False
    assert timer.fixed_mode is True
    assert timer.next_delay() == 15.0 and timer.next_delay() == 15.0 and timer.level == 0  # no jitter, no back-off
    timer.request_sent(status=200, reason_code="PASS_RESTRICTED_SCREEN_ONLY")
    assert timer.fixed_mode is True and timer.level == 0
    timer.request_sent(status=200, reason_code="CHAT_DELIVERED", next_schedule_fixed_mode=False)
    assert timer.fixed_mode is False and timer.level == 1
    assert timer.next_delay() != 15.0


# ------------------------------------------------------------ run control files


def test_progress_and_flags_are_plain_files_in_the_run_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(tmp_path))
    run = tmp_path / "runs" / "night-20261204-010101"
    (run / "record").mkdir(parents=True)
    assert runctl.read_progress(run)["state"] == "unknown"
    runctl.write_progress(run, {"state": "running", "pid": os.getpid(), "sim_day": 3})
    assert runctl.read_progress(run)["state"] == "running" and runctl.read_progress(run)["flags"] == []
    runctl.set_flag(run, "pause", note="lunch")
    assert runctl.flag_is_set(run, "pause") and runctl.read_progress(run)["flags"] == ["pause"]
    assert runctl.clear_flag(run, "pause") is True and runctl.clear_flag(run, "pause") is False
    with pytest.raises(runctl.RunControlError, match="unknown control flag"):
        runctl.set_flag(run, "explode")
    assert runctl.resolve_run_dir("night") == run and runctl.resolve_run_dir(run.name) == run
    (tmp_path / "runs" / "night-20261205-020202" / "record").mkdir(parents=True)
    with pytest.raises(runctl.RunControlError, match="matches 2 runs"):
        runctl.resolve_run_dir("night")
    with pytest.raises(runctl.RunControlError, match="no run named"):
        runctl.resolve_run_dir("day")
    for bad in ("", "../x", "a/b", "a\\b"):
        with pytest.raises(runctl.RunControlError, match="not a run name"):
            runctl.resolve_run_dir(bad)
    assert [item.name for item in runctl.list_run_dirs()] == ["night-20261204-010101", "night-20261205-020202"]
    # A summary without a progress file is a run from before progress files: finished.
    (run / "record" / "progress.json").unlink()
    (run / "record" / "summary.json").write_bytes(b"{}")
    assert runctl.read_progress(run)["state"] == "finished"


def test_days_roll_over_at_four_in_the_morning(tmp_path):
    import datetime as dt

    start = dt.datetime(2027, 3, 1, 7, 30)
    assert records.day_of("2027-03-01T07:30:00", start) == 1 and records.day_of("2027-03-02T03:59:59", start) == 1
    assert records.day_of("2027-03-02T04:00:00", start) == 2 and records.day_of("2027-03-18 23:00:00", start) == 18
    # A line a run was cut off in is skipped, not fatal.
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"event": "a"}\n{"event": "b"\n\n[1, 2]\n{"event": "c"}\n')
    assert [row["event"] for row in records.iter_jsonl(path)] == ["a", "c"]
    assert list(records.iter_jsonl(tmp_path / "absent.jsonl")) == []


def test_calls_to_this_machine_are_counted_per_port(tmp_path):
    tracker = instrument.CallTracker(own_ports={47911}, record_dir=str(tmp_path), record_prompts=False, boot=1)
    for url, outcome in (
        ("http://127.0.0.1:47913/health", {"error": "ConnectError: refused"}),
        ("http://127.0.0.1:47913/health", {"error": "ConnectError: refused"}),
        ("http://localhost:47911/api/x", {"status": 200}),
        ("http://127.0.0.1:9/register", {"status": 503}),
        ("https://www.example.com/a", {"error": "ConnectError: no route"}),
    ):
        tracker.end(tracker.begin("GET", url), **outcome)
    totals = dict(tracker.totals)
    assert totals == {
        "loopback_calls": 4, "loopback_failed": 3, "external_calls": 1, "external_failed": 1,
        "local_calls:47913": 2, "local_failed:47913": 2, "local_calls:47911": 1, "local_calls:9": 1, "local_failed:9": 1,
    }
    # Only calls that left the machine are kept one by one.
    assert [call["host"] for call in tracker.calls] == ["www.example.com"]
