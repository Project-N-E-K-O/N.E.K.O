"""Deterministic durable timing tests; no account, app or network is used."""

from contextlib import closing

import pytest

from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401

from services.chat_sync.runtime import ChatSyncServiceError
from services.chat_sync.scheduler import ChatSyncScheduler


def test_next_wake_retains_retry_and_origin_deadlines_without_one_second_ticks(tmp_path):
    clock = [1_000]
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.sqlite3', clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.next_wake_at() is None
    scheduler.claim('role', 'pull', 1, 'session')
    scheduler.failure('role', 'pull', 1, 'session', ValueError('chat_sync_unavailable'))
    assert scheduler.next_wake_at() == 6_000
    with closing(scheduler._connect()) as conn, conn:
        conn.execute('UPDATE scheduler_device SET origin_retry_at=20000')
    assert scheduler.next_wake_at() == 20_000
    clock[0] = 20_000
    assert scheduler.next_wake_at() is None


def test_a_repaired_selector_or_login_releases_only_its_own_block(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db')
    scheduler.failure('role', 'profile', 1, 'old', ChatSyncServiceError(401), selector=True)
    assert scheduler.ready('role', 'profile', 1, 'new', manual=True)
    scheduler.selector_received('role', selector_only=True)
    assert scheduler.ready('role', 'profile', 1, 'old', manual=True)

    scheduler.failure('role', 'profile', 1, 'new', OSError(), selector=True)
    scheduler.failure('role', 'profile', 1, 'new', ValueError('chat_sync_login_required'))
    scheduler.request_check('role', 'profile', verified_login=(1, 'new'))
    assert scheduler.ready('role', 'profile', 1, 'new', manual=True)
    assert scheduler.last_error('role') is None


def test_only_fixed_capture_diagnostics_are_stored(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db')
    with pytest.raises(ValueError, match='^invalid_long_term_diagnostic$'):
        scheduler.record_long_term_capture_error('role', 3, 'long_term_memory_evidence_trimmed')
    assert scheduler.local_memory_diagnostics('role') == []


@pytest.mark.parametrize('code', [
    'long_term_memory_capacity_exceeded',
    'long_term_memory_evidence_capacity_exceeded',
    'long_term_archive_subject_unavailable',
    'long_term_memory_wipe_blocked',
])
def test_local_memory_diagnostic_is_durable_without_transport_retry_or_extra_writes(tmp_path, code):
    path = tmp_path / 'scheduler.db'
    scheduler = ChatSyncScheduler(path, clock=lambda: 1000)
    scheduler.record_long_term_capture_error('role', 3, code)
    assert scheduler.local_memory_diagnostics('role') == [code]
    assert scheduler.last_error('role') is None
    assert scheduler.next_wake_at() is None
    assert scheduler.ready('role', 'pull', 3, 'session')
    assert scheduler.ready('role', 'model', 3, 'session')
    assert scheduler.ready('role', 'long_term', 3, 'session')
    from services.chat_sync.writer import registered_writer
    writer = registered_writer(tmp_path)
    before = writer.check()['heads']
    scheduler.record_long_term_capture_error('role', 3, code)
    assert writer.check()['heads'] == before
    scheduler = ChatSyncScheduler(path, clock=lambda: 2000)
    assert scheduler.local_memory_diagnostics('role') == [code]
    scheduler.failure('role', 'profile', 3, 'session', ValueError('chat_sync_unavailable'))
    scheduler.record_long_term_capture_error('role', 3, None)
    assert scheduler.local_memory_diagnostics('role') == []
    assert scheduler.last_error('role') == 'chat_sync_unavailable'
    before = writer.check()['heads']
    scheduler.record_long_term_capture_error('role', 3, None)
    assert writer.check()['heads'] == before


@pytest.mark.parametrize('active_error', [None, 'chat_sync_unavailable'])
@pytest.mark.parametrize('same_generation', [True, False])
@pytest.mark.parametrize('code', ['long_term_archive_subject_unavailable', 'long_term_memory_capacity_exceeded'])
def test_applied_archive_only_clears_its_matching_diagnostic(tmp_path, active_error, same_generation, code):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db')
    scheduler.record_long_term_capture_error('role', 3, code)
    scheduler.record_long_term_capture_error('other-role', 3, 'long_term_archive_subject_unavailable')
    if active_error:
        scheduler.failure('role', 'pull', 3, 'session', ValueError(active_error))
    scheduler.clear_archive_subject_error('role', 3 if same_generation else 2)
    expected = [] if same_generation and code == 'long_term_archive_subject_unavailable' else [code]
    assert scheduler.local_memory_diagnostics('role') == expected
    assert scheduler.local_memory_diagnostics('other-role') == ['long_term_archive_subject_unavailable']
    assert scheduler.last_error('role') == active_error


@pytest.mark.parametrize('same_generation', [True, False])
@pytest.mark.parametrize('code', ['long_term_memory_wipe_blocked', 'long_term_memory_capacity_exceeded'])
def test_applied_snapshot_only_clears_matching_wipe_blocked_diagnostic(tmp_path, same_generation, code):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db')
    scheduler.record_long_term_capture_error('role', 3, code)
    scheduler.record_long_term_capture_error('other-role', 3, 'long_term_memory_wipe_blocked')
    scheduler.clear_wipe_blocked_error('role', 3 if same_generation else 2)
    expected = [] if same_generation and code == 'long_term_memory_wipe_blocked' else [code]
    assert scheduler.local_memory_diagnostics('role') == expected
    assert scheduler.local_memory_diagnostics('other-role') == ['long_term_memory_wipe_blocked']


@pytest.mark.parametrize('active_error', [None, 'chat_sync_unavailable'])
def test_retired_media_error_does_not_mask_current_status_after_restart(tmp_path, active_error):
    path = tmp_path / 'scheduler.db'
    scheduler = ChatSyncScheduler(path, clock=lambda: 1000, uniform=lambda *_: 0)
    if active_error:
        scheduler.claim('role', 'pull', 1, 'session')
        scheduler.failure('role', 'pull', 1, 'session', ValueError(active_error))
    with closing(scheduler._connect()) as conn, conn:
        conn.execute("INSERT INTO scheduler_tasks(domain,channel,last_attempt,last_error) "
                     "VALUES('role','media',2000,'chat_sync_service_rejected')")
        before = dict(conn.execute("SELECT * FROM scheduler_tasks WHERE channel='media'").fetchone())
    scheduler = ChatSyncScheduler(path, clock=lambda: 3000, uniform=lambda *_: 0)
    for channel in ('body', 'deletion', 'profile', 'model', 'long_term'):
        scheduler.success('role', channel)
    assert scheduler.last_error('role') == active_error
    with closing(scheduler._connect()) as conn:
        assert dict(conn.execute("SELECT * FROM scheduler_tasks WHERE channel='media'").fetchone()) == before


@pytest.mark.parametrize('origin_retry', [0, 9000])
def test_retired_media_deadline_does_not_wake_current_sync_or_reset_origin_retry(tmp_path, origin_retry):
    path = tmp_path / 'scheduler.db'
    clock = [1000]
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    with closing(scheduler._connect()) as conn, conn:
        conn.execute("INSERT INTO scheduler_tasks(domain,channel,due_at) VALUES('role','media',5000)")
        conn.execute("INSERT INTO scheduler_tasks(domain,channel,due_at) VALUES('other','model',10000)")
        conn.execute('UPDATE scheduler_device SET origin_retry_at=?', (origin_retry,))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.next_wake_at() == (origin_retry or 10000)
    assert scheduler.origin_ready() is (origin_retry == 0)
    clock[0] = 9000
    assert scheduler.next_wake_at() == 10000
    assert scheduler.origin_ready()
    clock[0] = 10000
    assert scheduler.next_wake_at() is None


@pytest.mark.parametrize('channel', ['pull', 'profile'])
@pytest.mark.parametrize('attempts', [1, 2, 3, 4, 8])
def test_new_transport_retry_backs_off_to_thirty_seconds_without_periodic_poll(tmp_path, channel, attempts):
    """Pure transport failures retry after jitter without the ordinary poll due."""
    clock = [1000]
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: clock[0], uniform=lambda lo, hi: hi)
    assert scheduler.claim('a', channel, 1, 'session')
    for _ in range(attempts):
        scheduler.failure('a', channel, 1, 'session', ValueError('chat_sync_unavailable'))
    delay = min(30_000, 6250 * 2 ** (attempts - 1))
    clock[0] += delay - 1
    assert not scheduler.ready('a', channel, 1, 'session')
    clock[0] += 1
    assert scheduler.ready('a', channel, 1, 'session')


@pytest.mark.parametrize("attempts", [1, 8])
def test_transport_retry_and_safe_error_survive_restart(tmp_path, attempts):
    """A transport failure remains a progressive bounded retry after restart."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda lo, hi: hi)
    assert scheduler.claim("a", "pull", 3, "session")
    for _ in range(attempts):
        scheduler.failure("a", "pull", 3, "session", ValueError("chat_sync_unavailable"))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    with closing(scheduler._connect()) as conn:
        task = conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel='pull'").fetchone()
    assert task["retry_at"] == 1000 + min(30_000, 6250 * 2 ** (attempts - 1)) and task["failures"] == attempts
    assert task["due_at"] == 0
    assert task["blocked_generation"] is None and task["blocked_session"] is None
    assert scheduler.last_error("a") == "chat_sync_unavailable"
    clock[0] = task["retry_at"] - 1
    assert not scheduler.ready("a", "pull", 3, "session", manual=True)
    clock[0] += 1
    assert scheduler.ready("a", "pull", 3, "session")


def test_notification_and_verified_login_cannot_bypass_transport_retry(tmp_path):
    """Both forms of notification wake retain the transport failure's durable retry fence."""
    clock = [1000]
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.claim("a", "pull", 3, "session")
    scheduler.failure("a", "pull", 3, "session", ValueError("chat_sync_unavailable"))
    with closing(scheduler._connect()) as conn:
        before = dict(conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel='pull'").fetchone())
    scheduler.request_check("a", "pull")
    scheduler.request_check("a", "pull", verified_login=(3, "session"))
    with closing(scheduler._connect()) as conn:
        after = dict(conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel='pull'").fetchone())
    assert after == before
    clock[0] = before["retry_at"] - 1
    assert not scheduler.claim("a", "pull", 3, "session")
    assert not scheduler.claim("a", "pull", 3, "session", manual=True)
    clock[0] += 1
    assert scheduler.claim("a", "pull", 3, "session")


def test_transport_retry_keeps_other_roles_origin_retry_after(tmp_path):
    """The shorter transport retry cannot shorten an origin-wide 429 deadline."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.failure("b", "profile", 3, "session", ChatSyncServiceError(429, 240000))
    scheduler.failure("a", "pull", 3, "session", ValueError("chat_sync_unavailable"))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.request_check("a", "pull", verified_login=(3, "session"))
    for now in (4000, 240999):
        clock[0] = now
        assert not scheduler.origin_ready()
        for domain in ("a", "b"):
            for channel in ("pull", "profile", "long_term"):
                assert not scheduler.ready(domain, channel, 3, "session", manual=True)
    clock[0] += 1
    assert scheduler.origin_ready()
    assert scheduler.ready("a", "pull", 3, "session")
    assert scheduler.ready("b", "profile", 3, "session", manual=True)


def test_old_transport_deadline_is_not_shortened_by_restart_or_notification(tmp_path):
    """Previously persisted long transport retries retain their original deadline."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.claim("a", "pull", 3, "session")
    # Recreate a retry persisted before the shorter transport cap was introduced.
    with closing(scheduler._connect()) as conn, conn:
        conn.execute("UPDATE scheduler_tasks SET retry_at=601000,failures=8,last_error='chat_sync_unavailable' "
                     "WHERE domain='a' AND channel='pull'")
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.request_check("a", "pull", verified_login=(3, "session"))
    with closing(scheduler._connect()) as conn:
        task = conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel='pull'").fetchone()
    assert task["retry_at"] == 601000 and task["failures"] == 8
    assert task["last_error"] == "chat_sync_unavailable" and task["due_at"] == 0
    for now in (4000, 600999):
        clock[0] = now
        assert not scheduler.ready("a", "pull", 3, "session", manual=True)
    clock[0] += 1
    assert scheduler.ready("a", "pull", 3, "session")


def test_notification_due_wake_preserves_retry_auth_and_origin_fences(tmp_path):
    """Hints only invalidate periodic due time, never HTTP rejection deadlines."""
    clock = [1000]
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.claim("a", "pull", 1, "session")
    scheduler.success("a", "pull")
    assert not scheduler.ready("a", "pull", 1, "session")
    scheduler.request_check("a", "pull")
    assert scheduler.ready("a", "pull", 1, "session")
    scheduler.failure("a", "pull", 1, "session", ChatSyncServiceError(503))
    scheduler.request_check("a", "pull")
    assert not scheduler.ready("a", "pull", 1, "session")
    clock[0] += 5000
    assert scheduler.ready("a", "pull", 1, "session")
    scheduler.failure("a", "pull", 1, "session", ChatSyncServiceError(403))
    scheduler.request_check("a", "pull")
    assert not scheduler.ready("a", "pull", 1, "session")
    scheduler.failure("b", "pull", 1, "session", ChatSyncServiceError(429, 240000))
    scheduler.request_check("a", "profile")
    assert not scheduler.ready("a", "profile", 1, "session")


@pytest.mark.parametrize("channel", ["pull", "profile"])
def test_saved_session_validation_retry_does_not_wait_for_the_periodic_poll(tmp_path, channel):
    """A temporary resolver outage keeps its five-second retry without a two-minute delay."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.claim("a", channel, 3, "session")
    with closing(scheduler._connect()) as conn:
        due = conn.execute("SELECT due_at FROM scheduler_tasks WHERE domain='a' AND channel=?", (channel,)).fetchone()[0]
    assert due > clock[0] + 5000
    scheduler.failure("a", channel, 3, "session", ValueError("chat_sync_session_unavailable"))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    clock[0] += 4999
    assert not scheduler.ready("a", channel, 3, "session")
    clock[0] += 1
    assert scheduler.ready("a", channel, 3, "session")


@pytest.mark.parametrize("channel", ["pull", "profile"])
def test_verified_login_releases_only_exact_local_login_blocker_after_restart(tmp_path, channel):
    """A successful subscription can repair the old local resolver classification."""
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: 1000, uniform=lambda *_: 0)
    other_channel = "profile" if channel == "pull" else "pull"
    for domain, lane in (("a", channel), ("a", other_channel), ("b", channel)):
        scheduler.failure(domain, lane, 3, "session", ValueError("chat_sync_login_required"))
    scheduler = ChatSyncScheduler(path, clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.request_check("a", channel, verified_login=(3, "session"))
    assert scheduler.ready("a", channel, 3, "session")
    assert scheduler.last_error("a") == "chat_sync_login_required"
    assert not scheduler.ready("a", other_channel, 3, "session")
    assert not scheduler.ready("b", channel, 3, "session")
    with closing(scheduler._connect()) as conn:
        repaired = conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel=?", (channel,)).fetchone()
    assert repaired["blocked_generation"] is None and repaired["blocked_session"] is None
    assert repaired["last_error"] is None


@pytest.mark.parametrize("domain,channel,verified", [
    ("b", "pull", (3, "session")), ("a", "profile", (3, "session")),
    ("a", "pull", (4, "session")), ("a", "pull", (3, "replacement")),
    ("a", "pull", None),
])
def test_verified_login_cannot_release_another_domain_channel_generation_or_session(tmp_path, domain, channel, verified):
    """Only the exact captured grant may repair its own local login blocker."""
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.failure("a", "pull", 3, "session", ValueError("chat_sync_login_required"))
    scheduler.request_check(domain, channel, verified_login=verified)
    assert not scheduler.ready("a", "pull", 3, "session")
    assert scheduler.last_error("a") == "chat_sync_login_required"


@pytest.mark.parametrize("failure", [
    ChatSyncServiceError(401), ChatSyncServiceError(403), ChatSyncServiceError(429, 240000),
    ChatSyncServiceError(503), ValueError("invalid_chat_sync_response"), ValueError("chat_sync_session_changed"),
])
def test_verified_login_preserves_http_auth_schema_session_and_retry_fences(tmp_path, failure):
    """A subscription is not authority to forgive a different HTTP/error result."""
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.failure("a", "pull", 3, "session", failure)
    with closing(scheduler._connect()) as conn:
        before = dict(conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel='pull'").fetchone())
        origin_before = conn.execute("SELECT origin_retry_at FROM scheduler_device WHERE singleton=1").fetchone()[0]
    scheduler.request_check("a", "pull", verified_login=(3, "session"))
    with closing(scheduler._connect()) as conn:
        after = dict(conn.execute("SELECT * FROM scheduler_tasks WHERE domain='a' AND channel='pull'").fetchone())
        origin_after = conn.execute("SELECT origin_retry_at FROM scheduler_device WHERE singleton=1").fetchone()[0]
    assert after == {**before, "due_at": 0}
    assert origin_after == origin_before
    assert not scheduler.ready("a", "pull", 3, "session", manual=True)


def test_verified_login_repair_keeps_origin_retry_after(tmp_path):
    """Repairing local login state never bypasses another lane's origin throttle."""
    clock = [1000]
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.failure("a", "pull", 3, "session", ValueError("chat_sync_login_required"))
    scheduler.failure("b", "pull", 3, "session", ChatSyncServiceError(429, 240000))
    scheduler.request_check("a", "pull", verified_login=(3, "session"))
    assert scheduler.last_error("a") is None
    assert not scheduler.ready("a", "pull", 3, "session", manual=True)
    clock[0] += 240000
    assert scheduler.ready("a", "pull", 3, "session")


def test_startup_periodic_poll_and_retry_are_persisted(tmp_path):
    """Startup is prompt; restart does not bypass periodic fallback or retry."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda lo, hi: hi)
    restarted = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    assert restarted.claim("a", "pull", 1, "session")
    restarted.success("a", "pull")
    assert restarted.claim("a", "long_term", 1, "session")
    clock[0] = 120_999
    assert not restarted.ready("a", "pull", 1, "session")
    clock[0] = 121_000
    assert restarted.claim("a", "pull", 1, "session")
    restarted.failure("a", "pull", 1, "session", ValueError("chat_sync_unavailable"))
    clock[0] += 1000
    assert not ChatSyncScheduler(path, clock=lambda: clock[0]).ready("a", "pull", 1, "session", manual=True)


def test_origin_retry_after_covers_all_channels_roles_and_manual(tmp_path):
    """A response without throttle scope gates every request to the pinned origin."""
    clock = [1000]
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.failure("a", "pull", 1, "session", ChatSyncServiceError(429, 240_000))
    for channel in ("pull", "profile", "long_term"):
        assert not scheduler.claim("b", channel, 1, "session", manual=True)
    clock[0] += 240_000
    assert scheduler.origin_ready()
    assert scheduler.claim("b", "profile", 1, "session")


def test_fixed_error_fences_survive_restart_and_do_not_store_arbitrary_text(tmp_path):
    """Only a new login or explicit consent generation resumes blocked work."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.failure("a", "pull", 1, "old", ChatSyncServiceError(401))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    assert not scheduler.ready("a", "pull", 1, "old", manual=True)
    assert scheduler.ready("a", "pull", 1, "new", manual=True)
    scheduler.failure("b", "pull", 1, "old", ValueError("chat_sync_private user text"))
    assert scheduler.last_error("b") == "chat_sync_internal_error"
    assert not scheduler.ready("b", "pull", 1, "new", manual=True)
    assert scheduler.ready("b", "pull", 2, "new", manual=True)


@pytest.mark.parametrize("status", [408, 425, 500, 503])
def test_temporary_http_failures_retry_instead_of_requiring_new_consent(tmp_path, status):
    """Timeout, early data and server failures share a bounded durable backoff."""
    clock = [1000]
    path = tmp_path / "scheduler.db"
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    scheduler.failure("a", "profile", 1, "session", ChatSyncServiceError(status))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    assert not scheduler.ready("a", "profile", 1, "session", manual=True)
    clock[0] += 5000
    assert scheduler.ready("a", "profile", 1, "session", manual=True)


def test_last_error_ignores_rows_left_by_retired_body_and_marker_channels(tmp_path):
    """An old body/marker failure no longer has a pass to clear it, so it is never shown."""
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.db", clock=lambda: 1000, uniform=lambda *_: 0)
    with closing(scheduler._connect()) as conn, conn:
        conn.executemany("INSERT INTO scheduler_tasks(domain,channel,last_attempt,last_error) VALUES (?,?,?,?)", [
            ("a", "body", 900, "invalid_chat_batch"), ("a", "deletion", 950, "chat_sync_unavailable"),
            ("a", "pull", 800, None),
        ])
    assert scheduler.last_error("a") is None
    scheduler.failure("a", "pull", 1, "session", ValueError("chat_sync_retry_later"))
    assert scheduler.last_error("a") == "chat_sync_retry_later"


@pytest.mark.parametrize("code", ["recent_write_receipt_conflict", "invalid_recent_write_receipt"])
def test_unconfirmed_recent_write_keeps_its_code_and_blocks_the_channel(tmp_path, code):
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.sqlite3", clock=lambda: 1000)
    scheduler.failure("a", "pull", 1, "session", ValueError(code))
    assert scheduler.last_error("a") == code
    scheduler.request_check("a", "pull")
    assert scheduler.ready("a", "pull", 1, "session") is False


@pytest.mark.parametrize('kind,code', [(ValueError, 'chat_sync_internal_error'), (OSError, 'chat_sync_unavailable')])
def test_unknown_error_text_is_still_not_stored(tmp_path, kind, code):
    scheduler = ChatSyncScheduler(tmp_path / "scheduler.sqlite3", clock=lambda: 1000)
    scheduler.failure("a", "pull", 1, "session", kind("private path C:/Users/someone/recent.json"))
    assert scheduler.last_error("a") == code


@pytest.mark.parametrize('code', [
    'character_profile_unsupported_value', 'character_profile_name_conflict', 'character_profile_changed',
    'character_profile_conflict', 'profile_revision_conflict', 'chat_sync_not_enabled',
    'chat_sync_character_not_found', 'chat_sync_writer_recovery_required', 'chat_sync_closing',
    'cloud_model_upload_unavailable', 'cloud_model_download_unavailable',
])
def test_known_business_failures_keep_their_specific_channel_diagnostic(tmp_path, code):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    remote_storage = code.startswith('cloud_model_')
    error = OSError(code) if remote_storage else ValueError(code)
    scheduler.failure('role', 'model' if remote_storage else 'profile', 1, 'session', error)
    channel = scheduler.channel_status('role')['model' if remote_storage else 'profile']
    assert channel == {'status': 'error', 'lastSuccessAt': None, 'lastError': code}
    if remote_storage:
        with closing(scheduler._connect()) as conn:
            assert conn.execute('SELECT retry_at FROM scheduler_tasks').fetchone()[0] == 6000


@pytest.mark.parametrize('code', [
    'long_term_memory_conflict_unresolved', 'long_term_memory_upload_refused', 'long_term_memory_upload_unsupported',
])
def test_long_term_refusals_keep_their_reason_and_retry_after_backoff(tmp_path, code):
    from services.chat_sync.long_term import LongTermMemoryRetryLater

    clock = [1000]
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: clock[0], uniform=lambda *_: 0)
    assert scheduler.claim('role', 'long_term', 1, 'session')
    scheduler.failure('role', 'long_term', 1, 'session', LongTermMemoryRetryLater(code))
    assert scheduler.channel_status('role')['long_term'] == {
        'status': 'error', 'lastSuccessAt': None, 'lastError': code,
    }
    scheduler.request_check('role', 'long_term')
    assert not scheduler.ready('role', 'long_term', 1, 'session')
    clock[0] = 6000
    assert scheduler.ready('role', 'long_term', 1, 'session')


@pytest.mark.parametrize('channel', ['pull', 'long_term', 'profile', 'model'])
def test_channel_status_keeps_success_separate_from_other_failures(tmp_path, channel):
    path = tmp_path / 'scheduler.db'
    clock = [1000]
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    other = 'model' if channel != 'model' else 'pull'
    assert scheduler.channel_status('role')[channel] == {
        'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
    }
    scheduler.claim('role', channel, 1, 'session')
    scheduler.success('role', channel)
    scheduler.failure('role', other, 1, 'session', ValueError('private non-network failure'))
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    states = scheduler.channel_status('role')
    assert states[channel] == {'status': 'success', 'lastSuccessAt': 1000, 'lastError': None}
    assert states[other] == {'status': 'error', 'lastSuccessAt': None, 'lastError': 'chat_sync_internal_error'}
    clock[0] = 200000
    assert scheduler.claim('role', channel, 1, 'session')
    assert scheduler.channel_status('role')[channel]['status'] == 'waiting'
    assert not scheduler.ready('role', other, 1, 'new-session', manual=True)
    scheduler.success('role', channel)
    assert scheduler.channel_status('role')[channel]['lastSuccessAt'] == 200000


def test_existing_scheduler_attempts_are_not_migrated_as_successes(tmp_path):
    path = tmp_path / 'scheduler.db'
    scheduler = ChatSyncScheduler(path, clock=lambda: 1000)
    scheduler.claim('role', 'pull', 1, 'session')
    with closing(scheduler._connect()) as conn, conn:
        conn.execute('ALTER TABLE scheduler_tasks DROP COLUMN last_success')
    scheduler = ChatSyncScheduler(path, clock=lambda: 2000)
    assert scheduler.channel_status('role')['pull'] == {
        'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
    }
    scheduler.success('role', 'pull')
    assert scheduler.channel_status('role')['pull']['lastSuccessAt'] == 2000


def test_network_error_keeps_transport_backoff_and_its_specific_code(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    for _ in range(8):
        scheduler.failure('role', 'pull', 1, 'session', ValueError('chat_sync_network_unavailable'))
    with closing(scheduler._connect()) as conn:
        row = conn.execute('SELECT retry_at,due_at,blocked_generation FROM scheduler_tasks').fetchone()
    assert tuple(row) == (31000, 0, None)
    assert scheduler.channel_status('role')['pull']['lastError'] == 'chat_sync_network_unavailable'


def test_profile_export_error_stays_visible_beside_a_later_selector_outage(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.claim('role', 'profile', 1, 'session')
    scheduler.profile_export_error('role', 'character_profile_unsupported_value')
    assert scheduler.profile_export_error_pending('role')
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_network_unavailable'), selector=True)
    assert scheduler.channel_status('role')['profile'] == {
        'status': 'error', 'lastSuccessAt': None, 'lastError': 'character_profile_unsupported_value',
    }
    assert scheduler.last_error('role') == 'character_profile_unsupported_value'
    scheduler.selector_received('role', selector_only=True)
    assert scheduler.channel_status('role')['profile']['lastError'] == 'character_profile_unsupported_value'
    assert scheduler.last_error('role') == 'character_profile_unsupported_value'


def test_profile_success_keeps_unresolved_selector_error(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.claim('role', 'profile', 1, 'session')
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_network_unavailable'), selector=True)
    scheduler.success('role', 'profile')
    assert scheduler.channel_status('role')['profile'] == {
        'status': 'error', 'lastSuccessAt': 1000, 'lastError': 'chat_sync_network_unavailable',
    }
    scheduler.selector_received('role', selector_only=False)
    assert scheduler.channel_status('role')['profile'] == {
        'status': 'success', 'lastSuccessAt': 1000, 'lastError': None,
    }


def test_selector_response_retires_only_stale_transport_faults(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.claim('role', 'profile', 1, 'session')
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_network_unavailable'), selector=True)
    scheduler.success('role', 'profile')
    scheduler.selector_responded('role')
    assert scheduler.channel_status('role')['profile'] == {
        'status': 'success', 'lastSuccessAt': 1000, 'lastError': None,
    }
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_login_required'), selector=True)
    scheduler.selector_responded('role')
    assert scheduler.channel_status('role')['profile']['lastError'] == 'chat_sync_login_required'


def test_profile_protocol_fault_does_not_fence_selector_admission(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    assert scheduler.claim('role', 'profile', 1, 'session')
    scheduler.failure('role', 'profile', 1, 'session', ValueError('invalid_character_profile_response'))
    with closing(scheduler._connect()) as conn:
        row = conn.execute(
            "SELECT blocked_generation,last_error,selector_error,retry_at FROM scheduler_tasks "
            "WHERE domain=? AND channel='profile'", ('role',),
        ).fetchone()
    assert tuple(row) == (None, 'invalid_character_profile_response', None, 6000)
    assert scheduler.ready('role', 'profile', 1, 'session', manual=True) is False
    clock = [6000]
    scheduler.clock = lambda: clock[0]
    assert scheduler.ready('role', 'profile', 1, 'session', manual=True)
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_binding_changed'))
    assert scheduler.ready('role', 'profile', 1, 'session', manual=True) is False


def test_selector_rejection_outranks_an_older_transport_failure(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.claim('role', 'profile', 1, 'session')
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_network_unavailable'))
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_login_required'), selector=True)
    assert scheduler.channel_status('role')['profile']['lastError'] == 'chat_sync_login_required'
    assert scheduler.last_error('role') == 'chat_sync_login_required'


def test_clearing_a_repaired_export_error_reveals_the_current_selector_outage(tmp_path):
    scheduler = ChatSyncScheduler(tmp_path / 'scheduler.db', clock=lambda: 1000, uniform=lambda *_: 0)
    scheduler.claim('role', 'profile', 1, 'session')
    scheduler.profile_export_error('role', 'character_profile_unsupported_value')
    scheduler.clear_profile_export_error('role')
    assert not scheduler.profile_export_error_pending('role')
    scheduler.failure('role', 'profile', 1, 'session', ValueError('chat_sync_network_unavailable'), selector=True)
    assert scheduler.channel_status('role')['profile']['lastError'] == 'chat_sync_network_unavailable'
    assert scheduler.last_error('role') == 'chat_sync_network_unavailable'


@pytest.mark.parametrize('failure_recorded', [False, True])
def test_retrying_a_failed_model_waits_for_a_new_successful_receipt(tmp_path, failure_recorded):
    path = tmp_path / 'scheduler.db'
    clock = [1000]
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0])
    scheduler.claim('role', 'model', 1, 'session')
    scheduler.success('role', 'model')
    scheduler.claim('role', 'pull', 1, 'session')
    scheduler.success('role', 'pull')
    if failure_recorded:
        scheduler.failure('role', 'model', 1, 'session', ValueError('private model error'))
    with closing(scheduler._connect()) as conn, conn:
        conn.execute('UPDATE scheduler_device SET origin_retry_at=9000')
    scheduler.retry_model('role')
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0])
    assert scheduler.channel_status('role')['model'] == {
        'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
    }
    assert scheduler.channel_status('role')['pull']['lastSuccessAt'] == 1000
    assert not scheduler.ready('role', 'model', 1, 'session')
    clock[0] = 9000
    assert scheduler.ready('role', 'model', 1, 'session')


# The scheduler_device shape every released version created before its unused
# columns were dropped from new databases; wake_at had no default there.
EARLIER_DEVICE_TABLE = """
    CREATE TABLE scheduler_device (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        last_body_attempt INTEGER, origin_retry_at INTEGER NOT NULL,
        wake_at INTEGER NOT NULL, last_domain TEXT,
        body_at INTEGER NOT NULL DEFAULT 0)
"""


@pytest.mark.parametrize("earlier", [None, "empty", "far_wake"])
def test_scheduler_opens_fresh_and_earlier_device_tables(tmp_path, earlier):
    """New databases omit unread columns; earlier tables still open and admit without a wake gate."""
    path = tmp_path / "scheduler.db"
    clock = [1000]
    scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    if earlier is not None:
        with closing(scheduler._connect()) as conn, conn:
            conn.execute("DROP TABLE scheduler_device")
            conn.execute(EARLIER_DEVICE_TABLE)
            if earlier == "far_wake":
                # A clock moved backwards leaves wake_at in the future; it no longer blocks admission.
                conn.execute("INSERT INTO scheduler_device VALUES (1,900,0,999999999,'retired-domain',777)")
        scheduler = ChatSyncScheduler(path, clock=lambda: clock[0], uniform=lambda *_: 0)
    with closing(scheduler._connect()) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(scheduler_device)")]
        assert [tuple(row) for row in conn.execute("SELECT singleton, origin_retry_at FROM scheduler_device")] == [(1, 0)]
    if earlier is None:
        assert columns == ["singleton", "origin_retry_at", "wake_at"]
    else:
        assert columns == ["singleton", "last_body_attempt", "origin_retry_at", "wake_at", "last_domain", "body_at"]
    assert scheduler.origin_ready()
    assert scheduler.claim("a", "pull", 1, "session")
    scheduler.failure("a", "pull", 1, "session", ChatSyncServiceError(429, 240_000))
    assert not scheduler.origin_ready()
    assert scheduler.next_wake_at() == 241_000
    clock[0] = 241_000
    assert scheduler.origin_ready()
    assert scheduler.ready("b", "profile", 1, "session")
