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
from config.prompts.prompts_platform_input import PLATFORM_CONTENT_NOTE, PLATFORM_CONTENT_LIMITATION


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
    """Expose known content honestly without giving the model download URLs."""
    if not content.get("attachments") and not content.get("reference"):
        return text
    metadata = {}
    if content.get("omitted_attachments"):
        metadata["omitted_attachments"] = content["omitted_attachments"]
    if content.get("attachments"):
        metadata["attachments"] = []
        for item in content["attachments"]:
            transcript = item.get("transcript")
            has_speech = (item.get("type") == "audio"
                          and isinstance(transcript, str) and bool(transcript.strip()))
            # The media service may be unavailable, but QQ's supplied speech is
            # still usable. Do not label it as an unreadable audio attachment.
            metadata["attachments"].append({
                **{k: v for k, v in item.items() if k != "url"},
                "body_status": "platform_transcript" if has_speech else "not_read",
            })
    if content.get("reference"):
        metadata["reference"] = content["reference"]
    rendered = "\n".join(part for part in (text, PLATFORM_CONTENT_NOTE.format(
        metadata=json.dumps(metadata, ensure_ascii=False)), PLATFORM_CONTENT_LIMITATION) if part)
    if len(rendered) > settings.PLATFORM_INPUT_MAX_RENDERED_CHARS:
        raise ValueError("platform_content_too_long")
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
    text = original.get("text", row["text"])
    result = {"message_id": message_id, "status": "resolved",
              "sender_name": row["sender_name"], "direction": row["direction"],
              "text": str(text)[:settings.PLATFORM_INPUT_MAX_QUOTE_CHARS]}
    if original.get("attachments"):
        result["attachment_types"] = [item["type"] for item in original["attachments"]]
    return result
