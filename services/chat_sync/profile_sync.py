"""Durable, consented static profiles; chat originals and memory stay independent."""

from __future__ import annotations

import asyncio
from contextlib import closing
import copy
from functools import partial
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import sqlite3

from services.chat_sync.writer import store_connection
from uuid import uuid4

from services.chat_sync import host as _host
from services.chat_sync.profile_protocol import (
    RESERVED_PROFILE_FIELD_KEYS, decode_character_profile, encode_character_profile,
)
from utils.config_manager.reserved_schema import get_character_uid
from utils.config_manager.persona_payload import _is_default_yui_character


class LocalProfileExportError(ValueError):
    """Invalid local card bytes can be corrected without reauthorizing the grant."""


async def aload_authoritative_characters(config, *, allow_corrupt_entries: bool = False) -> dict:
    """Load persisted character config authoritatively without falling back to default roles."""
    aload = getattr(config, "aload_characters", None)
    if not callable(aload):
        raise ValueError("chat_sync_unavailable")
    kwargs: dict[str, object] = {}
    try:
        params = list(inspect.signature(aload).parameters.values())
    except (TypeError, ValueError):
        params = None
    is_disk_backed_config = callable(getattr(config, "load_characters", None)) or callable(
        getattr(config, "get_runtime_config_path", None)
    )
    if params is None:
        if is_disk_backed_config:
            raise ValueError("character_config_not_authoritative")
        has_var_kw = False
        param_names: set[str] = set()
    else:
        has_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params)
        param_names = {param.name for param in params}
    if has_var_kw or "require_authoritative" in param_names:
        kwargs["require_authoritative"] = True
    elif is_disk_backed_config:
        raise ValueError("character_config_not_authoritative")
    if has_var_kw or "allow_missing_default" in param_names:
        kwargs["allow_missing_default"] = False
    get_runtime_path = getattr(config, "get_runtime_config_path", None)
    if callable(get_runtime_path) and (has_var_kw or "character_json_path" in param_names):
        candidate = get_runtime_path("characters.json")
        if isinstance(candidate, (str, os.PathLike)):
            kwargs["character_json_path"] = os.fspath(candidate)
    try:
        characters = await aload(**kwargs)
    except RuntimeError as exc:
        from utils.cloudsave_runtime import MaintenanceModeError
        if isinstance(exc, MaintenanceModeError):
            raise ValueError("chat_sync_unavailable") from exc
        raise
    if not isinstance(characters, dict) or not isinstance(characters.get("猫娘"), dict):
        raise ValueError("character_config_not_authoritative")
    if not allow_corrupt_entries and any(
        not isinstance(raw, dict) or get_character_uid(raw) is None
        for raw in characters["猫娘"].values()
    ):
        raise ValueError("character_config_not_authoritative")
    return characters


