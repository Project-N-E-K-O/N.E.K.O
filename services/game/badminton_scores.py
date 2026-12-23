# -*- coding: utf-8 -*-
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

"""Badminton leaderboard domain service: SQLite persistence, ranking, and
anti-tamper score-session reservation/dedup.
"""

import asyncio
from contextlib import closing
import math
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict

from .common import _coerce_payload_bool, _normalize_short_text, logger

_UNSET = object()

_BADMINTON_SCORE_SESSION_TTL_SECONDS = 10 * 60
_BADMINTON_SCORING_MODES = {"duel"}
_BADMINTON_GAME_TYPES = {"badminton"}
_BADMINTON_SHOT_TYPE_ALIASES = {
    "line_in": "line_in",
    "net_touch": "net_touch",
    "zone_in": "zone_in",
    "out": "out",
    "net": "net",
}
_BADMINTON_PX_PER_METER = 12.0 * 3.28084

_badminton_recent_score_sessions: Dict[tuple[str, str], dict] = {}
_BADMINTON_SCORES_DB_PATH: Path | None = None
_BADMINTON_MIGRATION_LOCK = threading.Lock()
_BADMINTON_SESSION_LOCK = threading.RLock()
_BADMINTON_SCHEMA_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("mode", "TEXT NOT NULL DEFAULT 'spectator'"),
    ("line_in_count", "INTEGER NOT NULL DEFAULT 0"),
    ("net_touch_count", "INTEGER NOT NULL DEFAULT 0"),
    ("zone_in_count", "INTEGER NOT NULL DEFAULT 0"),
)

# Existing installs created this DB next to the former main_routers/game_router.py,
# i.e. in main_routers/ -- keep the legacy lookup anchored there.
_BADMINTON_LEGACY_SCORES_DB_PATH = (
    Path(__file__).resolve().parents[2] / "main_routers" / "badminton_scores.db"
)


def _default_config_manager() -> Any:
    """Resolve the default ConfigManager at L1 when callers do not inject one."""
    from utils.config_manager import get_config_manager

    return get_config_manager()


def _is_badminton_game_type(game_type: Any) -> bool:
    """Return True when game_type refers to the badminton minigame."""
    return str(game_type or "").strip().lower() in _BADMINTON_GAME_TYPES


def _normalize_badminton_mode(value: Any) -> str:
    """Normalize badminton mode, mapping removed/unknown modes to spectator."""
    mode = str(value or "").strip().lower()
    # shooter/timed/time_attack/HORSE modes were removed; unknown modes fall back to spectator.
    return mode if mode in {"spectator", "duel"} else "spectator"


def _is_badminton_scoring_mode(value: Any) -> bool:
    """Return True when the normalized badminton mode is eligible for leaderboard scoring."""
    return _normalize_badminton_mode(value) in _BADMINTON_SCORING_MODES


def _normalize_badminton_non_negative_int(
    value: Any,
    *,
    default: int = 0,
    max_value: int = 999999,
) -> int:
    """Normalize a numeric payload field into a clamped non-negative int."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float(default)
    if not math.isfinite(number):
        number = float(default)
    return max(0, min(int(number), int(max_value)))


def _normalize_badminton_distance(
    value: Any,
    *,
    default: float = 0.0,
    max_value: float = 10000.0,
) -> float:
    """Normalize a distance payload field into a clamped non-negative float."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float(default)
    if not math.isfinite(number):
        number = float(default)
    return max(0.0, min(number, float(max_value)))


def _format_badminton_distance_meters(distance_px: float) -> str:
    """Convert pixel distance into a one-decimal meter string."""
    return f"{distance_px / _BADMINTON_PX_PER_METER:.1f}"


def _score_db_game_slug(game_type: Any = "badminton") -> str:
    """Return the fixed DB slug owned by the badminton leaderboard store."""
    # This backend layer owns only badminton scores; other game types must not
    # share this leaderboard implicitly.
    return "badminton"


