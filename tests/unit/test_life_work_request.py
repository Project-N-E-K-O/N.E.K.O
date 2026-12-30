"""Correlate work replies without changing the desk or the original-card protocol."""

import asyncio
from unittest.mock import Mock

import pytest

from tests.support.loop_waits import wait_until
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_life_surface import _act, _frames, pages  # noqa: F401

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_two_work_clicks_before_the_first_reply_reaches_the_page(pages):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    socket = owner.manager.websocket
    waiting, release = asyncio.Event(), asyncio.Event()

    async def delay(frame):
        if frame.get("op") == "work" and not waiting.is_set():
            waiting.set()
            await release.wait()

    try:
        shown = await _act(owner, "sync")
        socket.send_json.side_effect = delay
        first = asyncio.create_task(_act(owner, "work", revision=shown["revision"], work_request="A"))
        await wait_until(waiting.is_set)
        tag = "xY-9_0ab" * 8
        retry = asyncio.create_task(_act(owner, "work", revision=shown["revision"], work_request=tag))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, retry)
        replies = [frame for frame in _frames(socket) if frame.get("op") == "work"]
        assert [f["result"] for f in replies] == ["ok", "stale"] and studio.working
        assert replies[0]["revision"] == replies[1]["revision"]
        assert [f.get("work_request") for f in replies] == ["A", tag]
        assert all("request_id" not in frame for frame in replies)
    finally:
        release.set()
        await owner.aclose()


async def test_legacy_or_malformed_work_request_does_not_change_an_action(pages):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        legacy = await _act(owner, "work")
        assert legacy["result"] == "ok" and "work_request" not in legacy
        draft = studio.work.id
        for tag in (None, "", "a" * 65, "猫", "a.b", "a b", "a\n", 1, [], {}):
            reply = await _act(owner, "work", work_request=tag)
            assert reply["result"] == "ok" and "work_request" not in reply
            assert studio.working and studio.work.id == draft
    finally:
        await owner.aclose()


@pytest.mark.parametrize("error", [None, RuntimeError("desk unavailable")])
async def test_work_failure_replies_include_the_same_tag(pages, monkeypatch, error):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    try:
        await _act(owner, "sync")
        monkeypatch.setattr(studio.desk, "select", Mock(return_value=False, side_effect=error))
        reply = await _act(owner, "work", work_request="w-2")
        assert reply["result"] == "unavailable" and not studio.working
        assert reply.get("work_request") == "w-2"
    finally:
        await owner.aclose()


async def test_pending_receipt_keeps_the_tag_out_of_updates_and_cards(pages, monkeypatch):
    open_role, _, _, _ = pages
    owner, studio = open_role()
    release = asyncio.Event()
    perform = studio._perform

    async def wait_for_open(change):
        if change.command == "visit":
            await release.wait()
        await perform(change)

    try:
        await _act(owner, "sync", work_request="not-work")
        monkeypatch.setattr(studio, "_perform", wait_for_open)
        pending = await _act(owner, "work", work_request="w_3", request_id="not-a-card")
        assert pending["opening"] == "pending" and "request_id" not in pending
        release.set()
        await wait_until(lambda: _frames(owner.manager.websocket)[-1]["working"])
        shown = await _act(owner, "show_work", work_request="not-work")
        assert shown["request_id"] == owner.manager.render_chat_blocks.await_args.kwargs["request_id"]
        await _act(owner, "leisure", work_request="not-work")
        frames = _frames(owner.manager.websocket)
        assert [f["work_request"] for f in frames if "work_request" in f] == ["w_3"]
        assert pending.get("work_request") == "w_3"
    finally:
        release.set()
        await owner.aclose()
