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

"""Permission gate for the built-in tools.

Every built-in tool call passes the loop's before-tool hook built here. The
hook classifies the call and asks the host's ``decide_permission`` callback.
This module supplies the plumbing and the default decision; asking the user
and remembering the answer belong to the host.

Categories and their default (design section 10.1):

=================  ======================================================  =======
category           what                                                    default
=================  ======================================================  =======
``workdir_files``  reading or writing a path inside the working directory  allow
``outside_read``   reading a path outside the working directory            ask
``outside_write``  writing a path outside the working directory            ask
``run_command``    running a shell command                                 ask
``other``          tools that touch neither files nor the shell            allow
=================  ======================================================  =======

The host is consulted for every category except ``other``. Without a host
callback the default applies and ``ask`` is refused, because nobody can be
asked.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from nekopower.runtime.host import HostBridge
from nekopower.runtime.loop.messages import ToolCall
from nekopower import TASK_CONTROL_TOOLS
from nekopower.runtime.tools.base import resolve_path

Category = Literal["workdir_files", "outside_read", "outside_write", "run_command", "other"]
Decision = Literal["allow", "ask"]

CATEGORIES: tuple[str, ...] = (
    "workdir_files",
    "outside_read",
    "outside_write",
    "run_command",
    "other",
)

# Not one of the categories above, which are those of this runtime's tools:
# what the dsh runtime asks the host before a call of a tool of the host's
# gateway (``decide_permission`` in ``nekopower.runtime.host``).
GATEWAY_CALL_CATEGORY = "gateway"
# Nor is this: what the dsh runtime asks before a call of one of the host's
# own tools that the host may have to ask the user about (a web search).
HOST_TOOL_CALL_CATEGORY = "host_tool"

_READ_TOOLS = {"read": "file_path", "read_image": "file_path", "glob": "path", "grep": "path"}
_WRITE_TOOLS = {"write": "file_path", "edit": "file_path"}
_COMMAND_TOOLS = frozenset({"pwsh", "bash", "monitor"})
# The tools that write a file, for a host that rules on a path by itself.
WRITE_TOOL_NAMES: frozenset[str] = frozenset(_WRITE_TOOLS)
_CANCEL_POLL_SECONDS = 0.05

NO_APPROVER_REASON = (
    "permission denied: this action needs the user's approval and no approver is connected"
)


# Narrow set of irreversible destructive or remote-download-and-execute shell
# patterns that should never be silently bypassed by broad allow rules.
_DESTRUCTIVE_COMMAND_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:mkfs(?:\.[a-z0-9]+)?|Clear-Disk|Format-Volume)\b|"
            r"\bdd\b[^\n;|&]*\bof=/dev/(?!null\b|zero\b|full\b|shm/)|"
            r"\bformat\s+[a-zA-Z]:",
            re.IGNORECASE,
        ),
        "disk or filesystem formatting command",
    ),
    (
        re.compile(
            r"(?:\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da|a)?sh\b|"
            r"\b(?:irm|iwr|Invoke-WebRequest|Invoke-RestMethod)\b[^\n|]*\|\s*(?:iex|Invoke-Expression)\b)",
            re.IGNORECASE,
        ),
        "remote download piped directly into shell execution",
    ),
    (
        re.compile(r"\bgit\s+push\b[^\n;|&]*(?:\s--force(?![-\w])|\s-f\b)", re.IGNORECASE),
        "git force push without --force-with-lease",
    ),
    (
        re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE),
        "git reset --hard discards uncommitted work",
    ),
    (
        re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        "fork bomb pattern",
    ),
)

_SHELL_SEGMENT_SPLIT_RE = re.compile(r"(?:\r?\n|&&|\|\||[;|&])+")
_BROAD_RM_EXACT_TARGETS: frozenset[str] = frozenset(
    {
        "/",
        "/*",
        "~",
        "~/",
        "~/*",
        "$home",
        "${home}",
        "$home/",
        "${home}/",
        "$home/*",
        "${home}/*",
        "$env:userprofile",
        "$env:userprofile\\",
        "$env:userprofile/",
        "$env:userprofile\\*",
        "$env:userprofile/*",
        "%userprofile%",
        "%userprofile%\\",
        "%userprofile%\\*",
        "*",
        ".",
        "./",
        "./*",
        "..",
        "../",
        "../*",
        "..\\",
        "..\\*",
    }
)
_DRIVE_ROOT_RE = re.compile(r"^[a-zA-Z]:[/\\]\*?$")
_RM_CMD_NAMES: frozenset[str] = frozenset({"rm", "remove-item", "ri", "del", "rd", "rmdir"})
_CMD_PREFIX_WRAPPERS: frozenset[str] = frozenset({"sudo", "env", "command", "builtin", "nohup"})
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {
            "-u",
            "-g",
            "-h",
            "-C",
            "-p",
            "-r",
            "-t",
            "-U",
            "-T",
            "-D",
            "-R",
            "--user",
            "--group",
            "--host",
            "--prompt",
            "--role",
            "--type",
            "--other-user",
            "--chroot",
            "--chdir",
            "--close-from",
            "--command-timeout",
        }
    ),
    "env": frozenset(
        {
            "-u",
            "-C",
            "--unset",
            "--chdir",
        }
    ),
}
_SENSITIVE_HOME_DIRS: tuple[str, ...] = (".ssh", ".aws", ".gnupg")
# Git global options that consume the following token as their value when written
# without ``=`` (from ``git -h`` / ``git(1)``).
_GIT_GLOBAL_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--config-env",
        "--attr-source",
    }
)
# Git global options that print help/version/path metadata and exit without
# running any following subcommand.
_GIT_GLOBAL_INFO_FLAGS: frozenset[str] = frozenset(
    {
        "-h",
        "--help",
        "-v",
        "--version",
        "--exec-path",
        "--html-path",
        "--man-path",
        "--info-path",
    }
)
_GIT_PUSH_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-o",
        "--push-option",
        "--receive-pack",
        "--exec",
        "--repo",
        "--recurse-submodules",
    }
)


def _strip_outer_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        return token[1:-1]
    return token


def _split_segment_tokens(segment: str, *, posix: bool, strip_quotes: bool = True) -> list[str]:
    try:
        raw_tokens = shlex.split(segment, posix=posix)
    except ValueError:
        raw_tokens = segment.split()
    if posix or not strip_quotes:
        return [tok for tok in raw_tokens if tok]
    return [_strip_outer_quotes(tok) for tok in raw_tokens if _strip_outer_quotes(tok)]


def _split_unquoted_commas(token: str) -> list[str]:
    """Split a PowerShell argument on unquoted commas and strip outer quotes per element."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in token:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == ",":
            piece = _strip_outer_quotes("".join(buf).strip())
            if piece:
                parts.append(piece)
            buf = []
        else:
            buf.append(ch)
    piece = _strip_outer_quotes("".join(buf).strip())
    if piece:
        parts.append(piece)
    return parts


