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

"""The command a task agent on dsh adds dsh plugins with: ``neko-dsh-plugin``.

A task agent could not use ``dsh plugin`` itself: dsh takes every ``DSH_``
variable out of the environment of the commands it runs, so one run from a
session would add to the user's own ``~/.dsh``, not to the dsh of the data
root; it needs a ``pnpm``, which most computers have not; and a plugin added
past the host counts as one nobody confirmed, over which commissions in dsh
lose their commands (``profile.has_only_confirmed_plugins``).

So the host writes a small script, when it starts dsh, into a directory it
puts in front of the PATH of the dsh process (and so of the commands dsh
runs). The script hands its arguments to the host and prints the answer
(``parse_request``, ``render_answer``); the host does the work, the same way
as for the console (``plugins.DshPlugins.serve_command``).

What the user is told before a plugin is added, and why, is in
``config/prompts/prompts_nekopower_dsh.py`` and in the permission question
(``nekopower.host.reports``): a plugin runs inside the dsh process, with
everything that process may do, and without a sandbox. That question is asked
about every command line that may add one, whatever was allowed before
(``nekopower.host.task_agents.callbacks``), and the host carries out only
what was in a line the user said yes to (``adding_calls``).
"""

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path

COMMAND = "neko-dsh-plugin"
BIN_DIR = "bin"
# Below ``bin``, not on the PATH: PowerShell would run a ``.ps1`` it finds
# there before the ``.cmd`` of the same name, under the execution policy the
# ``.cmd`` steps around (by default one that runs no script at all).
SCRIPT_DIR = "lib"

# What only looks at the plugins dsh has; the host answers it itself.
LISTING_COMMANDS = ("list", "ls")
# What pnpm (and dsh) do without fetching anything.
LOCAL_COMMANDS = (
    *LISTING_COMMANDS,
    "remove", "rm", "uninstall", "un", "why", "allow-version", "revoke-version", "version-exemptions",
)
# Of those, the ones that bring no plugin in. Not ``allow-version``: it lets dsh load a
# plugin version it would refuse.
HARMLESS_COMMANDS = tuple(command for command in LOCAL_COMMANDS if command != "allow-version")

# Each call of the script in a command line, with the word after it. Any call
# whose first word is not one of ``HARMLESS_COMMANDS`` may bring a plugin in
# (``add``, but also ``update``, ``install``, an option before ``add``), so the
# permission question about it says what a plugin may do. The frontend
# recognizes the same (``components/power/ask.ts``).
# The word is looked for on the same line only: a command on the next one is no argument.
_CALL = re.compile(rf"{COMMAND}(?:\.cmd)?['\"]?(?:[ \t]+['\"]?([^\s'\"]*))?", re.IGNORECASE)
# A call, and each word behind it up to what ends it for a shell; a quoted part may stand anywhere in a word.
_NAMED = re.compile(rf"{COMMAND}(?:\.cmd)?['\"]?", re.IGNORECASE)
# Neither a comment is one, nor what stands in front of ``>`` to say which output is meant (``2>&1``).
_WORD = re.compile(r"""[ \t]+(?!\#|(?:\d+|\*)[<>])((?:'[^'\r\n]*'|"[^"\r\n]*"|[^\s'";&|<>()])+)""")

_HEADER = (
    "Written by N.E.K.O when it starts dsh; a change made here is lost.",
    "Adds, removes and lists the plugins of N.E.K.O's dsh: neko-dsh-plugin add <package>.",
    "It hands its arguments to N.E.K.O, which does the work, and prints what came of it.",
)
_OUTSIDE = "this only works in a session of N.E.K.O's dsh; elsewhere, use the page about the runtime in N.E.K.O."


def bin_dir(root: Path) -> Path:
    return root / BIN_DIR


def adds_plugin(command: str) -> bool:
    """Whether a command line may add a dsh plugin: it calls ``neko-dsh-plugin`` other than to look or remove."""
    return any((call.group(1) or "").lower() not in HARMLESS_COMMANDS for call in _CALL.finditer(command or ""))


