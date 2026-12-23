# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for Batch 6A: desktop region crop, voice ASR/TTS mediation,
sleep/resume & HTTP pool reset, download safety/MotW, model multi-image 413
shedding, job guards, and build_answers word boundaries.
"""

from __future__ import annotations

import asyncio
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from main_logic.core.callback_render import (
    _build_callback_instruction,
    _format_voice_swap_item,
    simplify_for_spoken_delivery,
)
from nekopower.builtin.desktop import Desktop, DesktopActionError
from nekopower.host.cron import CronScheduler
from nekopower.host.ledger import Ledger
from nekopower.host.task_agents.types import build_answers
from nekopower.host.wakes import SessionWakes
from nekopower.runtime.loop.messages import ImageContent, TextContent, UserMessage
from nekopower.runtime.model import LLMClientProvider, _ordered_image_keys
from nekopower.runtime.protocol import ModelConfig
from nekopower.runtime.tools.base import SpillStore
from nekopower.runtime.tools.jobs import JobRegistry, build_job_tools, detect_interactive_stall
from nekopower.runtime.tools.procs import OutputBuffer
from utils.download_safety import (
    awrite_zone_identifier,
    build_zone_identifier_payload,
    is_external_download_url,
    sanitize_download_filename,
    write_zone_identifier,
)


# ---------------------------------------------------------------------------
# CODEX-04: Desktop screenshot high-res region crop
# ---------------------------------------------------------------------------


class _FakeBackend:
    KEYBOARD_KEYS = ("enter", "esc")
    FAILSAFE = True

    def size(self) -> tuple[int, int]:
        return (3840, 2160)


def _make_gradient_4k() -> Image.Image:
    # Distinct quadrants so we can confirm the cropped region pixels match.
    img = Image.new("RGB", (3840, 2160), (10, 10, 10))
    # Fill bottom-right quadrant [500..999, 500..999] with bright red.
    for y in range(1080, 2160):
        for x in range(1920, 3840, 64):
            img.putpixel((x, y), (240, 20, 20))
    img.paste((240, 20, 20), (1920, 1080, 3840, 2160))
    return img


def test_desktop_screenshot_region_crops_native_frame_and_keeps_fullscreen_coord_note():
    frame_4k = _make_gradient_4k()
    desktop = Desktop(backend=_FakeBackend(), capture=lambda _c: frame_4k, uia=None)

    result = desktop.act("screenshot", {"region": [500, 500, 999, 999], "include_ui_tree": False})

    assert result.screenshot is not None
    assert "Cropped region [500, 500, 999, 999]" in result.text
    assert "full-screen 0 to 999" in result.text
    with Image.open(BytesIO(result.screenshot)) as cropped:
        # Native 4K bottom-right quadrant is 1920x1080 (kept sharp, not blurred from 1080p full-screen).
        assert cropped.size == (1920, 1080)
        r, g, b = cropped.getpixel((cropped.width // 2, cropped.height // 2))
        assert r > 200 and g < 60 and b < 60


@pytest.mark.parametrize(
    "bad_region",
    [
        [0, 0, 500],
        [0, 0, 500, 500, 1],
        "0,0,500,500",
        [500, 0, 500, 500],
        [600, 0, 500, 500],
        [0, 500, 500, 400],
        [-1, 0, 500, 500],
        [0, 0, 1000, 500],
        [True, 0, 500, 500],
        [0.5, 0, 500, 500],
    ],
)
def test_desktop_screenshot_rejects_invalid_region(bad_region):
    desktop = Desktop(backend=_FakeBackend(), capture=lambda _c: Image.new("RGB", (100, 100)), uia=None)
    with pytest.raises(DesktopActionError, match="region"):
        desktop.act("screenshot", {"region": bad_region})


# ---------------------------------------------------------------------------
# CODEX-06: Spoken TTS de-jargon & voice ASR tolerance
# ---------------------------------------------------------------------------


def test_simplify_for_spoken_delivery_cleans_paths_urls_fences_and_preserves_prose():
    plain = "已经帮主人整理好明天的会议安排啦。"
    assert simplify_for_spoken_delivery(plain) == plain

    technical = (
        "已更新 `C:\\Users\\alice\\Documents\\project\\report.pdf` 和 "
        "`/Users/alice/workspace/app/main.py`，"
        "以及 ~/Documents/Projects/notes.md 和 ./src/app/util.py，"
        "详情见 https://docs.example.com/v2/really/long/reference/path?token=abcdef123456 。\n"
        "```python\nTraceback (most recent call last):\n  File \"app.py\", line 1\nRuntimeError: debug\n```\n"
        "**全部测试通过**"
    )
    spoken = simplify_for_spoken_delivery(technical)
    assert "report.pdf" in spoken
    assert "main.py" in spoken
    assert "notes.md" in spoken
    assert "~notes.md" not in spoken
    assert "util.py" in spoken
    assert ".util.py" not in spoken
    assert "C:\\Users\\alice" not in spoken
    assert "/Users/alice/workspace" not in spoken
    assert "docs.example.com" in spoken
    assert "token=abcdef123456" not in spoken
    assert "Traceback" not in spoken
    assert "`" not in spoken
    assert "**" not in spoken
    assert "全部测试通过" in spoken

    # Concise result placed inside a fenced block after a lead-in line MUST be kept (without fence markers).
    lead_in_fenced = "查询结果如下：\n```\n明天北京小雨 5~12℃\n```"
    spoken_lead = simplify_for_spoken_delivery(lead_in_fenced)
    assert "查询结果如下：" in spoken_lead
    assert "明天北京小雨 5~12℃" in spoken_lead
    assert "```" not in spoken_lead

    code_only = "```bash\npytest -q\n```"
    assert simplify_for_spoken_delivery(code_only) == "pytest -q"


def test_callback_render_applies_spoken_dejargon_only_for_voice_task_results():
    cb = {
        "origin": "task_result",
        "status": "completed",
        "source_kind": "agent",
        "source_name": "task_agent",
        "summary": "Saved report to `C:\\Users\\alice\\work\\out\\summary.md`",
        "detail": "Full log:\n```\nline1\nline2\nline3\n``` and extra technical traceback details here.",
    }
    text_rendered = _build_callback_instruction(
        [cb], lang="en", character_name="Lan", master_name="Master", passive=False, spoken=False
    )
    voice_rendered = _build_callback_instruction(
        [cb], lang="en", character_name="Lan", master_name="Master", passive=False, spoken=True
    )
    assert "C:\\Users\\alice\\work\\out\\summary.md" in text_rendered
    assert "Full log:" in text_rendered
    assert "summary.md" in voice_rendered
    assert "C:\\Users\\alice" not in voice_rendered
    assert "Full log:" not in voice_rendered

    swap_item = _format_voice_swap_item(cb, "en", character_name="Lan", master_name="Master")
    assert "summary.md" in swap_item
    assert "C:\\Users\\alice" not in swap_item


@pytest.mark.asyncio
async def test_voice_dispatch_adds_asr_tolerance_note_only_for_voice_commissions(tmp_path: Path):
    from nekopower.host.task_agents.opening import OpeningMixin
    from nekopower.host.task_agents.types import _VOICE_ASR_TOLERANCE_NOTE

    class _DummyOpening(OpeningMixin):
        def __init__(self) -> None:
            self._excerpts: dict[str, list[Any]] = {}
            self._voice_dispatched: set[str] = set()
            self._ledger = SimpleNamespace(get=self._get)
            self._preferences = SimpleNamespace(render=self._render_pref)

        async def _get(self, _cid: str) -> None:
            return None

        async def _render_pref(self, _text: str) -> str:
            return ""

        async def _picked_entries(self, _commission: Any) -> str:
            return ""

    opener = _DummyOpening()
    voice_c = SimpleNamespace(
        id="c-voice",
        source="dispatch",
        parent_id=None,
        dispatch_text="open pie test",
        user_text="open pie test",
        pr_delivery_requested=0,
        continues=None,
        session_id="s-1",
        lang="zh",
    )
    text_c = SimpleNamespace(
        id="c-text",
        source="dispatch",
        parent_id=None,
        dispatch_text="run pytest",
        user_text="run pytest",
        pr_delivery_requested=0,
        continues=None,
        session_id="s-1",
        lang="zh",
    )
    opener.note_voice_dispatch("c-voice")
    voice_msg = await opener._opening(voice_c, cleared=False)
    text_msg = await opener._opening(text_c, cleared=False)
    assert _VOICE_ASR_TOLERANCE_NOTE in voice_msg
    assert _VOICE_ASR_TOLERANCE_NOTE not in text_msg

    opener.drop_excerpt("c-voice")
    assert "c-voice" not in opener._voice_dispatched


# ---------------------------------------------------------------------------
# CODEX-18 & CODEX-19: Sleep/resume settle, offline defer, catch-up latest, HTTP reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_wakes_sleep_jump_buffers_and_collapses_only_same_note_timers(tmp_path: Path):
    wall = [1_000_000.0]
    mono = [100.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    try:
        handed_batches: list[list[Any]] = []

        class _FakeTaskAgents:
            async def hand_over(self, session_id: str, commission_id: str | None, batch: list[Any], *, still_wanted):
                handed_batches.append(list(batch))
                await ledger.wakes_void([w.id for w in batch], "handled-in-test")
                return SimpleNamespace(outcome="handed", retry_in=0.0)

        wakes = SessionWakes(
            ledger,
            _FakeTaskAgents(),
            clock=lambda: wall[0],
            monotonic=lambda: mono[0],
            sleep_detect_seconds=30.0,
            resume_buffer_seconds=60.0,
        )

        # Create a working commission so ledger.wake_add accepts timer rows for it.
        commission, created = await ledger.create(
            lanlan_name="Lan",
            title="patrol",
            dispatch_text="patrol",
            source="dispatch",
            route="task_agent",
        )
        assert created
        await ledger.transition(commission.id, "working")

        # Prime baseline clocks.
        await wakes.flush()
        assert not wakes.in_resume_buffer()

        # Schedule an 8-day-old stale timer wake, three identical-note periodic
        # timers that stack during sleep, and one distinct-note timer.
        stale_ts = wall[0] - 8 * 86400.0
        import sqlite3

        with sqlite3.connect(tmp_path / "ledger.db") as raw_conn:
            raw_conn.execute(
                "INSERT INTO wake_requests (session_id, commission_id, reason, note, due_at, created_at, status, depth) "
                "VALUES (?, ?, 'timer', 'stale', ?, ?, 'pending', 0)",
                ("sess-1", commission.id, stale_ts, stale_ts),
            )
            raw_conn.commit()
        same_note_ids: list[int] = []
        for due_at in (wall[0] + 60.0, wall[0] + 300.0, wall[0] + 600.0):
            req, refusal = await ledger.wake_add(
                session_id="sess-1",
                commission_id=commission.id,
                due_at=due_at,
                note="poll-build",
                pending_max=10,
                daily_max=300,
            )
            assert req is not None and not refusal
            same_note_ids.append(req.id)

        distinct_req, refusal = await ledger.wake_add(
            session_id="sess-1",
            commission_id=commission.id,
            due_at=wall[0] + 180.0,
            note="send-weekly-report",
            pending_max=10,
            daily_max=300,
        )
        assert distinct_req is not None and not refusal

        # Also enqueue an external (non-timer) wake on the same group to verify non-timer wakes are never collapsed.
        with sqlite3.connect(tmp_path / "ledger.db") as raw_conn:
            raw_conn.execute(
                "INSERT INTO wake_requests (session_id, commission_id, reason, note, due_at, created_at, status, depth) "
                "VALUES (?, ?, 'external', 'peer-event', ?, ?, 'pending', 0)",
                ("sess-1", commission.id, wall[0] + 120.0, wall[0]),
            )
            raw_conn.commit()

        # Simulate OS sleep: wall clock advances 900s, unbiased monotonic advances only 2s.
        wall[0] += 900.0
        mono[0] += 2.0

        again = await wakes.flush()
        assert wakes.in_resume_buffer()
        assert handed_batches == []
        assert again == pytest.approx(wall[0] + 60.0)

        # Advance past 60s settle buffer: identical-note timers collapse to latest
        # while distinct-note timer and external wake are both preserved!
        wall[0] += 65.0
        mono[0] += 65.0
        await wakes.flush()
        assert len(handed_batches) == 1
        delivered_ids = {w.id for w in handed_batches[0]}
        delivered_notes = {w.note for w in handed_batches[0]}
        assert same_note_ids[-1] in delivered_ids
        assert same_note_ids[0] not in delivered_ids
        assert same_note_ids[1] not in delivered_ids
        assert distinct_req.id in delivered_ids
        assert delivered_notes == {"poll-build", "send-weekly-report", "peer-event"}

        # Explicit notify_system_resume activates settle buffer immediately.
        rem = wakes.notify_system_resume(buffer_seconds=45.0)
        assert rem == pytest.approx(45.0)
        assert wakes.in_resume_buffer()
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_session_wakes_preserves_distinct_timers_while_session_is_held(tmp_path: Path):
    wall = [1_500_000.0]
    mono = [50.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    try:
        handed_batches: list[list[Any]] = []
        hold_mode = [True]

        class _BusyThenFreeTaskAgents:
            async def hand_over(self, session_id: str, commission_id: str | None, batch: list[Any], *, still_wanted):
                if hold_mode[0]:
                    return SimpleNamespace(outcome="held", retry_in=150.0)
                handed_batches.append(list(batch))
                await ledger.wakes_void([w.id for w in batch], "handled-in-test")
                return SimpleNamespace(outcome="handed", retry_in=0.0)

        wakes = SessionWakes(
            ledger,
            _BusyThenFreeTaskAgents(),
            clock=lambda: wall[0],
            monotonic=lambda: mono[0],
        )
        commission, _ = await ledger.create(
            lanlan_name="Lan", title="work", dispatch_text="work", source="dispatch", route="task_agent"
        )
        await ledger.transition(commission.id, "working")
        await wakes.flush()

        # Two distinct timers due while session is busy (held for > 120s).
        req_a, err_a = await ledger.wake_add(
            session_id="sess-held",
            commission_id=commission.id,
            due_at=wall[0] + 10.0,
            note="check build",
            pending_max=10,
            daily_max=100,
        )
        req_b, err_b = await ledger.wake_add(
            session_id="sess-held",
            commission_id=commission.id,
            due_at=wall[0] + 70.0,
            note="send weekly report",
            pending_max=10,
            daily_max=100,
        )
        assert req_a is not None and not err_a and req_b is not None and not err_b

        # First flush marks group held for 150s.
        wall[0] += 25.0
        mono[0] += 25.0
        await wakes.flush()
        assert handed_batches == []

        # Flush again while still held (after both timers are due and >120s late): nothing voided.
        wall[0] += 130.0
        mono[0] += 130.0
        await wakes.flush()
        assert handed_batches == []

        # Hold expires and session becomes free: BOTH distinct timers are delivered.
        hold_mode[0] = False
        wall[0] += 30.0
        mono[0] += 30.0
        await wakes.flush()
        assert len(handed_batches) == 1
        assert {w.note for w in handed_batches[0]} == {"check build", "send weekly report"}
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_cron_scheduler_notify_resume_buffers_due_jobs(tmp_path: Path):
    wall = [1_700_000_000.0]
    mono = [50.0]
    dispatched: list[str] = []
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    sched: CronScheduler | None = None
    try:
        async def _dispatch(job, missed, manual, still_wanted):
            dispatched.append(job.id)
            return "c-cron-1"

        sched = CronScheduler(
            ledger,
            _dispatch,
            clock=lambda: wall[0],
            monotonic=lambda: mono[0],
            resume_buffer_seconds=60.0,
        )
        job = await sched.create_job(
            name="hourly check",
            schedule="* * * * *",
            prompt="check status",
            lanlan_name="Lan",
            jitter_seconds=0.0,
        )
        # Advance past first due time, then trigger explicit system resume buffer.
        wall[0] += 120.0
        mono[0] += 120.0
        rem = sched.notify_system_resume(buffer_seconds=60.0)
        assert rem == pytest.approx(60.0)
        assert sched.in_resume_buffer()
        wait2 = await sched.tick()
        assert dispatched == []
        assert wait2 == pytest.approx(60.0)

        # After settle buffer elapses, job dispatches normally.
        wall[0] += 61.0
        mono[0] += 61.0
        await sched.tick()
        assert dispatched == [job.id]
    finally:
        if sched is not None:
            await sched.close()
        await ledger.close()


@pytest.mark.asyncio
async def test_http_client_pool_reset_detaches_and_drains_old_client():
    from utils.http.external_client import (
        aclose_external_http_client,
        areset_external_http_client,
        get_external_http_client,
    )

    await aclose_external_http_client()
    ext1 = get_external_http_client()
    # Deferred grace reset detaches ext1 immediately without aborting in-flight requests.
    await areset_external_http_client(grace_seconds=0.15)
    assert not ext1.is_closed
    ext2 = get_external_http_client()
    assert ext2 is not ext1
    async with asyncio.timeout(2.0):
        while not ext1.is_closed:
            await asyncio.sleep(0.01)
    assert ext1.is_closed
    assert not ext2.is_closed
    await aclose_external_http_client()
    assert ext2.is_closed


# ---------------------------------------------------------------------------
# CODEX-20: Download safety & Windows NTFS :Zone.Identifier (MotW)
# ---------------------------------------------------------------------------


def test_sanitize_download_filename_blocks_traversal_and_windows_reserved_names():
    assert sanitize_download_filename("../../etc/passwd") == "passwd"
    assert sanitize_download_filename("..\\..\\evil.exe") == "evil.exe"
    assert sanitize_download_filename("CON") == "_CON"
    assert sanitize_download_filename("con.txt") == "_con.txt"
    assert sanitize_download_filename("NUL.tar.gz") == "_NUL.tar.gz"
    assert sanitize_download_filename("COM1.") == "_COM1"
    assert sanitize_download_filename("lpt9.log  ") == "_lpt9.log"
    assert sanitize_download_filename("...") == "download"
    assert sanitize_download_filename('bad<>:"|?*name.pdf') == "bad_______name.pdf"


def test_is_external_download_url_and_zone_payload():
    assert is_external_download_url("https://example.com/archive.zip") is True
    assert is_external_download_url("http://93.184.216.34/file.bin") is True
    assert is_external_download_url("http://127.0.0.1:48911/local.txt") is False
    assert is_external_download_url("http://localhost:8000/a") is False
    assert is_external_download_url("http://192.168.1.10/a") is False
    assert is_external_download_url("http://myhost.local/a") is False
    assert is_external_download_url("file:///C:/temp/a.txt") is False

    payload = build_zone_identifier_payload("https://example.com/a\r\nZoneId=0")
    assert "ZoneId=3" in payload
    assert "ZoneId=0" not in payload.splitlines()
    assert "HostUrl=https://example.com/aZoneId=0" in payload


@pytest.mark.asyncio
async def test_write_zone_identifier_and_external_spill_motw(tmp_path: Path):
    target = tmp_path / "downloaded.txt"
    target.write_text("hello", encoding="utf-8")

    # Local URL must never be tagged as Internet ZoneId=3.
    assert write_zone_identifier(target, source_url="http://127.0.0.1:48911/a") is False

    wrote = await awrite_zone_identifier(target, source_url="https://example.com/report.txt")
    if sys.platform == "win32":
        if wrote:
            ads = Path(f"{target}:Zone.Identifier").read_text(encoding="utf-8")
            assert "[ZoneTransfer]" in ads
            assert "ZoneId=3" in ads
            assert "HostUrl=https://example.com/report.txt" in ads
    else:
        assert wrote is False

    spill_path = SpillStore(tmp_path / "outputs").save(
        "web_fetch",
        "URL: https://example.com/page\nStatus: 200\n\nBody text",
    )
    assert spill_path is not None
    if sys.platform == "win32" and wrote:
        ads = Path(f"{spill_path}:Zone.Identifier").read_text(encoding="utf-8")
        assert "ZoneId=3" in ads
        assert "HostUrl=https://example.com/page" in ads


# ---------------------------------------------------------------------------
# TOOL-07: Multi-image 413 tiered oldest-image strip + reset_client
# ---------------------------------------------------------------------------


class _Fake413Client:
    """Rejects requests carrying >1 image with HTTP 413; succeeds with <=1 image."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.closed = False

    async def astream(self, wire_messages: list[dict[str, Any]], **_overrides):
        image_urls: list[str] = []
        for msg in wire_messages:
            content = msg.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        image_urls.append(part["image_url"]["url"])
        self.calls.append(image_urls)
        if len(image_urls) > 1:
            err = RuntimeError("413 Request Entity Too Large: image payload too large")
            err.status_code = 413  # type: ignore[attr-defined]
            raise err
        yield SimpleNamespace(content="Saw latest image cleanly.", finish_reason="stop", usage=None, tool_calls=[])

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_model_provider_strips_oldest_images_on_multi_image_413_without_blinding_vision():
    fake = _Fake413Client()
    refused_events: list[tuple[str, bool]] = []
    provider = LLMClientProvider(
        ModelConfig(model="vision-test", base_url="http://example.test", api_key="k", supports_images=True),
        client_factory=lambda: asyncio.sleep(0, result=fake),
        on_images_refused=lambda msg, about: refused_events.append((msg, about)),
    )
    messages = [
        UserMessage(content=[TextContent(text="step1"), ImageContent(data="IMG_OLD_1", mime_type="image/jpeg")]),
        UserMessage(content=[TextContent(text="step2"), ImageContent(data="IMG_OLD_2", mime_type="image/jpeg")]),
        UserMessage(content=[TextContent(text="step3"), ImageContent(data="IMG_LATEST", mime_type="image/jpeg")]),
    ]
    assert len(_ordered_image_keys(messages)) == 3

    reply = await provider.complete(system="sys", messages=messages, tools=[], max_tokens=256)
    assert reply.text == "Saw latest image cleanly."
    # First call had 3 images -> shed oldest 1 (2 left) -> shed oldest 1 (1 left, IMG_LATEST) -> succeeded!
    assert [len(c) for c in fake.calls] == [3, 2, 1]
    assert fake.calls[-1][0].endswith("IMG_LATEST")
    # Vision stays enabled and _picture_refusals was NOT incremented by multi-image shedding.
    assert provider.supports_images is True
    assert provider._picture_refusals == 0
    assert refused_events == []

    # Deferred reset detaches client immediately while keeping old client open during grace.
    await provider.reset_client(grace_seconds=0.05)
    assert provider._client is None
    assert fake.closed is False
    await provider.aclose()
    assert fake.closed is True


