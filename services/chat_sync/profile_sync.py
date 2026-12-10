"""Durable, consented static profiles; chat originals and memory stay independent."""

from __future__ import annotations

import asyncio
from contextlib import closing
import copy
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from services.chat_sync.writer import store_connection
from uuid import uuid4

from services.chat_sync import host as _host
from services.chat_sync.profile_protocol import (
    MAX_PROFILE_BYTES, RESERVED_PROFILE_FIELD_KEYS, decode_character_profile, encode_character_profile,
)
from utils.config_manager.reserved_schema import get_character_uid


# apply_pending is persisted before refreshing a typed persona. State 2 distinguishes a saved
# remote card whose live manager still needs confirmation from an ordinary unprocessed head.
_AWAITING_RUNTIME = 2


class StaleProfileChoice(ValueError):
    """The displayed choice expired after a successful read; the next review can proceed."""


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
    """Project saved portable fields, using a verified native slot for localized nickname lookup."""
    from utils.config_manager import get_reserved

    def fields(payload, order=()):
        """Preserve saved order and exact strings instead of normalizing prompt text."""
        if not isinstance(payload, dict) or any(not isinstance(key, str) for key in [*order, *payload]):
            raise ValueError("character_profile_unsupported_value")
        keys = list(dict.fromkeys([*order, *payload]))
        result = []
        for key in keys:
            if key not in payload or key.startswith("_") or key in RESERVED_PROFILE_FIELD_KEYS or key == "档案名":
                continue
            result.append({"key": key, "value": _field_text(payload[key])})
        return result

    ordinary = {key: value for key, value in raw.items() if key != "昵称"}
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
        from config.prompts.prompts_chara import detect_default_prompt_info, get_lanlan_prompt
        from config.prompts.prompts_persona_v2 import PROMPT_VERSION_V1, normalize_prompt_version

        effective_version = normalize_prompt_version(
            get_reserved(raw, "persona_prompt_version", default=None)
        )
        detected = detect_default_prompt_info(raw_system_prompt)
        if detected is not None:
            detected_version, detected_lang = detected
            if detected_version != effective_version:
                exported_system_prompt = get_lanlan_prompt(lang=detected_lang, version=effective_version)
        elif not raw_system_prompt and effective_version == PROMPT_VERSION_V1:
            # Use a fixed canonical locale so an unedited card never drifts across UI language changes.
            exported_system_prompt = get_lanlan_prompt(lang="en", version=PROMPT_VERSION_V1)
    from services.chat_sync import builtin_yui
    typed = builtin_yui.project(name, raw, raw_system_prompt, persona)
    if typed is not None:
        return decode_character_profile(encode_character_profile(typed))
    profile = {"schemaVersion": 1, "name": name, "nickname": builtin_yui.wire_nickname(raw),
               "systemPrompt": exported_system_prompt,
               "fields": fields(ordinary, order if isinstance(order, list) else ()), "persona": persona}
    # Validation is shared byte-for-byte with the independent service codec.
    return decode_character_profile(encode_character_profile(builtin_yui.project_reference(raw, raw_system_prompt, profile)))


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


def _classic_profile(profile):
    """Project a verified local selector only when the destination needs classic bytes."""
    if profile["schemaVersion"] == 1:
        return profile
    from config.prompts.prompts_chara import detect_default_prompt_info, get_lanlan_prompt
    legacy = {k: v for k, v in profile.items() if k not in ("templateId", "defaultPromptVersion")}
    selected = profile["defaultPromptVersion"]
    frame = detect_default_prompt_info(profile["systemPrompt"])
    if not profile["systemPrompt"] or (frame and frame[0] != selected):
        # Classic readers have no selector. Preserve the language of a recognized base and leave authored text exact.
        legacy["systemPrompt"] = get_lanlan_prompt(lang=frame[1] if frame else "en", version=selected)
    return {**legacy, "schemaVersion": 1}


def _matches_legacy_head(profile, previous_hash):
    """A client upgrade may expose two encodings of identical static data at one revision."""
    if not profile or profile["schemaVersion"] != 2:
        return False
    legacy = {key: value for key, value in profile.items() if key not in ("templateId", "defaultPromptVersion")}
    legacy["schemaVersion"] = 1
    return (_digest(encode_character_profile(legacy)) == previous_hash
            or _digest(_canonical(_classic_profile(profile))) == previous_hash)


