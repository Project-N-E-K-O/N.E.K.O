"""The model endpoint dsh is given: what is sent on, what is read back, what is not sent at all."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import httpx2 as httpx
import pytest

from nekopower.dsh import forward
from nekopower.dsh.forward import (
    CHAT,
    MESSAGES,
    ModelForwarder,
    Took,
    _as_far_as_it_came,
    _Cost,
    _UsageReader,
    _written_in,
    _written_parts,
    follows_final_report,
    prepare_request,
    unsupported_reason,
)
from nekopower.runtime.model import usage_from_metadata
from nekopower.runtime.protocol import ModelConfig

REPORT = "mcp__host__report"
# What tells the dsh process of these tests from any other: its token at the endpoint.
PROCESS = "token-of-the-process"


def _report_turn(arguments: Any, result: str = "report delivered (ready).", name: str = REPORT) -> list[dict[str, Any]]:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": name, "arguments": raw}}]},
        {"role": "tool", "tool_call_id": "c1", "content": result},
    ]


# ---------------------------------------------------------------------------
# The request after a closing report
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["ready", "failed"])
def test_a_report_that_finishes_the_commission_is_recognised(status: str) -> None:
    assert follows_final_report(_report_turn({"status": status, "summary": "x"}), REPORT)


@pytest.mark.parametrize("status", ["waiting", "blocked", "progress", "done", ""])
def test_a_report_the_commission_goes_on_from_is_followed_by_the_model(status: str) -> None:
    # What is put into dsh's record in the model's place is put there only when the commission is over.
    assert not follows_final_report(_report_turn({"status": status, "summary": "x"}), REPORT)


def test_a_result_given_as_parts_is_read_too() -> None:
    messages = _report_turn({"status": "ready", "summary": "x"})
    messages[-1]["content"] = [{"type": "text", "text": "report delivered (ready). noted"}]
    assert follows_final_report(messages, REPORT)


@pytest.mark.parametrize(
    "messages",
    [
        # A report that leaves the turn open.
        _report_turn({"status": "progress", "summary": "x"}),
        # Another tool.
        _report_turn({"status": "ready", "summary": "x"}, name="write"),
        # A report the host refused, or that failed.
        _report_turn({"status": "ready", "summary": "x"}, result="Error: the ledger is closed"),
        # Arguments that are not what the tool takes.
        _report_turn("not json"),
        _report_turn(["ready"]),
        # A result that belongs to no call of the reply.
        [*_report_turn({"status": "ready", "summary": "x"}), {"role": "tool", "tool_call_id": "c9", "content": "report delivered (ready)."}],
        # Something came after the result: the turn goes on with it.
        [*_report_turn({"status": "ready", "summary": "x"}), {"role": "user", "content": "<system-reminder>…</system-reminder>"}],
        # No conversation at all.
        [],
        None,
        [{"role": "user", "content": "hello"}],
        [{"role": "tool", "tool_call_id": "c1", "content": "report delivered (ready)."}],
    ],
)
def test_any_other_request_goes_to_the_model(messages: Any) -> None:
    assert not follows_final_report(messages, REPORT)


def test_a_report_made_together_with_other_calls_does_not_end_the_turn() -> None:
    messages = _report_turn({"status": "ready", "summary": "x"})
    messages[2]["tool_calls"].append({"id": "c2", "type": "function", "function": {"name": "read", "arguments": "{}"}})
    messages.append({"role": "tool", "tool_call_id": "c2", "content": "file"})
    assert not follows_final_report(messages, REPORT)


def test_two_closing_reports_in_one_reply_end_the_turn_when_both_were_delivered() -> None:
    messages = _report_turn({"status": "ready", "summary": "x"})
    messages[2]["tool_calls"].append({"id": "c2", "type": "function", "function": {"name": REPORT, "arguments": '{"status": "failed", "summary": "y"}'}})
    assert not follows_final_report(messages, REPORT)  # the second has no result yet
    messages.append({"role": "tool", "tool_call_id": "c2", "content": "report delivered (failed)."})
    assert follows_final_report(messages, REPORT)
    messages[-1]["tool_call_id"] = "someone-else"
    assert not follows_final_report(messages, REPORT)


# ---------------------------------------------------------------------------
# What the real endpoint gets
# ---------------------------------------------------------------------------


def _payload() -> dict[str, Any]:
    return {
        "model": "slot-3",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_completion_tokens": 8192,
        "tools": [{"type": "function", "function": {"name": "read"}}],
    }


def test_the_real_model_and_key_replace_dshs_and_the_rest_is_kept() -> None:
    model = ModelConfig(model="real-model", base_url="http://192.168.1.20:8000/v1/", api_key="sk-real", auto_extra_body=False)
    payload = _payload()

    url, headers, body = prepare_request(payload, model)

    # A plain http address on the local network is used as it is configured.
    assert url == "http://192.168.1.20:8000/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-real" and headers["User-Agent"].startswith("neko/")
    assert body == {**payload, "model": "real-model"}
    assert payload["model"] == "slot-3"  # the caller's request is not changed


def test_a_developer_message_goes_out_as_a_system_message() -> None:
    # Most providers reject the "developer" role; N.E.K.O never sends it upstream.
    payload = _payload()
    payload["messages"] = [
        {"role": "developer", "content": "be brief"},
        {"role": "user", "content": "hi"},
    ]
    model = ModelConfig(model="m", base_url="http://127.0.0.1:1/v1", auto_extra_body=False)

    _url, _headers, body = prepare_request(payload, model)

    assert body["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert payload["messages"][0]["role"] == "developer"  # the caller's request is not changed


def test_a_developer_message_merged_in_from_extra_body_goes_out_as_a_system_message() -> None:
    model = ModelConfig(
        model="m", base_url="http://127.0.0.1:1/v1",
        extra_body={"messages": [{"role": "developer", "content": "be brief"}]},
    )

    _url, _headers, body = prepare_request(_payload(), model)

    assert body["messages"] == [{"role": "system", "content": "be brief"}]


def test_a_model_without_a_key_gets_the_placeholder_the_model_client_sends() -> None:
    _url, headers, _body = prepare_request(_payload(), ModelConfig(model="m", base_url="http://127.0.0.1:1/v1"))
    assert headers["Authorization"] == "Bearer sk-placeholder"


def test_an_extra_body_given_with_the_model_is_merged_into_the_request() -> None:
    model = ModelConfig(model="m", base_url="http://127.0.0.1:1/v1", extra_body={"enable_thinking": False, "top_k": 5})
    _url, _headers, body = prepare_request(_payload(), model)
    assert body["enable_thinking"] is False and body["top_k"] == 5 and "extra_body" not in body


def test_what_a_registered_provider_needs_is_added_as_the_model_client_adds_it() -> None:
    from config.providers import get_extra_body, get_token_limit_field
    from utils.llm_client import create_chat_llm

    # Whatever the registry says for these providers, the forwarder says the same.
    for name, base_url, dialect in [
        ("qwen-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen"),
        ("deepseek-chat", "https://api.deepseek.com/v1", "deepseek"),
        ("glm-4.5-flash", "https://open.bigmodel.cn/api/paas/v4", "glm"),
        ("some-local-model", "http://127.0.0.1:11434/v1", ""),
    ]:
        _url, headers, body = prepare_request(
            _payload(), ModelConfig(model=name, base_url=base_url, api_key="k", api_protocol=dialect),
        )
        client = create_chat_llm(name, base_url, "k", max_completion_tokens=8192, streaming=True, api_protocol=dialect)
        expected = client._params([{"role": "user", "content": "hi"}], stream=True)
        merged = {**{k: v for k, v in expected.items() if k != "extra_body"}, **(expected.get("extra_body") or {})}
        limit_field = get_token_limit_field(dialect)
        assert body[limit_field] == merged[limit_field] == 8192
        assert ("max_completion_tokens" in body) == (limit_field == "max_completion_tokens")
        for key, value in (get_extra_body(name, dialect) or {}).items():
            assert merged.get(key) == value
        for key in set(merged) - {"messages", "tools", "model", "stream", "stream_options"}:
            assert body[key] == merged[key], (name, key)
        for key, value in (client._aclient.default_headers or {}).items():
            if key.lower().startswith("x-dashscope"):
                assert headers[key] == value


def test_auto_resolution_can_be_switched_off() -> None:
    from config.providers import get_extra_body

    name, base_url = "qwen-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1"
    registered = get_extra_body(name, "qwen") or {}
    assert registered
    _url, _headers, body = prepare_request(_payload(), ModelConfig(
        model=name, base_url=base_url, api_key="k", api_protocol="qwen", auto_extra_body=False,
    ))
    assert all(key not in body for key in registered)


def test_which_models_are_forwarded() -> None:
    assert unsupported_reason(ModelConfig(model="m", base_url="http://10.0.0.5:8080/v1")) is None
    assert "address" in str(unsupported_reason(ModelConfig(model="m")))
    assert "Anthropic" in str(unsupported_reason(ModelConfig(model="m", base_url="https://x.invalid/v1", provider_type="anthropic")))
    # Claude / Kimi Code / the custom anthropic protocol: by the slot's dialect, not the address.
    for dialect in ("claude", "kimi_code", "anthropic"):
        assert "Anthropic" in str(unsupported_reason(ModelConfig(
            model="claude", base_url="https://api.anthropic.com/v1", api_protocol=dialect)))
    assert unsupported_reason(ModelConfig(model="claude", base_url="https://api.anthropic.com/v1")) is None
    # The ChatGPT subscription is OAuth + Responses on the host's own client: the
    # built-in runtime takes these sessions instead of dsh.
    assert "ChatGPT" in str(unsupported_reason(ModelConfig(
        model="gpt-5", base_url="https://api.openai.com/v1", provider_type="chatgpt")))


# ---------------------------------------------------------------------------
# One request through the forwarder
# ---------------------------------------------------------------------------


class _Asgi:
    """Collects what the forwarder sends back to dsh."""

    def __init__(self) -> None:
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.body = b""
        self.disconnect = asyncio.Event()

    async def send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {key.decode(): value.decode() for key, value in message["headers"]}
        else:
            self.body += message.get("body", b"")

    async def receive(self) -> dict[str, Any]:
        await self.disconnect.wait()
        return {"type": "http.disconnect"}

    def events(self) -> list[dict[str, Any]]:
        lines = [line[5:].strip() for line in self.body.decode("utf-8").splitlines() if line.startswith("data:")]
        return [json.loads(line) for line in lines if line != "[DONE]"]


def _sse(*chunks: dict[str, Any]) -> bytes:
    return b"".join(b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks) + b"data: [DONE]\n\n"


def _forwarder(handler: Any, usage: list[tuple[str, dict[str, Any]]]) -> ModelForwarder:
    forwarder = ModelForwarder(lambda session_id, used, _took: usage.append((session_id, used)), report_tool=REPORT, transport=httpx.MockTransport(handler))
    forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(model="real-model", base_url="http://model.test/v1", api_key="sk-real", auto_extra_body=False))
    return forwarder


async def test_an_answer_is_passed_back_as_it_came_and_its_usage_handed_on() -> None:
    seen: list[httpx.Request] = []
    stream = _sse(
        {"choices": [{"index": 0, "delta": {"content": "hel"}}]},
        {"choices": [{"index": 0, "delta": {"content": "lo"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128}},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(handler, usage)
    asgi = _Asgi()

    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.status == 200 and asgi.headers["content-type"] == "text/event-stream" and asgi.body == stream
    assert usage == [("commission-1", {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128})]
    sent = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://model.test/v1/chat/completions" and sent["model"] == "real-model"
    assert seen[0].headers["authorization"] == "Bearer sk-real"


async def test_dsh_asks_in_chat_completions_whatever_its_model_is_set_up_as_and_in_nothing_else() -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, content=_sse({"choices": [{"index": 0, "delta": {"content": "x"}}]}))

    forwarder = _forwarder(handler, [])
    # An address that answers at both.
    forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(
        model="real-model", base_url="http://model.test/v1", api_key="sk-real", provider_type="anthropic", auto_extra_body=False,
    ))
    statuses = []
    for interface in (CHAT, MESSAGES):
        asgi = _Asgi()
        await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send, interface=interface)
        statuses.append(asgi.status)
    await forwarder.aclose()
    assert statuses == [200, 404] and asked == ["http://model.test/v1/chat/completions"]


# ---------------------------------------------------------------------------
# What a request is counted for, where the work is limited by that
# ---------------------------------------------------------------------------

_POST, _CONNECT = (type("Asked", (), {"method": method}) for method in (b"POST", b"CONNECT"))
_CONNECTING = [("connection.connect_tcp.started", None)]
_BEGUN = [("http11.send_request_headers.started", _POST), ("http11.send_request_body.started", _POST)]
_OUT = [*_BEGUN, ("http11.send_request_body.complete", None)]


def _piece(delta: dict[str, Any]) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": delta}]}


_TEXT = _piece({"content": "word " * 40})
_FIRST = {"type": "message_start", "message": {"usage": {"input_tokens": 100, "output_tokens": 1}}}
_WORDS = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "word " * 40}}


@pytest.mark.parametrize(("went", "status", "answer", "counted"), [
    # The whole of it did not go out.
    ([], None, [], None), (_CONNECTING, None, [], None), ([*_CONNECTING, *_BEGUN], None, [], None),
    # What went out was a request of the proxy's.
    ([*_CONNECTING, ("http11.send_request_headers.started", _CONNECT), ("http11.send_request_body.complete", None)], None, [], None),
    # The connection it went out on was gone, and there is no other yet.
    ([*_OUT, *_CONNECTING], None, [], None), ([*_OUT, *_BEGUN], None, [], None),
    # It went out, and nothing came: it may have been worked on.
    (_OUT, None, [], ("about", 0)), ([*_OUT, *_CONNECTING, *_OUT], None, [], ("about", 0)),
    # It was refused: by its status, or by an answer that is an error.
    (_OUT, 500, [], None), (_OUT, 429, [], None), (_OUT, 302, [], None),
    (_OUT, 200, [{"error": {"message": "overloaded"}}], None), (_OUT, 200, [{"type": "error", "error": {"type": "overloaded_error"}}], None),
    # What it was answered with before that is not taken back.
    (_OUT, 200, [_TEXT, {"error": {"message": "overloaded"}}], ("about", 40)), (_OUT, 200, [_FIRST, {"type": "error", "error": {}}], (100, 1)),
    # An answer that broke off.
    (_OUT, 200, [], ("about", 0)), (_OUT, 200, [_TEXT], ("about", 40)), (_OUT, 200, [_FIRST], (100, 1)), (_OUT, 200, [_FIRST, _WORDS], (100, 40)),
    # A whole one: as it says, and what it does not say as about what it was.
    (_OUT, 200, [_TEXT, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 7}}], (100, 7)),
    (_OUT, 200, [_FIRST, _WORDS, {"type": "message_delta", "usage": {"output_tokens": 7}}], (100, 7)),
    (_OUT, 200, [_TEXT, {"choices": [], "usage": {"completion_tokens": 7}}], ("about", 7)),
    (_OUT, 200, [_TEXT, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 0}}], (100, 40)),
    (_OUT, 200, [_TEXT, {"choices": [], "usage": {"prompt_tokens": 0, "completion_tokens": 0}}], ("about", 40)),
    (_OUT, 200, [{"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 0}}], (100, 0)),
    # What else is in a piece is no word of the model's, nor is what it thought there twice.
    (_OUT, 200, [{**_piece({"content": "word "}), "system_fingerprint": "fp_0123456789abcdef", "provider": "Somebody"} for _ in range(40)], ("about", 40)),
    (_OUT, 200, [_piece({"reasoning": "word " * 40, "reasoning_details": [{"type": "reasoning.text", "text": "word " * 40}]})], ("about", 40)),
    (_OUT, 200, [{"type": "content_block_delta", "delta": {"type": "signature_delta", "signature": "Eq" * 400}}, _WORDS], ("about", 40)),
    # One that comes whole.
    (_OUT, 200, {"choices": [{"message": {"role": "assistant", "content": "word " * 40}}], "usage": {"prompt_tokens": 100, "completion_tokens": 7}}, (100, 7)),
    (_OUT, 200, {"choices": [{"message": {"content": "word " * 40}}], "usage": {"prompt_tokens": 100}}, (100, 40)),
    (_OUT, 200, {"choices": [{"message": {"content": "word " * 40}}], "system_fingerprint": "fp_0123456789abcdef"}, ("about", 40)),
    (_OUT, 200, {"type": "message", "content": [{"type": "text", "text": "word " * 40}], "usage": {"input_tokens": 100}}, (100, 40)),
    (_OUT, 200, {"choices": [{"message": {"content": ""}}], "usage": {"prompt_tokens": 100}}, (100, 0)),
    (_OUT, 200, {"error": {"message": "overloaded"}}, None), (_OUT, 200, {}, ("about", 0)),
])
async def test_what_a_request_is_counted_for_goes_by_how_far_it_came(
    went: list[Any], status: int | None, answer: list[Any] | dict[str, Any], counted: tuple[Any, int] | None,
) -> None:
    reader = _UsageReader(isinstance(answer, list), keep=True)
    cost = _Cost({"messages": [{"role": "user", "content": "said " * 400}]}, reader, limited=True)
    for event, request in went:
        await cost.note(event, {"request": request} if request is not None else {})
    cost.status = status
    if status is None or status < 400:
        reader.feed(json.dumps(answer).encode() if isinstance(answer, dict) else _sse(*answer) if answer else b"")
    told, in_part = cost.settled()
    if in_part:
        told = cost.estimated(told)
    if counted is None:
        assert told is None
        return
    used = usage_from_metadata(told)
    assert used.input > 150 if counted[0] == "about" else used.input == counted[0]
    assert abs(used.output - counted[1]) <= (2 if counted[1] == 40 else 0)


_LONG = "".join(f"word {number} \"said\" 你好\n" for number in range(300))


def _whole_answer(interface: str, what: str) -> dict[str, Any]:
    """An answer in either interface with one kind of thing in it that the model wrote, and all else an endpoint may send."""
    beside = {"id": "x" * 40, "model": "somebody/some-model", "system_fingerprint": "fp_0123456789abcdef", "provider": "Somebody"}
    if interface == "chat":
        said = {
            "text": {"content": _LONG},
            "thinking": {"reasoning": _LONG, "reasoning_details": [{"type": "reasoning.text", "format": "x" * 20, "text": _LONG}], "content": None},
            "tool": {"content": None, "tool_calls": [{"index": 0, "id": "call_" + "x" * 24, "type": "function", "function": {"name": "f", "arguments": _LONG}}]},
        }[what]
        return {**beside, "object": "chat.completion", "created": 1, "choices": [{"index": 0, "message": {"role": "assistant", **said}, "finish_reason": "stop"}]}
    block = {
        "text": {"type": "text", "text": _LONG}, "thinking": {"type": "thinking", "thinking": _LONG, "signature": "Eq" * 2_000},
        "tool": {"type": "tool_use", "id": "toolu_" + "x" * 24, "name": "f", "input": {"data": _LONG}},
    }[what]
    return {**beside, "type": "message", "role": "assistant", "content": [block], "stop_reason": "end_turn", "stop_sequence": None}


def _pieces(interface: str, what: str, size: int) -> list[dict[str, Any]]:
    """The same answer as it streams, with so many characters in each piece."""
    written = json.dumps({"data": _LONG}, ensure_ascii=False) if (interface, what) == ("messages", "tool") else _LONG
    cut = [written[at:at + size] for at in range(0, len(written), size)]
    beside = {"id": "x" * 40, "model": "somebody/some-model", "system_fingerprint": "fp_0123456789abcdef", "provider": "Somebody"}
    if interface == "chat":
        shape = {
            "text": lambda text: {"content": text},
            "thinking": lambda text: {"content": "", "reasoning": text, "reasoning_details": [{"type": "reasoning.text", "format": "x" * 20, "text": text}]},
            "tool": lambda text: {"tool_calls": [{"index": 0, "type": "function", "function": {"arguments": text}}]},
        }[what]
        return [{**beside, **_piece({"role": "assistant", **shape(text)})} for text in cut]
    name = {"text": ("text_delta", "text"), "thinking": ("thinking_delta", "thinking"), "tool": ("input_json_delta", "partial_json")}[what]
    signed = [{"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "Eq" * 2_000}}] if what == "thinking" else []
    return [{"type": "content_block_delta", "index": 0, "delta": {"type": name[0], name[1]: text}} for text in cut] + signed


@pytest.mark.parametrize("comes", ["a sign at a time", "in large pieces", "whole", "whole, and longer than is kept"])
@pytest.mark.parametrize("what", ["text", "thinking", "tool"])
@pytest.mark.parametrize("interface", ["chat", "messages"])
def test_what_came_out_is_estimated_by_what_the_model_wrote(interface: str, what: str, comes: str, monkeypatch) -> None:
    from utils.tokenize import count_tokens

    streamed = not comes.startswith("whole")
    if comes == "whole, and longer than is kept":
        monkeypatch.setattr(forward, "_ERROR_BODY_MAX_BYTES", 100)
        answer = json.dumps({**_whole_answer(interface, what), "more": "x" * 5_000}).encode()
        fed = [answer[:-3_000], answer[-3_000:]]
    elif streamed:
        # (Of the pieces of a long answer far more comes than is kept of one that is whole.)
        monkeypatch.setattr(forward, "_ERROR_BODY_MAX_BYTES", 100)
        fed = [_sse(*_pieces(interface, what, 1 if comes == "a sign at a time" else 400))]
    else:
        fed = [json.dumps(_whole_answer(interface, what)).encode()]
    reader = _UsageReader(streamed, keep=True)
    for piece in fed:
        reader.feed(piece)
    cost = _Cost({"messages": []}, reader, limited=True)
    cost.status = 200
    told, in_part = cost.settled()
    wrote = count_tokens(json.dumps({"data": _LONG}, ensure_ascii=False) if (interface, what) == ("messages", "tool") else _LONG)
    assert in_part and abs(cost.estimated(told)["output_tokens"] - wrote) <= wrote * 0.01


@pytest.mark.parametrize("what", ["text", "tool"])
@pytest.mark.parametrize("interface", ["chat", "messages"])
def test_an_answer_that_broke_off_is_read_as_far_as_it_came_wherever_that_is(interface: str, what: str) -> None:
    answer = _whole_answer(interface, what)
    said = 'a "b" \\ 你\n\U0001f600 end'
    raw = json.dumps(answer).replace(json.dumps(_LONG)[1:-1], json.dumps(said)[1:-1])
    read = 0
    for cut in range(1, len(raw) + 1):
        texts: list[str] = []
        found = _as_far_as_it_came(raw[:cut])
        # (Nothing is made of ``{"a": tru`` alone, and of the like.)
        _written_in(_written_parts(found), texts)
        text = "".join(texts)
        if what == "text":
            # What there is of it, and not a sign besides.
            assert said.startswith(text.rstrip("\ud83d")), (cut, text)
        read = max(read, len(text))
        assert len(text) >= read - 12, (cut, text)
    assert read >= len(said)


async def test_a_request_asks_for_no_longer_an_answer_than_the_model_is_set_up_for() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=_sse(_TEXT))

    async def let(_session_id: str) -> None:
        return None

    async def ask(interface: str, gate: Any, provider: str | None = None, **given: Any) -> Any:
        forwarder = ModelForwarder(lambda *_used: None, gate=gate, transport=httpx.MockTransport(handler))
        forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(
            model="m", base_url="http://model.test/v1", api_key="k", max_output_tokens=4_096, auto_extra_body=False,
            provider_type="anthropic" if interface == MESSAGES else None, api_protocol=provider,
        ))
        asgi = _Asgi()
        body = {name: value for name, value in {**_payload(), "max_completion_tokens": None, **given}.items() if value is not None}
        await forwarder.serve(PROCESS, json.dumps(body).encode(), asgi.receive, asgi.send, interface=interface)
        await forwarder.aclose()
        assert asgi.status == 200
        return sent[-1].get("max_tokens"), sent[-1].get("max_completion_tokens")

    for interface, at in ((CHAT, 1), (MESSAGES, 0)):
        assert (await ask(interface, let, max_tokens=1_000))[at] == 1_000
        assert (await ask(interface, let, max_tokens=99_000))[at] == 4_096
        assert (await ask(interface, let, max_tokens="99000"))[at] == 4_096
        assert (await ask(interface, let))[at] == 4_096
    assert (await ask(CHAT, let, max_completion_tokens=99_000, max_tokens=5)) == (None, 5)
    # At the maker's own service its program knows how long that may be, and means to think for nearly all of it.
    assert (await ask(MESSAGES, let, "claude", max_tokens=32_000, thinking={"type": "enabled", "budget_tokens": 31_999}))[0] == 32_000
    # Another that speaks the same is held to it.
    assert (await ask(MESSAGES, let, "anthropic", max_tokens=32_000))[0] == 4_096
    # Of dsh it is sent as it came.
    assert await ask(CHAT, None, max_completion_tokens=99_000) == (None, 99_000) and await ask(CHAT, None) == (None, None)


@pytest.mark.parametrize("streamed", [True, False])
async def test_what_the_model_called_a_tool_with_is_counted_whatever_it_is_called(streamed: bool) -> None:
    given = {"data": "word " * 40, "format": "word " * 40, "id": "word " * 40, "lines": [1, 2, 3]}
    block = {"type": "tool_use", "id": "toolu_0123456789", "name": "write", "input": given}
    reader = _UsageReader(streamed, keep=True)
    reader.feed(
        _sse({"type": "content_block_start", "index": 0, "content_block": block}) if streamed
        else json.dumps({"type": "message", "content": [block]}).encode()
    )
    cost = _Cost({"messages": []}, reader, limited=True)
    cost.status = 200
    assert 120 < cost.estimated(cost.settled()[0])["output_tokens"] < 160


async def test_one_that_comes_whole_and_breaks_off_is_counted_for_what_there_is_of_it() -> None:
    reader = _UsageReader(False, keep=True)
    cost = _Cost({"messages": [{"role": "user", "content": "said " * 400}]}, reader, limited=True)
    cost.status = 200
    reader.feed(json.dumps({"choices": [{"message": {"content": "word " * 400}}]}).encode()[:1_000])
    told, in_part = cost.settled()
    # A thousand signs, the first forty of them not the model's: "word " is one token.
    assert told is None and in_part and 185 < cost.estimated(told)["output_tokens"] < 200


def test_a_file_that_goes_along_is_not_counted_as_text() -> None:
    data = "JVBERi0xLjcK" * 20_000

    def about(part: dict[str, Any]) -> int:
        return _Cost({"messages": [{"role": "user", "content": [part, {"type": "text", "text": "Read it."}]}]}, _UsageReader(True, keep=True), limited=True).estimated(None)["input_tokens"]

    for part in (
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}},
        {"type": "file", "file": {"filename": "a.pdf", "file_data": f"data:application/pdf;base64,{data}"}},
        {"type": "tool_result", "tool_use_id": "x", "content": [{"type": "document", "source": {"type": "base64", "data": data}}]},
    ):
        assert 10_000 < about(part) < 20_000
    # What is text is, whatever it is in.
    text = "word " * 30_000
    assert about({"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": text}}) > 29_000
    assert about({"type": "tool_use", "id": "x", "name": "f", "input": {"type": "file", "file": {"file_data": text}}}) > 29_000


async def test_of_dsh_nothing_is_counted_but_what_the_endpoint_said() -> None:
    reader = _UsageReader(True)
    cost = _Cost({"messages": []}, reader, limited=False)
    cost.status = 200
    reader.feed(_sse(_TEXT))
    assert cost.settled() == (None, False)


@pytest.mark.parametrize("ends", ["the endpoint breaks off", "whoever asked cannot be sent to"])
async def test_a_request_is_counted_whatever_ended_it(ends: str) -> None:
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield _sse(_TEXT)
            if ends == "the endpoint breaks off":
                raise httpx.ReadError("gone")
            yield _sse(_TEXT)

    async def let(_session_id: str) -> None:
        return None

    told: list[dict[str, Any]] = []
    forwarder = ModelForwarder(
        lambda _id, used, _took: told.append(used), gate=let, transport=httpx.MockTransport(lambda _request: httpx.Response(200, stream=Body())),
    )
    forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(model="m", base_url="http://model.test/v1", api_key="k"))
    asgi = _Asgi()

    async def send(message: dict[str, Any]) -> None:
        if ends != "the endpoint breaks off" and message["type"] == "http.response.body":
            raise OSError("gone")
        await asgi.send(message)

    with contextlib.suppress(OSError):
        await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, send)
    await forwarder.aclose()
    (used,) = told
    assert used["input_tokens"] > 0 and abs(used["output_tokens"] - 40) <= 2


async def test_usage_is_found_whatever_way_the_answer_is_cut_into_pieces() -> None:
    stream = _sse(
        {"choices": [{"index": 0, "delta": {"content": "x"}}]},
        {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}},
    )

    class Pieces(httpx.AsyncByteStream):
        async def __aiter__(self):
            for index in range(0, len(stream), 7):
                yield stream[index : index + 7]

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Pieces()), usage)
    asgi = _Asgi()
    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.body == stream and usage[0][1]["prompt_tokens"] == 5


async def test_how_long_a_request_took_is_handed_on_and_when_the_model_began_to_write() -> None:
    pieces = (
        # The answer is open and nothing is written yet: a comment that keeps it open, and who answers.
        b": still at it\n\n" + b'data: {"choices": [{"index": 0, "delta": {"role": "assistant", "name": "someone", "content": ""}}]}\n\n',
        b'data: {"choices": [{"index": 0, "delta": {"reasoning_content": "hm"}}]}\n\n',
        _sse({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}),
    )

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            for piece in pieces:
                yield piece
                await asyncio.sleep(0.1)

    took: list[Took] = []
    whole = {"choices": [{"message": {"role": "assistant", "content": "hi"}}], "usage": {"prompt_tokens": 9, "completion_tokens": 2}}

    def handler(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["stream"]:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Slow())
        return httpx.Response(200, json=whole)

    forwarder = ModelForwarder(lambda _session, _used, how_long: took.append(how_long), report_tool=REPORT, transport=httpx.MockTransport(handler))
    forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(model="real-model", base_url="http://model.test/v1", api_key="k", auto_extra_body=False))
    for streamed in (True, False):
        payload = _payload()
        if not streamed:
            payload = {name: value for name, value in payload.items() if name != "stream_options"} | {"stream": False}
        asgi = _Asgi()
        await forwarder.serve(PROCESS, json.dumps(payload).encode(), asgi.receive, asgi.send)
        assert asgi.status == 200
    await forwarder.aclose()

    # (A tenth of a second each, less what a coarse clock may take off.)
    assert took[0].first_output_ms >= 70 and took[0].duration_ms - took[0].first_output_ms >= 70
    # One that comes whole does not tell when it was begun.
    assert took[1].first_output_ms is None and took[1].duration_ms >= 0


async def test_an_answer_with_a_line_that_cannot_be_read_is_passed_back_and_counted_all_the_same() -> None:
    # Nested deeper than a reader goes: what is only read to tell when the model began must not end the answer.
    stream = b"data: " + b"[" * 200_000 + b"\n\n" + _sse({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}})
    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream), usage)
    asgi = _Asgi()

    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.body == stream and usage == [("commission-1", {"prompt_tokens": 5, "completion_tokens": 1})]


class _ServerAsgi(_Asgi):
    """As a server may do it: with an answer's last piece its connection is reported as gone, before the send returns."""

    async def send(self, message: dict[str, Any]) -> None:
        await super().send(message)
        if message["type"] == "http.response.body" and not message.get("more_body"):
            self.disconnect.set()
            await asyncio.sleep(0.05)


