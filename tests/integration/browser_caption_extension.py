"""Offline, explicit test: uv run pytest tests/integration/browser_caption_extension.py

Real Chromium, extension, pairing, WebSocket, role and follow-up. The local message
client and the desktop controller are fixtures. Headless Chromium has no
toolbar, so only the disposable test build is granted the loopback movie
origin. This does not test the initial activeTab gesture.
"""

import asyncio
import base64
import json
import shutil
import socket
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import av
import pytest
import uvicorn
from fastapi import FastAPI
from playwright.async_api import async_playwright, expect

from main_routers.browser_viewing import BrowserHost, paired_caption_extension
from tests.node_harness import run_node_script
from tests.unit.test_browser_viewing import _REPLY, client, desk as desk, say, until
from utils.host_origin_guard import HostOriginGuardMiddleware

pytestmark = [pytest.mark.integration_serial, pytest.mark.asyncio]
_LINES = ["谁说这回绝不加班？", "结果又是凌晨两点。"]


@pytest.fixture(scope="module")
def webm():
    """A silent moving image, no fixture download or checked-in media."""
    output = BytesIO()
    with av.open(output, "w", format="webm") as video:
        stream = video.add_stream("libvpx", rate=20)
        stream.width, stream.height, stream.pix_fmt = 160, 90, "yuv420p"
        stream.options = {"deadline": "realtime"}
        for i in range(140):
            frame = av.VideoFrame(160, 90, "yuv420p")
            frame.pts = i
            for plane, shade in zip(frame.planes, (32 + i, 128, 128), strict=True):
                plane.update(bytes([shade]) * plane.buffer_size)
            for packet in stream.encode(frame):
                video.mux(packet)
        for packet in stream.encode():
            video.mux(packet)
    return base64.b64encode(output.getvalue()).decode("ascii")


def _build(folder, port):
    root = Path(__file__).resolve().parents[2]
    builder = root / "adapters/media/extension/build.mjs"
    run_node_script(
        shutil.which("node") or "node",
        f"process.argv.push({json.dumps(str(folder))});\nimport({json.dumps(builder.as_uri())});",
        check=True, timeout=15, cwd=root,
    )
    manifest = folder / "manifest.json"
    data = json.loads(manifest.read_text("utf8"))
    assert set(data["permissions"]) == {"activeTab", "scripting"}
    assert "host_permissions" not in data and "content_scripts" not in data
    data["host_permissions"] = ["http://127.0.0.1/*"]
    manifest.write_text(json.dumps(data).replace(":48911", f":{port}"), "utf8")
    worker = folder / "worker.mjs"
    script = worker.read_text("utf8")
    assert script.count(":48911") == 1
    worker.write_text(script.replace(":48911", f":{port}"), "utf8")


@asynccontextmanager
async def _session(host, tmp_path, monkeypatch, webm):
    app = FastAPI()
    app.websocket("/ws/companion/visible")(host.serve)
    app.add_middleware(HostOriginGuardMiddleware, paired_extension=paired_caption_extension)
    server = uvicorn.Server(uvicorn.Config(
        app, log_config=None, access_log=False, lifespan="off", proxy_headers=False,
    ))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        folder = tmp_path / "unpacked"
        await asyncio.to_thread(_build, folder, sock.getsockname()[1])
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await until(lambda: server.started or task.done())
            if task.done():
                task.result()
            async with async_playwright() as pw:
                key = None

                @asynccontextmanager
                async def launch():
                    nonlocal key
                    context = await pw.chromium.launch_persistent_context(
                        str(tmp_path / "profile"), channel="chromium", headless=True,
                        args=[
                            f"--disable-extensions-except={folder}", f"--load-extension={folder}",
                            "--mute-audio", "--disable-background-networking", "--no-proxy-server",
                            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                        ],
                    )
                    try:
                        context.set_default_timeout(6000)
                        if key is None:
                            workers = context.service_workers or [await context.wait_for_event("serviceworker")]
                            key = urlsplit(workers[0].url).hostname
                            assert key and len(key) == 32
                            monkeypatch.setenv("NEKO_BROWSER_COMPANION_EXTENSION_ID", key)
                        page = context.pages[0]
                        origin = "http://127.0.0.1/synthetic"
                        await page.route("**/*", lambda route: route.abort())
                        await page.route(origin, lambda route: route.fulfill(
                            content_type="text/html", body="<video width=640 height=360 muted playsinline></video>",
                        ))
                        await page.goto(origin)
                        await asyncio.wait_for(page.evaluate(_AUTHOR, {"video": webm, "lines": _LINES}), 5)
                        # A real toolbar popup opens over the active movie tab.
                        panel = await context.new_page()
                        await page.bring_to_front()
                        await panel.goto(f"chrome-extension://{key}/popup.html")
                        await expect(panel.locator("#status")).not_to_be_empty()
                        yield page, panel
                    finally:
                        await context.close()

                yield launch
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