# ---------------------------------------------------------------------------
# TOOL-13: Jobs duplicate background guard, 45s interactive stall, anti-spin poll
# ---------------------------------------------------------------------------


class _FakeProcess:
    def __init__(self, *, stdout_bytes: bytes = b"") -> None:
        self.stdout = OutputBuffer(4096, lambda: None)
        self.stderr = OutputBuffer(4096, lambda: None)
        if stdout_bytes:
            self.stdout.feed(stdout_bytes)
        self.kill_requested = False
        self.signal_name = None
        self.returncode = None
        self._done = asyncio.Event()

    async def wait(self) -> int:
        await self._done.wait()
        return self.returncode or 0

    def kill(self) -> None:
        self.kill_requested = True
        self._done.set()


@pytest.mark.asyncio
async def test_jobs_duplicate_guard_interactive_stall_and_anti_spin():
    registry = JobRegistry(lambda _j: None)
    proc1 = _FakeProcess(stdout_bytes=b"Continue installation? [y/N] ")
    job1 = registry.start("pwsh", "npm   install", proc1, foreground=False, workdir="C:\\repo")
    try:
        # Duplicate detection normalizes whitespace and respects workdir.
        assert registry.find_duplicate_background("pwsh", "npm install", "C:\\repo") is job1
        assert registry.find_duplicate_background("pwsh", "npm install", "C:\\other") is None

        # Before 45s, no stall warning.
        now = proc1.stdout.last_fed_at + 10.0
        assert detect_interactive_stall(job1, now=now, stall_seconds=45.0) is None
        # At >= 45s on interactive prompt, stall warning triggers.
        warn = detect_interactive_stall(job1, now=proc1.stdout.last_fed_at + 50.0, stall_seconds=45.0)
        assert warn is not None
        assert "interactive prompt" in warn

        # Word-boundary guard: "Spin:" must NOT match "pin:".
        proc_spin = _FakeProcess(stdout_bytes=b"Spin: ")
        job_spin = registry.start("pwsh", "echo spin", proc_spin, foreground=False, workdir="C:\\repo")
        assert detect_interactive_stall(job_spin, now=proc_spin.stdout.last_fed_at + 50.0, stall_seconds=45.0) is None

        # Anti-spin polling reminder after 3 consecutive empty non-waiting polls.
        schemas = {
            "job_list": {"name": "job_list", "description": "list", "parameters": {"type": "object", "properties": {}}},
            "job_output": {
                "name": "job_output",
                "description": "out",
                "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]},
            },
            "job_kill": {
                "name": "job_kill",
                "description": "kill",
                "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]},
            },
        }
        ctx = SimpleNamespace(jobs=registry, monitors=None, inbox=SimpleNamespace(has_pending_user_steer=lambda: False))
        tools = {t.name: t for t in build_job_tools(ctx, schemas)}
        # First poll reads the buffered prompt text -> counter stays 0.
        r0 = await tools["job_output"].execute("c0", {"job_id": job1.id})
        assert "Continue installation?" in r0.content[0].text
        assert job1.consecutive_empty_polls == 0
        # Next 3 empty polls trigger anti-spin reminder on the 3rd.
        r1 = await tools["job_output"].execute("c1", {"job_id": job1.id})
        r2 = await tools["job_output"].execute("c2", {"job_id": job1.id})
        r3 = await tools["job_output"].execute("c3", {"job_id": job1.id})
        assert "consecutive empty polls" not in r1.content[0].text
        assert "consecutive empty polls" not in r2.content[0].text
        assert "3 consecutive empty polls" in r3.content[0].text

        # New output resets empty-poll counter.
        proc1.stdout.feed(b"done step\n")
        r4 = await tools["job_output"].execute("c4", {"job_id": job1.id})
        assert "done step" in r4.content[0].text
        assert job1.consecutive_empty_polls == 0
    finally:
        registry.close()
        await registry.wait_closed(1.0)