def _canonical(value):
    """Keep pending operation bytes fixed across response loss and process restarts."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(raw):
    """Compare original settings without storing effective model prompts."""
    return hashlib.sha256(raw).hexdigest()


def _field_text(value):
    """Existing card forms save strings; retain legacy finite JSON scalar spelling."""
    if isinstance(value, str):
        return value
    if type(value) in {int, bool} or (type(value) is float and math.isfinite(value)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    # Structured values need a separate reviewed mapping, never str(dict)/joins.
    raise ValueError("character_profile_unsupported_value")


def _profile_name_invalid(name):
    """Refuse any name the desktop create/rename UI refuses, plus padded spellings."""
    from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name

    # Same rule as characters_router._shared._validate_profile_name, minus its
    # UI messages; a parity test keeps the two from drifting.
    return not validate_character_name(name, max_units=PROFILE_NAME_MAX_UNITS).ok or name != name.strip()


def _infer_synced_persona_prompt_version(preset_id: str, prompt_guidance: str) -> str:
    """Infer v1/v2 for a synced preset override so the card UI matches synced guidance."""
    from config.prompts.prompts_persona_v2 import infer_synced_persona_prompt_version

    return infer_synced_persona_prompt_version(preset_id, prompt_guidance)


def _project_local_preset_guidance(override: dict, raw: dict) -> str:
    """Project local preset guidance to match the active prompt version while keeping synced guidance verbatim."""
    stored_guidance = override.get("prompt_guidance", "")
    if override.get("source") == "chat_sync" or not isinstance(stored_guidance, str):
        return stored_guidance

    preset_id = str(override.get("preset_id") or "").strip()
    if not preset_id:
        return stored_guidance

    from config.prompts.prompts_chara import detect_prompt_language
    from config.prompts.prompts_persona_v2 import PROMPT_VERSION_V1, PROMPT_VERSION_V2
    from utils.config_manager.persona_payload import _resolve_character_prompt_version
    from utils.persona_presets import get_persona_preset, get_persona_prompt_guidance

    if get_persona_preset(preset_id) is None:
        return stored_guidance

    effective_version = _resolve_character_prompt_version(raw)
    is_v1_guidance = "its potential dangers or " in stored_guidance
    needs_upgrade_to_v2 = effective_version == PROMPT_VERSION_V2 and (not stored_guidance or is_v1_guidance)
    needs_downgrade_to_v1 = effective_version == PROMPT_VERSION_V1 and (not stored_guidance or not is_v1_guidance)
    if not (needs_upgrade_to_v2 or needs_downgrade_to_v1):
        return stored_guidance

    lang = detect_prompt_language(stored_guidance)
    projected = get_persona_prompt_guidance(preset_id, lang=lang, version=effective_version)
    return projected or stored_guidance


def export_profile(name: str, raw: dict) -> dict:
    """Project only portable raw fields; never infer aliases or copy reserved state."""
    from utils.config_manager import get_reserved

    builtin = _is_default_yui_character(name, raw)

    def fields(payload, order=()):
        """Preserve saved order and exact strings instead of normalizing prompt text."""
        if not isinstance(payload, dict) or any(not isinstance(key, str) for key in [*order, *payload]):
            raise ValueError("character_profile_unsupported_value")
        keys = list(dict.fromkeys([*order, *payload]))
        result = []
        for key in keys:
            if key not in payload or key.startswith("_") or key in RESERVED_PROFILE_FIELD_KEYS or key == "档案名":
                continue
            value = payload[key]
            # Built-in cards ship some display fields as lists of lines.
            if builtin and payload is ordinary and isinstance(value, list) and all(isinstance(line, str) for line in value):
                value = "\n".join(value)
            result.append({"key": key, "value": _field_text(value)})
        return result

    ordinary = {key: value for key, value in raw.items() if key not in ("昵称", "share_user_profile")}
    order = get_reserved(raw, "field_order", default=[])
    override = get_reserved(raw, "persona_override", default=None)
    persona = None
    if isinstance(override, dict):
        persona = {
            "presetId": override.get("preset_id", ""),
            "promptGuidance": _project_local_preset_guidance(override, raw),
            "fields": fields(override.get("profile", {})),
        }
    raw_system_prompt = get_reserved(raw, "system_prompt", default="", legacy_keys=("system_prompt",))
    exported_system_prompt = raw_system_prompt
    if not isinstance(override, dict) and isinstance(raw_system_prompt, str):
        from config.prompts.prompts_chara import detect_default_prompt_info, get_character_prompt
        from config.prompts.prompts_persona_v2 import PROMPT_VERSION_V1, normalize_prompt_version

        effective_version = normalize_prompt_version(
            get_reserved(raw, "persona_prompt_version", default=None)
        )
        detected = detect_default_prompt_info(raw_system_prompt)
        if detected is not None:
            detected_version, detected_lang = detected
            if detected_version != effective_version:
                exported_system_prompt = get_character_prompt(lang=detected_lang, version=effective_version)
        elif not raw_system_prompt and effective_version == PROMPT_VERSION_V1:
            # Use a fixed canonical locale so an unedited card never drifts across UI language changes.
            exported_system_prompt = get_character_prompt(lang="en", version=PROMPT_VERSION_V1)
    profile = {"schemaVersion": 1, "name": name, "nickname": raw.get("昵称", ""),
               "systemPrompt": exported_system_prompt,
               "fields": fields(ordinary, order if isinstance(order, list) else ()), "persona": persona}
    # Validation is shared byte-for-byte with the independent service codec.
    return decode_character_profile(encode_character_profile(profile))


async def read_character_directory(request, owner):
    """Read bounded owner-scoped pages without silently truncating cloud characters."""
    from services.chat_sync.ledger import ChatDomain

    # Beta accounts have no role quota. Pagination bounds each response; any future
    # paid-plan quota is separate server policy, never an accidental page-size limit.
    roles, seen, after = [], set(), None
    while True:
        path = '/prototype/chat-sync/characters?limit=100' + (f'&after={after}' if after else '')
        result = await request('GET', path, None)
        if (not isinstance(result, dict) or result.keys() not in ({'characters'}, {'characters', 'nextCursor'})
                or not isinstance(result['characters'], list)):
            raise ValueError('invalid_character_profile_response')
        paginated = 'nextCursor' in result
        page = result['characters']
        # A legacy server can ignore the query only on the first, complete read.
        # Accepting that shape midway through paging could lose or duplicate roles.
        if (not paginated and after is not None) or (paginated and len(page) > 100):
            raise ValueError('invalid_character_profile_response')
        previous = after
        for role in page:
            if not isinstance(role, dict) or role.keys() != {'characterSyncId', 'displayName'}:
                raise ValueError('invalid_character_profile_response')
            uid, name = role['characterSyncId'], role['displayName']
            try:
                ChatDomain(owner, uid)
                if not isinstance(name, str) or not name or len(name) > 200 or len(name.encode('utf-8')) > 800:
                    raise ValueError('invalid_character_profile_response')
            except ValueError:
                raise ValueError('invalid_character_profile_response') from None
            if uid in seen or (paginated and previous is not None and uid <= previous):
                raise ValueError('invalid_character_profile_response')
            roles.append(role)
            seen.add(uid)
            previous = uid
        if not paginated or result['nextCursor'] is None:
            return {'characters': roles}
        if not page or result['nextCursor'] != page[-1]['characterSyncId']:
            raise ValueError('invalid_character_profile_response')
        after = result['nextCursor']


class ProfileStore:
    """Retain local/remote versions and approved immutable requests per bound owner."""

    def __init__(self, path: Path):
        """Use a separate SQLite file outside Steam-managed character/memory trees."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS pending_default_version (binding TEXT PRIMARY KEY, version TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS profile_state (
                    domain TEXT PRIMARY KEY, local BLOB NOT NULL, local_hash TEXT NOT NULL,
                    base_revision INTEGER NOT NULL DEFAULT 0, base_hash TEXT,
                    head_revision INTEGER NOT NULL DEFAULT 0, head_hash TEXT, head BLOB,
                    dirty INTEGER NOT NULL DEFAULT 1, apply_pending INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS profile_versions (
                    domain TEXT NOT NULL, hash TEXT NOT NULL, profile BLOB NOT NULL,
                    PRIMARY KEY(domain,hash));
                CREATE TABLE IF NOT EXISTS profile_outbox (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT UNIQUE NOT NULL,
                    domain TEXT NOT NULL, body BLOB NOT NULL, profile_hash TEXT NOT NULL,
                    base_revision INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
                CREATE TABLE IF NOT EXISTS profile_imports (
                    domain TEXT PRIMARY KEY, intent_id TEXT NOT NULL,
                    head BLOB NOT NULL, completed INTEGER NOT NULL DEFAULT 0);
            """)

    def _connect(self):
        """Close every handle after a short FULL-synchronous local transaction."""
        conn = store_connection(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def queue_default_version(self, binding, version):
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO pending_default_version VALUES (?, ?)", (binding, version))

    def pending_default_version(self, binding):
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT version FROM pending_default_version WHERE binding=?", (binding,)).fetchone()
            return row[0] if row else None

    def acknowledge_default_version(self, binding, version):
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM pending_default_version WHERE binding=? AND version=?", (binding, version))

    def observe(self, domain: str, profile: dict):
        """A declined upload still becomes dirty, protecting it from remote replacement."""
        raw = encode_character_profile(profile)
        digest = _digest(raw)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT OR IGNORE INTO profile_versions VALUES (?,?,?)", (domain, digest, raw))
            conn.execute("INSERT OR IGNORE INTO profile_state(domain,local,local_hash) VALUES (?,?,?)", (domain, raw, digest))
            conn.execute("UPDATE profile_state SET local=?,local_hash=?,dirty=1,apply_pending=0 WHERE domain=? AND local_hash!=?",
                         (raw, digest, domain, digest))
        return self.status(domain)

    def status(self, domain):
        """Expose two retained candidates without merging or duplicating role identities."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if row is None:
                return None
            pending = conn.execute("SELECT COUNT(*) FROM profile_outbox WHERE domain=? AND status='pending'", (domain,)).fetchone()[0]
        value = dict(row)
        value["local"] = decode_character_profile(bytes(value["local"]))
        value["head"] = decode_character_profile(bytes(value["head"])) if value["head"] is not None else None
        value["pending"] = pending
        value["conflict"] = bool(value["dirty"] and value["head_revision"] > value["base_revision"]
                                 and value["head_hash"] != value["local_hash"])
        value["renameRequired"] = bool(value["head"] and value["head"]["name"] != value["local"]["name"])
        return value

    def remote(self, domain, head):
        """Persist a verified head first; dirty local settings never become disposable."""
        raw = encode_character_profile(head["profile"]) if head["profile"] is not None else None
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if previous is None or head["revision"] < previous["head_revision"]:
                raise ValueError("invalid_character_profile_response")
            if head["revision"] == previous["head_revision"] and head["profileHash"] != previous["head_hash"]:
                raise ValueError("invalid_character_profile_response")
            if raw is not None:
                conn.execute("INSERT OR IGNORE INTO profile_versions VALUES (?,?,?)", (domain, head["profileHash"], raw))
            conn.execute("UPDATE profile_state SET head_revision=?,head_hash=?,head=? WHERE domain=?",
                         (head["revision"], head["profileHash"], raw, domain))
            if raw is not None and head["profileHash"] == previous["local_hash"]:
                conn.execute("UPDATE profile_state SET base_revision=?,base_hash=?,dirty=0,apply_pending=0 WHERE domain=?",
                             (head["revision"], head["profileHash"], domain))
                # Identical concurrent publications converge without a content
                # choice. Retain obsolete request bytes but unblock new consent.
                conn.execute("UPDATE profile_outbox SET status='superseded' WHERE domain=? AND status IN ('pending','conflict')", (domain,))
            elif raw is not None and not previous["dirty"]:
                conn.execute("UPDATE profile_state SET apply_pending=1 WHERE domain=?", (domain,))

    def approve(self, domain, expected_hash, expected_revision, *, resolve=False, operation_id=None):
        """Consent pins one exact local snapshot and CAS base; retries never re-read it."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if operation_id is not None:
                previous = conn.execute("SELECT domain,profile_hash FROM profile_outbox WHERE operation_id=?", (operation_id,)).fetchone()
                if previous:
                    if tuple(previous) != (domain, expected_hash):
                        raise ValueError("character_profile_changed")
                    return operation_id
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if row is None or row["local_hash"] != expected_hash or row["head_revision"] != expected_revision:
                raise ValueError("character_profile_changed")
            if not resolve and row["head_revision"] > row["base_revision"] and row["head_hash"] != expected_hash:
                raise ValueError("character_profile_conflict")
            if resolve:
                # Superseded requests remain archived rather than being rewritten.
                conn.execute("UPDATE profile_outbox SET status='superseded' WHERE domain=? AND status IN ('pending','conflict')", (domain,))
            previous = conn.execute("SELECT base_revision,profile_hash,operation_id FROM profile_outbox WHERE domain=? AND status='pending' ORDER BY seq DESC LIMIT 1", (domain,)).fetchone()
            if previous and previous["profile_hash"] == expected_hash:
                return previous["operation_id"]
            base = previous[0] + 1 if previous else expected_revision
            operation_id = operation_id or uuid4().hex
            body = _canonical({"operationId": operation_id, "baseRevision": base, "profile": decode_character_profile(bytes(row["local"]))})
            conn.execute("INSERT INTO profile_outbox(operation_id,domain,body,profile_hash,base_revision) VALUES (?,?,?,?,?)",
                         (operation_id, domain, body, expected_hash, base))
        return operation_id

    def next_operation(self, domain):
        """Only the oldest approved request may advance its predicted CAS chain."""
        with closing(self._connect()) as conn:
            if conn.execute("SELECT 1 FROM profile_outbox WHERE domain=? AND status='conflict'", (domain,)).fetchone():
                return None
            row = conn.execute("SELECT * FROM profile_outbox WHERE domain=? AND status='pending' ORDER BY seq LIMIT 1", (domain,)).fetchone()
        return dict(row) if row else None

    def conflict(self, operation_id):
        """Keep a stale approved request intact until the user chooses a new operation."""
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE profile_outbox SET status='conflict' WHERE operation_id=? AND status='pending'", (operation_id,))

    def ack(self, domain, operation, receipt):
        """Acknowledge only the fixed operation hash and exact successor revision."""
        expected = {"ownerId": json.loads(domain)[0], "characterSyncId": json.loads(domain)[1],
                    "operationId": operation["operation_id"], "revision": operation["base_revision"] + 1,
                    "profileHash": operation["profile_hash"]}
        if receipt != expected:
            raise ValueError("invalid_character_profile_receipt")
        profile = json.loads(operation["body"])["profile"]
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            conn.execute("UPDATE profile_outbox SET status='ack' WHERE operation_id=? AND body=?",
                         (operation["operation_id"], operation["body"]))
            # A repeated old receipt cannot split a newer revision/hash pair.
            if row["base_revision"] <= receipt["revision"]:
                conn.execute("UPDATE profile_state SET base_revision=?,base_hash=? WHERE domain=?",
                             (receipt["revision"], receipt["profileHash"], domain))
            if row["head_revision"] <= receipt["revision"]:
                conn.execute("UPDATE profile_state SET head_revision=?,head_hash=?,head=? WHERE domain=?",
                             (receipt["revision"], receipt["profileHash"], encode_character_profile(profile), domain))
            if row["local_hash"] == receipt["profileHash"] and row["head_revision"] <= receipt["revision"]:
                conn.execute("UPDATE profile_state SET dirty=0,apply_pending=0 WHERE domain=?", (domain,))

    def choose_remote(self, domain, expected_hash, expected_revision):
        """Choosing the retained remote candidate is explicit and generation-specific."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if row is None or row["local_hash"] != expected_hash or row["head_revision"] != expected_revision or row["head"] is None:
                raise ValueError("character_profile_changed")
            conn.execute("UPDATE profile_outbox SET status='superseded' WHERE domain=? AND status IN ('pending','conflict')", (domain,))
            conn.execute("UPDATE profile_state SET dirty=0,apply_pending=1 WHERE domain=?", (domain,))

    def applied(self, domain, expected_hash, revision):
        """Commit the selected remote baseline after configuration persistence succeeds."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if row["local_hash"] != expected_hash or row["head_revision"] != revision or row["dirty"]:
                raise ValueError("character_profile_changed")
            conn.execute("UPDATE profile_state SET local=head,local_hash=head_hash,base_revision=head_revision,base_hash=head_hash,apply_pending=0 WHERE domain=?", (domain,))

    def import_intent(self, domain, head):
        """Pin a reviewed import before config creation; retries retain its exact identity."""
        with closing(self._connect()) as conn, conn:
            # Completed imports no longer pin a later explicit recreation to an
            # obsolete version. Only an unfinished crash recovery keeps its head.
            conn.execute("DELETE FROM profile_imports WHERE domain=? AND completed=1", (domain,))
            conn.execute("INSERT OR IGNORE INTO profile_imports(domain,intent_id,head) VALUES (?,?,?)", (domain, uuid4().hex, _canonical(head)))
            row = conn.execute("SELECT * FROM profile_imports WHERE domain=?", (domain,)).fetchone()
        return json.loads(row["head"])

    def unfinished_import(self, domain):
        """A previous reviewed snapshot remains recoverable after the cloud head moves."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT head FROM profile_imports WHERE domain=? AND completed=0", (domain,)).fetchone()
        return json.loads(row[0]) if row else None

    def complete_import(self, domain):
        """Mark completion only after configuration and binding persistence succeed."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute("UPDATE profile_imports SET completed=1 WHERE domain=? AND completed=0", (domain,))
            if cursor.rowcount != 1:
                raise ValueError("chat_sync_binding_changed")


class DesktopProfileAdapter:
    """Read saved raw profiles and apply approved revisions without memory edit APIs."""

    def __init__(self, config_manager):
        """Keep the chosen storage root; no runtime data is loaded at construction."""
        self.config = config_manager

    async def read(self, uid, *, import_candidate=None):
        """Resolve by immutable UID, never a copied name or card-local identifier."""
        characters = await self.config.aload_characters()
        for name, raw in characters.get("猫娘", {}).items():
            if isinstance(raw, dict) and get_character_uid(raw) == uid:
                return export_profile(name, raw)
        if import_candidate is not None:
            # Check conflicts before requesting a grant. Recheck under the card lock at installation.
            await self._validate_import_target(characters, import_candidate)
            return None
        raise ValueError("chat_sync_character_not_found")

    async def has_local_character(self, uid, *, allow_corrupt_siblings: bool = False) -> bool:
        """Return whether a saved local character currently carries this durable UID."""
        characters = await aload_authoritative_characters(
            self.config, allow_corrupt_entries=allow_corrupt_siblings,
        )
        return any(
            isinstance(raw, dict) and get_character_uid(raw) == uid
            for raw in characters["猫娘"].values()
        )

    async def saved_default_version(self, uid, *, pending_only=False):
        """Read only the explicit choice, even when the rest of the local card cannot be exported."""
        from utils.config_manager import get_reserved
        characters = await self.config.aload_characters()
        for raw in characters.get("猫娘", {}).values():
            if isinstance(raw, dict) and get_character_uid(raw) == uid:
                if pending_only and not get_reserved(raw, "default_prompt_version_pending"):
                    return None
                version = get_reserved(raw, "default_prompt_version")
                return version if version in ("v1", "v2") else None
        return None

    async def sync_default_version(self, uid, binding_id, store, request, commit, *, upload_only=False) -> bool | None:
        """Update only the base selector. True=receipt, False=answered but deferred, None=skipped."""
        from utils.character_memory import character_config_mutation_lock
        from utils.config_manager import delete_reserved, get_reserved, set_reserved

        def find_card(characters):
            for name, raw in characters.get("猫娘", {}).items():
                if isinstance(raw, dict) and get_character_uid(raw) == uid:
                    return raw
            return None

        path = f"/prototype/chat-sync/characters/{uid}/default-prompt-version"
        # A locally saved tap survives even if the optional SQLite enqueue failed. Polls need no card write lock.
        raw = find_card(await self.config.aload_characters())
        local = get_reserved(raw, "default_prompt_version") if raw and get_reserved(raw, "default_prompt_version_pending") else None
        queued = await asyncio.to_thread(store.pending_default_version, binding_id)
        pending = local if local in ("v1", "v2") else queued
        if upload_only and not pending:
            return None  # Finishing a first upload for an inactive role never polls its cloud settings.
        try:
            reply = await request("PUT", path, _canonical({"defaultPromptVersion": pending})) if pending else await request("GET", path, None)
        except ValueError as error:
            # Defer only a failed selector response. Auth and rate limits still apply to the grant.
            status = getattr(error, "status_code", 0)
            if status in (400, 404, 409, 422) or 500 <= status < 600 or str(error) == "invalid_chat_sync_response":
                return False
            raise
        if not isinstance(reply, dict) or "defaultPromptVersion" not in reply or reply["defaultPromptVersion"] not in (None, "v1", "v2"):
            return False  # Keep the pending choice and continue the independent profile transfer.
        version = reply["defaultPromptVersion"]
        if pending:
            if version != pending:
                return False
            if queued:
                await commit(store.acknowledge_default_version, binding_id, queued)
            if local == version:
                async with character_config_mutation_lock:
                    characters = await self.config.aload_characters()
                    raw = find_card(characters)
                    if raw and get_reserved(raw, "default_prompt_version") == version and delete_reserved(raw, "default_prompt_version_pending"):
                        await commit(self.config.save_characters, characters)
        elif version is not None:
            async with character_config_mutation_lock:
                characters = await self.config.aload_characters()
                raw = find_card(characters)
                if raw is not None and not get_reserved(raw, "default_prompt_version_pending") and get_reserved(raw, "default_prompt_version") != version:
                    if await asyncio.to_thread(store.pending_default_version, binding_id) is None:
                        set_reserved(raw, "default_prompt_version", version)
                        await commit(self.config.save_characters, characters)
        return True  # A selector-only pass needs a valid receipt to report recovery.

    def busy(self, name):
        """An active/starting conversation keeps its current prompt until it is idle."""
        manager = (_host.get_session_manager() or {}).get(name)
        # Asked even without a manager: a missing predicate raises instead of
        # reporting "not busy".
        return _host.conversation_busy(manager)

    async def delete(self, uid, before_delete):
        """Use the host's complete role/history/memory deletion transaction."""
        return await _host.delete_character(uid, before_delete)

    async def apply(self, uid, status, commit, *, confirm_rename=False, before_apply=None):
        """Preserve identity/avatar/preferences and bypass greeting/recent-clear paths."""
        from utils.character_memory import character_config_mutation_lock
        from utils.config_manager import delete_reserved, get_reserved, set_reserved

        async with character_config_mutation_lock:
            if before_apply is not None:
                await before_apply()
            current = await self.read(uid)
            if _digest(encode_character_profile(current)) != status["local_hash"]:
                raise ValueError("character_profile_changed")
            if self.busy(current["name"]):
                return False
            target = status["head"]
            if any(field["key"] in {"昵称", "档案名"} for field in target["fields"]):
                # These literal wire fields cannot coexist with the desktop's
                # single native nickname/name slots; retain both versions safely.
                raise ValueError("character_profile_unsupported_value")
            if target["name"] != current["name"]:
                if not confirm_rename:
                    return False
                if _profile_name_invalid(target["name"]):
                    # The portable wire name does not relax desktop filename or
                    # reserved-route constraints used by the normal rename UI.
                    raise ValueError("character_profile_name_invalid")
                # The user's explicit choice reuses the existing complete rename
                # transaction; a dictionary-key edit would orphan local histories.
                from utils.external_route_registry import end_character_mutation
                try:
                    renaming = _host.rename_character(current["name"], target["name"], sync_commit=commit)
                except _host.CapabilityNotInstalled:
                    # Nothing has begun or been written; never fall back to a key edit.
                    raise ValueError("character_profile_rename_failed") from None
                try:
                    result = await renaming
                finally:
                    end_character_mutation(current["name"], target["name"])
                if not isinstance(result, dict) or not result.get("success"):
                    raise ValueError("character_profile_rename_failed")
            characters = await self.config.aload_characters()
            raw = characters.get("猫娘", {}).get(target["name"])
            if not isinstance(raw, dict) or get_character_uid(raw) != uid:
                raise ValueError("chat_sync_character_not_found")
            previous_raw = raw
            raw = copy.deepcopy(raw)
            for key in list(raw):
                if not key.startswith("_") and key not in RESERVED_PROFILE_FIELD_KEYS and key not in ("档案名", "share_user_profile"):
                    raw.pop(key)
            for field in target["fields"]:
                key, value = field["key"], field["value"]
                if key == "share_user_profile":
                    continue
                # Preserve existing legacy scalar types when their canonical
                # spelling already matches, avoiding unrelated local rewrites.
                previous = previous_raw.get(key)
                raw[key] = previous if type(previous) in {int, bool, float} and _field_text(previous) == value else value
            prev_system_prompt = get_reserved(
                previous_raw, "system_prompt", default=None, legacy_keys=("system_prompt",)
            )
            had_persona_override = get_reserved(previous_raw, "persona_override", default=None) is not None
            removed_generated_persona_prompt = (
                isinstance(prev_system_prompt, str)
                and "<NEKO_PERSONA_SELECTION>" in prev_system_prompt
                and (
                    not isinstance(target["systemPrompt"], str)
                    or "<NEKO_PERSONA_SELECTION>" not in target["systemPrompt"]
                )
            )
            cleared_persona_state = target["persona"] is None and (
                had_persona_override or removed_generated_persona_prompt
            )
            from config.prompts.prompts_chara import detect_default_prompt_version

            raw["昵称"] = target["nickname"]
            set_reserved(raw, "field_order", [field["key"] for field in target["fields"]] + ["昵称"])
            set_reserved(raw, "system_prompt", target["systemPrompt"])
            raw.pop("system_prompt", None)
            detected_base_version = detect_default_prompt_version(target["systemPrompt"])
            if detected_base_version is not None:
                set_reserved(raw, "persona_prompt_version", detected_base_version)
            else:
                delete_reserved(raw, "persona_prompt_version")
            if target["persona"] is None:
                delete_reserved(raw, "persona_override")
            else:
                persona = target["persona"]
                set_reserved(raw, "persona_override", {
                    "preset_id": persona["presetId"],
                    "prompt_guidance": persona["promptGuidance"],
                    "prompt_version": _infer_synced_persona_prompt_version(
                        persona["presetId"], persona["promptGuidance"]
                    ),
                    "profile": {item["key"]: item["value"] for item in persona["fields"]},
                    "source": "chat_sync",
                    "selected_at": "",
                })
            characters["猫娘"][target["name"]] = raw
            await commit(self.config.save_characters, characters)
            unsynced_token = None
            session_manager = None
            manager_before_init = None
            if cleared_persona_state:
                # Mark unsynced before releasing the lock so a concurrent persona DELETE
                # cannot short-circuit before refresh completes; clear below only if
                # init_one_catgirl confirms an idle manager rebuild (or no manager).
                unsynced_token = _host.mark_persona_runtime_unsynced(target["name"])
                try:
                    candidate_mgrs = _host.get_session_manager()
                    if hasattr(candidate_mgrs, "get"):
                        session_manager = candidate_mgrs
                        manager_before_init = session_manager.get(target["name"])
                except Exception:
                    session_manager = None
        # The existing fast edit refresh does not call a model, mark a greeting,
        # clear recent history, or restart an existing active session.
        await _host.get_init_one_catgirl()(target["name"], is_new=False)
        if cleared_persona_state and session_manager is not None:
            manager_after_init = session_manager.get(target["name"])
            if manager_after_init is None or manager_after_init is not manager_before_init:
                _host.clear_persona_runtime_unsynced(target["name"], unsynced_token)
        return True

    async def _validate_import_target(self, characters, profile):
        from utils.character_memory import find_character_name_collision

        name = profile["name"]
        if _profile_name_invalid(name):
            raise ValueError("character_profile_name_invalid")
        catgirls = characters.get("猫娘", {})
        if name in catgirls or await asyncio.to_thread(
            find_character_name_collision, self.config, name, existing_names=catgirls,
        ):
            raise ValueError("character_profile_name_conflict")
        if any(field["key"] in {"昵称", "档案名"} for field in profile["fields"]):
            raise ValueError("character_profile_unsupported_value")
        return name

    async def import_new(self, uid, profile, commit, *, default_version=None):
        """Explicit imports create once with the cloud UID and local avatar/voice defaults."""
        from config.character_defaults import DEFAULT_CHARACTER_TEMPLATE
        from config.prompts.prompts_chara import detect_default_prompt_version
        from utils import api_config_loader
        from utils.character_memory import character_config_mutation_lock
        from utils.config_manager import delete_reserved, get_reserved, set_reserved
        from utils.config_manager.reserved_schema import ensure_catgirl_character_id

        async with character_config_mutation_lock:
            characters = await self.config.aload_characters()
            for name, raw in characters.get("猫娘", {}).items():
                if isinstance(raw, dict) and get_character_uid(raw) == uid:
                    # A retry after the local save may see a newer cloud choice or a newer local tap.
                    if default_version and not get_reserved(raw, "default_prompt_version_pending") and get_reserved(raw, "default_prompt_version") != default_version:
                        set_reserved(raw, "default_prompt_version", default_version)
                        await commit(self.config.save_characters, characters)
                    return name, True
            name = await self._validate_import_target(characters, profile)
            raw = copy.deepcopy(next(iter(DEFAULT_CHARACTER_TEMPLATE.values())))
            for key in list(raw):
                if not key.startswith("_"):
                    raw.pop(key)
            raw.update({field["key"]: field["value"] for field in profile["fields"] if field["key"] != "share_user_profile"})
            # Block sharing for an imported role until its own server receipt arrives.
            set_reserved(raw, "profile_sharing_receipt", {"awaitingFirstRead": True})
            raw["昵称"] = profile["nickname"]
            set_reserved(raw, "character_uid", uid)
            ensure_catgirl_character_id(raw)
            set_reserved(raw, "voice_id", api_config_loader.get_new_character_default_voice_id())
            set_reserved(raw, "system_prompt", profile["systemPrompt"])
            if default_version is not None:
                set_reserved(raw, "default_prompt_version", default_version)
            detected_base_version = detect_default_prompt_version(profile["systemPrompt"])
            if detected_base_version is not None:
                set_reserved(raw, "persona_prompt_version", detected_base_version)
            else:
                delete_reserved(raw, "persona_prompt_version")
            set_reserved(raw, "field_order", [field["key"] for field in profile["fields"] if field["key"] != "share_user_profile"] + ["昵称"])
            if profile["persona"] is not None:
                persona = profile["persona"]
                set_reserved(raw, "persona_override", {
                    "preset_id": persona["presetId"],
                    "prompt_guidance": persona["promptGuidance"],
                    "prompt_version": _infer_synced_persona_prompt_version(
                        persona["presetId"], persona["promptGuidance"]
                    ),
                    "profile": {item["key"]: item["value"] for item in persona["fields"]},
                    "source": "chat_sync",
                    "selected_at": "",
                })
            characters.setdefault("猫娘", {})[name] = raw
            await commit(self.config.save_characters, characters)
        return name, False


