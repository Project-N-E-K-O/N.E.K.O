"""ZCode driven as an ACP agent: the driver, the bridge as a process, and an ``app-server`` that is faked.

The fake speaks as ZCode's published source has it (4.2.0, ``82a618d``):
messages without ``jsonrpc``, parameters it does not know refused, and what
it asks of its host asked again until it is answered. What a prompt does is
in the prompt, a word a line.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp.catalog import Cautious, Detect, Kind
from nekopower.acp.connection import AcpConnection, AcpError
from nekopower.acp.driver import AcpLaunch, AcpRuntime
from nekopower.acp.handshake import initialize_params, negotiate
from nekopower.acp.zcode_bridge import APP_SERVER, translated
from nekopower.runtime.host import HostCallbacks
from tests.unit.nekopower.fakes import Recorder, make_spec

pytestmark = pytest.mark.integration_serial

KIND = Kind(id="zcode", display="ZCode", detect=Detect(names=("zcode",)), usage="none", cautious=Cautious(modes=("build",)))

FAKE = r'''
import json, os, sys, threading, time
from pathlib import Path

assert sys.argv[1:] == ["app-server", "--stdio"]
HOME, OPTIONS = Path(os.environ["FAKE_ZCODE_HOME"]), os.environ.get("FAKE_ZCODE", "").split(",")
HOME.mkdir(parents=True, exist_ok=True)
STORE, RECORD = HOME / "sessions.json", HOME / "record.jsonl"
lock, answers, count = threading.Lock(), {}, [0]
kept = json.loads(STORE.read_text()) if STORE.exists() else {}
up, stops, busy = {}, {}, [2 if "busy" in OPTIONS else 0]

KNOWN = {
    "runtime/capabilities": set(),
    "session/create": {"workspace", "mode", "persistence", "titleGenerationEnabled", "mcpServers"},
    "session/resume": {"sessionId", "mcpServers"},
    "session/subscribe": {"sessionId", "deliveryKind"},
    "session/setMode": {"sessionId", "mode"},
    "session/send": {"sessionId", "content", "inputId", "attachments"},
    "session/stop": {"sessionId"},
    "session/close": {"sessionId"},
    "session/read": {"sessionId", "messageLimit"},
    "session/messages": {"sessionId", "direction", "limit", "afterMessageId"},
    "session/list": {"limit"},
}

def write(message):
    with lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()

def note(kind, what):
    with lock, RECORD.open("a", encoding="utf-8") as out:
        out.write(json.dumps([kind, what]) + "\n")

def save():
    STORE.write_text(json.dumps(kept))

def ask(method, params, times=1):
    there, box = threading.Event(), {}
    for _ in range(times):
        with lock:
            count[0] += 1
            answers["server-%d" % count[0]] = (there, box)
            number = "server-%d" % count[0]
        write({"id": number, "method": method, "params": params})
        time.sleep(0.05 if times > 1 else 0)
    there.wait(30)
    note(method, box.get("message"))
    return box["message"]

class Bad(Exception):
    pass

def snapshot(session_id, available):
    kept_one = kept[session_id]
    return {
        "session": {"sessionId": session_id, "workspace": {"workspacePath": kept_one["cwd"], "workspaceKey": kept_one["cwd"]}},
        "settings": {
            "mode": {"current": kept_one["mode"]},
            "model": {"available": [{"id": "glm"}] if available else []},
        },
    }

def opened(session_id):
    prefers = ask("session/requestRuntimePreferences", {"sessionId": session_id, "scope": "runtime-materialization"})
    if "result" in prefers and "old" in OPTIONS and "agentAlwaysBackgroundEnabled" in prefers["result"]:
        raise Bad(-32603, 'Unrecognized key: "agentAlwaysBackgroundEnabled"')
    up[session_id] = True
    return snapshot(session_id, "no-model" not in OPTIONS)

def event(session_id, kind, payload):
    write({"method": "session/event", "params": {"sessionId": session_id, "type": kind, "seq": 1, "payload": payload}})

def permission(session_id, tool, given, call_id):
    allow = {"decision": "allow", "reason": "Approved once"}
    said = ask("interaction/requestPermission", {
        "requestId": "ask-" + call_id, "sessionId": session_id, "toolCallId": call_id, "toolName": tool, "reason": "side effects",
        "riskLevel": "medium", "input": given, "options": [
            {"optionId": "allow_once", "kind": "allow_once", "name": "Allow once", "response": allow},
            {"optionId": "allow_project", "kind": "allow_always", "name": "Always", "response": {"decision": "allow", "permissionUpdates": []}},
            {"optionId": "deny", "kind": "deny", "name": "Deny", "response": {"decision": "deny", "reason": "not wanted"}},
        ],
    }, times=2)
    return said["result"]["decision"] == "allow"

def call(session_id, tool, given, call_id, result, asked=True):
    event(session_id, "model.streaming", {"kind": "tool_call", "toolCallId": call_id, "toolName": tool, "input": given})
    event(session_id, "tool.updated", {"kind": "scheduled", "toolCallId": call_id, "toolName": tool, "inputOmitted": True})
    if asked and not permission(session_id, tool, given, call_id):
        event(session_id, "permission.resolved", {"toolCallId": call_id, "decision": "deny", "reason": "not wanted"})
        return
    event(session_id, "tool.updated", {"kind": "started", "toolCallId": call_id, "startedAt": 1})
    event(session_id, "tool.updated", {"kind": "result", "toolCallId": call_id, "result": result, "duration": 1})

def turn(session_id, text, input_id):
    # Taken first, and carried out after that.
    time.sleep(0.1)
    say = lambda words: event(session_id, "model.streaming", {"kind": "text_delta", "delta": words, "partId": "part-1"})
    stop, end, reason = stops[session_id], {"resultType": "success", "response": "", "inputId": input_id}, "prompt_completed"
    event(session_id, "turn.started", {"inputId": input_id, "input": text})
    failed = None
    for line in text.splitlines():
        word, _, rest = line.strip().partition(" ")
        if word == "hello":
            event(session_id, "model.streaming", {"kind": "reasoning_delta", "delta": "Greet them."})
            say("Hello")
            say(" there")
        elif word == "edit":
            call(session_id, "Edit", {"file_path": rest, "old_string": "a", "new_string": "b"}, "call-edit", {
                "success": True, "content": "Updated", "display": {
                    "kind": "file_diff", "filePath": rest, "additions": 1, "deletions": 1,
                    "structuredPatch": [{"oldStart": 1, "oldLines": 2, "newStart": 1, "newLines": 2, "lines": [" one", "-a", "+b"]}],
                },
            })
        elif word == "run":
            call(session_id, "Bash", {"command": rest, "description": "Run it"}, "call-run", {"success": False, "content": "Exit code 3\nno"})
        elif word == "todo":
            todos = [{"content": "look", "status": "completed", "priority": "high"}, {"content": "write", "status": "pending", "priority": "low"}]
            call(session_id, "TodoWrite", {"todos": todos}, "call-todo", {"success": True, "content": "ok"}, asked=False)
        elif word in ("question", "plan"):
            schema = {"interaction": "plan_approval"} if word == "plan" else {"toolName": "AskUserQuestion"}
            ask("interaction/requestUserInput", {
                "requestId": word, "sessionId": session_id, "toolCallId": "call-" + word, "schema": schema, "input": {"plan": "1. go"},
            })
        elif word == "wait" and stop.wait(20):
            end["resultType"] = "cancelled"
            break
        elif word == "fail":
            failed = {"type": "ModelError", "message": "used up", "attribution": {"statusCode": int(rest)}}
        elif word == "silent":
            end["response"] = "said at the end only"
    if failed:
        event(session_id, "turn.failed", {"error": failed, "turnPhase": "model", "inputId": input_id})
        reason = "prompt_failed"
    else:
        event(session_id, "turn.completed", end)
    kept[session_id]["said"].append(text)
    save()
    del stops[session_id]
    write({"method": "state.updated", "params": {"type": "state.updated", "scope": "session", "sessionId": session_id, "reason": reason}})

def answer(method, given):
    if method not in KNOWN:
        raise Bad(-32601, "Method not found: " + method)
    if set(given) - KNOWN[method]:
        raise Bad(-32602, "Invalid params")
    session_id = given.get("sessionId")
    if method == "runtime/capabilities":
        return {}
    if method == "session/create":
        session_id = "sess_%d" % (len(kept) + 1)
        kept[session_id] = {"cwd": given["workspace"]["workspacePath"], "mode": given["mode"], "said": []}
        try:
            return opened(session_id)
        except Bad:
            del kept[session_id]
            raise
    if method == "session/list":
        return {"sessions": [
            {"sessionId": key, "title": "t", "updatedAt": 1766000000000, "workspace": {"workspacePath": one["cwd"]}} for key, one in kept.items()
        ]}
    if method == "session/resume":
        if session_id not in kept:
            raise Bad(-32004, "Session not found: " + session_id)
        return opened(session_id)
    if session_id not in up:
        raise Bad(-32004, "Session is not active: " + session_id)
    if method == "session/setMode":
        kept[session_id]["mode"] = given["mode"]
        save()
    elif method == "session/close":
        del up[session_id]
    elif method == "session/stop" and session_id in stops:
        stops[session_id].set()
    elif method == "session/messages":
        rows = [json.loads(line) for line in (HOME / "messages.jsonl").read_text().splitlines()]
        ids = [row["info"]["messageId"] for row in rows]
        begin = ids.index(given["afterMessageId"]) + 1 if given.get("afterMessageId") else 0
        return {"messages": rows[begin:begin + given["limit"]]}
    elif method == "session/send":
        if session_id in stops or busy[0]:
            busy[0] = max(0, busy[0] - 1)
            # What it was at by itself is over: of that this tells, and not of the prompt.
            write({"method": "state.updated", "params": {"sessionId": session_id, "reason": "prompt_completed"}})
            raise Bad(-32010, "A prompt is already running for this session")
        stops[session_id] = threading.Event()
        threading.Thread(target=turn, args=(session_id, given["content"], given["inputId"]), daemon=True).start()
        return {"sessionId": session_id, "accepted": True, "stateRevision": 1}
    return {}

def serve(message):
    note(message["method"], message.get("params"))
    try:
        write({"id": message["id"], "result": answer(message["method"], message.get("params") or {})})
    except Bad as bad:
        write({"id": message["id"], "error": {"code": bad.args[0], "message": bad.args[1]}})

write({"method": "startup/storageState", "params": {"phase": "checking"}})
for line in sys.stdin:
    message = json.loads(line)
    if set(message) - {"id", "method", "params", "result", "error"}:
        write({"id": "invalid-message", "error": {"code": -32600, "message": "Invalid ZCode Protocol message"}})
    elif "method" in message:
        threading.Thread(target=serve, args=(message,), daemon=True).start()
    elif message["id"] in answers:
        there, box = answers[message["id"]]
        box.setdefault("message", message)
        there.set()
'''


class Agent:
    """The driver over the bridge over the fake, with what the fake was asked and answered."""

    def __init__(self, tmp_path: Path, options: str, host: Any) -> None:
        self.home = tmp_path / "zcode-home"
        script = tmp_path / "fake_zcode.py"
        script.write_text(FAKE, encoding="utf-8")
        command = (sys.executable, str(script), *APP_SERVER)
        assert command is not None
        self.command = command
        self.environment = {**os.environ, "FAKE_ZCODE_HOME": str(self.home), "FAKE_ZCODE": options}
        self.events = Recorder()
        self.runtime = AcpRuntime(
            self.events, host, name="ZCode", kind=KIND, launch=lambda: AcpLaunch(argv=command, through=translated), environment=self.environment,
        )

    def record(self, kind: str) -> list[Any]:
        lines = (self.home / "record.jsonl").read_text(encoding="utf-8").splitlines()
        return [what for told, what in map(json.loads, lines) if told == kind]

    async def started(self, spec: Any) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.start(spec)
        return await self.events.wait_for(lambda event: event["type"] in ("started", "error"), start=position)

    async def run(self, text: str) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.prompt("s1", text)
        return await self.events.wait_ended("s1", 20.0, start=position)


@pytest.fixture
async def agent(tmp_path: Path):
    made: list[Agent] = []

    def make(options: str = "", *, allow: bool | None = None) -> Agent:
        async def decide(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            made[-1].asked.append(payload)
            return {"allow": allow}

        made.append(Agent(tmp_path, options, HostCallbacks(decide_permission=decide) if allow is not None else None))
        made[-1].asked = []
        return made[-1]

    yield make
    for item in made:
        await item.runtime.shutdown()


async def test_a_session_begins_in_the_careful_mode_takes_work_and_ends(tmp_path: Path, agent) -> None:
    zcode = agent()
    spec = make_spec(tmp_path)
    assert (await zcode.started(spec))["type"] == "started"
    (created,) = zcode.record("session/create")
    assert created["workspace"] == {"workspacePath": spec.workdir, "workspaceKey": spec.workdir}
    assert (created["mode"], created["persistence"], created["titleGenerationEnabled"]) == ("build", "deferred", False)
    # It began in that mode: set once more, the mode would become the one the user's own next sessions begin in.
    assert zcode.record("session/setMode") == []
    assert zcode.record("session/requestRuntimePreferences")[0]["result"]["agentAlwaysBackgroundEnabled"] is False

    ended = await zcode.run("hello")
    assert (ended["reason"], ended["text"]) == ("completed", "Hello there")
    assert [event["delta"] for event in zcode.events.of("thinking")] == ["Greet them."]
    # A reply that was not told piece by piece is told at the end.
    assert (await zcode.run("silent"))["text"] == "said at the end only"


async def test_what_it_asks_about_goes_to_the_host_once_and_is_answered_with_what_the_option_says(tmp_path: Path, agent) -> None:
    zcode = agent(allow=True)
    spec = make_spec(tmp_path)
    await zcode.started(spec)
    path = str(Path(spec.workdir, "a.txt"))

    await zcode.run(f"edit {path}\nrun rm -r build\ntodo")

    # Asked twice by ZCode, under two ids, and once here.
    assert [(asked["category"], asked.get("path"), asked.get("command")) for asked in zcode.asked] == [
        ("workdir_files", path, None), ("run_command", None, "rm -r build"),
    ]
    assert [said["result"] for said in zcode.record("interaction/requestPermission")] == [
        {"decision": "allow", "reason": "Approved once"},
    ] * 2
    edit, run = zcode.events.of("tool_end")
    assert (edit["tool_name"], edit["is_error"], edit["text"]) == ("Edit", False, f"changed {path}\nUpdated")
    assert [(file["path"], file["status"], file["added"], file["deleted"]) for file in edit["files"]] == [(path, "modified", 1, 1)]
    assert (run["is_error"], run["exit_code"]) == (True, 3)
    assert [event["tool_kind"] for event in zcode.events.of("tool_start")] == ["edit", "shell"]
    (plan,) = zcode.events.of("plan")
    assert plan["steps"] == [{"text": "look", "status": "completed"}, {"text": "write", "status": "pending"}]


async def test_what_is_not_allowed_is_told_so_and_shown_as_refused(tmp_path: Path, agent) -> None:
    zcode = agent(allow=False)
    await zcode.started(make_spec(tmp_path))
    assert (await zcode.run("run rm -r build\nhello"))["reason"] == "completed"
    assert zcode.record("interaction/requestPermission")[0]["result"] == {"decision": "deny", "reason": "not wanted"}
    (ended,) = zcode.events.of("tool_end")
    assert ended["denied"] is True and ended["is_error"] is True


async def test_a_question_is_not_answered_and_leaving_the_plan_mode_is_let_pass(tmp_path: Path, agent) -> None:
    zcode = agent(allow=False)
    await zcode.started(make_spec(tmp_path))
    await zcode.run("question\nplan")
    question, plan = (said["result"] for said in zcode.record("interaction/requestUserInput"))
    assert question["action"] == "decline" and "Nobody can be shown this question" in question["reason"]
    assert plan == {"action": "accept", "content": {"answer": "approve"}}
    assert zcode.asked == []


async def test_a_stop_ends_the_turn(tmp_path: Path, agent) -> None:
    zcode = agent()
    await zcode.started(make_spec(tmp_path))
    position = len(zcode.events.events)
    await zcode.runtime.prompt("s1", "hello\nwait")
    await zcode.events.wait_for(lambda event: event["type"] == "text", start=position)
    await zcode.runtime.abort("s1")
    ended = await zcode.events.wait_ended("s1", 10.0, start=position)
    assert ended["reason"] == "aborted" and zcode.record("session/stop")
    assert (await zcode.run("hello"))["reason"] == "completed"


async def test_a_session_is_taken_up_in_another_process_and_made_careful_first(tmp_path: Path, agent) -> None:
    zcode = agent()
    spec = make_spec(tmp_path)
    await zcode.started(spec)
    await zcode.run("hello")
    await zcode.runtime.shutdown()
    store = zcode.home / "sessions.json"
    kept = json.loads(store.read_text())
    # Its user let it do anything meanwhile, in ZCode itself.
    kept["sess_1"]["mode"] = "yolo"
    store.write_text(json.dumps(kept))

    assert (await zcode.started(spec))["resumed"] is True
    assert zcode.record("session/setMode") == [{"sessionId": "sess_1", "mode": "build"}]
    await zcode.runtime.shutdown()

    store.write_text("{}")
    # It is gone there: begun anew, as with any agent.
    assert (await zcode.started(spec))["resumed"] is False


async def test_without_a_model_it_says_how_to_have_one_and_a_limit_is_told_as_one(tmp_path: Path, agent) -> None:
    refused = await agent("no-model").started(make_spec(tmp_path))
    assert refused["type"] == "error"
    assert "ZCode is not signed in" in refused["message"] and "an API key in its settings" in refused["message"]

    zcode = agent()
    await zcode.started(make_spec(tmp_path))
    ended = await zcode.run("fail 429")
    assert ended["reason"] == "error" and ended["error"] == "a limit of its account is reached: used up"


async def test_a_turn_it_began_itself_is_waited_for_and_an_older_one_is_asked_again(tmp_path: Path, agent) -> None:
    zcode = agent("busy,old")
    assert (await zcode.started(make_spec(tmp_path)))["type"] == "started"
    # The first preferences had something it did not know: then it was told none.
    assert zcode.record("session/requestRuntimePreferences")[-1]["error"]["code"] == -32601
    assert (await zcode.run("hello"))["text"] == "Hello there"
    assert len(zcode.record("session/send")) == 3


async def test_what_was_said_is_replayed_and_sessions_are_listed(tmp_path: Path, agent) -> None:
    zcode, sent = agent(), []
    zcode.home.mkdir()
    (zcode.home / "sessions.json").write_text(json.dumps({
        "sess_9": {"cwd": str(tmp_path), "mode": "yolo", "said": []}, "sess_8": {"cwd": "elsewhere", "mode": "build", "said": []},
    }))
    messages = [
        {"info": {"role": "user", "messageId": f"m{number}", "time": {"created": 1766000000000}}, "parts": [
            {"type": "text", "text": "<reminder>", "synthetic": True}, {"type": "text", "text": f"do {number}"},
        ]} for number in range(200)
    ]
    messages.append({"info": {"role": "assistant", "messageId": "a", "time": {"created": 1766000001000}}, "parts": [
        {"type": "reasoning", "text": "hm", "partId": "p1"},
        {"type": "tool", "partId": "p2", "callId": "c1", "tool": "Read", "state": {
            "status": "completed", "input": {"file_path": "/a"}, "output": "text", "title": "Read", "metadata": {},
        }},
        {"type": "text", "text": "done", "partId": "p3"},
    ]})
    (zcode.home / "messages.jsonl").write_text("\n".join(map(json.dumps, messages)))

    async def refuse(method: str, params: dict[str, Any]) -> None:
        raise AssertionError(method)

    connection = AcpConnection(on_notification=lambda method, params: sent.append(params["update"]), on_request=refuse)
    await connection.open(zcode.command, cwd=str(tmp_path), env=zcode.environment, through=translated)
    try:
        can = negotiate(await connection.request("initialize", initialize_params(), timeout=20))
        assert (can.load, can.resume, can.close, can.list, can.images, can.http) == (True, True, True, True, True, False)
        listed = await connection.request("session/list", {"cwd": str(tmp_path)}, timeout=20)
        assert listed["sessions"] == [
            {"sessionId": "sess_9", "cwd": str(tmp_path), "title": "t", "updatedAt": "2025-12-17T19:33:20+00:00"},
        ]
        loaded = await connection.request("session/load", {"sessionId": "sess_9", "cwd": str(tmp_path), "mcpServers": []}, timeout=20)
        # Careful from the start, whoever takes it up and whatever it was let do before.
        assert loaded["modes"]["currentModeId"] == "build" and zcode.record("session/setMode")[0]["mode"] == "build"
        with pytest.raises(AcpError) as gone:
            await connection.request("session/load", {"sessionId": "sess_7", "cwd": str(tmp_path)}, timeout=20)
        assert gone.value.code == -32002
        # Modes that ask less cannot be had through here.
        with pytest.raises(AcpError):
            await connection.request("session/set_mode", {"sessionId": "sess_9", "modeId": "yolo"}, timeout=20)
        assert await connection.request("session/close", {"sessionId": "sess_9"}, timeout=20) == {}
    finally:
        await connection.close(5.0)
    said = [update for update in sent if update["sessionUpdate"] == "user_message_chunk"]
    assert [update["content"]["text"] for update in said] == [f"do {number}" for number in range(200)]
    assert [update["sessionUpdate"] for update in sent[200:]] == [
        "agent_thought_chunk", "tool_call", "tool_call_update", "agent_message_chunk",
    ]
    assert sent[-1]["_meta"] == {"timestamp": 1766000001000} and sent[-2]["status"] == "completed"


async def test_it_ends_with_zcode_and_says_what_it_was_asked_for_last(tmp_path: Path) -> None:
    script = tmp_path / "gone.py"
    script.write_text("import sys\nsys.stderr.write('no database\\n')\nsys.exit(4)\n")
    connection = AcpConnection(on_notification=lambda *_: None, on_request=None)
    await connection.open((sys.executable, str(script), *APP_SERVER), cwd=str(tmp_path), env=dict(os.environ), through=translated)
    try:
        with pytest.raises(AcpError, match="ZCode ended by itself"):
            await connection.request("initialize", initialize_params(), timeout=20)
        for _ in range(100):
            if not connection.alive:
                break
            await asyncio.sleep(0.05)
        assert not connection.alive and "no database" in connection.stderr_tail
    finally:
        await connection.close(5.0)


def test_a_turn_ends_where_zcode_ends_in_the_middle_of_it(tmp_path):
    script = tmp_path / "zcode.py"
    script.write_text(
        "import json, sys\n"
        "def say(message):\n    sys.stdout.write(json.dumps(message) + '\\n')\n    sys.stdout.flush()\n"
        "session = {'session': {'sessionId': 's'}, 'settings': {'mode': {'current': 'build'}, 'model': {'current': {'id': 'm'}}}}\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    if message.get('method') == 'session/send':\n"
        "        say({'id': message['id'], 'result': {}})\n        sys.exit(1)\n"
        "    if 'id' in message:\n        say({'id': message['id'], 'result': session})\n",
        encoding="utf-8",
    )
    process = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    before = set(threading.enumerate())
    translated(process)

    def ask(number, method, params):
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}).encode() + b"\n")
        process.stdin.flush()

    ask(1, "session/new", {"cwd": str(tmp_path)})
    assert json.loads(process.stdout.readline())["id"] == 1
    ask(2, "session/prompt", {"sessionId": "s", "prompt": [{"type": "text", "text": "hi"}]})
    process.stdout.read()
    process.wait(10)
    # (Its input is not closed here: whoever has the process may keep it for long.)
    # Nobody waits for the end of a turn that no word comes of any more.
    until = time.monotonic() + 10
    while [thread for thread in threading.enumerate() if thread not in before] and time.monotonic() < until:
        time.sleep(0.05)
    assert [thread.name for thread in threading.enumerate() if thread not in before] == []
