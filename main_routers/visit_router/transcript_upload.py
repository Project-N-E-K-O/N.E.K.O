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

"""Transcript upload composition and compatibility exports.

UploadJournal, retry workers, per-visit locks and report state live together in
services.visit.transcript_upload. Only this adapter knows the main process
spool, recovery and account APIs. Re-read replaceable callables on use, in
particular is_live which is wired by runtime *after* this module is imported.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from config.visit_settings import (  # noqa: F401
    VISIT_REPORTS_DIRNAME,
    VISIT_REPORT_NOTE_MAX_CHARS,
    VISIT_REPORT_STALE_S,
    VISIT_SPOOL_DIRNAME,
    VISIT_SPOOL_RETENTION_DAYS,
    VISIT_UPLOAD_CHUNK_BYTES,
    VISIT_UPLOAD_MAX_PARTS,
    VISIT_UPLOAD_PENDING_CAP_BYTES,
    VISIT_UPLOAD_RETRY_BACKOFF_S,
)
from main_logic.visit import memory_bridge
from main_logic.visit.memory_commit import SIDE_RANK
from main_logic.visit.recovery import (
    REPORT_IDENTITY,
    build_upload_doc,
    reseal_orphan_stream,
    sealed_upload_doc_from_another_version,
    sealed_upload_doc_matches_state,
    sealed_upload_doc_usable,
)
from main_logic.visit.spool import UPLOAD_JSON_SUFFIX, UPLOAD_JSONL_SUFFIX, VisitSpool
from main_logic.visit.subjects import path_lock
from main_routers.visit_router import accounts
from main_routers.visit_router import credentials as cr
from services.visit import transcript_upload as _svc
from services.visit.transcript_upload import (  # noqa: F401
    _accepted_parts,
    _aged_attempted,
    _anomalies_sync,
    _body,
    _chmod_private,
    _code,
    _defer,
    _delete_accepted_report,
    _delete_report_sync,
    _drop_rejected_sealed_sync,
    _drop_settled_files,
    _encode_body,
    _encode_record,
    _file_age_s,
    _finite,
    _finite_or_absent,
    _list_reports_sync,
    _load_json,
    _manual_retries,
    _mark_sealed_rejected_sync,
    _mark_unavailable_sync,
    _MAX_SEND_ROUNDS,
    _not_before,
    _note_report_retry_after,
    _note_upload_retry_after,
    _O_BINARY,
    _open_streams,
    _pending_owners,
    _persist_owner_sync,
    _persist_progress,
    _pos_int,
    _queue_report_sync,
    _read_report,
    _recent_anomalies,
    _RECENT_ANOMALIES_MAX,
    _record_owner,
    _report_not_before,
    _report_owner_signed_in,
    _REPORT_TIMEOUT_S,
    _reports_dir,
    _reset_for_tests,
    _retry_loop,
    _send_upload,
    _set_rejected_sync,
    _settle_upload,
    _settled_leftovers,
    _settled_round,
    _spool_dir,
    _stamp_end,
    _terminal_reasons,
    _upload,
    _upload_deadline_owner,
    _upload_not_before,
    _upload_receipt,
    _upload_round,
    _UPLOAD_TIMEOUT_S,
    _valid_note,
    _valid_progress,
    _valid_report,
    _VISIT_LOCKS,
    _wait,
    _wakeups,
    _workers,
    _write_all,
    _write_private_json,
    attempt_upload,
    build_visit_usage,
    cancel_retry_workers,
    chunk_body,
    chunk_bounds,
    delete_report,
    finish_report,
    list_queued_reports,
    load_report,
    logger,
    mark_report_transcript_unavailable,
    plan_parts,
    queue_report,
    rejection_recorded,
    remember_anomalies,
    remember_terminal_reason,
    report_belongs_to,
    report_deferred_s,
    REPORT_FIELDS,
    report_path,
    REPORT_REASONS,
    report_request,
    ReportAlreadyQueued,
    ReportResult,
    restart_retry_deadline,
    retry_visit_once,
    RetryRound,
    same_report,
    schedule_visit_retry,
    send_report,
    set_report_rejected,
    SPEAKERS,
    submit_queued_report,
    TERMINAL_UPLOAD_REPLIES,
    upload_backlog_full,
    upload_deferred_s,
    upload_pending_sync,
    upload_visit_transcript,
    UploadJournal,
    UploadResult,
    UploadRound,
    USAGE_KEYS,
    visit_anomalies,
    visit_lock,
)
from utils.instrument import counter, histogram


def _default_config_dir() -> Path:
    from utils.config_manager import get_config_manager

    return Path(get_config_manager().config_dir)


config_dir_provider: Callable[[], Path] = _default_config_dir
"""Where visit files live (tests point it at ``tmp_path``; PR-09b keeps the default)."""

is_live: Callable[[str], bool] = lambda _visit_id: False  # noqa: E731
"""Whether a visit is still running in this process (wired to the runtime in PR-09a's runtime PR)."""

_sleep: Callable[[float], Any] = asyncio.sleep
"""Back-off sleep (tests replace it)."""


_svc.ports.install(_svc.UploadPorts(
    stream_suffix=UPLOAD_JSONL_SUFFIX,
    sealed_suffix=UPLOAD_JSON_SUFFIX,
    side_rank=SIDE_RANK,
    report_identity=REPORT_IDENTITY,
    build_upload_doc=lambda records, **kw: build_upload_doc(records, **kw),
    usable=lambda doc, visit_id: sealed_upload_doc_usable(doc, visit_id),
    other_version=lambda doc, visit_id: sealed_upload_doc_from_another_version(doc, visit_id),
    matches_state=lambda root, visit_id, doc: sealed_upload_doc_matches_state(root, visit_id, doc),
    reseal=lambda root, visit_id: reseal_orphan_stream(root, visit_id),
    unreclaimable_bytes=lambda root, **kw: VisitSpool.unreclaimable_bytes(root, **kw),
    pending_cap=lambda: VISIT_UPLOAD_PENDING_CAP_BYTES,
    config_dir=lambda: config_dir_provider(),
    is_live=lambda visit_id: is_live(visit_id),
    path_lock=lambda path: path_lock(path),
    load_json=lambda path: _load_json(path),
    write_private_json=lambda path, doc: _write_private_json(path, doc),
    write_all=lambda fd, data: _write_all(fd, data),
    persist_owner=lambda path, uid: _persist_owner_sync(path, uid),
    mark_rejected=lambda path, reason: _mark_sealed_rejected_sync(path, reason),
    mark_unavailable=lambda *args: _mark_unavailable_sync(*args),
    reject_report=lambda *args: _set_rejected_sync(*args),
    read_report=lambda root, visit_id: _read_report(root, visit_id),
    delete_report=lambda root, visit_id: delete_report(root, visit_id),
    lookup_uid=lambda account: accounts.lookup_visit_uid(account),
    send=lambda *args, **kw: cr._send(*args, **kw),
    diag=lambda *args, **kw: memory_bridge.diag(*args, **kw),
    counter=lambda *args, **kw: counter(*args, **kw),
    histogram=lambda *args, **kw: histogram(*args, **kw),
    upload=lambda visit_id, doc, root: _upload(visit_id, doc, root),
    attempt_upload=lambda visit_id, **kw: attempt_upload(visit_id, **kw),
    retry_once=lambda visit_id, **kw: retry_visit_once(visit_id, **kw),
    schedule_retry=lambda visit_id, **kw: schedule_visit_retry(visit_id, **kw),
    sleep=lambda delay: _sleep(delay),
))
