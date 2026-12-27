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

"""Task agents that run in an agent of another maker, driven over ACP (Agent Client Protocol) v1.

One driver serves every agent that speaks ACP; what tells one kind from
another is a record of the catalog (design document ``02``):

* ``connection`` - the JSON-RPC connection to an agent's process.
* ``driver``     - ``AcpRuntime``: the ``AgentRuntime`` interface over an
  ACP agent, with the same events as the built-in runtime. dsh's driver is
  one of these with a few steps of its own.
* ``handshake``  - what an agent says it can do, read as what is used of it.
* ``updates``    - what it says in a session, as runtime events.
* ``permissions`` - what a request of its for permission is about, and how
  the host's answer is put to it.
* ``bridge``     - the little process that hands the host's tools to an
  agent that takes tools over standard input and output only.
* ``catalog``    - the kinds there are, and how to find one that is installed.
* ``provider``   - a catalog record as a runtime the host can register.
* ``limits``     - how much work a commission may take in a kind that does
  not report what it used.

The names below are loaded on first use, so importing this package is cheap
and starts nothing.
"""

from __future__ import annotations

from typing import Any

_EXPORTS = {
    "AcpRuntime": "nekopower.acp.driver",
    "AcpUnavailable": "nekopower.acp.errors",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value
