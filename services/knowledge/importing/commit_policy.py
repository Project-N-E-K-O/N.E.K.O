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


"""Pure policy for the registry record of a verified knowledge import.

The service supplies the frozen job, checked pack, previous record and time.
This module owns no store, locks, budgets or files; callers must first validate
source consent, capacity and subscription identity under the existing lock.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..models import KnowledgeEntry, KnowledgePack
from ..registry import PackRecord
from ..topics import translation

if TYPE_CHECKING:
    from ..jobs import ImportJob


def _retained_opt_outs(
    pack: KnowledgePack, previous: PackRecord | None, old_entries: tuple[KnowledgeEntry, ...],
) -> tuple[str, ...]:
    """Preserve title choices and carry disabled topics across renamed or new editions."""
    if not previous or not previous.disabled_titles:
        return ()
    disabled = set(previous.disabled_titles)
    # A repair may lack a verified old catalogue. In that case only matching
    # titles can identify a disabled topic in the replacement.
    current = {entry.key: edition for entry in pack.entries if (edition := translation(entry.tags))}
    old = {entry.key: edition for entry in old_entries if (edition := translation(entry.tags))}
    # A formerly untagged card can gain its first translations. A known
    # edition keeps its identity even if a different card takes its title.
    tagged = set(old.values())
    for entry in old_entries or pack.entries:
        if entry.key not in old and (edition := current.get(entry.key)) and edition not in tagged:
            old[entry.key] = edition
    disabled_editions = {edition for key, edition in old.items() if key in disabled}
    disabled_topics = {topic for topic, _ in disabled_editions}
    if old_entries:
        # Older versions could disable individual translations.
        disabled_topics.difference_update(topic for key, (topic, _) in old.items() if key not in disabled)

    retained = set()
    for entry in pack.entries:
        edition = current.get(entry.key)
        if edition and (edition in disabled_editions or edition[0] in disabled_topics):
            retained.add(entry.key)
        elif entry.key in disabled and (not edition or entry.key not in old):
            retained.add(entry.key)
    return tuple(sorted(retained))


def build_import_record(
    pack: KnowledgePack, previous: PackRecord | None, job: ImportJob,
    *, sha: str, chunks: int, now: str, old_entries: tuple[KnowledgeEntry, ...],
) -> PackRecord:
    """Apply disclosure defaults and retain choices still belonging to this pack."""
    # Ordinary local file replacement introduces new disclosure scope:
    # both retrieval and automatic context start off again. Confirmed
    # source-version updates retain their switches.
    new_disclosure = job.kind == "pack_import" and job.initial_enabled is False
    # A different local body replaces the built-in provenance. Same-body
    # repairs and source updates keep their existing record's origin.
    imported_replacement = (
        previous is not None and previous.origin == "builtin"
        and job.kind == "pack_import" and job.origin == "imported"
        and sha != previous.pack_sha256
    )
    return PackRecord(
        pack_id=pack.pack_id,
        pack_sha256=sha,
        source=pack.source,
        declared_material_type=pack.material_type,
        entries=len(pack.entries),
        chunks=chunks,
        material_type_override=previous.material_type_override if previous else None,
        auto_context=False if new_disclosure else previous.auto_context if previous else False,
        local_embedding=previous.local_embedding if previous else True,
        disabled_titles=_retained_opt_outs(pack, previous, old_entries),
        installed_at=previous.installed_at if previous else now,
        updated_at=now,
        subscription=job.subscription,
        enabled=(False if new_disclosure
                 else previous.enabled if previous else (job.initial_enabled if job.initial_enabled is not None else True)),
        origin=("imported" if imported_replacement else previous.origin if previous
                else (job.origin or ("market" if job.subscription else "builtin"))),
        archive_sha256=job.archive_sha256,
        import_job_id=job.job_id,
        notified_release=previous.notified_release if previous and job.subscription else 0,
    )
