"""Internal service-only native platform owner dialogue ingress (no browser API)."""
import asyncio

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from config import TOOL_SERVER_PORT
from config import nekopower_settings as settings
from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
from main_routers.shared_state import get_session_manager
from utils.internal_http_client import get_internal_http_client
from utils.instance_access import instance_key, _internal_service_identity

router = APIRouter(prefix="/internal/platform", tags=["internal-platform"])






class OwnerTextBody(BaseModel):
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
    lease_token: str = Field(min_length=1, max_length=128)



async def _authorize(body, *, admission=False, confirmed_unstarted=False):
    try:
        from utils.instance_access import internal_service_proof, INTERNAL_SERVICE_HEADER
        key = await asyncio.to_thread(instance_key)
        path = "/internal/platform/admit" if admission else "/internal/platform/authorize"
        proof = internal_service_proof(key, "POST", path, port=TOOL_SERVER_PORT)
        response = await get_internal_http_client().post(
            f"http://127.0.0.1:{TOOL_SERVER_PORT}{path}",
            json={"character": body.character, "platform": body.platform,
                  "sender_id": body.sender_id, "chat_id": body.chat_id,
                  "lease_token": body.lease_token, "request_id": body.request_id,
                  **({"admission_token": body.admission_token,
                      "confirmed_unstarted": confirmed_unstarted} if admission else {})},
            headers={INTERNAL_SERVICE_HEADER: proof}, timeout=5.0,
        )
        response.raise_for_status()
        result = response.json()
        allowed = result.get("authorized") if isinstance(result, dict) else None
        return allowed if isinstance(allowed, bool) else None
    except Exception:
        # Unavailable is not revoked; the caller may safely retry before ingress.
        return None




async def _admit(body):
    return await _authorize(body, admission=True)


async def _readmit(body):
    # Only the gateway's retained completed task can prove non-execution.
    return await _authorize(body, admission=True, confirmed_unstarted=True)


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
        gateway = OwnerDialogueGateway(get_session_manager, _authorize, admit=_admit, readmit=_readmit)
        request.app.state.platform_dialogue_gateway = gateway
    return await gateway.submit(OwnerDialogueRequest(**body.model_dump()))