# ---------------------------------------------------------------------------
# TOOL-23: build_answers word-boundary matching
# ---------------------------------------------------------------------------


def test_build_answers_uses_word_boundaries_for_ascii_and_substrings_for_cjk():
    q_yn = [{"id": "q1", "options": [{"label": "yes"}, {"label": "no"}]}]
    assert build_answers(q_yn, "Please use node.js")["answers"][0]["selected"] == []
    assert build_answers(q_yn, "no, cancel that")["answers"][0]["selected"] == ["no"]
    assert build_answers(q_yn, "我选no")["answers"][0]["selected"] == ["no"]

    q_num = [{"id": "q2", "options": [{"label": "1"}, {"label": "2"}]}]
    assert build_answers(q_num, "keep 10 items")["answers"][0]["selected"] == []
    assert build_answers(q_num, "选1吧")["answers"][0]["selected"] == ["1"]

    q_cjk = [{"id": "q3", "options": [{"label": "继续"}, {"label": "取消"}]}]
    assert build_answers(q_cjk, "好的继续吧")["answers"][0]["selected"] == ["继续"]


@pytest.mark.asyncio
async def test_system_resume_route_does_not_lazily_build_host_and_notifies_active_host(monkeypatch):
    from app.agent_server import api_runtime
    from utils.http.external_client import aclose_external_http_client, get_external_http_client

    await aclose_external_http_client()
    ext1 = get_external_http_client()
    monkeypatch.setattr(api_runtime, "peek_host", lambda: None)
    resp_idle = await api_runtime.nekopower_system_resume({"buffer_seconds": 30})
    assert resp_idle == {"success": True, "host_active": False}
    # Shared external client was detached so next caller gets a fresh pool.
    ext2 = get_external_http_client()
    assert ext2 is not ext1
    await aclose_external_http_client()
    assert ext1.is_closed

    called: list[float | None] = []

    class _FakeHost:
        async def notify_system_resume(self, *, buffer_seconds: float | None = None):
            called.append(buffer_seconds)
            return {"ok": True, "wakes_buffer_seconds": buffer_seconds or 60.0, "cron_buffer_seconds": buffer_seconds or 60.0}

    monkeypatch.setattr(api_runtime, "peek_host", lambda: _FakeHost())
    resp_active = await api_runtime.nekopower_system_resume({"buffer_seconds": 45})
    assert resp_active["success"] is True
    assert resp_active["host_active"] is True
    assert called == [45.0]