async def test_usage_is_handed_on_once_though_the_connection_is_gone_with_the_last_piece() -> None:
    cost = {"prompt_tokens": 40, "completion_tokens": 3, "total_tokens": 43}
    stream = _sse({"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": "stop"}]}, {"choices": [], "usage": cost})
    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream), usage)
    asgi = _ServerAsgi()

    # The request is given up while its last piece is being sent.
    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.body == stream and usage == [("commission-1", cost)]


async def test_a_dsh_that_hangs_up_once_it_has_its_answer_is_counted_once() -> None:
    cost = {"prompt_tokens": 40, "completion_tokens": 3, "total_tokens": 43}
    head = _sse({"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": "stop"}]}, {"choices": [], "usage": cost})
    head = head[: -len(b"data: [DONE]\n\n")]
    released = asyncio.Event()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield head
            try:
                # The endpoint takes its time to end the answer.
                await asyncio.sleep(30)
            finally:
                released.set()
            yield b"data: [DONE]\n\n"

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Slow()), usage)
    asgi = _Asgi()
    serving = asyncio.ensure_future(forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send))
    for _ in range(200):
        if b'"usage"' in asgi.body:
            break
        await asyncio.sleep(0.01)
    assert usage == []

    asgi.disconnect.set()
    await asyncio.wait_for(serving, 5)
    await forwarder.aclose()

    assert released.is_set() and usage == [("commission-1", cost)]


