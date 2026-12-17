"""Privacy and retention tests for local_server/telemetry_server/server.py."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

_SRV_DIR = Path(__file__).resolve().parents[2] / "local_server" / "telemetry_server"


@pytest.fixture(autouse=True)
def _restore_uvicorn_access_logger():
    access_logger = logging.getLogger("uvicorn.access")
    orig_handlers = list(access_logger.handlers)
    orig_propagate = access_logger.propagate
    orig_disabled = access_logger.disabled
    try:
        yield
    finally:
        access_logger.handlers = list(orig_handlers)
        access_logger.propagate = orig_propagate
        access_logger.disabled = orig_disabled


def _load_telemetry_server(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "telemetry.db"
    monkeypatch.setenv("TELEMETRY_DB_PATH", str(db_path))
    monkeypatch.setenv("TELEMETRY_ADMIN_TOKEN", "admin-secret-token")
    watched_names = ("server", "models", "security", "storage", "telemetry_server_mod")
    saved_modules = {name: sys.modules.pop(name, None) for name in watched_names}
    saved_sys_path = list(sys.path)
    if str(_SRV_DIR) not in sys.path:
        sys.path.insert(0, str(_SRV_DIR))
    try:
        spec = importlib.util.spec_from_file_location("telemetry_server_mod", _SRV_DIR / "server.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["telemetry_server_mod"] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved_sys_path
        for name in watched_names:
            sys.modules.pop(name, None)
            if saved_modules[name] is not None:
                sys.modules[name] = saved_modules[name]


def test_admin_auth_rejects_query_token_and_accepts_bearer_header(tmp_path, monkeypatch):
    srv = _load_telemetry_server(tmp_path, monkeypatch)
    with TestClient(srv.app) as client:
        res_query = client.get("/api/v1/admin/stats?token=admin-secret-token")
        assert res_query.status_code == 401

        res_header = client.get(
            "/api/v1/admin/stats",
            headers={"Authorization": "Bearer admin-secret-token"},
        )
        assert res_header.status_code == 200


def test_admin_canonical_denylist_requires_json_body_and_redacts_payload(tmp_path, monkeypatch):
    srv = _load_telemetry_server(tmp_path, monkeypatch)
    with TestClient(srv.app) as client:
        headers = {"Authorization": "Bearer admin-secret-token"}

        # Unauthenticated requests still fail with 401 before query validation.
        res_unauth = client.post(
            "/api/v1/admin/canonical/denylist?steam_user_id=76561198000000001",
        )
        assert res_unauth.status_code == 401

        # Query-param only must be rejected with 400 before body validation.
        res_query_only = client.post(
            "/api/v1/admin/canonical/denylist?steam_user_id=76561198000000001",
            headers=headers,
        )
        assert res_query_only.status_code == 400

        # Missing body without query param still triggers 422 Pydantic validation.
        res_missing_body = client.post(
            "/api/v1/admin/canonical/denylist",
            headers=headers,
        )
        assert res_missing_body.status_code == 422

        # Both query param and body must be rejected to prevent URL Steam64 leaks.
        res_both = client.post(
            "/api/v1/admin/canonical/denylist?steam_user_id=76561198000000001",
            headers=headers,
            json={"steam_user_id": "76561198000000001"},
        )
        assert res_both.status_code == 400

        # Valid JSON body succeeds.
        res_ok = client.post(
            "/api/v1/admin/canonical/denylist",
            headers=headers,
            json={"steam_user_id": "76561198000000001"},
        )
        assert res_ok.status_code == 200
        assert res_ok.json() == {"denylisted": "76561198000000001"}


def test_startup_disables_uvicorn_access_and_main_sets_access_log_false(tmp_path, monkeypatch):
    srv = _load_telemetry_server(tmp_path, monkeypatch)
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers = [logging.NullHandler()]
    access_logger.propagate = True
    access_logger.disabled = False

    with TestClient(srv.app):
        assert access_logger.handlers == []
        assert access_logger.propagate is False
        assert access_logger.disabled is True

    server_src = (_SRV_DIR / "server.py").read_text(encoding="utf-8")
    assert "access_log=False" in server_src


@pytest.mark.asyncio
async def test_periodic_prune_runs_storage_prune_off_loop(tmp_path, monkeypatch):
    srv = _load_telemetry_server(tmp_path, monkeypatch)
    monkeypatch.setenv("TELEMETRY_RETENTION_DAYS", "10")  # clamped to >= 30

    prune_events_mock = MagicMock(return_value=2)
    prune_instruments_mock = MagicMock(return_value=3)
    monkeypatch.setattr(srv.storage, "prune_old_events", prune_events_mock)
    monkeypatch.setattr(srv.storage, "prune_old_instruments", prune_instruments_mock)

    sleep_calls = 0

    async def fake_sleep(_seconds):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(srv.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await srv._periodic_prune()

    prune_events_mock.assert_called_once_with(max_days=30)
    prune_instruments_mock.assert_called_once_with(max_days=30)


def test_prune_old_events_respects_edge_build_cursor_and_seen_batches_window(
    tmp_path, monkeypatch
):
    srv = _load_telemetry_server(tmp_path, monkeypatch)
    store = srv.storage
    store.store_event(
        device_id="dev-cursor-12345678",
        app_version="1.0.0",
        payload_json=json.dumps({"steam_user_id": "76561198000000009"}),
        daily_stats={},
        batch_id="batch-recent-within-window",
        steam_user_id="76561198000000009",
    )

    expired_date = (date.today() - timedelta(days=200)).isoformat()
    within_stats_window_date = (date.today() - timedelta(days=45)).isoformat() + "T00:00:00.000+08:00"
    past_stats_window_date = (date.today() - timedelta(days=120)).isoformat() + "T00:00:00.000+08:00"

    conn = store._get_conn()
    conn.execute("UPDATE events SET event_date = ?", (expired_date,))
    conn.execute(
        "UPDATE seen_batches SET received_at = ? WHERE batch_id = ?",
        (within_stats_window_date, "batch-recent-within-window"),
    )
    conn.execute(
        "INSERT INTO seen_batches (batch_id, received_at) VALUES (?, ?)",
        ("batch-expired-outside-window", past_stats_window_date),
    )
    conn.commit()

    # Cursor missing: treat all events as unbackfilled and preserve them.
    conn.execute("DELETE FROM edge_build_cursor")
    conn.commit()
    assert store.prune_old_events(max_days=30) == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1

    # Cursor at 0: unbackfilled expired events must still be preserved.
    conn.execute("INSERT INTO edge_build_cursor (id, last_event_id) VALUES (1, 0)")
    conn.commit()
    assert store.prune_old_events(max_days=30) == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1

    # 45-day seen_batches marker is retained for the 90-day daily_stats acceptance window;
    # 120-day marker is pruned.
    remaining_batches = {
        r["batch_id"] for r in conn.execute("SELECT batch_id FROM seen_batches").fetchall()
    }
    assert remaining_batches == {"batch-recent-within-window"}

    # Once edges are built and cursor advances, the expired event is pruned and identity edge stays.
    assert store.build_all_pending_edges() == 1
    assert store.prune_old_events(max_days=30) == 1
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM device_steam_edges WHERE device_id = ? AND steam_user_id = ?",
            ("dev-cursor-12345678", "76561198000000009"),
        ).fetchone()[0]
        == 1
    )