def adding_calls(command: str) -> list[tuple[str, ...]]:
    """Return the arguments of each call in a command line that may add a dsh plugin, without their quotes.

    As they stand there. One the shell makes up when it runs the line (a
    variable, a loop) is returned as it is written, which is not what the
    script will send: the user was not shown what it stands for.
    """
    calls = []
    for call in _NAMED.finditer(command or ""):
        words, at = [], call.end()
        while (word := _WORD.match(command, at)) is not None:
            words.append(re.sub(r"'([^']*)'|\"([^\"]*)\"", lambda part: part[1] if part[1] is not None else part[2], word[1]))
            at = word.end()
        if (words[0] if words else "").lower() not in HARMLESS_COMMANDS:
            calls.append(tuple(words))
    return calls


def render_powershell() -> str:
    """Return the PowerShell script behind ``neko-dsh-plugin.cmd``."""
    from nekopower.dsh.profile import PLUGINS_PASS_VARIABLE, PLUGINS_URL_VARIABLE

    return "\n".join(
        [
            *(f"# {line}" for line in _HEADER),
            "",
            "$ErrorActionPreference = 'Stop'",
            "function Say($text) { [Console]::Error.WriteLine(\"neko-dsh-plugin: $text\") }",
            f"if (-not $env:{PLUGINS_URL_VARIABLE} -or -not $env:{PLUGINS_PASS_VARIABLE}) {{",
            f"  Say '{_OUTSIDE.replace(chr(39), chr(39) * 2)}'",
            "  exit 1",
            "}",
            "try {",
            "  try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { }",
            f"  $request = [Net.WebRequest]::Create($env:{PLUGINS_URL_VARIABLE})",
            "  $request.Method = 'POST'",
            "  $request.ContentType = 'text/plain; charset=utf-8'",
            "  $request.Headers.Add('Authorization', \"Bearer $($env:" + PLUGINS_PASS_VARIABLE + ")\")",
            # The address is this computer's own: no proxy is asked, and fetching a plugin may take its time.
            "  $request.Proxy = $null",
            "  $request.Timeout = -1",
            "  $request.ReadWriteTimeout = -1",
            "  $lines = @([string]$args.Count, (Get-Location -PSProvider FileSystem).ProviderPath) + @($args) + @('.')",
            "  $body = (New-Object Text.UTF8Encoding $false).GetBytes($lines -join \"`n\")",
            "  $stream = $request.GetRequestStream()",
            "  $stream.Write($body, 0, $body.Length)",
            "  $stream.Close()",
            "  $reader = New-Object IO.StreamReader ($request.GetResponse().GetResponseStream()), ([Text.Encoding]::UTF8)",
            "  $answer = $reader.ReadToEnd().Split([char[]]\"`n\", 2)",
            "  $reader.Close()",
            "  $code = [int]$answer[0]",
            "} catch {",
            "  Say \"N.E.K.O did not answer: $($_.Exception.Message)\"",
            "  exit 1",
            "}",
            "if ($answer.Count -gt 1 -and $answer[1]) { [Console]::Out.WriteLine($answer[1]) }",
            "exit $code",
            "",
        ]
    )


def render_cmd() -> str:
    """Return ``neko-dsh-plugin.cmd``: it runs the PowerShell script beside it with its arguments."""
    return (
        "@echo off\r\n"
        f"rem {_HEADER[0]}\r\n"
        f'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0{SCRIPT_DIR}\\{COMMAND}.ps1" %*\r\n'
        "exit /b %ERRORLEVEL%\r\n"
    )


