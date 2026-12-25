"""What dsh is given is the same, byte for byte, as before its driver was made one of the generic ACP driver's.

dsh's driver became a subclass of ``nekopower.acp.driver.AcpRuntime``
(design document ``02``, section 3). What its model is sent is assembled by
dsh from what the driver hands it: the profile it is started with (the
paragraphs of its system prompt, its tools, its model), what the host
tells each session in the first message, and the definitions of the host's
tools. All of that is taken here for a session that is offered every tool,
and its digest compared with the one taken on the commit before the change.

A change to any of it is a change to what dsh's model is sent, which the
owner is shown before it is made (with the number of calls, tokens and
time, before and after). Where one is made on purpose, take the digest
anew (``python -m pytest <this file> -s`` prints it) and say so in the
pull request.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from nekopower.dsh.driver import DshLaunch, DshRuntime
from nekopower.runtime.host import HostCallbacks
from nekopower.runtime.protocol import ModelConfig
from tests.unit.nekopower.fakes import Recorder, make_spec

pytestmark = [
    pytest.mark.integration_serial,
    # The tools and the paragraphs dsh is given differ by platform; the unit tests run on Windows.
    pytest.mark.skipif(sys.platform != "win32", reason="taken on Windows"),
]

FAKE = Path(__file__).with_name("fake_dsh.py")
# As taken on 7d29011fcb, the commit before dsh's driver was made a subclass of the generic one, but for the words of the
# report's ``artifacts``, which say since that files other than images are handed over too (``nekopower.host.handed_files``).
DIGEST = "f73b437f20e7bdd3f510b47b291b2683d6a57a6a31202cf8e5455849c8b54c2c"


def _callbacks() -> HostCallbacks:
    async def answer(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        del session_id, payload
        return {"ok": True}

    names = ("report", "note_lesson", "web_search", "subagent_start", "subagent_list", "subagent_send",
             "subagent_interrupt", "session_list", "session_read", "session_send", "wake_schedule")
    return HostCallbacks(**{name: answer for name in names})


async def _taken(tmp_path: Path) -> dict[str, Any]:
    """What dsh was given for one session over two turns, with what differs from run to run taken out."""
    from nekopower.dsh.host_tools import _definition

    home = tmp_path / "dsh-home"
    home.mkdir()
    events = Recorder()
    runtime = DshRuntime(
        events, _callbacks(),
        launch=lambda: DshLaunch(executable=Path(sys.executable), home=home, leading=(str(FAKE),)),
        environment={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"},
    )
    spec = make_spec(
        tmp_path, instructions="Commission: tidy the desk.\nKeep the papers in order.",
        model=ModelConfig(model="fake-model", base_url="http://127.0.0.1:9/v1", api_key="test-key", context_window=64_000),
    )
    try:
        await runtime.start(spec)
        started = await events.wait_for(lambda event: event["type"] in ("started", "error"))
        assert started["type"] == "started", started
        tools = [_definition(tool) for tool in runtime._tools.offer("s1").tools.values()]
        for text in ("first piece of work", "second piece of work"):
            position = len(events.events)
            await runtime.prompt("s1", text)
            await events.wait_ended("s1", start=position)
    finally:
        await runtime.shutdown()
    rows = [json.loads(line) for line in (home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    patch_path = Path(next(row for row in rows if row["kind"] == "initialize")["argv"][3])
    taken = {
        "initialize": next(row for row in rows if row["kind"] == "initialize")["params"],
        "services": next(row for row in rows if row["kind"] == "session/new")["services"],
        "model_option": next(row for row in rows if row["kind"] == "session/set_config_option")["value"],
        "prompts": [row["text"] for row in rows if row["kind"] == "session/prompt"],
        "tools": tools,
        "patch": patch_path.read_text(encoding="utf-8"),
    }
    text = json.dumps(taken, sort_keys=True, ensure_ascii=False)
    # What is of this run only: where it ran, and the port and keys of the host's listener.
    once = json.dumps(str(tmp_path))[1:-1]
    # Also as it is written inside the patch, itself a JSON text: escaped twice.
    for path in sorted({str(tmp_path), str(tmp_path).replace("\\", "/"), once, json.dumps(once)[1:-1]}, key=len, reverse=True):
        text = text.replace(path, "<tmp>")
    text = re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:<port>", text)
    return json.loads(text)


async def test_what_dsh_is_given_is_what_it_was_given_before(tmp_path: Path) -> None:
    taken = await _taken(tmp_path)
    digest = hashlib.sha256(json.dumps(taken, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    print(f"\nwhat dsh is given: {digest}")
    # A first message for the first turn, the work alone for the second; every tool, the subagent ones included.
    assert taken["prompts"][0].startswith("[From the host, for this commission]") and taken["prompts"][1] == "second piece of work"
    assert "subagent" in {tool["name"] for tool in taken["tools"]}
    assert digest == DIGEST