# ---------------------------------------------------------------------------
# Round-1 / Round-2 review regression tests
# ---------------------------------------------------------------------------


def test_spoken_delivery_handles_nested_fences_and_preserves_substantive_detail():
    nested_long = (
        "说明：\n"
        "````markdown\n"
        "```python\n"
        "line1\n"
        "line2\n"
        "line3\n"
        "line4\n"
        "line5\n"
        "```\n"
        "````\n"
        "完成。"
    )
    simplified = simplify_for_spoken_delivery(nested_long)
    assert "```" not in simplified
    assert "line5" not in simplified
    assert "说明：" in simplified
    assert "完成。" in simplified

    weather_cb = {
        "origin": "task_result",
        "status": "completed",
        "source_kind": "agent",
        "source_name": "task_agent",
        "summary": "已完成天气查询",
        "detail": "明天北京有雨，最低气温五度",
    }
    voice_rendered = _build_callback_instruction(
        [weather_cb], lang="zh", character_name="Lan", master_name="Master", passive=False, spoken=True
    )
    assert "已完成天气查询" in voice_rendered
    assert "明天北京有雨，最低气温五度" in voice_rendered

    # Entirely fenced concise substantive detail must also be preserved in spoken mode.
    fenced_weather_cb = {
        "origin": "task_result",
        "status": "completed",
        "source_kind": "agent",
        "source_name": "task_agent",
        "summary": "Weather checked",
        "detail": "```\nTomorrow Beijing: rain, 5 to 12 degrees.\n```",
    }
    fenced_voice = _build_callback_instruction(
        [fenced_weather_cb], lang="en", character_name="Lan", master_name="Master", passive=False, spoken=True
    )
    assert "Weather checked" in fenced_voice
    assert "Tomorrow Beijing: rain, 5 to 12 degrees." in fenced_voice
    assert "```" not in fenced_voice

    # A substantive detail shortened below len(summary) after path/fence cleanup must still be kept.
    shortened_path_cb = {
        "origin": "task_result",
        "status": "completed",
        "source_kind": "agent",
        "source_name": "task_agent",
        "summary": "The requested report has been saved.",
        "detail": "```\nC:\\Users\\alice\\Documents\\reports\\report.pdf\n```",
    }
    shortened_voice = _build_callback_instruction(
        [shortened_path_cb], lang="en", character_name="Lan", master_name="Master", passive=False, spoken=True
    )
    assert "The requested report has been saved." in shortened_voice
    assert "report.pdf" in shortened_voice
    assert "C:\\Users\\alice" not in shortened_voice

    # Summary already containing detail is not duplicated.
    redundant_cb = {
        **weather_cb,
        "summary": "明天北京有雨，最低气温五度",
        "detail": "明天北京有雨",
    }
    redundant_rendered = _build_callback_instruction(
        [redundant_cb], lang="zh", character_name="Lan", master_name="Master", passive=False, spoken=True
    )
    assert redundant_rendered.count("明天北京有雨") == 1


