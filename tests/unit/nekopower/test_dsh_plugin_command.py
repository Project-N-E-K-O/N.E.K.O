"""``neko-dsh-plugin``: how a task agent on dsh has the host add dsh plugins.

The scripts are run for real against the host's endpoint, with a made-up
host behind it that records what it was asked. What the host does with it is
in ``test_dsh_plugins.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from nekopower.dsh import install as install_module
from nekopower.dsh import plugin_command
from nekopower.dsh import profile
from nekopower.dsh.endpoint import PLUGINS_PATH, LocalEndpoint
from nekopower.dsh.install import INSTALLED_FILE, DshInstallation, executable_name
from nekopower.dsh.profile import PLUGINS_PASS_VARIABLE, PLUGINS_URL_VARIABLE

from .host_fakes import wait_until

TAG = "win-x64" if sys.platform == "win32" else "linux-x64"
WINDOWS = sys.platform == "win32"


class Host:
    """The endpoint, with a host behind it that answers ``answer`` and notes what it was asked."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, list[str]]] = []
        self.answer: tuple[int, str] = (0, "done")
        self.hold: asyncio.Event | None = None
        self.given_up = 0
        self.endpoint = LocalEndpoint(forwarder=None, tools=None, plugin_command=self._serve)  # type: ignore[arg-type]
        self.token = ""

    async def _serve(self, directory: str, arguments: list[str]) -> tuple[int, str]:
        self.asked.append((directory, arguments))
        if self.hold is not None:
            try:
                await self.hold.wait()
            except asyncio.CancelledError:
                self.given_up += 1
                raise
        return self.answer

    async def start(self) -> dict[str, str]:
        """Listen; returns what the commands of a dsh process find in their environment."""
        await self.endpoint.start()
        self.token = self.endpoint.issue_process_token()
        return self.endpoint.plugin_variables(self.token)


@pytest.fixture
async def host() -> Any:
    made = Host()
    yield made
    if made.hold is not None:
        made.hold.set()
    await made.endpoint.stop()


def _command(directory: Path) -> str:
    return str(directory / (f"{plugin_command.COMMAND}.cmd" if WINDOWS else plugin_command.COMMAND))


