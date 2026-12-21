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

"""Line-level screening of a streamed reply."""

# The labels system lines carry in the context the model is shown:
# ``name_mapping`` in utils/config_manager/characters.py, and
# ``_append_context_to_new_session_cache`` in main_logic/core/context_append.py.
HISTORY_SYSTEM_LABELS = ("SYSTEM_MESSAGE", "system")

_TABLE_DELIMITER_CHARS = frozenset("|-: \t")


class ReplyLineScreen:
    """Stop a reply that goes on to write somebody else's line.

    The model is shown past conversation as one ``Name | text`` line per
    message, and sometimes carries that transcript on by itself: its own line,
    then the user's. Only those exact labels at the start of a line count.
    A ``|`` anywhere else is ordinary text (a table, a shell pipe, ``||``).

    * A line opening with one of ``stop_names`` ends the reply: the text before
      that line is returned, ``triggered`` turns true, the rest is dropped.
    * A line opening with ``own_name`` only loses the label, like the same
      label at the very start of a reply.
    * Nothing is checked inside a fenced code block, nor in the body of a table
      written without outer pipes, where ``Name | 92`` is a row.

    Known limits of such tables, which models rarely write: a header opening
    with a label is taken for one, since the delimiter row comes after it, and
    a made-up line right below the last row passes as another row.

    Chunks may split anywhere: a line start that may still become a label is
    held until it is decided. Whitespace-only output is held as well and joins
    the next visible text, because the callers never send a blank chunk and a
    line break often streams as a chunk of its own. Blanks before the first
    visible text are dropped. Call :meth:`flush` when a segment ends.

    Without names only the whitespace handling is left.
    """

    def __init__(self, own_name: str = "", stop_names=(), *, on_discard_blank=None) -> None:
        self._on_discard_blank = on_discard_blank
        self._own_name = own_name or ""
        self._stop_names = tuple(name for name in stop_names if name)
        self.triggered = False
        self.reset()

    def reset(self) -> None:
        """Start a new segment (the text after a tool round). ``triggered`` stays."""
        self._line = ""  # What the current line has released so far.
        self._held = ""  # An undecided line start.
        self._at_line_start = True
        self._blank = ""  # Whitespace waiting for visible text.
        self._seen_visible = False
        self._code_fence = ""  # The marker that opened the current code block.
        self._in_unpiped_table = False

    def feed(self, text: str) -> str:
        """Return what may be shown now: ``""`` or text with visible content."""
        if not self._own_name and not self._stop_names:
            # Whitespace-only callers need not buffer a copy of the current line.
            return self._join_blank(text)
        out = ""
        while text and not self.triggered:
            cut = text.find("\n") + 1 or len(text)
            part, text = text[:cut], text[cut:]
            out += self._feed_line(part)
        return self._join_blank(out)

    def flush(self) -> str:
        """Return the held text of a segment that ended."""
        held, self._held = self._held, ""
        if held and self._label_end(held, self._own_name):
            held = ""  # A label with nothing after it.
        out = self._join_blank(held)
        if self._blank and self._on_discard_blank is not None:
            self._on_discard_blank(self._blank, trailing=True)
        self._blank = ""
        return out

    def _feed_line(self, part: str) -> str:
        """Screen ``part``, which holds at most one line break, at its end."""
        if self._at_line_start:
            part, self._held = self._held + part, ""
            part = self._screen_line_start(part)
            if not part:
                return ""
            self._at_line_start = False
        self._line += part
        if part.endswith("\n"):
            self._end_line(self._line.strip())
            self._line = ""
            self._at_line_start = True
        return part

    def _screen_line_start(self, start: str) -> str:
        """Drop or stop at a label; ``""`` while undecided or stopped."""
        if self._code_fence or self._in_unpiped_table:
            return start
        while start:
            for name in self._stop_names:
                end = self._label_end(start, name)
                if end:
                    self.triggered = True
                    return ""
                if end is None:
                    self._held = start
                    return ""
            end = self._label_end(start, self._own_name)
            if end == 0:
                return start
            if end is None or end == len(start):
                # Also wait for what follows the label: it may be its space.
                self._held = start
                return ""
            start = start[end:].removeprefix(" ")
        return ""

    @staticmethod
    def _label_end(text: str, name: str) -> int | None:
        """Where the label ``name |`` ends in ``text``; 0 if it does not open
        with it, None while ``text`` is too short to tell."""
        if not name:
            return 0
        if len(text) <= len(name):
            return None if name.startswith(text) else 0
        if not text.startswith(name):
            return 0
        rest = text[len(name):].lstrip(" ")
        if not rest:
            return None
        return len(text) - len(rest) + 1 if rest[0] == "|" else 0

    def _end_line(self, line: str) -> None:
        """Track the Markdown blocks whose lines are not checked."""
        marker = line[:len(line) - len(line.lstrip(line[:1]))] if line else ""
        if self._code_fence:
            if line == marker and marker.startswith(self._code_fence):
                self._code_fence = ""
        elif (
            len(marker) >= 3
            and marker[0] in "`~"
            # ```code``` on one line is inline code, not a block.
            and not (marker[0] == "`" and "`" in line[len(marker):])
        ):
            self._code_fence = marker
            self._in_unpiped_table = False
        elif "|" not in line:
            # A blank line, a heading or prose: no longer a table row.
            self._in_unpiped_table = False
        elif "-" in line and _TABLE_DELIMITER_CHARS.issuperset(line):
            # Rows of a table with outer pipes start with "|": they cannot look
            # like a label, so its body stays checked.
            self._in_unpiped_table = not line.startswith("|")

    def _join_blank(self, text: str) -> str:
        if not text:
            return ""
        if not text.strip():
            if self._seen_visible:
                self._blank += text
            elif self._on_discard_blank is not None:
                self._on_discard_blank(text, trailing=False)
            return ""
        text, self._blank = self._blank + text, ""
        self._seen_visible = True
        return text