def test_normalize_command_key_preserves_quoted_whitespace_and_newlines():
    from nekopower.runtime.tools.jobs import _normalize_command_key

    assert _normalize_command_key("npm   install") == _normalize_command_key("npm install")
    assert _normalize_command_key('python worker.py --name "a  b"') != _normalize_command_key(
        'python worker.py --name "a b"'
    )
    assert _normalize_command_key("sleep 120; printf '%s' 'a  b'") != _normalize_command_key(
        "sleep 120; printf '%s' 'a b'"
    )
    assert _normalize_command_key("echo a\necho b") != _normalize_command_key("echo a echo b")
    assert _normalize_command_key('sleep 120; printf \'%s\' "$(printf "%s" "a  b")"') != _normalize_command_key(
        'sleep 120; printf \'%s\' "$(printf "%s" "a b")"'
    )


def test_ordered_image_keys_keeps_latest_duplicate_image():
    from nekopower.runtime.loop import ImageContent, UserMessage
    from nekopower.runtime.model import _ordered_image_keys

    img_a = ImageContent(data="AAAA", mime_type="image/jpeg")
    img_b = ImageContent(data="BBBB", mime_type="image/jpeg")
    msgs = [
        UserMessage(content=[img_a]),
        UserMessage(content=[img_b]),
        UserMessage(content=[img_a]),
    ]
    keys = _ordered_image_keys(msgs)
    assert len(keys) == 2
    # B is oldest by last occurrence; A is kept as the newest screenshot.
    assert keys[0] != keys[1]
    from nekopower.runtime.model import _image_key

    assert keys == [_image_key(img_b), _image_key(img_a)]


