"""Bounded platform content, independent of transport and model providers.

URLs are retained as opaque metadata, NOT certified safe to fetch. This module
never downloads or executes attachments; a later media resolver must enforce its
own network, size, format and time boundaries before handing bytes to Core.
"""
from __future__ import annotations

import json
import re
from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlsplit

from config import nekopower_settings as settings
from utils.platform_content import canonical_platform_words, render_platform_content


class PlatformAttachment(TypedDict):
    type: Literal["image", "audio", "video", "file"]
    url: str
    name: str
    content_type: str
    size: NotRequired[int]
    width: NotRequired[int]
    height: NotRequired[int]
    transcript: NotRequired[str]


def _label(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def normalize_attachments(value) -> list[PlatformAttachment]:
    """Keep bounded metadata, rejecting oversized or malformed containers."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("invalid_attachments")
    result = []
    for item in value[:settings.PLATFORM_INPUT_MAX_ATTACHMENTS]:
        if not isinstance(item, dict):
            raise ValueError("invalid_attachment")
        mime = _label(item.get("content_type"), 128).lower().split(";", 1)[0]
        kind = mime.split("/", 1)[0]
        if kind not in {"image", "audio", "video"}:
            kind = item.get("type")
            if kind not in ("image", "audio", "video", "file"):
                kind = "file"
        raw_url = item.get("url")
        url = raw_url.strip() if isinstance(raw_url, str) else ""
        if url.startswith("//"):
            url = "https:" + url
        # Invalid locations remain unavailable metadata, never a local-file path.
        try:
            parsed = urlsplit(url)
            if (len(url) > settings.PLATFORM_INPUT_MAX_URL_CHARS
                    or parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or any(ord(c) < 33 or ord(c) == 127 for c in url)):
                url = ""
        except ValueError:
            url = ""
        attachment = PlatformAttachment(type=kind, url=url,
            name=_label(item.get("name") or item.get("filename"), 256), content_type=mime)
        for key in ("size", "width", "height"):
            number = item.get(key)
            if type(number) is int and 0 <= number <= 2**63 - 1:
                attachment[key] = number
        transcript = item.get("transcript")
        if isinstance(transcript, str) and transcript.strip():
            attachment["transcript"] = transcript.strip()[:settings.PLATFORM_INPUT_MAX_TRANSCRIPT_CHARS]
        result.append(attachment)
    return result


def normalize_reference(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[\x21-\x7e]{1,1024}", value):
        return ""
    return value


def render_content(text: str, content: dict) -> str:
    """Bound canonical words separately from optional attachment annotations."""
    words = canonical_platform_words([{**content, "text": text}])
    if len(words) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
        raise ValueError("platform_content_too_long")
    if not content.get("attachments") and not content.get("reference"):
        return text
    rendered = render_platform_content(text, content)
    if len(rendered) > settings.PLATFORM_INPUT_MAX_RENDERED_CHARS:
        # Preserve all admitted words, even when JSON escaping/labels exceed
        # the annotation budget. Structured content stays intact in the ledger
        # for media resolution; this fallback never promotes quotes to speech.
        from config.prompts.prompts_platform_input import PLATFORM_CONTENT_COMPACT_NOTE
        compact = "\n".join(filter(None, [words, PLATFORM_CONTENT_COMPACT_NOTE]))
        # The Core wire text has the same hard bound as canonical words.
        # Optional guidance must not reject or truncate an admitted transcript.
        return compact if len(compact) <= settings.PLATFORM_CORE_MAX_TEXT_CHARS else words
    return rendered


def restore_content(raw: str) -> dict:
    """Restore only this version of host-written content from the durable ledger."""
    try:
        content = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return content if isinstance(content, dict) and content.get("version") == 1 else {}


def resolve_reference(conn, *, message_id: str, plugin_id: str, platform: str,
                      chat_id: str, chat_type: str, channel_slug: str) -> dict:
    """Resolve only same-character/same-chat stored input or delivered bot text."""
    scope = (plugin_id, platform, chat_id, chat_type, channel_slug)
    row = conn.execute(
        "SELECT m.text, m.content_json, m.sender_name, m.direction FROM channel_messages m "
        "WHERE m.plugin_id = ? AND m.platform = ? AND m.external_chat_id = ? "
        "AND m.chat_type = ? AND m.channel_slug = ? AND m.direction = 'in' "
        "AND m.external_message_id = ? LIMIT 1", (*scope, message_id),
    ).fetchone()
    if row is None:
        # Outbound history uses a semantic ID, while QQ quotes the delivery ID.
        # Joining history also excludes owner-only governance notices.
        row = conn.execute(
            "SELECT m.text, m.content_json, m.sender_name, m.direction FROM channel_messages m "
            "JOIN channel_outbox o ON m.external_message_id = 'out:' || o.semantic_key "
            "AND m.channel_slug = o.channel_slug AND m.plugin_id = o.plugin_id "
            "AND m.platform = o.platform AND m.external_chat_id = o.external_chat_id "
            "AND m.chat_type = o.chat_type "
            "WHERE m.plugin_id = ? AND m.platform = ? AND m.external_chat_id = ? "
            "AND m.chat_type = ? AND m.channel_slug = ? AND m.direction = 'out' "
            "AND o.status = 'delivered' AND o.external_msg_id = ? LIMIT 1",
            (*scope, message_id),
        ).fetchone()
    if row is None:
        return {"message_id": message_id, "status": "unavailable"}
    original = restore_content(row["content_json"])
    text = canonical_platform_words([original]) if original else row["text"]
    result = {"message_id": message_id, "status": "resolved",
              "sender_name": row["sender_name"], "direction": row["direction"],
              "text": str(text)[:settings.PLATFORM_INPUT_MAX_QUOTE_CHARS]}
    if original.get("attachments"):
        result["attachment_types"] = [item["type"] for item in original["attachments"]]
    return result
