"""Taking secrets out of what the evaluation writes.

The evaluation copies text out of a run: memory entries into the candidate
lists and the judge tasks, messages into transcripts, both into the report.
A key that got into a run's memory or conversation (a user pasting one, a
provider's error echoing one) must not be copied on with it. The keys of this
machine's key file, and anything shaped like a provider key, are replaced in
two places. Where the evaluation reads a run (memory entries, the ledger, the
conversation, the memory part of a prompt), so that whatever is later cut out
of a text is cut out of the cleaned one: half a key left by a cut is not
recognised by anyone. And once more where a file of the ``eval`` directory is
written, for whatever came in by another way.
"""
from __future__ import annotations

from typing import Any

from tests.nekobox import keys


def remember_keys() -> int:
    """Make every key of this machine's key file known to :func:`scrub_text`. Returns how many the file holds.

    A key is recognised by its shape only when it looks like the common ones.
    One of another shape is replaced only when it is known, and nothing but
    resolving a model or this call makes it known. Called wherever an
    evaluation starts, so that it holds for the command line as it does for
    the MCP server.
    """
    return keys.remember_file_secrets()


def scrub_text(text: str) -> str:
    return keys.scrub_shapes(keys.scrub(text))


def scrub_deep(value: Any) -> Any:
    """``value`` with every known or key-shaped secret replaced, at any depth. Keys of objects are kept as they are."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, (list, tuple)):
        return [scrub_deep(item) for item in value]
    if isinstance(value, dict):
        return {key: scrub_deep(item) for key, item in value.items()}
    return value


__all__ = ["remember_keys", "scrub_deep", "scrub_text"]