def _get_badminton_scores_db_path(
    game_type: Any = "badminton",
    *,
    db_path_override: Any = _UNSET,
    config_manager_getter: Callable[[], Any] | None = None,
) -> Path:
    """Resolve the runtime SQLite database path for badminton scores."""
    override = _BADMINTON_SCORES_DB_PATH if db_path_override is _UNSET else db_path_override
    if override is not None:
        return Path(override)
    getter = _default_config_manager if config_manager_getter is None else config_manager_getter
    try:
        base_dir = Path(getter().app_docs_dir)
    except Exception:
        base_dir = Path.cwd()
    return base_dir / "state" / "game_scores" / f"{_score_db_game_slug(game_type)}_scores.db"


def _prepare_badminton_scores_db_path(
    game_type: Any = "badminton",
    *,
    db_path_override: Any = _UNSET,
    legacy_db_path: Path | None = None,
    config_manager_getter: Callable[[], Any] | None = None,
    migration_flag_holder: Any = None,
    get_db_path_fn: Callable[[Any], Path] | None = None,
    log: Any = None,
) -> Path:
    """Ensure the runtime score DB directory exists and migrate a legacy DB once."""
    active_logger = logger if log is None else log
    slug = _score_db_game_slug(game_type)
    override = _BADMINTON_SCORES_DB_PATH if db_path_override is _UNSET else db_path_override
    if get_db_path_fn is not None:
        db_path = Path(get_db_path_fn(slug))
    else:
        db_path = _get_badminton_scores_db_path(
            slug,
            db_path_override=override,
            config_manager_getter=config_manager_getter,
        )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    holder = _prepare_badminton_scores_db_path if migration_flag_holder is None else migration_flag_holder
    legacy_path = _BADMINTON_LEGACY_SCORES_DB_PATH if legacy_db_path is None else Path(legacy_db_path)
    if slug == "badminton":
        with _BADMINTON_MIGRATION_LOCK:
            migration_attempted = bool(getattr(holder, "_migration_attempted", False))
            if (
                override is None
                and not migration_attempted
                and not db_path.exists()
                and legacy_path.exists()
            ):
                try:
                    shutil.copy2(legacy_path, db_path)
                    active_logger.info(
                        "🏸 已迁移羽毛球排行榜 DB: %s -> %s",
                        legacy_path,
                        db_path,
                    )
                except Exception as exc:
                    active_logger.warning(
                        "🏸 羽毛球排行榜 DB 迁移失败，将使用新 runtime DB: %s",
                        exc,
                    )
            setattr(holder, "_migration_attempted", True)
    return db_path


def _open_badminton_scores_db(
    game_type: Any = "badminton",
    *,
    db_path_override: Any = _UNSET,
    legacy_db_path: Path | None = None,
    config_manager_getter: Callable[[], Any] | None = None,
    migration_flag_holder: Any = None,
    prepare_db_path_fn: Callable[[Any], Path] | None = None,
    log: Any = None,
) -> sqlite3.Connection:
    """Open an autocommit SQLite connection to the prepared badminton scores DB."""
    if prepare_db_path_fn is not None:
        db_path = Path(prepare_db_path_fn(game_type))
    else:
        db_path = _prepare_badminton_scores_db_path(
            game_type,
            db_path_override=db_path_override,
            legacy_db_path=legacy_db_path,
            config_manager_getter=config_manager_getter,
            migration_flag_holder=migration_flag_holder,
            log=log,
        )
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _badminton_table_columns(conn: sqlite3.Connection) -> set[str]:
    """Return the current set of column names on ``badminton_scores``."""
    return {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(badminton_scores)").fetchall()
    }


