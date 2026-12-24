from types import SimpleNamespace

import pytest

from main_logic.watch_together.engine import record_usage


def test_cached_and_reasoning_are_subsets_not_added_twice():
    job = {}
    response = SimpleNamespace(usage={"prompt_tokens": 100, "completion_tokens": 30,
        "total_tokens": 130, "prompt_tokens_details": {"cached_tokens": 40},
        "completion_tokens_details": {"reasoning_tokens": 10}})
    record_usage(job, response, "vision", "window1")
    record_usage(job, response, "vision", "window1 retry")
    assert job["usage"]["total_tokens"] == 260
    assert job["usage"]["calls"][0]["cached_tokens"] == 40


def test_missing_usage_is_not_claimed_as_zero_consumption():
    job = {}
    record_usage(job, SimpleNamespace(usage=None), "vision", "window")
    assert job["usage"]["missing_usage_calls"] == 1
    assert job["usage"]["calls"][0]["total_tokens"] is None


def test_watch_history_keeps_partial_fields_without_fabricating_a_receipt():
    job = {}
    reports = []
    partial = SimpleNamespace(model_dump=lambda: {"input_tokens": 2, "cache_read_input_tokens": 4})
    response = SimpleNamespace(usage=partial, usage_metadata={"output_tokens": 3})
    record_usage(job, response, "vision", "window", report=lambda **kw: reports.append(kw))
    stats = job["usage"]
    assert not reports and stats["missing_usage_calls"] == 1
    assert len(stats["calls"]) == 1
    row = stats["calls"][0]
    assert (row["input_tokens"], row["cached_tokens"]) == (6, 4)
    assert row["output_tokens"] is row["total_tokens"] is None


def test_total_fallback_and_deepseek_cache():
    job = {}
    record_usage(job, SimpleNamespace(usage={"prompt_tokens": 12, "completion_tokens": 3,
        "prompt_cache_hit_tokens": 5}), "vision", "window")
    assert job["usage"]["total_tokens"] == 15
    assert job["usage"]["calls"][0]["cached_tokens"] == 5


