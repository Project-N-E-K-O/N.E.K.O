"""Bounded signed speech writeback and recovery across partial commits."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from config import MAIN_SERVER_PORT, TOOL_SERVER_PORT
from config import nekopower_settings as settings
from main_logic.platform_gateway import OwnerDialogueGateway
from main_routers import platform_dialogue_router as routes
from tests.unit.test_platform_core_gateway import Manager, request

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_writeback_splits_one_row_without_changing_indices_or_words(monkeypatch):
    from app.agent_server.api_platform_adapters import PlatformAdmissionBody
    from utils.platform_content import platform_content_fingerprint
    content = {"attachments": [{"type": "audio", "url": str(i)} for i in range(8)]}
    words = {str(i): ('"\\\n' * 4000) for i in range(8)}
    original = copy.deepcopy(words)
    body = request(contents=[content], message_ids=[91])
    calls = []
    async def authorize(body, *, speech):
        calls.append(copy.deepcopy(speech))
        assert len(json.dumps(speech, ensure_ascii=False)) <= settings.PLATFORM_MEDIA_WIRE_CHARS
        PlatformAdmissionBody(character=body.character, platform=body.platform,
            sender_id=body.sender_id, chat_id=body.chat_id, speech=speech)
        return True
    monkeypatch.setattr(routes, "_authorize", authorize)
    assert await routes._persist_speech(body, [words]) is True
    assert len(calls) > 1 and words == original
    recovered = {}
    for chunk in calls:
        assert len(chunk) == 1
        item, = chunk
        assert item["message_id"] == 91 and item["content_hash"] == platform_content_fingerprint(content)
        assert not recovered.keys() & item["transcripts"].keys()
        recovered.update(item["transcripts"])
    assert recovered == original


@pytest.mark.parametrize("escaped", [False, True])
@pytest.mark.parametrize("fail_second_chunk", [False, True])
async def test_partial_signed_writeback_recovers_remaining_speech_before_rejection(
        tmp_path, monkeypatch, escaped, fail_second_chunk):
    from app.agent_server import api_platform_adapters as host_routes
    from tests.unit.nekopower.test_platform_speech_writeback import setup, prepare, stored, admission
    from tests.unit.test_platform_media_understanding import wav
    from utils.platform_content import render_platform_content
    from utils.platform_media import PlatformMediaResolver
    from utils.instance_access import internal_service_proof, INTERNAL_SERVICE_HEADER
    async with setup(tmp_path) as state:
        adapter, content, mid = await prepare(state)
        contents, mids = [content], [mid]
        for index in range(6):
            content = {"version": 1, "text": "", "attachments": [{"type": "audio", "url": f"voice-{index}"}]}
            mid = await state.seed(render_platform_content("", content))
            await state.ledger.run(lambda c, content=content, mid=mid: c.execute(
                "UPDATE channel_messages SET content_json=?,status='running' WHERE id=?", (json.dumps(content), mid)))
            contents.append(content)
            mids.append(mid)
        words = ('"' if escaped else 'x') * 13000
        asr = AsyncMock(side_effect=["x" * 16001, *[words] * 5, "remember I drink tea"])
        resolver = PlatformMediaResolver(asr, downloader=AsyncMock(return_value=wav()))
        manager = Manager()
        monkeypatch.setattr(host_routes, "instance_key", lambda: "speech-key")
        monkeypatch.setattr(routes, "instance_key", lambda: "speech-key")
        host = FastAPI()
        host.include_router(host_routes.build_platform_internal_router(
            AsyncMock(return_value=SimpleNamespace(channel_adapter=adapter))))
        app = FastAPI()
        app.include_router(routes.router)
        app.state.platform_dialogue_gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, routes._authorize,
            resolve_media=resolver.resolve, persist_speech=routes._persist_speech)
        writes = []
        failed = False
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as host_client:
            async def post(url, **kwargs):
                nonlocal failed
                speech = kwargs["json"].get("speech")
                if speech:
                    writes.append(copy.deepcopy(speech))
                    assert len(json.dumps(speech, ensure_ascii=False)) <= settings.PLATFORM_MEDIA_WIRE_CHARS
                    if fail_second_chunk and len(writes) == (3 if escaped else 2) and not failed:
                        failed = True
                        return httpx.Response(503, request=httpx.Request("POST", url))
                return await host_client.post(url, **kwargs)
            monkeypatch.setattr(routes, "get_internal_http_client", lambda: SimpleNamespace(post=post))
            body = {**admission(), "request_id": "chunked-asr", "text": "metadata",
                    "contents": contents, "message_ids": mids}
            proof = internal_service_proof("speech-key", "POST", "/internal/platform/dialogue", port=MAIN_SERVER_PORT)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                        base_url=f"http://127.0.0.1:{MAIN_SERVER_PORT}") as client:
                response = await client.post("/internal/platform/dialogue", json=body, headers={INTERNAL_SERVICE_HEADER: proof})
                assert response.status_code == 200
                if fail_second_chunk:
                    assert response.json()["reason"] == "session_busy"
                    assert not response.json()["started"] and manager.calls == 0
                    body["stored_transcriptions"] = [(await stored(state, mid)).get("host_audio_transcripts", {}) for mid in mids]
                    assert any(body["stored_transcriptions"]) and not body["stored_transcriptions"][-1]
                    if escaped:
                        assert len(json.dumps(body["stored_transcriptions"], ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS
                    response = await client.post("/internal/platform/dialogue", json=body, headers={INTERNAL_SERVICE_HEADER: proof})
                    assert response.status_code == 200
                assert response.json()["reason"] == "invalid_core_input"
                assert not response.json()["started"] and manager.calls == 0
        assert asr.await_count == 7
        assert "host_audio_transcripts" not in await stored(state, mids[0])
        for mid in mids[1:-1]:
            assert (await stored(state, mid))["host_audio_transcripts"] == {"0": words}
        assert (await stored(state, mids[-1]))["host_audio_transcripts"] == {"0": "remember I drink tea"}


@pytest.mark.parametrize("speech", [[{"0": "x" * 16001}], [{str(i): "x" for i in range(9)}],
    [{"00": "x"}], [{"8": "x"}], [{"0": " "}], [{"0": "x"} for _ in range(9)]])
async def test_durable_speech_hints_keep_per_item_and_global_count_bounds(speech):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        routes.OwnerTextBody(character="cat", platform="qq_official", sender_id="owner", chat_id="owner",
            request_id="bad", text="metadata", stored_transcriptions=speech)
