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
"""Pure projection and response-normalization helpers for compact chat-toolbar plugin proxies.

Kept separate from ``main_routers/agent_router.py`` (mirroring ``familiar_counts.py``) so
the HTTP proxy routes stay concise and every projection/eligibility invariant can be
unit-tested directly without spinning up upstream servers.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

import httpx2 as httpx

SAFE_ID_RE = re.compile(r"^(?!\.+$)[A-Za-z0-9._-]{1,128}$")
TOOLBAR_DEFAULT_ACTIONS = frozenset({"auto", "quick_actions", "entry", "panel", "toggle"})
TOOLBAR_MOTIF_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TOOLBAR_ATTENTION_STATUSES = frozenset({"dependencies_pending", "load_failed", "source_missing"})
TOOLBAR_RUNNABLE_STATUSES = frozenset({"running", "standby"})
TOOLBAR_RUN_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "canceled", "timeout"})
TOOLBAR_RUN_POLL_INTERVAL_S = 0.15
TOOLBAR_RUN_POLL_TIMEOUT_S = 20.0
TOOLBAR_SUMMARY_MAX_CHARS = 400


def valid_toolbar_plugin_id(value: object) -> bool:
    """Reject empty, non-safe, or leading-underscore console-internal IDs."""
    return isinstance(value, str) and bool(SAFE_ID_RE.match(value)) and not value.startswith("_")


def valid_toolbar_entry_id(value: object) -> bool:
    return isinstance(value, str) and bool(SAFE_ID_RE.match(value))


def normalize_toolbar_config(raw: object) -> dict[str, str] | None:
    """Validate and normalize optional ``plugin.toolbar`` hints from plugin metadata."""
    if not isinstance(raw, Mapping):
        return None
    normalized: dict[str, str] = {}
    raw_action = raw.get("default_action")
    if isinstance(raw_action, str):
        action = raw_action.strip().lower()
        if action in TOOLBAR_DEFAULT_ACTIONS:
            normalized["default_action"] = action
    raw_entry = raw.get("entry_id")
    if isinstance(raw_entry, str):
        entry_id = raw_entry.strip()
        if valid_toolbar_entry_id(entry_id) and normalized.get("default_action") == "entry":
            normalized["entry_id"] = entry_id
    raw_motif = raw.get("motif")
    if isinstance(raw_motif, str):
        motif = raw_motif.strip().lower()
        if TOOLBAR_MOTIF_RE.match(motif):
            normalized["motif"] = motif
    return normalized or None


def is_toolbar_entry_eligible(
    entry: Mapping[str, Any],
    *,
    toolbar_entry_id: str | None = None,
) -> bool:
    """Return True only when an entry is explicitly opt-in and provably zero-required-param."""
    entry_id = str(entry.get("id") or "").strip()
    if not valid_toolbar_entry_id(entry_id):
        return False
    if entry.get("has_required_params") is not False:
        return False
    return entry.get("quick_action") is True or (
        toolbar_entry_id is not None and entry_id == toolbar_entry_id
    )


def project_toolbar_plugin(raw_plugin: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project one plugin summary row into the compact chat-toolbar contract."""
    plugin_id = str(raw_plugin.get("id") or "").strip()
    if not valid_toolbar_plugin_id(plugin_id):
        return None

    toolbar = normalize_toolbar_config(raw_plugin.get("toolbar"))
    toolbar_entry_id = toolbar.get("entry_id") if toolbar else None

    quick_candidates: list[tuple[int, int, dict[str, Any]]] = []
    raw_entries = raw_plugin.get("entries")
    if isinstance(raw_entries, list):
        for idx, entry in enumerate(raw_entries):
            if not isinstance(entry, Mapping):
                continue
            if not is_toolbar_entry_eligible(entry, toolbar_entry_id=toolbar_entry_id):
                continue
            entry_id = str(entry.get("id") or "").strip()
            raw_cfg = entry.get("quick_action_config")
            icon: str | None = None
            priority = 0
            if isinstance(raw_cfg, Mapping):
                raw_icon = raw_cfg.get("icon")
                if isinstance(raw_icon, str) and raw_icon.strip():
                    icon = raw_icon.strip()
                raw_priority = raw_cfg.get("priority", 0)
                if not isinstance(raw_priority, bool):
                    try:
                        priority = int(raw_priority)
                    except (TypeError, ValueError, OverflowError):
                        priority = 0
            item: dict[str, Any] = {
                "id": entry_id,
                "name": str(entry.get("name") or entry_id),
                "description": str(entry.get("description") or ""),
                "priority": priority,
            }
            if icon is not None:
                item["icon"] = icon
            quick_candidates.append((-priority, idx, item))

    quick_candidates.sort(key=lambda row: (row[0], row[1]))
    return {
        "id": plugin_id,
        "name": str(raw_plugin.get("name") or plugin_id),
        "description": str(raw_plugin.get("description") or ""),
        "short_description": str(raw_plugin.get("short_description") or ""),
        "status": str(raw_plugin.get("status") or "stopped"),
        "has_panel": bool(raw_plugin.get("has_panel")),
        "in_development": bool(raw_plugin.get("in_development")),
        "toolbar": toolbar,
        "quick_actions": [row[2] for row in quick_candidates],
    }


