"""Bounded platform-neutral attachment metadata; URLs are not trusted fetch targets."""
from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlsplit
from config import platform_settings as settings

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
    if not isinstance(value, list) or len(value) > settings.PLATFORM_INPUT_MAX_ATTACHMENTS:
        raise ValueError("invalid_attachments")
    result = []
    for item in value[:settings.PLATFORM_INPUT_MAX_ATTACHMENTS]:
        if not isinstance(item, dict):
            raise ValueError("invalid_attachment")
        mime = _label(item.get("content_type"), 128).lower().split(";", 1)[0]
        # A voice message can use an MP4 container labelled video/mp4.
        kind = "audio" if item.get("type") == "audio" else mime.split("/", 1)[0]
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
            if len(transcript.strip()) > settings.PLATFORM_INPUT_MAX_TRANSCRIPT_CHARS:
                raise ValueError("audio_transcript_too_long")
            attachment["transcript"] = transcript.strip()
        result.append(attachment)
    return result
