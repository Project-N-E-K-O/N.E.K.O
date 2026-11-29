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

"""Assemble the system prompt of a task agent session.

The prompt is built once per session and never changes afterwards, so a
provider can cache it. Anything that changes while the session runs (the time,
running jobs, the todo list) is appended to the conversation instead.

Layout: our identity paragraphs, one paragraph per offered tool in dsh's
order, our paragraphs for ``report`` and ``note_lesson``, the paragraph on
the user's language, the host's own instructions, and finally the
environment.

The order is from what every session is told alike to what only this one
is. The working directory is a session's own (each has one, unless a
project names a directory); everything in front of it is the same for two
sessions that are offered the same tools and given the same instructions
by the host (the same character, the same project and its rules: where
those differ, the head ends there). A provider may keep the head of a
request it has seen and charge less for reading it again, which is up to
the provider: with what differs at the end, the request of a session that
was just opened shares its head with those of the sessions before it, up
to there. (With the environment second, as it was, they shared the
identity paragraphs.)
"""

from __future__ import annotations

from collections.abc import Collection

from config.prompts import prompts_nekopower as texts

_PLATFORM_NAMES = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}


def _tool_paragraph(name: str, text: str, offered: Collection[str]) -> str:
    """Apply dsh's wording variants for tools that are not offered together."""
    if name == "write" and "edit" not in offered:
        return text.replace(" and prefer edit for targeted changes", "")
    if name == "grep" and "read" not in offered:
        return text.replace(
            " Use read on a matched file when you need surrounding context.", ""
        )
    if name == "web_search" and "web_fetch" not in offered:
        return text.replace(
            "Follow up with web_fetch when you need the full content of a specific result, and cite",
            "Use the returned source snippets when available, and cite",
        )
    return text


def split_system_prompt(system: str) -> tuple[str, str]:
    """Split an assembled system prompt at ``SYSTEM_PROMPT_DYNAMIC_BOUNDARY``.

    Returns ``(static, dynamic)`` with empty strings when a side is absent.
    If no boundary sentinel is present, the whole text is treated as static so
    legacy snapshots or synthetic prompts remain intact.
    """
    boundary = texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY
    if boundary not in system:
        return system.strip(), ""
    static, dynamic = system.split(boundary, 1)
    return static.strip(), dynamic.strip()


def strip_system_prompt_boundary(system: str) -> str:
    """Return ``system`` with ``SYSTEM_PROMPT_DYNAMIC_BOUNDARY`` collapsed to a blank line."""
    static, dynamic = split_system_prompt(system)
    return "\n\n".join(part for part in (static, dynamic) if part)


def build_system_prompt(
    *,
    tool_names: Collection[str],
    workdir: str,
    platform: str,
    instructions: str | None = None,
) -> str:
    """Return the system prompt for a session offering ``tool_names``.

    Static global rules and tool sections precede ``SYSTEM_PROMPT_DYNAMIC_BOUNDARY``,
    and per-companion/space/environment sections follow it so Anthropic clients can
    cache the global prefix independently of session-local details.
    """
    offered = set(tool_names)
    shell = "pwsh" if "pwsh" in offered else "bash" if "bash" in offered else "(none)"
    environment = (
        texts.ENVIRONMENT_SECTION.replace("<<WORKDIR>>", workdir)
        .replace("<<PLATFORM>>", _PLATFORM_NAMES.get(platform, platform))
        .replace("<<SHELL>>", shell)
    )
    static_parts = [texts.TASK_AGENT_IDENTITY]
    for name, triggers, text in texts.TOOL_GUIDANCE_SECTIONS:
        if any(trigger in offered for trigger in triggers):
            static_parts.append(_tool_paragraph(name, text, offered))
    if "report" in offered:
        static_parts.append(texts.REPORT_GUIDANCE)
    if "note_lesson" in offered:
        static_parts.append(texts.NOTE_LESSON_GUIDANCE)
    if "report" in offered or "ask_user_question" in offered:
        # Which language that is, is said with each commission.
        static_parts.append(texts.USER_LANGUAGE_GUIDANCE)
    dynamic_parts: list[str] = []
    if instructions and instructions.strip():
        inst_static, inst_dynamic = split_system_prompt(instructions)
        if texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY in instructions:
            if inst_static:
                static_parts.append(inst_static)
            if inst_dynamic:
                dynamic_parts.append(inst_dynamic)
        else:
            dynamic_parts.append(instructions.strip())
    # What is this session's own comes last; see the module docstring.
    dynamic_parts.append(environment)
    return (
        "\n\n".join(static_parts)
        + f"\n\n{texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY}\n\n"
        + "\n\n".join(dynamic_parts)
    )