class DesktopProfileSync:
    """Share HTTPS/account/consent fences while keeping profile versions independent."""

    def __init__(self, runtime, path, adapter=None):
        """Synthetic clients opt in to an injected adapter, never real saved profiles."""
        self.runtime, self.adapter = runtime, adapter
        self.store = ProfileStore(path)
        self.lock = asyncio.Lock()

    async def local(self, uid):
        """Capture current saved settings before the UI asks about uploading them."""
        from services.chat_sync.recovery import role_pending
        if await asyncio.to_thread(role_pending, self.runtime, uid):
            raise ValueError("chat_sync_writer_recovery_required")
        binding = await asyncio.to_thread(self.runtime.state.binding, uid)
        if not binding or self.adapter is None:
            raise ValueError("chat_sync_not_bound")
        from services.chat_sync.ledger import ChatDomain
        domain = ChatDomain(binding["owner_id"], uid).key()
        try:
            profile = await self.adapter.read(uid)
        except ValueError as exc:
            if str(exc) in {"invalid_character_profile", "character_profile_unsupported_value"}:
                raise LocalProfileExportError(str(exc)) from exc
            raise
        return await asyncio.to_thread(self.store.observe, domain, profile)

    async def approve(self, uid, local_hash, revision, *, resolve=False):
        """Durably accept explicit consent even offline; the worker sends it later."""
        from utils.asyncio_executor import to_thread_through_cancellation
        from utils.character_memory import character_config_mutation_lock
        async with character_config_mutation_lock:
            binding = await asyncio.to_thread(self.runtime.state.binding, uid)
            if not binding or binding.get("local_deleted_at") is not None:
                raise ValueError("chat_sync_not_bound")
            state = await self.local(uid)
            if state["local_hash"] != local_hash:
                raise ValueError("character_profile_changed")
            def commit():
                with self.runtime._commit_lock, self.runtime.writer.locked():
                    if self.runtime._closing:
                        raise ValueError("chat_sync_closing")
                    if self.runtime.state.binding(uid) != binding:
                        raise ValueError("chat_sync_binding_changed")
                    return self.store.approve(state["domain"], local_hash, revision, resolve=resolve)
            operation_id = await to_thread_through_cancellation(commit)
        self.runtime.wake_scheduler()
        return {"operationId": operation_id, "pending": True}

    async def cloud_roles(self):
        """List only roles belonging to the service-verified currently logged-in owner."""
        token, fingerprint = await self.runtime._session()
        owner = await self.runtime._identity(token)

        async def request(method, path, body):
            # Every page keeps the original credential snapshot, including before send.
            return await self.runtime._request(method, path, token, body=body,
                before_send=lambda: self.runtime._same_session(fingerprint))

        result = await read_character_directory(request, owner)
        await self.runtime._same_session(fingerprint)
        return result

    def _head(self, uid, owner, head):
        """Validate profile identity, canonical hash and the empty-head contract."""
        expected_keys = {"ownerId", "characterSyncId", "revision", "profileHash", "profile"}
        if (head.keys() != expected_keys or head["ownerId"] != owner or head["characterSyncId"] != uid
                or type(head["revision"]) is not int or not 0 <= head["revision"] <= 2**53 - 1):
            raise ValueError("invalid_character_profile_response")
        if head["revision"] == 0:
            if head["profile"] is not None or head["profileHash"] is not None:
                raise ValueError("invalid_character_profile_response")
        elif head["profile"] is None or _digest(encode_character_profile(head["profile"])) != head["profileHash"]:
            raise ValueError("invalid_character_profile_response")
        return head

    def _version(self, uid, owner, head):
        """Validate small poll metadata independently of any retained/full definition."""
        if (not isinstance(head, dict) or head.keys() != {"ownerId", "characterSyncId", "revision", "profileHash"}
                or head["ownerId"] != owner or head["characterSyncId"] != uid
                or type(head["revision"]) is not int or not 0 <= head["revision"] <= 2**53 - 1
                or (head["revision"] == 0 and head["profileHash"] is not None)
                or (head["revision"] > 0 and (not isinstance(head["profileHash"], str)
                    or len(head["profileHash"]) != 64 or any(c not in "0123456789abcdef" for c in head["profileHash"])))):
            raise ValueError("invalid_character_profile_response")
        return head

    async def preview(self, uid):
        """Read a cloud profile for explicit import; this never creates or binds a role."""
        from services.chat_sync.ledger import ChatDomain
        token, fingerprint = await self.runtime._session()
        owner = await self.runtime._identity(token)
        ChatDomain(owner, uid)
        head = await self.runtime._request("GET", f"/prototype/chat-sync/characters/{uid}/profile", token)
        await self.runtime._same_session(fingerprint)
        head = self._head(uid, owner, head)
        # A resumed explicit import shows its already approved immutable intent,
        # rather than silently changing the configuration midway through recovery.
        retained = await asyncio.to_thread(self.store.unfinished_import, ChatDomain(owner, uid).key())
        return retained or head

    async def import_role(self, uid, revision, profile_hash):
        """A fixed local intent recovers the config/binding crash gap without duplicate roles."""
        if self.adapter is None:
            raise ValueError("chat_sync_unavailable")
        writer_epoch = await asyncio.to_thread(self.runtime.writer.epoch)
        async with self.lock:
            head = await self.preview(uid)
            await asyncio.to_thread(self.runtime.writer.require_epoch, writer_epoch)
            if head["revision"] != revision or head["profileHash"] != profile_hash or head["profile"] is None:
                raise ValueError("character_profile_changed")
            from services.chat_sync.ledger import ChatDomain
            domain = ChatDomain(head["ownerId"], uid).key()
            token, fingerprint = await self.runtime._session()
            if await self.runtime._identity(token) != head["ownerId"]:
                raise ValueError("chat_sync_account_mismatch")
            binding = await asyncio.to_thread(self.runtime.state.binding, uid)
            if binding and binding["owner_id"] != head["ownerId"]:
                raise ValueError("chat_sync_account_mismatch")
            unfinished = await asyncio.to_thread(self.store.unfinished_import, domain)
            existing_profile = await self.adapter.read(uid, import_candidate=head["profile"])
            if existing_profile is not None and unfinished is None:
                # Opening an existing UID shows its current consent state. It
                # never duplicates the role or silently resumes a local pause.
                return {"characterSyncId": uid, "displayName": existing_profile["name"], "existing": True,
                        "enabled": bool(binding and binding["enabled"]), "profileHash": _digest(encode_character_profile(existing_profile))}
            async def commit(operation, *args, expected_binding=None):
                """Before binding exists, pin creation to the same locally guarded account."""
                from services.chat_sync.runtime import _ForgetFileError
                await self.runtime._same_session(fingerprint)
                def apply():
                    try:
                        with self.runtime.session_commit_guard(fingerprint), self.runtime._commit_lock, self.runtime.writer.locked():
                            self.runtime.writer.require_epoch(writer_epoch)
                            if self.runtime._closing:
                                raise ValueError("chat_sync_closing")
                            binding = self.runtime.state.binding(uid)
                            if expected_binding is not None and not self.runtime.state.same_binding(binding, expected_binding):
                                raise ValueError("chat_sync_binding_changed")
                            if binding and binding["owner_id"] != head["ownerId"]:
                                raise ValueError("chat_sync_account_mismatch")
                            return operation(*args)
                    except _ForgetFileError as exc:
                        raise exc.cause from None
                return await asyncio.to_thread(apply)
            # prepare_binding provides the existing durable request ID and rejects
            # old-owner reuse before config creation or any cloud write.
            # Run pending delete cleanup, prepare_binding, and import_intent under one
            # commit lock acquisition so an interrupted delete cannot reactivate with
            # stale memory snapshots and a concurrent orphan scan cannot observe the
            # fresh binding before the unfinished import marker is recorded.
            def prepare_and_record_intent():
                self.runtime.finish_pending_delete_cleanup_locked(uid)
                binding = self.runtime.state.prepare_binding(ChatDomain(head["ownerId"], uid))
                return binding, self.store.import_intent(domain, head)

            prepared, retained = await commit(prepare_and_record_intent)
            name = retained["profile"]["name"]
            existing = existing_profile is not None

            async def current():
                await self.runtime._same_session(fingerprint)
                await asyncio.to_thread(self.runtime.writer.require_epoch, writer_epoch)
                if not self.runtime.state.same_binding(await asyncio.to_thread(self.runtime.state.binding, uid), prepared):
                    raise ValueError("chat_sync_binding_changed")

            async def install(binding_id):
                nonlocal name, existing
                from services.chat_sync.runtime import ChatSyncServiceError
                try:
                    reply = await self.runtime._request("GET", f"/prototype/chat-sync/characters/{uid}/default-prompt-version",
                                                        token, binding_id=binding_id, before_send=current)
                except ChatSyncServiceError as exc:
                    if exc.status_code != 404 or exc.character_deleted:
                        raise
                    version = None  # An older service has only the static profile.
                else:
                    if not isinstance(reply, dict) or "defaultPromptVersion" not in reply or reply["defaultPromptVersion"] not in (None, "v1", "v2"):
                        raise ValueError("invalid_chat_sync_response")
                    version = reply["defaultPromptVersion"]

                name, existing = await self.adapter.import_new(uid, retained["profile"], partial(commit, expected_binding=prepared),
                                                               default_version=version)

            activated = await self.runtime.enable(uid, name, expected_writer_epoch=writer_epoch, before_send=current, install_import=install)
            local = await self.local(uid)
            await commit(self.store.remote, domain, retained)
            # Initialize only after card and selector are durable, including when an interrupted import resumes.
            await _host.get_init_one_catgirl()(name, is_new=False)
            from utils.asyncio_executor import to_thread_through_cancellation
            from utils.character_memory import character_config_mutation_lock
            async with character_config_mutation_lock:
                await self.runtime._same_session(fingerprint)
                if hasattr(self.adapter, "has_local_character"):
                    try:
                        has_local = await self.adapter.has_local_character(uid, allow_corrupt_siblings=True)
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        raise ValueError("chat_sync_unavailable") from exc
                    if not has_local:
                        raise ValueError("chat_sync_binding_changed")

                def finalize_import():
                    with self.runtime.session_commit_guard(fingerprint), self.runtime._commit_lock, self.runtime.writer.locked():
                        self.runtime.writer.require_epoch(writer_epoch)
                        if self.runtime._closing:
                            raise ValueError("chat_sync_closing")
                        current_binding = self.runtime.state.binding(uid)
                        same_grant = (
                            current_binding is not None
                            and all(
                                current_binding.get(key) == activated.get(key)
                                for key in ("character_uid", "owner_id", "request_id", "binding_id")
                            )
                            and current_binding.get("activation_state") == "confirmed"
                            and current_binding.get("generation", 0) >= activated["generation"]
                            and current_binding.get("local_deleted_at") is None
                            and not current_binding.get("delete_cleanup_pending")
                        )
                        if not same_grant:
                            raise ValueError("chat_sync_binding_changed")
                        self.store.complete_import(domain)
                        return bool(current_binding["enabled"])

                final_enabled = await to_thread_through_cancellation(finalize_import)
            return {"characterSyncId": uid, "displayName": name, "existing": existing, "enabled": final_enabled,
                    "profileHash": local["local_hash"]}

    async def delete_cloud_role(self, uid):
        """Permanently delete an unbound cloud role using a persisted idempotent operation ID."""
        if not isinstance(uid, str) or not re.fullmatch(r"[0-9a-f]{32}", uid):
            raise ValueError("invalid_chat_sync_character")
        if self.adapter is None:
            raise ValueError("chat_sync_unavailable")
        writer_epoch = await asyncio.to_thread(self.runtime.writer.epoch)
        async with self.lock:
            token, fingerprint = await self.runtime._session()
            owner = await self.runtime._identity(token)
            from services.chat_sync.ledger import ChatDomain
            domain = ChatDomain(owner, uid).key()
            await self.runtime._same_session(fingerprint)
            await asyncio.to_thread(self.runtime.writer.require_epoch, writer_epoch)

            async def _check_unbound_locked():
                await self.runtime._same_session(fingerprint)
                await asyncio.to_thread(self.runtime.writer.require_epoch, writer_epoch)
                if hasattr(self.adapter, "has_local_character"):
                    try:
                        has_local = await self.adapter.has_local_character(uid)
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        raise ValueError("chat_sync_unavailable") from exc
                else:
                    raise ValueError("chat_sync_unavailable")
                if has_local:
                    raise ValueError("chat_sync_delete_bound_forbidden")
                binding = await asyncio.to_thread(self.runtime.state.binding, uid)
                if binding is not None:
                    if binding["owner_id"] != owner:
                        raise ValueError("chat_sync_account_mismatch")
                    if binding.get("local_deleted_at") is None:
                        raise ValueError("chat_sync_delete_bound_forbidden")
                if await asyncio.to_thread(self.store.unfinished_import, domain) is not None:
                    raise ValueError("chat_sync_delete_bound_forbidden")
                await asyncio.to_thread(self.runtime.writer.require_epoch, writer_epoch)
                await self.runtime._same_session(fingerprint)

            from utils.character_memory import character_config_mutation_lock

            async def assert_unbound():
                async with character_config_mutation_lock:
                    await _check_unbound_locked()

            def persist_intent():
                with self.runtime.session_commit_guard(fingerprint), self.runtime._commit_lock, self.runtime.writer.locked():
                    self.runtime.writer.require_epoch(writer_epoch)
                    if self.runtime._closing:
                        raise ValueError("chat_sync_closing")
                    current_binding = self.runtime.state.binding(uid)
                    if current_binding is not None:
                        if current_binding["owner_id"] != owner:
                            raise ValueError("chat_sync_account_mismatch")
                        if current_binding.get("local_deleted_at") is None:
                            raise ValueError("chat_sync_delete_bound_forbidden")
                    if self.store.unfinished_import(domain) is not None:
                        raise ValueError("chat_sync_delete_bound_forbidden")
                    return self.runtime.state.get_or_create_cloud_deletion(owner, uid)

            async with character_config_mutation_lock:
                await _check_unbound_locked()
                intent = await asyncio.to_thread(persist_intent)
            if not intent["cloud_deleted"]:
                from services.chat_sync.runtime import ChatSyncServiceError
                try:
                    receipt = await self.runtime._request(
                        "DELETE",
                        f"/prototype/chat-sync/characters/{uid}",
                        token,
                        body=_canonical({"operationId": intent["operation_id"]}),
                        before_send=assert_unbound,
                    )
                except ChatSyncServiceError as error:
                    if not error.character_deleted:
                        raise
                else:
                    if (not isinstance(receipt, dict)
                            or receipt.keys() != {"ownerId", "characterSyncId", "operationId", "deleted"}
                            or receipt["ownerId"] != owner
                            or receipt["characterSyncId"] != uid
                            or receipt["operationId"] != intent["operation_id"]
                            or receipt["deleted"] is not True):
                        raise ValueError("invalid_chat_sync_response")
                await self.runtime._same_session(fingerprint)

                def record_deleted():
                    with self.runtime.session_commit_guard(fingerprint), self.runtime._commit_lock, self.runtime.writer.locked():
                        self.runtime.writer.require_epoch(writer_epoch)
                        self.runtime.state.mark_cloud_deleted(owner, uid, intent["operation_id"])

                await asyncio.to_thread(record_deleted)

            from utils.asyncio_executor import to_thread_through_cancellation
            async with character_config_mutation_lock:
                await _check_unbound_locked()
                await to_thread_through_cancellation(
                    self.runtime._purge_cloud_deleted_character,
                    owner, uid, intent["operation_id"], fingerprint, writer_epoch,
                )
            return {"characterSyncId": uid, "deleted": True}

    async def step(self, uid, *, presence=None, manual=False, choose_remote=False, local_hash=None, revision=None, confirm_rename=False,
                   initial_upload_only=False):
        """Poll at the existing two-minute cadence and retry approved requests exactly."""
        if self.adapter is None:
            return None
        async with self.lock:
            if not manual and not initial_upload_only:
                await self.runtime._require_automatic_character(uid)
            binding = await asyncio.to_thread(self.runtime.state.binding, uid)
            if not binding or not binding["enabled"] or not binding["binding_id"]:
                raise ValueError("chat_sync_not_enabled")
            from services.chat_sync.ledger import ChatDomain
            domain = ChatDomain(binding["owner_id"], uid).key()
            selector_only = False
            if initial_upload_only:
                # Initial publication completes already approved bytes after a role switch.
                # Recheck under the profile lock; this never observes/approves a newer draft.
                state = await asyncio.to_thread(self.store.status, domain)
                operation = await asyncio.to_thread(self.store.next_operation, state["domain"]) if state else None
                selector_only = not (state and state["base_revision"] == state["head_revision"] == 0
                                     and operation and operation["base_revision"] == 0)
                if selector_only:
                    # A saved card tap can survive a failed optional SQLite enqueue.
                    queued = await asyncio.to_thread(self.store.pending_default_version, binding["binding_id"])
                    if not queued and not await self.adapter.saved_default_version(uid, pending_only=True):
                        return state
            authenticated = await self.runtime._session() if presence is None else None
            presence = presence or authenticated[1]
            scheduler = self.runtime.scheduler
            if not await asyncio.to_thread(scheduler.claim, domain, "profile", binding["generation"], presence, manual=manual):
                if choose_remote:
                    # The UI must retain its reviewed candidates when service
                    # backpressure prevents an explicit resolution right now.
                    raise ValueError("chat_sync_retry_later")
                return state if initial_upload_only else await self.local(uid)
            selector_attempt = selector_only
            try:
                authenticated = authenticated or await self.runtime._session()
                if authenticated[1] != presence:
                    raise ValueError("chat_sync_session_changed")
                # A repaired draft must not keep masking the next selector outage.
                if not selector_only and await asyncio.to_thread(scheduler.profile_export_error_pending, domain):
                    try:
                        await self.adapter.read(uid)
                    except ValueError as exc:
                        if str(exc) in {"invalid_character_profile", "character_profile_unsupported_value"}:
                            await asyncio.to_thread(scheduler.profile_export_error, domain, str(exc))
                        else:
                            raise
                    else:
                        await asyncio.to_thread(scheduler.clear_profile_export_error, domain)
                _, request, commit = await self.runtime._bound_transport(uid, authenticated=authenticated, expected_binding=binding,
                    automatic_only=not manual and not initial_upload_only)
                # An initial approved upload can carry its queued choice after the user switches roles.
                selector_attempt = True
                received = await self.adapter.sync_default_version(uid, binding["binding_id"], self.store, request, commit,
                                                                  upload_only=initial_upload_only)
                selector_attempt = False
                if received is True:
                    await asyncio.to_thread(scheduler.selector_received, domain, selector_only=selector_only)
                elif received is False:
                    # An answered defer (404/5xx/bad body) retires only stale transport selector faults.
                    await asyncio.to_thread(scheduler.selector_responded, domain)
                if selector_only:
                    return state  # No profile read, draft publication, or profile success receipt.
                if not initial_upload_only:
                    state = await self.local(uid)
                path = f"/prototype/chat-sync/characters/{uid}/profile"
                operation = await asyncio.to_thread(self.store.next_operation, state["domain"])
                if operation is not None and not choose_remote:
                    try:
                        receipt = await request("PUT", path, bytes(operation["body"]))
                        await commit(self.store.ack, state["domain"], operation, receipt)
                    except ValueError as exc:
                        if not getattr(exc, "profile_conflict", False):
                            raise
                        await commit(self.store.conflict, operation["operation_id"])
                if initial_upload_only:
                    # Keep downloads, conflict application and later profile edits current-role only.
                    await asyncio.to_thread(scheduler.success, state["domain"], "profile")
                    return await asyncio.to_thread(self.store.status, state["domain"])
                state = await asyncio.to_thread(self.store.status, state["domain"])
                head = await request("GET", path + "?metadataOnly=true", None)
                if "profile" in head:
                    # A pre-upgrade service ignores the new query and returns its old full response.
                    self._head(uid, binding["owner_id"], head)
                    await commit(self.store.remote, state["domain"], head)
                else:
                    version = self._version(uid, binding["owner_id"], head)
                    if (version["revision"] < state["head_revision"] or (version["revision"] == state["head_revision"]
                            and version["profileHash"] != state["head_hash"])):
                        raise ValueError("invalid_character_profile_response")
                    if version["revision"] != state["head_revision"] or (version["revision"] and state["head"] is None):
                        head = self._head(uid, binding["owner_id"], await request("GET", path, None))
                        # A concurrent publication may advance the full read, never roll it back or change an existing hash.
                        if (head["revision"] < version["revision"] or (head["revision"] == version["revision"]
                                and head["profileHash"] != version["profileHash"])):
                            raise ValueError("invalid_character_profile_response")
                        await commit(self.store.remote, state["domain"], head)
                    elif (state["dirty"] or state["pending"]) and state["head"] is not None and state["local_hash"] == state["head_hash"]:
                        # Reconcile from verified cached bytes after a config-save crash or an ACK of the
                        # final local definition. ACK can already clear dirty while older approved entries
                        # remain; remote() supersedes them so they cannot republish an obsolete persona.
                        await commit(self.store.remote, state["domain"], {**version, "profile": state["head"]})
                if choose_remote:
                    await commit(self.store.choose_remote, state["domain"], local_hash, revision)
                state = await asyncio.to_thread(self.store.status, state["domain"])
                if state["apply_pending"] and not state["dirty"]:
                    # A crash after config save but before baseline commit is safe:
                    # the next raw observation recognizes the same remote hash.
                    async def before_apply():
                        await self.runtime._require_automatic_character(uid)
                    if await self.adapter.apply(uid, state, commit, confirm_rename=confirm_rename,
                                                before_apply=before_apply if not manual else None):
                        await commit(self.store.applied, state["domain"], state["local_hash"], state["head_revision"])
                    elif choose_remote:
                        # A busy conversation or unconfirmed rename keeps the
                        # reviewed dialog open; it is not a completed apply.
                        raise ValueError("chat_sync_retry_later")
                await asyncio.to_thread(scheduler.success, state["domain"], "profile")
                return await asyncio.to_thread(self.store.status, state["domain"])
            except LocalProfileExportError as exc:
                # Keep the export error visible while allowing the independent selector to keep polling.
                await asyncio.to_thread(scheduler.profile_export_error, domain, str(exc))
                raise
            except (ValueError, OSError) as exc:
                await asyncio.to_thread(scheduler.failure, domain, "profile", binding["generation"], presence, exc, selector=selector_attempt)
                raise
            finally:
                if self.runtime.recent_memory is not None:
                    self.runtime.wake_scheduler()
