"""InstallSourceManager module-level helpers and manager class.

This module implements the path-resolution, error type, HostStateStore
projection helpers, and parser / serializer primitives used by
:class:`InstallSourceManager`:

* :func:`resolve_lock_path` — resolves the on-disk lock file path (Req 1.1 / 1.2).
* :func:`classify_plugin_path` — reverse-maps a plugin directory path to its
  ``(root_id, directory_name)`` primary key (design Fix 3).
* :class:`InstallSourceError` — the module's structured exception type.
* :func:`_normalize_ts` — timestamp normalization to ``%Y-%m-%dT%H:%M:%S.%fZ``
  with graceful fallback (design §3.6 / Fix 7).
* :func:`_parse_lock` — tolerant ``bytes → LockFile`` parser following the
  10-step flow of design §5.1.
* :func:`_serialize_lock` — deterministic ``LockFile → bytes`` serializer
  following the field-order rules of design §5.2.

Do NOT import :mod:`plugin.settings` at module top: the application user/state
root is runtime configuration and tests replace it with ``tmp_path``.
:func:`resolve_lock_path` therefore performs the settings lookup lazily.
"""

from __future__ import annotations

import dataclasses
import errno
import hashlib
import json
import os
import threading
import time
import unicodedata
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from plugin.logging_config import get_logger

if TYPE_CHECKING:
    # Imported lazily to avoid a circular dependency: ``scanner.py`` imports
    # :class:`InstallSourceError` and :func:`classify_plugin_path` from this
    # module. The manager only needs the Scanner type for static hints, and
    # :class:`DiscoveredPlugin` for the reconcile loop's diff signature.
    from plugin.server.application.install_source.scanner import DiscoveredPlugin
from plugin.server.application.install_source.models import (
    Channel,
    LockEntry,
    LockFile,
    Reason,
    RootId,
    SourceDetail,
    SourceDetailImported,
    SourceDetailMarket,
)

logger = get_logger("server.application.install_source")

# Canonical on-disk timestamp format (Fix 7). String comparison on values in
# this format is equivalent to chronological comparison, which Property 4
# (monotonicity) and the primary-key dedup rule (Req 4.2) rely on.
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


# ---------------------------------------------------------------------------
# Error type
# ---------------------------------------------------------------------------


