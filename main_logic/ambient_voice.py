"""Fixed avatar reactions, rendered once with the session's own TTS worker."""
from __future__ import annotations

import asyncio
from functools import lru_cache
from itertools import zip_longest
import io
import json
from pathlib import Path
import random
import tempfile
import wave

from cachetools import TTLCache

from utils.language_utils import normalize_language_code


_MAX_BYTES = 1024 * 1024
_MAX_CLIPS = 108
_preparing = asyncio.Lock()
_retry = TTLCache(maxsize=32, ttl=300)
_last = TTLCache(maxsize=32, ttl=3600)


def locale(language):
    code = normalize_language_code(language, format="full")
    return code if code in {"zh-CN", "zh-TW", "en", "ja", "ko", "ru", "pt", "es"} else "en"


@lru_cache(maxsize=8)
def _localized(language):
    path = Path(__file__).resolve().parents[1] / "static" / "locales" / f"{language}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["ambientReactions"], data["ambientContext"]


def phrases(language):
    return _localized(language)[0]


def context_text(language, kind, line):
    return _localized(language)[1][kind].format(line=line)


def listening_hint(language, style, track):
    strings = _localized(language)[1]
    parts = []
    if style:
        kind, bpm = style
        parts.append(strings[kind].format(bpm=bpm))
    if track:
        parts.append(strings["track"].format(track=track))
    return " ".join(parts)


def _audio(chunks):
    # Same project worker formats as watch_together/media.py. Chromium plays
    # Ogg Opus directly. Wrap raw mono 48 kHz PCM16 without transcoding.
    data = b"".join(chunks)
    if not data or len(data) > _MAX_BYTES - 44:
        return None
    if data.startswith(b"OggS"):
        return data
    if len(data) % 2:
        return None
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(data)
    return buf.getvalue()


def _read(path):
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
    except OSError:
        # Cache entries can be missing or evicted between lookup and playback.
        return None
    if len(data) <= _MAX_BYTES and data.startswith((b"OggS", b"RIFF")):
        return data
    return None


def _save(folder, clips):
    folder.mkdir(parents=True, exist_ok=True)
    for key, data in clips.items():
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
                tmp = Path(out.name)
                out.write(data)
            tmp.replace(folder / f"{key}.clip")
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
    paths = sorted(folder.glob("*.clip"), key=lambda p: p.stat().st_mtime)
    for path in paths[:-_MAX_CLIPS]:
        path.unlink(missing_ok=True)


async def prepare(manager, folder, language):
    """One silent batch, only for missing lines. Back off partial failures."""
    from main_logic.core.game_speech_audio_cache import GAME_SPEECH_AUDIO_CACHE

    if _preparing.locked():
        return False
    async with _preparing:
        # Make one clip per scene available early even on slow providers.
        groups = (group for scene in phrases(language).values() for group in scene.values())
        rounds = zip_longest(*groups)
        lines = dict.fromkeys(line for batch in rounds for line in batch if line)
        identity = manager.game_speech_audio_cache_identity
        signature = identity("", render_language=language)[1]
        if signature in _retry:
            return False
        keys = {line: identity(line, render_language=language)[0] for line in lines}

        def missing():
            return [line for line, key in keys.items() if _read(folder / f"{key}.clip") is None]

        pending = await asyncio.to_thread(missing)
        if not pending:
            return True
        _retry[signature] = True
        result = await manager.preload_game_speech_audio(pending, render_language=language)
        if result and result.get("reason") in {"busy", "worker_cleanup_pending"}:
            # No work started. Let the next frontend retry through, while
            # retaining the longer backoff for actual synthesis failures.
            _retry.pop(signature, None)
            return False
        if identity("", render_language=language)[1] != signature:
            return False
        clips = {}
        for line in pending:
            key = keys[line]
            data = _audio(GAME_SPEECH_AUDIO_CACHE.get(key) or ())
            if data:
                clips[key] = data
        if clips:
            await asyncio.to_thread(_save, folder, clips)
        if len(clips) != len(pending):
            return False
        _retry.pop(signature, None)
        return True


async def pick(manager, folder, language, scene, group):
    """Cache-only playback, including completed items of an in-flight batch."""
    from main_logic.core.game_speech_audio_cache import GAME_SPEECH_AUDIO_CACHE

    lines = list(phrases(language).get(scene, {}).get(group, ()))
    random.shuffle(lines)
    lines.sort(key=lambda line: line == _last.get((language, scene, group)))
    identity = manager.game_speech_audio_cache_identity
    for line in lines:
        key, signature = identity(line, render_language=language)
        chunks = GAME_SPEECH_AUDIO_CACHE.get(key)
        data = _audio(chunks) if chunks else await asyncio.to_thread(_read, folder / f"{key}.clip")
        if data and identity("", render_language=language)[1] == signature:
            _last[language, scene, group] = line
            return data, line
    return None
