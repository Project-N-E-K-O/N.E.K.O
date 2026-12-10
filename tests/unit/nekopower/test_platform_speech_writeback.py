"""Signed ASR writeback survives reply failure and preserves owner provenance."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.agent_server import api_platform_adapters as host_routes
from config import TOOL_SERVER_PORT
from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
from main_routers import platform_dialogue_router as main_routes
from nekopower.host.channel_adapter import ExternalChannelAdapter
from nekopower.host.platform_input import render_content
from tests.unit.nekopower.test_platform_owner_writeback import setup
from tests.unit.test_platform_core_gateway import Manager
from tests.unit.test_platform_media_understanding import wav
from utils.instance_access import INTERNAL_SERVICE_HEADER, internal_service_proof
from utils.platform_content import platform_content_fingerprint
from utils.platform_media import PlatformMediaResolver

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def prepare(s):
    adapter = ExternalChannelAdapter(ledger=s.ledger, paths=None, channels=None,
        memory_bridge=s.memory, default_lanlan_provider=lambda: "Neko")
    await adapter.bind_plugin_platform("@host:qq_official", "qq_official")
    await adapter.set_channel_policy(platform="qq_official", external_chat_id="conversation-not-account",
        chat_type="dm", authorized=True, lanlan_name="Neko")
    content = {"version": 1, "text": "", "attachments": [
        {"type": "audio", "url": "https://example.com/voice.wav", "name": "voice.wav"},
        {"type": "file", "transcript": "not owner words", "name": "note.txt"}]}
    mid = await s.seed(render_content("", content))
    await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=?,status='running' WHERE id=?",
        (json.dumps(content), mid)))
    return adapter, content, mid


async def stored(s, mid):
    raw = await s.ledger.run(lambda c: c.execute("SELECT content_json FROM channel_messages WHERE id=?", (mid,)).fetchone()[0])
    return json.loads(raw)


def admission():
    return dict(character="Neko", platform="qq_official", sender_id="owner", chat_id="conversation-not-account")


@pytest.mark.parametrize("reply_fails", [False, True])
async def test_signed_gateway_asr_persists_before_core_and_reaches_facts_once(tmp_path, monkeypatch, reply_fails):
    async with setup(tmp_path) as s:
        adapter, content, mid = await prepare(s)
        monkeypatch.setattr(host_routes, "instance_key", lambda: "speech-key")
        monkeypatch.setattr(main_routes, "instance_key", lambda: "speech-key")
        app = FastAPI()
        app.include_router(host_routes.build_platform_internal_router(AsyncMock(return_value=SimpleNamespace(channel_adapter=adapter))))
        transcribe = AsyncMock(return_value="I prefer coffee.")
        resolver = PlatformMediaResolver(transcribe, downloader=AsyncMock(return_value=wav()))
        manager = Manager()
        original = manager._process_stream_input
        async def process(message):
            assert (await stored(s, mid))["host_audio_transcripts"] == {"0": "I prefer coffee."}
            assert message["memory_text"] == "I prefer coffee."
            await original(message)
            if reply_fails:
                raise RuntimeError("provider disconnected after admission")
        manager._process_stream_input = process
        request = OwnerDialogueRequest(**admission(), request_id="voice-request", text=render_content("", content),
            contents=[content], message_ids=[mid])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            monkeypatch.setattr(main_routes, "get_internal_http_client", lambda: client)
            gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, main_routes._authorize,
                resolve_media=resolver.resolve, persist_speech=main_routes._persist_speech)
            first = await gateway.submit(request)
            assert first["started"] is True
            assert first["ok"] is not reply_fails
            assert await gateway.submit(request) == first
        assert manager.calls == 1
        transcribe.assert_awaited_once()
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET status='done' WHERE id=?", (mid,)))
        assert (await s.run())["status"] == "consolidated"
        call = s.memory.extract_calls[0]
        assert call["messages"] == ["I prefer coffee."]
        assert call["message_provenance"][0]["source_id"] == f"owner_dm:{s.slug}:M{mid}"
        assert (await s.run())["status"] == "empty"
        assert len(s.memory.extract_calls) == 1


@pytest.mark.parametrize("bad", ["hash", "file", "message", "owner", "tier", "plugin", "group", "character", "batch"])
async def test_writeback_rejects_mismatched_source_atomically(tmp_path, bad):
    async with setup(tmp_path) as s:
        adapter, content, mid = await prepare(s)
        speech = [{"message_id": mid, "content_hash": platform_content_fingerprint(content),
                   "transcripts": {"0": "recognized speech"}, "media_complete": True}]
        if bad == "hash":
            speech[0]["content_hash"] = "0" * 64
        elif bad == "file":
            speech[0]["transcripts"] = {"1": "file content must not be owner speech"}
        elif bad == "message":
            speech[0]["message_id"] = mid + 999
        elif bad == "batch":
            speech.append({**speech[0], "message_id": mid + 999})
        else:
            field, value = {"owner": ("is_owner", 0), "tier": ("trust_tier", "T2"),
                "plugin": ("plugin_id", "third_party"), "group": ("chat_type", "group"),
                "character": ("lanlan_name", "Other")}[bad]
            await s.ledger.run(lambda c: c.execute(f"UPDATE channel_messages SET {field}=? WHERE id=?", (value, mid)))
        assert await adapter.authorize_owner_core(**admission(), speech=speech) is False
        assert "host_audio_transcripts" not in await stored(s, mid)
        assert "host_media_complete" not in await stored(s, mid)


async def test_signed_speech_is_bounded_idempotent_and_not_console_writable(tmp_path, monkeypatch):
    async with setup(tmp_path) as s:
        adapter, content, mid = await prepare(s)
        monkeypatch.setattr(host_routes, "instance_key", lambda: "speech-key")
        app = FastAPI()
        app.include_router(host_routes.build_platform_internal_router(AsyncMock(return_value=SimpleNamespace(channel_adapter=adapter))))
        body = {**admission(), "speech": [{"message_id": mid, "content_hash": platform_content_fingerprint(content),
                                          "transcripts": {"0": "I prefer coffee."}}]}
        proof = internal_service_proof("speech-key", "POST", "/internal/platform/authorize", port=TOOL_SERVER_PORT)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            assert (await client.post("/internal/platform/authorize", json=body)).status_code == 403
            wrong = internal_service_proof("speech-key", "POST", "/other", port=TOOL_SERVER_PORT)
            assert (await client.post("/internal/platform/authorize", json=body,
                headers={INTERNAL_SERVICE_HEADER: wrong})).status_code == 403
            assert "host_audio_transcripts" not in await stored(s, mid)
            async def post():
                return await client.post("/internal/platform/authorize", json=body, headers={INTERNAL_SERVICE_HEADER: proof})
            assert (await post()).json() == {"authorized": True}
            assert (await post()).json() == {"authorized": True}
            body["speech"][0]["transcripts"]["0"] = "changed speech"
            assert (await post()).json() == {"authorized": False}
            body["speech"][0]["transcripts"] = {"0": "x" * 16001}
            assert (await post()).status_code == 422
        assert (await stored(s, mid))["host_audio_transcripts"] == {"0": "I prefer coffee."}


async def test_speech_writeback_failure_blocks_core_and_retry_reuses_asr(tmp_path):
    async with setup(tmp_path) as s:
        _, content, mid = await prepare(s)
        manager = Manager()
        transcribe = AsyncMock(return_value="I prefer coffee.")
        resolver = PlatformMediaResolver(transcribe, downloader=AsyncMock(return_value=wav()))
        persist = AsyncMock(side_effect=[None, True])
        gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, AsyncMock(return_value=True),
            resolve_media=resolver.resolve, persist_speech=persist)
        request = OwnerDialogueRequest(**admission(), request_id="voice-request", text=render_content("", content),
            contents=[content], message_ids=[mid])
        first = await gateway.submit(request)
        assert first["reason"] == "session_busy" and first["started"] is False
        assert manager.calls == 0
        assert (await gateway.submit(request))["ok"] is True
        assert manager.calls == 1 and persist.await_count == 2
        transcribe.assert_awaited_once()


async def test_overlong_core_input_does_not_discard_successful_speech():
    manager = Manager()
    contents = [{"text": "x" * 16000, "attachments": [{"type": "audio"}]}]
    persist = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, AsyncMock(return_value=True),
        resolve_media=AsyncMock(return_value={"transcripts": [["speech"]],
            "transcriptions": [{"0": "speech"}]}), persist_speech=persist)
    result = await gateway.submit(OwnerDialogueRequest(**admission(), request_id="long",
        text="metadata", contents=contents, message_ids=[1]))
    assert result["reason"] == "invalid_core_input" and result["started"] is False
    persist.assert_awaited_once()
    assert manager.calls == 0


async def test_unbind_queued_before_sql_callback_prevents_speech_write(tmp_path, monkeypatch):
    async with setup(tmp_path) as s:
        adapter, content, mid = await prepare(s)
        original = s.ledger.run
        async def queued(work, *args, **kwargs):
            adapter._owner_unbind_epoch[("qq_official", "owner")] = 1
            return await original(work, *args, **kwargs)
        monkeypatch.setattr(s.ledger, "run", queued)
        speech = [{"message_id": mid, "content_hash": platform_content_fingerprint(content), "transcripts": {"0": "secret"}}]
        assert await adapter.authorize_owner_core(**admission(), speech=speech) is False
        assert "host_audio_transcripts" not in await stored(s, mid)


async def test_signed_long_cjk_speech_writeback_uses_unicode_budget(tmp_path, monkeypatch):
    from config import nekopower_settings as settings
    from pydantic import ValidationError
    async with setup(tmp_path) as s:
        adapter, content, mid = await prepare(s)
        content["attachments"] = [{"type": "audio", "url": f"https://example.com/{i}.wav"} for i in range(8)]
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=? WHERE id=?", (json.dumps(content), mid)))
        speech = [{"message_id": mid, "content_hash": platform_content_fingerprint(content),
                   "transcripts": {str(i): "中" * 1400 for i in range(8)}}]
        assert len(json.dumps(speech)) > settings.PLATFORM_MEDIA_WIRE_CHARS
        assert len(json.dumps(speech, ensure_ascii=False)) < settings.PLATFORM_MEDIA_WIRE_CHARS
        app = FastAPI()
        app.include_router(host_routes.build_platform_internal_router(AsyncMock(return_value=SimpleNamespace(channel_adapter=adapter))))
        monkeypatch.setattr(host_routes, "instance_key", lambda: "speech-key")
        headers = {INTERNAL_SERVICE_HEADER: internal_service_proof("speech-key", "POST", "/internal/platform/authorize", port=TOOL_SERVER_PORT)}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            response = await client.post("/internal/platform/authorize", json={**admission(), "speech": speech}, headers=headers)
        assert response.status_code == 200 and response.json()["authorized"]
        assert (await stored(s, mid))["host_audio_transcripts"] == speech[0]["transcripts"]
        huge = [{**speech[0], "transcripts": {str(i): "中" * settings.PLATFORM_CORE_MAX_TEXT_CHARS for i in range(8)}}]
        with pytest.raises(ValidationError, match="speech_too_large"):
            host_routes.PlatformAdmissionBody(**admission(), speech=huge)

@pytest.mark.parametrize("speech", ["Late owner speech.", ""])
async def test_disconnected_owner_waiter_does_not_advance_cursor_past_asr(tmp_path, monkeypatch, speech):
    async with setup(tmp_path) as s:
        adapter, content, mid = await prepare(s)
        # A retry must clear an earlier no-speech outcome before starting ASR.
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=? WHERE id=?",
            (json.dumps({**content, "host_media_complete": True}), mid)))
        monkeypatch.setattr(host_routes, "instance_key", lambda: "speech-key")
        monkeypatch.setattr(main_routes, "instance_key", lambda: "speech-key")
        app = FastAPI()
        app.include_router(host_routes.build_platform_internal_router(
            AsyncMock(return_value=SimpleNamespace(channel_adapter=adapter))))
        entered, release = asyncio.Event(), asyncio.Event()
        async def transcribe(*args):
            entered.set()
            await release.wait()
            return speech
        resolver = PlatformMediaResolver(transcribe, downloader=AsyncMock(return_value=wav()))
        manager = Manager()
        request = OwnerDialogueRequest(**admission(), request_id="late-voice", text=render_content("", content),
            contents=[content], message_ids=[mid])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            monkeypatch.setattr(main_routes, "get_internal_http_client", lambda: client)
            gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, main_routes._authorize,
                resolve_media=resolver.resolve, persist_speech=main_routes._persist_speech,
                set_media_complete=main_routes._set_media_complete)
            waiter = asyncio.create_task(gateway.submit(request))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                assert (await stored(s, mid))["host_media_complete"] is False
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                # Host treats the dropped connection as an ambiguous terminal reply.
                await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET status='done' WHERE id=?", (mid,)))
                last = await s.seed("Later correction")
                assert (await s.run())["status"] == "empty"
                assert not s.memory.extract_calls
                release.set()
                await asyncio.wait_for(next(iter(gateway.entries.values()))[1], 5)
                saved = await stored(s, mid)
                assert saved["host_media_complete"] is True
                assert saved["host_audio_transcripts"] == ({"0": speech} if speech else {})
                assert platform_content_fingerprint(saved) == platform_content_fingerprint(content)
                assert (await s.run())["status"] == "consolidated"
                assert s.memory.extract_calls[0]["messages"] == ([speech] if speech else []) + ["Later correction"]
                assert (await s.cursor())["last_message_id"] == last
                assert (await s.run())["status"] == "empty"
            finally:
                release.set()
                await asyncio.gather(waiter, *(entry[1] for entry in gateway.entries.values()), return_exceptions=True)


@pytest.mark.parametrize("phase", [False, True])
@pytest.mark.parametrize("failure", [None, RuntimeError("ledger unavailable")])
async def test_media_outcome_write_failure_blocks_core(phase, failure):
    manager = Manager()
    resolved = AsyncMock(return_value={"transcriptions": [{}], "transcripts": [[]],
        "media_texts": [], "guidance": "", "images": []})
    async def complete(request, state):
        if state == phase:
            if isinstance(failure, Exception):
                raise failure
            return failure
        return True
    gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, AsyncMock(return_value=True),
        resolve_media=resolved, set_media_complete=complete)
    request = OwnerDialogueRequest(**admission(), request_id="failed-outcome", text="voice",
        contents=[{"version": 1, "text": "", "attachments": [{"type": "audio"}]}], message_ids=[1])
    result = await gateway.submit(request)
    assert result["reason"] == "session_busy" and result["started"] is False
    assert manager.calls == 0
    assert resolved.await_count == int(phase)