async def test_an_answer_that_is_not_streamed_reports_its_usage_too() -> None:
    answer = {"choices": [{"message": {"role": "assistant", "content": "hi"}}], "usage": {"prompt_tokens": 9, "completion_tokens": 2}}
    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: httpx.Response(200, json=answer), usage)
    asgi = _Asgi()
    await forwarder.serve(PROCESS, json.dumps({**_payload(), "stream": False}).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()
    assert json.loads(asgi.body) == answer and usage == [("commission-1", {"prompt_tokens": 9, "completion_tokens": 2})]


@pytest.mark.parametrize("streamed", [True, False])
async def test_an_error_of_the_endpoint_is_passed_back_and_counts_as_no_request(streamed: bool) -> None:
    usage: list[tuple[str, dict[str, Any]]] = []
    # Whatever an error says of usage, nothing was answered.
    refusal = {"error": {"message": "Rate limit exceeded"}, "usage": {"prompt_tokens": 1, "completion_tokens": 0}}
    forwarder = _forwarder(lambda request: httpx.Response(429, json=refusal), usage)
    asgi = _Asgi()
    await forwarder.serve(PROCESS, json.dumps({**_payload(), "stream": streamed}).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()
    assert asgi.status == 429 and json.loads(asgi.body) == refusal and usage == []


async def test_an_endpoint_that_cannot_be_reached_is_a_failed_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(handler, usage)
    asgi = _Asgi()
    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()
    assert asgi.status == 502 and "could not be reached" in json.loads(asgi.body)["error"]["message"] and usage == []
    assert "sk-real" not in asgi.body.decode()


async def test_a_model_name_no_session_holds_is_refused() -> None:
    forwarder = _forwarder(lambda request: httpx.Response(200, content=b""), [])
    forwarder.release(PROCESS, "slot-3")
    asgi = _Asgi()
    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    assert asgi.status == 404
    other = _Asgi()
    await forwarder.serve(PROCESS, b"not json", other.receive, other.send)
    assert other.status == 400
    await forwarder.aclose()


async def test_a_slot_is_one_processes_and_another_process_has_its_own_of_that_name() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), json.loads(request.content)["model"]))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse({"choices": [], "usage": {"prompt_tokens": 1}}))

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = ModelForwarder(lambda session_id, used, _took: usage.append((session_id, used)), report_tool=REPORT, transport=httpx.MockTransport(handler))
    # Every dsh process numbers its slots from zero.
    forwarder.bind("process-a", "slot-0", "commission-a", ModelConfig(model="model-a", base_url="http://a.test/v1", api_key="key-a", auto_extra_body=False))
    forwarder.bind("process-b", "slot-0", "commission-b", ModelConfig(model="model-b", base_url="http://b.test/v1", api_key="key-b", auto_extra_body=False))
    body = json.dumps({**_payload(), "model": "slot-0"}).encode()

    for process in ("process-a", "process-b", "process-a"):
        asgi = _Asgi()
        await forwarder.serve(process, body, asgi.receive, asgi.send)
        assert asgi.status == 200

    # Each one's requests went to its own session's model, and were counted for that session.
    assert seen == [
        ("http://a.test/v1/chat/completions", "model-a"),
        ("http://b.test/v1/chat/completions", "model-b"),
        ("http://a.test/v1/chat/completions", "model-a"),
    ]
    assert [session_id for session_id, _used in usage] == ["commission-a", "commission-b", "commission-a"]
    assert forwarder.route("process-a", "slot-0").session_id == "commission-a"

    # One of them letting its slot go leaves the other's alone; a process is not served under a slot that is not its own.
    forwarder.release("process-b", "slot-0")
    gone, kept, stranger = _Asgi(), _Asgi(), _Asgi()
    await forwarder.serve("process-b", body, gone.receive, gone.send)
    await forwarder.serve("process-a", body, kept.receive, kept.send)
    await forwarder.serve("process-c", body, stranger.receive, stranger.send)
    await forwarder.aclose()
    assert (gone.status, kept.status, stranger.status) == (404, 200, 404)