def equivalent_local_upgrade(previous, profile):
    """Older editors reordered fields, joined lists with commas and saved the complete default frame."""
    if previous["schemaVersion"] != 1 or profile["schemaVersion"] != 2:
        return False
    if previous == _classic_profile(profile):
        return True
    from config.prompts.prompts_chara import detect_default_prompt_info
    from services.chat_sync.builtin_yui import native_fields
    if any(previous[k] != profile[k] for k in ("name", "nickname", "persona")) or profile["systemPrompt"]:
        return False
    detected = detect_default_prompt_info(previous["systemPrompt"])
    if (detected[0] if detected else "v2") != profile["defaultPromptVersion"] or (previous["systemPrompt"] and not detected):
        return False
    if previous["fields"] == profile["fields"]:
        return True  # Historical v2 views could omit the frame even for unchanged authored fields.
    old = {f["key"]: f["value"] for f in previous["fields"]}
    normalized = native_fields(old)
    return normalized is not None and len(normalized) == len(old) and normalized == profile["fields"]


class ProfileStore:
    """Retain local/remote versions and approved immutable requests per bound owner."""

    def __init__(self, path: Path):
        """Use a separate SQLite file outside Steam-managed character/memory trees."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript("""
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
                CREATE TABLE IF NOT EXISTS profile_views (domain TEXT PRIMARY KEY, view INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS profile_transmissions (
                    operation_id TEXT PRIMARY KEY, view INTEGER NOT NULL, body BLOB);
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

    def observe(self, domain: str, profile: dict):
        """A declined upload still becomes dirty, protecting it from remote replacement."""
        raw = encode_character_profile(profile)
        digest = _digest(raw)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT OR IGNORE INTO profile_versions VALUES (?,?,?)", (domain, digest, raw))
            conn.execute("INSERT OR IGNORE INTO profile_state(domain,local,local_hash) VALUES (?,?,?)", (domain, raw, digest))
            prior = conn.execute("SELECT local,local_hash,dirty,apply_pending,head_hash FROM profile_state WHERE domain=?", (domain,)).fetchone()
            # A typed card may already be on disk while its old session still owns the live prompt.
            # Keep its reviewed baseline pending until the adapter confirms a rebuilt manager.
            if prior["apply_pending"] == _AWAITING_RUNTIME and not prior["dirty"] and prior["head_hash"] == digest:
                if prior["local_hash"] != digest:
                    conn.execute("UPDATE profile_state SET local=?,local_hash=? WHERE domain=?", (raw, digest, domain))
            elif prior["local_hash"] != digest:
                # A clean classic snapshot may be observed for the first time by the new binary.
                upgrade = not prior["dirty"] and equivalent_local_upgrade(decode_character_profile(bytes(prior["local"])), profile)
                # A representation-only upgrade cannot cancel a deferred remote apply.
                conn.execute("UPDATE profile_state SET local=?,local_hash=?,dirty=?,"
                             "apply_pending=CASE WHEN ? THEN apply_pending ELSE 0 END WHERE domain=?",
                             (raw, digest, not upgrade, upgrade, domain))
        return self.status(domain)

    def status(self, domain):
        """Expose two retained candidates without merging or duplicating role identities."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if row is None:
                return None
            pending = conn.execute("SELECT COUNT(*) FROM profile_outbox WHERE domain=? AND status IN ('pending','needs_modern')", (domain,)).fetchone()[0]
        value = dict(row)
        value["local"] = decode_character_profile(bytes(value["local"]))
        value["head"] = decode_character_profile(bytes(value["head"])) if value["head"] is not None else None
        value["apply_pending"] = bool(value["apply_pending"])
        value["pending"] = pending
        value["conflict"] = bool(value["dirty"] and (value["head_revision"], value["head_hash"]) != (value["base_revision"], value["base_hash"])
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
                if not _matches_legacy_head(head["profile"], previous["head_hash"]):
                    raise ValueError("invalid_character_profile_response")
                # Re-encode only the verified common base, never a divergent or older revision.
                if (previous["base_revision"], previous["base_hash"]) == (head["revision"], previous["head_hash"]):
                    conn.execute("UPDATE profile_state SET base_hash=? WHERE domain=?", (head["profileHash"], domain))
            if raw is not None:
                conn.execute("INSERT OR IGNORE INTO profile_versions VALUES (?,?,?)", (domain, head["profileHash"], raw))
            conn.execute("UPDATE profile_state SET head_revision=?,head_hash=?,head=? WHERE domain=?",
                         (head["revision"], head["profileHash"], raw, domain))
            if raw is not None and head["profileHash"] == previous["local_hash"]:
                if previous["apply_pending"] == _AWAITING_RUNTIME and not previous["dirty"]:
                    return  # Equal disk bytes do not establish what the current conversation is using.
                conn.execute("UPDATE profile_state SET base_revision=?,base_hash=?,dirty=0,apply_pending=0 WHERE domain=?",
                             (head["revision"], head["profileHash"], domain))
                # Identical concurrent publications converge without a content
                # choice. Retain obsolete request bytes but unblock new consent.
                conn.execute("UPDATE profile_outbox SET status='superseded' WHERE domain=? AND status IN ('pending','needs_modern','conflict')", (domain,))
            elif raw is not None and not previous["dirty"]:
                # A different remote head cannot confirm the session has adopted an earlier disk save.
                conn.execute("UPDATE profile_state SET apply_pending=MAX(apply_pending,1) WHERE domain=?", (domain,))

    def approve(self, domain, expected_hash, expected_revision, *, resolve=False, operation_id=None, head_hash=None, setup_profile=None):
        """Consent pins one exact local snapshot and CAS base; retries never re-read it."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            approved_hash = _digest(encode_character_profile(setup_profile)) if setup_profile is not None else expected_hash
            if operation_id is not None:
                previous = conn.execute("SELECT domain,profile_hash FROM profile_outbox WHERE operation_id=?", (operation_id,)).fetchone()
                if previous:
                    if tuple(previous) != (domain, approved_hash):
                        raise ValueError("character_profile_changed")
                    return operation_id
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if (row is None or row["local_hash"] != expected_hash or row["head_revision"] != expected_revision
                    or (head_hash is not None and row["head_hash"] != head_hash)):
                raise ValueError("character_profile_changed")
            local = decode_character_profile(bytes(row["local"]))
            # Offline setup grants pin the exact old card, even when this build represents it as a template.
            approved = local if setup_profile is None else setup_profile
            if approved != local and not equivalent_local_upgrade(approved, local):
                raise ValueError("character_profile_changed")
            if (not resolve and (row["head_revision"], row["head_hash"]) != (row["base_revision"], row["base_hash"])
                    and row["head_hash"] != expected_hash):
                raise ValueError("character_profile_conflict")
            blocked = conn.execute("SELECT profile_hash FROM profile_outbox WHERE domain=? AND status='needs_modern'", (domain,)).fetchone()
            if resolve or (blocked and blocked["profile_hash"] != approved_hash):
                # An explicit replacement can supersede an unsent oversized snapshot and its queued successors.
                # Superseded requests remain archived rather than being rewritten.
                conn.execute("UPDATE profile_outbox SET status='superseded' WHERE domain=? AND status IN ('pending','needs_modern','conflict')", (domain,))
            previous = conn.execute("SELECT base_revision,profile_hash,operation_id FROM profile_outbox WHERE domain=? AND status IN ('pending','needs_modern') ORDER BY seq DESC LIMIT 1", (domain,)).fetchone()
            if previous and previous["profile_hash"] == approved_hash:
                return previous["operation_id"]
            base = previous[0] + 1 if previous else expected_revision
            operation_id = operation_id or uuid4().hex
            body = _canonical({"operationId": operation_id, "baseRevision": base, "profile": approved})
            conn.execute("INSERT INTO profile_outbox(operation_id,domain,body,profile_hash,base_revision) VALUES (?,?,?,?,?)",
                         (operation_id, domain, body, approved_hash, base))
            pinned = (conn.execute("SELECT view FROM profile_transmissions WHERE operation_id=?", (previous["operation_id"],)).fetchone()
                      if previous else conn.execute("SELECT view FROM profile_views WHERE domain=?", (domain,)).fetchone())
            conn.execute("INSERT INTO profile_transmissions VALUES (?,?,NULL)", (operation_id, pinned[0] if pinned else 0))
        return operation_id

    def next_operation(self, domain):
        """Only the oldest approved request may advance its predicted CAS chain."""
        with closing(self._connect()) as conn:
            if conn.execute("SELECT 1 FROM profile_outbox WHERE domain=? AND status='conflict'", (domain,)).fetchone():
                return None
            row = conn.execute("SELECT o.*, t.view AS pinned_view, (t.operation_id IS NOT NULL AND t.body IS NULL) AS unsealed "
                               "FROM profile_outbox o LEFT JOIN profile_transmissions t USING(operation_id) "
                               "WHERE o.domain=? AND o.status IN ('pending','needs_modern') ORDER BY o.seq LIMIT 1", (domain,)).fetchone()
        return dict(row) if row else None

    def record_view(self, domain, view):
        """Associate new approvals with the stream that supplied their last verified CAS base."""
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT INTO profile_views VALUES (?,?) ON CONFLICT(domain) DO UPDATE SET view=excluded.view "
                         "WHERE profile_views.view!=excluded.view", (domain, view))

    def seal(self, operation, versioned, verified_head=None):
        """Pin the wire bytes only when the negotiated destination can actually accept them."""
        op_id = operation["operation_id"]
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            # Consent may have superseded the queued snapshot since the worker selected it.
            current = conn.execute("SELECT status FROM profile_outbox WHERE operation_id=?", (op_id,)).fetchone()
            if current is None or current["status"] not in ("pending", "needs_modern"):
                raise StaleProfileChoice("character_profile_changed")
            tx = conn.execute("SELECT view,body FROM profile_transmissions WHERE operation_id=?", (op_id,)).fetchone()
            body = json.loads(operation["body"])
            if tx is None:
                # Pre-upgrade outboxes already contain immutable wire bytes and a classic CAS base.
                view, raw = body["profile"]["schemaVersion"], operation["body"]
            elif tx["body"] is not None:
                view, raw = tx["view"], bytes(tx["body"])
            else:
                view = tx["view"] or (2 if versioned else 1)
                if current["status"] == "needs_modern" and not versioned:
                    raise ValueError("character_profile_update_required")
                if (view == 2 and not versioned) or (view == 1 and current["status"] == "needs_modern"):
                    # A cached view is a CAS hint. Switch an unsent operation only against a verified common base.
                    state = conn.execute("SELECT head_revision,head_hash,head FROM profile_state WHERE domain=?", (operation["domain"],)).fetchone()
                    if (verified_head is None or state["head_revision"] != body["baseRevision"]
                            or verified_head["revision"] != body["baseRevision"]
                            or (verified_head["profileHash"] != state["head_hash"]
                                and not _matches_legacy_head(verified_head["profile"], state["head_hash"])
                                and not (state["head"] and _matches_legacy_head(
                                    decode_character_profile(bytes(state["head"])), verified_head["profileHash"])))):
                        raise ValueError("character_profile_update_required")
                    view = 2 if versioned else 1
                if view == 1:
                    body["profile"] = _classic_profile(body["profile"])
                # The original consent has passed the wire limit. Only the added fallback frame can overflow.
                if view == 1 and len(_canonical(body["profile"])) > MAX_PROFILE_BYTES:
                    conn.execute("UPDATE profile_transmissions SET view=1 WHERE operation_id=? AND body IS NULL", (op_id,))
                    conn.execute("UPDATE profile_outbox SET status='needs_modern' WHERE operation_id=?", (op_id,))
                    raw = None
                else:
                    encode_character_profile(body["profile"])
                    raw = _canonical(body)
            if raw is not None:
                conn.execute("INSERT OR REPLACE INTO profile_transmissions VALUES (?,?,?)", (op_id, view, raw))
                conn.execute("UPDATE profile_outbox SET status='pending' WHERE operation_id=? AND status='needs_modern'", (op_id,))
        if raw is None or (view == 2 and not versioned):
            raise ValueError("character_profile_update_required")
        return {**operation, "view": view, "wire": raw}

    def conflict(self, operation_id):
        """Keep a stale approved request intact until the user chooses a new operation."""
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE profile_outbox SET status='conflict' WHERE operation_id=? AND status IN ('pending','needs_modern')", (operation_id,))

    def ack(self, domain, operation, receipt):
        """Acknowledge only the fixed operation hash and exact successor revision."""
        expected = {"ownerId": json.loads(domain)[0], "characterSyncId": json.loads(domain)[1],
                    "operationId": operation["operation_id"], "revision": operation["base_revision"] + 1,
                    "profileHash": operation["profile_hash"]}
        profile = json.loads(operation.get("wire", operation["body"]))["profile"]
        expected["profileHash"] = _digest(encode_character_profile(profile))
        if receipt != expected and operation.get("view") == 2 and profile["schemaVersion"] == 1:
            # A compatibility edit may change only the nickname/preset of the verified template.
            for version in ("v1", "v2"):
                candidate = {**profile, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": version}
                digest = _digest(encode_character_profile(candidate))
                if receipt == {**expected, "profileHash": digest}:
                    profile, expected = candidate, receipt
                    break
        if receipt != expected:
            raise ValueError("invalid_character_profile_receipt")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            conn.execute("UPDATE profile_outbox SET status='ack' WHERE operation_id=? AND body=?",
                         (operation["operation_id"], operation["body"]))
            if operation.get("view") and row["head_revision"] <= receipt["revision"]:
                conn.execute("INSERT OR REPLACE INTO profile_views VALUES (?,?)", (domain, operation["view"]))
            # A repeated old receipt cannot split a newer revision/hash pair.
            if row["base_revision"] <= receipt["revision"]:
                conn.execute("UPDATE profile_state SET base_revision=?,base_hash=? WHERE domain=?",
                             (receipt["revision"], receipt["profileHash"], domain))
            if row["head_revision"] <= receipt["revision"]:
                conn.execute("UPDATE profile_state SET head_revision=?,head_hash=?,head=? WHERE domain=?",
                             (receipt["revision"], receipt["profileHash"], encode_character_profile(profile), domain))
            # A legacy setup upload can acknowledge an unchanged card now stored in its typed representation.
            same_local = row["local_hash"] == operation["profile_hash"] or equivalent_local_upgrade(
                json.loads(operation["body"])["profile"], decode_character_profile(bytes(row["local"])))
            if same_local and row["head_revision"] <= receipt["revision"]:
                merged = operation.get("view") == 2 and receipt["profileHash"] != operation["profile_hash"]
                conn.execute("UPDATE profile_state SET dirty=0,apply_pending=? WHERE domain=?", (merged, domain))

    def choose_remote(self, domain, expected_hash, expected_revision, head_hash=None):
        """Choosing the retained remote candidate is explicit and generation-specific."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            if (row is None or row["local_hash"] != expected_hash or row["head_revision"] != expected_revision
                    or row["head"] is None or (head_hash is not None and row["head_hash"] != head_hash)):
                raise StaleProfileChoice("character_profile_changed")
            conn.execute("UPDATE profile_outbox SET status='superseded' WHERE domain=? AND status IN ('pending','needs_modern','conflict')", (domain,))
            conn.execute("UPDATE profile_state SET dirty=0,apply_pending=MAX(apply_pending,1) WHERE domain=?", (domain,))

    def await_runtime(self, domain, expected_hash, revision):
        """Preserve the apply intent across a crash between saving the card and rebuilding its session."""
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE profile_state SET apply_pending=? WHERE domain=? AND local_hash=? AND head_revision=? "
                         "AND dirty=0 AND apply_pending=1", (_AWAITING_RUNTIME, domain, expected_hash, revision))

    def applied(self, domain, expected_hash, revision):
        """Commit the selected remote baseline after configuration persistence succeeds."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM profile_state WHERE domain=?", (domain,)).fetchone()
            same_saved_head = row["apply_pending"] == _AWAITING_RUNTIME and row["local_hash"] == row["head_hash"]
            if (row["local_hash"] != expected_hash and not same_saved_head) or row["head_revision"] != revision or row["dirty"]:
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
            conn.execute("UPDATE profile_imports SET completed=1 WHERE domain=?", (domain,))


