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

"""The host's tools for an agent that takes MCP servers over standard input and output only.

Design document ``02``, section 6.1. An agent that does not declare MCP over
HTTP is handed a server it starts itself: this file, run by Python. It reads
one JSON-RPC message a line from its standard input, posts it to the host's
tool service (``NEKO_ACP_BRIDGE_URL``, with the session's token in
``NEKO_ACP_BRIDGE_TOKEN``), and writes the answer, if there is one, as a
line to its standard output. It knows no tool and keeps nothing.

Messages are handled side by side, each on a thread of its own, sixteen at
most: a call of a tool may take a while, and the agent may ask something else
meanwhile.

It imports nothing of the host, so that it starts fast and alone, and is
run with ``-I``: nothing of the directory it is started in is imported.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

URL_VARIABLE = "NEKO_ACP_BRIDGE_URL"
TOKEN_VARIABLE = "NEKO_ACP_BRIDGE_TOKEN"
# How long one message may take at the host, in seconds; a call of a tool is answered well before.
_POST_SECONDS = 600.0
# How many messages are handled at once; the next line is read only once one of them is through.
_AT_ONCE = 16
_INTERNAL_ERROR = -32603


def bridge_command() -> tuple[str, ...] | None:
    """Return what starts this bridge, or None where it cannot be started (a build without a Python of its own to run it)."""
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return None
    return (sys.executable, "-I", "-u", str(Path(__file__).resolve()))


def _post(url: str, token: str, body: bytes) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    # The host is on this computer: no proxy is asked.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=_POST_SECONDS) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _error(request_id: Any, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": _INTERNAL_ERROR, "message": message}}


class Bridge:
    def __init__(self, url: str, token: str, output: Any) -> None:
        self._url = url
        self._token = token
        self._output = output
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(_AT_ONCE)

    def _write(self, message: Any) -> None:
        line = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
        with self._lock:
            self._output.write(line)
            self._output.flush()

    def handle(self, raw: bytes) -> None:
        """Pass one line on, and write what comes back; gives its slot back when through."""
        try:
            self._handle(raw)
        finally:
            self._slots.release()

    def _handle(self, raw: bytes) -> None:
        try:
            message = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            return
        request_id = message.get("id") if isinstance(message, dict) else None
        expects_answer = isinstance(message, list) or (isinstance(message, dict) and "id" in message)
        try:
            status, body = _post(self._url, self._token, raw)
        except Exception as exc:  # noqa: BLE001 - told to the agent as the answer to its request
            if expects_answer:
                self._write(_error(request_id, f"the host could not be reached: {type(exc).__name__}"))
            return
        if status == 202 or not body.strip():
            return
        if status != 200:
            if expects_answer:
                self._write(_error(request_id, f"the host answered HTTP {status}"))
            return
        try:
            answer = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            if expects_answer:
                self._write(_error(request_id, "the host's answer could not be read"))
            return
        self._write(answer)

    def relay_lines(self, lines: Any) -> None:
        threads: list[threading.Thread] = []
        for raw in lines:
            if not raw.strip():
                continue
            # At most so many at once: a host that is slow holds the agent's next message back.
            self._slots.acquire()
            thread = threading.Thread(target=self.handle, args=(raw,), daemon=True)
            thread.start()
            threads.append(thread)
            threads = [item for item in threads if item.is_alive()]
        # The agent closed its end: what is under way is answered still, briefly.
        for thread in threads:
            thread.join(timeout=5.0)


def main() -> int:
    url, token = os.environ.get(URL_VARIABLE), os.environ.get(TOKEN_VARIABLE)
    if not url or not token:
        sys.stderr.write(f"{URL_VARIABLE} and {TOKEN_VARIABLE} are to be set\n")
        return 2
    Bridge(url, token, sys.stdout.buffer).relay_lines(sys.stdin.buffer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
