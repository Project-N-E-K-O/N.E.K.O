from __future__ import annotations

from plugin.core.state import GlobalState, state
from plugin.logging_config import get_logger
from plugin.server.domain import IO_RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError

logger = get_logger("server.application.bus.mutation")


def _extract_record_owner(rec: dict[str, object]) -> str | None:
    if "plugin_id" in rec:
        owner = rec.get("plugin_id")
        return owner if isinstance(owner, str) and owner else None
    payload = rec.get("payload")
    if isinstance(payload, dict) and "plugin_id" in payload:
        owner = payload.get("plugin_id")
        return owner if isinstance(owner, str) and owner else None
    index = rec.get("index")
    if isinstance(index, dict):
        owner = index.get("plugin_id")
        return owner if isinstance(owner, str) and owner else None
    return None


def _verify_record_ownership(
    records: list[dict[str, object]],
    *,
    matches_fn,
    from_plugin: str,
    kind: str,
    field_name: str,
    identifier: str,
) -> bool:
    """Return True if owned matching records exist, False if none exist; raise on foreign ownership."""
    matched_any = False
    for rec in records:
        if not isinstance(rec, dict) or not matches_fn(rec):
            continue
        matched_any = True
        owner = _extract_record_owner(rec)
        if not isinstance(owner, str) or owner != from_plugin:
            raise ServerDomainError(
                code="PERMISSION_DENIED",
                message=f"Permission denied: cannot delete {kind} belonging to another plugin",
                status_code=403,
                details={field_name: identifier, "from_plugin": from_plugin},
            )
    return matched_any


class BusMutationService:
    def delete_message(self, message_id: str, *, from_plugin: str | None = None) -> bool:
        if not isinstance(message_id, str) or not message_id:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="message_id is required",
                status_code=400,
                details={},
            )
        try:
            if from_plugin is not None:
                if not _verify_record_ownership(
                    state.list_message_records(),
                    matches_fn=lambda rec: GlobalState._extract_message_id(rec) == message_id,
                    from_plugin=from_plugin,
                    kind="message",
                    field_name="message_id",
                    identifier=message_id,
                ):
                    return False
            return bool(state.delete_message(message_id))
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "delete_message failed: message_id={}, err_type={}, err={}",
                message_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="MESSAGE_DELETE_FAILED",
                message="Failed to delete message",
                status_code=500,
                details={"message_id": message_id, "error_type": type(exc).__name__},
            ) from exc

    def delete_event(self, event_id: str, *, from_plugin: str | None = None) -> bool:
        if not isinstance(event_id, str) or not event_id:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="event_id is required",
                status_code=400,
                details={},
            )
        try:
            if from_plugin is not None:
                if not _verify_record_ownership(
                    state.list_event_records(),
                    matches_fn=lambda rec: GlobalState._extract_bus_record_id(rec, "event_id") == event_id,
                    from_plugin=from_plugin,
                    kind="event",
                    field_name="event_id",
                    identifier=event_id,
                ):
                    return False
            return bool(state.delete_event(event_id))
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "delete_event failed: event_id={}, err_type={}, err={}",
                event_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="EVENT_DELETE_FAILED",
                message="Failed to delete event",
                status_code=500,
                details={"event_id": event_id, "error_type": type(exc).__name__},
            ) from exc

    def delete_lifecycle(self, lifecycle_id: str, *, from_plugin: str | None = None) -> bool:
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="lifecycle_id is required",
                status_code=400,
                details={},
            )
        try:
            if from_plugin is not None:
                if not _verify_record_ownership(
                    state.list_lifecycle_records(),
                    matches_fn=lambda rec: GlobalState._extract_bus_record_id(rec, "lifecycle_id") == lifecycle_id,
                    from_plugin=from_plugin,
                    kind="lifecycle record",
                    field_name="lifecycle_id",
                    identifier=lifecycle_id,
                ):
                    return False
            return bool(state.delete_lifecycle(lifecycle_id))
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "delete_lifecycle failed: lifecycle_id={}, err_type={}, err={}",
                lifecycle_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="LIFECYCLE_DELETE_FAILED",
                message="Failed to delete lifecycle record",
                status_code=500,
                details={"lifecycle_id": lifecycle_id, "error_type": type(exc).__name__},
            ) from exc
