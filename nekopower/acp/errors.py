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

"""What an agent driven over ACP fails with when it, or a session of it, cannot be used. Imports nothing."""

from __future__ import annotations

from typing import Any


class AcpUnavailable(RuntimeError):
    """An agent cannot be used on this computer, or for this session; the text says why.

    ``code`` says it for a page to word (the host's ``REFUSAL_CODES``), and
    ``facts`` what goes with that: of a program that is not fit, which one it
    is, what version it has and which it needs; of an account, which one.
    """

    def __init__(self, reason: str, *, code: str | None = None, **facts: Any) -> None:
        super().__init__(reason)
        self.code = code
        self.facts = facts


class AcpSessionUnread(RuntimeError):
    """What the host noted of a session could not be read just now. The agent is not at fault, and still has the session."""
