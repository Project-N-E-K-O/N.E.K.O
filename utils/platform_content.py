"""Canonical platform words, excluding quoted evidence and attachment metadata."""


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