def _is_broad_delete_target(raw_target: str, resolved_home: str | None) -> bool:
    cleaned = _strip_outer_quotes(raw_target.strip())
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if lowered in _BROAD_RM_EXACT_TARGETS or _DRIVE_ROOT_RE.match(cleaned):
        return True
    if resolved_home is not None:
        normalized = os.path.normcase(os.path.normpath(cleaned.rstrip("*")))
        if cleaned.endswith(("/*", "\\*")):
            base = os.path.normcase(os.path.normpath(cleaned[:-2]))
            if base == resolved_home:
                return True
        if normalized == resolved_home:
            return True
    return False


def _unwrap_command_tokens(tokens: list[str], *, posix: bool = True) -> tuple[str, list[str]] | None:
    """Strip common shell prefix wrappers and env assignments, returning ``(cmd, args)``."""
    if not tokens:
        return None
    tokens = list(tokens)
    split_budget = 4
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx] if posix else _strip_outer_quotes(tokens[idx])
        low = tok.lower()
        if low in _CMD_PREFIX_WRAPPERS:
            wrapper = low
            idx += 1
            value_flags = _WRAPPER_VALUE_FLAGS.get(wrapper, frozenset())
            # Consume wrapper flags (and option-arguments like ``sudo -u root``)
            # before inspecting the wrapped executable name.
            while idx < len(tokens):
                next_tok = tokens[idx] if posix else _strip_outer_quotes(tokens[idx])
                if next_tok == "--":
                    idx += 1
                    break
                if (
                    wrapper == "command"
                    and next_tok.startswith("-")
                    and not next_tok.startswith("--")
                    and ("v" in next_tok[1:] or "V" in next_tok[1:])
                ):
                    # ``command -v`` / ``command -V`` only queries command resolution.
                    return None
                if wrapper == "env" and split_budget > 0:
                    split_arg: str | None = None
                    consume = 0
                    if next_tok in ("-S", "--split-string"):
                        if idx + 1 < len(tokens):
                            split_arg = tokens[idx + 1] if posix else _strip_outer_quotes(tokens[idx + 1])
                            consume = 2
                    elif next_tok.startswith("--split-string="):
                        split_arg = next_tok.split("=", 1)[1]
                        consume = 1
                    elif next_tok.startswith("-") and not next_tok.startswith("--"):
                        # Scan short flags left-to-right; stop if a value-taking flag (-u / -C)
                        # consumes the rest of the token as its value (e.g. ``env -uSHELL``).
                        for pos in range(1, len(next_tok)):
                            ch = next_tok[pos]
                            if ch in ("u", "C"):
                                break
                            if ch == "S":
                                tail = next_tok[pos + 1 :]
                                if tail:
                                    split_arg = tail
                                    consume = 1
                                elif idx + 1 < len(tokens):
                                    split_arg = tokens[idx + 1] if posix else _strip_outer_quotes(tokens[idx + 1])
                                    consume = 2
                                break
                    if split_arg is not None:
                        split_budget -= 1
                        expanded = _split_segment_tokens(split_arg, posix=posix, strip_quotes=posix)
                        tokens = [*tokens[:idx], *expanded, *tokens[idx + consume :]]
                        continue
                if next_tok in value_flags:
                    idx += 2
                    continue
                if next_tok.startswith("-"):
                    idx += 1
                    continue
                break
            continue
        if "=" in tok and not tok.startswith("-"):
            idx += 1
            continue
        break
    if idx >= len(tokens):
        return None
    head = tokens[idx] if posix else _strip_outer_quotes(tokens[idx])
    cmd = re.split(r"[/\\]", head)[-1].lower()
    if cmd.endswith(".exe"):
        cmd = cmd[:-4]
    return cmd, tokens[idx + 1 :]


