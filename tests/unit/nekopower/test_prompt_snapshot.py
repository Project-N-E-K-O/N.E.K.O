"""Locks the system prompt and the tool definitions a task agent's model receives.

The wording comes from dsh, where it was tuned against benchmarks, so a change
must be deliberate. When one is intended, regenerate the expected files with::

    NEKOPOWER_UPDATE_SNAPSHOTS=1 pytest tests/unit/nekopower/test_prompt_snapshot.py

and review the diff of ``tests/unit/nekopower/snapshots/``.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from config.prompts import prompts_nekopower as texts
from config.prompts.prompts_nekopower_tools import DSH_TOOL_SCHEMAS, NEKOPOWER_TOOL_SCHEMAS
from nekopower.runtime.host import HOST_CALLS
from nekopower.runtime.prompt import build_system_prompt, split_system_prompt, strip_system_prompt_boundary
from nekopower.runtime.protocol import RuntimeLimits
from nekopower.runtime.tools import PARALLEL_TOOLS, build_tools
from nekopower.runtime.tools.base import SessionInbox, SpillStore, ToolContext
from nekopower.runtime.tools.goal import GoalState
from nekopower.runtime.tools.jobs import JobRegistry
from nekopower.runtime.tools.monitor import MonitorRegistry
from nekopower.runtime.tools.plan import PLAN_FILENAME, PlanState
from nekopower.runtime.tools.todo import TodoState
from utils.llm_prompt_leak_check import check_text_for_leaks

SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("NEKOPOWER_UPDATE_SNAPSHOTS") == "1"


class _Host:
    def __init__(self, capabilities: frozenset[str]) -> None:
        self.capabilities = capabilities

    async def call(self, session_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("no host call is made while building tools")


def _build(platform: str, workdir: str, capabilities: frozenset[str], *, images: bool, **prompt: Any):
    context = ToolContext(
        session_id="snapshot",
        workdir=Path(workdir),
        spill=SpillStore(Path(workdir) / "outputs"),
        host=_Host(capabilities),
        limits=RuntimeLimits(),
        supports_images=images,
        platform=platform,
        inbox=SessionInbox(),
        jobs=JobRegistry(lambda job: None),
        todos=TodoState(),
        goals=GoalState(default_rounds=20, max_rounds=100),
        emit_report=lambda payload: None,
        session_dir=Path(workdir),
        plan=PlanState(Path(workdir) / PLAN_FILENAME),
        monitors=MonitorRegistry(lambda kind, text: None),
    )
    tools = build_tools(context)
    system = build_system_prompt(
        tool_names=[tool.name for tool in tools], workdir=workdir, platform=platform, **prompt
    )
    schemas = [
        {"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters)}
        for tool in tools
    ]
    return tools, system, schemas


VARIANTS: dict[str, dict[str, Any]] = {
    # Windows, a model that accepts images, every host callback present.
    "win32-full": {
        "platform": "win32",
        "workdir": "C:\\work\\project",
        "capabilities": frozenset(HOST_CALLS),
        "images": True,
        "instructions": "Project notes supplied by the host go here.",
    },
    # Elsewhere, a text-only model and no host at all.
    "posix-minimal": {
        "platform": "linux",
        "workdir": "/work/project",
        "capabilities": frozenset(),
        "images": False,
    },
}


def _check(path: Path, actual: str) -> None:
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(actual.encode("utf-8"))
        return
    assert path.is_file(), f"missing snapshot {path.name}; see this module's docstring"
    expected = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    assert actual == expected, (
        f"{path.name} no longer matches what the runtime sends. If the change is intended, "
        "regenerate the snapshots as described in this module's docstring."
    )


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_system_prompt_and_tool_definitions_match_the_snapshot(name: str) -> None:
    variant = dict(VARIANTS[name])
    _tools, system, schemas = _build(
        variant.pop("platform"), variant.pop("workdir"), variant.pop("capabilities"), **variant
    )
    _check(SNAPSHOTS / f"system-prompt.{name}.expected.md", system + "\n")
    _check(
        SNAPSHOTS / f"tool-schemas.{name}.expected.json",
        json.dumps(schemas, ensure_ascii=False, indent=1) + "\n",
    )


def test_snapshots_are_not_left_in_update_mode() -> None:
    assert not UPDATE, "NEKOPOWER_UPDATE_SNAPSHOTS rewrote the snapshots; rerun without it"


def test_offered_tools_depend_on_platform_images_and_host() -> None:
    full, system_full, _ = _build("win32", "C:\\w", frozenset(HOST_CALLS), images=True)
    minimal, system_minimal, _ = _build("linux", "/w", frozenset(), images=False)
    full_names = [tool.name for tool in full]
    minimal_names = [tool.name for tool in minimal]
    assert full_names == sorted(full_names) and minimal_names == sorted(minimal_names)
    # (more_tools without a host: the goal tools are the runtime's own, and reached through it.)
    assert minimal_names == [
        "bash", "edit", "glob", "grep", "job_kill", "job_list", "job_output", "monitor", "more_tools", "read",
        "todo_write", "web_fetch", "write",
    ]
    assert set(full_names) - set(minimal_names) == {
        "pwsh", "read_image", "ask_user_question", "report", "note_lesson", "web_search",
        "subagent",
        "enter_plan_mode", "exit_plan_mode",
        # (For the leader of a project alone: the host withholds them from every other session.)
        "hand_over", "start_team",
    }
    # What is needed only now and then is no tool of a session: one line of more_tools for its group.
    by_name = {tool.name: tool for tool in full}
    assert [line.split(":")[0] for line in by_name["more_tools"].description.split("\n")[1:]] == [
        "- sessions", "- agents", "- goal", "- staff", "- tasks", "- plugins",
    ]
    lone = {tool.name: tool for tool in minimal}["more_tools"].description
    assert [line.split(":")[0] for line in lone.split("\n")[1:]] == ["- goal", "- tasks"]
    assert "bash" not in full_names
    # Only read-only tools may run side by side.
    for tool in full + minimal:
        assert (tool.execution_mode == "parallel") == (tool.name in PARALLEL_TOOLS)
    # A paragraph appears only with its tool.
    assert "web_search results are external" in system_full
    assert "web_search" not in system_minimal
    assert "Check the [exit code: N] marker on every bash result" in system_minimal
    assert "bash result" not in system_full
    assert "`[exit code: 1]` without a signal marker" in system_full
    assert "Shell tool: pwsh" in system_full and "Shell tool: bash" in system_minimal


def test_subagent_tools_need_all_four_host_callbacks() -> None:
    partial = frozenset({"subagent_start", "subagent_list"})
    tools = _build("linux", "/w", partial, images=False)[0]
    assert "subagent" not in [tool.name for tool in tools]
    assert "- agents:" not in {tool.name: tool for tool in tools}["more_tools"].description


def test_tool_definitions_are_exactly_those_in_config() -> None:
    from config.prompts.prompts_nekopower_space import (
        NOTE_LESSON_FORGET_PARAMETER,
        NOTE_LESSON_SUPERSEDES_PARAMETER,
        NOTE_LESSON_TOPIC_PARAMETER,
    )
    from config.prompts.prompts_nekopower_tools import (
        REPORT_ARTIFACTS_PARAMETER,
        REPORT_DUTY_PARAMETER,
        REPORT_PR_PARAMETER,
    )

    tools, _system, schemas = _build("win32", "C:\\w", frozenset(HOST_CALLS), images=True)
    catalog = {**DSH_TOOL_SCHEMAS, **NEKOPOWER_TOOL_SCHEMAS}
    # A session that is not another task agent's says what it takes with its report:
    # inline artifacts and duty after the others, and nothing else of the definition changed.
    plain = catalog["report"]
    with_duty = {
        **plain,
        "parameters": {
            **plain["parameters"],
            "properties": {
                **plain["parameters"]["properties"],
                "artifacts": REPORT_ARTIFACTS_PARAMETER,
                "duty": REPORT_DUTY_PARAMETER,
                "create_pr": REPORT_PR_PARAMETER,
            },
        },
    }
    plain_note = catalog["note_lesson"]
    with_note_corrections = {
        **plain_note,
        "parameters": {
            **plain_note["parameters"],
            "properties": {
                **plain_note["parameters"]["properties"],
                "topic": NOTE_LESSON_TOPIC_PARAMETER,
                "supersedes": NOTE_LESSON_SUPERSEDES_PARAMETER,
                "forget": NOTE_LESSON_FORGET_PARAMETER,
            },
            "required": [f for f in plain_note["parameters"].get("required", ()) if f != "content"],
        },
    }
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS

    # more_tools is its head and one line for each group the session has.
    with_groups = {
        **catalog["more_tools"],
        "description": "\n".join(
            [catalog["more_tools"]["description"], *(f"- {name}: {group['line']}" for name, group in ON_DEMAND_GROUPS.items())]
        ),
    }
    overrides = {"report": with_duty, "note_lesson": with_note_corrections, "more_tools": with_groups}
    for schema in schemas:
        assert schema == overrides.get(schema["name"], catalog[schema["name"]])
    # A tool is offered by its name or reached through more_tools, never both; and a name is one tool's.
    reached = [tool for group in ON_DEMAND_GROUPS.values() for tool in group["tools"]]
    assert len(reached) == len(set(reached)) and not set(reached) & set(catalog)
    assert not set(ON_DEMAND_GROUPS) & (set(reached) | set(catalog))
    reported = next(schema for schema in schemas if schema["name"] == "report")
    assert list(reported["parameters"]["properties"]) == [
        *plain["parameters"]["properties"], "artifacts", "duty", "create_pr",
    ]
    # The catalog itself is as it was: a task agent another one started is offered report without them.
    assert "duty" not in catalog["report"]["parameters"]["properties"]
    assert "artifacts" not in catalog["report"]["parameters"]["properties"]
    # Nothing in config is left without an implementation (bash is the POSIX twin of pwsh).
    assert set(catalog) - {tool.name for tool in tools} == {"bash"}
    blob = json.dumps(catalog)
    assert "sandbox" not in blob.lower()
    assert "DSH_" not in blob
    assert "ripgrep" not in blob


def test_the_prompt_has_no_unrendered_placeholders_and_no_banned_words() -> None:
    for variant in VARIANTS.values():
        options = dict(variant)
        _tools, system, schemas = _build(
            options.pop("platform"), options.pop("workdir"), options.pop("capabilities"), **options
        )
        assert check_text_for_leaks(system) == []
        assert "<<" not in system
        text = (system + json.dumps(schemas)).lower()
        for banned in ("skill", "master", "deepseek", "claude code", "anthropic", "claude.md", "advisor", "observer"):
            assert banned not in text
        assert not re.search(r"\bfamiliar\b", text)


def test_the_tools_of_the_host_gateway_add_nothing_to_the_system_prompt() -> None:
    # The keyboard-and-mouse tool and the browser tools are not tools of the
    # runtime, and a session is not offered them: the host's gateway hands a
    # group over, with how it is used, when a task agent loads it. So the
    # system prompt is the same with the gateway's tools as without, and
    # would be even if those tools were listed by their own names.
    from config.prompts.prompts_nekopower_builtin import (
        BROWSER_TOOL_NAMES,
        BUILTIN_GROUP_GUIDANCE,
        COMPUTER_TOOL_NAME,
    )

    variant = dict(VARIANTS["win32-full"])
    platform, workdir = variant.pop("platform"), variant.pop("workdir")
    tools, without, _schemas = _build(platform, workdir, variant.pop("capabilities"), **variant)
    own = [tool.name for tool in tools]
    del variant["images"]

    def prompt(*offered_by_the_gateway: str) -> str:
        return build_system_prompt(
            tool_names=[*own, *offered_by_the_gateway], workdir=workdir, platform=platform, **variant
        )

    assert prompt() == without
    assert prompt("capability_search", "capability_call", "plugin__weather__today") == without
    assert prompt(COMPUTER_TOOL_NAME, *BROWSER_TOOL_NAMES) == without
    for guidance in BUILTIN_GROUP_GUIDANCE.values():
        assert guidance not in without
    # The snapshot that held the two paragraphs is gone with them.
    assert not (SNAPSHOTS / "system-prompt.win32-builtin-tools.expected.md").exists()


def test_dsh_paragraph_variants_follow_the_offered_tools() -> None:
    def prompt(*names: str) -> str:
        return build_system_prompt(tool_names=names, workdir="/w", platform="linux")

    assert "Read an existing file before overwriting it with write." in prompt("write")
    assert "and prefer edit for targeted changes." in prompt("write", "edit")
    # (The static section ends at the dynamic boundary; the environment follows it.)
    assert (
        f"to search file contents.\n\n{texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY}\n\nWorking directory: /w"
        in prompt("grep")
    )
    assert "to search file contents.\n\nWorking directory: /w" in strip_system_prompt_boundary(prompt("grep"))
    assert "Use read on a matched file" in prompt("grep", "read")
    assert "Use the returned source snippets when available" in prompt("web_search")
    assert "Follow up with web_fetch" in prompt("web_search", "web_fetch")
    assert texts.TASK_AGENT_IDENTITY in prompt()
    # Caller instructions containing an explicit dynamic boundary place static host content before it.
    mixed = build_system_prompt(
        tool_names=("read", "report"),
        workdir="/w",
        platform="linux",
        instructions=f"Static preset notes.\n\n{texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY}\n\nDynamic space notes.",
        instructions_encoded=True,
    )
    static_part, dynamic_part = split_system_prompt(mixed)
    assert static_part.endswith("Static preset notes.")
    assert dynamic_part.startswith("Dynamic space notes.\n\nWorking directory: /w")


def test_what_differs_from_one_session_to_the_next_comes_last() -> None:
    # Two sessions offered the same tools by the same host differ in their
    # working directory. (The language they answer in is not in the system
    # prompt: it is named with each commission.) Everything in front of the
    # working directory is the same text for both, so a provider that kept
    # the head of one session's requests has it for the other's.
    def prompt(workdir: str) -> str:
        return build_system_prompt(
            tool_names=("read", "grep", "report"),
            workdir=workdir,
            platform="win32",
            instructions="You work for Lan.\n\nWhat the space holds.",
        )

    one, other = prompt("C:\\sessions\\a\\work"), prompt("D:\\photos")
    shared = len(os.path.commonprefix([one, other]))
    assert one[:shared].endswith("What the space holds.\n\nWorking directory: ")
    # In order: identity, the tools, the user's language, the host's own, the environment.
    environment = "Working directory: C:\\sessions\\a\\work\nPlatform: Windows\nShell tool: (none)"
    marks = [
        texts.TASK_AGENT_IDENTITY,
        "Use the read tool",
        texts.REPORT_GUIDANCE,
        texts.USER_LANGUAGE_GUIDANCE,
        "You work for Lan.",
        environment,
    ]
    places = [one.index(mark) for mark in marks]
    assert places == sorted(places) and one.endswith(environment)
    # Without the host's tools, too, the environment is the end of it.
    plain = build_system_prompt(tool_names=("read",), workdir="/w", platform="linux", instructions="Yours.")
    assert plain.endswith("Yours.\n\nWorking directory: /w\nPlatform: Linux\nShell tool: (none)")


def test_literal_boundary_in_preset_and_space_brief_survives_split_and_strip() -> None:
    from nekopower.runtime.prompt import escape_system_prompt_boundary

    boundary = texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY
    preset_literal = f"Static preset mentions {boundary} and \\{boundary}."
    space_literal = f"Dynamic frame.\n\nSpace notes mention {boundary}."
    instructions = (
        f"{escape_system_prompt_boundary(preset_literal)}"
        f"\n\n{boundary}\n\n"
        f"{escape_system_prompt_boundary(space_literal)}"
    )

    assert strip_system_prompt_boundary(instructions) == f"{preset_literal}\n\n{space_literal}"

    assembled = build_system_prompt(
        tool_names=("read", "report"),
        workdir="/w",
        platform="linux",
        instructions=instructions,
        instructions_encoded=True,
    )
    static_part, dynamic_part = split_system_prompt(assembled)
    assert preset_literal in static_part
    assert boundary not in static_part.replace(preset_literal, "")
    assert space_literal in dynamic_part
    assert boundary not in dynamic_part.replace(space_literal, "")
    assert f"{preset_literal}\n\n{space_literal}" in strip_system_prompt_boundary(assembled)

    # Raw protocol instructions (instructions_encoded=False) preserve backslashes and literal
    # boundary strings even when both appear together in the same string.
    raw_instructions = f"Keep \\{boundary} and {boundary} verbatim."
    assert strip_system_prompt_boundary(f"Keep \\{boundary} verbatim.") == f"Keep \\{boundary} verbatim."
    raw_assembled = build_system_prompt(
        tool_names=("read", "report"),
        workdir="/w",
        platform="linux",
        instructions=raw_instructions,
        instructions_encoded=False,
    )
    _raw_static, raw_dynamic = split_system_prompt(raw_assembled)
    assert raw_dynamic.startswith(raw_instructions)
    assert raw_instructions in strip_system_prompt_boundary(raw_assembled)
