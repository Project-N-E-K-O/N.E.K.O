"""Separate canonical platform words from transient quote/attachment context."""


def canonical_platform_words(contents, *, include_host_transcripts=False):
    """Preserve body and audio words in order; stored host ASR is opt-in."""
    parts = []
    for content in contents:
        text = content.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
        recognized = content.get("host_audio_transcripts", {}) if include_host_transcripts else {}
        for index, attachment in enumerate(content.get("attachments") or []):
            transcript = attachment.get("transcript")
            if not transcript and isinstance(recognized, dict):
                transcript = recognized.get(str(index))
            if (attachment.get("type") == "audio" and isinstance(transcript, str)
                    and transcript.strip()):
                parts.append(transcript.strip())
    return "\n".join(parts)


def platform_content_fingerprint(content):
    """Hash immutable transport content, excluding service-owned ASR writeback."""
    import hashlib
    import json
    raw = {key: value for key, value in content.items() if key != "host_audio_transcripts"}
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def render_platform_content(text: str, content: dict, *, transcript_status="platform_transcript") -> str:
    """Render bounded caller-owned input without URLs or duplicate speech.

    Host enforces the transport rendering limit; Core has separate canonical
    body and structured-input limits, including verified durable transcripts.
    """
    import json
    from config.prompts.prompts_platform_input import PLATFORM_CONTENT_NOTE, PLATFORM_CONTENT_LIMITATION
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
            # Accepted speech remains usable when media resolution is unavailable.
            # Do not label it as an unreadable audio attachment.
            metadata["attachments"].append({
                **{k: v for k, v in item.items() if k != "url"},
                "body_status": transcript_status if has_speech else "not_read",
            })
    if content.get("reference"):
        metadata["reference"] = content["reference"]
    rendered = "\n".join(part for part in (text, PLATFORM_CONTENT_NOTE.format(
        metadata=json.dumps(metadata, ensure_ascii=False)), PLATFORM_CONTENT_LIMITATION) if part)
    return rendered


def validate_host_transcriptions(value):
    """Bound durable ASR hints to one native media batch, independently of metadata."""
    from config import nekopower_settings as settings

    if (not isinstance(value, list) or len(value) > settings.PLATFORM_MEDIA_MAX_MESSAGES
            or any(not isinstance(row, dict) for row in value)
            or sum(len(row) for row in value) > settings.PLATFORM_INPUT_MAX_ATTACHMENTS):
        raise ValueError("invalid_media_transcriptions")
    for row in value:
        for index, text in row.items():
            if (not isinstance(index, str) or not index.isascii() or not index.isdigit()
                    or len(index) > 3 or str(int(index)) != index
                    or not 0 <= int(index) < settings.PLATFORM_INPUT_MAX_ATTACHMENTS
                    or not isinstance(text, str) or not text.strip()
                    or len(text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS):
                raise ValueError("invalid_media_transcriptions")