class InstallSourceError(Exception):
    """Structured error raised by the install-source subsystem.

    Carries a stable ``code`` string (e.g. ``"PATH_OUTSIDE_ROOTS"``,
    ``"BUILTIN_CHANNEL_LOCKED"``, ``"LOCK_FILE_CORRUPT"``) plus a
    human-readable ``message`` and an open-ended ``details`` dict for
    structured context that callers can attach to API responses or logs.

    ``self.args`` is set to ``(code, message)`` so ``str(exc)`` and
    ``repr(exc)`` both include meaningful information without extra work.
    """

    def __init__(
        self,
        code: str,
        message: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code: str = code
        self.message: str = message
        self.details: dict[str, Any] = dict(details) if details else {}
        super().__init__(code, message)


# ---------------------------------------------------------------------------
# Path resolution (Req 1.1, 1.2)
# ---------------------------------------------------------------------------


def _shared_state_lock_path(*, state_root: Path | None = None) -> Path:
    """Return the pre-scoping install-source path in the shared state root."""

    from plugin.settings import get_plugin_state_root

    return ((state_root if state_root is not None else get_plugin_state_root()).parent / "plugins.lock.json").resolve()


def _filesystem_is_case_insensitive(path: Path) -> bool:
    """Probe the nearest existing path without assuming platform defaults."""

    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    while probe.parent != probe:
        name = probe.name
        for index, character in enumerate(name):
            swapped = character.swapcase()
            if swapped == character:
                continue
            alternate = probe.with_name(f"{name[:index]}{swapped}{name[index + 1:]}")
            try:
                return os.path.samefile(probe, alternate)
            except OSError:
                return False
        probe = probe.parent
    return False


def _normalise_unicode_path_identity(path: Path) -> str:
    """Normalise Unicode only when alternate spellings name the same path."""

    comparable = os.path.normpath(str(path))
    nfc = unicodedata.normalize("NFC", comparable)
    for alternate in {nfc, unicodedata.normalize("NFD", comparable)}:
        if alternate == comparable:
            continue
        try:
            if os.path.samefile(comparable, alternate):
                return nfc
        except OSError:
            continue
    return comparable


def _execution_root_scope(config_root: str) -> str:
    """Return a stable, non-reversible identity for an execution root."""

    resolved = Path(config_root).expanduser().resolve(strict=False)
    comparable = _normalise_unicode_path_identity(resolved)
    if _filesystem_is_case_insensitive(resolved):
        comparable = comparable.casefold()
    return hashlib.sha256(comparable.encode("utf-8")).hexdigest()[:16]


def resolve_lock_path(*, state_root: Path | None = None) -> Path:
    """Resolve the absolute path of ``plugins.lock.json``.

    Resolution order (design §4.1 / Req 1.1–1.2):

    1. If the environment variable ``NEKO_PLUGIN_INSTALL_LOCK_PATH`` is set to
       a non-empty value, expand ``~`` and return its resolved absolute path.
    2. With an explicit ``PLUGIN_CONFIG_ROOT``, return an execution-root-
       scoped filename inside the shared state directory.
    3. Otherwise return ``<N.E.K.O user root>/plugins.lock.json``.

    The state-root lookup is performed lazily (see module docstring) so runtime
    configuration and test overrides take effect without re-importing this
    module. Execution-root scoping keeps provenance from different plugin
    server processes isolated while the files themselves remain persistent
    application state.
    """

    env_val = os.environ.get("NEKO_PLUGIN_INSTALL_LOCK_PATH", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()

    shared_path = _shared_state_lock_path(state_root=state_root)
    execution_root = os.environ.get("PLUGIN_CONFIG_ROOT", "").strip()
    if not execution_root:
        return shared_path

    scope = _execution_root_scope(execution_root)
    return shared_path.with_name(f"plugins.{scope}.lock.json")


# ---------------------------------------------------------------------------
# Plugin path classification (design Fix 3)
# ---------------------------------------------------------------------------


def _normalise_path_for_compare(p: Path, *, already_resolved: bool = False) -> tuple[str, Path]:
    """Normalise a path for cross-platform prefix comparison.

    Returns ``(comparable_str, original_resolved_path)`` — the str form is
    lower-cased on case-insensitive platforms (Windows, default macOS) and
    NFC-normalised so that the same directory name produced by different
    filesystems compares equal.

    The returned ``Path`` is the ``resolve(strict=False)``-ed original, kept
    so callers can still pull ``.parts`` from it for the final directory name.
    """

    # already_resolved: the caller resolved ``p`` itself and needs this very
    # location, not wherever its links point by now.
    resolved = p if already_resolved else p.resolve(strict=False)
    text = str(resolved)
    # Unicode: macOS APFS/HFS+ uses NFD internally; Windows and Linux see
    # whatever the user typed. Normalising to NFC picks a canonical form
    # that survives a round trip through any of the three platforms.
    text = unicodedata.normalize("NFC", text)
    # Case: Windows is case-insensitive; macOS is case-insensitive by
    # default (APFS can be flagged case-sensitive but defaults aren't).
    # ``os.path.normcase`` is the stdlib's cross-platform way to say
    # "compare paths the way the filesystem would".
    text = os.path.normcase(text)
    return text, resolved


def classify_plugin_path(
    p: Path,
    *,
    builtin_root: Path,
    user_root: Path,
    already_resolved: bool = False,
) -> tuple[RootId, str]:
    """Reverse-map a plugin directory path to ``(root_id, directory_name)``.

    Paths are compared after :meth:`Path.resolve` + ``os.path.normcase`` +
    ``unicodedata.normalize("NFC", ...)`` so that Windows drive-letter
    casing (``C:\\`` vs ``c:\\``) and macOS Unicode NFD/NFC differences
    don't misclassify a real plugin directory as ``PATH_OUTSIDE_ROOTS``.

    The returned ``directory_name`` is the first path component **under
    the matched root**, taken from the (non-case-folded) resolved path so
    the caller gets the real on-disk casing back.

    On no-match, raises :class:`InstallSourceError` with code
    ``"PATH_OUTSIDE_ROOTS"``. Callers typically bubble this up as an
    ``install_source_warning`` rather than fatal failure.

    ``already_resolved``: ``p`` is an absolute path the caller resolved
    itself; it is classified as given (the roots are still resolved).
    """

    from plugin.server.application.plugins.code_catalog import (
        GENERATION_ID_RE,
        GENERATIONS_DIR_NAME,
        VENDORS_DIR_NAME,
        _is_valid_plugin_dir_name,
    )

    p_key, p_resolved = _normalise_path_for_compare(p, already_resolved=already_resolved)
    b_key, b_resolved = _normalise_path_for_compare(builtin_root)
    u_key, u_resolved = _normalise_path_for_compare(user_root)
    sep = os.sep

    # ``startswith`` with a trailing separator so that e.g. ``/foo/bar``
    # does not match ``/foo/barbell``. Equality with the root itself
    # means "the plugin *is* the root" which is never legal — we still
    # want parts[0] (or ``.g/<8hex>/<plugin_id>``) under the root.
    def _matches(
        resolved: Path,
        key: str,
        root_key: str,
        root_resolved: Path,
        *,
        allow_generations: bool,
    ) -> str | None:
        if key == root_key:
            return None  # p == root: no directory under root
        prefix = root_key if root_key.endswith(sep) else root_key + sep
        if not key.startswith(prefix):
            return None
        # Pull the on-disk name from the pre-normalised resolved path,
        # aligning via the same component count.
        try:
            rel_parts = resolved.relative_to(root_resolved).parts
        except ValueError:
            # resolve() drift between compare-form and original-form
            # (very rare; only on symlink races). Fall back to splitting
            # the case-normalised form, which is still correct as a
            # directory_name — callers will match it against on-disk
            # scanner output that goes through the same normalisation.
            rel = key[len(prefix):]
            rel_parts = tuple(part for part in rel.split(sep) if part)
        if not rel_parts:
            return None
        first = rel_parts[0]
        if allow_generations:
            if first == GENERATIONS_DIR_NAME:
                if (
                    len(rel_parts) >= 3
                    and GENERATION_ID_RE.fullmatch(rel_parts[1]) is not None
                    and _is_valid_plugin_dir_name(rel_parts[2])
                ):
                    return f"{GENERATIONS_DIR_NAME}/{rel_parts[1]}/{rel_parts[2]}"
                return None
            if first == VENDORS_DIR_NAME:
                return None
        return first

    dir_name = _matches(p_resolved, p_key, b_key, b_resolved, allow_generations=False)
    if dir_name is not None:
        return ("builtin", dir_name)
    dir_name = _matches(p_resolved, p_key, u_key, u_resolved, allow_generations=True)
    if dir_name is not None:
        return ("user", dir_name)

    raise InstallSourceError(
        "PATH_OUTSIDE_ROOTS",
        f"plugin path {p} is outside PLUGIN_CONFIG_ROOTS",
        details={"path": str(p)},
    )


# ---------------------------------------------------------------------------
# Atomic exclusive create helper (used by legacy import & integration tests)
# ---------------------------------------------------------------------------


def _atomic_create_if_missing(lock_path: Path, payload: bytes) -> bool:
    """Create ``lock_path`` atomically only if it does not already exist.

    Returns ``True`` if this call created the file, or ``False`` if ``lock_path``
    was created externally before this commit could land. Raises ``OSError``
    without touching ``lock_path`` if exclusive atomic publishing is unsupported.
    """

    parent = lock_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f"plugins.lock.json.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    tmp_path = parent / tmp_name

    try:
        tmp_path.write_bytes(payload)
        last_exc: BaseException | None = None
        for attempt_ms in (0, 50, 100, 200):
            if attempt_ms:
                time.sleep(attempt_ms / 1000.0)
            try:
                os.link(tmp_path, lock_path)
                with suppress(OSError):
                    tmp_path.unlink()
                return True
            except FileExistsError:
                with suppress(OSError):
                    tmp_path.unlink()
                return False
            except NotImplementedError as exc:
                raise OSError(
                    errno.ENOTSUP,
                    f"hard links unsupported for atomic create of {lock_path}",
                ) from exc
            except PermissionError as exc:
                if lock_path.exists():
                    with suppress(OSError):
                        tmp_path.unlink()
                    return False
                if exc.errno == errno.EPERM:
                    raise OSError(
                        errno.ENOTSUP,
                        f"hard links unsupported for atomic create of {lock_path}",
                    ) from exc
                last_exc = exc
                continue
            except OSError as exc:
                if exc.errno in {errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP}:
                    raise OSError(
                        errno.ENOTSUP,
                        f"hard links unsupported for atomic create of {lock_path}",
                    ) from exc
                raise
        assert last_exc is not None
        raise last_exc
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink()
        raise


# ---------------------------------------------------------------------------
# Timestamp normalization (Fix 7 / design §3.6)
# ---------------------------------------------------------------------------


def _normalize_ts(value: Any, *, now: str) -> str:
    """Normalize an inbound timestamp string to ``%Y-%m-%dT%H:%M:%S.%fZ`` (UTC).

    Called for every timestamp field read by :func:`_parse_lock` (top-level
    ``updated_at`` / ``created_at`` and entry-level ``installed_at`` /
    ``updated_at`` / ``last_seen_at`` / ``removed_at``) so that in-memory
    string comparison on these fields is equivalent to chronological
    comparison. Property 4 (monotonicity) and the primary-key dedup rule
    (Req 4.2, which picks the entry with the max ``last_seen_at``) both rely
    on this invariant.

    Behavior:

    * ``fromisoformat`` is used after rewriting a trailing ``Z`` to
      ``+00:00`` because Python's ``datetime.fromisoformat`` only learned to
      accept the ``Z`` suffix in 3.11; doing the rewrite keeps behavior
      stable across interpreter versions.
    * If the parsed datetime is naive (no ``tzinfo``), it is interpreted as
      UTC rather than raising — historical writers may have emitted naive
      strings by accident.
    * The result is always re-rendered via ``strftime(_TS_FORMAT)`` so the
      lexical form is canonical (fixed-width microseconds, trailing ``Z``).
    * On any failure (non-string input, unparseable string, overflow, etc.)
      a WARNING is logged and ``now`` is returned. This is the tolerant
      recovery posture required by Req 14 and Fix 7 — a hand-edited or
      corrupted timestamp must not take down the whole parse.

    ``now`` must itself already be in ``_TS_FORMAT``; the caller computes
    it once per parse to keep fallback timestamps consistent across the
    file.
    """

    if not isinstance(value, str) or not value:
        logger.warning(
            "install_source: unparseable timestamp value=%r, falling back to now",
            value,
        )
        return now

    try:
        # Python <3.11 fromisoformat rejects the trailing "Z"; rewrite to
        # the equivalent "+00:00" form so we behave identically on 3.10+.
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            # Naive → interpret as UTC (historical writers may have been sloppy).
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.strftime(_TS_FORMAT)
    except (ValueError, TypeError, OverflowError) as exc:
        logger.warning(
            "install_source: unparseable timestamp value=%r error=%s, falling back to now",
            value,
            exc,
        )
        return now


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

# Legal enum values — kept as plain sets so the Parser can test membership
# without introspecting ``typing.Literal``.
_LEGAL_CHANNELS = frozenset({"builtin", "manual", "imported", "market"})
_LEGAL_REASONS = frozenset({"user_requested", "auto_dependency"})
_LEGAL_ROOT_IDS = frozenset({"builtin", "user"})

# Default ``install_source`` sub-object for the ``/plugins`` response when
# the plugin can't be matched to a lock entry (or the entry is soft-deleted,
# or the manager is unavailable). Callers should ``.copy()`` before use —
# do not mutate the module-level object in place.
_DEFAULT_INSTALL_SOURCE: dict[str, Any] = {
    "source": "unknown",
    "reason": None,
    "installed_at": None,
    "source_detail": None,
}


# ---------------------------------------------------------------------------
# Source-detail v2 coercion helpers (design §3.1.2 / Req 2.2)
# ---------------------------------------------------------------------------
# These four helpers normalize the v2 ``SourceDetailMarket`` fields when
# parsing a lock entry from disk. They are tolerant by contract: a v1 lock
# (or a hand-edited / partially-written v2 lock) may have any of the new
# keys missing, ``None``, wrong type, or invalid in shape. Each helper
# returns a sane default rather than raising — ``_parse_source_detail``
# relies on this to never fail a parse over a single bad sub-field.

_HEX_CHARS = frozenset("0123456789abcdef")


def _coerce_sha256(value: Any) -> str:
    """Pass-through 64-char lowercase hex; ``""`` for anything else (Req 2.2).

    Empty string is a legitimate "unknown" sentinel — v1 lock entries have
    no SHA stored, and the resulting ``""`` can be replaced once the
    package is downloaded (see :class:`InstallSourceManager.record_market_install`).
    """

    if not isinstance(value, str) or len(value) != 64:
        return ""
    if not all(c in _HEX_CHARS for c in value):
        return ""
    return value


def _coerce_optional_str(value: Any) -> str | None:
    """Pass-through non-empty str; ``None`` otherwise (Req 2.2)."""

    if isinstance(value, str) and value:
        return value
    return None


def _coerce_channel(value: Any) -> str:
    """Pass-through ``"stable"`` / ``"beta"``; default ``"stable"`` (Req 2.2)."""

    if isinstance(value, str) and value in ("stable", "beta"):
        return value
    return "stable"


def _coerce_published_at(value: Any, *, fallback: str, now: str) -> str:
    """Normalize a published-at timestamp; on failure use ``fallback``.

    Wraps :func:`_normalize_ts`: if ``value`` is parseable as ISO 8601 the
    result is the normalized canonical form; otherwise the v1 lock had no
    such field and we fall back to the entry's ``installed_at`` (which
    semantically means "I've had this plugin since at least the install
    date" — a reasonable lower-bound for ``published_at``).

    ``now`` is the per-parse anchor used inside :func:`_normalize_ts` for
    its own deepest fallback path; we prefer ``fallback`` (i.e. installed_at)
    when the input is missing or unparseable, so a non-string / empty input
    short-circuits to ``fallback`` without going through ``_normalize_ts``.
    """

    if not isinstance(value, str) or not value:
        return fallback
    normalized = _normalize_ts(value, now=now)
    # _normalize_ts returns ``now`` on parse failure; that's a worse fallback
    # than the entry's own installed_at. Detect that case and prefer the
    # caller-provided ``fallback``.
    if normalized == now and value != now:
        return fallback
    return normalized


def _parse_source_detail(
    channel: str,
    raw: Any,
    *,
    key: tuple[str, str],
    installed_at: str,
    now: str,
) -> SourceDetail:
    """Parse the ``source_detail`` field for a single entry.

    Per Req 3.20 / design §3.3 the interpretation is channel-driven:

    * ``market`` → :class:`SourceDetailMarket`. v2 (design §3.1.2) adds
      four sub-fields — ``package_sha256`` / ``payload_hash`` / ``channel``
      / ``published_at`` — that fall back to safe defaults when missing or
      malformed via :func:`_coerce_sha256` / :func:`_coerce_optional_str`
      / :func:`_coerce_channel` / :func:`_coerce_published_at` (with
      ``fallback=installed_at`` so a v1 row gets ``published_at`` ≈ when
      the plugin was first installed).
    * ``imported`` → :class:`SourceDetailImported`.
    * ``builtin`` / ``manual`` / anything else → ``None``. Any inbound
      ``source_detail`` for these channels is silently dropped because Req
      3.20 pins the on-disk value to JSON ``null`` for them.

    Malformed input (non-dict, missing required keys) falls back to ``None``
    with a WARN — consistent with Req 14's tolerant posture. Unknown sub-keys
    are silently dropped so a forward-compatible writer (a v3 lock with
    extra fields) doesn't fail this parser.
    """

    if raw is None:
        return None

    if channel == "market":
        if not isinstance(raw, dict):
            logger.warning(
                "install_source: source_detail for market entry is not a dict key=%s",
                key,
            )
            return None
        try:
            return SourceDetailMarket(
                plugin_market_id=str(raw.get("plugin_market_id", "")),
                version=str(raw.get("version", "")),
                package_url=str(raw.get("package_url", "")),
                package_sha256=_coerce_sha256(raw.get("package_sha256")),
                payload_hash=_coerce_optional_str(raw.get("payload_hash")),
                channel=_coerce_channel(raw.get("channel")),
                published_at=_coerce_published_at(
                    raw.get("published_at"), fallback=installed_at, now=now,
                ),
                previous_version=raw.get("previous_version"),
            )
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning(
                "install_source: failed to parse market source_detail key=%s error=%s",
                key,
                exc,
            )
            return None

    if channel == "imported":
        if not isinstance(raw, dict):
            logger.warning(
                "install_source: source_detail for imported entry is not a dict key=%s",
                key,
            )
            return None
        try:
            return SourceDetailImported(
                package_filename=str(raw.get("package_filename", "")),
                package_sha256=str(raw.get("package_sha256", "")),
            )
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning(
                "install_source: failed to parse imported source_detail key=%s error=%s",
                key,
                exc,
            )
            return None

    # builtin / manual / unknown channel → drop any provided source_detail.
    return None


def _parse_entry(  # noqa: C901 — 10-step flow is intentionally explicit
    raw: Any,
    *,
    now: str,
) -> LockEntry | None:
    """Parse a single entry dict into a :class:`LockEntry` or ``None``.

    Returns ``None`` when the entry is missing the primary-key fields
    (``root_id`` / ``directory_name``) — these are required by Req 4.1 and
    without them the entry cannot be placed in the snapshot. We WARN and
    skip the bad entry rather than aborting the whole parse (Req 14
    tolerance).
    """

    if not isinstance(raw, dict):
        logger.warning("install_source: entry is not a dict value=%r, skipping", raw)
        return None

    # —— Primary key (Req 4.1) ——
    root_id_val = raw.get("root_id")
    directory_name_val = raw.get("directory_name")
    if (
        not isinstance(root_id_val, str)
        or root_id_val not in _LEGAL_ROOT_IDS
        or not isinstance(directory_name_val, str)
        or not directory_name_val
    ):
        logger.warning(
            "install_source: entry missing valid primary key root_id=%r directory_name=%r, skipping",
            root_id_val,
            directory_name_val,
        )
        return None

    # Store as a typing.Literal-narrowed string for mypy; value has been
    # validated against _LEGAL_ROOT_IDS above.
    root_id: RootId = root_id_val  # type: ignore[assignment]
    directory_name: str = directory_name_val
    key: tuple[str, str] = (root_id, directory_name)

    # —— channel / source merge ——
    raw_channel = raw.get("channel")
    raw_source = raw.get("source")

    channel_legal = isinstance(raw_channel, str) and raw_channel in _LEGAL_CHANNELS
    source_legal = isinstance(raw_source, str) and raw_source in _LEGAL_CHANNELS

    if raw_channel is None and raw_source is not None and source_legal:
        # Missing channel but legal source → adopt source.
        channel: Channel = raw_source  # type: ignore[assignment]
    elif channel_legal and source_legal and raw_channel != raw_source:
        # Both legal but disagree → channel wins + WARN.
        logger.warning(
            "install_source: channel/source conflict key=%s channel=%s source=%s — taking channel",
            key,
            raw_channel,
            raw_source,
        )
        channel = raw_channel  # type: ignore[assignment]
    elif channel_legal:
        channel = raw_channel  # type: ignore[assignment]
    else:
        # Channel illegal (or missing & no legal source). Fall back to
        # source if legal, otherwise "manual" (never "builtin").
        if raw_channel is not None:
            logger.warning(
                "install_source: illegal channel key=%s value=%r, falling back",
                key,
                raw_channel,
            )
        if source_legal:
            channel = raw_source  # type: ignore[assignment]
        else:
            channel = "manual"

    if raw_source is not None and not source_legal:
        logger.warning(
            "install_source: illegal source key=%s value=%r, dropping",
            key,
            raw_source,
        )

    # —— reason ——
    raw_reason = raw.get("reason")
    if raw_reason is None:
        reason: Reason = "user_requested"
    elif isinstance(raw_reason, str) and raw_reason in _LEGAL_REASONS:
        reason = raw_reason  # type: ignore[assignment]
    else:
        logger.warning(
            "install_source: illegal reason key=%s value=%r, falling back to user_requested",
            key,
            raw_reason,
        )
        reason = "user_requested"

    # —— plugin_id (may be "") ——
    raw_plugin_id = raw.get("plugin_id", "")
    plugin_id = raw_plugin_id if isinstance(raw_plugin_id, str) else ""
    raw_package_id = raw.get("package_id", "")
    package_id = raw_package_id.strip() if isinstance(raw_package_id, str) else ""
    raw_profile_dir = raw.get("profile_dir", "")
    profile_dir = raw_profile_dir.strip() if isinstance(raw_profile_dir, str) else ""
    raw_profile_installed = raw.get("profile_installed")
    if "profile_installed" not in raw:
        profile_installed = None
    elif isinstance(raw_profile_installed, bool):
        profile_installed = raw_profile_installed
    else:
        logger.warning(
            "install_source: illegal profile_installed key=%s value=%r, treating as false",
            key,
            raw_profile_installed,
        )
        profile_installed = False

    # —— Timestamps ——
    installed_at = _normalize_ts(raw.get("installed_at"), now=now)
    updated_at = _normalize_ts(raw.get("updated_at"), now=now)
    last_seen_at = _normalize_ts(raw.get("last_seen_at"), now=now)
    raw_removed_at = raw.get("removed_at")
    removed_at: str | None
    if raw_removed_at is None:
        removed_at = None
    else:
        removed_at = _normalize_ts(raw_removed_at, now=now)

    # —— removed flag ——
    removed = bool(raw.get("removed", False))

    # —— source_detail (depends on installed_at as v2 published_at fallback per Req 2.2) ——
    source_detail = _parse_source_detail(
        channel,
        raw.get("source_detail"),
        key=key,
        installed_at=installed_at,
        now=now,
    )

    return LockEntry(
        root_id=root_id,
        directory_name=directory_name,
        plugin_id=plugin_id,
        channel=channel,
        reason=reason,
        installed_at=installed_at,
        updated_at=updated_at,
        last_seen_at=last_seen_at,
        removed=removed,
        removed_at=removed_at,
        source_detail=source_detail,
        package_id=package_id,
        profile_dir=profile_dir,
        profile_installed=profile_installed,
    )


def _parse_lock(raw: bytes) -> LockFile:
    """Parse ``raw`` bytes into a :class:`LockFile`.

    Implements the 10-step flow from design §5.1. The parser is intentionally
    tolerant: most "weird but recoverable" conditions are logged at WARNING
    level and fall back to a sane default rather than aborting. Only two
    conditions are fatal enough to raise :class:`InstallSourceError` with
    code ``"LOCK_FILE_CORRUPT"`` (Req 14.4):

    1. The byte stream is not valid UTF-8 JSON.
    2. The decoded top level is not a dict, or its ``entries`` field is
       present but not a list.

    Both fatal cases cause the caller (``InstallSourceManager.load``) to
    back up the corrupt file and re-seed from disk — see design §6.4.

    The function is a pure transformation (no filesystem / clock access
    beyond ``datetime.now(UTC)`` for the fallback ``now``) so Phase 6
    property tests can call it directly without a manager instance.
    """

    # Single ``now`` computed once so every fallback timestamp lands on the
    # same value within one parse (makes property-test diagnostics easier
    # and keeps string comparisons consistent).
    now = datetime.now(UTC).strftime(_TS_FORMAT)

    # —— Step 1: decode UTF-8 + json.loads ——
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InstallSourceError(
            "LOCK_FILE_CORRUPT",
            f"plugins.lock.json is not valid UTF-8: {exc}",
            details={"reason": "unicode_decode_error"},
        ) from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InstallSourceError(
            "LOCK_FILE_CORRUPT",
            f"plugins.lock.json is not valid JSON: {exc}",
            details={"reason": "json_decode_error", "line": exc.lineno, "col": exc.colno},
        ) from exc

    # —— Step 2: top level must be a dict ——
    if not isinstance(data, dict):
        raise InstallSourceError(
            "LOCK_FILE_CORRUPT",
            f"plugins.lock.json top-level is not an object (got {type(data).__name__})",
            details={"reason": "top_level_not_dict"},
        )

    # —— Step 3: schema_version missing → 1 (Req 2.8) ——
    raw_schema_version = data.get("schema_version")
    if raw_schema_version is None:
        schema_version = 1
    elif isinstance(raw_schema_version, bool):
        # bool is a subclass of int; coerce invalid bool to 1.
        schema_version = 1
    elif isinstance(raw_schema_version, int):
        schema_version = raw_schema_version
    else:
        logger.warning(
            "install_source: non-integer schema_version=%r, treating as 1",
            raw_schema_version,
        )
        schema_version = 1

    # —— Step 5: schema_version > 2 → WARN, keep going (Req 2.7) ——
    # v1 (default) and v2 are both legitimate inputs to this parser; only
    # truly unknown future versions get the WARN best-effort treatment.
    if schema_version > 2:
        logger.warning(
            "install_source: schema_version=%d is newer than 2, attempting best-effort parse",
            schema_version,
        )

    # —— Step 6: entries must be a list (Req 14.4) ——
    raw_entries = data.get("entries")
    if raw_entries is None:
        raw_entries = []
    elif not isinstance(raw_entries, list):
        raise InstallSourceError(
            "LOCK_FILE_CORRUPT",
            f"plugins.lock.json 'entries' field is not a list (got {type(raw_entries).__name__})",
            details={"reason": "entries_not_list"},
        )

    # —— Step 7 + 8: parse each entry ——
    parsed: list[LockEntry] = []
    for raw_entry in raw_entries:
        entry = _parse_entry(raw_entry, now=now)
        if entry is not None:
            parsed.append(entry)

    # —— Step 10: primary-key dedup, keep max last_seen_at (Req 4.2) ——
    # All last_seen_at values are normalized by _parse_entry, so lex compare
    # ≡ chronological compare. When there's a tie we keep the later-seen
    # entry (stable for deterministic parser output).
    by_key: dict[tuple[str, str], LockEntry] = {}
    for entry in parsed:
        existing = by_key.get(entry.primary_key)
        if existing is None:
            by_key[entry.primary_key] = entry
        elif entry.last_seen_at >= existing.last_seen_at:
            logger.warning(
                "install_source: duplicate primary key=%s discarding older plugin_id=%r installed_at=%s",
                entry.primary_key,
                existing.plugin_id,
                existing.installed_at,
            )
            by_key[entry.primary_key] = entry
        else:
            logger.warning(
                "install_source: duplicate primary key=%s discarding older plugin_id=%r installed_at=%s",
                entry.primary_key,
                entry.plugin_id,
                entry.installed_at,
            )

    # —— Top-level timestamps ——
    updated_at = _normalize_ts(data.get("updated_at"), now=now)
    raw_created_at = data.get("created_at")
    if raw_created_at is None:
        created_at: str | None = None
    else:
        created_at = _normalize_ts(raw_created_at, now=now)

    return LockFile(
        schema_version=schema_version,
        entries=tuple(by_key.values()),
        updated_at=updated_at,
        created_at=created_at,
    )


# ---------------------------------------------------------------------------
# Serializer (design §5.2)
# ---------------------------------------------------------------------------


def _serialize_source_detail_for_json(detail: SourceDetail) -> dict[str, Any] | None:
    """Convert a :class:`SourceDetail` to a JSON-ready dict (or ``None``)."""

    if detail is None:
        return None

    if isinstance(detail, SourceDetailMarket):
        # Field order is contractually fixed by design §3.1.3 / Req 2.3 so
        # P1 round-trip can byte-equal the same logical entry across writes.
        # Python 3.7+ dict literals preserve insertion order, and json.dumps
        # honors that order; do not reach for OrderedDict.
        return {
            "plugin_market_id": detail.plugin_market_id,
            "version": detail.version,
            "channel": detail.channel,
            "package_url": detail.package_url,
            "package_sha256": detail.package_sha256,
            "payload_hash": detail.payload_hash,
            "published_at": detail.published_at,
            "previous_version": detail.previous_version,
        }

    if isinstance(detail, SourceDetailImported):
        return {
            "package_filename": detail.package_filename,
            "package_sha256": detail.package_sha256,
        }

    # Defensive: an unknown SourceDetail subclass shouldn't exist, but if
    # one shows up we log and drop it rather than raising.
    logger.warning("install_source: unknown SourceDetail type %r, writing null", type(detail))
    return None


def _serialize_entry_for_json(entry: LockEntry) -> dict[str, Any]:
    """Convert a :class:`LockEntry` to a JSON-ready dict with fixed field order.

    Field order (design §5.2):

        root_id, directory_name, plugin_id, channel, source (= channel),
        reason, bundle_ref, installed_at, updated_at, last_seen_at,
        removed, removed_at (only when removed=True), source_detail,
        [...extra_fields appended last]

    ``source`` always mirrors ``channel`` at write time (Req 3.6) — the
    in-memory model carries only ``channel``.
    """

    out: dict[str, Any] = {
        "root_id": entry.root_id,
        "directory_name": entry.directory_name,
        "plugin_id": entry.plugin_id,
        "channel": entry.channel,
        "source": entry.channel,  # source mirrors channel
        "reason": entry.reason,
        "installed_at": entry.installed_at,
        "updated_at": entry.updated_at,
        "last_seen_at": entry.last_seen_at,
        "removed": entry.removed,
    }

    # Optional for backward-compatible lock-file parsing and stable rewrites
    # of legacy rows. New imported/market installs always populate it.
    if entry.package_id:
        out["package_id"] = entry.package_id
    if entry.profile_dir:
        out["profile_dir"] = entry.profile_dir
    if entry.profile_installed is not None:
        out["profile_installed"] = entry.profile_installed

    # removed_at only present when removed=True.
    if entry.removed:
        out["removed_at"] = entry.removed_at

    # source_detail always present (null for None).
    out["source_detail"] = _serialize_source_detail_for_json(entry.source_detail)

    return out


def _serialize_lock(lock: LockFile) -> bytes:
    """Serialize a :class:`LockFile` snapshot to UTF-8 JSON bytes.

    Deterministic output across writes.
    Entries are sorted by ``(root_id, directory_name)`` lexicographically
    so identical input produces identical output regardless of in-memory
    iteration order.

    The on-disk ``schema_version`` is pinned to ``2`` regardless of the
    in-memory ``LockFile.schema_version`` (Req 2.4): once we write through
    this function the v2 layout is the truth on disk. Reading a v1 lock
    and immediately serializing it (no other writes) is a no-op for
    structural fields — only ``schema_version`` flips and the market
    ``source_detail`` sub-object gains its v2 fields with default values.
    This is the lazy migration path described in design §3.1.5.

    Pure function; safe to call from property tests without a manager.
    """

    out: dict[str, Any] = {"schema_version": 2}
    # created_at only written when set (First_Startup emits it initially;
    # subsequent writes preserve whatever was parsed).
    if lock.created_at is not None:
        out["created_at"] = lock.created_at
    out["updated_at"] = lock.updated_at

    sorted_entries = sorted(
        lock.entries, key=lambda e: (e.root_id, e.directory_name)
    )
    out["entries"] = [_serialize_entry_for_json(e) for e in sorted_entries]

    return json.dumps(out, ensure_ascii=False, indent=2, sort_keys=False).encode("utf-8")


# ---------------------------------------------------------------------------
# HostStateStore projection helpers
# ---------------------------------------------------------------------------


def _resolve_host_store_for_lock_path(lock_path: Path, *, state_root: Path | None = None):
    """Return the :class:`HostStateStore` corresponding to ``lock_path``."""
    from plugin.server.infrastructure.host_state_store import (
        HOST_STATE_FILENAME,
        HostStateStore,
        compute_exec_root_scope,
        get_host_state_store,
    )

    resolved_lock = lock_path.expanduser().resolve(strict=False)
    canonical_lock = resolve_lock_path(state_root=state_root).expanduser().resolve(strict=False)
    if resolved_lock == canonical_lock:
        return get_host_state_store()

    name = resolved_lock.name
    if name == "plugins.lock.json":
        state_path = resolved_lock.with_name(HOST_STATE_FILENAME)
    elif name.startswith("plugins.") and name.endswith(".lock.json"):
        scope = name[len("plugins.") : -len(".lock.json")]
        state_path = resolved_lock.with_name(f"plugin_host_state.{scope}.json")
    elif name.startswith("plugin_host_state") and name.endswith(".json"):
        state_path = resolved_lock
    else:
        scope = compute_exec_root_scope(resolved_lock)
        state_path = resolved_lock.with_name(f"plugin_host_state.{scope}.json")
    return HostStateStore(path=state_path)


def _host_install_dict_to_lock_entry(
    inst: dict[str, Any],
    *,
    fallback_plugin_id: str,
    now: str,
    profile_dirs: dict[tuple[str, str], str],
) -> LockEntry | None:
    root_id_val = inst.get("root_id")
    directory_name = inst.get("rel_code_path")
    if (
        not isinstance(root_id_val, str)
        or root_id_val not in _LEGAL_ROOT_IDS
        or not isinstance(directory_name, str)
        or not directory_name
    ):
        return None
    root_id: RootId = root_id_val  # type: ignore[assignment]
    raw_channel = inst.get("channel")
    channel: Channel = (
        raw_channel
        if isinstance(raw_channel, str) and raw_channel in _LEGAL_CHANNELS
        else ("builtin" if root_id == "builtin" else "manual")
    )  # type: ignore[assignment]
    raw_reason = inst.get("reason")
    reason: Reason = (
        raw_reason
        if isinstance(raw_reason, str) and raw_reason in _LEGAL_REASONS
        else "user_requested"
    )  # type: ignore[assignment]

    if "plugin_id" in inst and isinstance(inst["plugin_id"], str):
        plugin_id = inst["plugin_id"]
    else:
        plugin_id = fallback_plugin_id

    installed_at = _normalize_ts(inst.get("installed_at"), now=now)
    updated_at = _normalize_ts(inst.get("updated_at") or installed_at, now=now)
    last_seen_at = _normalize_ts(inst.get("last_seen_at") or updated_at, now=now)
    removed = bool(inst.get("removed", False))
    raw_removed_at = inst.get("removed_at")
    removed_at = (
        _normalize_ts(raw_removed_at, now=now)
        if removed and raw_removed_at is not None
        else None
    )
    source_detail = _parse_source_detail(
        channel,
        inst.get("source_detail"),
        key=(root_id, directory_name),
        installed_at=installed_at,
        now=now,
    )
    raw_package_id = inst.get("package_id", "")
    package_id = raw_package_id.strip() if isinstance(raw_package_id, str) else ""
    raw_profile_installed = inst.get("profile_installed")
    profile_installed = (
        raw_profile_installed if isinstance(raw_profile_installed, bool) else None
    )
    profile_dir = profile_dirs.get((root_id, directory_name), "")
    return LockEntry(
        root_id=root_id,
        directory_name=directory_name,
        plugin_id=plugin_id,
        channel=channel,
        reason=reason,
        installed_at=installed_at,
        updated_at=updated_at,
        last_seen_at=last_seen_at,
        removed=removed,
        removed_at=removed_at,
        source_detail=source_detail,
        package_id=package_id,
        profile_dir=profile_dir,
        profile_installed=profile_installed,
    )


def _lock_entry_to_host_install_dict(
    entry: LockEntry,
    *,
    existing_vendor_key: str | None = None,
) -> dict[str, Any]:
    from plugin.server.infrastructure.host_state_store import validate_relative_path

    rel_code_path = validate_relative_path(
        entry.directory_name,
        field_name=f"plugins.{entry.plugin_id or entry.directory_name}.install.rel_code_path",
    )
    record: dict[str, Any] = {
        "root_id": entry.root_id,
        "rel_code_path": rel_code_path,
        "channel": entry.channel,
        "reason": entry.reason,
        "source_detail": _serialize_source_detail_for_json(entry.source_detail),
        "vendor_key": existing_vendor_key,
        "installed_at": entry.installed_at,
        "updated_at": entry.updated_at,
        "last_seen_at": entry.last_seen_at,
        "plugin_id": entry.plugin_id,
        "removed": entry.removed,
    }
    if entry.removed:
        record["removed_at"] = entry.removed_at
    if entry.package_id:
        record["package_id"] = entry.package_id
    if entry.profile_installed is not None:
        record["profile_installed"] = entry.profile_installed
    return record


def _lock_file_from_host_state(
    snap: dict[str, Any],
    *,
    now: str,
    profile_dirs: dict[tuple[str, str], str],
) -> LockFile:
    by_key: dict[tuple[str, str], LockEntry] = {}

    def _add(entry: LockEntry | None) -> None:
        if entry is None:
            return
        existing = by_key.get(entry.primary_key)
        if existing is None or entry.last_seen_at >= existing.last_seen_at:
            by_key[entry.primary_key] = entry

    plugins = snap.get("plugins")
    if isinstance(plugins, dict):
        for pid, p_entry in plugins.items():
            if not isinstance(pid, str) or not isinstance(p_entry, dict):
                continue
            inst = p_entry.get("install")
            if isinstance(inst, dict):
                _add(
                    _host_install_dict_to_lock_entry(
                        inst,
                        fallback_plugin_id=pid,
                        now=now,
                        profile_dirs=profile_dirs,
                    )
                )

    aux_entries = snap.get("install_source_aux_entries")
    if isinstance(aux_entries, list):
        for inst in aux_entries:
            if isinstance(inst, dict):
                _add(
                    _host_install_dict_to_lock_entry(
                        inst,
                        fallback_plugin_id=str(inst.get("plugin_id") or ""),
                        now=now,
                        profile_dirs=profile_dirs,
                    )
                )

    meta = snap.get("install_source_meta")
    if isinstance(meta, dict):
        updated_at = _normalize_ts(meta.get("updated_at"), now=now)
        raw_created = meta.get("created_at")
        created_at = _normalize_ts(raw_created, now=now) if raw_created is not None else None
    else:
        updated_at = now
        created_at = None

    return LockFile(
        schema_version=2,
        entries=tuple(by_key.values()),
        updated_at=updated_at,
        created_at=created_at,
    )


def _entry_priority(entry: LockEntry) -> tuple[int, int, str]:
    """Preference order for selecting the primary ``plugins[pid].install`` record."""
    return (
        1 if not entry.removed else 0,
        1 if entry.root_id == "user" else 0,
        entry.updated_at,
    )


def _apply_lock_file_to_host_state(draft: dict[str, Any], lock: LockFile) -> None:
    from plugin.server.infrastructure.host_state_store import (
        make_default_permissions_entry,
        make_default_plugin_entry,
        make_default_runtime_entry,
    )

    plugins = draft["plugins"]
    grouped: dict[str, list[LockEntry]] = {}
    for entry in lock.entries:
        key = (entry.plugin_id or entry.directory_name).strip()
        if not key:
            continue
        grouped.setdefault(key, []).append(entry)

    # Clear install records for plugins no longer present in the lock snapshot,
    # preserving runtime & permissions state.
    for pid in list(plugins.keys()):
        if pid not in grouped:
            p_entry = plugins[pid]
            if isinstance(p_entry, dict) and p_entry.get("install") is not None:
                p_entry["install"] = None
                if (
                    p_entry.get("runtime") == make_default_runtime_entry()
                    and p_entry.get("permissions") == make_default_permissions_entry()
                ):
                    del plugins[pid]

    aux_records: list[dict[str, Any]] = []
    for pid, candidates in sorted(grouped.items()):
        candidates_sorted = sorted(candidates, key=_entry_priority, reverse=True)
        primary = candidates_sorted[0]
        p_entry = plugins.setdefault(pid, make_default_plugin_entry())
        existing_inst = p_entry.get("install")
        existing_vendor_key = (
            existing_inst.get("vendor_key")
            if isinstance(existing_inst, dict)
            and isinstance(existing_inst.get("vendor_key"), str)
            else None
        )
        p_entry["install"] = _lock_entry_to_host_install_dict(
            primary, existing_vendor_key=existing_vendor_key
        )
        for extra in candidates_sorted[1:]:
            aux_records.append(_lock_entry_to_host_install_dict(extra))

    if aux_records:
        draft["install_source_aux_entries"] = aux_records
    else:
        draft.pop("install_source_aux_entries", None)

    draft["install_source_meta"] = {
        "updated_at": lock.updated_at,
        "created_at": lock.created_at,
    }


def _apply_single_entry_to_host_state(
    draft: dict[str, Any],
    entry: LockEntry,
    *,
    updated_at: str,
    created_at: str | None = None,
    superseded_key: tuple[str, str] | None = None,
) -> None:
    """Update only the affected ``(root_id, directory_name)`` / ``plugin_id`` in ``draft``."""
    from plugin.server.infrastructure.host_state_store import (
        make_default_permissions_entry,
        make_default_plugin_entry,
        make_default_runtime_entry,
    )

    plugins = draft["plugins"]
    target_key = entry.primary_key
    target_pid = (entry.plugin_id or entry.directory_name).strip()
    drop_keys: set[tuple[str, str]] = {target_key}
    if superseded_key is not None:
        drop_keys.add(superseded_key)

    vendor_keys: dict[tuple[str, str], str] = {}
    affected_entries: list[LockEntry] = []

    def _collect_vendor_key(inst: dict[str, Any]) -> tuple[str, str] | None:
        root_id_val = inst.get("root_id")
        rel_val = inst.get("rel_code_path")
        if not isinstance(root_id_val, str) or not isinstance(rel_val, str):
            return None
        key = (root_id_val, rel_val)
        vkey = inst.get("vendor_key")
        if isinstance(vkey, str) and vkey:
            vendor_keys[key] = vkey
        return key

    default_runtime = make_default_runtime_entry()
    default_perms = make_default_permissions_entry()
    for pid in list(plugins.keys()):
        p_entry = plugins.get(pid)
        if not isinstance(p_entry, dict):
            continue
        inst = p_entry.get("install")
        if not isinstance(inst, dict):
            continue
        inst_key = _collect_vendor_key(inst)
        raw_inst_pid = inst.get("plugin_id")
        inst_pid = (
            raw_inst_pid.strip()
            if isinstance(raw_inst_pid, str) and raw_inst_pid.strip()
            else pid
        )
        if pid == target_pid or inst_pid == target_pid or (inst_key is not None and inst_key in drop_keys):
            p_entry["install"] = None
            if p_entry.get("runtime") == default_runtime and p_entry.get("permissions") == default_perms:
                del plugins[pid]
            if inst_key not in drop_keys:
                converted = _host_install_dict_to_lock_entry(
                    inst,
                    fallback_plugin_id=pid,
                    now=updated_at,
                    profile_dirs={},
                )
                if converted is not None:
                    affected_entries.append(converted)

    kept_aux: list[dict[str, Any]] = []
    raw_aux = draft.get("install_source_aux_entries")
    if isinstance(raw_aux, list):
        for inst in raw_aux:
            if not isinstance(inst, dict):
                continue
            inst_key = _collect_vendor_key(inst)
            raw_pid = inst.get("plugin_id")
            inst_pid = (
                raw_pid.strip()
                if isinstance(raw_pid, str) and raw_pid.strip()
                else str(inst.get("rel_code_path") or "").strip()
            )
            if inst_pid == target_pid or (inst_key is not None and inst_key in drop_keys):
                if inst_key not in drop_keys:
                    converted = _host_install_dict_to_lock_entry(
                        inst,
                        fallback_plugin_id=inst_pid,
                        now=updated_at,
                        profile_dirs={},
                    )
                    if converted is not None:
                        affected_entries.append(converted)
            else:
                kept_aux.append(inst)

    affected_entries.append(entry)
    grouped: dict[str, list[LockEntry]] = {}
    for item in affected_entries:
        group_key = (item.plugin_id or item.directory_name).strip()
        if not group_key:
            continue
        grouped.setdefault(group_key, []).append(item)

    for group_pid, candidates in sorted(grouped.items()):
        candidates_sorted = sorted(candidates, key=_entry_priority, reverse=True)
        primary = candidates_sorted[0]
        p_entry = plugins.setdefault(group_pid, make_default_plugin_entry())
        existing_inst = p_entry.get("install")
        existing_vkey = (
            existing_inst.get("vendor_key")
            if isinstance(existing_inst, dict) and isinstance(existing_inst.get("vendor_key"), str)
            else vendor_keys.get(primary.primary_key)
        )
        p_entry["install"] = _lock_entry_to_host_install_dict(
            primary,
            existing_vendor_key=existing_vkey,
        )
        for extra in candidates_sorted[1:]:
            kept_aux.append(
                _lock_entry_to_host_install_dict(
                    extra,
                    existing_vendor_key=vendor_keys.get(extra.primary_key),
                )
            )

    if kept_aux:
        draft["install_source_aux_entries"] = kept_aux
    else:
        draft.pop("install_source_aux_entries", None)

    prev_meta = draft.get("install_source_meta")
    effective_created = created_at
    if effective_created is None and isinstance(prev_meta, dict):
        effective_created = prev_meta.get("created_at")
    draft["install_source_meta"] = {
        "updated_at": updated_at,
        "created_at": effective_created,
    }


def _maintenance_mode_error_types() -> tuple[type[BaseException], ...]:
    """Lazily return ``(MaintenanceModeError,)`` when cloudsave_runtime is importable."""
    try:
        from utils.cloudsave_runtime import MaintenanceModeError
    except ImportError:
        return ()
    return (MaintenanceModeError,)


# ---------------------------------------------------------------------------
# InstallSourceManager (backed by HostStateStore)
# ---------------------------------------------------------------------------


class InstallSourceManager:
    """In-memory owner of the install-source snapshot backed by :class:`HostStateStore`.

    Concurrency: writers hold ``self._lock`` for the read-modify-publish
    cycle, atomically persist via :meth:`HostStateStore.mutate`, and replace
    ``self._current`` with a freshly-built :class:`LockFile` in a single
    attribute assignment. Readers dereference ``self._current`` lock-free.

    Degrade:
    * When :class:`HostStateStore` enters uniform fail-closed ``corrupt_locked``
      mode, the manager enters read-only degrade and refuses all writes so
      damaged host state is never overwritten.
    """

    def __init__(
        self,
        *,
        lock_path: Path,
        builtin_root: Path,
        user_root: Path,
        scanner: "PluginDirectoryScanner",
        clock: Callable[[], datetime] | None = None,
        host_state_store: Any = None,
    ) -> None:
        self.lock_path: Path = lock_path
        # Normalise both roots up front so downstream callers can pass
        # relative paths in without surprise. ``strict=False`` keeps us
        # happy when e.g. a fresh test tmp_path hasn't materialised the
        # directory yet.
        self.builtin_root: Path = builtin_root.resolve(strict=False)
        self.user_root: Path = user_root.resolve(strict=False)
        self.scanner: "PluginDirectoryScanner" = scanner
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._host_store = (
            host_state_store
            if host_state_store is not None
            else _resolve_host_store_for_lock_path(lock_path)
        )
        self._profile_dirs: dict[tuple[str, str], str] = {}

        self._lock: threading.RLock = threading.RLock()
        self._read_only: bool = False
        self._degrade_reason: str | None = None
        self._missing_lock_degraded: bool = False
        self._has_verified_snapshot: bool = False
        self._synced_state_rev: int | None = None
        self._synced_store_path: Path | None = None

        # Seed an empty snapshot so readers that fire before ``load()``
        # completes (or in tests that skip ``load``) see a consistent
        # object rather than ``None``. ``load()`` replaces this.
        self._current: LockFile = LockFile(
            schema_version=2,
            entries=(),
            updated_at=self._now_iso(),
            created_at=None,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _now_iso(self) -> str:
        """Return the current clock value normalised to ``_TS_FORMAT``.

        Any ``datetime`` returned by ``self._clock`` is coerced to UTC:
        naive values are interpreted as UTC (mirroring
        :func:`_normalize_ts`) and aware values are ``astimezone``-d to
        UTC. This guarantees string-compare monotonicity even if a
        caller installs a clock that emits local-time values.
        """

        dt = self._clock()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.strftime(_TS_FORMAT)

    def _enter_read_only_degrade(
        self, *, reason: str, missing_lock: bool = False
    ) -> None:
        """Mark the manager as degraded and log at ERROR level (Req 14.2)."""

        self._read_only = True
        self._degrade_reason = reason
        self._missing_lock_degraded = missing_lock
        logger.error("InstallSourceManager degraded: %s", reason)

    def _clear_degrade(self) -> None:
        """Clear degrade state after a successful recovery."""

        self._read_only = False
        self._degrade_reason = None
        self._missing_lock_degraded = False

    # ------------------------------------------------------------------
    # Read-only properties
    # ------------------------------------------------------------------

    @property
    def host_state_store(self) -> Any:
        """Return the backing :class:`HostStateStore` instance."""
        return self._host_store

    @property
    def state_rev(self) -> int:
        """O(1) hot read of the backing :class:`HostStateStore` state revision."""
        return int(self._host_store.state_rev)

    def list_legacy_layout_migrated_ids(self) -> list[str]:
        """Return migrated legacy layout plugin IDs from :class:`HostStateStore`."""
        return self._host_store.list_legacy_layout_migrated_ids()

    def record_legacy_layout_migrated_id(self, plugin_id: str) -> None:
        """Record a migrated legacy layout plugin ID atomically in :class:`HostStateStore`."""
        normalized = str(plugin_id or "").strip()
        if not normalized:
            return

        def _append(draft: dict[str, Any]) -> None:
            ids = list(draft.get("legacy_layout_migrated_ids") or [])
            if normalized not in ids:
                ids.append(normalized)
                ids.sort()
                draft["legacy_layout_migrated_ids"] = ids

        self._host_store.mutate(_append, skip_if_unchanged=True)

    def _remember_profile_dirs(self, lock: LockFile) -> None:
        for entry in lock.entries:
            if entry.profile_dir:
                self._profile_dirs[entry.primary_key] = entry.profile_dir
            else:
                self._profile_dirs.pop(entry.primary_key, None)

    def _persist_lock_to_host_store(self, lock: LockFile) -> None:
        self._remember_profile_dirs(lock)
        self._host_store.mutate(
            lambda draft: _apply_lock_file_to_host_state(draft, lock)
        )
        self._synced_state_rev = int(self._host_store.state_rev)
        self._synced_store_path = self._host_store.path

    def _persist_single_entry_to_host_store_locked(
        self,
        entry: LockEntry,
        *,
        updated_at: str,
        created_at: str | None = None,
        superseded_key: tuple[str, str] | None = None,
    ) -> None:
        if superseded_key is not None and superseded_key != entry.primary_key:
            self._profile_dirs.pop(superseded_key, None)
        if entry.profile_dir:
            self._profile_dirs[entry.primary_key] = entry.profile_dir
        else:
            self._profile_dirs.pop(entry.primary_key, None)

        self._host_store.mutate(
            lambda draft: _apply_single_entry_to_host_state(
                draft,
                entry,
                updated_at=updated_at,
                created_at=created_at,
                superseded_key=superseded_key,
            )
        )
        snap = self._host_store.snapshot()
        self._current = _lock_file_from_host_state(
            snap,
            now=updated_at,
            profile_dirs=self._profile_dirs,
        )
        self._synced_state_rev = int(self._host_store.state_rev)
        self._synced_store_path = self._host_store.path
        self._has_verified_snapshot = True

    def _refresh_projection_if_stale_locked(self) -> None:
        """Keep ``self._current`` aligned with ``self._host_store`` when ``state_rev`` advances.

        Prevents stale in-memory projections after atomic ``HostStateStore.mutate``
        commits (e.g., Phase 2 ``commit_flip`` or Phase 3 rollback flip inside
        :class:`PluginInstallationTransaction` before an explicit :meth:`load`).
        """
        from plugin.server.domain.errors import ServerDomainError

        if self._read_only:
            return

        maintenance_errors = _maintenance_mode_error_types()
        try:
            self._host_store.refresh_if_changed()
        except (ServerDomainError, OSError, *maintenance_errors) as exc:
            self._has_verified_snapshot = False
            self._enter_read_only_degrade(reason=f"host_state_load_failed: {exc}")
            return

        if self._host_store.corrupt_locked:
            err = self._host_store.corrupt_error
            reason = err.code if err is not None else "corrupt_locked"
            self._has_verified_snapshot = False
            self._enter_read_only_degrade(reason=f"host_state_corrupt_locked: {reason}")
            return

        state_path = self._host_store.path
        current_rev = int(self._host_store.state_rev)
        if not state_path.exists() and current_rev == 0:
            # Do not clobber an unpersisted in-memory test LockFile or a
            # previously verified snapshot whose backing file vanished (load()
            # handles self-healing in that case).
            return

        if self._synced_state_rev == current_rev and self._synced_store_path == state_path:
            return

        try:
            snap = self._host_store.snapshot()
        except (ServerDomainError, OSError, *maintenance_errors) as exc:
            self._has_verified_snapshot = False
            self._enter_read_only_degrade(reason=f"host_state_snapshot_failed: {exc}")
            return

        self._current = _lock_file_from_host_state(
            snap, now=self._now_iso(), profile_dirs=self._profile_dirs
        )
        self._synced_state_rev = int(snap.get("state_rev", current_rev))
        self._synced_store_path = state_path
        self._has_verified_snapshot = True
        self._clear_degrade()

    @property
    def is_degraded(self) -> bool:
        """``True`` iff the manager is in read-only degrade."""

        return self._read_only or bool(self._host_store.corrupt_locked)

    @property
    def degrade_reason(self) -> str | None:
        """Human-readable explanation for the current degrade, or ``None``."""

        if self._degrade_reason:
            return self._degrade_reason
        if self._host_store.corrupt_locked:
            err = self._host_store.corrupt_error
            return err.code if err is not None else "corrupt_locked"
        return None

    @property
    def current_updated_at(self) -> str:
        """``updated_at`` of the current :class:`LockFile` snapshot."""

        return self.snapshot().updated_at

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Refresh the install-source snapshot from :class:`HostStateStore`.

        Called at startup and under ``plugin_operation_lock`` to pick up
        cross-process writes via ``HostStateStore.refresh_if_changed()``.
        When ``plugin_host_state.json`` is absent and a legacy lock file exists,
        runs one-time fail-closed :func:`ensure_imported_or_load`.
        """
        from plugin.server.domain.errors import ServerDomainError
        from plugin.server.infrastructure.legacy_host_state_import import (
            ensure_imported_or_load,
        )

        maintenance_errors = _maintenance_mode_error_types()
        with self._lock:
            now = self._now_iso()
            state_path = self._host_store.path
            try:
                if not state_path.exists() and self.lock_path.exists():
                    ensure_imported_or_load(
                        self._host_store,
                        data_root=state_path.parent,
                        lock_path=self.lock_path,
                        user_exec_root=self.user_root,
                    )
                else:
                    self._host_store.refresh_if_changed()
            except (ServerDomainError, OSError, *maintenance_errors) as exc:
                self._has_verified_snapshot = False
                self._enter_read_only_degrade(reason=f"host_state_load_failed: {exc}")
                return

            if self._host_store.corrupt_locked:
                err = self._host_store.corrupt_error
                reason = err.code if err is not None else "corrupt_locked"
                self._has_verified_snapshot = False
                self._enter_read_only_degrade(reason=f"host_state_corrupt_locked: {reason}")
                return

            try:
                snap = self._host_store.snapshot()
            except (ServerDomainError, OSError, *maintenance_errors) as exc:
                self._has_verified_snapshot = False
                self._enter_read_only_degrade(reason=f"host_state_snapshot_failed: {exc}")
                return

            if not state_path.exists():
                if self._has_verified_snapshot:
                    # Runtime host state file vanished after earlier load:
                    # self-heal by persisting the current verified snapshot.
                    try:
                        self._persist_lock_to_host_store(self._current)
                    except (ServerDomainError, OSError, *maintenance_errors) as exc:
                        self._enter_read_only_degrade(
                            reason=f"host_state_missing: {state_path} ({exc})",
                            missing_lock=True,
                        )
                        return
                    self._clear_degrade()
                    self._has_verified_snapshot = True
                    return

                self._current = LockFile(
                    schema_version=2,
                    entries=(),
                    updated_at=now,
                    created_at=now,
                )
                self._synced_state_rev = int(snap.get("state_rev", 0))
                self._synced_store_path = state_path
                self._has_verified_snapshot = False
                self._clear_degrade()
                logger.info(
                    "InstallSourceManager: First_Startup (host state missing) path=%s",
                    state_path,
                )
                return

            self._current = _lock_file_from_host_state(
                snap, now=now, profile_dirs=self._profile_dirs
            )
            self._synced_state_rev = int(snap.get("state_rev", 0))
            self._synced_store_path = state_path
            self._has_verified_snapshot = True
            self._clear_degrade()

    def save(self) -> None:
        """Persist the current snapshot atomically into :class:`HostStateStore`.

        No-op when ``is_degraded`` is True: a degraded manager must not
        overwrite a damaged or locked host state file.
        """

        with self._lock:
            if self.is_degraded:
                logger.debug("InstallSourceManager: save skipped (degraded)")
                return
            self._persist_lock_to_host_store(self._current)
            self._has_verified_snapshot = True

    # ------------------------------------------------------------------
    # Reconcile (design §6.2 / §6.3)
    # ------------------------------------------------------------------

    def reconcile(self) -> None:
        """Run one three-way diff pass over scanner ↔ in-memory snapshot.

        Implements the design §6.2 pseudocode. Pure CPU work under
        ``self._lock``: we read the current snapshot, call
        ``self.scanner.scan()`` (which touches the filesystem but is
        independent of the snapshot), diff the two, and publish a fresh
        :class:`LockFile` in a single attribute assignment (Fix 2).

        Three kinds of structural change trigger a write:

        * **Add** (disk dir has no lock entry) — seeded via
          :meth:`_seed_entry` with channel derived from ``root_id``
          (``builtin`` → ``"builtin"`` per Req 5.1, ``user`` →
          ``"manual"`` per Req 11.1).
        * **Resurrect** (lock entry has ``removed=True`` but the dir is
          back) — clears ``removed`` / ``removed_at`` and refreshes
          ``last_seen_at`` + ``updated_at`` while preserving
          ``channel`` / ``reason`` / ``installed_at`` / ``bundle_ref``
          (Req 7.4).
        * **Soft delete** (lock entry is live but the dir disappeared)
          — sets ``removed=True`` + ``removed_at=now`` + ``updated_at=now``
          (Req 8.1).

        Two cases are special:

        * ``plugin_id`` backfill — if the lock entry's ``plugin_id`` is
          ``""`` (Fix 1 placeholder) and the scanner now has a real id,
          we patch it in and count the pass as dirty.
        * **No change** — platform-stable entries are carried over
          verbatim (``new_entries[key] = prev``) without touching
          ``last_seen_at``. This is the Fix 4 dirty-check semantics:
          if the whole pass is all-no-change we skip ``save()`` entirely
          and leave ``self._current.updated_at`` alone so the on-disk
          mtime stays put.

        First_Startup: when ``load()`` seeded an empty snapshot with
        ``created_at = now``, branch A naturally walks every disk
        directory through :meth:`_seed_entry` and the trailing
        ``save()`` drops a fully-populated lock file (Req 6.5).
        """

        with self._lock:
            for attempt in range(2):
                if self._missing_lock_degraded and self._host_store.path.exists():
                    self.load()
                self._refresh_projection_if_stale_locked()

                old_lock = self._current
                disc = self.scanner.scan()
                disc_by_key: dict[tuple[str, str], "DiscoveredPlugin"] = {
                    (d.root_id, d.directory_name): d for d in disc
                }
                entries_by_key: dict[tuple[str, str], LockEntry] = {
                    e.primary_key: e for e in old_lock.entries
                }
                now = self._now_iso()
                new_entries: dict[tuple[str, str], LockEntry] = {}

                # —— Branch A: disk exists ——
                for key, d in disc_by_key.items():
                    prev = entries_by_key.get(key)
                    if prev is None:
                        # Brand-new directory — seed channel from root_id.
                        new_entries[key] = self._seed_entry(d, now)
                    elif prev.removed:
                        # Resurrect: preserve channel / source / reason /
                        # installed_at / bundle_ref; clear removed flags and
                        # refresh seen + updated.
                        new_entries[key] = dataclasses.replace(
                            prev,
                            removed=False,
                            removed_at=None,
                            last_seen_at=now,
                            updated_at=now,
                        )
                    elif not prev.plugin_id and d.plugin_id:
                        # Scanner just learned the plugin's real id — patch it.
                        new_entries[key] = dataclasses.replace(
                            prev,
                            plugin_id=d.plugin_id,
                            last_seen_at=now,
                            updated_at=now,
                        )
                    else:
                        # Stable: refresh last_seen_at so we have a
                        # "still present" heartbeat.
                        new_entries[key] = dataclasses.replace(
                            prev,
                            last_seen_at=now,
                        )

                # —— Branch B: lock has entry, disk doesn't ——
                for key, prev in entries_by_key.items():
                    if key in new_entries:
                        continue
                    if prev.removed:
                        # Already soft-deleted — preserve as-is (idempotent).
                        new_entries[key] = prev
                    else:
                        # Directory just disappeared — soft delete.
                        new_entries[key] = dataclasses.replace(
                            prev,
                            removed=True,
                            removed_at=now,
                            updated_at=now,
                        )

                new_lock = dataclasses.replace(
                    old_lock,
                    entries=tuple(new_entries.values()),
                    updated_at=now,
                )
                if self.is_degraded:
                    # Ordinary degrade (e.g. corrupt_locked / read_failed):
                    # still surface scanned plugins in memory without touching
                    # the on-disk host state file.
                    self._current = new_lock
                    return

                self._persist_lock_to_host_store(new_lock)
                self._current = new_lock
                self._has_verified_snapshot = True
                return

    # ------------------------------------------------------------------
    # Write-path helpers (tasks 2.4 / 2.5)
    # ------------------------------------------------------------------

    def _publish_or_reload_locked(self, new_lock: LockFile) -> bool:
        """Persist ``new_lock`` to :class:`HostStateStore` before publishing."""
        if self.is_degraded:
            logger.debug("InstallSourceManager: save skipped (degraded)")
            return True
        self._persist_lock_to_host_store(new_lock)
        self._has_verified_snapshot = True
        self._current = new_lock
        return True

    def _publish_single_entry_locked(
        self,
        entry: LockEntry,
        *,
        updated_at: str,
        created_at: str | None = None,
        superseded_key: tuple[str, str] | None = None,
    ) -> bool:
        """Persist a single entry to :class:`HostStateStore` before publishing."""
        if self.is_degraded:
            logger.debug("InstallSourceManager: save skipped (degraded)")
            return True
        self._persist_single_entry_to_host_store_locked(
            entry,
            updated_at=updated_at,
            created_at=created_at,
            superseded_key=superseded_key,
        )
        return True

    def _publish(self, new_lock: LockFile) -> None:
        if not self._publish_or_reload_locked(new_lock):
            raise OSError(f"lock file concurrently reappeared at {self.lock_path}")

    @staticmethod
    def _find_entry(
        lock: LockFile, root_id: RootId, directory_name: str
    ) -> LockEntry | None:
        """Return the entry with primary key ``(root_id, directory_name)`` or ``None``.

        Linear scan is fine here: ``entries`` is at most a few hundred
        rows in practice, and the write path is cold (user-triggered
        install / market install). A dict index would have to be rebuilt
        every time :attr:`_current` is replaced anyway.
        """

        for e in lock.entries:
            if e.root_id == root_id and e.directory_name == directory_name:
                return e
        return None

    @staticmethod
    def _replace_entry(
        old_lock: LockFile, new_entry: LockEntry, *, updated_at: str
    ) -> LockFile:
        """Return a new :class:`LockFile` with ``new_entry`` upserted at its primary key.

        Any existing entry with the same primary key is dropped; the new
        entry is appended to the end. Serializer (design §5.2) re-sorts by
        ``(root_id, directory_name)`` on write, so callers do not need to
        preserve ordering here. The top-level ``updated_at`` is bumped to
        the provided value.
        """

        key = new_entry.primary_key
        kept = [e for e in old_lock.entries if e.primary_key != key]
        kept.append(new_entry)
        return dataclasses.replace(
            old_lock,
            entries=tuple(kept),
            updated_at=updated_at,
        )

    # ------------------------------------------------------------------
    # Write path: record_import (design §7.4 / task 2.4)
    # ------------------------------------------------------------------

    def record_import(
        self,
        *,
        directory_path: Path,
        package_filename: str,
        package_sha256: str,
        package_id: str = "",
        profile_dir: str = "",
    ) -> None:
        """Record an ``imported`` install in the lock snapshot (Req 9.*).

        Flow (design §7.4):

        1. Resolve ``(root_id, directory_name)`` via
           :func:`classify_plugin_path` (Fix 3). Paths outside either
           root raise ``InstallSourceError("PATH_OUTSIDE_ROOTS", ...)``
           and are surfaced to the caller (``PluginCliService`` treats
           them as non-fatal warnings — see design §7.2).
        2. Read ``plugin_id`` eagerly from ``plugin.toml`` via
           :meth:`PluginDirectoryScanner._load_plugin_id` (Fix 1). The
           helper is best-effort and returns ``""`` on any failure, so
           it's safe to call before the builtin guard below.
        3. If the target dir lives under ``builtin_root``, reject with
           ``InstallSourceError("BUILTIN_CHANNEL_LOCKED", ...)`` at
           ERROR log level (Fix 12 / Req 5.2). Builtin entries are
           write-protected from the record paths; they can only be
           mutated by the reconciler's soft-delete/resurrect branches.
        4. Build the new :class:`LockEntry` under ``self._lock``:

           * **New entry**: all three timestamps set to a single ``now``
             (Req 9.4 / 9.5).
           * **Existing entry**: ``installed_at`` is preserved (Req 9.4
             idempotence guarantee); only ``channel="imported"``,
             ``source_detail``, ``plugin_id`` (if newly read is
             non-empty), ``updated_at``, and ``last_seen_at`` change.
             The entry is also un-soft-deleted
             (``removed=False`` / ``removed_at=None``) so a directory
             that disappeared and was re-imported comes back live.

        5. Publish via :meth:`_replace_entry` + single-assignment to
           ``self._current`` (Fix 2) and persist via :meth:`save`.
        """

        # Step 1: classify. PATH_OUTSIDE_ROOTS bubbles up to the caller.
        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
        )

        # Step 2: read plugin_id eagerly (Fix 1). Imported lazily here
        # to avoid a circular import — ``scanner.py`` imports
        # :class:`InstallSourceError` and :func:`classify_plugin_path`
        # from this module.
        from plugin.server.application.install_source.scanner import (
            PluginDirectoryScanner,
        )

        plugin_id = PluginDirectoryScanner._load_plugin_id(directory_path)

        # Step 3: builtin guard (Fix 12 / Req 5.2).
        if root_id == "builtin":
            logger.error(
                "InstallSourceManager.record_import: builtin channel is locked "
                "(directory=%s, plugin_id=%r)",
                directory_name,
                plugin_id,
            )
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                (
                    f"builtin plugin {directory_name} cannot be set to "
                    "channel=imported"
                ),
                details={
                    "directory_name": directory_name,
                    "plugin_id": plugin_id,
                    "target_channel": "imported",
                },
            )

        detail = SourceDetailImported(
            package_filename=package_filename,
            package_sha256=package_sha256,
        )

        # Step 4 + 5: build new entry under the lock and publish.
        with self._lock:
            for _attempt in range(2):
                if self._missing_lock_degraded and self._host_store.path.exists():
                    self.load()
                self._refresh_projection_if_stale_locked()
                old_lock = self._current
                now = self._now_iso()
                existing = self._find_entry(old_lock, root_id, directory_name)

                if existing is None:
                    new_entry = LockEntry(
                        root_id=root_id,
                        directory_name=directory_name,
                        plugin_id=plugin_id,
                        channel="imported",
                        reason="user_requested",
                        installed_at=now,
                        updated_at=now,
                        last_seen_at=now,
                        removed=False,
                        removed_at=None,
                        source_detail=detail,
                        package_id=package_id,
                        profile_dir=profile_dir,
                        profile_installed=bool(profile_dir),
                    )
                else:
                    # Idempotent overwrite: preserve installed_at (Req 9.4)
                    # and only upgrade plugin_id when we've actually read a
                    # non-empty value — never regress a known id back to "".
                    manual_takeover = existing.channel == "manual" and not existing.removed
                    new_entry = dataclasses.replace(
                        existing,
                        plugin_id=plugin_id or existing.plugin_id,
                        channel="imported",
                        source_detail=detail,
                        updated_at=now,
                        last_seen_at=now,
                        removed=False,
                        removed_at=None,
                        package_id=package_id or (
                            "" if manual_takeover else existing.package_id
                        ),
                        profile_dir=profile_dir or (
                            existing.profile_dir
                            if not manual_takeover
                            and not existing.removed
                            and existing.profile_installed is True
                            else ""
                        ),
                        # Carry the tri-state forward: collapsing a legacy ``None``
                        # row to ``False`` would make deletion skip the inferred
                        # profile it still owns on disk.
                        profile_installed=(
                            True
                            if profile_dir
                            else (
                                False
                                if manual_takeover
                                else existing.profile_installed
                                if not existing.removed
                                else False
                            )
                        ),
                    )

                if self._publish_single_entry_locked(
                    new_entry,
                    updated_at=now,
                    created_at=old_lock.created_at,
                ):
                    return
            raise OSError(f"lock file concurrently reappeared at {self.lock_path}")

    # ------------------------------------------------------------------
    # Write path: record_market (design §8.2 / task 2.5)
    # ------------------------------------------------------------------

    def record_market(
        self,
        *,
        directory_path: Path,
        plugin_market_id: str,
        version: str,
        package_url: str,
        package_id: str = "",
        profile_dir: str = "",
    ) -> None:
        """Record a ``market`` install in the lock snapshot (Req 10.*).

        Structural mirror of :meth:`record_import` — same classification,
        same ``plugin_id`` eager-read (Fix 1), same builtin guard (Fix 12 /
        Req 5.2), same idempotence contract (Req 10.4) — but writes a
        :class:`SourceDetailMarket` and pins ``channel="market"``.

        Flow (design §8.2):

        1. Resolve ``(root_id, directory_name)`` via
           :func:`classify_plugin_path` (Fix 3). ``PATH_OUTSIDE_ROOTS``
           bubbles up to the caller.
        2. Read ``plugin_id`` eagerly from ``plugin.toml`` via
           :meth:`PluginDirectoryScanner._load_plugin_id` (Fix 1).
        3. Reject if the target dir lives under ``builtin_root``
           (``BUILTIN_CHANNEL_LOCKED``, ERROR log level). The details
           dict carries ``target_channel="market"`` so the caller can
           distinguish this from the ``record_import`` variant.
        4. Build :class:`SourceDetailMarket` with
           ``previous_version=None`` — v1 does not track prior versions
           on the write path (Req 10.5); any upgrade history lives in
           the market backend, not here.
        5. Upsert under ``self._lock``:

           * **New entry**: all three timestamps set to a single ``now``
             (Req 10.6 / 10.7).
           * **Existing entry**: ``installed_at`` preserved (Req 10.4
             idempotence); ``channel="market"``, ``source_detail``,
             ``plugin_id`` (when newly-read is non-empty), ``updated_at``,
             and ``last_seen_at`` updated. The entry is also
             un-soft-deleted. This path also covers the legitimate
             ``channel="imported" → "market"`` overwrite: after Fix 8
             the upload-and-install pipeline no longer double-writes,
             but manual admin recovery / legacy lock files can still
             land on a prior ``imported`` row and we promote it
             in-place.
        6. Publish via :meth:`_replace_entry` + single-assignment (Fix 2)
           and persist via :meth:`save`.
        """

        # Step 1: classify. PATH_OUTSIDE_ROOTS bubbles up to the caller.
        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
        )

        # Step 2: read plugin_id eagerly (Fix 1). Imported lazily here
        # to avoid a circular import with ``scanner.py``.
        from plugin.server.application.install_source.scanner import (
            PluginDirectoryScanner,
        )

        plugin_id = PluginDirectoryScanner._load_plugin_id(directory_path)

        # Step 3: builtin guard (Fix 12 / Req 5.2).
        if root_id == "builtin":
            logger.error(
                "InstallSourceManager.record_market: builtin channel is locked "
                "(directory=%s, plugin_id=%r)",
                directory_name,
                plugin_id,
            )
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                (
                    f"builtin plugin {directory_name} cannot be set to "
                    "channel=market"
                ),
                details={
                    "directory_name": directory_name,
                    "plugin_id": plugin_id,
                    "target_channel": "market",
                },
            )

        # Step 4: build the market source_detail. ``previous_version`` is
        # computed inside the lock block below, after we know the existing
        # entry (if any), so an upgrade captures the old version.

        # Step 5 + 6: upsert under the lock and publish.
        with self._lock:
            for _attempt in range(2):
                if self._missing_lock_degraded and self._host_store.path.exists():
                    self.load()
                self._refresh_projection_if_stale_locked()
                old_lock = self._current
                now = self._now_iso()
                existing = self._find_entry(old_lock, root_id, directory_name)
                manual_takeover = bool(
                    existing is not None
                    and not existing.removed
                    and existing.channel == "manual"
                )

                # Compute previous_version: capture the old market version
                # when this is a genuine upgrade (different version string).
                # Imported → market promotion and first install both leave
                # previous_version=None — there's no prior market version to
                # record.
                previous_version: str | None = None
                if (
                    existing is not None
                    and isinstance(existing.source_detail, SourceDetailMarket)
                    and existing.source_detail.version
                    and existing.source_detail.version != version
                ):
                    previous_version = existing.source_detail.version

                detail = SourceDetailMarket(
                    plugin_market_id=plugin_market_id,
                    version=version,
                    package_url=package_url,
                    # v2 defaults: legacy record_market is kept for back-compat
                    # with the old test surface; production callers should use
                    # record_market_install / record_market_upgrade which carry
                    # the full evidence (sha256, payload_hash, channel, published_at).
                    package_sha256="",
                    payload_hash=None,
                    channel="stable",
                    published_at=now,
                    previous_version=previous_version,
                )

                if existing is None:
                    new_entry = LockEntry(
                        root_id=root_id,
                        directory_name=directory_name,
                        plugin_id=plugin_id,
                        channel="market",
                        reason="user_requested",
                        installed_at=now,
                        updated_at=now,
                        last_seen_at=now,
                        removed=False,
                        removed_at=None,
                        source_detail=detail,
                        package_id=package_id,
                        profile_dir=profile_dir,
                        profile_installed=bool(profile_dir),
                    )
                else:
                    # Idempotent overwrite: preserve installed_at (Req 10.4)
                    # and only upgrade plugin_id when we've actually read a
                    # non-empty value — never regress a known id back to "".
                    # This branch also covers the imported → market promotion
                    # case called out in the docstring.
                    new_entry = dataclasses.replace(
                        existing,
                        plugin_id=plugin_id or existing.plugin_id,
                        channel="market",
                        source_detail=detail,
                        updated_at=now,
                        last_seen_at=now,
                        removed=False,
                        removed_at=None,
                        package_id=package_id or (
                            "" if manual_takeover else existing.package_id
                        ),
                        profile_dir=profile_dir,
                        profile_installed=bool(profile_dir),
                    )

                if self._publish_single_entry_locked(
                    new_entry,
                    updated_at=now,
                    created_at=old_lock.created_at,
                ):
                    return
            raise OSError(f"lock file concurrently reappeared at {self.lock_path}")

    # ------------------------------------------------------------------
    # Write path: record_market_install / record_market_upgrade (design §3.2)
    # ------------------------------------------------------------------

    def _build_market_detail_with_warnings(
        self,
        market_detail: dict[str, Any],
        *,
        previous_version: str | None,
        now: str,
    ) -> tuple[SourceDetailMarket, list[str]]:
        """Build a ``SourceDetailMarket`` from a v2 ``market_detail`` dict.

        Required keys: ``plugin_market_id`` / ``version`` / ``package_url`` —
        callers should validate these before invoking; we read defensively
        here too. v2 fields that are missing or invalid get the same defaults
        as :func:`_parse_source_detail` (Req 2.2). Returns the dataclass plus
        a list of human-readable warning strings (currently only emitted
        when ``package_sha256`` is missing or invalid; per Req 4.6 the lock
        still writes ``""`` and the caller surfaces an
        ``install_source_warning`` to the user).
        """

        warnings: list[str] = []

        sha = _coerce_sha256(market_detail.get("package_sha256"))
        if not sha:
            # Empty package_sha256 is a legitimate v1 / partial-write case
            # but the user deserves to know we couldn't pin the package.
            warnings.append(
                "lock entry written with empty package_sha256 — "
                "package integrity cannot be verified offline"
            )

        published_at = _coerce_published_at(
            market_detail.get("published_at"),
            fallback=now,
            now=now,
        )

        return (
            SourceDetailMarket(
                plugin_market_id=str(market_detail.get("plugin_market_id", "")),
                version=str(market_detail.get("version", "")),
                package_url=str(market_detail.get("package_url", "")),
                package_sha256=sha,
                payload_hash=_coerce_optional_str(market_detail.get("payload_hash")),
                channel=_coerce_channel(market_detail.get("channel")),
                published_at=published_at,
                previous_version=previous_version,
            ),
            warnings,
        )

    def _record_market_common(
        self,
        *,
        root_id: RootId,
        directory_name: str,
        plugin_id: str,
        market_detail: dict[str, Any],
        is_upgrade: bool,
        package_id: str = "",
        profile_dir: str = "",
    ) -> tuple[LockEntry, list[str]]:
        """Shared body of :meth:`record_market_install` / :meth:`record_market_upgrade`.

        Difference: ``is_upgrade`` controls whether the prior entry's
        ``version`` is captured into the new entry's ``previous_version``
        and whether ``installed_at`` is preserved (upgrade) or refreshed
        (install).
        """

        # Builtin guard mirrors :meth:`record_market` — builtin entries
        # cannot be promoted to ``channel="market"`` (Req 5.2 / Fix 12).
        if root_id == "builtin":
            logger.error(
                "InstallSourceManager.record_market_%s: builtin channel is locked "
                "(directory=%s, plugin_id=%r)",
                "upgrade" if is_upgrade else "install",
                directory_name,
                plugin_id,
            )
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                f"builtin plugin {directory_name} cannot be set to channel=market",
                details={
                    "directory_name": directory_name,
                    "plugin_id": plugin_id,
                    "target_channel": "market",
                },
            )

        with self._lock:
            if self._missing_lock_degraded and self._host_store.path.exists():
                self.load()
            self._refresh_projection_if_stale_locked()
            if self.is_degraded:
                raise InstallSourceError(
                    "INSTALL_SOURCE_READ_ONLY",
                    "Market source metadata cannot be changed while the lock is degraded",
                    details={
                        "plugin_id": plugin_id,
                        "root_id": root_id,
                        "directory_name": directory_name,
                        "reason": self.degrade_reason or "read_only_degrade",
                    },
                )
            old_lock = self._current
            now = self._now_iso()
            existing = self._find_entry(old_lock, root_id, directory_name)
            superseded_key: tuple[str, str] | None = None
            if existing is None and is_upgrade and root_id == "user" and plugin_id:
                active_matches = [
                    e
                    for e in old_lock.entries
                    if not e.removed and e.root_id == "user" and e.plugin_id == plugin_id
                ]
                if len(active_matches) == 1:
                    existing = active_matches[0]
                    superseded_key = existing.primary_key
            manual_takeover = (
                existing is not None
                and existing.channel == "manual"
                and not existing.removed
            )

            previous_version: str | None = None
            installed_at = now
            if existing is not None:
                # Per design §3.2.2, upgrade preserves installed_at as
                # "I've had this directory since at least…"; install
                # refreshes it because the semantic is "fresh install".
                # When existing entry has been soft-removed we still
                # treat it as if it never existed for installed_at
                # purposes — a brand-new install gets ``now``.
                if is_upgrade and not existing.removed:
                    installed_at = existing.installed_at
                    if isinstance(existing.source_detail, SourceDetailMarket):
                        previous_version = existing.source_detail.version

            detail, warnings = self._build_market_detail_with_warnings(
                market_detail,
                previous_version=previous_version,
                now=now,
            )

            new_entry = LockEntry(
                root_id=root_id,
                directory_name=directory_name,
                plugin_id=plugin_id,
                channel="market",
                reason="user_requested",
                installed_at=installed_at,
                updated_at=now,
                last_seen_at=now,
                removed=False,
                removed_at=None,
                source_detail=detail,
                package_id=package_id
                or (
                    existing.package_id
                    if existing is not None and not manual_takeover
                    else ""
                ),
                profile_dir=profile_dir or (
                    existing.profile_dir
                    if is_upgrade
                    and existing is not None
                    and not manual_takeover
                    and existing.profile_installed is True
                    else ""
                ),
                # Carry the tri-state forward: collapsing a legacy ``None``
                # row to ``False`` would make deletion skip the inferred
                # profile it still owns on disk.
                profile_installed=(
                    True
                    if profile_dir
                    else (
                        existing.profile_installed
                        if is_upgrade
                        and existing is not None
                        and not manual_takeover
                        else False
                    )
                ),
            )

            try:
                self._persist_single_entry_to_host_store_locked(
                    new_entry,
                    updated_at=now,
                    created_at=old_lock.created_at,
                    superseded_key=superseded_key,
                )
            except Exception as exc:
                self._current = old_lock
                raise InstallSourceError(
                    "lock_write_failed",
                    f"failed to write lock for {plugin_id} "
                    f"{'upgrade' if is_upgrade else 'install'}: {exc}",
                    details={
                        "plugin_id": plugin_id,
                        "root_id": root_id,
                        "directory_name": directory_name,
                    },
                ) from exc

            return new_entry, warnings

    def record_market_install(
        self,
        *,
        root_id: RootId,
        directory_name: str,
        plugin_id: str,
        market_detail: dict[str, Any],
        package_id: str = "",
        profile_dir: str = "",
    ) -> tuple[LockEntry, list[str]]:
        """Record a fresh ``channel="market"`` install (design §3.2 / Req 4).

        Always sets ``previous_version=None`` and refreshes ``installed_at``
        to the current clock value — the semantic is "this directory is
        being installed fresh" even when an old entry exists at the same
        primary key (in which case the old entry is overwritten so it
        doesn't leave a zombie behind, but its version is *not* recorded
        as ``previous_version`` because that's the upgrade story).

        ``market_detail`` schema (design §3.2.1):

        - ``plugin_market_id`` *(required)*
        - ``version`` *(required)*
        - ``package_url`` *(required)*
        - ``channel`` *(optional, defaults to "stable")*
        - ``package_sha256`` *(optional, defaults to "" with warning)*
        - ``payload_hash`` *(optional, defaults to None)*
        - ``published_at`` *(optional, defaults to now)*

        Returns the newly written ``LockEntry`` plus a list of warning
        messages the caller should attach to its API response (currently
        only "missing package_sha256" — Req 4.6).

        Raises :class:`InstallSourceError` with code:

        - ``"BUILTIN_CHANNEL_LOCKED"`` if ``root_id == "builtin"`` (Req 5.2)
        - ``"lock_write_failed"`` if serialization or atomic write fails (Req 10.4)

        This method **does not** start or stop the plugin lifecycle — that
        is the caller's responsibility (R4.8 / design §3.2.3).
        """

        return self._record_market_common(
            root_id=root_id,
            directory_name=directory_name,
            plugin_id=plugin_id,
            market_detail=market_detail,
            is_upgrade=False,
            package_id=package_id,
            profile_dir=profile_dir,
        )

    def record_market_upgrade(
        self,
        *,
        root_id: RootId,
        directory_name: str,
        plugin_id: str,
        market_detail: dict[str, Any],
        package_id: str = "",
        profile_dir: str = "",
    ) -> tuple[LockEntry, list[str]]:
        """Record a ``channel="market"`` upgrade (design §3.2 / Req 4).

        When an active (non-removed) entry already exists at the same
        primary key:

        - if its ``source_detail`` is :class:`SourceDetailMarket`,
          ``new_entry.source_detail.previous_version`` captures
          ``old.source_detail.version``;
        - regardless of channel, ``new_entry.installed_at`` is preserved
          from the old entry ("I've had this directory since at least…");
        - ``updated_at`` and ``last_seen_at`` are bumped to the current clock.

        When no active old entry exists (no entry, or only a soft-removed
        one), this method is *equivalent* to :meth:`record_market_install`:
        ``previous_version=None`` and ``installed_at=now``.

        ``market_detail`` schema and error codes are identical to
        :meth:`record_market_install`.
        """

        return self._record_market_common(
            root_id=root_id,
            directory_name=directory_name,
            plugin_id=plugin_id,
            market_detail=market_detail,
            is_upgrade=True,
            package_id=package_id,
            profile_dir=profile_dir,
        )

    def restore_entry_for_rollback(self, entry: LockEntry) -> None:
        """Restore one exact pre-upgrade entry without clobbering other rows.

        Market upgrade writes the replacement entry before lifecycle restart.
        If that restart fails, filesystem rollback must restore this lock row
        as part of the same transaction. Replacing only the matching primary
        key preserves unrelated install-source updates. When the current
        row already equals ``entry`` nothing is written.
        """

        with self._lock:
            for _attempt in range(2):
                if self._missing_lock_degraded and self._host_store.path.exists():
                    self.load()
                self._refresh_projection_if_stale_locked()
                old_lock = self._current
                if self._find_entry(old_lock, entry.root_id, entry.directory_name) == entry:
                    # Never changed (e.g. the replacement's own write failed):
                    # nothing to write back.
                    return
                now = self._now_iso()
                try:
                    if self._publish_single_entry_locked(
                        entry,
                        updated_at=now,
                        created_at=old_lock.created_at,
                    ):
                        return
                except Exception as exc:
                    self._current = old_lock
                    raise InstallSourceError(
                        "lock_write_failed",
                        f"failed to restore install-source entry for {entry.plugin_id}: {exc}",
                        details={
                            "plugin_id": entry.plugin_id,
                            "root_id": entry.root_id,
                            "directory_name": entry.directory_name,
                        },
                    ) from exc
            raise InstallSourceError(
                "lock_write_failed",
                f"failed to restore install-source entry for {entry.plugin_id}: lock file concurrently reappeared",
                details={
                    "plugin_id": entry.plugin_id,
                    "root_id": entry.root_id,
                    "directory_name": entry.directory_name,
                },
            )

    def package_id_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
    ) -> str:
        """Return the recorded profile key for a plugin directory.

        ``include_removed`` lets deletion cleanup retry an earlier failed
        profile removal after the lock entry has already been soft-deleted.
        """

        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
        )
        entry = self._find_entry(self.snapshot(), root_id, directory_name)
        if entry is None or (entry.removed and not include_removed):
            return ""
        return entry.package_id

    def entry_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
        snapshot: LockFile | None = None,
        path_resolved: bool = False,
    ) -> LockEntry | None:
        """Return the install-source entry identified by its full path key.

        ``directory_name`` is only unique within a plugin root, so callers
        which must reason about ownership should use this method instead of
        matching entry names themselves. ``snapshot`` (from :meth:`snapshot`)
        reads that snapshot instead of the current one. ``path_resolved``:
        ``directory_path`` is already resolved and is classified as given.
        """
        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
            already_resolved=path_resolved,
        )
        current = self.snapshot() if snapshot is None else snapshot
        entry = self._find_entry(current, root_id, directory_name)
        if entry is None or (entry.removed and not include_removed):
            return None
        return entry

    def profile_dir_for_directory(
        self,
        directory_path: Path,
        *,
        include_removed: bool = False,
    ) -> str:
        """Return the recorded profile location for a plugin directory."""

        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
        )
        entry = self._find_entry(self.snapshot(), root_id, directory_name)
        if entry is None or (entry.removed and not include_removed):
            return ""
        return entry.profile_dir

    def find_active_market_entry(self, plugin_ref: str) -> LockEntry | None:
        """Return the active (non-removed) market entry for ``plugin_ref``, if any.

        ``plugin_ref`` may be either the unpacked ``plugin.toml`` id **or**
        the Market-side numeric/string ``plugin_market_id`` stored in the
        lock entry's ``source_detail``.
        """

        if not plugin_ref:
            return None
        for entry in self.snapshot().entries:
            if entry.removed:
                continue
            if entry.channel != "market":
                continue
            if entry.plugin_id == plugin_ref:
                return entry
            detail = entry.source_detail
            if isinstance(detail, SourceDetailMarket):
                if detail.plugin_market_id == plugin_ref:
                    return entry
        return None

    def find_active_user_entry(self, plugin_ref: str) -> LockEntry | None:
        """Return the exact active user candidate for a plugin reference.

        Unlike :meth:`find_active_market_entry`, this lookup deliberately
        includes ``manual`` and ``imported`` channels so a replacement plan
        can bind confirmation to the ownership state it is about to change.
        Market entries retain the legacy ``plugin_market_id`` fallback used by
        clients which do not send ``expected_plugin_toml_id``.
        """

        if not plugin_ref:
            return None
        matches: list[LockEntry] = []
        for entry in self.snapshot().entries:
            if entry.removed or entry.root_id != "user":
                continue
            matches_declared_id = entry.plugin_id == plugin_ref
            detail = entry.source_detail
            matches_market_id = (
                entry.channel == "market"
                and isinstance(detail, SourceDetailMarket)
                and detail.plugin_market_id == plugin_ref
            )
            if matches_declared_id or matches_market_id:
                matches.append(entry)
        return matches[0] if len(matches) == 1 else None

    def snapshot(self) -> LockFile:
        """Return the current :class:`LockFile` snapshot, syncing if ``HostStateStore`` advanced.

        Used by Bridge ``/market/installed`` and permission resolution to project
        a consistent view. The returned object is frozen so the caller can iterate
        without risking a torn read.
        """

        with self._lock:
            self._refresh_projection_if_stale_locked()
            return self._current

    # ------------------------------------------------------------------
    # Write path: mark_removed (delete-hook)
    # ------------------------------------------------------------------

    def mark_removed(
        self,
        *,
        directory_path: Path,
        reason: str = "user_delete",
    ) -> None:
        """Soft-delete the lock entry at ``directory_path``.

        Mirrors :meth:`record_import` / :meth:`record_market` structurally
        but only flips ``removed`` / ``removed_at`` / ``updated_at``; all
        other fields (including ``installed_at`` and ``source_detail``)
        are preserved as audit trail.

        Idempotent: calling twice on an already-removed entry is a no-op
        (no timestamp mutation, no save). Missing entry is a WARN no-op.
        Builtin entries are rejected per Req 5.2 / Fix 12.

        ``reason`` is a log-only hint; it does NOT mutate the entry's
        ``reason`` field (which describes why the plugin was originally
        installed, not why it was removed).
        """

        root_id, directory_name = classify_plugin_path(
            directory_path,
            builtin_root=self.builtin_root,
            user_root=self.user_root,
        )

        if root_id == "builtin":
            logger.error(
                "InstallSourceManager.mark_removed: builtin channel is locked "
                "(directory=%s)",
                directory_name,
            )
            raise InstallSourceError(
                "BUILTIN_CHANNEL_LOCKED",
                f"builtin plugin {directory_name} cannot be soft-deleted",
                details={
                    "directory_name": directory_name,
                    "target_channel": "removed",
                },
            )

        with self._lock:
            for _attempt in range(2):
                if self._missing_lock_degraded and self._host_store.path.exists():
                    self.load()
                self._refresh_projection_if_stale_locked()
                old_lock = self._current
                existing = self._find_entry(old_lock, root_id, directory_name)
                if existing is None:
                    logger.warning(
                        "InstallSourceManager.mark_removed: no lock entry for "
                        "(root_id=%s, directory=%s), skipping (reason=%s)",
                        root_id, directory_name, reason,
                    )
                    return
                if existing.removed:
                    # Already removed — idempotent no-op.
                    return
                now = self._now_iso()
                new_entry = dataclasses.replace(
                    existing,
                    removed=True,
                    removed_at=now,
                    updated_at=now,
                )
                if self._publish_single_entry_locked(
                    new_entry,
                    updated_at=now,
                    created_at=old_lock.created_at,
                ):
                    return
            raise OSError(f"lock file concurrently reappeared at {self.lock_path}")

    # ------------------------------------------------------------------
    # Read path: list_entries / to_api_view (task 2.6 / design §11.3 / §12.3)
    # ------------------------------------------------------------------

    def list_entries(
        self,
        *,
        include_removed: bool = False,
        snapshot: LockFile | None = None,
    ) -> list[LockEntry]:
        """Return a snapshot of entries, optionally including soft-deleted ones.

        Reads ``self._current`` without the lock: writers publish new
        :class:`LockFile` snapshots via a single attribute assignment, so
        each reader sees either the pre-publish or post-publish state in
        full — never a torn intermediate. ``snapshot`` reads that one instead.
        """

        snapshot = self.snapshot() if snapshot is None else snapshot
        if include_removed:
            return list(snapshot.entries)
        return [e for e in snapshot.entries if not e.removed]

    def to_api_view(
        self,
        plugin_id: str,
        *,
        directory_path: Path | None = None,
    ) -> dict[str, Any]:
        """Build the ``install_source`` sub-object for the ``/plugins`` response.

        **Fix 1 — path-priority matching.** When the caller can supply
        the plugin's directory path we classify it into its
        ``(root_id, directory_name)`` primary key and look up the entry
        directly. This is the only reliable path for plugins that were
        just imported / market-installed and whose ``plugin_id`` hasn't
        been read yet — e.g. a lock entry may carry ``plugin_id = ""``
        (Req 3.3) but the primary-key lookup still succeeds
        (design §11.3).

        **Fix 2 — lock-free read.** Like :meth:`list_entries` we
        snapshot ``self._current`` once and operate on the frozen
        object. The method never mutates manager state, never acquires
        ``self._lock``, and never raises: any
        :class:`InstallSourceError` from :func:`classify_plugin_path`
        (e.g. the path is outside both roots) is swallowed and we fall
        through to the ``plugin_id`` fallback. This keeps the
        ``/plugins`` response path a hard 200 even when the caller
        passed a garbage path (Req 15.6).

        Match order (design §11.3):

        1. ``directory_path`` provided → ``classify_plugin_path`` →
           exact ``(root_id, directory_name)`` lookup.
        2. Fallback by ``plugin_id`` text match. When multiple entries
           share the same ``plugin_id`` (e.g. a soft-deleted row plus a
           resurrected one under a different directory), prefer
           ``removed=False``; break ties by the newest ``updated_at``.
        3. Req 4.3 placeholder semantics — if no entry matches
           ``plugin_id`` directly, accept an entry whose ``plugin_id``
           is ``""`` but whose ``directory_name`` equals the caller's
           ``plugin_id``. This covers the narrow window between import
           and the first scanner pass where the directory's id hasn't
           been read yet and the caller only has the directory name to
           work with.

        Return shape:

        * **No match or** ``entry.removed == True`` → a fresh copy of
          :data:`_DEFAULT_INSTALL_SOURCE` (Req 15.2 – 15.5).
        * **Matched live entry** → ``{"source": entry.channel,
          "reason": entry.reason, "installed_at": entry.installed_at,
          "source_detail": <serialized>}``. ``source_detail`` is
          produced by :func:`_serialize_source_detail_for_json` so it
          mirrors exactly what the on-disk JSON would carry (Req 15.1
          / 15.5 / design §5.2).
        """

        snapshot = self.snapshot()
        entry: LockEntry | None = None

        # —— Step 1: path-priority lookup (Fix 1) ——
        if directory_path is not None:
            try:
                classified_root_id, directory_name = classify_plugin_path(
                    directory_path,
                    builtin_root=self.builtin_root,
                    user_root=self.user_root,
                )
                entry = self._find_entry(
                    snapshot, classified_root_id, directory_name
                )
            except InstallSourceError:
                # PATH_OUTSIDE_ROOTS (or any future classify error) →
                # fall through to plugin_id matching. /plugins must
                # never 5xx on a bad path (Req 15.6).
                entry = None

        # —— Step 2: plugin_id fallback ——
        if entry is None:
            candidates = [
                e for e in snapshot.entries if e.plugin_id == plugin_id
            ]
            # Step 3: Req 4.3 placeholder — directory_name stands in
            # for plugin_id while the real id is still "".
            if not candidates:
                candidates = [
                    e
                    for e in snapshot.entries
                    if e.plugin_id == ""
                    and (e.directory_name == plugin_id or Path(e.directory_name).name == plugin_id)
                ]
            if candidates:
                # Prefer non-removed rows; break ties by newest
                # updated_at. ``updated_at`` strings are all normalized
                # to ``%Y-%m-%dT%H:%M:%S.%fZ`` by the Parser (Fix 7) so
                # string compare ≡ chronological compare.
                non_removed = [e for e in candidates if not e.removed]
                pool = non_removed or candidates
                entry = max(pool, key=lambda e: e.updated_at)

        # —— Build the view ——
        if entry is None or entry.removed:
            return _DEFAULT_INSTALL_SOURCE.copy()

        return {
            "source": entry.channel,
            "reason": entry.reason,
            "installed_at": entry.installed_at,
            "source_detail": _serialize_source_detail_for_json(entry.source_detail),
        }

    def _seed_entry(self, d: "DiscoveredPlugin", now: str) -> LockEntry:
        """Build a fresh :class:`LockEntry` for a newly-discovered directory.

        Field sourcing:

        * ``root_id`` / ``directory_name`` / ``plugin_id`` — from the
          scanner (``plugin_id`` may be ``""`` per Req 3.3 / Fix 1).
        * ``channel`` — ``"builtin"`` when ``d.root_id == "builtin"``
          (Req 5.1); ``"manual"`` when ``d.root_id == "user"``
          (Req 11.1). No other channel is reachable via the scanner
          path — market / imported entries only ever arrive via the
          ``record_*`` write path.
        * ``reason`` — ``"user_requested"`` per Req 3.5 (v1 only uses
          this value; ``"auto_dependency"`` is reserved for future work).
        * ``installed_at`` / ``updated_at`` / ``last_seen_at`` — all
          three are set to the single ``now`` argument so that a
          First_Startup run produces entries whose timestamps agree
          within a microsecond (Req 6.2 / 6.3).
        * ``bundle_ref`` — ``None`` per Fix 5 (v1 never writes bundle
          references).
        * ``source_detail`` — ``None`` per Req 11.2 / Req 3.20 for
          builtin/manual channels.
        """

        channel: Channel = "builtin" if d.root_id == "builtin" else "manual"
        return LockEntry(
            root_id=d.root_id,
            directory_name=d.directory_name,
            plugin_id=d.plugin_id,
            channel=channel,
            reason="user_requested",
            installed_at=now,
            updated_at=now,
            last_seen_at=now,
            removed=False,
            removed_at=None,
            source_detail=None,
        )


__all__ = [
    "InstallSourceError",
    "InstallSourceManager",
    "resolve_lock_path",
    "classify_plugin_path",
    "_normalize_ts",
    "_parse_lock",
    "_serialize_lock",
    "_serialize_source_detail_for_json",
    "_DEFAULT_INSTALL_SOURCE",
]