async def test_the_request_after_a_closing_report_is_answered_here() -> None:
    called: list[httpx.Request] = []
    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: called.append(request) or httpx.Response(200, content=b""), usage)
    messages = _report_turn({"status": "failed", "summary": "the disk is full"})

    streamed = _Asgi()
    await forwarder.serve(PROCESS, json.dumps({**_payload(), "messages": messages}).encode(), streamed.receive, streamed.send)
    plain = _Asgi()
    await forwarder.serve(PROCESS, json.dumps({**_payload(), "messages": messages, "stream": False}).encode(), plain.receive, plain.send)
    await forwarder.aclose()

    assert called == [] and usage == []
    events = streamed.events()
    assert streamed.headers["content-type"] == "text/event-stream" and streamed.body.rstrip().endswith(b"data: [DONE]")
    assert events[0]["choices"][0]["delta"] == {"role": "assistant", "content": "Reported."}
    assert events[1]["choices"][0]["finish_reason"] == "stop" and events[0]["model"] == "slot-3"
    answer = json.loads(plain.body)
    assert answer["choices"][0]["message"]["content"] == "Reported." and answer["choices"][0]["finish_reason"] == "stop"


async def test_a_request_dsh_gives_up_is_given_up_at_the_endpoint_too() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return httpx.Response(200, content=b"")

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(handler, usage)
    asgi = _Asgi()
    serving = asyncio.ensure_future(forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send))
    await asyncio.wait_for(started.wait(), 5)

    asgi.disconnect.set()
    await asyncio.wait_for(serving, 5)
    await forwarder.aclose()

    assert cancelled.is_set() and asgi.status is None and usage == []


