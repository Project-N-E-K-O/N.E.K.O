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

A child started with its own ``PYTHONPATH``, with ``-I`` / ``-E`` / ``-S``, or
with a ``sitecustomize`` of its own ahead of this one never gets here; it is
not guarded and nothing fails because of it.
"""

try:
    import neko_real_data_write_hook as _neko_real_data_write_hook

    _neko_real_data_write_hook.install_in_child()
except Exception:  # noqa: BLE001 - the interpreter being started must start whatever happens here
    pass
