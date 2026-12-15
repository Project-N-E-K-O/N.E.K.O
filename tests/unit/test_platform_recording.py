"""Composition uses standalone ASR settings, not a desktop session manager."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.agent_server import platform_recording
from main_logic.asr_client import offline
from utils.platform_media import MediaError

pytestmark = pytest.mark.unit


@pytest.fixture
def providers(monkeypatch):
    manager = SimpleNamespace(aensure_region_resolved=AsyncMock(),
        aget_core_config=AsyncMock(return_value={"CORE_API_TYPE": "glm"}))
    monkeypatch.setattr(platform_recording, "get_config_manager", lambda **kwargs: manager)
    monkeypatch.setattr(platform_recording, "aload_global_conversation_settings",
        AsyncMock(return_value={"independentAsrProviderPreference": "faster_whisper"}))
    monkeypatch.setattr(platform_recording, "get_global_language_full", lambda: "zh-CN")
    call = AsyncMock(return_value="识别结果")
    monkeypatch.setattr(offline, "transcribe_recording", call)
    return call


async def test_shared_standalone_asr_route_and_preference(providers):
    assert await platform_recording.transcribe_platform_recording("cat", b"pcm") == "识别结果"
    providers.assert_awaited_once_with("glm", b"pcm", language="zh-CN", provider_preference="faster_whisper")


async def test_asr_errors_expose_only_registered_codes(providers):
    providers.side_effect = offline.AsrOfflineError(offline.ASR_CREDENTIALS_MISSING, "secret endpoint")
    with pytest.raises(MediaError, match="^ASR_CREDENTIALS_MISSING$"):
        await platform_recording.transcribe_platform_recording("cat", b"pcm")
