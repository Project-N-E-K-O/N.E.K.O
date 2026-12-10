"""Service-authenticated ASR writeback to immutable native owner message provenance."""
from __future__ import annotations

import json

from utils.platform_content import platform_content_fingerprint


def persist_owner_speech_conn(conn, speech, *, character, platform, sender_id, chat_id):
    """Validate the whole batch before updating any row; retries are idempotent."""
    updates = {}
    for item in speech:
        mid = item["message_id"]
        if mid in updates:
            return False
        row = conn.execute(
            "SELECT content_json FROM channel_messages WHERE id=? AND platform=? "
            "AND external_chat_id=? AND sender_id=? AND lanlan_name=? "
            "AND plugin_id=? AND direction='in' AND chat_type='dm' AND trust_tier='T1' AND is_owner=1",
            (mid, platform, chat_id, sender_id, character, f"@host:{platform}"),
        ).fetchone()
        if row is None:
            return False
        content = json.loads(row["content_json"])
        if platform_content_fingerprint(content) != item["content_hash"]:
            return False
        attachments = content.get("attachments", [])
        recognized = dict(content.get("host_audio_transcripts", {}))
        for key, text in item["transcripts"].items():
            index = int(key)
            if not 0 <= index < len(attachments):
                return False
            attachment = attachments[index]
            if attachment.get("type") != "audio" or attachment.get("transcript"):
                return False
            if key in recognized and recognized[key] != text:
                return False
            recognized[key] = text
        content["host_audio_transcripts"] = recognized
        if item.get("media_complete") is not None:
            content["host_media_complete"] = item["media_complete"]
        updates[mid] = json.dumps(content, ensure_ascii=False)
    for mid, content_json in updates.items():
        conn.execute("UPDATE channel_messages SET content_json=? WHERE id=?", (content_json, mid))
    return True
