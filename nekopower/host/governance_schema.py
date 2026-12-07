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
"""SQLite DDL, ultra-high-risk categories, and unified numeric limit registry for Messenger governance.

Kept strictly inside ``nekopower/host/`` layering (stdlib + ``config.nekopower_settings`` only).
"""

from __future__ import annotations

from dataclasses import dataclass

from config import nekopower_settings as settings

# The 12 ultra-high-risk categories (Confirmation 1A).
# Default: desktop-only (T0) approval. Remote approval from a bound owner DM (T1) is
# permitted ONLY when explicitly unlocked via the local Settings UI (<RemoteUnlockCard />),
# and even when unlocked always enforces allow_and_notify + full governance_audit.
ULTRA_HIGH_RISK_CATEGORIES: tuple[str, ...] = (
    "file_delete_format",
    "system_startup_config",
    "package_management",
    "credentials_secrets",
    "process_power_control",
    "network_exposure",
    "sensitive_bulk_write",
    "desktop_input_control",
    "plugin_lifecycle_privilege",
    "governance_self_modify",
    "owner_account_binding",
    "sandbox_security_toggle",
)
ULTRA_HIGH_RISK_CATEGORY_SET: frozenset[str] = frozenset(ULTRA_HIGH_RISK_CATEGORIES)

# Hard boundaries that can NEVER be raised via limit_bonuses or Q<id> approvals.
NON_RAISABLE_LIMITS: frozenset[str] = frozenset(
    {
        "direction_matrix",
        "evidence_formal_checks",
        "ultra_high_risk_unlock",
        "server_free_quota",
    }
)

POLICY_MODES: frozenset[str] = frozenset({"allow", "allow_and_notify", "require_approval", "deny"})
POLICY_SCOPE_KINDS: frozenset[str] = frozenset({"channel", "platform", "chat_type", "all"})
# Runtime-measured budget dimensions enforced in PR 3/4. Monetary ("money") budgets are
# deferred until UsageEvent emits provider-verified cost data so no active rule silently
# accrues zero consumption.
BUDGET_DIMENSIONS: frozenset[str] = frozenset({"duration", "tokens", "count"})
BUDGET_PERIODS: frozenset[str] = frozenset({"daily", "weekly"})
APPROVAL_KINDS: frozenset[str] = frozenset(
    {
        "limit_raise",
        "action",
        "policy_upsert",
        "budget_upsert",
        "desktop_governance",
    }
)
APPROVAL_STATUSES: frozenset[str] = frozenset({"pending", "approved", "denied", "expired"})


@dataclass(frozen=True, slots=True)
class LimitSpec:
    """Metadata for one registered numeric limit that supports temporary ``limit_bonuses``."""

    key: str
    default: float
    unit: str
    scope: str  # "global" | "channel" | "session"
    min_value: float = 0.0
    max_bonus: float | None = None
    enforced_by: str = "always"  # "always" | "budget_rule"