def extract_upstream_error(resp: httpx.Response, *, default_code: str) -> tuple[str, str]:
    """Extract structured ``(code, message)`` from an upstream plugin-server error response."""
    header_code = (resp.headers.get("X-Error-Code") or "").strip()
    code = header_code or default_code
    message = f"user_plugin server responded {resp.status_code}"
    try:
        body = resp.json()
    except Exception:
        body = None
    if isinstance(body, Mapping):
        detail = body.get("detail")
        if isinstance(detail, Mapping):
            code = str(detail.get("error_code") or detail.get("code") or code)
            msg_candidate = detail.get("detail") or detail.get("message") or detail.get("error")
            if isinstance(msg_candidate, str) and msg_candidate.strip():
                message = msg_candidate.strip()
        elif isinstance(detail, str) and detail.strip():
            message = detail.strip()
        else:
            body_code = body.get("error_code") or body.get("code")
            if isinstance(body_code, str) and body_code.strip():
                code = body_code.strip()
            msg_candidate = body.get("error") or body.get("message")
            if isinstance(msg_candidate, str) and msg_candidate.strip():
                message = msg_candidate.strip()
    return code, message


def truncate_toolbar_summary(text: str, limit: int = TOOLBAR_SUMMARY_MAX_CHARS) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(1, limit - 1)].rstrip() + "…"


_TRIGGER_RESPONSE_BOILERPLATE = "Structured response from trigger_plugin"
_SUMMARY_TEXT_KEYS = ("summary", "message", "text", "title", "result")


def _extract_mapping_summary(mapping: Mapping[str, Any]) -> str | None:
    for key in _SUMMARY_TEXT_KEYS:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return truncate_toolbar_summary(val)
    return None


def extract_run_export_summary(
    export_payload: object,
    *,
    fallback_message: object = None,
) -> str:
    """Extract a concise human-readable summary (<= 400 chars) from ``GET /runs/{id}/export``."""
    items = export_payload.get("items") if isinstance(export_payload, Mapping) else None
    if isinstance(items, list) and items:
        ordered = [
            item for item in items if isinstance(item, Mapping) and item.get("category") != "system"
        ] + [
            item for item in items if isinstance(item, Mapping) and item.get("category") == "system"
        ]
        for item in ordered:
            item_type = str(item.get("type") or "")
            if item_type == "text":
                for key in ("text", "description", "label"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip():
                        return truncate_toolbar_summary(val)
            elif item_type == "json":
                json_data = item.get("json")
                if isinstance(json_data, Mapping):
                    # Standard plugin response envelope (ok(data=..., message=...)) wraps the
                    # entry payload under json["data"], while RunManager sets a generic
                    # description ("Structured response from trigger_plugin"). Inspect data
                    # first so real entry results are never shadowed by boilerplate.
                    if "data" in json_data:
                        envelope_data = json_data.get("data")
                        if isinstance(envelope_data, str) and envelope_data.strip():
                            return truncate_toolbar_summary(envelope_data)
                        if isinstance(envelope_data, Mapping):
                            nested = _extract_mapping_summary(envelope_data)
                            if nested is not None:
                                return nested
                    top_level = _extract_mapping_summary(json_data)
                    if top_level is not None:
                        return top_level
                    if "data" in json_data:
                        envelope_data = json_data.get("data")
                        if envelope_data is not None and envelope_data != {} and envelope_data != []:
                            try:
                                return truncate_toolbar_summary(
                                    json.dumps(envelope_data, ensure_ascii=False)
                                )
                            except (TypeError, ValueError):
                                pass
                is_trigger_response = (
                    item.get("label") == "trigger_response"
                    and item.get("description") == _TRIGGER_RESPONSE_BOILERPLATE
                )
                if not is_trigger_response:
                    for key in ("description", "label"):
                        val = item.get(key)
                        if isinstance(val, str) and val.strip():
                            return truncate_toolbar_summary(val)
                if json_data is not None and not is_trigger_response:
                    try:
                        return truncate_toolbar_summary(json.dumps(json_data, ensure_ascii=False))
                    except (TypeError, ValueError):
                        pass
            else:
                for key in ("description", "label", "url"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip():
                        return truncate_toolbar_summary(val)
    if isinstance(fallback_message, str) and fallback_message.strip():
        return truncate_toolbar_summary(fallback_message)
    return ""


def extract_run_terminal_error(
    run_record: Mapping[str, Any] | None,
    *,
    run_status: str,
) -> tuple[str, str]:
    """Extract ``(code, message)`` from a terminal non-succeeded ``RunRecord`` payload."""
    err_code = f"run_{run_status}"
    err_msg = f"Plugin run {run_status}"
    if not isinstance(run_record, Mapping):
        return err_code, err_msg
    err_obj = run_record.get("error")
    if isinstance(err_obj, Mapping):
        raw_code = err_obj.get("code")
        raw_msg = err_obj.get("message")
        if isinstance(raw_code, str) and raw_code.strip():
            err_code = raw_code.strip()
        if isinstance(raw_msg, str) and raw_msg.strip():
            err_msg = raw_msg.strip()
    else:
        raw_msg = run_record.get("message")
        if isinstance(raw_msg, str) and raw_msg.strip():
            err_msg = raw_msg.strip()
    return err_code, err_msg
