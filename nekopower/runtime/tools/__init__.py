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

"""Built-in tools of the agent runtime.

Names, parameters and descriptions come from
``config/prompts/prompts_nekopower_tools.py``; the implementations live in this
package. ``build_tools`` returns exactly the tools a session offers its model:

* always: ``read``, ``write``, ``edit``, ``glob``, ``grep``, the command tool
  (``pwsh`` on Windows, ``bash`` elsewhere), the three job tools,
  ``web_fetch`` and ``todo_write``;
* ``read_image`` when the model accepts images;
* the host-backed tools whose callback the host injected.

The goal and task DAG tools are built here and not offered by name: a top-level
session reaches them through ``more_tools`` (the groups ``goal`` and ``tasks``),
and a team worker on a shared task board reaches ``tasks`` the same way.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import ToolContext

# Tools the loop may run side by side when the model asks for several at once.
PARALLEL_TOOLS: frozenset[str] = frozenset({"read", "glob", "grep", "read_image", "web_fetch", "web_search"})
# Strictly pure, side-effect-free local read-only tools eligible for streaming pre-dispatch.
STREAM_PRE_DISPATCH_TOOLS: frozenset[str] = frozenset({"read", "glob", "grep", "read_image"})


def tool_schemas() -> dict[str, dict[str, Any]]:
    """Return every tool definition, keyed by tool name."""
    from config.prompts.prompts_nekopower_tools import DSH_TOOL_SCHEMAS, NEKOPOWER_TOOL_SCHEMAS

    return {**DSH_TOOL_SCHEMAS, **NEKOPOWER_TOOL_SCHEMAS}


def build_tools(ctx: ToolContext, *, disabled: Iterable[str] = ()) -> list[AgentTool]:
    """Build the tools offered to one session's model, sorted by name."""
    from nekopower.runtime.tools.fs import build_fs_tools
    from nekopower.runtime.tools.goal import build_goal_tools
    from nekopower.runtime.tools.host_tools import build_host_tools
    from nekopower.runtime.tools.image import build_image_tool
    from nekopower.runtime.tools.jobs import build_job_tools
    from nekopower.runtime.tools.monitor import build_monitor_tools
    from nekopower.runtime.tools.plan import build_plan_tools
    from nekopower.runtime.tools.search import build_search_tools
    from nekopower.runtime.tools.shell import build_shell_tool
    from nekopower.runtime.tools.tasks import build_task_tools
    from nekopower.runtime.tools.todo import build_todo_tool
    from nekopower.runtime.tools.web import build_web_tools

    schemas = tool_schemas()
    hidden = set(disabled)
    # A goal is a top-level session's; the persistent task DAG is mounted for
    # top-level sessions and for team workers attached to a shared task board.
    local: dict[str, list[AgentTool]] = {}
    if ctx.top_level:
        local["goal"] = build_goal_tools(ctx)
    if ctx.top_level or ctx.task_board_path is not None or ctx.tasks is not None:
        local["tasks"] = build_task_tools(ctx)
    tools: list[AgentTool] = [
        *build_fs_tools(ctx, schemas),
        *build_search_tools(ctx, schemas),
        *build_image_tool(ctx, schemas),
        *build_shell_tool(ctx, schemas),
        *build_job_tools(ctx, schemas),
        *build_monitor_tools(ctx, schemas),
        *build_plan_tools(ctx, schemas),
        *build_web_tools(ctx, schemas),
        *build_todo_tool(ctx, schemas),
        *build_host_tools(ctx, schemas, local=local, disabled=hidden),
    ]
    offered = [tool for tool in tools if tool.name not in hidden]
    for tool in offered:
        expected = "parallel" if tool.name in PARALLEL_TOOLS else "sequential"
        assert tool.execution_mode == expected, tool.name
        assert tool.stream_pre_dispatch == (tool.name in STREAM_PRE_DISPATCH_TOOLS), tool.name
    return sorted(offered, key=lambda tool: tool.name)