def test_sanitize_download_filename_edge_cases():
    # Windows superscript COM/LPT device names.
    assert sanitize_download_filename("COM\u00b9.txt") == "_COM\u00b9.txt"
    assert sanitize_download_filename("LPT\u00b2") == "_LPT\u00b2"
    # Fallback itself is sanitized.
    assert sanitize_download_filename("", fallback="../outside.txt") == "outside.txt"
    assert sanitize_download_filename("", fallback="CON") == "_CON"
    assert sanitize_download_filename("", fallback="///") == "download"
    # UTF-8 byte cap <= 255 without splitting multibyte chars.
    cjk_name = "中" * 100 + ".txt"
    cjk_safe = sanitize_download_filename(cjk_name)
    assert cjk_safe.endswith(".txt")
    assert len(cjk_safe.encode("utf-8")) <= 255
    # Post-truncation reserved device name check.
    assert sanitize_download_filename("CONSOLE") == "CONSOLE"
    short_con = sanitize_download_filename("CONSOLE", max_length=3)
    assert len(short_con) <= 3
    assert short_con.upper() != "CON"
    short_con_ext = sanitize_download_filename("CONSOLE.txt", max_length=7)
    assert len(short_con_ext) <= 7
    assert short_con_ext.endswith(".txt")
    assert short_con_ext.partition(".")[0].upper() != "CON"


