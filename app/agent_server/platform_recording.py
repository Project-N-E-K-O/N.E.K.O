"""Composition-only bridge to the existing standalone recording ASR (not realtime)."""
from utils.config_manager import get_config_manager
from utils.preferences import aload_global_conversation_settings
from utils.conversation_settings_constants import normalize_independent_asr_provider_preference_handshake
from utils.language_utils import get_global_language_full


async def transcribe_platform_recording(character, pcm):
    from main_logic.asr_client.offline import transcribe_recording, AsrOfflineError, ASR_OFFLINE_ERROR_CODES
    from utils.platform_media import MediaError
    manager = get_config_manager(migrate=False)
    await manager.aensure_region_resolved()
    core = await manager.aget_core_config()
    preferences = await aload_global_conversation_settings()
    preference = normalize_independent_asr_provider_preference_handshake(
        preferences.get("independentAsrProviderPreference", "auto"))
    try:
        return await transcribe_recording(
            str(core.get("CORE_API_TYPE") or "").strip().lower(), pcm,
            language=get_global_language_full(), provider_preference=preference)
    except AsrOfflineError as exc:
        code = exc.code if exc.code in ASR_OFFLINE_ERROR_CODES else "ASR_OFFLINE_PROVIDER_FAILED"
        raise MediaError(code) from None