def render_sh() -> str:
    """Return ``neko-dsh-plugin`` for macOS and Linux."""
    from nekopower.dsh.profile import PLUGINS_PASS_VARIABLE, PLUGINS_URL_VARIABLE

    return "\n".join(
        [
            "#!/bin/sh",
            *(f"# {line}" for line in _HEADER),
            "set -u",
            "say() { printf 'neko-dsh-plugin: %s\\n' \"$*\" >&2; }",
            f"url=${{{PLUGINS_URL_VARIABLE}:-}}",
            f"pass=${{{PLUGINS_PASS_VARIABLE}:-}}",
            "if [ -z \"$url\" ] || [ -z \"$pass\" ]; then",
            f"  say '{_OUTSIDE.replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'",
            "  exit 1",
            "fi",
            # The dot at the end keeps the shell from taking empty arguments at the end away with the line breaks.
            "body=$(echo \"$#\"; pwd; [ \"$#\" = 0 ] || printf '%s\\n' \"$@\"; echo .)",
            # The address is this computer's own: no proxy is asked, and fetching a plugin may take its time.
            "ask() {",
            "  if command -v curl >/dev/null 2>&1; then",
            (
                "    exec curl -fsS --noproxy '*' -H \"Authorization: Bearer $pass\" "
                "-H 'Content-Type: text/plain; charset=utf-8' --data-binary \"$body\" \"$url\""
            ),
            "  elif command -v wget >/dev/null 2>&1; then",
            (
                "    exec wget -q -O - --no-proxy --tries=1 --timeout=0 --header=\"Authorization: Bearer $pass\" "
                "--header='Content-Type: text/plain; charset=utf-8' --post-data=\"$body\" \"$url\""
            ),
            "  fi",
            "  say 'neither curl nor wget is there to reach N.E.K.O with.'",
            "  exit 1",
            "}",
            "answer=$(mktemp) || exit 1",
            # A child, waited for: a signal to this script is acted on at once and ends the request,
            # by which N.E.K.O knows that the command was given up, and stops.
            "ask > \"$answer\" &",
            "child=$!",
            "stop() { kill \"$child\" 2>/dev/null; rm -f \"$answer\"; exit \"$1\"; }",
            "trap 'stop 143' TERM; trap 'stop 130' INT; trap 'stop 129' HUP",
            "if ! wait \"$child\"; then say 'N.E.K.O did not answer.'; stop 1; fi",
            "code=$(sed -n 1p \"$answer\")",
            "sed 1d \"$answer\"",
            "rm -f \"$answer\"",
            "case $code in ''|*[!0-9]*) exit 1 ;; esac",
            "exit \"$code\"",
            "",
        ]
    )


def write_command(root: Path, *, windows: bool | None = None) -> Path:
    """Blocking: write ``neko-dsh-plugin`` into ``<root>/bin`` and return that directory.

    A file is written only when its text changed, so starting dsh again
    leaves it alone.
    """
    windows = os.name == "nt" if windows is None else windows
    directory = bin_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    if windows:
        # Windows PowerShell reads a script without a byte order mark in the
        # system's code page.
        scripts = directory / SCRIPT_DIR
        scripts.mkdir(exist_ok=True)
        _write(scripts / f"{COMMAND}.ps1", render_powershell(), encoding="utf-8-sig")
        _write(directory / f"{COMMAND}.cmd", render_cmd(), encoding="ascii")
    else:
        target = directory / COMMAND
        _write(target, render_sh(), encoding="utf-8")
        target.chmod(0o755)
    return directory


def parse_request(body: bytes) -> tuple[str, list[str]]:
    """Return where the command ran and its arguments, from what the script sent.

    One to a line, behind the number of arguments and the directory, and a
    dot last. Raises ``ValueError``, saying why, when there are more lines or
    fewer than that: a line break in the name of the directory or in an
    argument, and where one ends is anybody's guess. (Any such break makes
    for more lines than the arguments counted; the dot keeps empty arguments
    at the end from going unnoticed.) Raises it too for what is no UTF-8:
    read otherwise, it would name another file than the one meant.
    """
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("the directory or an argument is not written in UTF-8") from None
    count, *lines = text.removesuffix("\n").split("\n")
    # Compared as written: the scripts write the number plainly, and a number too long to read is no count.
    if count != str(len(lines) - 2) or lines[-1:] != ["."]:
        raise ValueError("the directory or an argument holds a line break")
    return lines[0], lines[1:-1]


def render_answer(code: int, text: str) -> bytes:
    """Return what the script is answered: the exit code it is to end with, and on the next lines what it prints."""
    return f"{code}\n{text}".encode("utf-8")


def _write(path: Path, text: str, *, encoding: str) -> None:
    data = text.encode(encoding)
    try:
        if path.read_bytes() == data:
            return
    except OSError:
        # Not there yet, or not readable: it is written below either way.
        pass
    import tempfile

    # A name of its own: two dsh processes may be started at once, from two threads.
    handle, name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(temporary, path)
    finally:
        # Gone once it took the file's place; otherwise (an error, an interruption) not left behind.
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
