"""Canonical platform words, excluding quoted evidence and attachment metadata."""


def canonical_platform_words(contents):
    """Preserve body/supplied audio transcripts in message order without guessing."""
    parts = []
    for content in contents:
        text = content.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
        for attachment in content.get("attachments") or []:
            transcript = attachment.get("transcript")
            if (attachment.get("type") == "audio" and isinstance(transcript, str)
                    and transcript.strip()):
                parts.append(transcript.strip())
    return "\n".join(parts)
