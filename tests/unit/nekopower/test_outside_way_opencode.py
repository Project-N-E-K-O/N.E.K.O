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

"""OpenCode (``nekopower.outside.ways.opencode``): what is made of what it exports."""

from __future__ import annotations

from typing import Any

from nekopower.outside.ways.opencode import turns_in

AT = 1_800_000_000.0


def said(kind: str, number: int, **more: Any) -> dict[str, Any]:
    return {"id": f"m{number}", "type": kind, "time": {"created": int((AT + number) * 1000)}, **more}


def test_a_turn_that_never_said_it_was_over_was_cut_off_once_nothing_came_for_long():
    messages = [said("user", 1, text="fix it"), said("assistant", 2, content=[{"type": "text", "text": "on it"}])]
    assert [turn.end for turn in turns_in(messages, now=AT + 60)] == [None]
    assert [turn.end for turn in turns_in(messages, now=AT + 7200)] == ["stopped"]
    # One that did say so is over as it was, however long ago.
    assert [turn.end for turn in turns_in([*messages, said("idle", 3)], now=AT + 7200)] == ["done"]
