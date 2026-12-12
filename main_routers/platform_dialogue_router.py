"""Internal service-only native platform media and owner dialogue ingress (no browser API)."""
import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from config import TOOL_SERVER_PORT
from config import nekopower_settings as settings
from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest, PlatformSpeechValidationError
from main_routers.shared_state import get_session_manager
from utils.internal_http_client import get_internal_http_client
from utils.instance_access import instance_key, _internal_service_identity

router = APIRouter(prefix="/internal/platform", tags=["internal-platform"])


class PlatformContentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character: str = Field(min_length=1, max_length=128)
    contents: list[dict] = Field(default_factory=list, max_length=settings.PLATFORM_MEDIA_MAX_MESSAGES)

    @field_validator("contents")
    @classmethod
    def bound_contents(cls, value):
        if len(json.dumps(value, ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS:
            raise ValueError("media_input_too_large")
        for content in value:
            attachments = content.get("attachments", [])
            if not isinstance(attachments, list) or not all(isinstance(a, dict) for a in attachments):
                raise ValueError("invalid_attachments")
            if len(attachments) > settings.PLATFORM_INPUT_MAX_ATTACHMENTS:
                raise ValueError("too_many_attachments")
        return value


class MediaBody(PlatformContentBody):
    allow_images: bool = True
    image_offset: int = Field(default=0, ge=0, le=settings.PLATFORM_MEDIA_MAX_IMAGES)
    byte_budget: int = Field(default=settings.PLATFORM_MEDIA_BATCH_BYTES, ge=0, le=settings.PLATFORM_MEDIA_BATCH_BYTES)
    text_budget: int = Field(default=settings.PLATFORM_MEDIA_TEXT_CHARS, ge=0, le=settings.PLATFORM_MEDIA_TEXT_CHARS)


class OwnerTextBody(PlatformContentBody):
    model_config = ConfigDict(extra="forbid")
    character: str = Field(min_length=1, max_length=128)
    platform: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    sender_id: str = Field(min_length=1, max_length=256)
    chat_id: str = Field(min_length=1, max_length=256)
    request_id: str = Field(min_length=1, max_length=256)
    text: str = Field(min_length=1, max_length=settings.PLATFORM_CORE_MAX_TEXT_CHARS)
    memory_text: str | None = Field(default=None, max_length=settings.PLATFORM_CORE_MAX_TEXT_CHARS)
    recover_only: bool = False
    collect_only: bool = False
    message_ids: list[int] = Field(default_factory=list, max_length=settings.PLATFORM_MEDIA_MAX_MESSAGES)
    stored_transcriptions: list[dict[str, str]] = Field(default_factory=list, max_length=settings.PLATFORM_MEDIA_MAX_MESSAGES)

    @field_validator("stored_transcriptions")
    @classmethod
    def bound_stored_transcriptions(cls, value):
        from utils.platform_content import validate_host_transcriptions
        validate_host_transcriptions(value)
        return value


async def _authorize(body, *, speech=None):
    try:
        from utils.instance_access import internal_service_proof, INTERNAL_SERVICE_HEADER
        key = await asyncio.to_thread(instance_key)
        path = "/internal/platform/authorize"
        proof = internal_service_proof(key, "POST", path, port=TOOL_SERVER_PORT)
        response = await get_internal_http_client().post(
            f"http://127.0.0.1:{TOOL_SERVER_PORT}{path}",
            json={"character": body.character, "platform": body.platform,
                  "sender_id": body.sender_id, "chat_id": body.chat_id,
                  **({"speech": speech} if speech else {})},
            headers={INTERNAL_SERVICE_HEADER: proof}, timeout=5.0,
        )
        if speech and response.status_code == 422:
            # Validation is deterministic (including aggregate wire limits),
            # unlike transport/provider unavailability. Never echo the body.
            raise PlatformSpeechValidationError("invalid_platform_speech")
        response.raise_for_status()
        result = response.json()
        allowed = result.get("authorized") if isinstance(result, dict) else None
        return allowed if isinstance(allowed, bool) else None
    except PlatformSpeechValidationError:
        raise
    except Exception:
        # Unavailable is not revoked; the caller may safely retry before ingress.
        return None


async def _persist_speech(body, transcriptions):
    from utils.platform_content import platform_content_fingerprint

    if len(body.message_ids) != len(body.contents) or len(transcriptions) != len(body.contents):
        return False
    speech = [{"message_id": mid, "content_hash": platform_content_fingerprint(content),
               "transcripts": recognized}
              for mid, content, recognized in zip(body.message_ids, body.contents, transcriptions)
              if recognized]
    # Match Host's exact serialized speech-list bound, including JSON escaping
    # and provenance overhead. Split within a row as well as between rows.
    chunks, chunk = [], []
    for row in speech:
        for index, words in row["transcripts"].items():
            item = {**row, "transcripts": {index: words}}
            if len(json.dumps([item], ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS:
                raise PlatformSpeechValidationError("invalid_platform_speech")
            if chunk and chunk[-1]["message_id"] == item["message_id"]:
                candidate = [*chunk[:-1], {**item, "transcripts": {**chunk[-1]["transcripts"], index: words}}]
            else:
                candidate = [*chunk, item]
            if (len(candidate) > settings.PLATFORM_MEDIA_MAX_MESSAGES
                    or len(json.dumps(candidate, ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS):
                chunks.append(chunk)
                chunk = [item]
            else:
                chunk = candidate
    if chunk:
        chunks.append(chunk)
    # Each chunk rechecks authorization and immutable fingerprints. A later
    # failure keeps the call retryable; committed chunks are verified idempotently.
    for chunk in chunks or [[]]:
        result = await _authorize(body, speech=chunk)
        if result is not True:
            return result
    return True


@router.post("/dialogue")
async def owner_dialogue(request: Request, body: OwnerTextBody):
    # Localhost, instance cookies and a user-supplied owner flag are NOT proof.
    # Native loopback skips the instance middleware. Verify the signed proof
    # here too; method, target port, path, expiry and loopback peer are bound.
    key = await asyncio.to_thread(instance_key)
    if _internal_service_identity(request, key) != "internal":
        raise HTTPException(status_code=403, detail="internal_service_required")
    gateway = getattr(request.app.state, "platform_dialogue_gateway", None)
    if gateway is None:
        gateway = OwnerDialogueGateway(get_session_manager, _authorize, resolve_media=_media_service(request).resolve, persist_speech=_persist_speech)
        request.app.state.platform_dialogue_gateway = gateway
    return await gateway.submit(OwnerDialogueRequest(**body.model_dump()))


async def _transcribe_platform_audio(character, pcm):
    # Same routing, provider preference and offline ASR as desktop voice messages.
    from main_routers.audio_message_router import _route_context
    from main_logic.asr_client.offline import resolve_offline_transcriber, AsrOfflineError
    from utils.platform_media import MediaError

    context = await _route_context(character)
    try:
        transcriber = await asyncio.to_thread(
            resolve_offline_transcriber, context["core_type"],
            provider_preference=context["provider_preference"],
        )
        return await transcriber.transcribe(pcm, sample_rate_hz=16000, language=context["language"])
    except AsrOfflineError as exc:
        raise MediaError(exc.code) from None


def _media_service(request):
    from utils.platform_media import PlatformMediaResolver

    service = getattr(request.app.state, "platform_media_resolver", None)
    if service is None:
        service = PlatformMediaResolver(_transcribe_platform_audio)
        request.app.state.platform_media_resolver = service
    return service


@router.post("/media")
async def platform_media(request: Request, body: MediaBody):
    # Service-only extraction; no owner history, memory retrieval or reply generation.
    key = await asyncio.to_thread(instance_key)
    if _internal_service_identity(request, key) != "internal":
        raise HTTPException(status_code=403, detail="internal_service_required")
    try:
        return await _media_service(request).resolve(
            body.character, body.contents, allow_images=body.allow_images, image_offset=body.image_offset,
            byte_budget=body.byte_budget, text_budget=body.text_budget)
    except Exception:
        raise HTTPException(status_code=503, detail="media_unavailable") from None
