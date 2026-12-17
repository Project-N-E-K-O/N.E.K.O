"""The simulated user's context: everything she has been shown and has done, in order, append-only.

One list of Responses input items, from the first moment of a run to the
last: the system prompt, then what each moment showed her, what she called
and what each call gave back -- her sealed thinking included, as the
provider returned it. Nothing in it is ever changed or taken out, so every
request is the one before with something added at the end. That is what
lets the provider's prompt cache read the whole earlier request back.

Every item is written to ``record/simuser_context.jsonl`` (one line each)
the moment it joins the list, so the file always holds exactly what the
next request will send. A resumed run cuts the record back to a day's end,
this file with the rest, and reads it back: her context is then, item for
item and character for character, what it was at that end of day. The
checkpoint of that day keeps the number of items and their digest
(:meth:`SimUserContext.digest`), and the resume checks both.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from tests.nekobox import keys

CONTEXT_FILE = "simuser_context.jsonl"


class ContextError(RuntimeError):
    """Her context cannot be written or read back as it was."""


def item_line(item: dict[str, Any]) -> str:
    """The one way an item is written: compact, keys in the order they came, characters as they are."""
    return json.dumps(item, ensure_ascii=False, separators=(",", ":"))


class SimUserContext:
    """The list of input items, and the file that mirrors it."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.items: list[dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self.items)

    def append(self, item: dict[str, Any]) -> None:
        """Add one item at the end, on disk first."""
        line = item_line(item)
        if keys.scrub(line) != line:
            # A key in her context would go to the provider with every later request.
            raise ContextError("an item of the simulated user's context holds a key; it is not written or sent")
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
        # The list holds what the file holds: the item as it reads back.
        self.items.append(json.loads(line))

    def extend(self, items: list[dict[str, Any]]) -> None:
        for item in items:
            self.append(item)

    def snapshot(self) -> list[dict[str, Any]]:
        """The items as a request sends them (a copy: a request is not changed by what is added after it)."""
        return [json.loads(item_line(item)) for item in self.items]

    def digest(self, count: int | None = None) -> str:
        """sha256 of the first ``count`` items (all by default), as the file writes them."""
        chosen = self.items if count is None else self.items[:count]
        hasher = hashlib.sha256()
        for item in chosen:
            hasher.update((item_line(item) + "\n").encode("utf-8"))
        return hasher.hexdigest()

    @classmethod
    def load(cls, path: Path) -> "SimUserContext":
        """Her context read back from its file, item for item."""
        context = cls(path)
        if not path.exists():
            return context
        for number, line in enumerate(path.read_bytes().decode("utf-8").split("\n"), start=1):
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise ContextError(f"{path.name} line {number} is not JSON: {exc}") from exc
            if not isinstance(item, dict) or item_line(item) != line:
                raise ContextError(f"{path.name} line {number} does not read back as it was written")
            context.items.append(item)
        return context


__all__ = ["CONTEXT_FILE", "ContextError", "SimUserContext", "item_line"]
