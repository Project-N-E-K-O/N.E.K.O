# -- coding: utf-8 --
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

"""One optional request for review. No facts, authority or provider actions."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable

from main_logic.role_runtime.expression import _LIVE_BYTES
from main_logic.role_runtime.settings import proposals_enabled as _enabled

# A single decoded code point cannot be split across str chunks. Also quarantine
# mistaken copies of the escape notation; those never count as consent.
_PRIVATE = re.compile(r"[\ue000-\uf8ff]|(?:\\{1,2}u(?:0000)?|u\+)(?:e[0-9a-f]{3}|f[0-8][0-9a-f]{2})", re.I)
_PARTIAL = re.compile(r"(?:\\{1,2}(?:u0{0,4}(?:[ef][0-9a-f]{0,2})?)?|u(?:\+(?:[ef][0-9a-f]{0,2})?)?)\Z", re.I)


class ExpressionProposal:
    """Single-use, turn-local handle. Only the host can resolve its meaning."""

    def __init__(
        self, *, marker: str, read: Callable[[], str | None], submit: Callable[[], None], topic: str,
    ):
        self.marker = marker
        self.topic = topic
        self.read = read
        self.submit = submit
        self._claimed = self._invalid = False
        self._offered = None
        self._sent = self._seen = self._body = False
        self._tail = self._thought_tail = ""
        self._instruction = self._pending = ""
        self.redacted = self._finished = False
        self._digest = hashlib.sha256()
        self._leading = hashlib.sha256()
        self._trailing = ""

    def claim(self) -> bool:
        if self._claimed:
            self.invalidate()
            return False
        self._claimed = True
        return (_enabled() and type(self.marker) is str and len(self.marker) == 1
                and "\ue000" <= self.marker <= "\uf8ff")

    def hint(self) -> str | None:
        if self._invalid or not self._claimed or not _enabled():
            return None
        try:
            line = self.read()
        except Exception:
            return None
        if (type(line) is not str or len(line) > _LIVE_BYTES
                or line.splitlines() != [line] or _PRIVATE.findall(line) != [self.marker]):
            return None
        return line

    def invalidate(self):
        self._invalid = True

    def start(self):
        if self._sent:
            self.invalidate()
            self._offered = None
            self._instruction = self._pending = ""
        self._sent = True

    def supplement(self, advice: str, *, available: int) -> str:
        """Add the signal after all ordinary observations and preferences, if it fits."""
        if not self._claimed:
            return advice
        self.start()
        line = self.hint()
        if line and advice.partition("\n")[0] == self.topic:
            joined = f"{advice}\n{line}"
            if len(joined.encode("utf-8")) <= min(available, _LIVE_BYTES):
                self._offered = line
                return joined
        self.invalidate()
        return advice

    def private(self, text: str) -> bool:
        if _PRIVATE.search(text):
            self.redacted = True
            self.invalidate()
            return True
        return False

    def thought(self, text: str) -> None:
        combined = self._thought_tail + text
        # A thought can void the proposal without removing any visible reply.
        # Keep the ordinary empty-reply retry available in that case.
        if _PRIVATE.search(combined):
            self.invalidate()
        self._thought_tail = combined[-12:]

    def _separate_instruction(self, text: str, *, final=False) -> str:
        """Hold at most one sentence after the exact marker, never the reply."""
        text = self._pending + text
        self._pending = ""
        while self._instruction:
            expected = self._instruction.lstrip()
            match = re.match(r"[^。.]+[。.]", expected)
            if not match:
                break
            sentence = match.group()
            candidate = text.lstrip()
            if candidate.startswith(sentence):
                self._instruction = expected[match.end():]
                text = candidate[len(sentence):]
                continue
            # Missing punctuation is ambiguous until the very end. A divergent
            # prefix or an incomplete sentence is ordinary text, spaces included.
            unpunctuated = candidate.rstrip() == sentence[:-1]
            if final and unpunctuated:
                text = ""
            elif not final and len(text) <= len(self._offered) and (unpunctuated or sentence.startswith(candidate)):
                self._pending = text
                return ""
            break
        self._instruction = ""
        return text

    def feed(self, text: str) -> str:
        """Before any visible or tool-history buffer. Validate the raw stream first."""
        if not text:
            return ""
        if self._seen:
            self.invalidate()
            text = self._separate_instruction(text)
        text = self._tail + text
        self._tail = ""
        match = _PRIVATE.search(text)
        at_end = bool(match and match.end() == len(text))
        if match:
            self.redacted = True
            if match.group() != self.marker or match.end() != len(text):
                self.invalidate()
            if not self._seen and self._offered and match.group() == self.marker:
                self._instruction = self._offered.partition(self.marker)[2]
                text = text[:match.end()] + self._separate_instruction(text[match.end():])
            self._seen = True
            text = _PRIVATE.sub("", text)
        hold = _PARTIAL.search(text, max(0, len(text) - 12))
        if hold and not at_end:
            self._tail = hold.group()
            text = text[:hold.start()]
        elif hold and len(hold.group()) > 1:
            self.invalidate()
            text = text[:hold.start()]
        self._body = self._body or bool(text.strip())
        self._digest.update(text.encode("utf-8", errors="replace"))
        return text

    def discard_blank(self, text: str, *, trailing: bool) -> None:
        """Account only for blank chunks the display actually discarded."""
        if not text.isspace():
            self.invalidate()
        elif trailing:
            self._trailing = text
        else:
            self._leading.update(text.encode("utf-8", errors="replace"))

    def end(self, reason, block=None) -> str:
        self._finished = True
        if str(reason).lower() != "stop" or block:
            self.invalidate()
        elif self._offered and self._seen and not self._invalid and not self._body:
            # Only a normally completed, lone offered marker counts as an
            # empty reply. Retire it before the ordinary retry without a proposal.
            self.invalidate()
            self.redacted = False
        tail, self._tail = self._tail, ""
        if len(tail) > 1:
            self.invalidate()
            self.redacted = True
            tail = ""
        return tail + self._separate_instruction("", final=True)

    def confirm(self, visible: str):
        # Restore only the two discarded edges. A removed label, tool/think
        # fragment or truncated reply must still differ from the raw stream.
        displayed = self._leading.copy()
        displayed.update(visible.encode("utf-8", errors="replace"))
        displayed.update(self._trailing.encode("utf-8", errors="replace"))
        confirmed = bool(
            self._claimed and self._offered and self._seen and self._body and self._finished
            and not self._invalid and self.hint() == self._offered
            and self._digest.digest() == displayed.digest()
            and not re.search(r"(?m)^[ \t]*(?:>|~~~)|`", visible)
        )
        self._offered = None
        if confirmed and _enabled():
            try:
                self.submit()
            except Exception:
                # Optional work cannot fail a completed foreground turn.
                self.invalidate()
