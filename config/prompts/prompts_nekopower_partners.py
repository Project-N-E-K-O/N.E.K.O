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

"""Model-facing text about partners: the other kinds of agents a task agent may ask in (``nekopower/host/partners.py``).

Who they are is said with the message that opens a commission, and only to
a session the user registered some for: any other reads nothing of this. A
runtime that is handed the capability gateway hands a part over with the
call tool it has anyway (``PARTNERS_BY_CALL``); one that is not is given
three tools of the host's for it (``PARTNER_TOOL_SCHEMAS``), and is told
only who there is (``PARTNERS_BY_TOOL``).

English text read by the model, not translated; see ``prompts_nekopower.py``.
"""

from __future__ import annotations

PARTNER_TOOL = "hand_to_partner"
PARTNER_MESSAGE_TOOL = "message_partner"
PARTNER_STOP_TOOL = "stop_partner"

# One partner of the list: the name it is asked in by, what it is, a fact, and
# what the user wrote of it. Rendered with str.format (name, display, fact, note).
PARTNER_LINE = "- {name}: {display}, {fact}.{note}"
PARTNER_NOTE = " The user says: {note}"
# The fact: whose account it works on.
PARTNER_ON_OWN_ACCOUNT = "on the user's own account there"
PARTNER_ON_HOST_MODEL = "on the model the user set for the host's task agents"
# What one in the built-in runtime is, which has no name of a maker.
PARTNER_BUILTIN = "a task agent of the host's own"

_WHEN = (
    "Do the work yourself unless a part of it can be said in full on its own and touches none of the "
    "files you are at."
)
_AFTER = (
    "It returns at once, and what the partner hands back arrives later as a message (a model wrote it, not "
    "the user). Once only waiting for that is left, end your turn: do not check on it, and do not do that "
    "part yourself."
)
_PROMPT = (
    "Everything the partner needs to do its part: it sees nothing of this conversation. Say what is to be "
    "done and why, what you know already, which files to read, and what to hand back."
)
_CHANGES_FILES = (
    "Whether it is to change files. Then it works in a copy of your working directory, and what it changed "
    "is merged into yours before you hear from it. Left out, it only reads."
)

# Rendered with str.replace on the marker.
PARTNERS_BY_CALL = (
    "For this commission you may ask in agents of other makes, which the user registered for you:\n"
    "<<PARTNERS>>\n"
    f"{_WHEN} To hand a part over, use capability_call with name \"{PARTNER_TOOL}\" and arguments "
    '{"partner": a name above, "description": a few words the user sees, "prompt": its part in full, as it '
    'sees nothing of this conversation, "changes_files": true if it is to change files (it then works in a '
    "copy of your working directory, and its changes are merged into yours)}. " + _AFTER
)
PARTNERS_BY_TOOL = (
    f"For this commission you may ask in other agents with {PARTNER_TOOL} (a tool of the host's), which the "
    "user registered for you:\n"
    "<<PARTNERS>>"
)

# The tools of a session in a runtime that is not handed the gateway.
PARTNER_TOOL_SCHEMAS = {
    PARTNER_TOOL: {
        "name": PARTNER_TOOL,
        "description": (
            "Hand a part of the commission to another agent the user registered for you; the message that opened "
            f"the commission names them. {_WHEN} {_AFTER}"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "partner": {"type": "string", "description": "The name of the partner, as you were told it."},
                "description": {"type": "string", "description": "What it is to do, in a few words. The user sees it."},
                "prompt": {"type": "string", "description": _PROMPT},
                "changes_files": {"type": "boolean", "description": _CHANGES_FILES},
            },
            "required": ["partner", "description", "prompt"],
        },
    },
    PARTNER_MESSAGE_TOOL: {
        "name": PARTNER_MESSAGE_TOOL,
        "description": (
            f"Tell an agent you started with {PARTNER_TOOL} something it needs to go on, while it is at work. One "
            "that has handed back cannot be continued: hand the part over anew."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": f"The name {PARTNER_TOOL} gave back for it."},
                "message": {"type": "string", "description": "What to tell it."},
            },
            "required": ["agent", "message"],
        },
    },
    PARTNER_STOP_TOOL: {
        "name": PARTNER_STOP_TOOL,
        "description": f"Stop an agent you started with {PARTNER_TOOL} that you no longer want. It hands nothing back.",
        "parameters": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": f"The name {PARTNER_TOOL} gave back for it."},
            },
            "required": ["agent"],
        },
    },
}

# What handing a part over comes to. Rendered with str.format.
PARTNER_STARTED = "started {name} ({display}). Its result will be sent to you; do not wait for it with a tool."
# (partner, names)
PARTNER_UNKNOWN = "{partner!r} is not one of the partners the user registered for you ({names})"
PARTNER_NONE = "the user registered no partner for you: do the work yourself"
PARTNER_INCOMPLETE = "say what the part is in a few words (description) and in full (prompt)"
PARTNER_ONLY_READS = (
    "you change no files in this commission, and neither does a partner you hand a part to: leave changes_files "
    "out, or do without"
)
# (reason)
PARTNER_NO_TREE = (
    "no partner can change files here ({reason}): it would work in the same files as you. Hand over a part that "
    "only reads, or do it yourself"
)
# (there, most)
PARTNER_NO_ROOM = (
    "this project has {there} copies of its directory that task agents work in already, of {most} it may have: "
    "wait for one to be done, hand over a part that only reads, or do it yourself"
)
# (display)
PARTNER_NOT_HELD = "{display} cannot be held to reading only: do this part yourself"
# (display, reason)
PARTNER_NOT_ALLOWED = "the user did not allow {display} to be asked in here ({reason}): do this part yourself"
PARTNER_NOT_AT_WORK = "the commission is not at work any more; nobody is asked in"

# What such an agent is told when it goes to write a file though it was asked in to read.
PARTNER_WRITE_REFUSED = (
    "You were asked in to read, not to change files. Go on without this, and say in what you hand back what "
    "would have to be changed."
)
