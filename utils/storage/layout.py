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

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .policy import (
    NEKO_STORAGE_ANCHOR_ROOT_ENV,
    load_storage_policy,
    normalize_runtime_root,
    paths_equal,
    resolve_policy_anchor_root,
)

NEKO_STORAGE_SELECTED_ROOT_ENV = "NEKO_STORAGE_SELECTED_ROOT"
NEKO_STORAGE_RUNTIME_LAYOUT_ENV = "NEKO_STORAGE_RUNTIME_LAYOUT"
NEKO_STORAGE_CLOUDSAVE_ROOT_ENV = "NEKO_STORAGE_CLOUDSAVE_ROOT"


def _set_or_clear_env(target_env: dict[str, str], key: str, value: Any) -> None:
    normalized_value = str(value or "").strip()
    if normalized_value:
        target_env[key] = normalized_value
    else:
        target_env.pop(key, None)


def build_storage_layout(
    *,
    selected_root: Path | str,
    anchor_root: Path | str,
    source: str,
    policy_anchor_root: Path | str | None = None,
) -> dict[str, Any]:
    normalized_selected_root = normalize_runtime_root(selected_root)
    normalized_anchor_root = normalize_runtime_root(anchor_root)
    layout = {
        "selected_root": str(normalized_selected_root),
        "anchor_root": str(normalized_anchor_root),
        "cloudsave_root": str(normalized_anchor_root / "cloudsave"),
        "source": str(source or "runtime_default").strip() or "runtime_default",
    }
    if policy_anchor_root is not None and not paths_equal(policy_anchor_root, normalized_anchor_root):
        layout["policy_anchor_root"] = str(normalize_runtime_root(policy_anchor_root))
    return layout


def export_storage_layout_to_env(
    layout: dict[str, Any],
    *,
    environ: dict[str, str] | None = None,
) -> dict[str, str]:
    target_env = environ if environ is not None else os.environ
    _set_or_clear_env(target_env, NEKO_STORAGE_SELECTED_ROOT_ENV, layout.get("selected_root"))
    policy_anchor = layout.get("policy_anchor_root")
    _set_or_clear_env(target_env, NEKO_STORAGE_ANCHOR_ROOT_ENV, policy_anchor or layout.get("anchor_root"))
    # Bind the resolved state anchor to the roots this process passed to the child.
    if policy_anchor:
        target_env[NEKO_STORAGE_RUNTIME_LAYOUT_ENV] = json.dumps({
            "selected_root": target_env.get(NEKO_STORAGE_SELECTED_ROOT_ENV),
            "policy_anchor_root": target_env.get(NEKO_STORAGE_ANCHOR_ROOT_ENV),
            "anchor_root": str(layout.get("anchor_root") or ""),
        })
    else:
        target_env.pop(NEKO_STORAGE_RUNTIME_LAYOUT_ENV, None)
    _set_or_clear_env(target_env, NEKO_STORAGE_CLOUDSAVE_ROOT_ENV, layout.get("cloudsave_root"))
    return target_env


def get_runtime_anchor_override() -> str:
    """Use the resolved state anchor only for the layout it was exported with."""
    policy_anchor = os.environ.get(NEKO_STORAGE_ANCHOR_ROOT_ENV, "").strip()
    selected_root = os.environ.get(NEKO_STORAGE_SELECTED_ROOT_ENV, "").strip()
    runtime_layout = os.environ.get(NEKO_STORAGE_RUNTIME_LAYOUT_ENV)
    if runtime_layout and selected_root:
        try:
            layout = json.loads(runtime_layout)
        except ValueError:
            return policy_anchor
        if (
            isinstance(layout, dict)
            and layout.get("selected_root") == selected_root
            and layout.get("policy_anchor_root") == policy_anchor
            and isinstance(layout.get("anchor_root"), str)
        ):
            return layout["anchor_root"].strip() or policy_anchor
    return policy_anchor


def clear_storage_layout_env(*, environ: dict[str, str] | None = None) -> dict[str, str]:
    target_env = environ if environ is not None else os.environ
    for key in (
        NEKO_STORAGE_SELECTED_ROOT_ENV,
        NEKO_STORAGE_ANCHOR_ROOT_ENV,
        NEKO_STORAGE_RUNTIME_LAYOUT_ENV,
        NEKO_STORAGE_CLOUDSAVE_ROOT_ENV,
    ):
        target_env.pop(key, None)
    return target_env


def resolve_storage_layout(config_manager) -> dict[str, Any]:
    current_root = normalize_runtime_root(config_manager.app_docs_dir)
    default_anchor_root = resolve_policy_anchor_root(config_manager, current_root=current_root)
    active_anchor_root = getattr(config_manager, "anchor_root", None) or default_anchor_root

    if bool(getattr(config_manager, "recovery_committed_root_unavailable", False)):
        return build_storage_layout(
            selected_root=current_root,
            anchor_root=active_anchor_root,
            source="recovery_runtime",
            policy_anchor_root=default_anchor_root,
        )

    policy = load_storage_policy(config_manager, anchor_root=default_anchor_root)

    if not isinstance(policy, dict):
        return build_storage_layout(
            selected_root=current_root,
            anchor_root=active_anchor_root,
            source="runtime_default",
            policy_anchor_root=default_anchor_root,
        )

    selected_root_value = str(policy.get("selected_root") or "").strip()
    if not selected_root_value:
        return build_storage_layout(
            selected_root=current_root,
            anchor_root=active_anchor_root,
            source="runtime_default",
            policy_anchor_root=default_anchor_root,
        )

    try:
        selected_root = normalize_runtime_root(selected_root_value)
    except Exception:
        return build_storage_layout(
            selected_root=current_root,
            anchor_root=active_anchor_root,
            source="runtime_default",
            policy_anchor_root=default_anchor_root,
        )

    anchor_root_value = str(policy.get("anchor_root") or "").strip()
    try:
        anchor_root = normalize_runtime_root(anchor_root_value or default_anchor_root)
    except Exception:
        anchor_root = default_anchor_root
    return build_storage_layout(
        selected_root=selected_root,
        anchor_root=anchor_root,
        source="policy",
        policy_anchor_root=default_anchor_root,
    )
