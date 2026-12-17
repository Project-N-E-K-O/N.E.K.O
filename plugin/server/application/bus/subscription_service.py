from __future__ import annotations

from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.domain import IO_RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.messaging.bus_subscriptions import new_sub_id
from plugin.settings import PLUGIN_LOG_BUS_SUBSCRIBE_REQUESTS

logger = get_logger("server.application.bus.subscription")

_SUPPORTED_BUSES = frozenset({"messages", "events", "lifecycle", "runs", "export", "conversations"})


def _normalize_bus_name(value: object) -> str:
    if not isinstance(value, str):
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="bus is required",
            status_code=400,
            details={},
        )
    bus = value.strip()
    if bus not in _SUPPORTED_BUSES:
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="bus is required",
            status_code=400,
            details={"supported": sorted(_SUPPORTED_BUSES)},
        )
    return bus


def _normalize_deliver(value: object) -> str:
    deliver = str(value or "delta").strip()
    if deliver != "delta":
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="Only deliver=delta is supported",
            status_code=400,
            details={},
        )
    return deliver


def _normalize_rules(value: object) -> list[str]:
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else ["add"]
    if isinstance(value, list):
        normalized: list[str] = []
        for item in value:
            stripped = str(item).strip()
            if stripped:
                normalized.append(stripped)
        return normalized if normalized else ["add"]
    return ["add"]


def _normalize_timeout(value: object) -> float:
    if isinstance(value, bool):
        return 5.0
    if isinstance(value, (int, float)):
        timeout = float(value)
        return timeout if timeout > 0 else 5.0
    return 5.0


_CONVERSATION_RULES = frozenset({
    "record", "message.updated", "input.submitted", "reply.started", "reply.updated",
    "reply.closed", "playback.started", "playback.stopped",
})


def _conversation_subscription(
    contract: object, rules: object, filters: object, view: object
) -> tuple[list[str], dict[str, object], bool]:
    from pydantic import ValidationError
    from plugin.message_plane.protocol import ConversationGetArgs

    def invalid(message: str) -> None:
        raise ServerDomainError(code="INVALID_ARGUMENT", message=message, status_code=400, details={})

    if contract != "conversations_v2":
        invalid("unsupported conversation contract")
    if not isinstance(rules, list) or not rules or any(not isinstance(x, str) or x not in _CONVERSATION_RULES for x in rules):
        invalid("invalid conversation rules")
    if not isinstance(view, bool):
        invalid("view must be boolean")
    if filters is None:
        filters = {}
    if not isinstance(filters, dict) or any(k not in {"character", "role", "kind", "input_source", "origin_kind"} for k in filters):
        invalid("invalid conversation filters")
    try:
        ConversationGetArgs.model_validate(filters)
    except ValidationError:
        invalid("invalid conversation filters")
    for rule in rules:
        if rule.startswith("playback.") and any(k in filters for k in ("role", "kind", "input_source", "origin_kind")):
            invalid("filters do not apply to playback")
        if rule.startswith("reply.") and ("kind" in filters or "input_source" in filters or filters.get("role") not in (None, "assistant")):
            invalid("filters do not apply to replies")
        if rule == "input.submitted" and ("kind" in filters or "origin_kind" in filters or filters.get("role") not in (None, "user")):
            invalid("filters do not apply to input")
    if filters.get("role") == "user" and "origin_kind" in filters:
        invalid("origin_kind does not apply to user messages")
    if filters.get("role") in ("assistant", "instruction") and "input_source" in filters:
        invalid("input_source applies to user messages")
    return list(dict.fromkeys(rules)), dict(filters), view


