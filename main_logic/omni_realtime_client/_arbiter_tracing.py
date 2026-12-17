# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Decision-trace helpers for ``RealtimeResponseArbiter``.

Internal mixin composed by ``main_logic.omni_realtime_client._response_arbiter``.
Patchable symbols on ``_response_arbiter`` (such as ``logger`` and
``_TRACE_CONTENT_KEY_LIMIT``) are resolved lazily via function-local
``from . import _response_arbiter as _arbiter_facade`` imports.
"""

from __future__ import annotations

from typing import Any

from ._arbiter_types import _QueuedResponse


class _ArbiterTracingMixin:
    # -- decision trace ---------------------------------------------------
    # Every helper below is reached only from inside an ``if self._trace:``
    # guard, reads state without changing it, and swallows its own errors.

    def _trace_decision(self, decision: str, fields: dict[str, Any]) -> None:
        """Emit one ``[arbiter-trace]`` record; tracing never raises."""
        from . import _response_arbiter as _arbiter_facade

        try:
            record: dict[str, Any] = {"t": _arbiter_facade.trace_now(), "decision": decision}
            if self._trace_tag is not None:
                record["cid"] = self._trace_tag
            generation_of = self._trace_generation
            if generation_of is not None:
                try:
                    record["gen"] = generation_of()
                except Exception:
                    # The generation is optional context; a transport that cannot
                    # report it must not cost the rest of the record.
                    pass
            record.update(fields)
            _arbiter_facade.logger.info(
                "%s%s",
                _arbiter_facade.ARBITER_TRACE_PREFIX,
                _arbiter_facade.trace_json(record),
            )
        except Exception:
            return

    @staticmethod
    def _trace_owner_fields(owner: _QueuedResponse | None) -> dict[str, Any]:
        if owner is None:
            return {"owner_source": None, "owner_response_id": None}
        return {
            "owner_source": owner.source,
            "owner_response_id": owner.response_id,
            "owner_started": owner.ticket.started.done(),
        }

    def _trace_item_created(
        self,
        event: Any,
        current: _QueuedResponse | None,
        outcome: str,
    ) -> None:
        try:
            item = event.get("item") if isinstance(event, dict) else None
            if not isinstance(item, dict):
                item = {}
            self._trace_decision(
                "item_created",
                {
                    "outcome": outcome,
                    "matched": outcome == "matched",
                    "source": current.source if current is not None else None,
                    "expected_item_id": (
                        current.expected_item_id if current is not None else None
                    ),
                    "received_item_id": item.get("id"),
                    "received_role": item.get("role"),
                },
            )
        except Exception:
            return

    def _trace_created(
        self,
        event: Any,
        owner: _QueuedResponse | None,
        outcome: str,
    ) -> None:
        try:
            fields: dict[str, Any] = {
                "outcome": outcome,
                "response.id": self._event_response_id(event),
            }
            fields.update(self._trace_owner_fields(owner))
            self._trace_decision("created", fields)
        except Exception:
            return

    def _trace_content_rejection(
        self, owner: _QueuedResponse | None
    ) -> tuple[str, str | None]:
        """Name the first clause of ``notify_response_content``'s refusal.

        Evaluated in the same order as that condition, from plain reads only:
        the two window checks there clear expired deadlines as a side effect,
        so this reads the deadline fields they leave behind instead of calling
        them again.
        """

        if owner is None:
            return (
                "rejected_no_owner",
                "current_pre_create" if self._current is not None else "idle",
            )
        if self._current is not owner:
            return "rejected_no_owner", "owner_not_current"
        if owner.ticket.started.done():
            return "ignored_other", "owner_already_started"
        if not owner.response_send_started:
            return "rejected_not_sent", None
        if owner.interrupted:
            return "ignored_other", "owner_interrupted"
        if owner.server_vad_won_during_response_send:
            return "ignored_other", "server_vad_won_during_send"
        if self._server_vad_response_pending:
            return "ignored_other", "server_vad_pending"
        if self._retired_created_deadline is not None:
            return "ignored_other", "retired_created_window"
        return "ignored_other", "idless_server_response_live"

    def _trace_content(self, event: Any, outcome: str, reason: str | None) -> None:
        """Record a content-start decision, once per distinct refusal.

        A refusal repeats for every delta of a stream, so only its first
        occurrence per (outcome, reason, type, response id, owner) is logged.
        An acceptance happens at most once per owner and is always logged.
        """
        from . import _response_arbiter as _arbiter_facade

        try:
            owner = self._response_owner
            event_type = event.get("type") if isinstance(event, dict) else None
            response_id = self._content_event_response_id(event)
            if outcome != "accepted":
                key = (outcome, reason, event_type, response_id, id(owner))
                if key in self._trace_content_keys:
                    return
                if len(self._trace_content_keys) >= _arbiter_facade._TRACE_CONTENT_KEY_LIMIT:
                    self._trace_content_keys.clear()
                self._trace_content_keys.add(key)
            fields: dict[str, Any] = {
                "outcome": outcome,
                "reason": reason,
                "event_type": event_type,
                "response_id": response_id,
                "call_id": event.get("call_id") if isinstance(event, dict) else None,
                "route": self._protocol_capabilities.route_key,
            }
            fields.update(self._trace_owner_fields(owner))
            self._trace_decision("content", fields)
        except Exception:
            return

    def _trace_terminal(
        self,
        event: Any,
        owner: _QueuedResponse | None,
        outcome: str,
        owner_was_unannounced: bool,
        extra: dict[str, Any] | None = None,
    ) -> None:
        try:
            payload = event if isinstance(event, dict) else {}
            response = payload.get("response")
            fields: dict[str, Any] = {
                "outcome": outcome,
                "event_type": payload.get("type"),
                "response_id": self._content_event_response_id(payload),
                "response.id": self._event_response_id(payload),
                "status": (
                    response.get("status") if isinstance(response, dict) else None
                ),
                "owner_was_unannounced": owner_was_unannounced,
                "server_response_ids": len(self._server_response_ids),
            }
            fields.update(self._trace_owner_fields(owner))
            if extra:
                fields.update(extra)
            self._trace_decision("terminal", fields)
        except Exception:
            return

    def _trace_error(
        self,
        event_id: str | None,
        target: _QueuedResponse | None,
        outcome: str,
    ) -> None:
        try:
            fields: dict[str, Any] = {
                "outcome": outcome,
                "event_id": event_id,
                "target_source": target.source if target is not None else None,
                "target_response_id": (
                    target.response_id if target is not None else None
                ),
            }
            fields.update(self._trace_owner_fields(self._response_owner))
            self._trace_decision("error", fields)
        except Exception:
            return

    def _trace_escalation(
        self,
        reason: str,
        observed: _QueuedResponse | None,
        outcome: str,
        blocker: str | None = None,
    ) -> None:
        try:
            fields: dict[str, Any] = {
                "outcome": outcome,
                "reason": reason,
                "blocker": blocker,
                "fail_open": self._fail_open,
                "observed_source": observed.source if observed is not None else None,
                "observed_response_id": (
                    observed.response_id if observed is not None else None
                ),
                "current_source": (
                    self._current.source if self._current is not None else None
                ),
            }
            fields.update(self._trace_owner_fields(self._response_owner))
            self._trace_decision("escalate", fields)
        except Exception:
            return