def build_limit_registry() -> dict[str, LimitSpec]:
    """Build the PR 3/4 registry of runtime-wired raisable numeric limits.

    ``dialogue_external_max_requests`` (``enforced_by="always"``) enforces its default
    directly on every external turn (``ExternalChannelAdapter._admit_dialogue_turn``).
    ``channel_daily_*`` (``enforced_by="budget_rule"``) provide temporary additive bonuses
    on top of enabled ``budget_rules`` matching that dimension in
    ``GovernanceEngine._check_budgets_conn`` (when no budget rule is configured for a
    dimension, no cap is enforced and ``default`` serves only as a reference baseline).
    PR 4/4 consolidation / cross-session / side-answer limit keys are registered in PR 4/4
    alongside their runtime enforcement sites.
    ``session_messages_per_hour`` and ``session_asks_per_hour`` are the hourly caps on
    ``message_session`` / ``ask_session`` of any session (task agent or messenger dialogue),
    read in ``MessagingMixin`` with ``scope_key="global"``. ``session_ask_max_requests`` is
    the request ceiling of the copy that answers an ``ask_session`` of a session that is not
    a messenger dialogue (those use ``dialogue_ask_max_requests``), fixed when it is asked.
    ``task_agent_max_concurrent`` is the number of task agents at work at the same time,
    read where ``TaskAgentManager`` gives places (``_read_limit``).
    """
    specs = (
        LimitSpec(
            key="dialogue_external_max_requests",
            default=float(settings.DIALOGUE_EXTERNAL_TURN_MAX_REQUESTS),
            unit="requests",
            scope="channel",
            min_value=1.0,
            max_bonus=float(settings.MESSENGER_DIALOGUE_EXTERNAL_MAX_REQUESTS_BONUS),
            enforced_by="always",
        ),
        LimitSpec(
            key="channel_daily_tokens",
            default=200_000.0,
            unit="tokens",
            scope="channel",
            min_value=0.0,
            max_bonus=2_000_000.0,
            enforced_by="budget_rule",
        ),
        LimitSpec(
            key="channel_daily_count",
            default=100.0,
            unit="count",
            scope="channel",
            min_value=0.0,
            max_bonus=1_000.0,
            enforced_by="budget_rule",
        ),
        LimitSpec(
            key="channel_daily_duration_seconds",
            default=3_600.0,
            unit="seconds",
            scope="channel",
            min_value=0.0,
            max_bonus=43_200.0,
            enforced_by="budget_rule",
        ),
        LimitSpec(
            key="channel_consolidation_interval_seconds",
            default=float(settings.MESSENGER_CONSOLIDATION_INTERVAL_HOURS) * 3_600.0,
            unit="seconds",
            scope="channel",
            min_value=1_800.0,
            max_bonus=86_400.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="channel_consolidation_input_max_tokens",
            default=float(settings.MESSENGER_CONSOLIDATION_INPUT_MAX_TOKENS),
            unit="tokens",
            scope="channel",
            min_value=500.0,
            max_bonus=8_000.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="dialogue_ask_max_requests",
            default=float(settings.MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS),
            unit="requests",
            scope="channel",
            min_value=1.0,
            max_bonus=6.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="side_answer_max_per_hour",
            default=float(settings.MESSENGER_MAIN_SIDE_ANSWER_PER_HOUR),
            unit="count",
            scope="global",
            min_value=1.0,
            max_bonus=30.0,
            enforced_by="always",
        ),
        LimitSpec(
            # The main dialogue asking a session (``ask_task_agent``): a pool of
            # its own, counted globally the way ``side_answer_max_per_hour`` is.
            key="ask_task_agent_max_per_hour",
            default=float(settings.MAIN_ASK_TASK_AGENT_PER_HOUR),
            unit="count",
            scope="global",
            min_value=1.0,
            max_bonus=100.0 - float(settings.MAIN_ASK_TASK_AGENT_PER_HOUR),
            enforced_by="always",
        ),
        LimitSpec(
            key="owner_dm_extract_max_batches",
            default=float(settings.MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES),
            unit="count",
            scope="channel",
            min_value=1.0,
            max_bonus=6.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="session_messages_per_hour",
            default=float(settings.SESSION_MESSAGES_PER_HOUR),
            unit="count",
            scope="global",
            min_value=1.0,
            max_bonus=80.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="session_asks_per_hour",
            default=float(settings.SESSION_ASKS_PER_HOUR),
            unit="count",
            scope="global",
            min_value=1.0,
            max_bonus=40.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="session_ask_max_requests",
            default=float(settings.SESSION_ASK_MAX_REQUESTS),
            unit="requests",
            scope="global",
            min_value=1.0,
            max_bonus=24.0,
            enforced_by="always",
        ),
        LimitSpec(
            key="task_agent_max_concurrent",
            default=float(settings.TASK_AGENT_MAX_CONCURRENT),
            unit="count",
            scope="global",
            min_value=1.0,
            # Below ``DSH_SESSION_SLOTS`` (16) with the bonus at its most: a session that is
            # closing still holds its slot while the next one starts.
            max_bonus=5.0,
            enforced_by="always",
        ),
    )
    return {spec.key: spec for spec in specs}


LIMIT_REGISTRY: dict[str, LimitSpec] = build_limit_registry()


GOVERNANCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS governance_policies (
    id TEXT PRIMARY KEY,
    scope_kind TEXT NOT NULL,
    scope_value TEXT NOT NULL DEFAULT '',
    action_pattern TEXT NOT NULL,
    mode TEXT NOT NULL,
    evidence_ref TEXT NOT NULL DEFAULT '',
    evidence_excerpt TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'desktop_ui',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS governance_policies_scope ON governance_policies (enabled, scope_kind, scope_value);

CREATE TABLE IF NOT EXISTS budget_rules (
    id TEXT PRIMARY KEY,
    scope_kind TEXT NOT NULL,
    scope_value TEXT NOT NULL DEFAULT '',
    actor_key TEXT NOT NULL DEFAULT '',
    dimension TEXT NOT NULL,
    period TEXT NOT NULL,
    limit_value REAL NOT NULL,
    evidence_ref TEXT NOT NULL DEFAULT '',
    evidence_excerpt TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'desktop_ui',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS budget_rules_lookup ON budget_rules (enabled, dimension, period, scope_kind, scope_value);

CREATE TABLE IF NOT EXISTS budget_usage_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id TEXT NOT NULL DEFAULT '',
    scope_key TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    chat_type TEXT NOT NULL DEFAULT '',
    actor_key TEXT NOT NULL DEFAULT '',
    dimension TEXT NOT NULL,
    amount REAL NOT NULL,
    recorded_at REAL NOT NULL,
    reference_id TEXT NOT NULL DEFAULT '',
    lease_token TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS budget_usage_window ON budget_usage_ledger (dimension, scope_key, recorded_at);

CREATE TABLE IF NOT EXISTS limit_bonuses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    limit_key TEXT NOT NULL,
    scope_key TEXT NOT NULL DEFAULT 'global',
    delta REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    approval_id TEXT NOT NULL DEFAULT '',
    evidence_ref TEXT NOT NULL DEFAULT '',
    granted_by TEXT NOT NULL DEFAULT 'desktop_ui',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL
);
CREATE INDEX IF NOT EXISTS limit_bonuses_active ON limit_bonuses (limit_key, scope_key, expires_at);

CREATE TABLE IF NOT EXISTS approval_requests (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    lanlan_name TEXT NOT NULL DEFAULT '',
    requester_channel_slug TEXT NOT NULL DEFAULT '',
    requester_session_id TEXT NOT NULL DEFAULT '',
    action_kind TEXT NOT NULL DEFAULT '',
    target_scope TEXT NOT NULL DEFAULT 'global',
    ultra_high_risk_category TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL DEFAULT '',
    evidence_ref TEXT NOT NULL DEFAULT '',
    evidence_excerpt TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    decision TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    decided_evidence_ref TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    decided_at REAL
);
CREATE INDEX IF NOT EXISTS approval_requests_pending ON approval_requests (status, expires_at, created_at);

CREATE TABLE IF NOT EXISTS remote_unlocks (
    category TEXT PRIMARY KEY,
    unlocked_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    unlocked_by TEXT NOT NULL DEFAULT 'desktop_ui',
    reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS owner_effects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id TEXT NOT NULL DEFAULT '',
    effect_kind TEXT NOT NULL,
    target_key TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    applied_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS owner_effects_approval ON owner_effects (approval_id, applied_at);

CREATE TABLE IF NOT EXISTS governance_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    actor_channel_slug TEXT NOT NULL DEFAULT '',
    actor_trust_tier TEXT NOT NULL DEFAULT 'T2',
    action_kind TEXT NOT NULL,
    target_scope TEXT NOT NULL DEFAULT '',
    evidence_ref TEXT NOT NULL DEFAULT '',
    evidence_excerpt TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS governance_audit_recent ON governance_audit (ts DESC, id DESC);

CREATE TABLE IF NOT EXISTS shared_artifacts (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL DEFAULT '',
    mime TEXT NOT NULL DEFAULT 'application/octet-stream',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    storage_relpath TEXT NOT NULL,
    source_channel_slug TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    deleted_at REAL
);
CREATE INDEX IF NOT EXISTS shared_artifacts_expiry ON shared_artifacts (deleted_at, expires_at);

CREATE TABLE IF NOT EXISTS artifact_grants (
    artifact_id TEXT NOT NULL,
    channel_slug TEXT NOT NULL,
    granted_by TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL,
    PRIMARY KEY (artifact_id, channel_slug)
);
CREATE INDEX IF NOT EXISTS artifact_grants_channel ON artifact_grants (channel_slug, artifact_id);
"""