def _segment_is_destructive_rm(cmd: str, args: list[str], resolved_home: str | None, *, posix: bool = True) -> bool:
    if cmd not in _RM_CMD_NAMES:
        return False
    recursive = False
    force = False
    targets: list[str] = []
    end_of_flags = False
    for raw_arg in args:
        arg = raw_arg if posix else _strip_outer_quotes(raw_arg)
        if not end_of_flags and arg == "--":
            end_of_flags = True
            continue
        if not end_of_flags and arg.startswith("-"):
            low = arg.lower()
            if low in ("--recursive", "-recurse", "-r"):
                recursive = True
            elif low in ("--force", "-force", "-f"):
                force = True
            elif low.startswith(("-path:", "-path=", "-literalpath:", "-literalpath=")):
                src = raw_arg if not posix else arg
                _, _, rhs = src.partition(":" if ":" in src.split("=", 1)[0] else "=")
                if rhs:
                    if not posix:
                        targets.extend(_split_unquoted_commas(rhs))
                    else:
                        targets.append(_strip_outer_quotes(rhs))
            elif low.startswith("-") and not low.startswith("--") and not low.startswith("-path") and not low.startswith("-literalpath"):
                flags = low[1:]
                if "r" in flags:
                    recursive = True
                if "f" in flags:
                    force = True
            continue
        if not end_of_flags and cmd in ("del", "rd", "rmdir") and arg.startswith("/") and len(arg) == 2:
            flag = arg[1].lower()
            if flag == "s":
                recursive = True
                continue
            if flag in ("q", "f"):
                force = True
                continue
        if not posix:
            targets.extend(_split_unquoted_commas(raw_arg))
        else:
            targets.append(arg)
    return recursive and force and any(_is_broad_delete_target(target, resolved_home) for target in targets)


def _segment_destructive_git_reason(cmd: str, args: list[str]) -> str | None:
    """Inspect a git command after skipping global options (``-C``, ``-c``, ``--git-dir``, etc.)."""
    if cmd != "git":
        return None
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--" or tok in _GIT_GLOBAL_INFO_FLAGS:
            return None
        if tok in _GIT_GLOBAL_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        break
    if idx >= len(args):
        return None
    subcmd = args[idx].lower()
    sub_args = args[idx + 1 :]
    if subcmd == "reset":
        skip_next = False
        for arg in sub_args:
            if skip_next:
                skip_next = False
                continue
            if arg == "--":
                break
            low = arg.lower()
            if low == "--pathspec-from-file":
                skip_next = True
                continue
            if low == "--hard":
                return "git reset --hard discards uncommitted work"
        return None
    if subcmd == "push":
        has_force = False
        has_repo_flag = False
        skip_next = False
        end_of_flags = False
        positionals: list[str] = []
        for arg in sub_args:
            if skip_next:
                skip_next = False
                continue
            if not end_of_flags and arg == "--":
                end_of_flags = True
                continue
            if not end_of_flags and arg.startswith("-"):
                low = arg.lower()
                if low == "--repo" or low.startswith("--repo="):
                    has_repo_flag = True
                elif low == "--no-repo":
                    has_repo_flag = False
                if low in _GIT_PUSH_VALUE_FLAGS:
                    skip_next = True
                    continue
                if low == "--no-force":
                    has_force = False
                    continue
                if low == "--force":
                    has_force = True
                    continue
                if not low.startswith("--"):
                    # Scan short flags left-to-right; stop if ``-o`` consumes the
                    # remainder of the token as a push option value.
                    for ch in low[1:]:
                        if ch == "o":
                            break
                        if ch == "f":
                            has_force = True
                            break
                continue
            positionals.append(arg)
        refspecs = positionals if has_repo_flag else positionals[1:]
        has_force_refspec = any(spec.startswith("+") and len(spec) > 1 for spec in refspecs)
        # Explicit ``--force`` / ``-f`` or ``+<refspec>`` overrides lease safety in Git,
        # so require approval whenever set (while plain ``--force-with-lease`` leaves both False).
        if has_force or has_force_refspec:
            return "git force push without --force-with-lease"
    return None


