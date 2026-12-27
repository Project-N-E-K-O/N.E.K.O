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

"""The journal of a session: what happened in it, for a person to read, whatever runtime it ran in.

Not a record of its own: the execution events of the ledger (``events``)
are it, with the rows a runtime's events bring and a few the host writes for
it alone (``ledger.JOURNAL_ONLY_EVENT_TYPES``). Made into entries as they are
read (``entries``), read by session (``reader``), listed with the rows of the
sessions (``listing``) and pushed while a page is open (``stream``). The
whole of a long text is a file of the session (``fulltext``). What kind of
thing a tool call does is told by ``kinds``; lengths are counted as a page
counts them (``text``).

The design is ``docs/design/nekopower-agency/03-session-journal-and-stream.md``;
the fields are those of ``frontend/plugin-manager/src/agency/journal/types.ts``.
Nothing here is given to a model.
"""
