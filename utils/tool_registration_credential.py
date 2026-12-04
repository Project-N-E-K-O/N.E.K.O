# -*- coding: utf-8 -*-
"""Credential the plugin server uses to manage main_server's model tools.

``main_server`` accepts ``/api/tools/register``, ``/unregister``, ``/clear``
and ``/release-host`` only with this credential in the
``X-Neko-Tool-Registration-Token`` header. The plugin server (hosted by
agent_server) holds it; plugin processes are not given it.

How each launch mode shares one value between main_server and agent_server:

* Merged mode: both run in one process and read this module's value, which
  is generated at import.
* Launcher with separate processes: the launcher passes its value to each
  server process as a ``multiprocessing`` argument
  (``child_handoff`` / ``install_from_handoff``), never through the
  environment.
* Separate ``python -m`` launches (Docker, manual): ``NEKO_TOOL_REGISTRATION_TOKEN_FILE``
  names a file that holds the value; each process gets its own file. It is
  read and deleted on import. The value itself is never accepted from the
  environment: a process's initial environment stays readable to its
  children and to other processes of the same user.

The file variable is removed from ``os.environ`` on import, so processes
started afterwards (plugin processes in particular) do not inherit it. A
forked child starts with an empty value (``os.register_at_fork``); a spawned
child imports this module afresh and holds an unrelated random value. The
launcher installs the value again in the server processes it starts.
"""

from __future__ import annotations

import os
import secrets
import threading

HEADER = "X-Neko-Tool-Registration-Token"
ENV_TOKEN_FILE = "NEKO_TOOL_REGISTRATION_TOKEN_FILE"

_lock = threading.Lock()
_token = ""


def _read_token_file(path: str) -> str:
    # A configured file that cannot be read propagates the error: a random
    # value here would not match the other server's credential.
    with open(path, "r", encoding="utf-8") as handle:
        value = handle.read().strip()
    try:
        os.unlink(path)
    except FileNotFoundError:
        # Already gone: nothing is left on disk.
        pass
    # Any other failure propagates: a credential whose file stays readable on
    # disk must not be installed.
    return value


def _load_initial_token() -> str:
    path = os.environ.pop(ENV_TOKEN_FILE, "").strip()
    if not path:
        return secrets.token_urlsafe(32)
    value = _read_token_file(path)
    if not value:
        raise RuntimeError(f"{ENV_TOKEN_FILE} names an empty file: {path}")
    return value


_token = _load_initial_token()


def current() -> str:
    """Return the credential this process holds.

    Empty in a forked child; a spawned child holds an unrelated random value.
    """
    return _token


def headers() -> dict[str, str]:
    """Request headers that carry the credential, or none when it is absent."""
    value = _token
    return {HEADER: value} if value else {}


def verify(value: object) -> bool:
    """Whether ``value`` is the credential this process holds."""
    expected = _token
    if not expected or not isinstance(value, str) or not value:
        return False
    try:
        return secrets.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeError:
        return False


def child_handoff() -> list[str]:
    """One-shot container passed to a server process the launcher starts."""
    return [_token]


def install_from_handoff(handoff: list[str] | None) -> None:
    """Adopt the launcher's credential and empty the container it came in."""
    global _token
    if not handoff:
        return
    value = handoff.pop()
    handoff.clear()
    if isinstance(value, str) and value:
        with _lock:
            _token = value


def _clear_after_fork() -> None:
    global _token, _lock
    _lock = threading.Lock()
    _token = ""


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_clear_after_fork)


__all__ = [
    "ENV_TOKEN_FILE",
    "HEADER",
    "child_handoff",
    "current",
    "headers",
    "install_from_handoff",
    "verify",
]
