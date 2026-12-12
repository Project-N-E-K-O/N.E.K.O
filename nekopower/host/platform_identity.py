"""Seal a native inbound message's first definitive owner verdict atomically."""
from __future__ import annotations

import json
import sqlite3

from nekopower.host.platform_input import restore_content


def seal_pending_owner_verdict(
    conn: sqlite3.Connection, message_id: int, *, plugin_id: str,
    trust_tier: str, lease_token: str | None = None,
) -> dict | None:
    """Run inside Ledger.run: dispatch and consolidation share the same decision.

    Always reread the persisted verdict; a pending flag from a caller's snapshot
    cannot overwrite a decision already sealed by the other path.
    """
    row = conn.execute("SELECT * FROM channel_messages WHERE id=?", (message_id,)).fetchone()
    if row is None:
        return None
    current = dict(row)
    if (current['plugin_id'] != plugin_id or current['chat_type'] != 'dm'
            or current['direction'] != 'in'
            or (lease_token is not None and current['lease_token'] != lease_token)):
        return current
    content = restore_content(current['content_json'])
    if content.get('owner_verification_pending') is not True:
        return current
    content.pop('owner_verification_pending')
    encoded = json.dumps(content, ensure_ascii=False)
    owner = int(trust_tier == 'T1')
    conn.execute(
        "UPDATE channel_messages SET content_json=?, trust_tier=?, is_owner=? WHERE id=?",
        (encoded, trust_tier, owner, message_id),
    )
    current.update(content_json=encoded, trust_tier=trust_tier, is_owner=owner)
    return current
