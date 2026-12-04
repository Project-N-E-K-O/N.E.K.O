"""The milestones a task agent reports while it goes on working, and where the work under way is at.

A ``report`` with status ``progress`` used to be put on record and go no
further. It is shown on the HUD card of its commission now, under what the
task agent is doing, and a query tells her both: read from the ledger, with
no model asked.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nekopower.host.service import NekoPowerHost


async def _working(host: NekoPowerHost, title: str = "Tidy the downloads", **extra: Any) -> Any:
    commission, _created = await host.ledger.create(
        lanlan_name="Lan",
        title=title,
        dispatch_text=title,
        user_text=title,
        source="dispatch",
        route="task_agent",
        **extra,
    )
    await host.ledger.transition(commission.id, "working")
    return commission


async def _report(host: NekoPowerHost, commission_id: str, status: str, summary: str) -> None:
    await host.ledger.append_event(commission_id, "report", {"status": status, "summary": summary})


@pytest.fixture
async def host(tmp_path: Path) -> Any:
    made = NekoPowerHost(root=tmp_path / "np")
    await made.ledger.open()
    try:
        yield made
    finally:
        await made.shutdown()


async def test_the_latest_milestone_is_the_latest_progress_report_of_the_work_under_way(host: NekoPowerHost) -> None:
    commission = await _working(host)
    assert await host.ledger.latest_milestone(commission.id) == ""

    await _report(host, commission.id, "progress", "Scanned  2,314 files.")
    await _report(host, commission.id, "progress", "Sorting the pictures\n by type.")
    # A report of another status is no milestone: the one before it stands.
    await _report(host, commission.id, "waiting", "Which folder do the videos go to?")
    assert await host.ledger.latest_milestone(commission.id) == "Sorting the pictures by type."

    # Stuck and taken up again: the same work goes on, and so does what it reported.
    await host.ledger.transition(commission.id, "blocked")
    await host.ledger.transition(commission.id, "working")
    assert await host.ledger.latest_milestone(commission.id) == "Sorting the pictures by type."

    # Over, and taken up again: what was reported before was of the work before.
    await host.ledger.transition(commission.id, "failed")
    await host.ledger.transition(commission.id, "working")
    assert await host.ledger.latest_milestone(commission.id) == ""
    await _report(host, commission.id, "progress", "Started over from the videos.")
    assert await host.ledger.latest_milestone(commission.id) == "Started over from the videos."

    # Over, and taken up again by way of the queue (no place was free at once): the same.
    await host.ledger.transition(commission.id, "failed")
    await host.ledger.transition(commission.id, "queued")
    assert await host.ledger.latest_milestone(commission.id) == ""
    await host.ledger.transition(commission.id, "working")
    assert await host.ledger.latest_milestone(commission.id) == ""


async def test_the_latest_milestone_is_read_however_many_rounds_came_after_it(host: NekoPowerHost) -> None:
    import json

    commission = await _working(host)
    await _report(host, commission.id, "progress", "Scanned 2,314 files.")
    # Many questions and answers after it: each a report and two changes of status.
    for number in range(40):
        await _report(host, commission.id, "waiting", f"Question {number}?")
        question = {"kind": "report", "question": f"Question {number}?", "id": f"q{number}"}
        await host.ledger.transition(commission.id, "waiting_user", pending_question=json.dumps(question))
        await host.ledger.transition(commission.id, "working")

    assert await host.ledger.latest_milestone(commission.id) == "Scanned 2,314 files."


async def test_a_progress_report_goes_to_the_hud_of_its_commission(tmp_path: Path) -> None:
    told: list[tuple[str, str]] = []
    host = NekoPowerHost(root=tmp_path / "np", on_milestone=lambda cid, text: told.append((cid, text)))
    try:
        manager = host.task_agents

        def session(**extra: Any) -> SimpleNamespace:
            fields = {"commission_id": "c1", "carries_on_for": None, "handing_over": None}
            fields.update(extra)
            return SimpleNamespace(**fields)

        await manager._on_report(session(), {"status": "progress", "summary": "Scanned  2,314 files.\nSorting now."})
        assert told == [("c1", "Scanned 2,314 files. Sorting now.")]

        # Cut to size for the card.
        from config.nekopower_settings import MILESTONE_MAX_TOKENS
        from utils.tokenize import count_tokens

        await manager._on_report(session(), {"status": "progress", "summary": "very long words " * 200})
        assert count_tokens(told[-1][1]) <= MILESTONE_MAX_TOKENS

        # Of a copy too (it works on a commission of its own, queued behind the session it was
        # made of), and of a session that handed its commission over: the ledger has each under
        # the commission, and the card says what a query reads back.
        before = len(told)
        await manager._on_report(session(commission_id="c2", carries_on_for="c0"), {"status": "progress", "summary": "copy"})
        await manager._on_report(session(handing_over=object()), {"status": "progress", "summary": "handed"})
        assert told[before:] == [("c2", "copy"), ("c1", "handed")]
        # Nothing of an empty one.
        await manager._on_report(session(), {"status": "progress", "summary": "   "})
        assert len(told) == before + 2

        # A listener that fails disturbs nothing.
        def broken(_cid: str, _text: str) -> None:
            raise RuntimeError("boom")

        manager._on_milestone = broken
        await manager._on_report(session(), {"status": "progress", "summary": "still fine"})
    finally:
        await host.shutdown()


async def test_a_query_tells_what_the_work_under_way_is_doing_and_its_latest_milestone(host: NekoPowerHost) -> None:
    from config.nekopower_settings import MILESTONE_MAX_TOKENS
    from utils.tokenize import count_tokens

    commission = await _working(host, title="整理下载目录")
    await host.ledger.append_event(commission.id, "tool_start", {"tool_name": "bash", "tool_call_id": "t1", "args": {"command": "mv *.png pictures/"}})
    await _report(host, commission.id, "progress", "已扫描完 2,314 个文件，开始按类型归档。")

    answer = await host.query("做到哪了", lanlan_name="Lan", lang="zh")

    # The command it runs is not told to her model (it may carry a secret): the tool is named alone.
    assert answer.text.splitlines() == [
        "在办的事：",
        "- 整理下载目录 (进行中) 正在做：bash 使魔最近汇报的进展：已扫描完 2,314 个文件，开始按类型归档。",
    ]

    detail = await host.query("", lanlan_name="Lan", lang="zh", commission_id=commission.id)
    assert "正在做：bash" in detail.text.splitlines()
    assert "使魔最近汇报的进展：已扫描完 2,314 个文件，开始按类型归档。" in detail.text.splitlines()

    # A long milestone is cut in a line of the list, which is given room for it.
    await _report(host, commission.id, "progress", "很长的进展 " * 200)
    answer = await host.query("", lanlan_name="Lan", lang="zh")
    (row,) = [line for line in answer.text.splitlines() if line.startswith("- ")]
    milestone = row.split("使魔最近汇报的进展：", 1)[1]
    assert 0 < count_tokens(milestone) <= MILESTONE_MAX_TOKENS + 1


@pytest.mark.parametrize(
    ("tool", "args", "secret", "told"),
    [
        ("bash", {"command": "curl -H 'Authorization: Bearer sk-live-0123456789' https://api.example.com"}, "sk-live-0123456789", "bash"),
        ("web_fetch", {"url": "https://bucket.example.com/a.zip?X-Amz-Signature=deadbeef"}, "X-Amz-Signature", "web_fetch"),
        ("browser_navigate", {"url": "https://example.com/reset?token=abc123secret"}, "abc123secret", "browser_navigate"),
        ("grep", {"pattern": "ghp_0123456789abcdef"}, "ghp_0123456789abcdef", "grep"),
        ("more_tools", {"tool": "web_fetch", "arguments": {"url": "https://example.com/?key=hidden-key"}}, "hidden-key", "web_fetch"),
        # An address where a path stands: what follows its "?" is not told.
        ("read", {"file_path": "https://bucket.example.com/x/file.zip?X-Amz-Signature=cafe1234"}, "cafe1234", "read: x/file.zip"),
    ],
)
async def test_what_a_call_was_made_on_that_may_carry_a_secret_is_not_told_to_her(
    host: NekoPowerHost, tool: str, args: dict[str, Any], secret: str, told: str
) -> None:
    from nekopower.host.commission_archive import extract_doing_step

    commission = await _working(host, title="Fetch the report")
    await host.ledger.append_event(commission.id, "tool_start", {"tool_name": tool, "tool_call_id": "t1", "args": args})

    listed = await host.query("", lanlan_name="Lan", lang="en")
    detail = await host.query("", lanlan_name="Lan", lang="en", commission_id=commission.id)

    assert secret not in listed.text and secret not in detail.text
    assert f"doing now: {told}" in listed.text
    assert f"doing now: {told}" in detail.text.splitlines()
    # The HUD, which stays on this machine, still shows what it was called on.
    calls = await host.ledger.latest_tool_calls(commission.id)
    assert secret in extract_doing_step(await host.ledger.get(commission.id), calls)


async def test_a_path_is_still_told_to_her(host: NekoPowerHost) -> None:
    commission = await _working(host, title="Read the code")
    await host.ledger.append_event(
        commission.id, "tool_start", {"tool_name": "read", "tool_call_id": "t1", "args": {"file_path": "C:/work/src/main.py"}}
    )

    answer = await host.query("", lanlan_name="Lan", lang="en")

    assert "doing now: read: src/main.py" in answer.text


async def test_a_query_tells_no_doing_of_work_nobody_is_at_and_nothing_of_work_that_is_over(host: NekoPowerHost) -> None:
    resting = await _working(host, title="Wait for the build")
    await host.ledger.append_event(resting.id, "tool_start", {"tool_name": "bash", "tool_call_id": "t1", "args": {"command": "make"}})
    await _report(host, resting.id, "progress", "The build has started.")
    await host.ledger.run(lambda conn: conn.execute("UPDATE commissions SET resting_since = 1.0 WHERE id = ?", (resting.id,)))

    finished = await _working(host, title="Rename the photos")
    await _report(host, finished.id, "progress", "Half of them are renamed.")
    await host.ledger.transition(finished.id, "done", result_summary="All 40 photos renamed.")

    answer = await host.query("", lanlan_name="Lan", lang="en")
    lines = answer.text.splitlines()

    (resting_row,) = [line for line in lines if "Wait for the build" in line]
    # It rests: nobody is doing anything, but where it got to stands.
    assert "doing now:" not in resting_row
    assert resting_row.endswith("latest progress its familiar reported: The build has started.")
    (finished_row,) = [line for line in lines if "Rename the photos" in line]
    assert "latest progress" not in finished_row
    assert finished_row.endswith("result: All 40 photos renamed.")


async def test_a_stuck_commission_tells_what_it_is_stuck_on_and_no_milestone(host: NekoPowerHost) -> None:
    commission = await _working(host, title="Fetch the report")
    await _report(host, commission.id, "progress", "Half of it is fetched.")
    await host.ledger.transition(commission.id, "blocked", reason="the server refuses the login")

    listed = await host.query("", lanlan_name="Lan", lang="en")
    detail = await host.query("", lanlan_name="Lan", lang="en", commission_id=commission.id)

    # As the HUD card, which shows no milestone while it is stuck.
    assert "latest progress" not in listed.text and "latest progress" not in detail.text
    assert "the server refuses the login" in listed.text and "the server refuses the login" in detail.text


async def test_the_line_of_one_that_asks_the_user_is_its_question_and_reads_nothing_more(
    host: NekoPowerHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    commission = await _working(host, title="Sort the videos")
    await _report(host, commission.id, "progress", "The pictures are sorted.")
    question = {"kind": "report", "question": "Which folder do the videos go to?", "id": "q1"}
    await host.ledger.transition(commission.id, "waiting_user", pending_question=json.dumps(question))
    reads: list[str] = []
    real = host.ledger.latest_milestone

    async def counted(commission_id: str) -> str:
        reads.append(commission_id)
        return await real(commission_id)

    monkeypatch.setattr(host.ledger, "latest_milestone", counted)

    listed = await host.query("", lanlan_name="Lan", lang="en")
    (row,) = [line for line in listed.text.splitlines() if line.startswith("- ")]
    assert "Which folder do the videos go to?" in row and "latest progress" not in row
    assert reads == []

    # The detail view tells both.
    detail = await host.query("", lanlan_name="Lan", lang="en", commission_id=commission.id)
    assert "latest progress its familiar reported: The pictures are sorted." in detail.text.splitlines()
    assert "Which folder do the videos go to?" in detail.text


async def test_the_detail_view_keeps_the_end_of_a_question_with_where_the_work_is_at_full(host: NekoPowerHost) -> None:
    import json

    from config.nekopower_settings import QUERY_DETAIL_MAX_TOKENS
    from utils.tokenize import count_tokens

    commission = await _working(host, title="Plan the trip")
    await host.ledger.update(commission.id, dispatch_text="Plan the trip with every stop and every train " * 25)
    await _report(host, commission.id, "progress", "Booked the trains and two of the hotels so far. " * 30)
    asked = "Which of these hotels near the station do you want for the last night? " * 60 + "Answer A, B or C."
    await host.ledger.transition(
        commission.id, "waiting_user", pending_question=json.dumps({"kind": "report", "question": asked, "id": "q1"})
    )

    detail = await host.query("", lanlan_name="Lan", lang="en", commission_id=commission.id)

    # Longer than the view was before it told where the work is at, and its end, where the
    # answers on offer are, is there all the same.
    assert count_tokens(detail.text) > 1200
    assert count_tokens(detail.text) <= QUERY_DETAIL_MAX_TOKENS
    assert detail.text.endswith("Answer A, B or C.")
    assert any(line.startswith("latest progress its familiar reported: ") for line in detail.text.splitlines())


async def test_a_plugin_called_directly_has_no_doing_and_no_milestone(host: NekoPowerHost) -> None:
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="Weather in Shanghai", dispatch_text="Weather in Shanghai", source="dispatch", route="plugin"
    )
    await host.ledger.transition(commission.id, "working")
    await _report(host, commission.id, "progress", "should not be read")

    assert await host.brain._where_it_is_at(await host.ledger.get(commission.id)) == ("", "")


def test_every_language_of_a_query_says_what_is_being_done_and_the_latest_milestone() -> None:
    from config.prompts.prompts_nekopower_brain import QUERY_TEXTS

    for lang, words in QUERY_TEXTS.items():
        assert "{doing}" in words["doing"], lang
        assert "{summary}" in words["milestone"], lang
        assert set(words) == set(QUERY_TEXTS["en"]), lang


def _hud_commission(status: str, commission_id: str = "c1") -> SimpleNamespace:
    return SimpleNamespace(
        id=commission_id, parent_id=None, status=status, route="task_agent", title="Tidy", dispatch_text="Tidy",
        lanlan_name="Lan", name="", plugin_id=None, entry_id=None, created_at=1.0, started_at=1.0,
        ended_at=None, updated_at=2.0, result_summary=None, status_reason=None, resting=False,
        session_id=None, project=None, source="dispatch", lang="en", pending_question=None,
        question=lambda: None,
    )


def test_a_milestone_the_ledger_has_is_put_back_only_on_a_card_under_way_that_shows_none() -> None:
    from app.agent_server.nekopower_mount import HudTasks

    hud = HudTasks()
    assert hud.restore_milestone("c1", "Half done.") is None  # not shown at all
    hud.update(_hud_commission("working"))
    assert hud.restore_milestone("c1", "  ") is None
    assert hud.restore_milestone("c1", " Half done. ")["milestone"] == "Half done."
    # One it shows is as new as what the ledger says: not touched.
    assert hud.milestone("c1", "Two thirds done.") is not None
    assert hud.restore_milestone("c1", "Half done.") is None
    assert hud.get("c1")["milestone"] == "Two thirds done."
    # Not on a task that is over or stuck (its card shows no milestone then).
    hud.update(_hud_commission("blocked", "c2"))
    assert hud.restore_milestone("c2", "Half done.") is None


async def test_the_milestone_is_read_back_from_the_ledger_cut_for_the_card(host: NekoPowerHost, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent_server import nekopower_mount as mount
    from config.nekopower_settings import MILESTONE_MAX_TOKENS
    from utils.tokenize import count_tokens

    monkeypatch.setattr(mount, "peek_host", lambda: host)
    commission = await _working(host)
    assert await mount._milestone_of(commission.id) == ""
    await _report(host, commission.id, "progress", "long words " * 300)
    read = await mount._milestone_of(commission.id)
    assert 0 < count_tokens(read) <= MILESTONE_MAX_TOKENS
    monkeypatch.setattr(mount, "peek_host", lambda: None)
    assert await mount._milestone_of(commission.id) == ""


async def test_a_card_rebuilt_without_its_milestone_gets_it_back_from_the_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import contextlib

    from app.agent_server import nekopower_mount as mount

    emitted: list[dict[str, Any]] = []
    asked: list[str] = []

    async def familiar(_cid: str) -> None:
        return None

    async def flags(_cid: str) -> dict[str, bool]:
        return {"has_plan": False, "has_diff": False, "has_artifacts": False}

    async def emit(event: str, lanlan: Any, **kwargs: Any) -> None:
        emitted.append(kwargs.get("task") or {})

    async def milestone_of(cid: str) -> str:
        asked.append(cid)
        return "Scanned 2,314 files."

    monkeypatch.setattr(mount, "_familiar_of", familiar)
    monkeypatch.setattr(mount, "_archive_flags_of", flags)
    monkeypatch.setattr(mount, "_emit_main_event", emit)
    monkeypatch.setattr(mount, "_milestone_of", milestone_of)
    monkeypatch.setattr(mount, "_updates", None)
    monkeypatch.setattr(mount, "_updates_worker", None)
    monkeypatch.setattr(mount, "_familiar_unread", set())
    saved = dict(mount.hud._tasks)
    mount.hud._tasks.clear()
    try:
        # Stuck a while, it was dropped from the view; taken up again, its card is made anew.
        mount._on_commission_change(_hud_commission("working"), "blocked")
        await mount._updates.join()
        assert emitted[-1]["milestone"] == "Scanned 2,314 files."
        assert mount.hud.get("c1")["milestone"] == "Scanned 2,314 files."

        # A card that shows one already is not read for it again.
        asked.clear()
        mount._on_commission_change(_hud_commission("waiting_user"), "working")
        await mount._updates.join()
        assert asked == []
        assert emitted[-1]["milestone"] == "Scanned 2,314 files."

        # Over: nothing is read, and the card says none.
        mount._on_commission_change(_hud_commission("failed"), "working")
        await mount._updates.join()
        assert asked == []
        assert emitted[-1]["milestone"] is None
    finally:
        worker = mount._updates_worker
        if worker is not None and not worker.done():
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
        mount.hud._tasks.clear()
        mount.hud._tasks.update(saved)


def test_the_hud_keeps_the_latest_milestone_while_the_work_goes_on() -> None:
    from app.agent_server.nekopower_mount import HudTasks

    hud = HudTasks()

    def commission(status: str) -> SimpleNamespace:
        return SimpleNamespace(
            id="c1", parent_id=None, status=status, route="task_agent", title="Tidy", dispatch_text="Tidy",
            lanlan_name="Lan", name="", plugin_id=None, entry_id=None, created_at=1.0, started_at=1.0,
            ended_at=None, updated_at=2.0, result_summary=None, status_reason=None, resting=False,
            session_id=None, project=None, source="dispatch", lang="en", pending_question=None,
            question=lambda: None,
        )

    assert hud.milestone("c1", "early") is None  # not shown yet
    # Always said, if only as none: the page merges what it is sent into what it has.
    assert hud.update(commission("working"))["milestone"] is None
    task = hud.milestone("c1", "  Scanned 2,314 files.  ")
    assert task is not None and task["milestone"] == "Scanned 2,314 files."
    assert hud.milestone("c1", "Scanned 2,314 files.") is None  # nothing changed
    assert hud.milestone("c1", "") is None

    # Waiting for the user, and at work again: it stands.
    assert hud.update(commission("waiting_user"))["milestone"] == "Scanned 2,314 files."
    assert hud.update(commission("working"))["milestone"] == "Scanned 2,314 files."
    # Stuck, and taken up again: the same work goes on, and so does where it got to.
    assert hud.update(commission("blocked"))["milestone"] == "Scanned 2,314 files."
    assert hud.milestone("c1", "while stuck") is None
    assert hud.update(commission("working"))["milestone"] == "Scanned 2,314 files."
    # Over: the card tells what came of it instead, and no milestone is noted any more. Said as
    # none, so the page drops what it had and does not show it again on the work taken up after.
    assert hud.update(commission("failed"))["milestone"] is None
    assert hud.milestone("c1", "late") is None
    # Taken up again after it was over, by way of the queue or at once: other work, with no
    # milestone of its own yet.
    assert hud.update(commission("queued"))["milestone"] is None
    assert hud.update(commission("working"))["milestone"] is None
