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

"""Shared core_config secret placeholder detection and usable-key normalization."""

from __future__ import annotations

CORE_CONFIG_SECRET_SENTINEL = "__NEKO_SECRET_MASKED__"


def _is_display_mask_shape(stripped: str, edge: int) -> bool:
    """Whether *stripped* is ``edge`` visible chars + >=3 stars + ``edge`` chars."""
    if len(stripped) < edge * 2 + 3:
        return False
    prefix, masked, suffix = (
        stripped[:edge],
        stripped[edge:-edge],
        stripped[-edge:],
    )
    return (
        "*" not in prefix
        and "*" not in suffix
        and len(masked) >= 3
        and set(masked) == {"*"}
    )


def is_core_config_secret_placeholder(value: object) -> bool:
    """Return whether *value* means "keep the stored secret".

    New clients use one exact sentinel. The narrowly-shaped star checks keep
    round-trips from older clients working without treating every real key
    containing ``***`` as a placeholder.
    """
    if not isinstance(value, str):
        return False

    stripped = value.strip()
    if stripped == CORE_CONFIG_SECRET_SENTINEL:
        return True
    if len(stripped) >= 3 and set(stripped) == {"*"}:
        return True
    # The all-dot display (short or un-disclosable secrets) must round-trip as
    # "keep existing" too, never be persisted as a literal bullet credential.
    if stripped and set(stripped) == {"•"}:
        return True

    # Display masks keep a visible prefix/suffix and star out the middle. Both
    # the current 3+3 shape and the legacy 6+6 shape mean "keep existing".
    return _is_display_mask_shape(stripped, 3) or _is_display_mask_shape(stripped, 6)


def normalize_usable_tts_api_key(value: object) -> str:
    """Return a trimmed usable TTS API key, or ``""`` when blank or masked."""
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if (
        not stripped
        or is_core_config_secret_placeholder(stripped)
        or "***" in stripped
    ):
        return ""
    return stripped