def _destructive_segment_reason(command: str, *, shell: str | None = None) -> str | None:
    try:
        resolved_home = os.path.normcase(os.path.realpath(Path.home()))
    except (RuntimeError, OSError):
        resolved_home = None
    # Match tokenization to the shell dialect: POSIX shlex joins Bash quotes like
    # /bin/"rm", while posix=False preserves Windows backslashes like C:\*.
    # When shell is unspecified, inspect both dialects so neither bypasses checks.
    if shell == "bash":
        posix_modes: tuple[bool, ...] = (True,)
    elif shell == "pwsh":
        posix_modes = (False,)
    else:
        posix_modes = (True, False)
    for posix_mode in posix_modes:
        # Join POSIX backslash-newline continuations before splitting segments,
        # while leaving PowerShell backslashes intact under posix_mode=False.
        effective_cmd = re.sub(r"\\\r?\n", "", command) if posix_mode else command
        for segment in _SHELL_SEGMENT_SPLIT_RE.split(effective_cmd):
            stripped = segment.strip()
            if not stripped:
                continue
            unwrapped = _unwrap_command_tokens(
                _split_segment_tokens(stripped, posix=posix_mode, strip_quotes=posix_mode), posix=posix_mode
            )
            if unwrapped is None:
                continue
            cmd, args = unwrapped
            if _segment_is_destructive_rm(cmd, args, resolved_home, posix=posix_mode):
                return "recursive force deletion targeting root, drive, home, or wildcard"
            git_args = args if posix_mode else [_strip_outer_quotes(arg) for arg in args]
            git_reason = _segment_destructive_git_reason(cmd, git_args)
            if git_reason is not None:
                return git_reason
    return None


# Shells a command may hand a script to (``bash -lc '...'``, ``pwsh -Command ...``): the script is looked at too.
_POSIX_SHELLS: frozenset[str] = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish"})
_POWERSHELLS: frozenset[str] = frozenset({"pwsh", "powershell"})
_CMD_SHELLS: frozenset[str] = frozenset({"cmd"})
# Long options of a POSIX shell that take the word after them as their value.
_POSIX_LONG_OPTIONS_WITH_VALUE: frozenset[str] = frozenset({"--rcfile", "--init-file"})
_PWSH_SCRIPT_FLAGS: frozenset[str] = frozenset({"-command", "-c"})
_PWSH_ENCODED_FLAGS: frozenset[str] = frozenset({"-encodedcommand", "-ec", "-e"})
# What a word made only of these is: an operator between commands (``&&``, ``;``, ``|``...).
_OPERATOR_CHARS: frozenset[str] = frozenset("();<>|&\n")
_ALL_SHELLS: frozenset[str] = _POSIX_SHELLS | _POWERSHELLS | _CMD_SHELLS
# How many shells inside one another a script is looked for in. Each script is shorter than the
# line it is in, and each is gone through once (``_wrapped_scripts``): the depth only bounds the work.
_WRAPPED_DEPTH = 8