_AUTHOR = r"""async ({video, lines}) => {
    const player = document.querySelector('video');
    player.src = URL.createObjectURL(new Blob([Uint8Array.from(atob(video), c => c.charCodeAt(0))],
        {type:'video/webm'}));
    function add(text, mode) {
        return new Promise((resolve, reject) => {
            const track = document.createElement('track');
            track.kind = 'captions';
            track.onload = resolve;
            track.onerror = () => reject(Error('WebVTT load failed'));
            track.src = URL.createObjectURL(new Blob(['WEBVTT\n\n' + text + '\n\n'], {type:'text/vtt'}));
            player.append(track);
            track.track.mode = mode;
        });
    }
    await Promise.all([
        new Promise(resolve => player.oncanplay = resolve),
        add("00:00:00.200 --> 00:00:01.050\n" + lines[0] +
            "\n\n00:00:01.250 --> 00:00:02.350\n" + lines[1] +
            "\n\n00:00:04.450 --> 00:00:05.100\nunseen ending", 'showing'),
        add('00:00:00.100 --> 00:00:06.100\nhidden line', 'hidden'),
    ]);
    window.paints = [];
    new MutationObserver(records => {
        for (const record of records) for (const node of record.addedNodes) {
            if (node.matches?.('[data-neko-reaction]')) window.paints.push(player.currentTime);
        }
    }).observe(document, { childList:true, subtree:true });
}"""


async def _pair(host, owner, panel):
    controller = owner.manager.websocket
    controller.send_json = AsyncMock()
    assert await host.guide(owner.manager, controller, "first-watch")
    assert controller.send_json.await_args.args[0]["request_id"] == "first-watch"
    await host.control(owner.manager, controller, {"action": "browser_pairing", "op": "begin"})
    pending = controller.send_json.await_args.args[0]
    assert pending["state"] == "pending"
    await panel.locator("#pairCode").fill(pending["code"])
    await panel.locator("#pair").click()
    await expect(panel.locator("#forget")).to_be_visible()
    assert host.active is None
    assert not await host.guide(owner.manager, controller)
    say(owner, "/neko watch")
    await panel.reload()


async def _start(host, owner, panel):
    await expect(panel.locator("#start")).to_contain_text(owner.manager.lanlan_name)
    await expect(panel.locator("#captions")).not_to_be_checked()
    await expect(panel.locator("#analysis")).not_to_be_checked()
    await panel.check("#captions")
    assert await panel.locator("#start").is_disabled()
    await panel.check("#analysis")
    assert host.active is None
    await panel.click("#start")
    sharing = await panel.evaluate("chrome.i18n.getMessage('sharing')")
    await expect(panel.locator("#status")).to_have_text(sharing.replace("{role}", owner.manager.lanlan_name))
    assert host.active and host.active.manager is owner.manager


