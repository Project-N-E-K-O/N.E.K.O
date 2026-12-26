#!/usr/bin/env python3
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

"""Local Visit Servers for N.E.K.O development (stand-alone FastAPI app).

A small, in-memory stand-in for the closed-source N.E.K.O. Servers visit
endpoints, so two isolated N.E.K.O instances on one machine can play a visit
against a local LiveKit (``livekit-server --dev``) instead of the community
Servers.  It implements the subset the client actually calls:

* ``GET  /api/users/me``                       -- OAuth-session validation
* ``GET  /api/visit/pubkeys``                  -- Ed25519 keys for identity tickets
* ``POST /api/visit/credentials``              -- host/guest tickets + LiveKit JWT
* ``GET  /api/visit/invites/{code}/preview``   -- read-only invitation preview
* ``POST /api/visit/rooms/{id}/cancel``        -- host cancels an invite/room
* ``POST /api/visit/rooms/pending/cancel``     -- startup cleanup of unfinished invites
* ``POST /api/visit/transcripts``, ``GET /api/visit/history``,
  ``GET /api/visit/details/{id}``, ``POST /api/visit/reports`` -- harmless local
  receipts so the client's background tasks do not log errors

It is a development tool, not a security boundary: identities are fixed by the
users file, rooms live only in memory, quota/ban/cross-region checks do not
exist, and the LiveKit room is never ended through the LiveKit API (the local
``--dev`` server creates rooms on demand and expires empty rooms itself).
Tickets are still signed with ``main_logic.visit.identity.mint_ticket`` and
verified by the production verifier, and LiveKit JWTs are real HS256 tokens,
so the client-side code paths are the same as in production.

Run::

    .venv/Scripts/python.exe scripts/local_visit_server.py --data-dir <dir>

See ``scripts/local_visit_server.md`` for the two-instance walkthrough.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Project imports initialize logging and print banners to stdout; keep stdout
# clean so ``--print-session-config`` can emit only its JSON document.
with contextlib.redirect_stdout(sys.stderr):
    from cryptography.hazmat.primitives import serialization  # noqa: E402
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
    from fastapi import FastAPI, Request  # noqa: E402
    from fastapi.responses import JSONResponse  # noqa: E402

    from main_logic.visit import identity  # noqa: E402

LOCAL_HOST = "127.0.0.1"
DEFAULT_PORT = 48990
DEFAULT_LIVEKIT_URL = "ws://127.0.0.1:7880"
# ``livekit-server --dev`` without explicit keys uses the development placeholder
# pair ``devkey`` / ``secret`` (livekit/livekit cmd/server/main.go).
DEFAULT_LIVEKIT_API_KEY = "devkey"
DEFAULT_LIVEKIT_API_SECRET = "secret"
DEFAULT_KID = "local1"
_LIVEKIT_PROBE_TIMEOUT_S = 2.0
# The LiveKit admin probe is loopback/local infrastructure; never use an HTTP proxy.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

VENDOR_TTL_S = 600
MAX_BATCH_CANCEL = 100
INVITE_TTL_S = 600
INVITE_EXPIRING_MARGIN_S = 60
PUBKEYS_TTL_S = 86400
# The published key window is refreshed on every /pubkeys call; tickets are
# short-lived (50 min max) so a rolling 30-day window always covers them.
KEY_WINDOW_BEFORE_S = 86400
KEY_WINDOW_AFTER_S = 30 * 86400

VISIT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
INVITE_CODE_RE = re.compile(r"^[A-Z2-7]{10}$")
VISIT_UID_RE = re.compile(r"^[0-9a-f]{24}$")
INVITE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

DEFAULT_KEY_FILENAME = "visit_ed25519_key.pem"
SERVER_SECRET_FILENAME = "server_secret.hex"
ACCOUNTS_FILENAME = "visit_accounts.json"
SEEN_VISITS_FILENAME = "visit_seen_rooms.json"
DATA_DIR_LOCK_FILENAME = ".visit_server.lock"
LIVEKIT_ROOM_PREFIX = "neko-visit-"


def _livekit_namespace_from_secret(secret: bytes) -> str:
    return hmac.new(
        secret, b"neko-local-visit-livekit-room", hashlib.sha256,
    ).hexdigest()[:24]


def _livekit_room_namespace(data_dir: Path) -> str:
    """A LiveKit room namespace derived from the persisted server secret.

    Two local Visit Servers that share one LiveKit instance (the guide runs
    parallel data dirs against ``--dev``) must not issue credentials for each
    other's media rooms.  The per-data-dir secret is saved with the server, so
    two machines using the same filesystem path still get different namespaces.
    Config-only unit tests without a VisitState fall back to the resolved path.
    """
    try:
        text = (Path(data_dir) / SERVER_SECRET_FILENAME).read_text(encoding="ascii").strip()
        secret = bytes.fromhex(text)
    except (OSError, ValueError):
        secret = b""
    if len(secret) == 32:
        return _livekit_namespace_from_secret(secret)
    resolved = str(Path(data_dir).resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]


def _livekit_room_name(
    data_dir: Path, visit_id: str, *, namespace: str | None = None,
) -> str:
    resolved_namespace = namespace if namespace is not None else _livekit_room_namespace(data_dir)
    return f"{LIVEKIT_ROOM_PREFIX}{resolved_namespace}-{visit_id}"

# Two fixed local accounts; the tokens are bearer tokens for this dev server
# only.  Their UUIDs are what /api/users/me returns as user.id.
DEFAULT_USERS: dict[str, dict[str, str]] = {
    "local-dev-1": {"id": "11111111-1111-4111-8111-111111111111", "name": "Mochi"},
    "local-dev-2": {"id": "22222222-2222-4222-8222-222222222222", "name": "Mint"},
}

ROLE_OWNER = {"host": "host_account", "guest": "guest_account"}


# ── Errors ──────────────────────────────────────────────────────────────────


def _err(status: int, code: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, **extra})


# ── Files ───────────────────────────────────────────────────────────────────


def _ensure_private_dir(path: Path) -> None:
    """Create a directory and make it owner-only *before* any private file is written."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        if os.name != "nt":
            raise


class _DataDirLock:
    def __init__(self, fd: int, path: Path) -> None:
        self._fd: int | None = fd
        self.path = path

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            os.close(fd)
        except OSError:
            pass