def test_malformed_nested_usage_does_not_abort_accounting():
    for details in ['invalid', [1], True, 42]:
        job = {}
        record_usage(job, SimpleNamespace(usage={'prompt_tokens': 12, 'completion_tokens': 3,
            'prompt_tokens_details': details, 'completion_tokens_details': details}), 'vision', 'window')
        assert job['usage']['total_tokens'] == 15
        assert job['usage']['calls'][0]['cached_tokens'] is None
        assert job['usage']['calls'][0]['reasoning_tokens'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_timeline_and_live_tag_only_their_existing_calls(monkeypatch, tmp_path, enabled):
    from unittest.mock import AsyncMock

    from main_logic.watch_together import engine, live
    from utils.token_tracker import _current_call_type, llm_call_context

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    monkeypatch.setattr(engine, "vision_model_choice", AsyncMock(return_value=None))
    monkeypatch.setattr("utils.tokenize.truncate_to_tokens", lambda text, n: text[:n])
    seen = []

    async def complete(*args, label, **kwargs):
        seen.append((label, _current_call_type.get()))
        return {"events": []} if label == "timeline" else {"line": "Nice!"}

    monkeypatch.setattr(engine, "image_json_completion", complete)
    player = engine.Engine(tmp_path, None, "Cat")
    monkeypatch.setattr(player, "vision_choice", AsyncMock(return_value=None))
    with llm_call_context("parent"):
        assert await player.llm([], {}) == {"events": []}
        assert _current_call_type.get() == "parent"
        lines = await live.compose(SimpleNamespace(lanlan_name="Cat"), mode="interject",
                                   callbacks=[], video={}, language="en", cm=object())
        assert lines == ["Nice!"] and _current_call_type.get() == "parent"
    assert seen == [
        ("timeline", "watch_timeline" if enabled else "parent"),
        ("live_interject", "watch_live" if enabled else "parent"),
    ]


@pytest.fixture
def live_role(monkeypatch):
    """Run the actual per-attempt dispatch with local replies and a synthetic owner."""
    from unittest.mock import AsyncMock
    from main_logic.role_runtime import composition, resources, runtime
    from main_logic.watch_together import engine, live
    from utils.legacy_vision import ImageModelChoice
    from utils.token_tracker import _current_call_type

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    pool = resources.InferenceBudget(max_concurrent=2)
    monkeypatch.setattr(resources, "inference_budget", pool)
    manager = SimpleNamespace(lanlan_name="Cat", character_basic_config={
        "Cat": {"_reserved": {"character_uid": "c" * 32}},
    })
    owner = runtime.get_runtime(manager)
    role = owner.kernel.role_id
    choice = ImageModelChoice(conversation={"model": "local"}, legacy=None)
    monkeypatch.setattr(engine, "vision_model_choice", AsyncMock(return_value=choice))
    monkeypatch.setattr("utils.tokenize.truncate_to_tokens", lambda text, n: text[:n])
    monkeypatch.setattr("utils.tokenize.count_tokens", len)

    async def compose(*callbacks, mode="interject"):
        return await live.compose(manager, mode=mode, callbacks=callbacks, video={},
                                  language="en", cm=object(), seconds=4)

    run = SimpleNamespace(pool=pool, manager=manager, compose=compose, role=role, now=10.0,
                          before=None, during=None, receipts=[], calls=[], choice=choice)
    clock = SimpleNamespace(monotonic=lambda: run.now)
    monkeypatch.setattr(live, "time", clock)
    monkeypatch.setattr("main_logic.proactive_delivery.time", clock)

    async def invoke(*args, **kwargs):
        run.calls.append((_current_call_type.get(), pool.snapshot(role)["watch_live"]["active"]))
        if run.during:
            run.during()
        return run.receipts.pop(0)

    async def factory(**kwargs):
        if run.before:
            run.before()
        return SimpleNamespace(ainvoke=invoke, aclose=AsyncMock())

    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", factory)
    yield run
    owner.revoke()


def _reply(usage=None, text='{"line":"Nice!"}'):
    return SimpleNamespace(content=text, usage=usage, response_metadata={})


@pytest.mark.asyncio
async def test_live_slots_yield_to_questions_without_a_deliberation_quota(live_role):
    run = live_role
    with run.pool.attempt("other", "proactive") as active:
        assert active
        withdraw = run.pool.contend("next", "other")
        try:
            assert await run.compose() is None and not run.calls
        finally:
            withdraw()
        for _ in range(13):
            run.receipts.append(_reply())
            assert await run.compose() == ["Nice!"]
    assert run.calls == [("watch_live", 1)] * 13
    counts = run.pool.snapshot()
    assert counts["deliberation"]["attempts"] == 0
    assert counts["watch_live"]["limit"] is None
    assert counts["watch_live"]["busy"] == 1
    assert counts["watch_live"]["attempts"] == 13
    assert counts["watch_live"]["usage_reports"] == counts["watch_live"]["active"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("first,metadata,backup,expected", [
    ({}, {"prompt_tokens": 5, "completion_tokens": 1}, None, (5, 1)),
    ({"total_tokens": 9}, {"prompt_tokens": 4}, {"input_tokens": 6, "output_tokens": 2}, (6, 2)),
    (None, None, {"input_tokens": 4, "output_tokens": 0}, (4, 0)),
    ({"prompt_tokens": 0, "completion_tokens": 0}, {"prompt_tokens": 5, "completion_tokens": 1},
     {"input_tokens": 6, "output_tokens": 2}, (0, 0)),
    ({"prompt_tokens": 4}, {"completion_tokens": 3}, None, None),
    ({"input_tokens": 4, "cache_creation_input_tokens": -1, "output_tokens": 3}, None, None, None),
])
async def test_live_uses_one_complete_receipt_without_combining_sources(
    live_role, first, metadata, backup, expected,
):
    reply = _reply(first)
    reply.response_metadata = {"token_usage": metadata}
    reply.usage_metadata = backup
    live_role.receipts.append(reply)
    assert await live_role.compose() == ["Nice!"]
    row = live_role.pool.snapshot()["watch_live"]
    assert row["attempts"] == 1 and row["active"] == 0
    assert row["usage_reports"] == int(expected is not None)
    assert (row["input_tokens"], row["output_tokens"]) == (expected or (0, 0))


@pytest.mark.asyncio
async def test_live_attempts_record_only_their_own_receipts(live_role):
    run = live_role
    run.receipts.extend([
        _reply({"prompt_tokens": 21, "completion_tokens": 4, "prompt_cache_hit_tokens": 7}, "bad"),
        _reply({"input_tokens": 9, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2,
                "output_tokens": 1}),
    ])
    assert await run.compose() == ["Nice!"]
    assert run.calls == [("watch_live", 1)] * 2
    row = run.pool.snapshot()["watch_live"]
    assert (row["attempts"], row["usage_reports"], row["active"]) == (2, 2, 0)
    assert (row["input_tokens"], row["output_tokens"]) == (35, 5)
    assert (row["cached_tokens"], row["cache_write_tokens"]) == (10, 2)
    assert (row["cache_read_reports"], row["cache_write_reports"]) == (2, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "during"])
async def test_speech_length_does_not_expire_a_live_request(live_role, when):
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY

    run = live_role
    # The scene may be paused. Six seconds of preparation or generation do
    # not invalidate a current cue asking for at most four seconds of speech.
    setattr(run, when, lambda: setattr(run, "now", 16.0))
    run.receipts.append(_reply({"prompt_tokens": 9, "completion_tokens": 1}))
    cue = {"source_kind": "plugin", "summary": "Hello", CALLBACK_EXPIRES_AT_KEY: 20.0}
    assert await run.compose(cue) == ["Nice!"]
    assert run.calls == [("watch_live", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,change", [
    ("interject", "expire_one"),
    ("intermission", "expire_one"),
    ("intermission", "expire_all"),
    ("intermission", "interrupt"),
])
async def test_live_keeps_current_cues_or_the_intermission_summary(live_role, mode, change):
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
    from main_logic.role_runtime import runtime

    run = live_role
    first = {"source_kind": "plugin", "summary": "Hi", CALLBACK_EXPIRES_AT_KEY: 11.0}
    second = {"source_kind": "plugin", "summary": "Hello", CALLBACK_EXPIRES_AT_KEY: 20.0}
    if change == "interrupt":
        run.during = lambda: runtime.interrupt(run.manager)
    else:
        run.during = lambda: setattr(run, "now", 20.0 if change == "expire_all" else 11.0)
    expected = ["Nice!"]
    if mode == "intermission":
        run.receipts.append(_reply(text='{"summary":"Summary","replies":["Nice!"]}'))
        expected.insert(0, "Summary")
    else:
        run.receipts.append(_reply())
    assert await run.compose(first, second, mode=mode) == expected
    assert run.calls == [("watch_live", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "during", "interrupt", "retire", "reload"])
async def test_late_live_reply_preserves_only_an_actual_debit(live_role, when):
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
    from main_logic.role_runtime import runtime

    run = live_role
    if when == "interrupt":
        run.during = lambda: runtime.interrupt(run.manager)
    elif when == "retire":
        run.during = lambda: runtime.retire(run.manager)
    elif when == "reload":
        run.during = lambda: setattr(run.manager, "_reload_generation", 1)
    else:
        setattr(run, when, lambda: setattr(run, "now", 13.0))
    run.receipts.append(_reply({"prompt_tokens": 9, "completion_tokens": 1}))
    cue = {"source_kind": "plugin", "summary": "Hello", CALLBACK_EXPIRES_AT_KEY: 13.0}
    assert await run.compose(cue) is None
    row = run.pool.snapshot()["watch_live"]
    assert row["attempts"] == row["usage_reports"] == len(run.calls) == int(when != "before")
    assert row["active"] == 0


@pytest.mark.asyncio
async def test_question_arriving_during_setup_keeps_the_last_slot(live_role):
    run = live_role
    with run.pool.attempt("other", "proactive"):
        run.before = lambda: setattr(run, "withdraw", run.pool.contend("question", "other"))
        assert await run.compose() is None
        run.withdraw()
    assert run.calls == [] and run.pool.snapshot()["watch_live"]["busy"] == 1


@pytest.mark.asyncio
async def test_cancelled_live_attempt_releases_slot_without_a_receipt(live_role):
    import asyncio

    def cancel():
        raise asyncio.CancelledError

    live_role.during = cancel
    with pytest.raises(asyncio.CancelledError):
        await live_role.compose()
    row = live_role.pool.snapshot()["watch_live"]
    assert row["attempts"] == row["cancelled"] == 1
    assert row["active"] == row["usage_reports"] == 0


@pytest.mark.asyncio
async def test_busy_pool_does_not_abort_timeline_or_change_disabled_live(live_role, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from main_logic.watch_together.engine import Engine
    from utils.token_tracker import llm_call_context

    run = live_role
    engine = Engine(tmp_path, None, "Cat")
    monkeypatch.setattr(engine, "vision_choice", AsyncMock(return_value=run.choice))
    job = {}
    with run.pool.attempt("a", "proactive"), run.pool.attempt("b", "proactive"):
        run.receipts.append(_reply({"prompt_tokens": 4, "completion_tokens": 3}, '{"events":[]}'))
        assert await engine.llm([], job) == {"events": []}
        assert job["usage"]["total_tokens"] == 7
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
        run.receipts.append(_reply({"prompt_tokens": 2, "completion_tokens": 5}))
        with llm_call_context("parent"):
            assert await run.compose() == ["Nice!"]
    assert run.calls == [("watch_timeline", 0), ("parent", 0)]
    assert run.pool.snapshot()["watch_live"]["attempts"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_drawing_guess_and_viewing_yield_the_last_slot_to_a_question(live_role, cancel):
    import asyncio

    from main_logic.role_runtime import runtime
    from main_routers.game_router._drawing_guess_models import _request_persona_line

    run = live_role
    artist = runtime.get_runtime(SimpleNamespace(lanlan_name="Yui", character_basic_config={
        "Yui": {"_reserved": {"character_uid": "a" * 32}},
    }))
    role = artist.kernel.role_id
    assert role != run.role

    async def answer(_messages):
        assert run.pool.snapshot(role)["game"]["active"] == 1
        # The game is still generating. The other role's gap must pass silently.
        assert await run.compose() is None and not run.calls
        if cancel:
            raise asyncio.CancelledError
        return SimpleNamespace(response_metadata={"token_usage": {"prompt_tokens": 13, "completion_tokens": 2}})

    llm = SimpleNamespace(ainvoke=answer)
    try:
        with run.pool.attempt(role, "proactive") as occupied:
            assert occupied
            withdraw = run.pool.contend("question", run.role)
            try:
                assert await _request_persona_line(role, llm, [], timeout=2) is None
                assert await run.compose() is None and not run.calls
                assert run.pool.preflight_deliberation(
                    run.role, explicit=True, available=lambda: True,
                ) == "available"
            finally:
                withdraw()

            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await _request_persona_line(role, llm, [], timeout=2)
            else:
                assert await _request_persona_line(role, llm, [], timeout=2) is not None

            run.receipts.append(_reply({"prompt_tokens": 7, "completion_tokens": 3}))
            assert await run.compose() == ["Nice!"]
            assert run.calls == [("watch_live", 1)]
            assert run.pool.snapshot(role)["watch_live"]["attempts"] == 0

        rows = run.pool.snapshot()
        game, watch = rows["game"], rows["watch_live"]
        assert game["attempts"] == watch["attempts"] == 1
        assert (game["busy"], watch["busy"]) == (1, 2)
        assert (game["cancelled"], game["usage_reports"]) == (int(cancel), int(not cancel))
        assert (game["input_tokens"], game["output_tokens"]) == ((0, 0) if cancel else (13, 2))
        assert (watch["usage_reports"], watch["input_tokens"], watch["output_tokens"]) == (1, 7, 3)
        assert rows["deliberation"]["attempts"] == rows["deliberation"]["rolling"] == 0
        assert run.pool.diagnostics()["active"] == 0
    finally:
        await artist.aclose()