def _program_name(token: str) -> str:
    """A program as a command line names it, without its directory or ``.exe``, lower-cased."""
    name = re.split(r"[\\/]", _strip_outer_quotes(token.strip()))[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _decoded_pwsh(encoded: str) -> str | None:
    import base64
    import binascii

    try:
        return base64.b64decode(_strip_outer_quotes(encoded), validate=True).decode("utf-16-le")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


def _command_words(command: str, *, posix: bool) -> list[str]:
    """Split a command line into words, ``&&``, ``;``, ``|`` and the like apart even where no space sets them off.

    A line break outside quotes is a word of its own, as ``;`` is (it ends a
    command as well); a POSIX ``\\`` at the end of a line goes on to the next.
    """
    if posix:
        command = re.sub(r"\\\r?\n", "", command)
    lexer = shlex.shlex(command, posix=posix, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    # ``#`` starts no comment here (it would drop the rest of the line: ``fix#12 && bash -c ...``).
    lexer.commenters = ""
    return list(lexer)


def _wrapped_scripts(command: str) -> list[tuple[str, str]]:
    """Return the scripts a command hands a shell it starts, each with that shell's dialect, each once.

    ``sh``/``bash``/``zsh``... given ``c`` among their options (``-c``,
    ``-lc``, after ``--login`` or ``-o pipefail`` as well) run the first
    word after the options; ``cmd`` given ``/c`` or ``/k`` runs the rest of
    the line; ``pwsh``/``powershell`` given
    ``-Command``/``-c`` run the rest of the line, given
    ``-EncodedCommand`` the next word decoded. The shell may be named by its
    path, and come anywhere in the line (after ``cd x&&``, ``sudo``...).
    The line is read both ways it splits, quoted as POSIX and as Windows.

    A script taken is not looked into here again: what shells it starts in
    turn are found when it is looked at itself (``is_destructive_command``),
    so a line of shells within shells is gone through once, not once for
    each of its tails.
    """
    found: list[tuple[str, str]] = []
    for posix in (True, False):
        try:
            tokens = _command_words(command, posix=posix)
        except ValueError:
            continue
        index = 0
        while index < len(tokens):
            name = _program_name(tokens[index])
            index += 1
            if name in _POSIX_SHELLS:
                # Its options come first (``--login``, ``-o pipefail``, ``+o history``, ``-lc``, ``--``);
                # given ``c`` among them, the first word after them is the script it runs. The line is
                # gone on with from where they end.
                at, runs_script = index, False
                while at < len(tokens):
                    flag = _strip_outer_quotes(tokens[at])
                    if flag == "--":
                        at += 1
                        break
                    if flag.startswith("--"):
                        at += 2 if flag in _POSIX_LONG_OPTIONS_WITH_VALUE else 1
                        continue
                    if len(flag) < 2 or flag[0] not in "-+":
                        break
                    runs_script = runs_script or "c" in flag[1:]
                    # ``-o name`` / ``-O name`` (an option of the shell's own, by name): the name is its value.
                    at += 2 if ("o" in flag[1:] or "O" in flag[1:]) else 1
                if runs_script and at < len(tokens) and not set(tokens[at]) <= _OPERATOR_CHARS:
                    found.append((_strip_outer_quotes(tokens[at]), "bash"))
                    # Its script is that word: the line goes on after it.
                    at += 1
                index = at
            elif name in _CMD_SHELLS:
                # ``cmd /d /s /c ...``: what comes after ``/c`` (or ``/k``) is what it runs, to the end of the line.
                at = index
                while at < len(tokens):
                    word = _strip_outer_quotes(tokens[at])
                    if set(word) <= _OPERATOR_CHARS or not word.startswith("/"):
                        break
                    if word.lower() in ("/c", "/k") and at + 1 < len(tokens):
                        found.append((_strip_outer_quotes(" ".join(tokens[at + 1 :])), "cmd"))
                        at = len(tokens)
                        break
                    at += 1
                index = at
            elif name in _POWERSHELLS:
                # Its options (``-ExecutionPolicy Bypass -Command ...``), up to the next command after
                # ``&&``, ``;``, ``|``... The line is gone on with from there. (A word that names a
                # shell is no command of its own here: an option's value, ``-WorkingDirectory ./bash``,
                # or the script file it runs.)
                at = index
                while at < len(tokens):
                    word = tokens[at]
                    if set(word) <= _OPERATOR_CHARS:
                        break
                    flag = _strip_outer_quotes(word).lower()
                    if flag in _PWSH_SCRIPT_FLAGS and at + 1 < len(tokens):
                        found.append((_strip_outer_quotes(" ".join(tokens[at + 1 :])), "pwsh"))
                        # Its script is the rest of the line.
                        at = len(tokens)
                        break
                    if flag in _PWSH_ENCODED_FLAGS and at + 1 < len(tokens):
                        decoded = _decoded_pwsh(tokens[at + 1])
                        if decoded:
                            found.append((decoded, "pwsh"))
                        at += 2
                        break
                    at += 1
                index = at
    return list(dict.fromkeys(found))


def is_destructive_command(command: str, *, shell: str | None = None, _depth: int = 0) -> str | None:
    """Return a concise risk reason for irreversible destructive or pipe-to-shell commands, else None.

    A script the command hands a shell it starts is looked at as well
    (``_wrapped_scripts``): ``zsh -lc 'rm -rf ~'`` is ``rm -rf ~``.
    """
    text = command.strip()
    if not text:
        return None
    segment_reason = _destructive_segment_reason(text, shell=shell)
    if segment_reason is not None:
        return segment_reason
    for pattern, reason in _DESTRUCTIVE_COMMAND_PATTERNS:
        if pattern.search(text):
            return reason
    if _depth < _WRAPPED_DEPTH:
        for script, dialect in _wrapped_scripts(text):
            reason = is_destructive_command(script, shell=dialect, _depth=_depth + 1)
            if reason is not None:
                return reason
    if _depth == 0:
        return _shell_pieces_reason(text)
    return None


# What a script handed a shell may be set off by, however it is written: quotes, backticks, brackets,
# braces, a line break, ``;``, ``|``, ``&``, or an option it comes after (``-c``, ``-Command``,
# ``-EncodedCommand`` and what they are shortened to, ``/c``, ``/k``).
_SHELL_PIECES_SPLIT_RE = re.compile(r"(?i)['\"`(){}\n;|&]|(?<!\S)(?:-c[a-z]*|-e[a-z]*|/c|/k)(?=\s|$)")
# The same but for quotes: where the quotes are taken out instead, a command keeps a quoted target.
_UNQUOTED_PIECES_SPLIT_RE = re.compile(r"(?i)[`(){}\n;|&]|(?<!\S)(?:-c[a-z]*|-e[a-z]*|/c|/k)(?=\s|$)")
_QUOTES_RE = re.compile(r"['\"]")
# What a backslash keeps from being itself in a POSIX shell's double quotes (``\$``, ``\```, ``\"``, ``\\``).
_POSIX_ESCAPED_RE = re.compile(r'\\([$`"\\])')
# A word that may be base64 after an option ``-e...`` (``-EncodedCommand``, ``-enc``, ``-ec``...).
_PWSH_ENCODED_RE = re.compile(r"(?i)(?<!\S)-e[a-z]*\s+['\"]?([A-Za-z0-9+/=]{4,})")


def _shell_pieces_reason(command: str) -> str | None:
    """What the checks above may miss in a line that names a shell: each piece of it looked at as a command.

    Shells are handed scripts in more ways than ``_wrapped_scripts`` tells
    apart (unpaired quotes, ``$(...)``, ``& {...}``, options shortened, a
    script after another one, shells within shells past the depth looked
    into). Where a shell is named anywhere in the line, the line is cut
    wherever a script may begin or end, and each piece is looked at as a
    command of its own: once cut at its quotes as well, and once with its
    quotes taken out and cut where a shell is named instead (so that a
    command keeps a quoted target: ``Remove-Item -Force "$HOME"``), and so
    once more where what a POSIX shell's double quotes escape is let be
    itself (``bash -c "rm -rf \\"\\$HOME\\""``): as well as the line as it
    is, whose backslashes may be Windows paths (``C:\\``). Base64
    after ``-e...`` is decoded, looked at whole as a PowerShell script
    (``iwr ... | iex``), and cut the same ways. A harmless line asked about
    once in a while is the price.
    """
    pieces = _SHELL_PIECES_SPLIT_RE.split(command)
    if not any(_program_name(word) in _ALL_SHELLS for piece in pieces for word in piece.split()):
        return None
    texts = [command]
    for encoded in _PWSH_ENCODED_RE.findall(command):
        decoded = _decoded_pwsh(encoded)
        if decoded:
            # Not looked into again: what it hands a shell in turn is in its pieces below.
            reason = is_destructive_command(decoded, shell="pwsh", _depth=_WRAPPED_DEPTH)
            if reason is not None:
                return reason
            texts.append(decoded)
    unescaped = [_POSIX_ESCAPED_RE.sub(r"\1", text) for text in texts]
    texts.extend(text for text, before in zip(unescaped, texts) if text != before)
    cut: list[str] = []
    for text in texts:
        cut.extend(_SHELL_PIECES_SPLIT_RE.split(text))
        for piece in _UNQUOTED_PIECES_SPLIT_RE.split(_QUOTES_RE.sub("", text)):
            words: list[str] = []
            for word in piece.split():
                if _program_name(word) in _ALL_SHELLS:
                    cut.append(" ".join(words))
                    words = []
                else:
                    words.append(word)
            cut.append(" ".join(words))
    # (Each piece a command of its own: ``;`` sets them apart. A line break would not: it would join a
    # piece that ends in a backslash to the next.)
    return _destructive_segment_reason(";".join(cut))


def _has_git_hooks_segment(path: Path) -> bool:
    parts_lower = tuple(part.lower() for part in path.parts)
    for idx in range(len(parts_lower) - 1):
        if parts_lower[idx] == ".git" and parts_lower[idx + 1] == "hooks":
            return True
    return False


def is_sensitive_write_path(path: Path) -> str | None:
    """Return a risk reason if writing ``path`` targets git hooks or user credential stores, else None."""
    logical = Path(os.path.normpath(os.path.abspath(path)))
    resolved = Path(os.path.realpath(path))
    if _has_git_hooks_segment(logical) or _has_git_hooks_segment(resolved):
        return "writing inside .git/hooks can execute arbitrary commands on git operations"
    try:
        home = Path(os.path.realpath(Path.home()))
    except (RuntimeError, OSError):
        home = None
    if home is not None:
        for dirname in _SENSITIVE_HOME_DIRS:
            sensitive_root = home / dirname
            if is_inside(resolved, sensitive_root) or is_inside(logical, sensitive_root):
                return f"writing inside {dirname} credential directory"
    return None


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    """One tool call, classified."""

    tool: str
    category: Category
    workdir: str
    path: str | None = None
    command: str | None = None
    # Directory a command runs in: the session's working directory unless
    # the call names another one. None for tools that run no command.
    cwd: str | None = None
    high_risk_reason: str | None = None
    # What the session itself put away because it was too long (``classify``,
    # ``readable``): it is read back wherever that is kept.
    own_output: bool = False

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "tool": self.tool,
            "category": self.category,
            "path": self.path,
            "command": self.command,
            "cwd": self.cwd,
            "workdir": self.workdir,
        }
        if self.high_risk_reason is not None:
            payload["high_risk_reason"] = self.high_risk_reason
        if self.own_output:
            payload["own_output"] = True
        return payload


def real_path(path: Path | str) -> str:
    """Resolve symbolic links, also for a path that does not exist yet; in the form ``lies_within`` compares."""
    return os.path.normcase(os.path.realpath(path))


def lies_within(target: str, root: str) -> bool:
    """Return whether one resolved path (``real_path``) is another or lies in it."""
    if target == root:
        return True
    try:
        return os.path.commonpath([root, target]) == root
    except ValueError:
        # Different drives on Windows.
        return False


def is_inside(path: Path, workdir: Path) -> bool:
    """Return whether ``path`` lies in ``workdir`` once links are resolved."""
    return lies_within(real_path(path), real_path(workdir))


def classify(
    tool: str,
    arguments: Mapping[str, Any],
    workdir: Path,
    *,
    readable: tuple[Path, ...] = (),
) -> PermissionRequest:
    """Classify one tool call into a permission category.

    ``readable`` are directories outside the working directory that are
    read as if they were inside it: the session's own ``outputs``, where a
    result too long for the context is kept and the model is told to read
    it. Writing there still counts as writing outside.
    """
    base = str(workdir)
    if tool in _COMMAND_TOOLS:
        # The approver must see where the command really runs.
        override = arguments.get("workdir")
        cwd = (
            resolve_path(workdir, override)
            if isinstance(override, str) and override.strip()
            else workdir
        )
        command = str(arguments.get("command", ""))
        return PermissionRequest(
            tool,
            "run_command",
            base,
            command=command,
            cwd=str(cwd),
            high_risk_reason=is_destructive_command(command, shell=tool),
        )
    writes = tool in _WRITE_TOOLS
    if writes or tool in _READ_TOOLS:
        key = _WRITE_TOOLS[tool] if writes else _READ_TOOLS[tool]
        raw = arguments.get(key)
        # Honor the same path -> file_path alias normalization before permission
        # classification so an alias can never bypass outside_read/outside_write.
        if raw is None and key == "file_path":
            raw = arguments.get("path")
        path = resolve_path(workdir, raw) if isinstance(raw, str) and raw.strip() else workdir
        sensitive_reason = is_sensitive_write_path(path) if writes else None
        own_output = not writes and any(is_inside(path, root) for root in readable)
        if own_output or is_inside(path, workdir):
            category: Category = "workdir_files"
        else:
            category = "outside_write" if writes else "outside_read"
        # Keep the path's real category so workdir_files="deny" is never bypassed,
        # while high_risk_reason still enforces per-call approval under "allow".
        return PermissionRequest(tool, category, base, path=str(path), high_risk_reason=sensitive_reason, own_output=own_output)
    return PermissionRequest(tool, "other", base)


def default_permission_decision(request: PermissionRequest) -> Decision:
    """Return the built-in decision for a request; see the module docstring."""
    if request.high_risk_reason is not None:
        return "ask"
    if request.category in ("outside_read", "outside_write", "run_command"):
        return "ask"
    return "allow"


BeforeToolCall = Callable[[ToolCall], Awaitable[tuple[bool, "str | None"]]]

# What is locked while plan mode is active, besides what writes files and runs commands:
# what calls a capability, hands work out, writes to another session or to a task agent,
# sets a wake, changes who works on a project, or makes, changes, starts or calls a plugin
# a project writes (the group ``plugins``). By the tool's own name, whether it is offered
# by that name or reached through ``more_tools``. Local planning tools
# (``todo_write`` and the ``tasks`` group: ``task_list``, ``task_get``, ``task_create``,
# ``task_update``) remain available during plan mode, matching ``todo_write``.
_LOCKED_IN_PLAN_MODE: frozenset[str] = frozenset(
    {
        "capability_call", "hand_over", "start_team", "send_message", "message_session", "schedule_wake",
        "hand", "open", "merge", "retire", "duty", "leader", "project",
        "plugin_create", "plugin_adopt", "plugin_check", "plugin_run", "plugin_try", "plugin_dev_mode",
    }
)


def make_permission_hook(
    *,
    workdir: Path,
    host: HostBridge,
    session_id: str,
    is_cancelled: Callable[[], bool],
    readable: tuple[Path, ...] = (),
    withheld: frozenset[str] = frozenset(),
    managed: frozenset[str] = frozenset(),
    plan_state: Any = None,
    gateway_tools: frozenset[str] = frozenset(),
) -> BeforeToolCall:
    """Build the loop's before-tool hook. It returns ``(blocked, reason)``.

    A call of a tool in ``withheld`` is let through without asking
    anybody: the session was opened without that tool, and what answers
    the call stands in for it and carries nothing out (it says the tool
    is not available). Asked about, it would be refused, or put to the
    user, for something that is not going to be done. Tools in ``managed``
    have their own execution-time permission check, except that the
    code-level interactive Plan mode write lock still runs here first.
    """

    async def consult(payload: dict[str, Any], callback: str = "decide_permission") -> dict[str, Any] | None:
        task = asyncio.ensure_future(host.call(session_id, callback, payload))
        try:
            while True:
                done, _pending = await asyncio.wait({task}, timeout=_CANCEL_POLL_SECONDS)
                if done:
                    return task.result()
                if is_cancelled():
                    return None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def before_tool_call(call: ToolCall) -> tuple[bool, str | None]:
        if call.name in withheld:
            return False, None
        # Code-level read-only lock while interactive Plan mode is active (MULTI-08).
        # Runs BEFORE ``managed`` bypass so managed write/shell tools are still locked.
        if plan_state is not None and getattr(plan_state, "active", False):
            if call.name in _WRITE_TOOLS:
                key = _WRITE_TOOLS[call.name]
                raw = call.arguments.get(key)
                if raw is None and key == "file_path":
                    raw = call.arguments.get("path")
                target = resolve_path(workdir, raw) if isinstance(raw, str) and raw.strip() else None
                if target is not None and plan_state.is_plan_file(target):
                    # Writing the session's own plan.md is explicitly allowed without outside_write prompt.
                    return False, None
                return (
                    True,
                    f"plan mode is active: only read-only exploration and editing {plan_state.plan_path} "
                    "are allowed until exit_plan_mode is approved",
                )
            # A tool reached through ``more_tools`` is locked as the tool it is: what writes to
            # another session or a task agent, sets a wake, or changes who works on a project.
            reached = call.name
            if call.name == "more_tools" and isinstance(call.arguments, dict):
                reached = str(call.arguments.get("tool") or "").strip() or call.name
            if call.name in _COMMAND_TOOLS or reached in _LOCKED_IN_PLAN_MODE:
                return (
                    True,
                    f"plan mode is active: {reached} is locked until exit_plan_mode is approved "
                    f"(write your plan to {plan_state.plan_path})",
                )
            if call.name == "subagent":
                is_fork = call.arguments.get("fork") is True
                preset = str(call.arguments.get("preset") or "").strip().lower()
                if not is_fork and preset not in ("scout", "planner"):
                    return (
                        True,
                        "plan mode is active: subagent is restricted to read-only presets "
                        "(scout, planner) or fork=true until exit_plan_mode is approved",
                    )
            if call.name in gateway_tools and call.name != "capability_search":
                return (
                    True,
                    f"plan mode is active: {call.name} is locked until exit_plan_mode is approved",
                )
        if call.name in managed:
            return False, None
        # Allow reading/writing the session's own plan.md even when plan mode just ended
        # so the model can re-read its approved plan without outside_read friction.
        if plan_state is not None and call.name in _READ_TOOLS:
            key = _READ_TOOLS[call.name]
            raw = call.arguments.get(key)
            if raw is None and key == "file_path":
                raw = call.arguments.get("path")
            if isinstance(raw, str) and raw.strip() and plan_state.is_plan_file(resolve_path(workdir, raw)):
                return False, None
        control = call.name
        if call.name == "more_tools" and isinstance(call.arguments, dict):
            # A tool reached through ``more_tools`` is admitted as the tool it is: the goal
            # tools are, whichever way they are called.
            control = str(call.arguments.get("tool") or "").strip()
        if control in TASK_CONTROL_TOOLS and "task_control_begin" in host.capabilities:
            try:
                reply = await consult({"tool": control, "call_id": call.id}, "task_control_begin")
            except Exception:
                return True, "task control could not be registered"
            if reply is None:
                return True, "Operation aborted"
            return (False, None) if reply.get("allow") is True else (True, reply.get("reason") or "task control was not admitted")
        request = classify(call.name, call.arguments, workdir, readable=readable)
        if request.category == "other":
            return False, None
        default = default_permission_decision(request)
        if "decide_permission" not in host.capabilities:
            return (False, None) if default == "allow" else (True, NO_APPROVER_REASON)
        try:
            reply = await consult({**request.to_json(), "default": default})
        except Exception as exc:  # noqa: BLE001 - a failing approver must fail closed
            return True, f"permission denied: the permission check failed ({exc})"
        if reply is None:
            return True, "Operation aborted"
        if reply.get("allow") is True:
            return False, None
        reason = reply.get("reason")
        detail = reason if isinstance(reason, str) and reason.strip() else "not allowed by the user"
        return True, f"permission denied: {detail}"

    return before_tool_call