async def test_an_answer_cut_off_half_way_ends_the_stream_without_usage() -> None:
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices": [{"index": 0, "delta": {"content": "par"}}]}\n\n'
            raise httpx.ReadError("connection reset")

    usage: list[tuple[str, dict[str, Any]]] = []
    forwarder = _forwarder(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Broken()), usage)
    asgi = _Asgi()
    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()
    assert asgi.status == 200 and b"par" in asgi.body and usage == []


# ---------------------------------------------------------------------------
# The window a model endpoint states
# ---------------------------------------------------------------------------


def _learning_forwarder(handler: Any, learned: list[tuple[str, int, str]]) -> ModelForwarder:
    forwarder = ModelForwarder(
        lambda session_id, used, _took: None,
        report_tool=REPORT,
        transport=httpx.MockTransport(handler),
        on_window=lambda session_id, model, tokens, said: learned.append((session_id, model.model, tokens, said)),
    )
    forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(model="real-model", base_url="http://model.test/v1", api_key="sk-real", auto_extra_body=False))
    return forwarder


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_the_window_an_endpoint_states_when_a_request_is_too_long_is_handed_on(status: int) -> None:
    learned: list[tuple[str, str, int, str]] = []
    refusal = {
        "error": {
            "message": "The maximum context length is 32768 tokens. However, you requested 40000 tokens.",
            "code": "context_length_exceeded",
        }
    }
    forwarder = _learning_forwarder(lambda request: httpx.Response(status, json=refusal), learned)
    asgi = _Asgi()

    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    # dsh is told the refusal as it came; the host is told the window.
    assert asgi.status == status and json.loads(asgi.body) == refusal
    # With the model the request went to: under the session's id there may be another by then.
    assert [item[:3] for item in learned] == [("commission-1", "real-model", 32_768)]
    assert "maximum context length is 32768" in learned[0][3]