async def test_pair_once_and_confirm_the_current_role_after_restart(desk, webm, tmp_path, monkeypatch):
    alice, bob, _ = desk
    host = BrowserHost(state_dir=tmp_path / "state")
    model = client(monkeypatch)
    async with _session(host, tmp_path, monkeypatch, webm) as launch:
        async with launch() as (page, panel):
            video = page.locator("video")
            await video.evaluate("v => v.play()")
            await page.wait_for_function("document.querySelector('video').currentTime >= 1.5")
            assert host.active is None and host.budget is None
            model.ainvoke.assert_not_awaited()
            await video.evaluate("v => { v.pause(); v.currentTime = 0; }")
            await _pair(host, alice, panel)
            await _start(host, alice, panel)
            await video.evaluate("v => v.play()")
            await until(lambda: host.budget.readable == 1)
            await panel.click("#stop")
            await until(lambda: host.active is None)
            await page.wait_for_function("document.querySelector('video').currentTime > 5.1")
            assert host.budget.presented == 1
            model.ainvoke.assert_awaited_once()

        # The same profile remembers pairing, never the last choice to share.
        say(alice, "/neko watch")
        async with launch() as (page, panel):
            await expect(panel.locator("#start")).to_contain_text("Alice")
            await panel.check("#captions")
            await panel.check("#analysis")
            await expect(panel.locator("#start")).to_be_enabled()
            assert host.active is None
            say(alice, "/neko work")
            say(bob, "/neko watch")
            await expect(panel.locator("#choices")).to_be_hidden()
            assert host.active is None
            await panel.reload()
            await _start(host, bob, panel)
            await page.locator("video").evaluate("v => v.play()")
            await until(lambda: host.budget.readable == 2)
            assert model.ainvoke.await_count == 2
            await panel.click("#stop")
            await until(lambda: host.active is None)


@pytest.mark.parametrize("action", ["read", "fast", "switch-tab", "seek", "stop", "pause", "switch-video"])
async def test_invited_movie_shares_only_played_cues(desk, webm, tmp_path, monkeypatch, action):
    alice = desk[0]
    host = BrowserHost(state_dir=tmp_path / "state")
    model = client(monkeypatch)
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def judge(*args, **kwargs):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return model.ainvoke.return_value

    model.ainvoke.side_effect = judge
    async with _session(host, tmp_path, monkeypatch, webm) as launch, launch() as (page, panel):
        await _pair(host, alice, panel)
        await _start(host, alice, panel)
        assert not host.budget.attempts
        video = page.locator("video")
        if action == "fast":
            await video.evaluate("v => { v.playbackRate = 1.5; }")
        await video.evaluate("v => v.play()")
        await asyncio.wait_for(entered.wait(), 5)
        payload = model.ainvoke.await_args.args[0][1]["content"][0]["text"]
        assert json.loads(payload) == {"captions": _LINES}
        assert not await page.evaluate("paints.length")
        if action in ("read", "fast"):
            release.set()
            await until(lambda: host.budget.followup_ready == 1)
            (paint,) = await page.evaluate("paints")
            assert 2.35 <= paint < 4.45
            assert host.budget.presented == host.budget.readable == 1
            answer = say(alice, "为什么这么说？")
            assert answer and _REPLY in answer()
            again = say(alice, "为什么这么说？")
            assert not again or _REPLY not in (again() or "")
        else:
            if action == "switch-tab":
                await panel.evaluate("chrome.tabs.create({active:true,url:'about:blank'})")
            elif action == "stop":
                await panel.evaluate("document.querySelector('#stop').click()")
            elif action == "switch-video":
                await video.evaluate("v => { v.src = v.src; }")
            elif action == "seek":
                # A seek alone makes the old bubble ineligible in Chromium.
                # Require the pending host request to stop before we unblock it.
                assert not cancelled.is_set()
                await video.evaluate("v => { v.currentTime = 5.5; }")
                await asyncio.wait_for(cancelled.wait(), timeout=1)
                await until(lambda: not host.budget._busy)
                assert host.budget.timed_out == 0
            else:
                await video.evaluate("v => v.pause()")
            if action in ("switch-tab", "stop", "switch-video"):
                await until(lambda: host.active is None)
            elif action == "pause":
                await until(lambda: host.active.paused)
            release.set()
            await asyncio.sleep(.55)
            assert not await page.evaluate("paints.length")
            assert host.budget.presented == host.budget.readable == 0
        model.ainvoke.assert_awaited_once()
        if host.active:
            await panel.evaluate("document.querySelector('#stop').click()")
        await until(lambda: host.active is None)
