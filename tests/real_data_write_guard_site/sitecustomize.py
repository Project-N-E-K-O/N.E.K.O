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
"""Arm the real-data write guard in every Python process a test run starts.

The pytest process puts this directory first on ``PYTHONPATH``
(``neko_real_data_write_hook.install_in_pytest``), and Python imports
``sitecustomize`` at startup. A child runs no conftest, so this is the only
way the guard reaches it. Nothing else lives in this directory, so having it
on the path changes no other import.

Python imports one ``sitecustomize``, the first on the path, and this one
being first would hide any other: one a test wrote for its child, or one the
interpreter ships. So after arming the guard this file runs the next
``sitecustomize.py`` found in a directory on the path, the way Python would
have: as the module of that name, which from then on is what
``sys.modules["sitecustomize"]`` and ``import sitecustomize`` give. (Only a
plain file in a directory; one inside a zip or present as bytecode alone is
not found.)

A child started with a ``PYTHONPATH`` that drops this directory, with ``-I`` /
``-E`` / ``-S``, or with another ``sitecustomize`` ahead of this one never
gets here; it is not guarded and nothing fails because of it.
"""

import os
import sys

try:
    import neko_real_data_write_hook as _neko_real_data_write_hook

    _neko_real_data_write_hook.install_in_child()
except Exception:  # noqa: BLE001 - the interpreter being started must start whatever happens here
    pass


def _the_next_sitecustomize():
    here = os.path.dirname(os.path.abspath(__file__))
    for entry in sys.path:
        if not isinstance(entry, str) or not entry:
            continue
        candidate = os.path.join(entry, "sitecustomize.py")
        try:
            if os.path.samefile(entry, here) or not os.path.isfile(candidate):
                continue
        except OSError:
            continue
        return candidate
    return None


def _run_the_next_sitecustomize():
    path = _the_next_sitecustomize()
    if path is None:
        return
    with open(path, "rb") as handle:
        source = handle.read()
    module = type(sys)(__name__)
    module.__file__ = path
    # Registered before it runs, as an import would: its own code may look
    # itself up. The import of this file then returns that module. An error in
    # it is the error Python would have reported for it: let it out.
    sys.modules[__name__] = module
    exec(compile(source, path, "exec"), module.__dict__)


_run_the_next_sitecustomize()
