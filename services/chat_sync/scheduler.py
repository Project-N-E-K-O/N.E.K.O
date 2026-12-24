"""Durable local admission for independently retried chat-sync channels.

Only timing, safe error codes and account/character keys are stored here. Raw
chat bytes and fixed batch identities remain in the original ledger.
"""

from contextlib import closing
from pathlib import Path
import random
import sqlite3

from services.chat_sync.writer import store_connection
import time


PULL_INTERVAL_MS = 120_000
ORPHAN_RETIREMENT_INTERVAL_MS = 6 * 60 * 60 * 1000
RETRY_BASE_MS = 5_000
RETRY_CAP_MS = 30 * 60_000
CHANNELS = ('pull', 'long_term', 'profile', 'model')
# Local draft failures the UI must keep showing above a later selector outage.
PROFILE_EXPORT_ERRORS = ('invalid_character_profile', 'character_profile_unsupported_value')
# Prefer a still-valid export failure; otherwise surface the newer selector receipt.
_PROFILE_ERROR_SQL = (
    "CASE WHEN last_error IN ('invalid_character_profile','character_profile_unsupported_value') "
    "THEN last_error ELSE COALESCE(selector_error,last_error) END"
)
# Reasons a learned-memory snapshot could not be made or applied on this device.
CAPTURE_DIAGNOSTICS = (
    'long_term_memory_capacity_exceeded',
    'long_term_memory_evidence_capacity_exceeded',
    'long_term_archive_subject_unavailable',
    'long_term_memory_wipe_blocked',
)


def now_ms() -> int:
    """Use local queue/attempt time without interpreting message occurrence time."""
    return time.time_ns() // 1_000_000