@pytest.mark.parametrize(
    "status, message",
    [
        # Not about the length of the input.
        (400, "max_tokens: 9000 > 8192 maximum"),
        (429, "The maximum context length is 32768 tokens."),
        (500, "The maximum context length is 32768 tokens."),
        # Too long, and no window stated.
        (400, "context_length_exceeded"),
        (400, ""),
    ],
)
async def test_a_refusal_that_states_no_window_teaches_nothing(status: int, message: str) -> None:
    learned: list[tuple[str, int, str]] = []
    forwarder = _learning_forwarder(lambda request: httpx.Response(status, json={"error": {"message": message}}), learned)
    asgi = _Asgi()

    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.status == status and learned == []


async def test_an_answer_that_is_no_refusal_is_not_read_for_a_window() -> None:
    learned: list[tuple[str, int, str]] = []
    stream = _sse({"choices": [{"index": 0, "delta": {"content": "the maximum context length is 32768 tokens"}}]})
    forwarder = _learning_forwarder(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream), learned
    )
    asgi = _Asgi()

    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.status == 200 and learned == []


async def test_a_listener_that_fails_does_not_fail_the_request() -> None:
    def broken(session_id: str, model: Any, tokens: int, said: str) -> None:
        raise RuntimeError("no room")

    refusal = {"error": {"message": "The maximum context length is 8192 tokens."}}
    forwarder = ModelForwarder(
        lambda session_id, used, _took: None,
        report_tool=REPORT,
        transport=httpx.MockTransport(lambda request: httpx.Response(400, json=refusal)),
        on_window=broken,
    )
    forwarder.bind(PROCESS, "slot-3", "commission-1", ModelConfig(model="real-model", base_url="http://model.test/v1", api_key="k", auto_extra_body=False))
    asgi = _Asgi()

    await forwarder.serve(PROCESS, json.dumps(_payload()).encode(), asgi.receive, asgi.send)
    await forwarder.aclose()

    assert asgi.status == 400 and json.loads(asgi.body) == refusal


def test_the_statuses_a_request_that_is_too_long_is_refused_with_are_those_of_the_model_client() -> None:
    from nekopower.dsh import forward
    from nekopower.runtime import model

    assert forward._OVERFLOW_STATUSES == model.OVERFLOW_STATUSES
