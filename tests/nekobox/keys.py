"""Where the simulated user's and the judge's API keys come from.

Keys never live in a tracked file. A run configuration names a source:

- ``{"file_section": "openai"}`` -- a section of the local key file
  ``tests/nekobox_data/nekobox_keys.local.json`` (the whole directory is
  ignored by git; ``NEKOBOX_KEYS_FILE`` points elsewhere). The section holds
  ``base_url``, ``api_key`` and optionally ``sim_user_model``.
- ``{"env_prefix": "NEKOBOX_SIMUSER"}`` -- the environment variables
  ``<prefix>_API_KEY``, ``<prefix>_BASE_URL`` and optionally ``<prefix>_MODEL``.
  The prefix must start with ``NEKOBOX_``.

**A key is only ever sent to the endpoint stored next to it.** The run
configuration can pick the source and the model name, but not the base URL
and not the name of an arbitrary environment variable: a configuration file
passed around between people must not be able to point somebody's key at
another host, or read some other secret out of their environment.

:func:`scrub` removes any key this module handed out from a string, and the
recorder passes everything it writes through it.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

from tests.nekobox import paths
from tests.nekobox.model_config import ModelGroupConfig

_handed_out: set[str] = set()
#: What a key looks like when nobody has said that it is one. It may follow anything but a
#: letter, digit or underscore of its own alphabet (a dash before it joins it to nothing). A word
#: boundary would not do: Chinese is written without spaces, and a Chinese character counts as a
#: letter of a word.
KEY_SHAPED = re.compile(r"(?<![A-Za-z0-9_])(?:sk|rk|pk)-[A-Za-z0-9_\-]{16,}")

KEY_FILE_EXAMPLE = {
    "_note": "Local only. Never copy these values into tracked files, logs, PR text or notes.",
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "api_key": "<your key>",
        "sim_user_model": "gpt-6.2-sol",
    },
}


class KeyError_(RuntimeError):
    """The key source named by the run configuration cannot be read."""


def _remember(secret: str) -> None:
    if secret and len(secret) >= 8:
        _handed_out.add(secret)


def scrub(text: str) -> str:
    """Replace every key handed out by this module with a placeholder."""
    for secret in _handed_out:
        if secret in text:
            text = text.replace(secret, "<redacted>")
    return text


def scrub_shapes(text: str) -> str:
    """Take out of ``text`` whatever looks like a key, known here or not."""
    return KEY_SHAPED.sub("<redacted>", text)


def scrub_cut_off(text: str, cut_marks: Any, *, least: int = 6) -> str:
    """Replace the start of a known key that ends where ``text`` was cut.

    A text shortened before anyone who knows the keys saw it can end in most
    of a key: :func:`scrub` finds whole keys only. ``cut_marks`` is a compiled
    pattern of the marks left where texts were cut; what stands right before
    one and is the beginning of a key, ``least`` characters or more of it, is
    replaced like a whole key.
    """
    if not _handed_out:
        return text
    for mark in reversed(list(cut_marks.finditer(text))):
        head = text[: mark.start()]
        longest = 0
        for secret in _handed_out:
            for length in range(min(len(secret) - 1, len(head)), max(least, longest + 1) - 1, -1):
                if head.endswith(secret[:length]):
                    longest = length
                    break
        if longest:
            text = head[:-longest] + "<redacted>" + text[mark.start():]
    return text


def remember_file_secrets() -> int:
    """Make :func:`scrub` know every key in the local key file. Returns how many it holds.

    For a process that hands run records to somebody else (the MCP server)
    without ever resolving a model itself: whatever key the file holds must
    not leave, even if it had found its way into a record. The values are
    only remembered for scrubbing; nothing is returned.
    """
    path = paths.keys_file()
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return 0
    found = 0

    def walk(value: Any) -> None:
        nonlocal found
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, str) and "key" in str(key).lower() and "model" not in str(key).lower():
                    before = len(_handed_out)
                    _remember(item)
                    found += len(_handed_out) - before
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(data)
    return found


def _from_file(section: str) -> dict[str, Any]:
    path = paths.keys_file()
    if not path.exists():
        legacy = paths.PROJECT_ROOT / "tests" / "testbench_data" / paths.KEYS_FILE_NAME
        moved_hint = f" One exists at the pre-rename location {legacy}; move it to {path}." if legacy.exists() else ""
        raise KeyError_(
            f"key file not found: {path}. Create it with a {section!r} section holding base_url and api_key "
            f"(the directory is ignored by git).{moved_hint}"
        )
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except ValueError as exc:
        raise KeyError_(f"key file {path} is not valid JSON") from exc
    block = data.get(section) if isinstance(data, dict) else None
    if not isinstance(block, dict):
        raise KeyError_(f"key file {path} has no section {section!r}")
    return block


ENV_PREFIX_REQUIRED = "NEKOBOX_"


def _from_env(prefix: str) -> dict[str, Any]:
    if not prefix.startswith(ENV_PREFIX_REQUIRED) or not prefix.replace("_", "").isalnum():
        raise KeyError_(f"key_source.env_prefix must start with {ENV_PREFIX_REQUIRED!r}, got {prefix!r}")
    return {
        "api_key": os.environ.get(f"{prefix}_API_KEY", ""),
        "base_url": os.environ.get(f"{prefix}_BASE_URL", ""),
        "model": os.environ.get(f"{prefix}_MODEL", ""),
    }


def resolve_model_config(
    *,
    provider: str,
    model: str,
    key_source: dict[str, Any],
    max_tokens: int | None,
    timeout: float,
    default_model_field: str = "sim_user_model",
) -> ModelGroupConfig:
    """Build the endpoint configuration of one role from its key source.

    The base URL always comes from the same place as the key. ``model`` may
    come from the run configuration; when empty, the source's own default
    applies.
    """
    if "file_section" in key_source:
        block = _from_file(str(key_source["file_section"]))
        model = model or str(block.get(default_model_field) or "")
    elif "env_prefix" in key_source:
        block = _from_env(str(key_source["env_prefix"]))
        model = model or str(block.get("model") or "")
    else:
        raise KeyError_("key_source must have 'file_section' or 'env_prefix'")
    api_key = str(block.get("api_key") or "")
    base_url = str(block.get("base_url") or "")
    if not api_key:
        raise KeyError_(f"no API key found for provider {provider!r}")
    if not base_url or not model:
        raise KeyError_(f"provider {provider!r} needs a base_url next to its key, and a model")
    _remember(api_key)
    return ModelGroupConfig(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        max_tokens=max_tokens,
        timeout=timeout,
    )


__all__ = ["KEY_FILE_EXAMPLE", "KeyError_", "remember_file_secrets", "resolve_model_config", "scrub", "scrub_cut_off", "scrub_shapes", "KEY_SHAPED"]