async def _run(
    directory: Path, *arguments: str, extra: dict[str, str] | None = None, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(
        subprocess.run, [_command(directory), *arguments], capture_output=True, encoding="utf-8", timeout=60,
        env={**os.environ, **(extra or {})}, cwd=cwd,
    )


needs_shell = pytest.mark.skipif(
    not shutil.which("powershell.exe") if WINDOWS else not (shutil.which("curl") or shutil.which("wget")),
    reason="what the script needs is not here",
)


@needs_shell
async def test_the_script_hands_its_arguments_to_the_host_and_ends_as_it_is_told(tmp_path: Path, host: Host) -> None:
    directory = plugin_command.write_command(tmp_path / "it's dsh")
    here = tmp_path / "\u6587\u4ef6 here"
    here.mkdir()
    # As behind a proxy: the host is on this computer, and no proxy is asked for it.
    variables = {**await host.start(), "http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}
    host.answer = (0, "dependencies:\n+ dsh-free-search 1.2.3 \u5b8c\u6210")

    done = await _run(directory, "add", "dsh-free-search", "a folder/it's", "\u63d2\u4ef6", extra=variables, cwd=here)

    assert (done.returncode, done.stderr) == (0, "")
    # (Windows may be set to have every .cmd say something first.)
    assert done.stdout.splitlines()[-2:] == ["dependencies:", "+ dsh-free-search 1.2.3 \u5b8c\u6210"]
    ((ran_in, arguments),) = host.asked
    assert Path(ran_in).resolve() == here.resolve()
    assert arguments == ["add", "dsh-free-search", "a folder/it's", "\u63d2\u4ef6"]

    host.answer = (7, "It did not work.")
    done = await _run(directory, "remove", "x", extra=variables)
    assert done.returncode == 7 and "It did not work." in done.stdout
    done = await _run(directory, extra=variables)
    assert host.asked[-1][1] == [] and done.returncode == 7


@needs_shell
async def test_the_script_does_nothing_without_the_host(tmp_path: Path, host: Host) -> None:
    directory = plugin_command.write_command(tmp_path / "dsh")
    done = await _run(directory, "add", "x")
    assert done.returncode == 1 and "only works in a session of N.E.K.O's dsh" in done.stderr
    variables = await host.start()
    for wrong in ({PLUGINS_PASS_VARIABLE: "another"}, {PLUGINS_URL_VARIABLE: "http://127.0.0.1:9/nobody"}):
        done = await _run(directory, "add", "x", extra={**variables, **wrong})
        assert done.returncode == 1 and "did not answer" in done.stderr
    # What dsh is gone from is no longer served.
    host.endpoint.revoke_process_token(host.token)
    assert (await _run(directory, "add", "x", extra=variables)).returncode == 1
    assert host.asked == []


def _where_the_script_is(script: subprocess.Popen[bytes]) -> str:
    """What a slow start looks like next to a script that broke before asking."""
    code = script.poll()
    if code is None:
        return "the script is still running"
    _, stderr = script.communicate(timeout=5)
    return f"the script ended with {code}; stderr: {stderr.decode(errors='replace')!r}"


@needs_shell
async def test_ending_the_script_tells_the_host_that_it_was_given_up(tmp_path: Path, host: Host) -> None:
    directory = plugin_command.write_command(tmp_path / "dsh")
    host.hold = asyncio.Event()
    environment = {**os.environ, **await host.start()}
    script = await asyncio.to_thread(
        subprocess.Popen, [_command(directory), "add", "x"], env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        # Like the other scripts here, give a cold Windows PowerShell up to 60s to start.
        try:
            await wait_until(lambda: bool(host.asked), timeout=60, what="the host being asked")
        except AssertionError as error:
            raise AssertionError(f"{error}; {_where_the_script_is(script)}") from None
        if WINDOWS:
            # As a shell whose command is given up ends it with all it started.
            ended = await asyncio.to_thread(
                subprocess.run, ["taskkill", "/PID", str(script.pid), "/T", "/F"], capture_output=True, timeout=30
            )
            assert ended.returncode == 0, ended.stderr
        else:
            script.send_signal(signal.SIGTERM)
        await asyncio.to_thread(script.communicate, timeout=30)
        await wait_until(lambda: host.given_up == 1, timeout=60, what="the host being told")
    finally:
        # Answered, whatever of it is still there ends by itself: the test fails then, and does not hang.
        host.hold.set()
        script.kill()


async def test_the_pass_of_the_commands_is_good_for_nothing_else(host: Host) -> None:
    """Every command dsh runs has it; the key to the models and the tools of a session are another matter."""
    variables = await host.start()
    given = variables[PLUGINS_PASS_VARIABLE]
    base = f"http://127.0.0.1:{host.endpoint.port}"
    assert variables[PLUGINS_URL_VARIABLE] == base + PLUGINS_PATH
    async with httpx.AsyncClient(trust_env=False) as client:
        async def asked(path: str, key: str, **headers: str) -> int:
            return (await client.post(
                base + path, content=b"1\n/here\nlist\n.", headers={"Authorization": f"Bearer {key}", **headers}
            )).status_code

        assert await asked(PLUGINS_PATH, given) == 200
        assert [await asked(path, given) for path in ("/model/v1/chat/completions", "/tools/mcp")] == [401, 401]
        # Nor the other way round, nor for a page in a browser.
        assert await asked(PLUGINS_PATH, host.token) == 401 and await asked(PLUGINS_PATH, "-") == 401
        assert await asked(PLUGINS_PATH, given, Origin="https://evil.test") == 403
        assert host.asked == [("/here", ["list"])]


async def test_a_command_whose_dsh_ends_while_it_asks_is_not_carried_out(host: Host) -> None:
    variables = await host.start()
    parts = iter([b"2\n/here\n", b"remove\nx\n."])
    answered: list[int] = []

    async def receive() -> dict[str, Any]:
        part = next(parts)
        if part.startswith(b"remove"):
            # Its first look at the pass is over by now.
            host.endpoint.revoke_process_token(host.token)
        return {"type": "http.request", "body": part, "more_body": not part.startswith(b"remove")}

    async def send(message: dict[str, Any]) -> None:
        answered.append(message.get("status", 0))

    key = f"Bearer {variables[PLUGINS_PASS_VARIABLE]}".encode()
    scope = {"type": "http", "method": "POST", "path": PLUGINS_PATH, "headers": [(b"authorization", key)]}
    await host.endpoint._asgi(scope, receive, send)
    assert answered[0] == 401 and host.asked == []


@pytest.mark.parametrize("body", [
    # Run without arguments in a directory called so, and with two empty ones, which a shell drops at the end.
    b"0\n/work\nremove\ngood\n.", b"2\n/work\nremove\ngood\n\n\n.", b"2\n/work\nremove\ngood",
    # An argument with a line break; one too few; nothing of the kind.
    b"1\n/here\nadd\nx\n.", b"2\n/here\nadd\n.", b"/here\nlist", b"", b"-1\n/here\n.", b"1\n/here\nlist",
    # A count no shorter than a number Python reads at all, and what is not written plainly.
    b"9" * 5000 + b"\n/here\n.", b"01\n/here\nlist\n.", b"\xd9\xa1\n/here\nlist\n.",
])
async def test_what_cannot_be_told_apart_is_not_guessed_at(host: Host, body: bytes) -> None:
    variables = await host.start()
    async with httpx.AsyncClient(trust_env=False) as client:
        answer = await client.post(
            variables[PLUGINS_URL_VARIABLE], content=body, headers={"Authorization": f"Bearer {variables[PLUGINS_PASS_VARIABLE]}"}
        )
    # Answered as the script prints it: with why, for the task agent to write the command otherwise.
    assert (answer.status_code, answer.text.split("\n")[0]) == (200, "1") and "line break" in answer.text
    assert host.asked == []


async def test_what_is_no_utf8_is_not_read_as_something_else(host: Host) -> None:
    variables = await host.start()
    async with httpx.AsyncClient(trust_env=False) as client:
        answer = await client.post(
            variables[PLUGINS_URL_VARIABLE], content=b"2\n/h\xe9re\nadd\nx\n.",
            headers={"Authorization": f"Bearer {variables[PLUGINS_PASS_VARIABLE]}"},
        )
    assert (answer.status_code, answer.text.split("\n")[0]) == (200, "1") and "UTF-8" in answer.text
    assert host.asked == []


@needs_shell
@pytest.mark.skipif(WINDOWS, reason="cmd.exe passes no line break in an argument on to the script")
async def test_a_command_with_a_line_break_says_so(tmp_path: Path, host: Host) -> None:
    directory = plugin_command.write_command(tmp_path / "dsh")
    done = await _run(directory, "add", "one\ntwo", extra=await host.start())
    assert done.returncode == 1 and "line break" in done.stdout and host.asked == []


@pytest.mark.parametrize(("body", "asked"), [
    (b"0\n/here\n.", ("/here", [])), (b"2\n/here\nlist\n\n.", ("/here", ["list", ""])),
    (b"3\n/a b\nadd\nx y\n\n.\n", ("/a b", ["add", "x y", ""])),
])
def test_what_the_script_sends_is_read_as_it_was_meant(body: bytes, asked: tuple[str, list[str]]) -> None:
    assert plugin_command.parse_request(body) == asked


async def test_without_a_host_that_does_it_the_command_is_told_nothing() -> None:
    endpoint = LocalEndpoint(forwarder=None, tools=None)  # type: ignore[arg-type]
    await endpoint.start()
    try:
        assert endpoint.plugin_variables(endpoint.issue_process_token()) == {}
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.post(f"http://127.0.0.1:{endpoint.port}{PLUGINS_PATH}")).status_code == 404
    finally:
        await endpoint.stop()


def test_dsh_leaves_the_commands_what_they_find_the_host_by() -> None:
    """It takes these out of their environment: names of its own, and what looks like a secret."""
    import re

    for name in (PLUGINS_URL_VARIABLE, PLUGINS_PASS_VARIABLE):
        assert not re.search("KEY|PASSWORD|SECRET|TOKEN", name, re.IGNORECASE) and not name.startswith("DSH_")


def _installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DshInstallation:
    monkeypatch.setattr(install_module, "platform_tag", lambda: TAG)
    dsh = DshInstallation(tmp_path / "dsh")
    dsh.runtime_dir().mkdir(parents=True)
    (dsh.runtime_dir() / executable_name(TAG)).write_bytes(b"dsh")
    (dsh.runtime_dir() / INSTALLED_FILE).write_text("{}", encoding="utf-8")
    return dsh


def _stamps(directory: Path) -> dict[str, int]:
    return {str(path.relative_to(directory)): path.stat().st_mtime_ns for path in directory.rglob("*") if path.is_file()}


def test_the_command_is_written_when_dsh_starts_and_put_in_front_of_its_path(tmp_path, monkeypatch):
    dsh = _installed(tmp_path, monkeypatch)

    launch = dsh.launch()

    assert launch.path == (tmp_path / "dsh" / "bin",) and launch.registry == tmp_path / "dsh" / "plugins.json"
    written = _stamps(launch.path[0])
    assert written and all(Path(name).name.startswith(plugin_command.COMMAND) for name in written)
    # Started again: the same text is not written again.
    dsh.launch()
    assert _stamps(launch.path[0]) == written

    environment = profile.child_environment(
        {"Path": "C:/somewhere"}, home=launch.home, token="t", path=launch.path, extra={"MORE": "1"}
    )
    assert environment["Path"] == os.pathsep.join([str(launch.path[0]), "C:/somewhere"])
    assert "PATH" not in environment and environment["MORE"] == "1" and environment[profile.KEY_VARIABLE] == "t"
    assert profile.child_environment({}, home=launch.home, token="t", path=launch.path)["PATH"] == str(launch.path[0])
    # A dsh that serves no session has no key to a model, whatever the host's environment says.
    inherited = {profile.KEY_VARIABLE: "old"}
    assert profile.KEY_VARIABLE not in profile.child_environment(inherited, home=launch.home, token="")


def test_on_the_path_there_is_the_cmd_alone_so_powershell_does_not_run_the_script_by_its_policy(tmp_path):
    directory = plugin_command.write_command(tmp_path / "dsh", windows=True)

    # PowerShell picks a .ps1 on the PATH before the .cmd of the same name, and a .ps1 runs only
    # when the execution policy lets it; the .cmd runs it with the policy stepped around.
    assert sorted(path.name for path in directory.iterdir() if path.is_file()) == [f"{plugin_command.COMMAND}.cmd"]
    script = directory / plugin_command.SCRIPT_DIR / f"{plugin_command.COMMAND}.ps1"
    assert script.is_file()
    cmd = (directory / f"{plugin_command.COMMAND}.cmd").read_text(encoding="ascii")
    assert f'-ExecutionPolicy Bypass -File "%~dp0{plugin_command.SCRIPT_DIR}' + chr(92) + f'{plugin_command.COMMAND}.ps1"' in cmd


@pytest.mark.skipif(not (WINDOWS and shutil.which("powershell.exe")), reason="Windows PowerShell only")
async def test_powershell_that_runs_no_scripts_still_runs_the_command_and_keeps_its_variables(tmp_path, host):
    directory = plugin_command.write_command(tmp_path / "dsh")
    # As a task agent's shell would call it by its name, with a policy that runs no script; and started from
    # PowerShell 7, whose own Microsoft.PowerShell.Utility Windows PowerShell then finds first: its cmdlets
    # are there, but what 5.1 adds to its own as script functions is not.
    utility = tmp_path / "ps7-modules" / "Microsoft.PowerShell.Utility"
    utility.mkdir(parents=True)
    (utility / "Microsoft.PowerShell.Utility.psd1").write_text(
        '@{ GUID = "1DA87E53-152B-403E-98DC-74D7B4D63D59"; ModuleVersion = "7.0.0.0"; '
        'CompatiblePSEditions = @("Core"); PowerShellVersion = "3.0"; '
        'NestedModules = "Microsoft.PowerShell.Commands.Utility.dll"; '
        'CmdletsToExport = @("New-Object", "Select-Object", "Out-Null", "Write-Output"); FunctionsToExport = @() }\n',
        encoding="utf-8",
    )
    line = (f"$env:PATH = '{directory};' + $env:PATH; neko-dsh-plugin add x; "
            "Write-Output \"code=$LASTEXITCODE answer=$answer\"")
    environment = {**os.environ, **await host.start()}
    environment["PSModulePath"] = os.pathsep.join([str(utility.parent), os.environ.get("PSModulePath", "")])
    done = await asyncio.to_thread(
        subprocess.run, ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Restricted", "-Command", line],
        capture_output=True, text=True, timeout=60, env=environment,
    )

    # (Nothing the script sets is left in the caller's shell.)
    assert "done" in done.stdout and "code=0 answer=\n" in done.stdout, done.stdout + done.stderr
    assert host.asked[0][1] == ["add", "x"]


def test_whatever_goes_wrong_writing_the_command_dsh_still_starts(tmp_path, monkeypatch):
    dsh = _installed(tmp_path, monkeypatch)

    def garbled(*args, **kwargs):
        raise UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(plugin_command, "write_command", garbled)

    launch = dsh.launch()

    assert launch.executable == dsh.runtime_dir() / executable_name(TAG) and launch.path == ()


def test_a_file_that_cannot_be_replaced_leaves_no_temporary_file(tmp_path, monkeypatch):
    target = tmp_path / "command"

    def refuse(*args):
        raise PermissionError("in use")

    monkeypatch.setattr(plugin_command.os, "replace", refuse)
    with pytest.raises(PermissionError):
        plugin_command._write(target, "text", encoding="utf-8")
    assert list(tmp_path.iterdir()) == []


async def test_an_uninstall_removes_the_command_and_its_pnpm(tmp_path):
    root = tmp_path / "dsh"
    for name in ("bin", "pnpm/11.29.0", "pnpm/store", "home/profiles"):
        (root / name).mkdir(parents=True)

    await DshInstallation(root).uninstall()

    assert sorted(item.name for item in root.iterdir()) == ["home"]


@pytest.mark.parametrize(("command", "calls"), [
    ("neko-dsh-plugin add a b", [("add", "a", "b")]),
    ("cd x && neko-dsh-plugin add a && neko-dsh-plugin add b; echo c", [("add", "a"), ("add", "b")]),
    ('& "C:\\N.E.K.O\\bin\\neko-dsh-plugin.cmd" add "D:\\my plugins\\x"', [("add", "D:\\my plugins\\x")]),
    ("neko-dsh-plugin add 'it is'/here", [("add", "it is/here")]),
    ("neko-dsh-plugin list; neko-dsh-plugin remove a", []),
    ("neko-dsh-plugin list | cat && neko-dsh-plugin update", [("update",)]),
    ("neko-dsh-plugin\nadd a", [()]),
    # What the shell will put there is not what the user was shown.
    ("p=evil; neko-dsh-plugin add $p", [("add", "$p")]),
    ("(neko-dsh-plugin add a)>log", [("add", "a")]),
    # Where its output goes, and a comment, are no arguments of it.
    *((f"neko-dsh-plugin add a {end}", [("add", "a")]) for end in (
        "2>&1", "2>/dev/null", "> log.txt", "1>log 2>&1", "2>&1 | tail -5", "*>&1", "*> $null", "</dev/null", "# for later",
    )),
    ("neko-dsh-plugin add a>log", [("add", "a")]),
    ("neko-dsh-plugin add a2>log", [("add", "a2")]),
    ("neko-dsh-plugin add a#b '#c' 2", [("add", "a#b", "#c", "2")]),
    ("echo nothing", []),
])
def test_what_a_command_line_asks_to_add_is_read_as_it_is_written(command, calls):
    assert plugin_command.adding_calls(command) == calls


# The same cases as the frontend's recognizer is tested with (``askWarning``).
_COMMANDS = json.loads(
    (Path(__file__).resolve().parents[3] / "frontend" / "plugin-manager" / "src" / "components" / "power"
     / "dshPluginCommands.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    ("command", "adds"),
    [(command, True) for command in _COMMANDS["adds"]] + [(command, False) for command in _COMMANDS["local"]],
)
def test_which_commands_add_a_plugin(command, adds):
    assert plugin_command.adds_plugin(command) is adds


@pytest.mark.parametrize("lang", ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
def test_the_question_about_adding_a_plugin_says_what_a_plugin_may_do(lang):
    from config.nekopower_settings import QUERY_PERMISSION_ROW_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import PERMISSION_CATEGORY_TEXTS, PERMISSION_OPTION_NAMES
    from nekopower.host.reports import describe_permission, render_question
    from utils.tokenize import count_tokens

    command = "neko-dsh-plugin add dsh-free-search && echo done"
    question = {"kind": "permission", "category": "run_command", "detail": {"command": command},
                "options": ["always", "session", "once", "deny"]}
    words = PERMISSION_CATEGORY_TEXTS[lang]["dsh_plugin_add"].format(detail=command)

    assert words in render_question("add a search plugin", question, lang)
    # The whole command stays in the question: what else it does is seen.
    assert words in describe_permission(question, lang)
    # In a line of a query the answers on offer are kept whatever the words take.
    long = {**question, "detail": {"command": command + " " + "x" * 2000}}
    line = describe_permission(long, lang, max_tokens=QUERY_PERMISSION_ROW_MAX_TOKENS - 40)
    names = " / ".join(PERMISSION_OPTION_NAMES[lang].values())
    assert line.endswith(f"({names})") and count_tokens(line) <= QUERY_PERMISSION_ROW_MAX_TOKENS - 40
    # Any other command is asked about as before.
    other = render_question("t", {**question, "detail": {"command": "neko-dsh-plugin list"}}, lang)
    assert PERMISSION_CATEGORY_TEXTS[lang]["run_command"].format(detail="neko-dsh-plugin list") in other


def test_a_task_agent_on_dsh_is_told_how_to_add_a_plugin_and_what_to_say_first():
    from config.prompts.prompts_nekopower_dsh import DSH_HOST_TOOLS_SECTION
    from utils.tokenize import count_tokens

    assert f"`{plugin_command.COMMAND} add <package>`" in DSH_HOST_TOOLS_SECTION
    assert "no sandbox" in DSH_HOST_TOOLS_SECTION and "agree" in DSH_HOST_TOOLS_SECTION
    assert "{{" not in DSH_HOST_TOOLS_SECTION
    paragraph = DSH_HOST_TOOLS_SECTION[DSH_HOST_TOOLS_SECTION.index("To add a dsh plugin"):]
    # In every session's system prompt: kept short.
    assert count_tokens(paragraph) < 90