@pytest.mark.asyncio
async def test_session_wakes_rechecks_resume_buffer_mid_flush_and_scopes_collapse(tmp_path: Path):
    wall = [2_000_000.0]
    mono = [200.0]
    ledger = Ledger(tmp_path / "ledger.db", clock=lambda: wall[0])
    try:
        handed_sessions: list[str] = []
        still_wanted_after_resume: list[bool] = []
        wakes_ref: list[SessionWakes] = []

        class _FakeTaskAgents:
            async def hand_over(self, session_id: str, commission_id: str | None, batch: list[Any], *, still_wanted):
                handed_sessions.append(session_id)
                if session_id == "sess-a":
                    wakes_ref[0].notify_system_resume(buffer_seconds=60.0)
                    still_wanted_after_resume.append(bool(still_wanted()))
                    return SimpleNamespace(outcome="unwanted", retry_in=0.0)
                await ledger.wakes_void([w.id for w in batch], "handled-in-test")
                return SimpleNamespace(outcome="handed", retry_in=0.0)

        wakes = SessionWakes(
            ledger,
            _FakeTaskAgents(),
            clock=lambda: wall[0],
            monotonic=lambda: mono[0],
            sleep_detect_seconds=30.0,
            resume_buffer_seconds=60.0,
        )
        wakes_ref.append(wakes)

        c1, _ = await ledger.create(
            lanlan_name="Lan", title="t1", dispatch_text="t1", source="dispatch", route="task_agent"
        )
        c2, _ = await ledger.create(
            lanlan_name="Lan", title="t2", dispatch_text="t2", source="dispatch", route="task_agent"
        )
        await ledger.transition(c1.id, "working")
        await ledger.transition(c2.id, "working")
        await wakes.flush()

        for sid, cid in (("sess-a", c1.id), ("sess-b", c2.id)):
            req, err = await ledger.wake_add(
                session_id=sid, commission_id=cid, due_at=wall[0] - 20.0, note=sid, pending_max=10, daily_max=100
            )
            assert req is not None and not err

        again = await wakes.flush()
        assert handed_sessions == ["sess-a"]
        assert still_wanted_after_resume == [False]
        assert again == pytest.approx(wall[0] + 60.0)

        # Hours after resume, two newly created timers delayed by 20s (< 60s normal threshold) are NOT collapsed.
        wall[0] += 7200.0
        mono[0] += 7200.0
        handed_batches: list[list[Any]] = []

        class _CollectTaskAgents:
            async def hand_over(self, session_id: str, commission_id: str | None, batch: list[Any], *, still_wanted):
                handed_batches.append(list(batch))
                await ledger.wakes_void([w.id for w in batch], "handled-in-test")
                return SimpleNamespace(outcome="handed", retry_in=0.0)

        wakes._task_agents = _CollectTaskAgents()
        # Drain the old resume-backlog wakes first.
        await wakes.flush()
        handed_batches.clear()

        t_base = wall[0] + 10.0
        for due_at, note in ((t_base, "fresh-1"), (t_base + 5.0, "fresh-2")):
            req, err = await ledger.wake_add(
                session_id="sess-fresh",
                commission_id=c1.id,
                due_at=due_at,
                note=note,
                pending_max=10,
                daily_max=100,
            )
            assert req is not None and not err

        wall[0] = t_base + 20.0
        mono[0] += 30.0
        await wakes.flush()
        assert len(handed_batches) == 1
        assert {w.note for w in handed_batches[0]} == {"fresh-1", "fresh-2"}

        # Mixed pre-resume backlog + multiple post-cutoff same-note timers: only backlog duplicates collapse,
        # never post-cutoff timers.
        handed_batches.clear()
        resume_t = wall[0]
        wakes.notify_system_resume(buffer_seconds=10.0)
        b1, _ = await ledger.wake_add(
            session_id="sess-mixed",
            commission_id=c1.id,
            due_at=resume_t - 50.0,
            note="poll",
            pending_max=10,
            daily_max=100,
        )
        b2, _ = await ledger.wake_add(
            session_id="sess-mixed",
            commission_id=c1.id,
            due_at=resume_t - 10.0,
            note="poll",
            pending_max=10,
            daily_max=100,
        )
        p1, _ = await ledger.wake_add(
            session_id="sess-mixed",
            commission_id=c1.id,
            due_at=resume_t + 30.0,
            note="poll",
            pending_max=10,
            daily_max=100,
        )
        p2, _ = await ledger.wake_add(
            session_id="sess-mixed",
            commission_id=c1.id,
            due_at=resume_t + 60.0,
            note="poll",
            pending_max=10,
            daily_max=100,
        )
        assert b1 and b2 and p1 and p2
        wall[0] = resume_t + 100.0
        mono[0] += 100.0
        await wakes.flush()
        assert len(handed_batches) == 1
        delivered_ids = {w.id for w in handed_batches[0]}
        assert b1.id not in delivered_ids
        assert {b2.id, p1.id, p2.id} <= delivered_ids
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_external_http_client_close_does_not_clobber_concurrent_new_client():
    import utils.http.external_client as ext_mod

    await ext_mod.aclose_external_http_client()
    started = asyncio.Event()
    release = asyncio.Event()
    old_client = ext_mod.get_external_http_client()
    orig_aclose = old_client.aclose

    async def _slow_aclose():
        started.set()
        await release.wait()
        await orig_aclose()

    old_client.aclose = _slow_aclose  # type: ignore[method-assign]
    close_task = asyncio.create_task(ext_mod.aclose_external_http_client())
    await started.wait()

    # Concurrent caller requests a new client while old_client is still closing.
    new_client = ext_mod.get_external_http_client()
    assert new_client is not old_client
    release.set()
    await close_task

    assert ext_mod._client is new_client
    assert not new_client.is_closed
    await ext_mod.aclose_external_http_client()