def _ensure_badminton_scores_schema(conn: sqlite3.Connection) -> None:
    """Create or migrate the ``badminton_scores`` table and score index."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS badminton_scores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            lanlan_name TEXT NOT NULL DEFAULT '',
            score INTEGER NOT NULL,
            streak INTEGER NOT NULL,
            max_distance_px REAL NOT NULL,
            line_in_count INTEGER NOT NULL DEFAULT 0,
            net_touch_count INTEGER NOT NULL DEFAULT 0,
            zone_in_count INTEGER NOT NULL DEFAULT 0,
            mode TEXT NOT NULL DEFAULT 'spectator',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    badminton_columns = _badminton_table_columns(conn)
    missing_columns = [
        (column_name, column_definition)
        for column_name, column_definition in _BADMINTON_SCHEMA_MIGRATION_COLUMNS
        if column_name not in badminton_columns
    ]
    if missing_columns:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current_columns = _badminton_table_columns(conn)
                for column_name, column_definition in _BADMINTON_SCHEMA_MIGRATION_COLUMNS:
                    if column_name not in current_columns:
                        conn.execute(
                            f"ALTER TABLE badminton_scores ADD COLUMN {column_name} {column_definition}"
                        )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        else:
            for column_name, column_definition in missing_columns:
                conn.execute(
                    f"ALTER TABLE badminton_scores ADD COLUMN {column_name} {column_definition}"
                )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_bd_scores_score ON badminton_scores(score DESC)"
    )


def _badminton_score_rows(
    conn: sqlite3.Connection,
    limit: int | None = None,
    offset: int = 0,
) -> list[sqlite3.Row]:
    """Fetch ordered leaderboard rows, optionally paginated."""
    if limit is not None:
        clean_limit = _normalize_badminton_non_negative_int(limit, default=10, max_value=100)
        clean_offset = _normalize_badminton_non_negative_int(offset, default=0, max_value=100000)
        return conn.execute(
            """
            SELECT
                id, session_id, lanlan_name, score, streak, max_distance_px,
                line_in_count, net_touch_count, zone_in_count, mode, created_at
            FROM badminton_scores
            ORDER BY score DESC, streak DESC, max_distance_px DESC, created_at ASC, id ASC
            LIMIT ? OFFSET ?
            """,
            (clean_limit, clean_offset),
        ).fetchall()
    return conn.execute(
        """
        SELECT
            id, session_id, lanlan_name, score, streak, max_distance_px,
            line_in_count, net_touch_count, zone_in_count, mode, created_at
        FROM badminton_scores
        ORDER BY score DESC, streak DESC, max_distance_px DESC, created_at ASC, id ASC
        """,
    ).fetchall()


def _badminton_rank_for_row(conn: sqlite3.Connection, row: sqlite3.Row) -> int:
    """Compute the 1-based deterministic rank for a given score row."""
    rank_row = conn.execute(
        """
        SELECT COUNT(*) + 1 AS rank
        FROM badminton_scores
        WHERE
            score > ?
            OR (score = ? AND streak > ?)
            OR (score = ? AND streak = ? AND max_distance_px > ?)
            OR (score = ? AND streak = ? AND max_distance_px = ? AND created_at < ?)
            OR (score = ? AND streak = ? AND max_distance_px = ? AND created_at = ? AND id < ?)
        """,
        (
            row["score"],
            row["score"], row["streak"],
            row["score"], row["streak"], row["max_distance_px"],
            row["score"], row["streak"], row["max_distance_px"], row["created_at"],
            row["score"], row["streak"], row["max_distance_px"], row["created_at"], row["id"],
        ),
    ).fetchone()
    return _normalize_badminton_non_negative_int(rank_row["rank"] if rank_row else 1, default=1)


def _badminton_row_to_public_dict(row: sqlite3.Row, rank: int) -> dict:
    """Serialize a score row into the public leaderboard entry shape."""
    created_at = str(row["created_at"] or "")
    distance_px = _normalize_badminton_distance(row["max_distance_px"], default=0.0)
    return {
        "rank": rank,
        "name": _normalize_short_text(row["lanlan_name"], max_chars=80),
        "score": _normalize_badminton_non_negative_int(row["score"]),
        "streak": _normalize_badminton_non_negative_int(row["streak"]),
        "max_distance_m": _format_badminton_distance_meters(distance_px),
        "mode": _normalize_badminton_mode(row["mode"]),
        "date": created_at[:10],
    }


def _badminton_player_identity(character_name: str, session_id: str) -> tuple[str, str]:
    """Normalize player name and session id into a bounded lookup pair."""
    clean_name = _normalize_short_text(character_name, max_chars=80)
    clean_session = _normalize_short_text(session_id, max_chars=120)
    return clean_name, clean_session


def _badminton_score_totals_from_data(data: Any) -> dict | None:
    """Extract canonical score/streak/distance totals from a payload dict."""
    if not isinstance(data, dict):
        return None

    score_value = None
    for key in ("score", "totalScore", "total_score", "player"):
        if key in data:
            score_value = data.get(key)
            break
    if score_value is None:
        return None

    streak_value = 0
    for key in ("streak", "best_streak", "bestStreak", "final_streak", "finalStreak"):
        if key in data:
            streak_value = data.get(key)
            break

    distance_value = 0.0
    for key in ("max_distance_px", "maxDistancePx", "max_distance", "maxDistance", "final_distance", "finalDistance"):
        if key in data:
            distance_value = data.get(key)
            break

    return {
        "score": _normalize_badminton_non_negative_int(score_value),
        "streak": _normalize_badminton_non_negative_int(streak_value),
        "max_distance_px": _normalize_badminton_distance(distance_value),
    }


def _badminton_score_totals_match_submission(data: dict, expected: Any) -> bool:
    """Verify submitted score totals match the server-remembered round totals."""
    if not isinstance(expected, dict):
        return True
    actual = _badminton_score_totals_from_data(data)
    if not actual:
        return False
    return (
        actual["score"] == _normalize_badminton_non_negative_int(expected.get("score"))
        and actual["streak"] == _normalize_badminton_non_negative_int(expected.get("streak"))
        and math.isclose(
            actual["max_distance_px"],
            _normalize_badminton_distance(expected.get("max_distance_px")),
            rel_tol=0.0,
            abs_tol=0.001,
        )
    )


def _prune_badminton_score_sessions(now: float | None = None) -> None:
    """Remove expired entries from the in-memory score-session cache."""
    current = time.time() if now is None else now
    with _BADMINTON_SESSION_LOCK:
        for key, meta in list(_badminton_recent_score_sessions.items()):
            if float(meta.get("expires_at") or 0.0) <= current:
                _badminton_recent_score_sessions.pop(key, None)


def _remember_badminton_score_session(
    character_name: str,
    session_id: str,
    mode: Any,
    score_totals: dict | None = None,
) -> None:
    """Authorize a completed scoring session for one leaderboard submission."""
    clean_mode = _normalize_badminton_mode(mode)
    if not _is_badminton_scoring_mode(clean_mode):
        return
    clean_name, clean_session = _badminton_player_identity(character_name, session_id)
    if not clean_name or not clean_session:
        return
    clean_totals = _badminton_score_totals_from_data(score_totals)
    with _BADMINTON_SESSION_LOCK:
        _prune_badminton_score_sessions()
        meta: Dict[str, Any] = {
            "mode": clean_mode,
            "expires_at": time.time() + _BADMINTON_SCORE_SESSION_TTL_SECONDS,
        }
        if clean_totals:
            meta["score_totals"] = clean_totals
        _badminton_recent_score_sessions[(clean_name, clean_session)] = meta


def _badminton_end_payload_completed_round(data: dict) -> bool:
    """Return True when a game-end payload indicates a completed round."""
    if _coerce_payload_bool(data.get("round_completed")) is True:
        return True
    if _coerce_payload_bool(data.get("roundCompleted")) is True:
        return True
    current_state = data.get("currentState")
    if isinstance(current_state, dict):
        if _normalize_short_text(current_state.get("state"), max_chars=40) == "game_over":
            return True
        if _coerce_payload_bool(current_state.get("round_completed")) is True:
            return True
        if _coerce_payload_bool(current_state.get("roundCompleted")) is True:
            return True
    return False


def _badminton_score_session_key_from_payload(data: dict) -> tuple[str, str, str] | None:
    """Extract ``(character_name, session_id, mode)`` for an eligible scoring payload."""
    session_id = _normalize_short_text(data.get("session_id"), max_chars=120)
    character_name = _normalize_short_text(data.get("lanlan_name"), max_chars=80)
    if not session_id or not character_name:
        return None
    mode = _normalize_badminton_mode(data.get("mode"))
    if not _is_badminton_scoring_mode(mode):
        return None
    return character_name, session_id, mode


def _badminton_score_submission_allowed(data: dict, *, reserve: bool = False) -> bool:
    """Check whether a score submission matches an active unreserved score session."""
    session_key = _badminton_score_session_key_from_payload(data)
    if not session_key:
        return False
    character_name, session_id, mode = session_key
    key = (character_name, session_id)
    with _BADMINTON_SESSION_LOCK:
        _prune_badminton_score_sessions()
        meta = _badminton_recent_score_sessions.get(key)
        if not (meta and meta.get("mode") == mode):
            return False
        if not _badminton_score_totals_match_submission(data, meta.get("score_totals")):
            return False
        if meta.get("reserved") is True:
            return False
        if reserve:
            meta["reserved"] = True
        return True


def _badminton_score_data_for_insert(data: dict) -> dict:
    """Overlay server-trusted round totals onto submission data before insert."""
    session_key = _badminton_score_session_key_from_payload(data)
    if not session_key:
        return data
    character_name, session_id, mode = session_key
    with _BADMINTON_SESSION_LOCK:
        meta = _badminton_recent_score_sessions.get((character_name, session_id))
        raw_totals = meta.get("score_totals") if isinstance(meta, dict) else None
        totals = dict(raw_totals) if isinstance(raw_totals, dict) else None
    if totals is None:
        return data
    insert_data = dict(data)
    insert_data.update({
        "score": _normalize_badminton_non_negative_int(totals.get("score")),
        "streak": _normalize_badminton_non_negative_int(totals.get("streak")),
        "max_distance_px": _normalize_badminton_distance(totals.get("max_distance_px")),
        "mode": mode,
    })
    return insert_data


def _release_badminton_score_session_reservation(data: dict) -> None:
    """Release a pending submission reservation after an insert failure."""
    session_key = _badminton_score_session_key_from_payload(data)
    if not session_key:
        return
    character_name, session_id, _mode = session_key
    with _BADMINTON_SESSION_LOCK:
        meta = _badminton_recent_score_sessions.get((character_name, session_id))
        if meta:
            meta.pop("reserved", None)


def _consume_badminton_score_session(data: dict) -> None:
    """Remove a score session after its score has been persisted."""
    session_key = _badminton_score_session_key_from_payload(data)
    if not session_key:
        return
    character_name, session_id, _mode = session_key
    with _BADMINTON_SESSION_LOCK:
        _badminton_recent_score_sessions.pop((character_name, session_id), None)


def _badminton_leaderboard_total_players(conn: sqlite3.Connection) -> int:
    """Count distinct players present in the leaderboard table."""
    row = conn.execute(
        """
        SELECT COUNT(DISTINCT CASE
            WHEN TRIM(lanlan_name) <> '' THEN lanlan_name
            ELSE session_id
        END) AS total_players
        FROM badminton_scores
        """
    ).fetchone()
    if not row:
        return 0
    return _normalize_badminton_non_negative_int(row["total_players"], default=0)


def _badminton_leaderboard_total_scores(conn: sqlite3.Connection) -> int:
    """Count total recorded score rows in the leaderboard table."""
    row = conn.execute("SELECT COUNT(*) AS total_scores FROM badminton_scores").fetchone()
    if not row:
        return 0
    return _normalize_badminton_non_negative_int(row["total_scores"], default=0)


def _badminton_personal_best(
    conn: sqlite3.Connection,
    character_name: str,
    session_id: str,
) -> dict | None:
    """Return the player's top-ranked score entry, or None when unrecorded."""
    clean_name, clean_session = _badminton_player_identity(character_name, session_id)
    if not clean_name and not clean_session:
        return None
    if clean_name:
        row = conn.execute(
            """
            SELECT
                id, session_id, lanlan_name, score, streak, max_distance_px,
                line_in_count, net_touch_count, zone_in_count, mode, created_at
            FROM badminton_scores
            WHERE lanlan_name = ?
            ORDER BY score DESC, streak DESC, max_distance_px DESC, created_at ASC, id ASC
            LIMIT 1
            """,
            (clean_name,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT
                id, session_id, lanlan_name, score, streak, max_distance_px,
                line_in_count, net_touch_count, zone_in_count, mode, created_at
            FROM badminton_scores
            WHERE session_id = ?
            ORDER BY score DESC, streak DESC, max_distance_px DESC, created_at ASC, id ASC
            LIMIT 1
            """,
            (clean_session,),
        ).fetchone()
    if not row:
        return None
    return {
        "rank": _badminton_rank_for_row(conn, row),
        "score": _normalize_badminton_non_negative_int(row["score"]),
    }


def _badminton_insert_score(
    data: dict,
    *,
    game_type: Any = "badminton",
    open_db_fn: Callable[[Any], sqlite3.Connection] | None = None,
) -> tuple[int, int, bool]:
    """Insert a score atomically and return ``(rank, total_players, is_personal_best)``."""
    session_id = _normalize_short_text(data.get("session_id"), max_chars=120)
    character_name = _normalize_short_text(data.get("lanlan_name"), max_chars=80)
    if not session_id:
        session_id = f"badminton-{uuid.uuid4().hex}"
    score = _normalize_badminton_non_negative_int(data.get("score"))
    streak = _normalize_badminton_non_negative_int(data.get("streak"))
    max_distance_px = _normalize_badminton_distance(data.get("max_distance_px"))
    line_in_count = _normalize_badminton_non_negative_int(data.get("line_in_count"))
    net_touch_count = _normalize_badminton_non_negative_int(data.get("net_touch_count"))
    zone_in_count = _normalize_badminton_non_negative_int(data.get("zone_in_count"))
    mode = _normalize_badminton_mode(data.get("mode"))
    opener = _open_badminton_scores_db if open_db_fn is None else open_db_fn
    with closing(opener(game_type)) as conn:
        _ensure_badminton_scores_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                """
                INSERT INTO badminton_scores (
                    session_id, lanlan_name, score, streak, max_distance_px,
                    line_in_count, net_touch_count, zone_in_count, mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    character_name,
                    score,
                    streak,
                    max_distance_px,
                    line_in_count,
                    net_touch_count,
                    zone_in_count,
                    mode,
                ),
            )
            inserted_id = cursor.lastrowid
            inserted_row = conn.execute(
                """
                SELECT
                    id, session_id, lanlan_name, score, streak, max_distance_px,
                    line_in_count, net_touch_count, zone_in_count, mode, created_at
                FROM badminton_scores
                WHERE id = ?
                """,
                (inserted_id,),
            ).fetchone()
            if not inserted_row:
                raise RuntimeError("badminton_score_insert_missing")
            rank = _badminton_rank_for_row(conn, inserted_row)
            inserted_score = _normalize_badminton_non_negative_int(inserted_row["score"])
            total_players = _badminton_leaderboard_total_players(conn)
            personal_best = _badminton_personal_best(conn, character_name, session_id)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    is_pb = (
        personal_best is not None
        and personal_best.get("rank") == rank
        and personal_best.get("score") == inserted_score
    )
    return rank, total_players, is_pb


def get_badminton_leaderboard(
    game_type: str,
    *,
    session_id: str = "",
    character_name: str = "",
    limit: int = 10,
    offset: int = 0,
    open_db_fn: Callable[[Any], sqlite3.Connection] | None = None,
) -> dict[str, Any]:
    """Query the paginated badminton leaderboard synchronously."""
    clean_limit = _normalize_badminton_non_negative_int(limit, default=10, max_value=100)
    clean_offset = _normalize_badminton_non_negative_int(offset, default=0, max_value=100000)
    if not _is_badminton_game_type(game_type):
        return {
            "ok": True,
            "top": [],
            "total_players": 0,
            "total_scores": 0,
            "limit": clean_limit,
            "offset": clean_offset,
            "has_more": False,
            "your_best": None,
        }
    opener = _open_badminton_scores_db if open_db_fn is None else open_db_fn
    with closing(opener(game_type)) as conn:
        _ensure_badminton_scores_schema(conn)
        started_tx = not conn.in_transaction
        if started_tx:
            conn.execute("BEGIN DEFERRED")
        try:
            rows = _badminton_score_rows(conn, limit=clean_limit, offset=clean_offset)
            total_players = _badminton_leaderboard_total_players(conn)
            total_scores = _badminton_leaderboard_total_scores(conn)
            top = [_badminton_row_to_public_dict(row, _badminton_rank_for_row(conn, row)) for row in rows]
            your_best = _badminton_personal_best(conn, character_name, session_id)
        finally:
            if started_tx and conn.in_transaction:
                conn.rollback()
    return {
        "ok": True,
        "top": top,
        "total_players": total_players,
        "total_scores": total_scores,
        "limit": clean_limit,
        "offset": clean_offset,
        "has_more": clean_offset + len(top) < total_scores,
        "your_best": your_best,
    }


async def aget_badminton_leaderboard(
    game_type: str,
    *,
    session_id: str = "",
    character_name: str = "",
    limit: int = 10,
    offset: int = 0,
    open_db_fn: Callable[[Any], sqlite3.Connection] | None = None,
) -> dict[str, Any]:
    """Query the paginated badminton leaderboard without blocking the event loop."""
    clean_limit = _normalize_badminton_non_negative_int(limit, default=10, max_value=100)
    clean_offset = _normalize_badminton_non_negative_int(offset, default=0, max_value=100000)
    if not _is_badminton_game_type(game_type):
        return {
            "ok": True,
            "top": [],
            "total_players": 0,
            "total_scores": 0,
            "limit": clean_limit,
            "offset": clean_offset,
            "has_more": False,
            "your_best": None,
        }
    return await asyncio.to_thread(
        get_badminton_leaderboard,
        game_type,
        session_id=session_id,
        character_name=character_name,
        limit=clean_limit,
        offset=clean_offset,
        open_db_fn=open_db_fn,
    )


def _persist_reserved_badminton_score(
    data: dict[str, Any],
    insert_data: dict[str, Any],
    *,
    game_type: str,
    inserter: Callable[..., tuple[int, int, bool]],
    worker_state: dict[str, bool] | None = None,
) -> tuple[int, int, bool]:
    """Persist a reserved score and atomically consume or release its reservation."""
    if worker_state is not None:
        with _BADMINTON_SESSION_LOCK:
            if worker_state.get("aborted"):
                return 0, 0, False
            worker_state["started"] = True
    try:
        result = inserter(insert_data, game_type=game_type)
    except BaseException:
        _release_badminton_score_session_reservation(data)
        raise
    _consume_badminton_score_session(data)
    return result


def submit_badminton_score(
    game_type: str,
    data: dict[str, Any],
    *,
    insert_score_fn: Callable[..., tuple[int, int, bool]] | None = None,
) -> dict[str, Any]:
    """Validate, reserve, persist, and consume a badminton score submission synchronously."""
    if not _is_badminton_game_type(game_type):
        return {"ok": False, "reason": f"暂不支持 {game_type} 的排行榜"}
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}
    if not _badminton_score_submission_allowed(data, reserve=True):
        return {"ok": False, "reason": "invalid_session"}
    insert_data = _badminton_score_data_for_insert(data)
    inserter = _badminton_insert_score if insert_score_fn is None else insert_score_fn
    rank, total_players, is_personal_best = _persist_reserved_badminton_score(
        data,
        insert_data,
        game_type=game_type,
        inserter=inserter,
    )
    return {
        "ok": True,
        "rank": rank,
        "total_players": total_players,
        "is_personal_best": is_personal_best,
    }