def _acquire_data_dir_lock(data_dir: Path) -> _DataDirLock:
    """One server process per data directory; the lock is held until shutdown."""
    lock_path = data_dir / DATA_DIR_LOCK_FILENAME
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(lock_path, flags, 0o600)
    try:
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            if os.name != "nt":
                raise
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise OSError(
                    f"data directory {data_dir} is already in use by another local visit server "
                    f"(lock file {lock_path}): {exc}"
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise OSError(
                    f"data directory {data_dir} is already in use by another local visit server "
                    f"(lock file {lock_path}): {exc}"
                ) from exc
        return _DataDirLock(fd, lock_path)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _restrict_existing_private_file(path: Path) -> None:
    """Tighten a pre-existing key/secret/account file where the OS supports modes."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        if os.name != "nt":
            raise


def _write_private_text(path: Path, text: str, *, private_dir: bool = False) -> None:
    """Atomically write a private text file that is owner-only from creation."""
    if private_dir:
        _ensure_private_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fd = -1
            fh.write(text)
        # The file was born 0600 (umask can only remove bits); verify the final
        # mode and refuse to replace the real file if tightening fails.
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _load_or_create_key(path: Path) -> Ed25519PrivateKey:
    """Load an Ed25519 key (any format identity accepts) or create a PEM one."""
    try:
        _restrict_existing_private_file(path)
    except FileNotFoundError:
        pass
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        _write_private_text(path, pem.decode("ascii"))
        return key
    try:
        return identity._private_key_from_bytes(data)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"key file {path} is not a usable Ed25519 private key: {exc}") from None


def _load_or_create_server_secret(path: Path) -> bytes:
    try:
        _restrict_existing_private_file(path)
    except FileNotFoundError:
        pass
    try:
        text = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        text = secrets.token_hex(32)
        _write_private_text(path, text + "\n")
    try:
        secret = bytes.fromhex(text)
    except ValueError:
        raise ValueError(f"server secret file {path} is not hex") from None
    if len(secret) != 32:
        raise ValueError(f"server secret file {path} must hold 32 bytes")
    return secret


def _load_account_uids(path: Path) -> dict[str, str]:
    try:
        _restrict_existing_private_file(path)
    except FileNotFoundError:
        pass
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(account): uid
        for account, uid in raw.items()
        if isinstance(account, str) and isinstance(uid, str) and VISIT_UID_RE.fullmatch(uid)
    }


def _load_seen_visit_ids(path: Path) -> set[str]:
    """Visit ids issued by an earlier process; their rooms must not be reused."""
    try:
        _restrict_existing_private_file(path)
    except FileNotFoundError:
        pass
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    except OSError as exc:
        raise OSError(f"cannot read visit id file {path}: {exc}") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"visit id file {path} is not valid JSON: {exc}") from None
    if isinstance(raw, dict):
        raw = raw.get("visit_ids")
    if not isinstance(raw, list):
        raise ValueError(f"visit id file {path} must hold a JSON list of visit ids")
    if not raw:
        raise ValueError(f"visit id file {path} is empty")
    if any(
        not isinstance(value, str) or VISIT_ID_RE.fullmatch(value) is None
        for value in raw
    ):
        raise ValueError(f"visit id file {path} contains an invalid visit id")
    return set(raw)


# ── Users ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class User:
    token: str
    account_id: str
    name: str


def default_users() -> dict[str, dict[str, str]]:
    """Return a fresh copy of the built-in two-user table."""
    return {token: dict(spec) for token, spec in DEFAULT_USERS.items()}


def resolve_user_specs(raw: Any) -> dict[str, dict[str, str]]:
    """Validate ``{token: {"id": uuid, "name": str}}`` (id defaults to uuid5(token))."""
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError("users must be a non-empty JSON object {token: {id, name}}")
    users: dict[str, dict[str, str]] = {}
    for token, spec in raw.items():
        if not isinstance(token, str) or not token.strip():
            raise ValueError("every user token must be a non-empty string")
        if not isinstance(spec, Mapping):
            raise ValueError(f"user {token!r} must map to an object with id/name")
        raw_id = spec.get("id")
        if raw_id is None:
            account_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"neko-local-visit:{token}"))
        else:
            try:
                account_id = str(uuid.UUID(str(raw_id)))
            except (TypeError, ValueError, AttributeError):
                raise ValueError(f"user {token!r} has an invalid id (need a UUID)") from None
        raw_name = spec.get("name")
        name = str(raw_name).strip() if raw_name is not None else ""
        if not name:
            # Never fall back to the bearer token: it is printed in startup
            # logs and used as the peer display name in credentials.
            name = f"Local user {account_id[:8]}"
        users[token] = {"id": account_id, "name": name[:64]}
    return users


def load_users_file(path: str | os.PathLike[str]) -> dict[str, dict[str, str]]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read users file {path}: {exc}") from None
    except ValueError as exc:
        raise ValueError(f"users file {path} is not valid JSON: {exc}") from None
    return resolve_user_specs(raw)


# ── Room state ──────────────────────────────────────────────────────────────


@dataclass
class Room:
    visit_id: str
    host_uid: str
    host_account: str
    host_vid: str
    host_display_name: str
    host_client_id: str
    created_at: float
    direct: bool = False
    invite_code: str | None = None
    invite_expires_at: float | None = None
    guest_uid: str | None = None
    guest_account: str | None = None
    guest_vid: str | None = None
    guest_display_name: str | None = None
    guest_client_id: str = ""
    guest_issued_at: float | None = None
    guest_joined_ever: bool = False
    ended_at: float | None = None
    end_reason: str | None = None


def _vid(role: str, visit_uid: str, visit_id: str) -> str:
    digest = hashlib.sha256(f"{visit_uid}|{visit_id}".encode("utf-8")).hexdigest()
    return f"{role[0]}_{digest[:24]}"


def _room_end_reason(room: Room, now: float) -> str | None:
    """Why the room is over at ``now`` (``None`` while it is still live)."""
    if room.ended_at is not None:
        return room.end_reason or "ended"
    if room.guest_uid is None:
        if room.invite_expires_at is not None and now >= room.invite_expires_at:
            return "invite_expired"
        return None
    deadline = (room.guest_issued_at or room.created_at) + identity.ticket_ttl_s("guest")
    if now >= deadline:
        return "deadline"
    return None


def _room_end_at(room: Room, now: float) -> float:
    """Stable end timestamp for history/details (a deadline is not ``now``)."""
    if room.ended_at is not None:
        return float(room.ended_at)
    reason = _room_end_reason(room, now)
    if reason == "invite_expired":
        return float(room.invite_expires_at if room.invite_expires_at is not None else now)
    if reason == "deadline":
        return float((room.guest_issued_at or room.created_at) + identity.ticket_ttl_s("guest"))
    return float(now)


class GuestProbeResult(set):
    """Joined visit ids plus ids whose per-room probe failed (unknown)."""

    def __init__(self, joined=(), unknown=()) -> None:
        super().__init__(joined)
        self.unknown = set(unknown)


@dataclass
class ServerConfig:
    data_dir: Path
    users: Mapping[str, Mapping[str, str]] | None = None
    key_file: Path | None = None
    kid: str = DEFAULT_KID
    livekit_url: str = DEFAULT_LIVEKIT_URL
    livekit_api_key: str = DEFAULT_LIVEKIT_API_KEY
    livekit_api_secret: str = DEFAULT_LIVEKIT_API_SECRET
    livekit_room_namespace: str = ""
    """Derived from the persisted server secret by ``VisitState``."""
    audio_bridge: bool = False
    """Whether credentials grant the TTS audio relay (``publish.audio``).

    Off by default for a one-machine setup: both instances share the same
    speakers, and each side's page already plays its own character's TTS
    locally. Turning the relay on would make every line play twice (once in
    the speaking instance, once in the peer instance after LiveKit relays it),
    which sounds like an echo. Turn it on (``--audio-bridge``) only when the
    two instances run on different machines / audio devices.
    """
    clock: Callable[[], float] = time.time
    guest_joined_probe: Callable[[list[tuple[str, str]]], set[str]] | None = None
    """Read-only LiveKit probe for guest vids; ``main()`` installs the real one.

    Input is ``[(visit_id, guest_vid), ...]``; output is the subset of visit ids
    whose guest vid is in the room, optionally carrying an ``unknown`` set for
    rooms whose read-only query failed.  ``None`` means "no probe" (unit tests
    and direct ``create_app`` callers); endpoints then treat guest-credentialed
    rooms as not yet joined.
    """


class VisitState:
    """All mutable state of one server process (single asyncio loop)."""

    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.clock = config.clock
        self.data_dir = Path(config.data_dir)
        _ensure_private_dir(self.data_dir)
        self._data_dir_lock: _DataDirLock | None = _acquire_data_dir_lock(self.data_dir)
        try:
            if not (1 <= len(config.kid) <= 16) or config.kid == identity.VISIT_DEV_KID:
                raise ValueError(
                    f"kid must be 1..16 chars and not the reserved {identity.VISIT_DEV_KID!r}",
                )
            self.kid = config.kid
            self.key_file = (
                Path(config.key_file) if config.key_file is not None
                else self.data_dir / DEFAULT_KEY_FILENAME
            )
            self.key = _load_or_create_key(self.key_file)
            self.server_secret = _load_or_create_server_secret(self.data_dir / SERVER_SECRET_FILENAME)
            self.livekit_namespace = _livekit_namespace_from_secret(self.server_secret)
            self.config.livekit_room_namespace = self.livekit_namespace
            self._accounts_path = self.data_dir / ACCOUNTS_FILENAME
            self.account_uids = _load_account_uids(self._accounts_path)
            self._seen_visits_path = self.data_dir / SEEN_VISITS_FILENAME
            self.seen_visit_ids = _load_seen_visit_ids(self._seen_visits_path)

            self.users: dict[str, User] = {}
            for token, spec in resolve_user_specs(config.users or default_users()).items():
                self.users[token] = User(token=token, account_id=spec["id"], name=spec["name"])
            self.users_by_token: dict[str, User] = dict(self.users)
            self.users_by_account: dict[str, User] = {u.account_id: u for u in self.users.values()}

            self.rooms: dict[str, Room] = {}
            self.invite_index: dict[str, str] = {}
            self.completed_transcripts: set[tuple[str, str]] = set()
            self.transcript_groups: dict[tuple[str, str, int], set[int]] = {}
            self.reports: dict[tuple[str, str], str] = {}
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        lock = getattr(self, "_data_dir_lock", None)
        if lock is not None:
            lock.release()
            self._data_dir_lock = None

    # -- identity ---------------------------------------------------------
    def public_key_b64url(self) -> str:
        raw = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )
        return identity.b64url_encode(raw)

    def visit_uid_for(self, account_id: str) -> str:
        uid = self.account_uids.get(account_id)
        if uid is None:
            uid = hmac.new(
                self.server_secret, account_id.encode("utf-8"), hashlib.sha256,
            ).hexdigest()[:24]
            self.account_uids[account_id] = uid
            try:
                _write_private_text(
                    self._accounts_path,
                    json.dumps(self.account_uids, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                )
            except OSError:
                # Persisting is best-effort; the in-memory id stays stable for
                # this process either way.
                pass
        return uid

    def remember_visit_id(self, visit_id: str) -> None:
        updated = self.seen_visit_ids | {visit_id}
        _write_private_text(
            self._seen_visits_path,
            json.dumps(sorted(updated), ensure_ascii=False, indent=2) + "\n",
        )
        self.seen_visit_ids = updated

    # -- LiveKit grant ----------------------------------------------------
    def livekit_room_name(self, visit_id: str) -> str:
        return f"{LIVEKIT_ROOM_PREFIX}{self.livekit_namespace}-{visit_id}"

    def livekit_token(self, *, vid: str, room: str, name: str, now: float, role: str) -> str:
        return make_livekit_token(
            api_key=self.config.livekit_api_key,
            api_secret=self.config.livekit_api_secret,
            vid=vid, room=room, name=name, now=now, role=role,
            audio_bridge=self.config.audio_bridge,
        )


def make_livekit_token(
    *, api_key: str, api_secret: str, vid: str, room: str, name: str, now: float,
    role: str = "guest", audio_bridge: bool = False,
) -> str:
    """HS256 LiveKit access token (10 min).

    LiveKit reads room grants from the ``video`` claim.  ``grants`` carries the
    same object as well: the protocol description for this dev server talks
    about "grants", and LiveKit ignores unknown claims.

    ``canPublishSources`` enforces the visit media contract independently of
    the client.  Without ``--audio-bridge`` neither side may publish microphone
    audio (the host cannot publish media; the guest may publish only its
    camera); with the bridge enabled the host publishes only TTS audio
    (``microphone``) and the guest publishes TTS audio plus camera.  Neither
    side can publish an arbitrary screen share or a host video track.
    """
    iat = int(now)
    if audio_bridge:
        sources = ["microphone", "camera"] if role == "guest" else ["microphone"]
    else:
        sources = ["camera"] if role == "guest" else []
    grants = {
        "room": room,
        "roomJoin": True,
        "canPublish": bool(sources),
        "canPublishSources": sources,
        "canSubscribe": True,
        "canPublishData": True,
    }
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": api_key,
        "sub": vid,
        "name": name,
        "nbf": iat,
        "exp": iat + VENDOR_TTL_S,
        "jti": secrets.token_urlsafe(12),
        "video": grants,
        "grants": grants,
    }
    signing_input = (
        identity.b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + identity.b64url_encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    )
    signature = hmac.new(api_secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{identity.b64url_encode(signature)}"


def _livekit_http_base(livekit_url: str) -> str:
    parsed = urllib.parse.urlsplit(str(livekit_url or "").strip())
    scheme = {"ws": "http", "wss": "https", "http": "http", "https": "https"}.get(
        parsed.scheme.lower(),
    )
    if not scheme or not parsed.netloc:
        raise RuntimeError(f"unusable LiveKit URL: {livekit_url!r}")
    return f"{scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"


def _livekit_admin_token(
    *, api_key: str, api_secret: str, now: float, video: dict[str, Any],
) -> str:
    iat = int(now)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": api_key,
        "sub": "neko-local-visit-admin",
        "nbf": iat,
        "exp": iat + 15,
        "video": video,
    }
    signing_input = (
        identity.b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + identity.b64url_encode(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
        )
    )
    signature = hmac.new(api_secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{identity.b64url_encode(signature)}"


def _livekit_rpc(config: "ServerConfig", endpoint: str, body: dict[str, Any], *, video: dict[str, Any]) -> dict[str, Any]:
    token = _livekit_admin_token(
        api_key=config.livekit_api_key,
        api_secret=config.livekit_api_secret,
        now=config.clock(),
        video=video,
    )
    request = urllib.request.Request(
        f"{_livekit_http_base(config.livekit_url)}/twirp/livekit.RoomService/{endpoint}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _LOCAL_OPENER.open(request, timeout=_LIVEKIT_PROBE_TIMEOUT_S) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"LiveKit {endpoint} failed with HTTP {exc.code}") from None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise RuntimeError(f"LiveKit {endpoint} failed: {exc}") from None
    try:
        payload = json.loads(raw) if raw.strip() else None
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise RuntimeError(f"LiveKit {endpoint} returned an unexpected payload")
    return payload


def _livekit_room_counts(config: "ServerConfig", names: list[str]) -> dict[str, int]:
    payload = _livekit_rpc(
        config, "ListRooms", {"names": names}, video={"roomList": True},
    )
    rooms = payload.get("rooms")
    if not isinstance(rooms, list):
        raise RuntimeError("LiveKit ListRooms returned an unexpected payload")
    counts: dict[str, int] = {}
    for room in rooms:
        if not isinstance(room, dict):
            continue
        name = room.get("name")
        if not isinstance(name, str):
            continue
        try:
            counts[name] = int(room.get("num_participants") or 0)
        except (TypeError, ValueError):
            counts[name] = 0
    return counts


def _livekit_participants(config: "ServerConfig", room_name: str) -> list[dict[str, Any]]:
    payload = _livekit_rpc(
        config,
        "ListParticipants",
        {"room": room_name},
        video={"roomAdmin": True, "room": room_name},
    )
    participants = payload.get("participants")
    if not isinstance(participants, list):
        raise RuntimeError("LiveKit ListParticipants returned an unexpected payload")
    return [item for item in participants if isinstance(item, dict)]


def _livekit_joined_guests(
    config: "ServerConfig", targets: list[tuple[str, str]],
) -> GuestProbeResult:
    """Return visit ids whose *guest* vid is currently in the LiveKit room.

    A failure to list one room's participants marks only that room unknown; the
    caller can still act on the other rooms (a failed ``ListRooms`` affects all).
    """
    if not targets:
        return GuestProbeResult()
    expected = {visit_id: guest_vid for visit_id, guest_vid in targets}
    namespace = config.livekit_room_namespace or None
    room_names = {
        visit_id: _livekit_room_name(config.data_dir, visit_id, namespace=namespace)
        for visit_id in expected
    }
    counts = _livekit_room_counts(config, list(room_names.values()))
    joined: set[str] = set()
    unknown: set[str] = set()
    for visit_id, guest_vid in expected.items():
        room_name = room_names[visit_id]
        if counts.get(room_name, 0) <= 0:
            continue
        try:
            participants = _livekit_participants(config, room_name)
        except (OSError, RuntimeError, ValueError):
            unknown.add(visit_id)
            continue
        identities = {str(item.get("identity")) for item in participants}
        if guest_vid in identities:
            joined.add(visit_id)
    return GuestProbeResult(joined, unknown)


def _make_livekit_guest_joined_probe(
    config: "ServerConfig",
) -> Callable[[list[tuple[str, str]]], set[str]]:
    def probe(targets: list[tuple[str, str]]) -> set[str]:
        return _livekit_joined_guests(config, targets)

    return probe


def _new_invite_code(state: VisitState) -> str:
    for _ in range(64):
        code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(10))
        if code not in state.invite_index:
            return code
    raise RuntimeError("could not allocate a unique invite code")


def _issue_invite(state: VisitState, room: Room, now: float) -> None:
    old = room.invite_code
    if old is not None and state.invite_index.get(old) == room.visit_id:
        state.invite_index.pop(old, None)
    code = _new_invite_code(state)
    room.invite_code = code
    room.invite_expires_at = now + INVITE_TTL_S
    state.invite_index[code] = room.visit_id


def _end_room(state: VisitState, room: Room, now: float, reason: str) -> None:
    room.ended_at = now
    room.end_reason = reason
    if room.invite_code is not None and state.invite_index.get(room.invite_code) == room.visit_id:
        state.invite_index.pop(room.invite_code, None)


# ── HTTP helpers ────────────────────────────────────────────────────────────


def _auth_user(state: VisitState, request: Request) -> User | None:
    header = request.headers.get("authorization") or ""
    if header[:7].lower() != "bearer ":
        return None
    token = header[7:].strip()
    return state.users_by_token.get(token) if token else None


async def _read_json_object(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _display_name(raw: Any, fallback: str) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        text = fallback
    text = "".join(ch for ch in text if ch == "\t" or ord(ch) >= 0x20)
    return text[:64].strip() or "Neko"


def _role_of(room: Room, user: User) -> str | None:
    if room.host_account == user.account_id:
        return "host"
    if room.guest_account is not None and room.guest_account == user.account_id:
        return "guest"
    return None


def _owns_role(room: Room, role: Any, user: User) -> bool:
    return ROLE_OWNER.get(role) is not None and getattr(room, ROLE_OWNER[role]) == user.account_id


def _ticket_claims(
    *, state: VisitState, role: str, uid: str, vid: str, visit_id: str, char_tag: str,
    display_name: str, iat: int, ttl: int,
) -> dict[str, Any]:
    return {
        "v": 1,
        "iss": "neko-servers",
        "aud": "neko-visit",
        "kid": state.kid,
        "sub": uid,
        "vid": vid,
        "visit_id": visit_id,
        "role": role,
        "transport": "livekit",
        "char_tag": char_tag,
        "display_name": display_name,
        "iat": iat,
        "exp": iat + ttl,
        "jti": secrets.token_urlsafe(16),
    }


def _credentials_payload(
    state: VisitState, *, role: str, user: User, room: Room, char_tag: str,
    display_name: str, now: float,
) -> dict[str, Any]:
    uid = state.visit_uid_for(user.account_id)
    vid = room.host_vid if role == "host" else room.guest_vid
    assert vid is not None
    iat = int(now)
    ttl = identity.ticket_ttl_s(role)
    claims = _ticket_claims(
        state=state, role=role, uid=uid, vid=vid, visit_id=room.visit_id,
        char_tag=char_tag, display_name=display_name, iat=iat, ttl=ttl,
    )
    payload: dict[str, Any] = {
        "transport": "livekit",
        "expires_at": iat + ttl,
        "vendor_expires_at": iat + VENDOR_TTL_S,
        "vendor": {
            "livekit": {
                "url": state.config.livekit_url,
                "token": state.livekit_token(
                    vid=vid, room=state.livekit_room_name(room.visit_id),
                    name=display_name, now=now, role=role,
                ),
                "ttl_s": VENDOR_TTL_S,
            },
        },
        "identity_ticket": identity.mint_ticket(claims, state.key),
        "visit_uid": uid,
        "vid": vid,
        "cross_region": False,
        "entitlement": {
            "tier": "sd600",
            "free_minutes_left_today": 120,
            "concurrent_rooms_left": 2,
        },
    }
    if state.config.audio_bridge:
        payload["publish"] = {"audio": True}
    if role == "guest":
        payload["peer_vid"] = room.host_vid
    elif room.guest_uid is None:
        if room.direct:
            payload["invite_expires_at"] = room.invite_expires_at
        else:
            if room.invite_code is None:
                _issue_invite(state, room, now)
            payload["invite_code"] = room.invite_code
            payload["invite_expires_at"] = room.invite_expires_at
    return payload


# ── App ─────────────────────────────────────────────────────────────────────


async def _refresh_join_evidence(state: VisitState, rooms: list[Room]) -> set[str]:
    """Query guest-vid occupancy off the event loop and latch positive evidence.

    Returns visit ids whose probe failed (unknown); an exception means the
    whole batch could not be checked.
    """
    targets: list[tuple[str, str]] = []
    for room in rooms:
        if room.guest_joined_ever or room.guest_uid is None:
            continue
        if not room.guest_vid:
            continue
        targets.append((room.visit_id, room.guest_vid))
    probe = state.config.guest_joined_probe
    if not targets or probe is None:
        return set()
    result = await asyncio.to_thread(probe, targets)
    joined = set(result)
    unknown = set(getattr(result, "unknown", ()))
    for room in rooms:
        if room.visit_id in joined:
            room.guest_joined_ever = True
    return unknown


def create_app(config: ServerConfig) -> FastAPI:
    state = VisitState(config)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            state.close()

    app = FastAPI(
        title="N.E.K.O local Visit Servers (dev)",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.visit = state

    def clock() -> float:
        return state.clock()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/api/users/me")
    async def users_me(request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        # Shape read by card_drop_router._lookup_cloud_identity: user.id must
        # be a UUID and auth_source one of oauth/legacy.
        return {
            "user": {
                "id": user.account_id,
                "name": user.name,
                "display_name": user.name,
                "avatar_url": None,
            },
            "auth_source": "oauth",
        }

    @app.get("/api/visit/pubkeys")
    async def pubkeys() -> dict[str, Any]:
        now = int(clock())
        return {
            "keys": [{
                "kid": state.kid,
                "alg": "Ed25519",
                "pub": state.public_key_b64url(),
                "not_before": now - KEY_WINDOW_BEFORE_S,
                "not_after": now + KEY_WINDOW_AFTER_S,
            }],
            "revoked": [],
            "ttl_s": PUBKEYS_TTL_S,
        }

    @app.post("/api/visit/credentials")
    async def credentials(request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        body = await _read_json_object(request)
        if body is None:
            return _err(400, "bad_request")
        role = body.get("role")
        if not isinstance(role, str) or role not in ROLE_OWNER:
            return _err(400, "bad_request")
        tier = body.get("tier")
        if tier not in (None, "sd600"):
            return _err(403, "tier_not_entitled")
        visit_id = body.get("visit_id")
        if not isinstance(visit_id, str) or VISIT_ID_RE.fullmatch(visit_id) is None:
            return _err(400, "bad_request")
        char_tag = body.get("char_tag")
        if not isinstance(char_tag, str) or not (0 < len(char_tag) <= 64):
            return _err(400, "bad_request")
        display_name = _display_name(body.get("display_name"), user.name)
        now = clock()
        uid = state.visit_uid_for(user.account_id)

        if role == "host":
            direct = body.get("direct") is True
            room = state.rooms.get(visit_id)
            if room is not None:
                if room.host_account != user.account_id:
                    return _err(409, "role_taken")
                if _room_end_reason(room, now) is not None:
                    return _err(410, "room_ended")
            else:
                if visit_id in state.seen_visit_ids:
                    # The room lived in an earlier process and may still have
                    # queued transcript/report receipts; never rebind the id.
                    return _err(409, "role_taken")
                room = Room(
                    visit_id=visit_id,
                    host_uid=uid,
                    host_account=user.account_id,
                    host_vid=_vid("host", uid, visit_id),
                    host_display_name=display_name,
                    host_client_id=(request.headers.get("x-client-id") or "").strip(),
                    created_at=now,
                    direct=direct,
                )
                try:
                    state.remember_visit_id(visit_id)
                except OSError as exc:
                    print(f"local_visit_server: could not persist visit id {visit_id}: {exc}",
                          file=sys.stderr)
                    return _err(503, "storage_unavailable")
                if direct:
                    room.invite_expires_at = now + INVITE_TTL_S
                else:
                    _issue_invite(state, room, now)
                state.rooms[visit_id] = room
            return _credentials_payload(
                state, role="host", user=user, room=room, char_tag=char_tag,
                display_name=display_name, now=now,
            )

        # -- guest ---------------------------------------------------------
        room = state.rooms.get(visit_id)
        if room is None:
            return _err(403, "invite_invalid")
        reason = _room_end_reason(room, now)
        if reason is not None:
            if room.guest_uid is None:
                # Nobody joined: a cancelled room's code is simply invalid, an
                # expired one reports invite_expired (contract §4.7).
                if reason == "invite_expired":
                    return _err(403, "invite_expired")
                return _err(403, "invite_invalid")
            # A guest already bound to this room: renewal / reconnect is over.
            return _err(410, "room_ended")
        invite_code = body.get("invite_code")
        if not isinstance(invite_code, str) or INVITE_CODE_RE.fullmatch(invite_code) is None:
            return _err(403, "invite_invalid")
        if room.guest_uid is not None:
            # Renewal / reconnect for the guest already bound to this room.
            if room.guest_uid != uid:
                return _err(403, "room_full")
            if room.invite_code is not None and invite_code != room.invite_code:
                return _err(403, "invite_invalid")
            if room.guest_display_name is None:
                room.guest_display_name = display_name
        else:
            if invite_code != room.invite_code:
                return _err(403, "invite_invalid")
            if room.host_uid == uid:
                return _err(403, "self_invite")
            if (room.invite_expires_at or 0.0) - now < INVITE_EXPIRING_MARGIN_S:
                return _err(410, "invite_expiring")
            room.guest_uid = uid
            room.guest_account = user.account_id
            room.guest_vid = _vid("guest", uid, visit_id)
            room.guest_display_name = display_name
            room.guest_client_id = (request.headers.get("x-client-id") or "").strip()
            room.guest_issued_at = now
        return _credentials_payload(
            state, role="guest", user=user, room=room, char_tag=char_tag,
            display_name=display_name, now=now,
        )

    @app.get("/api/visit/invites/{invite_code}/preview")
    async def invite_preview(invite_code: str, request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        if INVITE_CODE_RE.fullmatch(invite_code) is None:
            return _err(404, "invite_invalid")
        now = clock()
        visit_id = state.invite_index.get(invite_code)
        room = state.rooms.get(visit_id) if visit_id is not None else None
        if room is None:
            return _err(404, "invite_invalid")
        reason = _room_end_reason(room, now)
        if reason is not None:
            if reason == "invite_expired" and room.guest_uid is None:
                return _err(410, "invite_expired")
            return _err(404, "invite_invalid")
        if room.invite_expires_at is None or now >= room.invite_expires_at:
            return _err(410, "invite_expired")
        return {
            "visit_id": room.visit_id,
            "host_display_name": room.host_display_name,
            "host_short_code": room.host_uid[:6].upper(),
            "cross_region": False,
            "expires_at": room.invite_expires_at,
            "host_visit_uid": room.host_uid,
        }

    # Declared before /rooms/{visit_id}/cancel: both are /rooms/<segment>/cancel.
    @app.post("/api/visit/rooms/pending/cancel")
    async def pending_cancel(request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        now = clock()
        client_id = (request.headers.get("x-client-id") or "").strip()
        # Device scope requires an exact, non-empty X-Client-Id on both the
        # request and the room.  Missing values must not widen cleanup to another
        # installation's rooms.
        if not client_id:
            return {"ok": True, "cancelled": 0}
        candidates: list[Room] = []
        for room in list(state.rooms.values()):
            if room.host_account != user.account_id:
                continue
            if room.host_client_id != client_id:
                continue
            if _room_end_reason(room, now) is not None:
                continue
            candidates.append(room)
        guest_before = {
            room.visit_id: (room.guest_uid, room.guest_vid, room.guest_issued_at)
            for room in candidates
        }
        probe_targets = {
            room.visit_id for room in candidates
            if room.guest_uid is not None and room.guest_vid and not room.guest_joined_ever
        }
        try:
            unknown = set(await _refresh_join_evidence(state, candidates) or ())
        except Exception as exc:  # noqa: BLE001 - read-only probe failure
            print(f"local_visit_server: cannot check room occupancy: {exc}", file=sys.stderr)
            unknown = set(probe_targets)
        now = clock()
        # A room with no guest when the probe started was not in its targets.
        # If guest credentials were issued while the probe awaited LiveKit,
        # that guest may already be in the media room; do not cancel it from
        # this stale snapshot.  Return cleanup_incomplete so the caller retries
        # with a fresh candidate set (the retry probes the now-bound room).
        issued_during_probe = {
            room.visit_id for room in candidates
            if (room.guest_uid, room.guest_vid, room.guest_issued_at)
            != guest_before[room.visit_id]
            and _room_end_reason(room, now) is None
            and not room.guest_joined_ever
        }
        unknown = {
            visit_id for visit_id in unknown
            if (active := state.rooms.get(visit_id)) is not None
            and _room_end_reason(active, now) is None
        }
        cancellable = [
            room for room in candidates
            if _room_end_reason(room, now) is None
            and not room.guest_joined_ever
            and room.visit_id not in unknown
            and room.visit_id not in issued_during_probe
        ]
        # ``cancelled`` is contracted as 0..100.  When more remain (including
        # rooms whose guest was issued during the probe), cancel one batch and
        # return an error so the caller retries instead of admitting a new room
        # while unused invitations can still be redeemed.
        incomplete = len(cancellable) > MAX_BATCH_CANCEL or bool(issued_during_probe)
        to_cancel = cancellable[:MAX_BATCH_CANCEL]
        for room in to_cancel:
            _end_room(state, room, now, "cancelled_pending")
        if incomplete:
            return _err(503, "cleanup_incomplete", cancelled=len(to_cancel))
        if unknown:
            # Rooms whose probe failed stay untouched; independently-known
            # pending invites were still cancelled above.
            return _err(
                503, "livekit_unavailable",
                cancelled=len(to_cancel), unknown=len(unknown),
            )
        return {"ok": True, "cancelled": len(to_cancel)}

    @app.post("/api/visit/rooms/{visit_id}/cancel")
    async def cancel_room(visit_id: str, request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        now = clock()
        room = state.rooms.get(visit_id)
        if room is None or room.host_account != user.account_id:
            return _err(403, "invite_invalid")
        if _room_end_reason(room, now) is not None:
            return _err(403, "invite_invalid")
        try:
            unknown = set(await _refresh_join_evidence(state, [room]) or ())
        except Exception as exc:  # noqa: BLE001 - read-only probe failure
            print(f"local_visit_server: cannot check room occupancy for {visit_id}: {exc}",
                  file=sys.stderr)
            return _err(503, "livekit_unavailable")
        now = clock()
        if _room_end_reason(room, now) is not None:
            return _err(403, "invite_invalid")
        if visit_id in unknown:
            return _err(503, "livekit_unavailable")
        if room.guest_joined_ever:
            return _err(409, "guest_joined")
        # Guest credentials alone are not join evidence; an unoccupied (or not
        # yet joined) room remains cancellable.  Already-issued JWTs still live
        # until their own expiry if the guest arrives concurrently.  A failed
        # read-only query marks only that room unknown (never silently unused).
        _end_room(state, room, now, "cancelled")
        return {"ok": True}

    @app.post("/api/visit/transcripts")
    async def transcripts(request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        body = await _read_json_object(request)
        if body is None:
            return _err(400, "bad_request")
        visit_id = body.get("visit_id")
        role = body.get("role")
        if not isinstance(role, str):
            return _err(400, "bad_request")
        room = state.rooms.get(visit_id) if isinstance(visit_id, str) else None
        if room is None:
            return _err(404, "unknown_visit")
        if not _owns_role(room, role, user):
            return _err(403, "not_participant")
        raw_parts, raw_part = body.get("parts"), body.get("part")
        parts = 1 if raw_parts is None else raw_parts
        part = 0 if raw_part is None else raw_part
        if type(parts) is not int or not (1 <= parts <= 128):
            return _err(400, "parts_out_of_range")
        if type(part) is not int or not (0 <= part < parts):
            return _err(400, "parts_out_of_range")
        key = (visit_id, role)
        if parts == 1:
            if key in state.completed_transcripts:
                return JSONResponse(status_code=200, content={"ok": True, "duplicate": True})
            state.completed_transcripts.add(key)
            return JSONResponse(status_code=201, content={"ok": True})
        group = state.transcript_groups.setdefault((visit_id, role, parts), set())
        if part in group:
            complete = len(group) >= parts
            return JSONResponse(status_code=200, content={
                "ok": True, "duplicate": True,
                "accepted_parts": sorted(group), "complete": complete,
            })
        group.add(part)
        complete = len(group) >= parts
        if complete:
            state.completed_transcripts.add(key)
        return JSONResponse(status_code=201, content={
            "ok": True, "accepted_parts": sorted(group), "complete": complete,
        })

    @app.get("/api/visit/history")
    async def history(request: Request, cursor: str = ""):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        now = clock()
        items: list[dict[str, Any]] = []
        for room in state.rooms.values():
            role = _role_of(room, user)
            if role is None or room.guest_uid is None:
                continue
            started = room.guest_issued_at if room.guest_issued_at is not None else room.created_at
            ended = _room_end_at(room, now)
            peer_uid = room.guest_uid if role == "host" else room.host_uid
            peer_name = (
                room.guest_display_name if role == "host" else room.host_display_name
            ) or ""
            items.append({
                "visit_id": room.visit_id,
                "role": role,
                "peer_display_name": peer_name,
                "peer_short_code": peer_uid[:6].upper(),
                "started_at": float(started),
                "ended_at": float(ended),
            })
        items.sort(key=lambda item: item["started_at"], reverse=True)
        return {"items": items}

    @app.get("/api/visit/details/{visit_id}")
    async def details(visit_id: str, request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        room = state.rooms.get(visit_id)
        if room is None:
            return _err(404, "unknown_visit")
        role = _role_of(room, user)
        if role is None:
            return _err(403, "not_participant")
        now = clock()
        started = room.guest_issued_at if room.guest_issued_at is not None else room.created_at
        ended = _room_end_at(room, now)
        uploaded = {
            "host": (visit_id, "host") in state.completed_transcripts,
            "guest": (visit_id, "guest") in state.completed_transcripts,
        }
        return {
            "visit_id": visit_id,
            "transport": "livekit",
            "started_at": float(started),
            "ended_at": float(ended),
            "duration_s": max(0, int(ended - started)),
            "free_minutes_deducted": 0,
            "usage": None,
            "lines": [],
            "uploaded": uploaded,
            "requester_role": role,
        }

    @app.post("/api/visit/reports")
    async def reports(request: Request):
        user = _auth_user(state, request)
        if user is None:
            return _err(401, "unauthenticated")
        body = await _read_json_object(request)
        if body is None:
            return _err(400, "bad_request")
        visit_id = body.get("visit_id")
        room = state.rooms.get(visit_id) if isinstance(visit_id, str) else None
        if room is None:
            return _err(404, "unknown_visit")
        if _role_of(room, user) is None:
            return _err(403, "not_participant")
        key = (visit_id, user.account_id)
        existing = state.reports.get(key)
        if existing is not None:
            return JSONResponse(status_code=200, content={"report_id": existing, "duplicate": True})
        report_id = "r_" + secrets.token_hex(10)
        state.reports[key] = report_id
        return JSONResponse(status_code=201, content={"report_id": report_id})

    return app


# ── Session helper (social_session.json) ────────────────────────────────────


def session_record(user_spec: Mapping[str, str], token: str, base_url: str) -> dict[str, Any]:
    """The ``social_session.json`` record the backend reads for one local user."""
    return {
        "schema_version": 2,
        "baseUrl": base_url.rstrip("/"),
        "token": token,
        "access_token": token,
        "local_user_id": str(uuid.UUID(user_spec["id"])),
        "auth_source": "oauth",
    }


def _primary_social_session_path() -> Path | None:
    """Primary path: ``$NEKO_USER_DATA_DIR/social_session.json`` (absolute only)."""
    raw = (os.environ.get("NEKO_USER_DATA_DIR") or "").strip()
    if not raw:
        return None
    try:
        candidate = Path(raw).expanduser()
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_absolute():
        return None
    return candidate / "social_session.json"


def _legacy_social_session_path() -> Path | None:
    """Fallback path from ``peek_app_docs_dir()`` (read-only; None when unknown)."""
    try:
        from utils.config_manager import peek_app_docs_dir
        root = peek_app_docs_dir()
    except Exception:  # noqa: BLE001 - path hint only; never construct the config manager
        return None
    return Path(root) / "social_session.json" if root is not None else None


def print_session_config(
    args: argparse.Namespace, user_specs: Mapping[str, Mapping[str, str]],
) -> int:
    token = args.print_session_config
    spec = user_specs.get(token)
    if spec is None:
        print(f"local_visit_server: unknown user token {token!r}", file=sys.stderr)
        return 2
    base_url = (args.public_url or f"http://127.0.0.1:{args.port}").rstrip("/")
    record = session_record(spec, token, base_url)
    primary = _primary_social_session_path()
    legacy = _legacy_social_session_path()
    info: dict[str, Any] = {
        "token": token,
        "user": {"id": spec["id"], "name": spec["name"]},
        "social_session": record,
        "paths": {
            "neko_user_data_dir": os.environ.get("NEKO_USER_DATA_DIR") or None,
            "primary": str(primary) if primary is not None else None,
            "legacy": str(legacy) if legacy is not None else None,
        },
        "env": {
            "NEKO_SOCIAL_BASE_URL": base_url,
            "NEKO_VISIT_DEV_LIVEKIT_URL": args.livekit_url,
        },
        "note": (
            "primary = <NEKO_USER_DATA_DIR>/social_session.json, read first; "
            "legacy = <app data dir>/social_session.json, read only if primary has no token. "
            "Set NEKO_USER_DATA_DIR per instance and write the file there."
        ),
    }
    if args.write_session:
        if primary is None:
            print(
                "local_visit_server: --write-session needs an absolute NEKO_USER_DATA_DIR",
                file=sys.stderr,
            )
            return 2
        _write_private_text(
            primary, json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            private_dir=True,
        )
        info["written"] = str(primary)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


# ── CLI ─────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local N.E.K.O. Visit Servers stand-in (development only; binds 127.0.0.1).",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP port (default 48990)")
    default_data_dir = str(Path.home() / ".neko_local_visit")
    parser.add_argument(
        "--data-dir", default=default_data_dir,
        help=f"state/keys directory (default {default_data_dir})",
    )
    parser.add_argument(
        "--key-file", default=None,
        help="Ed25519 private key file (default <data-dir>/visit_ed25519_key.pem; created if missing)",
    )
    parser.add_argument(
        "--kid", default=DEFAULT_KID,
        help=f"key id published in tickets/pubkeys (default {DEFAULT_KID}; 'dev' is reserved)",
    )
    parser.add_argument(
        "--livekit-url", default=DEFAULT_LIVEKIT_URL,
        help=f"LiveKit URL handed to clients (default {DEFAULT_LIVEKIT_URL})",
    )
    parser.add_argument(
        "--livekit-api-key", default=DEFAULT_LIVEKIT_API_KEY,
        help="LiveKit API key (default devkey, livekit-server --dev)",
    )
    parser.add_argument(
        "--livekit-api-secret", default=DEFAULT_LIVEKIT_API_SECRET,
        help="LiveKit API secret (default secret, livekit-server --dev)",
    )
    parser.add_argument(
        "--audio-bridge", action="store_true",
        help=(
            "grant the TTS audio relay (publish.audio) so each side hears the peer's "
            "TTS through LiveKit; default off because two instances on one machine "
            "share speakers and every line would be played twice (echo). Enable only "
            "when the two instances are on different machines/audio devices."
        ),
    )
    parser.add_argument(
        "--users", default=None,
        help='users JSON file: {token: {"id": "<uuid>", "name": "..."}} (default: two built-in local users)',
    )
    parser.add_argument(
        "--public-url", default=None,
        help="base URL written by --print-session-config (default http://127.0.0.1:<port>)",
    )
    parser.add_argument(
        "--print-session-config", metavar="TOKEN", default=None,
        help="print the social_session.json record for TOKEN and exit",
    )
    parser.add_argument(
        "--write-session", action="store_true",
        help="with --print-session-config: also write it to $NEKO_USER_DATA_DIR/social_session.json",
    )
    parser.add_argument(
        "--log-level", default="info", choices=("debug", "info", "warning", "error"),
        help="uvicorn log level (default info)",
    )
    return parser


def _resolve_cli_users(path: str | None) -> dict[str, dict[str, str]]:
    return load_users_file(path) if path else resolve_user_specs(default_users())


def _announce(state: VisitState, args: argparse.Namespace) -> None:
    def out(text: str) -> None:
        print(text, file=sys.stderr, flush=True)

    base = f"http://{LOCAL_HOST}:{args.port}"
    out("N.E.K.O local Visit Servers (development only)")
    out(f"  base URL      : {base}")
    out(f"  data dir      : {state.data_dir}")
    out(f"  key file      : {state.key_file} (kid={state.kid})")
    out(f"  pubkey        : {state.public_key_b64url()}")
    out(f"  livekit URL   : {state.config.livekit_url}")
    out(f"  livekit key   : {state.config.livekit_api_key}")
    out("  users (community uuid / visit_uid / name; bearer tokens are not printed):")
    for user in state.users_by_account.values():
        display = user.name
        if display == user.token or display in state.users_by_token:
            display = f"Local user {user.account_id[:8]}"
        out(f"    - {user.account_id}  {state.visit_uid_for(user.account_id)}  {display}")
    out("  social_session helper: --print-session-config <token> [--write-session]")
    out(
        "  Set on both N.E.K.O instances: "
        f"NEKO_SOCIAL_BASE_URL={base}  NEKO_VISIT_DEV_LIVEKIT_URL={state.config.livekit_url}",
    )
    out("  Do not expose this server: tokens are fixed and there is no isolation.")
    if (
        state.config.livekit_api_key == DEFAULT_LIVEKIT_API_KEY
        and state.config.livekit_api_secret == DEFAULT_LIVEKIT_API_SECRET
    ):
        out("  WARNING: using public livekit-server --dev credentials (devkey/secret).")
        out("           The per-data-dir room namespace is not access control; LiveKit API")
        out("           permissions are instance-wide. Keep this LiveKit inside a trusted")
        out("           test boundary, or set --livekit-api-key/--livekit-api-secret and use")
        out("           a separate LiveKit instance per trust boundary. Do not expose 7880.")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        user_specs = _resolve_cli_users(args.users)
    except ValueError as exc:
        print(f"local_visit_server: {exc}", file=sys.stderr)
        return 2
    if args.print_session_config is not None:
        return print_session_config(args, user_specs)
    if args.write_session:
        print("local_visit_server: --write-session requires --print-session-config TOKEN", file=sys.stderr)
        return 2
    if not (1 <= args.port <= 65535):
        print("local_visit_server: --port must be 1..65535", file=sys.stderr)
        return 2

    data_dir = Path(args.data_dir).expanduser()
    key_file = Path(args.key_file).expanduser() if args.key_file else None
    config = ServerConfig(
        data_dir=data_dir,
        users=user_specs,
        key_file=key_file,
        kid=args.kid,
        livekit_url=args.livekit_url,
        livekit_api_key=args.livekit_api_key,
        livekit_api_secret=args.livekit_api_secret,
        audio_bridge=args.audio_bridge,
    )
    config.guest_joined_probe = _make_livekit_guest_joined_probe(config)
    try:
        app = create_app(config)
    except (OSError, ValueError) as exc:
        print(f"local_visit_server: {exc}", file=sys.stderr)
        return 2
    _announce(app.state.visit, args)

    import uvicorn

    uvicorn.run(app, host=LOCAL_HOST, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
