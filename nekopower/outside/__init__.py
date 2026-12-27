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

"""The sessions a user has in other coding software: listed, read, followed and tidied up from here.

Design document ``08``. Not the sessions a task agent runs in (``nekopower.acp``):
those the user began in Codex, Claude Code and the others by themselves.

* ``types``  - what a session of another program is here, and what each kind can do with its own (``Way``).
* ``ways``   - one module for each kind.
* ``talk``   - how a kind's own program is started and asked.
* ``replay`` - a history sent as ACP updates, read as turns.
* ``follow`` - what is new of a session since it was read last, as rows of the ledger.

Whoever keeps them is the host (``nekopower.host.outside``). Importing this
package starts nothing and imports none of the ways.
"""