async def asubmit_badminton_score(
    game_type: str,
    data: dict[str, Any],
    *,
    insert_score_fn: Callable[..., tuple[int, int, bool]] | None = None,
) -> dict[str, Any]:
    """Validate, reserve, persist off-loop, and consume a badminton score submission."""
    if not _is_badminton_game_type(game_type):
        return {"ok": False, "reason": f"暂不支持 {game_type} 的排行榜"}
    if not isinstance(data, dict) or not data:
        return {"ok": False, "reason": "invalid_body"}
    # Reserve synchronously on the event loop before yielding to the worker thread
    # so concurrent duplicate submissions are rejected immediately. Coordinate with
    # the worker via ``worker_state`` under ``_BADMINTON_SESSION_LOCK`` so:
    # - if cancelled before the worker starts, the reservation is released and the
    #   queued worker becomes a no-op if it later runs;
    # - if cancelled after the worker starts, the worker owns the final consume or
    #   release step so concurrent retries cannot double-insert mid-flight.
    if not _badminton_score_submission_allowed(data, reserve=True):
        return {"ok": False, "reason": "invalid_session"}
    insert_data = _badminton_score_data_for_insert(data)
    inserter = _badminton_insert_score if insert_score_fn is None else insert_score_fn
    worker_state = {"started": False, "aborted": False}
    try:
        rank, total_players, is_personal_best = await asyncio.to_thread(
            _persist_reserved_badminton_score,
            data,
            insert_data,
            game_type=game_type,
            inserter=inserter,
            worker_state=worker_state,
        )
    except BaseException:
        with _BADMINTON_SESSION_LOCK:
            if not worker_state["started"]:
                worker_state["aborted"] = True
                _release_badminton_score_session_reservation(data)
        raise
    return {
        "ok": True,
        "rank": rank,
        "total_players": total_players,
        "is_personal_best": is_personal_best,
    }
