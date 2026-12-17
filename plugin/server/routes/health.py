"""
Health checks and basic routes
"""
from fastapi import APIRouter

from plugin.logging_config import get_logger
from plugin.server.application.contracts import AvailableResponse, ServerInfoResponse
from plugin.server.application.admin.query_service import AdminQueryService
from plugin.server.domain.errors import ServerDomainError
from plugin.utils.time_utils import now_iso
from plugin.server.infrastructure.auth import require_admin
from plugin.server.infrastructure.error_mapping import raise_http_from_domain
from plugin.server.messaging.llm_tool_registry import tool_host_instance_id
from plugin.settings import MARKET_API_URL

router = APIRouter()
logger = get_logger("server.routes.health")
admin_query_service = AdminQueryService()


@router.get("/health")
async def health(market_origin: str | None = None):
    result = {"status": "ok", "time": now_iso(), "host_instance_id": tool_host_instance_id()}
    if market_origin is not None:
        # Compare with the bridge's configured API. Never fetch a caller-supplied URL.
        result["market_matches"] = bool(market_origin) and market_origin == MARKET_API_URL.rstrip("/")
    return result


@router.get("/available")
async def available() -> AvailableResponse:
    try:
        return await admin_query_service.get_available()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/server/info")
async def server_info(_: str = require_admin) -> ServerInfoResponse:
    try:
        return await admin_query_service.get_server_info()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)