def test_voice_dispatched_survives_discard_until_terminal_commission_end():
    from nekopower.host.task_agents.manager import TaskAgentManager

    mgr = object.__new__(TaskAgentManager)
    mgr._voice_dispatched = {"c-voice"}
    mgr._sessions = {}
    mgr._starting_workdirs = {}
    mgr._candidates = {}
    mgr._excerpts = {}
    mgr._forks_said = {}
    mgr._handed_said = {}
    mgr._merged_said = {}
    mgr._merged_ids = {}
    mgr._open_rulings = {}
    mgr._staff_rulings = {}
    mgr._pending_space_fp = {}
    mgr._pending_prefetched = {}
    mgr._pending_compaction_fp = {}
    mgr._pending_input_taint = {}
    mgr._pending_external_calls = {}
    mgr._pending_space_reads = {}
    mgr._authorized_space_reads = {}
    mgr._session_workdirs = {}
    mgr._queued_wanted = {}
    mgr._queued_ready = {}
    mgr._deferred_queued = set()
    mgr._gateway = None
    mgr._session_of = {}
    mgr._closed = True
    mgr._cancel_control_calls = lambda _cid: None
    mgr._drop_search_ruling = lambda _cid: None
    mgr._side_said = {}
    mgr._notes = {}
    mgr._tainted_commissions = set()
    mgr._ask_dialogue_fork_max_requests = {}
    mgr._held_by = {}
    mgr._queue = []
    mgr._taking_up = set()
    mgr._requeueing = set()
    mgr._winding_up = {}
    mgr._refused_more = set()
    mgr._refused_work = set()
    mgr._usage_asks = {}
    mgr._tree_commission_changed = lambda _c, _p: None

    # Transient discard (e.g. start failure before opening) keeps voice origin mark.
    mgr._discard("c-voice")
    assert "c-voice" in mgr._voice_dispatched

    # Terminal transition (done / cancelled) clears the voice origin mark.
    mgr._on_commission_change(
        SimpleNamespace(id="c-voice", status="done", route="task_agent", session_id=None, parent_id=None),
        "working",
    )
    assert "c-voice" not in mgr._voice_dispatched


