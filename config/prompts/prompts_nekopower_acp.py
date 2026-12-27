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

"""Model-facing text of a task agent that runs in an agent of another maker, driven over ACP (``nekopower/acp/``).

Such an agent has a system prompt of its own, which the host does not
touch: what the host tells a session (its instructions, how to use the
host's tools, the language to write to the user in) goes into the first
message of the session, as with dsh (``prompts_nekopower_dsh.py``). Unlike
dsh there is no paragraph of the host's in the agent's system prompt, so the
paragraph about the host's tools is in that first message too.

The host's tools reach the agent as the tools of an MCP server named
``host``. Each agent names such tools in its own way (``mcp__host__report``,
``host_report``, ...), so the text says them by the server and their own
names.

English text read by the model, not translated; see ``prompts_nekopower.py``.
"""

from __future__ import annotations

from config.prompts.prompts_nekopower import NOTE_LESSON_GUIDANCE
from config.prompts.prompts_nekopower_dsh import HOST_SERVICE

# What the host's tools are, and how they are used: put into the first message
# of a session (``ACP_FIRST_MESSAGE``). A question for the user is a ``waiting``
# report: the agent's call of a tool is given up after a while, which an answer
# from a person does not fit into.
ACP_HOST_TOOLS_SECTION = (
    f'The tools of the MCP server named "{HOST_SERVICE}" (report, note_lesson, web_search) are carried out '
    "by the host you work for.\n"
    "\n"
    "Use report to tell whoever commissioned you how the commission stands. Send `progress` for a "
    "milestone worth knowing about while you keep working. When the work of a turn is finished, end it "
    "with `ready`, `blocked`, `failed` or `waiting`, as the only tool call of that reply; a turn that "
    "ends without a report leaves them with nothing but your last message.\n"
    "\n"
    "To ask the user something, report `waiting` with the question as the summary. The turn ends there, "
    "and the answer arrives as your next message.\n"
    "\n"
    + NOTE_LESSON_GUIDANCE
)

# The first message of a session: what the host tells this one commission,
# then the work. Rendered with str.replace on the markers.
ACP_FIRST_MESSAGE = (
    "[From the host, for this commission]\n"
    "<<INSTRUCTIONS>>\n"
    "\n"
    "[Your work]\n"
    "<<WORK>>"
)

# The result of one of the host's tools whose call takes longer than a tool
# call may take in that agent: the call goes on, and what comes of it is
# sent as a message of its own (``ACP_TOOL_LATE_RESULT``).
ACP_TOOL_STILL_RUNNING = (
    "This call takes longer than a tool call may take here. It goes on, and its result will be sent to you "
    "as a message of its own once it is done: do not call it again for the same thing."
)

# That message. Rendered with str.replace on the markers.
ACP_TOOL_LATE_RESULT = (
    "[From the host] The result of your earlier call of <<TOOL>>, which took longer than a tool call may take here:\n"
    "\n"
    "<<RESULT>>"
)

# What it is told of such a call where the call was stopped with its session (the
# agent's process went, or the session was closed): it was promised a result.
# Rendered with str.replace on the marker.
ACP_TOOL_CUT_OFF = (
    "[From the host] Your earlier call of <<TOOL>>, whose result was to be sent to you, was stopped before it "
    "was done: no result will come. What it was to do may or may not have been done; call it again if you "
    "still need it."
)

# What it is told in place of a late result that was sent with two turns, both of which
# failed: it may be what they fail over, and is not sent whole again.
# Rendered with str.replace on the marker.
ACP_TOOL_RESULT_KEPT_BACK = (
    "[From the host] Your earlier call of <<TOOL>> is done, but its result could not be handed to you: each turn it "
    "was sent with failed. What it was to do may have been done: look at how things stand before you call it again."
)

# What a task agent is told when its turn was stopped because its commission
# reached the time it may work, and the user then allowed more: the message of
# the turn it goes on in (``nekopower/acp/limits.py``).
ACP_WORK_GO_ON = (
    "[From the host] Your last turn was stopped while the user was asked whether this commission may take "
    "more time, and the user allowed it. Go on with the work where you left off."
)

# What a task agent is told where it ended its turn by itself because something
# it asked about was not allowed (Codex and OpenCode do): it would otherwise
# leave its commission there, with nobody told what was not done.
ACP_NOT_ALLOWED_GO_ON = (
    "[From the host] What you last asked to do was not allowed, and your turn ended there. Do not try the same "
    "thing again. Go on with what can be done without it; if the work cannot be finished without it, report "
    "`blocked` and say what was not allowed and what is left undone."
)