class ChatSyncScheduler:
    """Keep per-channel admission and the pinned origin's retry deadline."""

    def __init__(self, path: Path, *, clock=now_ms, uniform=random.uniform):
        """Allow deterministic clocks and jitter without changing production timers."""
        self.path, self.clock, self.uniform = Path(path), clock, uniform
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS scheduler_device (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    origin_retry_at INTEGER NOT NULL, wake_at INTEGER NOT NULL DEFAULT 0);
                -- wake_at is no longer read. Older tables declare it NOT NULL
                -- without a default and keep three more unused columns, so
                -- the insert names its columns and still supplies wake_at.
                INSERT OR IGNORE INTO scheduler_device(singleton,origin_retry_at,wake_at) VALUES (1,0,0);
                CREATE TABLE IF NOT EXISTS scheduler_tasks (
                    domain TEXT NOT NULL, channel TEXT NOT NULL,
                    last_attempt INTEGER, retry_at INTEGER NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0, blocked_generation INTEGER,
                    blocked_session TEXT, last_error TEXT, due_at INTEGER NOT NULL DEFAULT 0,
                    last_success INTEGER,
                    PRIMARY KEY(domain,channel));
            """)
            columns = {row[1] for row in conn.execute('PRAGMA table_info(scheduler_tasks)')}
            if 'selector_error' not in columns:
                conn.execute('ALTER TABLE scheduler_tasks ADD COLUMN selector_error TEXT')
            if 'last_success' not in columns:
                # Existing attempts are not evidence of a successful sync.
                conn.execute('ALTER TABLE scheduler_tasks ADD COLUMN last_success INTEGER')
            # Older consent polls could permanently block a generation on a stale role name.
            conn.execute("UPDATE scheduler_tasks SET blocked_generation=NULL,blocked_session=NULL "
                         "WHERE channel='profile_sharing' AND last_error='chat_sync_character_not_found' "
                         "AND blocked_generation IS NOT NULL")

    def _connect(self):
        """Persist admission before HTTP; a killed process cannot erase its gate."""
        conn = store_connection(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def request_check(self, domain, channel, *, verified_login=None) -> None:
        """Coalesce hints; a fresh subscription may repair a local login pause."""
        if channel not in {"pull", "profile", "model", "long_term", "profile_sharing"}:
            raise ValueError("invalid_chat_sync_channel")
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO scheduler_tasks(domain,channel) VALUES (?,?)", (domain, channel))
            if verified_login is not None:
                # Only the old local resolver error is recoverable here. HTTP
                # rejection, integrity errors and retry deadlines remain intact.
                generation, session = verified_login
                conn.execute("UPDATE scheduler_tasks SET blocked_generation=NULL,blocked_session=NULL, "
                             "last_error=NULLIF(last_error,'chat_sync_login_required'), "
                             "selector_error=NULLIF(selector_error,'chat_sync_login_required') "
                             "WHERE domain=? AND channel=? AND COALESCE(selector_error,last_error)='chat_sync_login_required' "
                             "AND blocked_generation=? AND blocked_session=?", (domain, channel, generation, session))
            conn.execute("UPDATE scheduler_tasks SET due_at=0 WHERE domain=? AND channel=?", (domain, channel))

    def origin_ready(self) -> bool:
        """A scope-free Retry-After applies to every channel's requests."""
        with closing(self._connect()) as conn:
            deadline = conn.execute("SELECT origin_retry_at FROM scheduler_device WHERE singleton=1").fetchone()[0]
        return self.clock() >= deadline

    def retry_model(self, domain):
        """An explicit model retry retains the service-wide Retry-After fence."""
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE scheduler_tasks SET due_at=0,retry_at=0,failures=0,blocked_generation=NULL,"
                         "blocked_session=NULL,last_error=NULL,last_success=NULL WHERE domain=? AND channel='model'", (domain,))

    def next_wake_at(self) -> int | None:
        """Expose future admission deadlines so an idle host can sleep longer."""
        now = self.clock()
        with closing(self._connect()) as conn:
            origin = conn.execute("SELECT origin_retry_at FROM scheduler_device WHERE singleton=1").fetchone()[0]
            rows = conn.execute("SELECT retry_at,due_at FROM scheduler_tasks "
                                "WHERE blocked_generation IS NULL AND channel<>'media'").fetchall()
        deadlines = [max(origin, row['retry_at'], row['due_at']) for row in rows]
        return min((value for value in [origin, *deadlines] if value > now), default=None)

    def _ready(self, conn, domain, channel, generation, session, manual, *, check_due: bool = False):
        """Check persisted device and task gates in the admission transaction."""
        now = self.clock()
        origin = conn.execute("SELECT origin_retry_at FROM scheduler_device WHERE singleton=1").fetchone()[0]
        if now < origin:
            return False
        task = conn.execute("SELECT * FROM scheduler_tasks WHERE domain=? AND channel=?", (domain, channel)).fetchone()
        if task is not None:
            if now < task["retry_at"]:
                return False
            if task["blocked_generation"] == generation:
                # Authentication rejection may recover after a fresh login;
                # schema/integrity errors require explicit re-enabling instead.
                if task["blocked_session"] is None or task["blocked_session"] == session:
                    return False
            if (channel in {"pull", "profile", "model", "long_term", "profile_sharing"} or check_due) and not manual and now < task["due_at"]:
                return False
        return True

    def ready(self, domain, channel, generation, session, *, manual=False, check_due: bool = False) -> bool:
        """Query admission without recording an attempt."""
        with closing(self._connect()) as conn:
            return self._ready(conn, domain, channel, generation, session, manual, check_due=check_due)

    def due_at(self, domain, channel) -> int:
        """Read the persisted next periodic due timestamp for a channel."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT due_at FROM scheduler_tasks WHERE domain=? AND channel=?",
                (domain, channel),
            ).fetchone()
            return int(row[0]) if row and row[0] is not None else 0

    def claim(self, domain, channel, generation, session, *, manual=False, due_interval_ms: int | None = None) -> bool:
        """Atomically admit an attempt across roles before any outgoing operation."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if not self._ready(conn, domain, channel, generation, session, manual, check_due=due_interval_ms is not None):
                return False
            now = self.clock()
            conn.execute("INSERT OR IGNORE INTO scheduler_tasks(domain,channel) VALUES (?,?)", (domain, channel))
            # A crash before a response leaves a small retry fence as well as the
            # durable periodic poll interval. Success clears only this fence.
            conn.execute("UPDATE scheduler_tasks SET last_attempt=?,retry_at=? WHERE domain=? AND channel=?", (
                now, now + RETRY_BASE_MS, domain, channel,
            ))
            if due_interval_ms is not None:
                # Low-frequency channels (e.g. tombstoned orphan retirement checks) persist their own interval.
                conn.execute("UPDATE scheduler_tasks SET due_at=MAX(due_at,?) WHERE domain=? AND channel=?", (
                    now + due_interval_ms, domain, channel,
                ))
            elif channel in {"pull", "profile", "model", "long_term", "profile_sharing"}:
                # The next periodic poll survives a restart.
                conn.execute("UPDATE scheduler_tasks SET due_at=MAX(due_at,?) WHERE domain=? AND channel=?", (
                    now + PULL_INTERVAL_MS, domain, channel,
                ))
            elif channel == "retirement":
                # Live roles do not inherit a stale orphan interval after re-import.
                conn.execute("UPDATE scheduler_tasks SET due_at=0 WHERE domain=? AND channel=?", (domain, channel))
            return True

    def block_mismatched_session(
        self, domain, channel, generation, session, *, previous_due_at: int = 0,
    ) -> None:
        """Fence checks for a mismatched logged-in session without consuming the owner's due window."""
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO scheduler_tasks(domain,channel) VALUES (?,?)", (domain, channel))
            if session:
                conn.execute(
                    "UPDATE scheduler_tasks SET retry_at=0,failures=0,blocked_generation=?,"
                    "blocked_session=?,last_error=NULL,due_at=? WHERE domain=? AND channel=?",
                    (generation, session, int(previous_due_at), domain, channel),
                )
            else:
                conn.execute(
                    "UPDATE scheduler_tasks SET retry_at=0,failures=0,last_error=NULL,due_at=? "
                    "WHERE domain=? AND channel=?",
                    (int(previous_due_at), domain, channel),
                )

    def success(self, domain, channel, *, pending=False) -> None:
        """Clear accepted transport errors while deferred work remains waiting."""
        with closing(self._connect()) as conn, conn:
            # Profile success must not erase a selector fault that still needs a valid receipt.
            conn.execute("UPDATE scheduler_tasks SET retry_at=0,failures=0,blocked_generation=NULL,"
                         "blocked_session=NULL,last_error=NULL,last_success=? WHERE domain=? AND channel=?",
                         (None if pending else self.clock(), domain, channel))

    def selector_received(self, domain, *, selector_only):
        """A selector receipt repairs its own error without certifying the profile body."""
        with closing(self._connect()) as conn, conn:
            if selector_only:
                conn.execute("UPDATE scheduler_tasks SET retry_at=0,failures=0,blocked_generation=NULL,blocked_session=NULL "
                             "WHERE domain=? AND channel='profile' AND (last_error IS NULL OR selector_error IS NOT NULL)", (domain,))
            conn.execute("UPDATE scheduler_tasks SET selector_error=NULL WHERE domain=? AND channel='profile' "
                         "AND selector_error IS NOT NULL", (domain,))

    def selector_responded(self, domain) -> None:
        """Drop stale transport selector faults once the service answered, even without a receipt."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE scheduler_tasks SET selector_error=NULL WHERE domain=? AND channel='profile' "
                "AND selector_error IN ('chat_sync_network_unavailable','chat_sync_unavailable',"
                "'chat_sync_session_unavailable','chat_sync_retry_later')",
                (domain,),
            )

    def profile_export_error(self, domain, code):
        """Preserve the last confirmed sync and keep the next profile check eligible."""
        if code not in PROFILE_EXPORT_ERRORS:
            raise ValueError("invalid_character_profile")
        with closing(self._connect()) as conn, conn:
            # Outbox hints reset due_at. Keep a retry fence even when the same draft fails repeatedly.
            conn.execute("UPDATE scheduler_tasks SET retry_at=?,failures=0,blocked_generation=NULL,"
                         "blocked_session=NULL,last_error=? WHERE domain=? AND channel='profile'",
                         (self.clock() + RETRY_BASE_MS, code, domain))

    def profile_export_error_pending(self, domain) -> bool:
        """True while a draft failure still needs another local export attempt."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT last_error FROM scheduler_tasks WHERE domain=? AND channel='profile'",
                (domain,),
            ).fetchone()
        return bool(row and row[0] in PROFILE_EXPORT_ERRORS)

    def clear_profile_export_error(self, domain) -> None:
        """Drop a repaired draft failure without certifying selector or profile transport."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE scheduler_tasks SET last_error=NULL WHERE domain=? AND channel='profile' "
                "AND last_error IN ('invalid_character_profile','character_profile_unsupported_value')",
                (domain,),
            )

    def record_long_term_capture_error(self, domain, generation, code):
        """Expose fixed local publication diagnostics without gating transport."""
        channel = 'long_term_capture'
        if code is not None and code not in CAPTURE_DIAGNOSTICS:
            raise ValueError('invalid_long_term_diagnostic')
        with closing(self._connect()) as conn, conn:
            row = conn.execute('SELECT last_error,blocked_generation FROM scheduler_tasks WHERE domain=? AND channel=?',
                               (domain, channel)).fetchone()
            if code is not None:
                if row and row['last_error'] == code and row['blocked_generation'] == generation:
                    return
                conn.execute('INSERT INTO scheduler_tasks(domain,channel,last_attempt,blocked_generation,last_error) '
                             'VALUES(?,?,?,?,?) ON CONFLICT(domain,channel) DO UPDATE SET '
                             'last_attempt=excluded.last_attempt,blocked_generation=excluded.blocked_generation,last_error=excluded.last_error',
                             (domain, channel, self.clock(), generation, code))
            elif row and row['last_error'] in CAPTURE_DIAGNOSTICS:
                conn.execute('DELETE FROM scheduler_tasks WHERE domain=? AND channel=?', (domain, channel))

    def clear_archive_subject_error(self, domain, generation):
        """Clear only the repaired archive notice for the applied binding."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM scheduler_tasks WHERE domain=? AND channel='long_term_capture' "
                         "AND blocked_generation=? AND last_error='long_term_archive_subject_unavailable'",
                         (domain, generation))

    def clear_wipe_blocked_error(self, domain, generation):
        """Clear only the wipe-protection notice for the applied binding."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM scheduler_tasks WHERE domain=? AND channel='long_term_capture' "
                         "AND blocked_generation=? AND last_error='long_term_memory_wipe_blocked'",
                         (domain, generation))

    def failure(
        self, domain, channel, generation, session, exc, *,
        selector=False, preserve_due: bool = False, restore_due_at: int | None = None,
    ) -> None:
        """Retain safe retry metadata without storing server bodies or credentials."""
        code, status = str(exc), getattr(exc, "status_code", None)
        transient = isinstance(exc, OSError) or code in {"chat_sync_unavailable", "chat_sync_network_unavailable",
                                                       "chat_sync_session_unavailable", "chat_sync_retry_later"}
        transient = transient or status in {408, 425, 429} or (status is not None and status >= 500)
        auth = status in {401, 403} or code in {"chat_sync_login_required", "chat_sync_session_changed"}
        fence = auth or code in {"chat_sync_binding_changed", "chat_sync_account_mismatch"}
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT failures FROM scheduler_tasks WHERE domain=? AND channel=?", (domain, channel)).fetchone()
            failures = (row[0] if row else 0) + 1
            conn.execute("INSERT OR IGNORE INTO scheduler_tasks(domain,channel) VALUES (?,?)", (domain, channel))
            retry, blocked, blocked_session = 0, None, None
            if transient:
                base = min(RETRY_CAP_MS, RETRY_BASE_MS * 2 ** min(failures - 1, 20))
                delay = min(RETRY_CAP_MS, base + int(self.uniform(0, base / 4)))
                # Pure HTTP transport loss backs off to thirty seconds; server
                # status codes, Retry-After and older persisted deadlines stay.
                retry = self.clock() + (min(delay, 30_000) if code in {"chat_sync_unavailable", "chat_sync_network_unavailable"} else delay)
            elif channel == "profile" and not selector and not fence:
                # Profile protocol faults keep retrying without fencing later selector claims.
                base = min(RETRY_CAP_MS, RETRY_BASE_MS * 2 ** min(failures - 1, 20))
                delay = min(RETRY_CAP_MS, base + int(self.uniform(0, base / 4)))
                retry = self.clock() + delay
            else:
                # Auth/binding fences, selector faults, and other channels still stop admission.
                blocked, blocked_session = generation, session if auth else None
            if status == 429:
                supplied = getattr(exc, "retry_after_ms", None)
                retry = max(retry, self.clock() + supplied) if supplied is not None else retry
                conn.execute("UPDATE scheduler_device SET origin_retry_at=MAX(origin_retry_at,?) WHERE singleton=1", (retry,))
            # Exceptions outside the fixed adapter vocabulary may contain PII.
            safe_codes = {
                "chat_sync_account_mismatch", "chat_sync_binding_changed", "chat_sync_login_required",
                "chat_sync_session_changed", "chat_sync_session_unavailable", "chat_sync_unavailable",
                "chat_sync_network_unavailable", "chat_sync_internal_error",
                "chat_sync_service_rejected", "chat_sync_retry_later", "invalid_chat_sync_response",
                "chat_sync_local_ca_invalid", "chat_sync_local_ca_loopback_required",
                "chat_sync_not_enabled", "chat_sync_character_not_found", "chat_sync_writer_recovery_required",
                "chat_sync_delete_bound_forbidden",
                "character_profile_changed", "character_profile_name_conflict", "character_profile_unsupported_value",
                "character_profile_conflict", "profile_revision_conflict", "invalid_character_profile_response",
                "cloud_model_upload_unavailable", "cloud_model_download_unavailable",
                "long_term_memory_conflict_unresolved", "long_term_memory_upload_refused",
                "long_term_memory_upload_unsupported", "chat_sync_closing",
                "recent_write_receipt_conflict", "invalid_recent_write_receipt",
            }
            # An unclassified I/O failure does not establish an internal defect.
            fallback = "chat_sync_unavailable" if isinstance(exc, OSError) else "chat_sync_internal_error"
            safe_code = code if code in safe_codes else fallback
            # Auth/binding fences replace selector state; ordinary profile faults keep it for retry.
            if selector:
                outcome = "selector_error=?"
            elif fence:
                outcome = "last_error=?,last_success=NULL,selector_error=NULL"
            else:
                outcome = "last_error=?,last_success=NULL"
            conn.execute("UPDATE scheduler_tasks SET retry_at=?,failures=?,blocked_generation=?,blocked_session=?,"
                         + outcome + " WHERE domain=? AND channel=?", (
                             retry, failures, blocked, blocked_session, safe_code, domain, channel,
                         ))
            if restore_due_at is not None:
                conn.execute(
                    "UPDATE scheduler_tasks SET due_at=? WHERE domain=? AND channel=?",
                    (int(restore_due_at), domain, channel),
                )
            elif not preserve_due and code in {"chat_sync_session_unavailable", "chat_sync_unavailable", "chat_sync_network_unavailable"}:
                # Retry temporary login verification at its error deadline,
                # without also waiting for the ordinary two-minute poll.
                conn.execute("UPDATE scheduler_tasks SET due_at=0 WHERE domain=? AND channel=?", (domain, channel))

    def channel_status(self, domain) -> dict:
        """Read independent outcomes without exposing sessions or exception text."""
        with closing(self._connect()) as conn:
            rows = {row['channel']: row for row in conn.execute(
                # Keep both receipts. Only a still-valid draft export failure outranks a
                # newer selector error; ordinary transport failures do not.
                f'SELECT channel,last_success,{_PROFILE_ERROR_SQL} AS last_error,retry_at '
                'FROM scheduler_tasks WHERE domain=?',
                (domain,),
            )}
        channels = {}
        for channel in CHANNELS:
            row = rows.get(channel)
            status = 'waiting'
            if row is not None:
                if row['last_error']:
                    status = 'error'
                elif row['last_success'] is not None and row['retry_at'] == 0:
                    status = 'success'
            channels[channel] = {
                'lastSuccessAt': row['last_success'] if row else None,
                'lastError': row['last_error'] if row else None,
                'status': status,
            }
        return channels

    def last_error(self, domain) -> str | None:
        """Expose only the latest fixed error for local progress UI."""
        with closing(self._connect()) as conn:
            # Retired body/marker rows can keep an old error that no pass clears.
            row = conn.execute(
                f"SELECT {_PROFILE_ERROR_SQL} FROM scheduler_tasks WHERE domain=? "
                "AND (selector_error IS NOT NULL OR last_error IS NOT NULL) "
                "AND channel NOT IN ('body','deletion','media','long_term_capture') "
                "ORDER BY last_attempt DESC LIMIT 1",
                (domain,),
            ).fetchone()
        return row[0] if row else None

    def local_memory_diagnostics(self, domain) -> list[str]:
        """Keep local capacity notices separate from transport failures."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT last_error FROM scheduler_tasks WHERE domain=? AND channel='long_term_capture'",
                               (domain,)).fetchone()
        return [row[0]] if row and row[0] in CAPTURE_DIAGNOSTICS else []