class DesktopProfileAdapter:
    """Read saved raw profiles and apply approved revisions without memory edit APIs."""

    def __init__(self, config_manager):
        """Keep the chosen storage root; no runtime data is loaded at construction."""
        self.config = config_manager

    async def _card(self, uid):
        """Resolve by immutable UID, never a copied name or card-local identifier."""
        characters = await self.config.aload_characters()
        for name, raw in characters.get("猫娘", {}).items():
            if isinstance(raw, dict) and get_character_uid(raw) == uid:
                return name, raw
        raise ValueError("chat_sync_character_not_found")

    async def read(self, uid):
        """Offline consent and dirty tracking use the same representation across reconnects."""
        name, card = await self._card(uid)
        return export_profile(name, card)

    def busy(self, name):
        """An active/starting conversation keeps its current prompt until it is idle."""
        manager = (_host.get_session_manager() or {}).get(name)
        # Asked even without a manager: a missing predicate raises instead of
        # reporting "not busy".
        return _host.conversation_busy(manager)

    async def delete(self, uid, before_delete):
        """Use the host's complete role/history/memory deletion transaction."""
        return await _host.delete_character(uid, before_delete)

    async def _refresh_runtime(self, name, previous_manager):
        refreshed = await _host.get_init_one_catgirl()(name, is_new=False)
        if isinstance(refreshed, bool):
            return refreshed
        # Older host adapters do not return a receipt. A retained manager is unconfirmed.
        current = (_host.get_session_manager() or {}).get(name)
        return current is None or current is not previous_manager

    async def apply(self, uid, status, commit, *, confirm_rename=False, before_apply=None, before_runtime_apply=None):
        """Preserve identity/avatar/preferences and bypass greeting/recent-clear paths."""
        from services.chat_sync import builtin_yui
        from utils.character_memory import character_config_mutation_lock
        from utils.config_manager import delete_reserved, get_reserved, set_reserved

        async with character_config_mutation_lock:
            if before_apply is not None:
                await before_apply()
            name, card = await self._card(uid)
            current = export_profile(name, card)
            target = status["head"]
            # A native card can deliberately re-export the exact classic head it accepted.
            needs_refresh_receipt = (target["schemaVersion"] == 2 or current["schemaVersion"] == 2
                                     or (status.get("local") or {}).get("schemaVersion") == 2
                                     or (bool(get_reserved(card, "synced_yui_template")) and builtin_yui.native_identity(name, card)))
            current_hash = _digest(encode_character_profile(current))
            resume_refresh = status.get("apply_pending") and current_hash == status.get("head_hash")
            if current_hash != status["local_hash"] and not resume_refresh:
                raise ValueError("character_profile_changed")
            manager = (_host.get_session_manager() or {}).get(current["name"]) if needs_refresh_receipt or resume_refresh else None
            if (self.busy(current["name"]) or getattr(manager, "is_starting", False) or getattr(manager, "is_active", False)):
                return False
            if needs_refresh_receipt and before_runtime_apply is not None:
                await before_runtime_apply()
            if resume_refresh:
                # A retry needs only the runtime refresh. The approved card and its identity are already on disk.
                token = _host.pending_persona_pull_token(target["name"])
                confirmed = await self._refresh_runtime(target["name"], manager)
                if confirmed:
                    _host.clear_persona_runtime_unsynced(target["name"], token)
                return confirmed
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
            previous_prompt = get_reserved(raw, "system_prompt", default="", legacy_keys=("system_prompt",))
            from config.prompts.prompts_chara import detect_default_prompt_info
            builtin = (builtin_yui.native_identity(current["name"], raw) and (not previous_prompt or detect_default_prompt_info(previous_prompt))
                       and builtin_yui.portable_default(target))
            if not builtin:
                builtin_yui.remember_native_identity(current["name"], raw)
                builtin_yui.remember_reference(raw, target)
                delete_reserved(raw, "synced_yui_template")
                for key in list(raw):
                    if not key.startswith("_") and key not in RESERVED_PROFILE_FIELD_KEYS and key != "档案名":
                        raw.pop(key)
                for field in target["fields"]:
                    key, value = field["key"], field["value"]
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
            if not builtin:
                raw["昵称"] = target["nickname"]
                set_reserved(raw, "field_order", [field["key"] for field in target["fields"]] + ["昵称"])
            set_reserved(raw, "system_prompt", target["systemPrompt"])
            raw.pop("system_prompt", None)
            detected_base_version = builtin_yui.runtime_base_version(target)
            if detected_base_version is not None:
                set_reserved(raw, "persona_prompt_version", detected_base_version)
            else:
                delete_reserved(raw, "persona_prompt_version")
            if builtin:
                # Keep the PC's typed native card; only the explicit selector belongs in its runtime.
                version = target.get("defaultPromptVersion") or detected_base_version or get_reserved(previous_raw, "persona_prompt_version") or "v2"
                if not target.get("defaultPromptVersion") and not detected_base_version and target["persona"] and get_reserved(previous_raw, "persona_prompt_version") in ("v1", "v2"):
                    version = get_reserved(previous_raw, "persona_prompt_version")
                set_reserved(raw, "system_prompt", "")
                set_reserved(raw, "persona_prompt_version", version)
                native_nicknames = builtin_yui.apply_native_nickname(raw, target)
                set_reserved(raw, "synced_yui_template", {"profile": target, "version": version, "native_nicknames": native_nicknames})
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
            if cleared_persona_state:
                unsynced_token = (_host.pending_persona_pull_token(target["name"], create=True) if needs_refresh_receipt
                                  else _host.mark_persona_runtime_unsynced(target["name"]))
                manager = (_host.get_session_manager() or {}).get(target["name"])
            elif needs_refresh_receipt:
                # A newer cloud revision may finish the same previously deferred runtime refresh.
                unsynced_token = _host.pending_persona_pull_token(target["name"])
        # Existing conversations retain their histories. A typed apply needs a confirmed runtime refresh.
        if needs_refresh_receipt or cleared_persona_state:
            confirmed = await self._refresh_runtime(target["name"], manager)
            if confirmed and unsynced_token is not None:
                _host.clear_persona_runtime_unsynced(target["name"], unsynced_token)
            return confirmed if needs_refresh_receipt else True
        await _host.get_init_one_catgirl()(target["name"], is_new=False)
        return True

    async def import_new(self, uid, profile, commit):
        """Explicit imports create once with the cloud UID and local avatar/voice defaults."""
        from config.character_defaults import DEFAULT_LANLAN_TEMPLATE
        from utils import api_config_loader
        from utils.character_memory import character_config_mutation_lock
        from utils.config_manager import delete_reserved, set_reserved
        from utils.config_manager.reserved_schema import ensure_catgirl_character_id

        async with character_config_mutation_lock:
            characters = await self.config.aload_characters()
            for name, raw in characters.get("猫娘", {}).items():
                if isinstance(raw, dict) and get_character_uid(raw) == uid:
                    return name, True
            name = profile["name"]
            if _profile_name_invalid(name):
                raise ValueError("character_profile_name_invalid")
            if name in characters.get("猫娘", {}):
                raise ValueError("character_profile_name_conflict")
            if any(field["key"] in {"昵称", "档案名"} for field in profile["fields"]):
                raise ValueError("character_profile_unsupported_value")
            raw = copy.deepcopy(next(iter(DEFAULT_LANLAN_TEMPLATE.values())))
            for key in list(raw):
                if not key.startswith("_"):
                    raw.pop(key)
            raw.update({field["key"]: field["value"] for field in profile["fields"]})
            from services.chat_sync.builtin_yui import remember_reference, runtime_base_version
            remember_reference(raw, profile, separate=True)
            raw["昵称"] = profile["nickname"]
            set_reserved(raw, "character_uid", uid)
            ensure_catgirl_character_id(raw)
            set_reserved(raw, "voice_id", api_config_loader.get_new_character_default_voice_id())
            set_reserved(raw, "system_prompt", profile["systemPrompt"])
            detected_base_version = runtime_base_version(profile)
            if detected_base_version is not None:
                set_reserved(raw, "persona_prompt_version", detected_base_version)
            else:
                delete_reserved(raw, "persona_prompt_version")
            set_reserved(raw, "field_order", [field["key"] for field in profile["fields"]] + ["昵称"])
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
        # Do not mark a new-character greeting, select this role, or touch memory.
        await _host.get_init_one_catgirl()(name, is_new=False)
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
        profile = await self.adapter.read(uid)
        return await asyncio.to_thread(self.store.observe, domain, profile)

    async def approve(self, uid, local_hash, revision, *, resolve=False, head_hash=None):
        """Durably accept explicit consent even offline; the worker sends it later."""
        state = await self.local(uid)
        if state["local_hash"] != local_hash:
            raise ValueError("character_profile_changed")
        operation_id = await asyncio.to_thread(self.store.approve, state["domain"], local_hash, revision, resolve=resolve, head_hash=head_hash)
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
        candidate = head["profile"]
        if isinstance(candidate, dict):
            schema = candidate.get("schemaVersion")
            if ((type(schema) is int and schema > 2) or (schema == 2 and isinstance(candidate.get("templateId"), str)
                    and isinstance(candidate.get("defaultPromptVersion"), str) and (candidate["templateId"] != "builtin:yui"
                    or candidate["defaultPromptVersion"] not in ("v1", "v2")))):
                raise ValueError("character_profile_update_required")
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
            try:
                existing_profile = await self.adapter.read(uid)
            except ValueError as exc:
                if str(exc) != "chat_sync_character_not_found":
                    raise
                existing_profile = None
            if existing_profile is not None and unfinished is None:
                # Opening an existing UID shows its current consent state. It
                # never duplicates the role or silently resumes a local pause.
                return {"characterSyncId": uid, "displayName": existing_profile["name"], "existing": True,
                        "enabled": bool(binding and binding["enabled"]), "profileHash": _digest(encode_character_profile(existing_profile))}
            async def commit(operation, *args):
                """Before binding exists, pin creation to the same locally guarded account."""
                await self.runtime._same_session(fingerprint)
                def apply():
                    with self.runtime.session_commit_guard(fingerprint), self.runtime._commit_lock, self.runtime.writer.locked():
                        self.runtime.writer.require_epoch(writer_epoch)
                        if self.runtime._closing:
                            raise ValueError("chat_sync_closing")
                        binding = self.runtime.state.binding(uid)
                        if binding and binding["owner_id"] != head["ownerId"]:
                            raise ValueError("chat_sync_account_mismatch")
                        return operation(*args)
                return await asyncio.to_thread(apply)
            # prepare_binding provides the existing durable request ID and rejects
            # old-owner reuse before config creation or any cloud write.
            await commit(self.runtime.state.prepare_binding, ChatDomain(head["ownerId"], uid))
            retained = await commit(self.store.import_intent, domain, head)
            name, existing = await self.adapter.import_new(uid, retained["profile"], commit)
            await asyncio.to_thread(self.runtime.writer.require_epoch, writer_epoch)
            local = await self.local(uid)
            await commit(self.store.remote, domain, retained)
            await self.runtime.enable(uid, name, expected_writer_epoch=writer_epoch)
            await commit(self.store.complete_import, domain)
            return {"characterSyncId": uid, "displayName": name, "existing": existing, "enabled": True,
                    "profileHash": local["local_hash"]}

    async def step(self, uid, *, presence=None, manual=False, choose_remote=False, local_hash=None, revision=None, confirm_rename=False,
                   initial_upload_only=False, head_hash=None):
        """Poll at the existing two-minute cadence and retry approved requests exactly."""
        if self.adapter is None:
            return None
        async with self.lock:
            if not manual and not initial_upload_only:
                await self.runtime._require_automatic_character(uid)
            binding = await asyncio.to_thread(self.runtime.state.binding, uid)
            if not binding or not binding["enabled"] or not binding["binding_id"]:
                raise ValueError("chat_sync_not_enabled")
            if initial_upload_only:
                # Initial publication completes already approved bytes after a role switch.
                # Recheck under the profile lock; this never observes/approves a newer draft.
                from services.chat_sync.ledger import ChatDomain
                state = await asyncio.to_thread(self.store.status, ChatDomain(binding["owner_id"], uid).key())
                operation = await asyncio.to_thread(self.store.next_operation, state["domain"]) if state else None
                if (not state or state["base_revision"] != 0 or state["head_revision"] != 0
                        or not operation or operation["base_revision"] != 0):
                    return state
            else:
                state = await self.local(uid)
            authenticated = await self.runtime._session() if presence is None else None
            presence = presence or authenticated[1]
            scheduler = self.runtime.scheduler
            if not await asyncio.to_thread(scheduler.claim, state["domain"], "profile", binding["generation"], presence, manual=manual):
                if choose_remote:
                    # The UI must retain its reviewed candidates when service
                    # backpressure prevents an explicit resolution right now.
                    raise ValueError("chat_sync_retry_later")
                return state
            try:
                authenticated = authenticated or await self.runtime._session()
                if authenticated[1] != presence:
                    raise ValueError("chat_sync_session_changed")
                _, request, commit = await self.runtime._bound_transport(uid, authenticated=authenticated, expected_binding=binding,
                    automatic_only=not manual and not initial_upload_only)
                path = f"/prototype/chat-sync/characters/{uid}/profile"
                operation = await asyncio.to_thread(self.store.next_operation, state["domain"])
                if operation is not None and not choose_remote:
                    try:
                        modern = not getattr(self.runtime, "_profile_legacy_origin", None)
                        verified_head = None
                        if operation["unsealed"] and (
                            (operation["pinned_view"] == 2 and not modern)
                            or (operation["pinned_view"] == 1 and modern and operation["status"] == "needs_modern")
                        ):
                            verified_head = self._head(uid, binding["owner_id"], await request("GET", path, None))
                        if verified_head and verified_head["revision"] > operation["base_revision"]:
                            # Retain the newer verified card so the user can choose it or approve a new local base.
                            await commit(self.store.remote, state["domain"], verified_head)
                            await commit(self.store.conflict, operation["operation_id"])
                        else:
                            operation = await commit(self.store.seal, operation, modern, verified_head)
                            classic_retry = operation["view"] == 1 and getattr(self.runtime, "_profile_format_origin", None)
                            receipt = await request("PUT", path + ("?profileView=1" if classic_retry else ""), operation["wire"])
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
                # A verified rollback must not replace the richer view or permanently block this lane.
                if getattr(self.runtime, "_profile_legacy_origin", None) and state["head"] and state["head"]["schemaVersion"] == 2:
                    old = self._head(uid, binding["owner_id"], head) if "profile" in head else self._version(uid, binding["owner_id"], head)
                    if old["revision"] == state["head_revision"] and _matches_legacy_head(state["head"], old["profileHash"]):
                        raise ValueError("character_profile_update_required")
                if "profile" in head:
                    # A pre-upgrade service ignores the new query and returns its old full response.
                    self._head(uid, binding["owner_id"], head)
                    await commit(self.store.remote, state["domain"], head)
                else:
                    version = self._version(uid, binding["owner_id"], head)
                    if (version["revision"] < state["head_revision"] or (version["revision"] == state["head_revision"]
                            and version["profileHash"] != state["head_hash"] and state["head"] and state["head"]["schemaVersion"] != 1)):
                        raise ValueError("invalid_character_profile_response")
                    if version["revision"] != state["head_revision"] or version["profileHash"] != state["head_hash"] or (version["revision"] and state["head"] is None):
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
                await commit(self.store.record_view, state["domain"], 1 if getattr(self.runtime, "_profile_legacy_origin", None) else 2)
                if choose_remote:
                    await commit(self.store.choose_remote, state["domain"], local_hash, revision, head_hash)
                state = await asyncio.to_thread(self.store.status, state["domain"])
                if state["apply_pending"] and not state["dirty"]:
                    # The adapter records the intent before saving a card that needs a confirmed runtime refresh.
                    async def before_apply():
                        await self.runtime._require_automatic_character(uid)
                    async def before_runtime_apply():
                        await commit(self.store.await_runtime, state["domain"], state["local_hash"], state["head_revision"])
                    if await self.adapter.apply(uid, state, commit, confirm_rename=confirm_rename,
                                                before_apply=before_apply if not manual else None,
                                                before_runtime_apply=before_runtime_apply):
                        await commit(self.store.applied, state["domain"], state["local_hash"], state["head_revision"])
                    elif choose_remote:
                        # A busy conversation or unconfirmed rename keeps the
                        # reviewed dialog open; it is not a completed apply.
                        raise ValueError("chat_sync_retry_later")
                await asyncio.to_thread(scheduler.success, state["domain"], "profile")
                return await asyncio.to_thread(self.store.status, state["domain"])
            except StaleProfileChoice:
                # Transport succeeded. Clear its claim so a fresh manual choice can run immediately.
                await asyncio.to_thread(scheduler.success, state["domain"], "profile", pending=True)
                raise
            except (ValueError, OSError) as exc:
                await asyncio.to_thread(scheduler.failure, state["domain"], "profile", binding["generation"], presence, exc)
                raise
            finally:
                if self.runtime.recent_memory is not None:
                    self.runtime.wake_scheduler()