class BusSubscriptionService:
    def subscribe(
        self,
        *,
        from_plugin: str,
        bus: object,
        deliver: object,
        rules: object,
        debounce_ms: object,
        timeout: object,
        contract: object = None,
        filters: object = None,
        view: object = False,
    ) -> dict[str, object]:
        if not isinstance(from_plugin, str) or not from_plugin:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="from_plugin is required",
                status_code=400,
                details={},
            )

        normalized_bus = _normalize_bus_name(bus)
        normalized_deliver = _normalize_deliver(deliver)
        normalized_rules = _normalize_rules(rules)
        normalized_timeout = _normalize_timeout(timeout)
        if normalized_bus == "conversations":
            normalized_rules, normalized_filters, normalized_view = _conversation_subscription(
                contract, rules, filters, view
            )
        elif contract is not None or filters is not None or view not in (False, None):
            raise ServerDomainError(code="INVALID_ARGUMENT", message="invalid bus contract", status_code=400, details={})
        else:
            normalized_filters = {}
            normalized_view = False
        sub_id = new_sub_id()

        host_instance_id: str | None = None
        host_lookup_failed = False
        sender_lookup_failed = False
        host_obj: object | None = None
        acquire_hosts_lock = getattr(state, "acquire_plugin_hosts_read_lock", None)
        if callable(acquire_hosts_lock):
            try:
                with acquire_hosts_lock():
                    host_obj = state.plugin_hosts.get(from_plugin)
            except Exception:
                host_lookup_failed = True

        raw_hid = getattr(host_obj, "_host_instance_id", None) if host_obj is not None else None
        if isinstance(raw_hid, str) and raw_hid:
            host_instance_id = raw_hid
        else:
            dl_sender: object | None = None
            get_downlink_sender = getattr(state, "get_downlink_sender", None)
            if callable(get_downlink_sender):
                try:
                    dl_sender = get_downlink_sender(from_plugin)
                except Exception:
                    sender_lookup_failed = True
            sender_owner = getattr(dl_sender, "__self__", None)
            raw_sender_hid = getattr(sender_owner, "_host_instance_id", None)
            if isinstance(raw_sender_hid, str) and raw_sender_hid:
                host_instance_id = raw_sender_hid
            elif host_lookup_failed or sender_lookup_failed:
                # Never silently save an untagged subscription when host lookup failed
                # and we cannot verify that the caller is a dedicated host via a bound sender.
                is_confirmed_dedicated = (
                    not sender_lookup_failed
                    and dl_sender is not None
                    and getattr(host_obj, "isolation_mode", None) != "shared"
                )
                if not is_confirmed_dedicated:
                    raise ServerDomainError(
                        code="BUSY",
                        message="Plugin host state temporarily unavailable for bus subscription",
                        status_code=503,
                        details={"plugin_id": from_plugin, "bus": normalized_bus},
                    )

        info: dict[str, object] = {
            "from_plugin": from_plugin,
            "bus": normalized_bus,
            "rules": normalized_rules,
            "deliver": normalized_deliver,
            "debounce_ms": debounce_ms,
            "timeout": normalized_timeout,
        }
        if host_instance_id is not None:
            info["host_instance_id"] = host_instance_id
        if normalized_bus == "conversations":
            info.update(contract="conversations_v2", filters=normalized_filters, view=normalized_view)

        try:
            state.add_bus_subscription(normalized_bus, sub_id, info)
            current_rev = int(state.get_bus_rev(normalized_bus))
        except OverflowError as exc:
            raise ServerDomainError(
                code="BUSY", message="Conversation subscription capacity exhausted",
                status_code=429,
            ) from exc
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "subscribe failed: from_plugin={}, bus={}, err_type={}, err={}",
                from_plugin,
                normalized_bus,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="BUS_SUBSCRIBE_FAILED",
                message="Failed to subscribe bus events",
                status_code=500,
                details={"bus": normalized_bus, "error_type": type(exc).__name__},
            ) from exc

        if PLUGIN_LOG_BUS_SUBSCRIBE_REQUESTS:
            logger.info(
                "BUS_SUBSCRIBE ok: from_plugin={}, bus={}, sub_id={}",
                from_plugin,
                normalized_bus,
                sub_id,
            )
        return {"ok": True, "sub_id": sub_id, "bus": normalized_bus, "rev": current_rev}

    def unsubscribe(
        self,
        *,
        from_plugin: str,
        bus: object,
        sub_id: object,
    ) -> dict[str, object]:
        if not isinstance(from_plugin, str) or not from_plugin:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="from_plugin is required",
                status_code=400,
                details={},
            )

        normalized_bus = _normalize_bus_name(bus)
        if not isinstance(sub_id, str) or not sub_id:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="bus and sub_id are required",
                status_code=400,
                details={},
            )

        try:
            if normalized_bus == "conversations":
                removed = state.remove_bus_subscription(
                    normalized_bus, sub_id, from_plugin=from_plugin,
                )
            else:
                removed = bool(state.remove_bus_subscription(normalized_bus, sub_id))
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "unsubscribe failed: from_plugin={}, bus={}, sub_id={}, err_type={}, err={}",
                from_plugin,
                normalized_bus,
                sub_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="BUS_UNSUBSCRIBE_FAILED",
                message="Failed to unsubscribe bus events",
                status_code=500,
                details={"bus": normalized_bus, "sub_id": sub_id, "error_type": type(exc).__name__},
            ) from exc

        if PLUGIN_LOG_BUS_SUBSCRIBE_REQUESTS:
            logger.info(
                "BUS_UNSUBSCRIBE: from_plugin={}, bus={}, sub_id={}, ok={}",
                from_plugin,
                normalized_bus,
                sub_id,
                removed,
            )
        return {"ok": removed, "sub_id": sub_id, "bus": normalized_bus}
