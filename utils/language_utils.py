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

"""
Language detection and translation utility module
Detects the language of text and translates it into a target language
Priority: Google Translate (googletrans) -> translatepy (only services reachable from mainland China, free) -> LLM translation

Also includes global language management:
- maintains the global language variable, priority: Steam settings > system settings
- decides Chinese region vs non-Chinese region
"""
import re
import locale
import threading
import asyncio
import os
import hashlib
import platform
import subprocess
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional, Tuple, List, Any, Callable, Dict, Iterator, NamedTuple
from config import CHARACTER_NICKNAME_FIELD_KEYS
from utils.llm_client import SystemMessage, HumanMessage, create_chat_llm_async
from utils.config_manager import get_config_manager
from utils.logger_config import get_module_logger
from utils.source_locale import source_region_from_locale
from utils.token_tracker import set_call_type
from utils.steam_state import get_steamworks

logger = get_module_logger(__name__)

# ============================================================================
# Global-language management, formerly global_language.py.
# ============================================================================

# Thread-safe global language state.
_global_language: Optional[str] = None
_global_language_full: Optional[str] = None  # Retain full codes such as zh-TW to distinguish simplified/traditional Chinese.
_global_language_lock = threading.RLock()
_global_language_initialized = False

# Global Chinese/non-Chinese region flag.
_global_region: Optional[str] = None  # 'china' or 'non-china'.
_global_region_initialized = False

# Without definitive system signals, return safe defaults for current calls without caching them
# as process truth. Monotonic exponential-backoff retries prevent every getter repeatedly invoking
# Windows APIs/macOS defaults/system calls.
_GLOBAL_PROBE_RETRY_INITIAL_SECONDS = 5.0
_GLOBAL_PROBE_RETRY_MAX_SECONDS = 300.0
_global_probe_next_retry_monotonic = 0.0
_global_probe_retry_delay_seconds = _GLOBAL_PROBE_RETRY_INITIAL_SECONDS

# A single initialization attempt needs both a language and a region verdict.
# Share the raw OS signals between those two detectors so a transient macOS
# ``defaults`` failure costs one probe generation, not one subprocess sequence
# per detector.  The snapshot is deliberately task/thread-local and discarded
# at the end of the attempt; failed signals must remain retryable later.
_system_locale_probe_snapshot: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "neko_system_locale_probe_snapshot",
    default=None,
)


class _LocaleProbeResult(NamedTuple):
    """Best-effort locale value plus whether it is safe to cache permanently."""

    value: Any
    conclusive: bool

# Background work may carry a conversation-specific locale while other
# conversations run concurrently. ContextVars keep that override task-local;
# process-wide language remains the fallback for ordinary callers.
_language_context_short: ContextVar[Optional[str]] = ContextVar(
    "neko_language_context_short",
    default=None,
)
_language_context_full: ContextVar[Optional[str]] = ContextVar(
    "neko_language_context_full",
    default=None,
)


def _get_language_env_override() -> Optional[str]:
    """Return a validated ``NEKO_LANGUAGE`` override, or ``None`` for auto detection."""
    language_override = os.environ.get('NEKO_LANGUAGE', '').strip()
    if not language_override:
        return None
    if is_supported_language_code(language_override):
        return language_override
    logger.warning(
        "NEKO_LANGUAGE=%r 无效，支持 zh/en/ja/ko/ru/es/pt 及对应完整语言代码；回退自动语言检测",
        language_override,
    )
    return None


def _matches_lang_code(lang_lower: str, code: str, aliases: Optional[set] = None) -> bool:
    """Check whether a language string matches the given language code; supports exact codes, locale suffixes (`xx-XX`/`xx_XX`) and explicit aliases.

    Usage: avoids loose matching like `startswith('es')` misclassifying `estonian` or `esperanto` as Spanish.
    Pass an aliases set (e.g. `{'spanish', 'latam'}`) to explicitly accept Steam/system aliases.
    """
    aliases = aliases or set()
    return (
        lang_lower == code
        or lang_lower.startswith(f'{code}-')
        or lang_lower.startswith(f'{code}_')
        or lang_lower in aliases
    )


_SUPPORTED_LANGUAGE_CODES: tuple = ('zh', 'en', 'ja', 'ko', 'ru', 'es', 'pt')
_SUPPORTED_STEAM_LITERALS: frozenset = frozenset({
    'schinese', 'tchinese', 'english', 'japanese',
    'koreana', 'korean', 'russian', 'spanish', 'latam',
    'portuguese', 'brazilian',
})
_LEGACY_SYSTEM_LANGUAGE_NAMES = {
    'english': 'en',
    'japanese': 'ja',
    'korean': 'ko',
    'russian': 'ru',
    'spanish': 'es',
    'portuguese': 'pt',
    'chinese': 'zh',
    'chinese (simplified)': 'zh',
    'simplified chinese': 'zh',
    'chinese-simplified': 'zh',
    'chinese-singapore': 'zh',
    'chinese (traditional)': 'zh-TW',
    'traditional chinese': 'zh-TW',
    'chinese-traditional': 'zh-TW',
    'chinese-hongkong': 'zh-TW',
}
_LEGACY_MAINLAND_TERRITORIES = frozenset({
    'china',
    'cn',
    'prc',
    'pr china',
    'pr-china',
    'chn',
})
_LEGACY_NON_MAINLAND_CHINESE_TERRITORIES = frozenset({
    'taiwan',
    'tw',
    'twn',
    'hong kong',
    'hong-kong',
    'hk',
    'hkg',
    'macao',
    'macau',
    'mo',
    'mac',
    'singapore',
    'sg',
    'sgp',
})
_LEGACY_SINGAPORE_TERRITORIES = frozenset({
    'singapore',
    'sg',
    'sgp',
})
_LEGACY_TRADITIONAL_CHINESE_TERRITORIES = (
    _LEGACY_NON_MAINLAND_CHINESE_TERRITORIES
    - _LEGACY_SINGAPORE_TERRITORIES
)
_LEGACY_MAINLAND_LANGUAGE_ALIASES = frozenset({
    'chinese-simplified',
})


def _legacy_named_locale_parts(base: str) -> Optional[tuple[str, str]]:
    """Parse an exact CRT ``<Language>_<Territory>`` locale name."""
    if base.count('_') != 1:
        return None
    language_name, territory = base.split('_', 1)
    language_name = language_name.strip().lower()
    territory = territory.strip().lower()
    if (
        not language_name
        or not territory
        or any(marker in territory for marker in ('\x00', '\r', '\n'))
    ):
        return None
    return language_name, territory


def is_supported_language_code(raw: Any) -> bool:
    """Decide whether the raw input falls within the supported set that ``normalize_language_code`` truly recognizes.

    Background: ``normalize_language_code`` silently falls back to ``'en'`` for
    unrecognized input, letting garbage (``'undefined'`` / ``'estonian'`` / blanks) be
    silently treated as English and written into downstream state (the global cache or
    ``mgr.user_language``). Every entry point that "accepts a request-body language and
    writes state back" (e.g. ``refresh_global_language`` / ``_absorb_request_language``)
    must use this helper to fence the input out first, then call normalization.

    Supported set = the codes / Steam literals that ``normalize_language_code`` actually
    recognizes; uses ``_matches_lang_code`` instead of ``startswith`` so meaningless
    prefixes like ``estonian`` / ``ptsd`` / ``essential`` don't pass validation.
    """
    if not raw:
        return False
    try:
        s = str(raw).strip().lower()
    except Exception:
        return False
    if not s:
        return False
    if s in _SUPPORTED_STEAM_LITERALS:
        return True
    return any(_matches_lang_code(s, code) for code in _SUPPORTED_LANGUAGE_CODES)


def _locale_is_mainland_china(raw: Any) -> bool:
    """Match a system locale against the shared mainland source-region contract."""
    if not raw:
        return False
    normalized = str(raw).strip().split('@', 1)[0].split('.', 1)[0]
    return source_region_from_locale(normalized) == 'china'


@contextmanager
def _system_locale_probe_generation() -> Iterator[None]:
    """Share raw OS locale signals within one logical detection attempt."""
    if _system_locale_probe_snapshot.get() is not None:
        yield
        return

    token = _system_locale_probe_snapshot.set({})
    try:
        yield
    finally:
        _system_locale_probe_snapshot.reset(token)


def _read_system_locale_signal_once(
    name: str,
    loader: Callable[[], Any],
) -> Any:
    """Read one raw signal, reusing it only inside the current generation."""
    snapshot = _system_locale_probe_snapshot.get()
    if snapshot is None:
        return loader()
    if name not in snapshot:
        snapshot[name] = loader()
    return snapshot[name]


def _locale_region_signal(raw: Any) -> Optional[bool]:
    """Return a conclusive region verdict for a real locale, or ``None``.

    ``C`` / ``POSIX`` locales are process defaults rather than user settings, so
    they must not permanently classify the user as non-China.
    """
    if not raw:
        return None
    normalized = str(raw).strip().split('@', 1)[0].split('.', 1)[0]
    if not normalized or normalized.lower() in {'c', 'posix'}:
        return None
    if _locale_is_mainland_china(normalized):
        return True
    normalized_lower = normalized.lower()
    if normalized_lower in _LEGACY_MAINLAND_LANGUAGE_ALIASES:
        return True
    legacy_parts = _legacy_named_locale_parts(normalized)
    if legacy_parts is not None:
        language_name, territory = legacy_parts
        parsed_language = _LEGACY_SYSTEM_LANGUAGE_NAMES.get(language_name)
        if parsed_language in {'zh', 'zh-TW'}:
            if territory in _LEGACY_MAINLAND_TERRITORIES:
                return True
            if territory in _LEGACY_NON_MAINLAND_CHINESE_TERRITORIES:
                return False
            return None
        if parsed_language is not None:
            return False
    if normalized_lower == 'chinese':
        return None
    if _parse_system_language(normalized) is not None:
        return False
    if normalized_lower in {'global', 'international', 'non-china', 'non_china'}:
        return False
    if re.fullmatch(
        r'[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*',
        normalized,
    ):
        return False
    return None


def _system_locale_candidate_is_valid(raw: Any) -> bool:
    """Return whether an OS locale is usable for at least one detection dimension."""
    return (
        _parse_system_language(raw) is not None
        or _locale_region_signal(raw) is not None
    )


def _probe_china_region() -> _LocaleProbeResult:
    """
    Probe whether the current system is in the Chinese region.

    ``NEKO_IS_CHINA_REGION`` can explicitly override auto detection:
    truthy values (1/true/yes/on) force the Chinese region, while falsy
    values (0/false/no/off) force the non-Chinese region. An unset, empty,
    or invalid value falls back to locale-based detection.
    
    Returns:
        A best-effort verdict and whether it is safe to cache permanently.
        A lower-priority process locale remains provisional when the current
        platform's authoritative Windows/macOS probe failed.
    """
    region_override = os.environ.get('NEKO_IS_CHINA_REGION', '').strip().lower()
    if region_override in {'1', 'true', 'yes', 'on'}:
        return _LocaleProbeResult(True, True)
    if region_override in {'0', 'false', 'no', 'off'}:
        return _LocaleProbeResult(False, True)
    if region_override:
        logger.warning(
            "NEKO_IS_CHINA_REGION=%r 无效，支持 1/true/yes/on 或 0/false/no/off；回退系统区域检测",
            region_override,
        )

    try:
        platform_name = str(_read_system_locale_signal_once(
            'platform_system',
            platform.system,
        ) or '')
        authoritative_probe_unresolved = False

        windows_locale = _read_system_locale_signal_once(
            'windows_locale',
            _get_windows_locale,
        )
        verdict = _locale_region_signal(windows_locale)
        if verdict is not None:
            return _LocaleProbeResult(verdict, True)
        if platform_name == 'Windows':
            authoritative_probe_unresolved = True

        macos_locale = _read_system_locale_signal_once(
            'macos_locale',
            _get_macos_locale,
        )
        verdict = _locale_region_signal(macos_locale)
        if verdict is not None:
            return _LocaleProbeResult(
                verdict,
                not authoritative_probe_unresolved,
            )
        if platform_name == 'Darwin':
            authoritative_probe_unresolved = True

        system_locale = _read_system_locale_signal_once(
            'python_locale',
            lambda: locale.getlocale()[0],
        )
        if system_locale:
            verdict = _locale_region_signal(system_locale.lower())
            if verdict is not None:
                return _LocaleProbeResult(
                    verdict,
                    not authoritative_probe_unresolved,
                )
        
        lang_env = _read_system_locale_signal_once(
            'lang_env',
            lambda: os.environ.get('LANG', ''),
        )
        verdict = _locale_region_signal(lang_env)
        if verdict is not None:
            return _LocaleProbeResult(
                verdict,
                not authoritative_probe_unresolved,
            )
        
        return _LocaleProbeResult(None, False)
    except Exception as e:
        logger.warning(f"判断系统区域失败: {e}，本次使用非中文区并稍后重试")
        return _LocaleProbeResult(None, False)


def _detect_china_region() -> Optional[bool]:
    """Return only a region verdict that is safe to cache permanently."""
    result = _probe_china_region()
    return result.value if result.conclusive else None


def _is_china_region() -> bool:
    """Return the current region verdict, defaulting provisionally to non-China."""
    return _probe_china_region().value is True


_MACOS_LOCALE_UNSET = object()
_macos_locale_cache: Any = _MACOS_LOCALE_UNSET
_macos_locale_lock = threading.Lock()


def _get_macos_locale() -> Optional[str]:
    """Read the user's real macOS locale even when the process inherits ``C.UTF-8``.

    Electron/launcher child processes commonly receive a neutral POSIX locale,
    so ``locale.getlocale()`` and ``LANG`` do not reflect System Settings.  The
    ``defaults`` database is the authoritative per-user fallback on macOS.

    Only *conclusive* answers are cached — a resolved locale, or "not macOS".
    Each miss costs a ``subprocess.run`` with a 1s timeout. A failed probe is
    deliberately NOT cached across retry generations: a single timeout must
    not pin the whole process to the wrong locale. The global initializer does
    share that failed result between its language and region detectors for the
    duration of one generation, avoiding duplicate subprocess sequences.
    """
    global _macos_locale_cache

    cached = _macos_locale_cache
    if cached is not _MACOS_LOCALE_UNSET:
        return cached

    with _macos_locale_lock:
        # Double-check after locking; another thread may already have populated it.
        cached = _macos_locale_cache
        if cached is not _MACOS_LOCALE_UNSET:
            return cached

        if platform.system() != 'Darwin':
            # Non-macOS is definitive; cache it to avoid repeated platform checks.
            _macos_locale_cache = None
            return None

        resolved = _read_macos_locale_uncached()
        if resolved:
            _macos_locale_cache = resolved
        # Probe failures, defaults timeouts/nonzero exits/empty output, must not cache transient results;
        # retry next call rather than pinning a whole process to wrong locales after one timeout,
        # especially when this helper exists to cover unreliable alternative signals.
        return resolved


def _reset_macos_locale_cache() -> None:
    """Drop the cached macOS locale (tests only)."""
    global _macos_locale_cache
    with _macos_locale_lock:
        _macos_locale_cache = _MACOS_LOCALE_UNSET


def _read_macos_locale_uncached() -> Optional[str]:
    """Query the macOS ``defaults`` database; see ``_get_macos_locale``."""
    if platform.system() != 'Darwin':
        return None

    for key in ('AppleLocale', 'AppleLanguages'):
        try:
            result = subprocess.run(
                ['/usr/bin/defaults', 'read', '-g', key],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode != 0:
            continue
        raw = result.stdout.strip()
        if not raw:
            continue
        if key == 'AppleLocale':
            candidate = raw.strip('"').split('@', 1)[0]
        else:
            match = re.search(r'"([^"\n]+)"', raw)
            candidate = match.group(1) if match else None
        if candidate and _system_locale_candidate_is_valid(candidate):
            return candidate
    return None


def _get_windows_locale() -> Optional[str]:
    """
    Get the user locale (e.g. 'en-US', 'zh-CN') via the Windows API GetUserDefaultLocaleName.
    Only effective on Windows; returns None on other platforms.

    locale.getlocale() only reflects the locale already set within the Python process;
    Windows doesn't inject it automatically at startup, so on Windows it almost always
    returns (None, None). This function reads the Windows user locale state directly.
    """
    import platform
    if platform.system() != 'Windows':
        return None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(85)
        ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, 85)
        return buf.value or None
    except Exception:
        return None


def _parse_system_language(raw: Any) -> Optional[str]:
    """Map one OS locale signal to a supported language."""
    if not raw:
        return None
    base = str(raw).strip().split('@', 1)[0].split('.', 1)[0]
    base_lower = base.lower()
    if base_lower in {'c', 'posix'}:
        return None
    # ``locale.getlocale()`` can expose Windows/Python's legacy
    # ``<Language>_<Territory>`` names instead of BCP 47 codes. Match the
    # language head and single underscore structure exactly so strings such
    # as ``english-garbage`` and ``notjapanese_Japan`` stay provisional.
    named_language = _LEGACY_SYSTEM_LANGUAGE_NAMES.get(base_lower)
    if named_language is not None:
        return named_language
    legacy_parts = _legacy_named_locale_parts(base)
    if legacy_parts is not None:
        language_name, territory = legacy_parts
        legacy_language = _LEGACY_SYSTEM_LANGUAGE_NAMES.get(language_name)
        if legacy_language is not None:
            if (
                language_name == 'chinese'
                and territory in _LEGACY_TRADITIONAL_CHINESE_TERRITORIES
            ):
                return 'zh-TW'
            return legacy_language
    s = base_lower.replace('_', '-')
    if _matches_lang_code(s, 'zh'):
        if any(marker in s for marker in ('-tw', '-hk', 'hant', 'traditional')):
            return 'zh-TW'
        return 'zh'
    if _matches_lang_code(s, 'ja') or s == 'japanese':
        return 'ja'
    if (
        _matches_lang_code(s, 'ko')
        or s == 'korean'
        or s == 'koreana'
    ):
        return 'ko'
    if _matches_lang_code(s, 'ru') or s == 'russian':
        return 'ru'
    if _matches_lang_code(s, 'es', {'spanish', 'latam'}):
        return 'es'
    if _matches_lang_code(s, 'pt', {'portuguese', 'brazilian'}):
        return 'pt'
    if _matches_lang_code(s, 'en') or s == 'english':
        return 'en'
    return None


def _system_language_signal(raw: Any) -> Optional[str]:
    """Map a conclusive OS locale to a supported language or English.

    A valid but unsupported locale (for example ``fr_FR``) is still a real
    user-setting signal. The application's supported-language fallback for
    that signal is English; only missing, neutral, or malformed values remain
    provisional.
    """
    parsed = _parse_system_language(raw)
    if parsed:
        return parsed
    if not raw:
        return None
    base = str(raw).strip().split('@', 1)[0].split('.', 1)[0]
    if base.lower() in {'c', 'posix'}:
        return None
    if re.fullmatch(r'[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*', base):
        return 'en'
    return None


def _probe_system_language() -> _LocaleProbeResult:
    """
    Probe the language from system settings without inventing a fallback.

    Returns:
        A best-effort language and whether it is safe to cache permanently.
        A lower-priority process locale remains provisional when the current
        platform's authoritative Windows/macOS probe failed.
    """
    try:
        platform_name = str(_read_system_locale_signal_once(
            'platform_system',
            platform.system,
        ) or '')
        authoritative_probe_unresolved = False

        # Prefer Windows API; locale.getlocale() almost always returns (None,None) there.
        windows_locale = _read_system_locale_signal_once(
            'windows_locale',
            _get_windows_locale,
        )
        windows_language = _system_language_signal(windows_locale)
        if windows_language:
            return _LocaleProbeResult(windows_language, True)
        if platform_name == 'Windows':
            authoritative_probe_unresolved = True

        # macOS GUI apps often inherit LANG=C.UTF-8 even when System Settings
        # is Chinese/Japanese/etc. Read Apple's locale database before the
        # process locale so standalone memory_server chooses the real language.
        macos_locale = _read_system_locale_signal_once(
            'macos_locale',
            _get_macos_locale,
        )
        macos_language = _system_language_signal(macos_locale)
        if macos_language:
            return _LocaleProbeResult(
                macos_language,
                not authoritative_probe_unresolved,
            )
        if platform_name == 'Darwin':
            authoritative_probe_unresolved = True

        # Then Python locale, effective on Unix/some Windows cases.
        system_locale = _read_system_locale_signal_once(
            'python_locale',
            lambda: locale.getlocale()[0],
        )
        if system_locale:
            lang = _system_language_signal(system_locale)
            if lang:
                return _LocaleProbeResult(
                    lang,
                    not authoritative_probe_unresolved,
                )

        # Finally LANG environment variables, common on Unix.
        lang_env = _read_system_locale_signal_once(
            'lang_env',
            lambda: os.environ.get('LANG', ''),
        )
        if lang_env:
            lang = _system_language_signal(lang_env)
            if lang:
                return _LocaleProbeResult(
                    lang,
                    not authoritative_probe_unresolved,
                )

        return _LocaleProbeResult(None, False)
    except Exception as e:
        logger.warning(f"获取系统语言失败: {e}，本次使用默认英文并稍后重试")
        return _LocaleProbeResult(None, False)


def _detect_system_language() -> Optional[str]:
    """Return only a system language that is safe to cache permanently."""
    result = _probe_system_language()
    return result.value if result.conclusive else None


def _get_system_language() -> str:
    """Compatibility wrapper returning the outward-facing English default."""
    return _probe_system_language().value or 'en'


def _get_steam_language() -> Optional[str]:
    """
    Get the language from Steam settings
    
    Returns:
        Language code ('zh', 'en', 'ja', 'ko', 'ru'), or None if unavailable
    """
    try:
        steamworks = get_steamworks()
        if steamworks is None:
            return None

        # Map Steam language codes to ours.
        STEAM_TO_LANG_MAP = {
            'schinese': 'zh',
            'tchinese': 'zh-TW',
            'english': 'en',
            'japanese': 'ja',
            'ja': 'ja',
            'koreana': 'ko',
            'korean': 'ko',
            'ko': 'ko',
            'russian': 'ru',
            'ru': 'ru',
            'spanish': 'es',
            'latam': 'es',
            'es': 'es',
            'portuguese': 'pt',
            'brazilian': 'pt',
            'pt': 'pt',
        }
        
        # Get Steam's current game language.
        steam_language = steamworks.Apps.GetCurrentGameLanguage()
        if isinstance(steam_language, bytes):
            steam_language = steam_language.decode('utf-8')
        
        user_lang = STEAM_TO_LANG_MAP.get(steam_language)
        if user_lang:
            logger.debug(f"从Steam获取用户语言: {steam_language} -> {user_lang}")
            return user_lang
        
        return None
    except Exception as e:
        logger.debug(f"从Steam获取语言失败: {e}")
        return None


def _reset_global_probe_backoff_locked() -> None:
    """Reset provisional-probe retry state while holding the global lock."""
    global _global_probe_next_retry_monotonic, _global_probe_retry_delay_seconds
    _global_probe_next_retry_monotonic = 0.0
    _global_probe_retry_delay_seconds = _GLOBAL_PROBE_RETRY_INITIAL_SECONDS


def _schedule_global_probe_retry_locked(now: float) -> None:
    """Schedule the next provisional-probe attempt with bounded backoff."""
    global _global_probe_next_retry_monotonic, _global_probe_retry_delay_seconds
    delay = max(
        _GLOBAL_PROBE_RETRY_INITIAL_SECONDS,
        float(_global_probe_retry_delay_seconds),
    )
    _global_probe_next_retry_monotonic = now + delay
    _global_probe_retry_delay_seconds = min(
        _GLOBAL_PROBE_RETRY_MAX_SECONDS,
        delay * 2.0,
    )


def initialize_global_language() -> str:
    """
    Initialize the global language variable (priority: Steam settings > system settings)
    
    Returns:
        The initialized language code ('zh', 'en', 'ja', 'ko')
    """
    global _global_language, _global_language_full, _global_language_initialized
    global _global_region, _global_region_initialized
    
    with _global_language_lock:
        if _global_language_initialized and _global_region_initialized:
            return _global_language or 'en'

        now = time.monotonic()
        if now < _global_probe_next_retry_monotonic:
            return _global_language or 'en'

        with _system_locale_probe_generation():
            # Track language/region confidence separately: Steam can resolve language while OS region
            # probing transiently fails, or vice versa. Retry only unresolved components.
            if not _global_region_initialized:
                region_probe = _probe_china_region()
                if region_probe.value is None:
                    _global_region = _global_region or 'non-china'
                    logger.debug("系统区域暂未探测到确定信号，本次使用 non-china")
                else:
                    _global_region = (
                        'china' if region_probe.value else 'non-china'
                    )
                    _global_region_initialized = region_probe.conclusive
                    if region_probe.conclusive:
                        logger.info(f"系统区域判断: {_global_region}")
                    else:
                        logger.debug(
                            "高优先级系统区域探测暂不可用，本次临时使用: %s",
                            _global_region,
                        )

            if not _global_language_initialized:
                # Explicit environment overrides outrank Steam/system language, mainly for startup/integration testing.
                language_override = _get_language_env_override()
                if language_override:
                    _global_language = normalize_language_code(language_override, format='short')
                    _global_language_full = normalize_language_code(language_override, format='full')
                    _global_language_initialized = True
                    logger.info(
                        "全局语言已由 NEKO_LANGUAGE 强制设置为: %s (full: %s)",
                        _global_language,
                        _global_language_full,
                    )
                else:
                    # Priority 1: Steam.
                    steam_lang = _get_steam_language()
                    if steam_lang:
                        _global_language = normalize_language_code(steam_lang, format='short')
                        _global_language_full = normalize_language_code(steam_lang, format='full')
                        _global_language_initialized = True
                        logger.info(
                            "全局语言已初始化（来自Steam）: %s (full: %s)",
                            _global_language,
                            _global_language_full,
                        )
                    else:
                        # Priority 2: system settings; None means no definitive signal.
                        # Return en externally without permanently caching the fallback.
                        language_probe = _probe_system_language()
                        if language_probe.value:
                            _global_language = normalize_language_code(
                                language_probe.value,
                                format='short',
                            )
                            _global_language_full = normalize_language_code(
                                language_probe.value,
                                format='full',
                            )
                            _global_language_initialized = (
                                language_probe.conclusive
                            )
                            if language_probe.conclusive:
                                logger.info(
                                    "全局语言已初始化（来自系统设置）: %s",
                                    _global_language,
                                )
                            else:
                                logger.debug(
                                    "高优先级系统语言探测暂不可用，本次临时使用: %s",
                                    _global_language,
                                )
                        else:
                            _global_language = _global_language or 'en'
                            _global_language_full = _global_language_full or 'en'
                            logger.debug("全局语言暂未探测到确定信号，本次使用 en")

        if _global_language_initialized and _global_region_initialized:
            _reset_global_probe_backoff_locked()
        else:
            # Slow system probes (notably macOS defaults timeouts) must not eat
            # into the cooldown itself.
            _schedule_global_probe_retry_locked(time.monotonic())
        return _global_language


def get_global_language() -> str:
    """
    Get the global language variable
    
    Returns:
        Language code ('zh', 'en', 'ja', 'ko', 'ru', 'es', 'pt'), defaults to 'en'
    """
    contextual = _language_context_short.get()
    if contextual:
        return contextual

    global _global_language
    
    with _global_language_lock:
        if not _global_language_initialized:
            return initialize_global_language()
        
        return _global_language or 'en'


def get_global_language_full() -> str:
    """
    Get the global language variable (full format, keeping distinctions like zh-TW)
    
    Difference from get_global_language(): the latter returns the short form ('zh'),
    this function keeps the full code ('zh-TW') for scenarios distinguishing Simplified/Traditional.
    
    Returns:
        Language code ('zh', 'zh-TW', 'en', 'ja', 'ko', 'ru'), defaults to 'en'
    """
    contextual = _language_context_full.get()
    if contextual:
        return contextual

    with _global_language_lock:
        if not _global_language_initialized:
            initialize_global_language()
        
        return _global_language_full or _global_language or 'en'


@contextmanager
def language_context(language: Any) -> Iterator[None]:
    """Temporarily override language getters within the current async task."""
    selected = _get_language_env_override() or language
    if not is_supported_language_code(selected):
        yield
        return

    short_token = _language_context_short.set(
        normalize_language_code(str(selected), format='short')
    )
    full_token = _language_context_full.set(
        normalize_language_code(str(selected), format='full')
    )
    try:
        yield
    finally:
        _language_context_full.reset(full_token)
        _language_context_short.reset(short_token)


def set_global_language(language: str) -> None:
    """
    Set the global language variable (manual setting, overrides auto detection)
    
    Args:
        language: language code ('zh', 'en', 'ja', 'ko')
    """
    global _global_language, _global_language_full, _global_language_initialized
    
    # Normalize language codes.
    lang_lower = language.lower()
    if lang_lower.startswith('zh'):
        normalized_lang = 'zh'
    elif lang_lower.startswith('ja'):
        normalized_lang = 'ja'
    elif lang_lower.startswith('ko'):
        normalized_lang = 'ko'
    elif lang_lower.startswith('ru'):
        normalized_lang = 'ru'
    elif _matches_lang_code(lang_lower, 'es', {'spanish', 'latam'}):
        normalized_lang = 'es'
    elif _matches_lang_code(lang_lower, 'pt', {'portuguese', 'brazilian'}):
        normalized_lang = 'pt'
    elif lang_lower.startswith('en'):
        normalized_lang = 'en'
    else:
        logger.warning(f"不支持的语言代码: {language}，保持当前语言")
        return
    
    full_lang = normalize_language_code(language, format='full')
    
    with _global_language_lock:
        _global_language = normalized_lang
        _global_language_full = full_lang
        _global_language_initialized = True
        # After explicit language truth arrives, provisional regions may retry immediately
        # rather than inherit backoff from old failures.
        if not _global_region_initialized:
            _reset_global_probe_backoff_locked()
        logger.info(f"全局语言已手动设置为: {_global_language} (full: {_global_language_full})")


def refresh_global_language(language: str) -> bool:
    """Recalibrate the global language cache (for late-arriving truth, e.g. obtained only after a Steam SDK startup race failed).

    Differences from ``set_global_language``:
    - silent no-op: if the normalized value equals the current cache, return ``False``
      directly without an INFO log (the frontend i18n bootstrap calls
      ``/api/config/steam_language``, triggering a refresh on every cold start; it
      shouldn't spam each time).
    - only overwrites and logs when the value differs / the cache is uninitialized.

    Motivation: a late Steam verdict should replace either a conclusive OS language or
    a provisional English fallback immediately. Automatic probes use bounded backoff,
    while the frontend's ``/api/config/steam_language`` endpoint can provide the truth
    as soon as Steam becomes ready.

    Returns:
        ``True`` when a real change happened; ``False`` when already current or the
        argument is invalid.
    """
    global _global_language, _global_language_full, _global_language_initialized
    global _global_region, _global_region_initialized

    # NEKO_LANGUAGE forcibly overrides process language; later frontend cold-start Steam
    # results must never replace explicit environment configuration.
    language_override = _get_language_env_override()
    if language_override:
        language = language_override

    if not language:
        return False

    # is_supported_language_code rejects garbage/'undefined'/'estonian'
    # and other unknown values before normalize silently falls back to en,
    # overwriting caches contrary to the invalid-means-no-op contract.
    if not is_supported_language_code(language):
        return False
    raw = language.strip().lower()

    short = normalize_language_code(raw, format='short')
    full = normalize_language_code(raw, format='full')
    if not short:
        return False

    with _global_language_lock:
        # Also require _global_region_initialized; preexisting set_global_language may leave
        # definitive language with provisional region, and early return would
        # skip region self-healing.
        if (_global_language_initialized
                and _global_language == short
                and _global_language_full == full
                and _global_region_initialized):
            return False
        language_changed = (
            not _global_language_initialized
            or _global_language != short
            or _global_language_full != full
        )
        region_was_initialized = _global_region_initialized
        prev_short = _global_language
        prev_full = _global_language_full
        _global_language = short
        _global_language_full = full
        # Language and region keep separate confidence flags. A refresh can settle the
        # language while the region remains provisional, so opportunistically probe a
        # due region without postponing an existing retry deadline.
        probe_now = time.monotonic()
        if (
            not _global_region_initialized
            and probe_now >= _global_probe_next_retry_monotonic
        ):
            try:
                region_probe = _probe_china_region()
                if region_probe.value is None:
                    _global_region = _global_region or 'non-china'
                else:
                    _global_region = (
                        'china' if region_probe.value else 'non-china'
                    )
                    _global_region_initialized = region_probe.conclusive
                if region_probe.conclusive:
                    logger.info(
                        "系统区域判断（refresh 路径补齐）: %s",
                        _global_region,
                    )
                else:
                    logger.debug(
                        "refresh 路径区域探测仍为临时值: %s",
                        _global_region,
                    )
            except Exception:
                _global_region = 'non-china'
                logger.debug("refresh_global_language 补齐 region 失败，回落 non-china", exc_info=True)
        _global_language_initialized = True
        if _global_region_initialized:
            _reset_global_probe_backoff_locked()
        elif _global_probe_next_retry_monotonic <= probe_now:
            _schedule_global_probe_retry_locked(time.monotonic())
        if language_changed:
            logger.info(
                f"全局语言已刷新（晚到真值覆盖）: {prev_short} -> {short} "
                f"(full: {prev_full} -> {full})"
            )
        state_changed = language_changed or (
            not region_was_initialized and _global_region_initialized
        )
    return state_changed


def get_global_region() -> str:
    """
    Get the global region identifier
    
    Returns:
        'china' or 'non-china'
    """
    global _global_region
    
    with _global_language_lock:
        if not _global_region_initialized:
            # If region is uninitialized, initialize language and region together first.
            initialize_global_language()
        
        return _global_region or 'non-china'


def is_china_region() -> bool:
    """
    Decide whether we are currently in the Chinese region
    
    Returns:
        True for the Chinese region, False otherwise
    """
    return get_global_region() == 'china'


def reset_global_language() -> None:
    """
    Reset the global language variable (re-initialize)
    """
    global _global_language, _global_language_full, _global_language_initialized
    global _global_region, _global_region_initialized
    
    with _global_language_lock:
        _global_language = None
        _global_language_full = None
        _global_region = None
        _global_language_initialized = False
        _global_region_initialized = False
        _reset_global_probe_backoff_locked()
        logger.info("全局语言变量已重置")


def normalize_language_code(lang: str, format: str = 'short') -> str:
    """
    Normalize a language code (uniformly handles 'zh', 'zh-CN', Steam language codes, etc.)
    
    This function is a public API for reuse by other modules.
    
    Supported input formats:
    - standard language codes: 'zh', 'zh-CN', 'zh-TW', 'en', 'en-US', 'ja', 'ja-JP', 'ko', 'ko-KR', etc.
    - Steam language codes: 'schinese', 'tchinese', 'english', 'japanese', etc.
    
    Args:
        lang: input language code
        format: output format
            - 'short': returns the short form ('zh', 'en', 'ja', 'ko')
            - 'full': returns the full form ('zh-CN', 'zh-TW', 'en', 'ja', 'ko')
        
    Returns:
        The normalized language code, or the default ('en') when unrecognizable
    """
    if not lang:
        return 'en'
    
    lang_lower = lang.lower().strip()
    
    # Steam language-code mappings.
    # Reference: https://partner.steamgames.com/doc/store/localization/languages
    STEAM_LANG_MAP = {
        'schinese': 'zh',      # Simplified Chinese.
        'tchinese': 'zh-TW',   # Traditional Chinese.
        'english': 'en',       # English.
        'japanese': 'ja',      # Japanese.
        'koreana': 'ko',       # Korean.
        'korean': 'ko',        # Compatibility.
        'russian': 'ru',       # Russian.
        'spanish': 'es',       # European Spanish.
        'latam': 'es',         # Latin-American Spanish normalizes to es.
        'portuguese': 'pt',    # European Portuguese.
        'brazilian': 'pt',     # Brazilian Portuguese normalizes to pt.
    }
    
    # Check Steam language codes first.
    if lang_lower in STEAM_LANG_MAP:
        normalized = STEAM_LANG_MAP[lang_lower]
        # Apply short-format normalization to Steam mapping results too.
        if format == 'short':
            if normalized.startswith('zh'):
                return 'zh'
            elif normalized.startswith('ja'):
                return 'ja'
            elif normalized.startswith('en'):
                return 'en'
            elif normalized.startswith('ko'):
                return 'ko'
            elif normalized.startswith('ru'):
                return 'ru'
            elif normalized.startswith('es'):
                return 'es'
            elif normalized.startswith('pt'):
                return 'pt'
        elif format == 'full' and normalized == 'zh':
            return 'zh-CN'
        return normalized
    
    # Standard language-code processing.
    if lang_lower.startswith('zh'):
        # Distinguish simplified/traditional Chinese.
        if 'tw' in lang_lower or 'hant' in lang_lower or 'hk' in lang_lower:
            if format == 'full':
                return 'zh-TW'
            else:
                return 'zh'
        else:
            if format == 'short':
                return 'zh'
            else:
                return 'zh-CN'
    elif lang_lower.startswith('ja'):
        return 'ja'
    elif lang_lower.startswith('ko'):
        return 'ko'
    elif lang_lower.startswith('ru'):
        return 'ru'
    elif _matches_lang_code(lang_lower, 'es', {'spanish', 'latam'}):
        return 'es'
    elif _matches_lang_code(lang_lower, 'pt', {'portuguese', 'brazilian'}):
        return 'pt'
    elif lang_lower.startswith('en'):
        return 'en'
    else:
        # Return default for unrecognized language codes.
        logger.debug(f"无法识别的语言代码: {lang}，返回默认值")
        return 'en'


# ============================================================================
# Language detection/translation, formerly language_utils.py.
# ============================================================================

# Lazy translation backends: translatepy takes about 0.2 s including translator language tables, and googletrans
# is needed only for actual translation, not greetings. Import on first use, off the
# startup chain. utils.module_warmup prewarms googletrans outside the China region;
# translatepy (China region, ~28 MiB) is imported on the first translation instead.
Translator = None  # googletrans.Translator
TranslatepyTranslator = None
CHINA_ACCESSIBLE_SERVICES = None
GOOGLETRANS_AVAILABLE: bool | None = None  # None = import not yet attempted
TRANSLATEPY_AVAILABLE: bool | None = None


def _ensure_googletrans() -> bool:
    """Import googletrans on first call and cache the result. Returns availability."""
    global Translator, GOOGLETRANS_AVAILABLE
    # Explicitly forced unavailability takes precedence → downgrade.
    if GOOGLETRANS_AVAILABLE is False:
        return False
    # Trust injected/imported Translator without reimporting.
    if Translator is not None:
        GOOGLETRANS_AVAILABLE = True
        return True
    try:
        from googletrans import Translator as _GTrans
        # Fill missing components only, retaining test-injected Translator mocks.
        if Translator is None:
            Translator = _GTrans
        GOOGLETRANS_AVAILABLE = True
        logger.debug("googletrans 导入成功")
    except ImportError as e:
        GOOGLETRANS_AVAILABLE = False
        logger.warning(f"googletrans 导入失败（未安装）: {e}，将跳过 Google 翻译")
    except Exception as e:
        GOOGLETRANS_AVAILABLE = False
        logger.warning(f"googletrans 导入失败（其他错误）: {e}，将跳过 Google 翻译")
    return GOOGLETRANS_AVAILABLE


# translate_text runs the first import in a worker thread, so two first translations can
# race. Check, import and record under one lock so the import runs once and the cached
# globals are never half written. (A failed import still pins TRANSLATEPY_AVAILABLE to
# False for the process, as before; translation then falls back to the LLM.)
_translatepy_init_lock = threading.Lock()


def _ensure_translatepy() -> bool:
    """Import translatepy and the translators reachable from mainland China on first call; cache the result."""
    # Already loaded: answer without the lock, so a caller on the event loop never
    # waits on another thread's first import once translatepy is in.
    if (
        TRANSLATEPY_AVAILABLE is True
        and TranslatepyTranslator is not None
        and CHINA_ACCESSIBLE_SERVICES is not None
    ):
        return True
    with _translatepy_init_lock:
        return _ensure_translatepy_unlocked()


def _ensure_translatepy_unlocked() -> bool:
    global TranslatepyTranslator, CHINA_ACCESSIBLE_SERVICES, TRANSLATEPY_AVAILABLE
    # Explicitly forced unavailability takes precedence → downgrade.
    if TRANSLATEPY_AVAILABLE is False:
        return False
    # Trust already injected/imported translators/service lists without reimporting.
    if TranslatepyTranslator is not None and CHINA_ACCESSIBLE_SERVICES is not None:
        TRANSLATEPY_AVAILABLE = True
        return True
    try:
        from translatepy import Translator as _TPyTrans
        # Import translation services directly accessible in mainland China.
        from translatepy.translators.microsoft import MicrosoftTranslate
        from translatepy.translators.bing import BingTranslate
        from translatepy.translators.reverso import ReversoTranslate
        from translatepy.translators.libre import LibreTranslate
        from translatepy.translators.mymemory import MyMemoryTranslate
        from translatepy.translators.translatecom import TranslateComTranslate
        # Fill missing components only, retaining TranslatepyTranslator/service-list mocks.
        if TranslatepyTranslator is None:
            TranslatepyTranslator = _TPyTrans
        if CHINA_ACCESSIBLE_SERVICES is None:
            # Mainland-accessible services exclude proxy-dependent Google/Yandex/DeepL.
            CHINA_ACCESSIBLE_SERVICES = [
                MicrosoftTranslate,
                BingTranslate,
                ReversoTranslate,
                LibreTranslate,
                MyMemoryTranslate,
                TranslateComTranslate,
            ]
        TRANSLATEPY_AVAILABLE = True
        logger.debug("translatepy 导入成功，已配置中国大陆可访问的翻译服务")
    except ImportError as e:
        TRANSLATEPY_AVAILABLE = False
        logger.warning(f"translatepy 导入失败（未安装）: {e}，将跳过 translatepy 翻译")
    except Exception as e:
        TRANSLATEPY_AVAILABLE = False
        logger.warning(f"translatepy 导入失败（其他错误）: {e}，将跳过 translatepy 翻译")
    return TRANSLATEPY_AVAILABLE

# Process-wide Google failure marker: after one failure, skip Google for all
# later requests instead of repeatedly awaiting timeout. Frontend skip_google
# is session-only and lost on refresh; this backend marker persists across process requests.
_google_translate_failed_flag = False
_google_translate_failed_lock = threading.Lock()


def _is_google_marked_failed() -> bool:
    with _google_translate_failed_lock:
        return _google_translate_failed_flag


def _mark_google_failed() -> None:
    global _google_translate_failed_flag
    with _google_translate_failed_lock:
        if not _google_translate_failed_flag:
            _google_translate_failed_flag = True
            logger.info("⛔ [翻译服务] Google 翻译已被标记为不可用，本进程后续请求将直接跳过")


def reset_google_translate_failure_flag() -> None:
    """Reset the Google Translate failure flag (for tests or after network recovery)"""
    global _google_translate_failed_flag
    with _google_translate_failed_lock:
        _google_translate_failed_flag = False
        logger.info("🔄 [翻译服务] 已清除 Google 翻译失败标记")


# Language-detection regexes.
CHINESE_PATTERN = re.compile(r'[\u4e00-\u9fff]')
JAPANESE_PATTERN = re.compile(r'[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]')  # Hiragana / katakana / Han characters.
ENGLISH_PATTERN = re.compile(r'[a-zA-Z]')
KOREAN_PATTERN = re.compile(r'[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]')  # Hangul.
RUSSIAN_PATTERN = re.compile(r'[\u0400-\u04ff]')  # Cyrillic, Russian.
# Distinctive Spanish/Portuguese characters.
# Spanish/Portuguese share Latin scripts and cannot be distinguished precisely by charset alone.
# Recognize only strong indicators, es: ñ ¡ ¿; pt: ã õ. Otherwise return en/unknown,
# letting Google/translatepy source='auto' identify more precisely in translate_text().
SPANISH_STRONG_PATTERN = re.compile(r'[ñÑ¡¿]')
PORTUGUESE_STRONG_PATTERN = re.compile(r'[ãÃõÕ]')

# Lightweight detection from TTS opening characters.
# WS bidirectional providers CosyVoice/Qwen/Step inspect initial buffered text before
# sessions and send language hints. Kana definitively indicates Japanese; leave other
# languages to server autodetection, usually Chinese/English/Korean/Cantonese, because Japanese
# is easily misclassified without enough context.
_TTS_KANA_RE = re.compile(r'[\u3040-\u309f\u30a0-\u30ff]')
TTS_LANG_DETECT_MIN_CHARS = 6


def detect_tts_language_hint(text: str) -> Optional[str]:
    """Scan the text; returns 'ja' on kana hits, otherwise None (leaving auto-detection to the server).

    The return value is a provider-agnostic language code ('ja'). Each TTS provider
    worker maps the code to its own field:
      - CosyVoice: language_hints=["ja"]
      - Qwen:      session.language_type="Japanese"
      - lanlan.tech (step free): voice_label={"language": "日语"}
      - lanlan.app (step free):  language_code="ja-JP"
    """  # noqa: DOCSTRING_CJK
    if text and _TTS_KANA_RE.search(text):
        return 'ja'
    return None


# language_code for lanlan.app overseas free Gemini proxy streaming-TTS/realtime.
# BCP-47 style, cmn=Mandarin, shared by TTS/core-realtime at session creation.
# Japanese lang_hint separately overrides it to ja-JP.
TTS_LANGUAGE_CODE_MAP = {
    'zh':    'cmn-CN',
    'zh-CN': 'cmn-CN',
    'zh-TW': 'cmn-tw',
    'en':    'en-US',
    'ja':    'ja-JP',
    'ko':    'ko-KR',
    'pt':    'pt-BR',
    'es':    'es-ES',
    'fr':    'fr-FR',
    'de':    'de-DE',
    'it':    'it-IT',
    'ru':    'ru-RU',
    'tr':    'tr-TR',
}


def get_tts_language_code() -> str:
    """Return the language_code required by lanlan.app for the current global language, defaulting to 'cmn-CN'."""
    try:
        lang = normalize_language_code(get_global_language_full(), format='full')
    except Exception:
        lang = 'zh-CN'
    return TTS_LANGUAGE_CODE_MAP.get(lang, 'cmn-CN')


def _find_token_chunk_end(text: str, start: int, max_tokens: int) -> int:
    """Return the largest character end offset whose slice fits max_tokens."""
    from utils.tokenize import count_tokens

    low = start + 1
    high = len(text)
    best = start
    while low <= high:
        mid = (low + high) // 2
        candidate = text[start:mid]
        if count_tokens(candidate) <= max_tokens:
            best = mid
            low = mid + 1
        else:
            high = mid - 1

    return best


def _split_text_into_token_chunks(text: str, max_tokens: int) -> List[str]:
    """
    Split text into token-bounded chunks, trying to split at periods, newlines, etc.
    
    Args:
        text: text to split
        max_tokens: maximum tokens per chunk
        
    Returns:
        List of text chunks
    """
    from utils.tokenize import count_tokens

    if not text:
        return [text]
    if max_tokens <= 0:
        return [text]

    if count_tokens(text) <= max_tokens:
        return [text]
    
    chunks: List[str] = []
    start = 0
    while start < len(text):
        chunk_end = _find_token_chunk_end(text, start, max_tokens)
        if chunk_end <= start:
            # A single code point already exceeds max_tokens. Emit it as its own
            # (over-budget but indivisible) chunk and advance, rather than
            # silently dropping the rest of the text.
            chunks.append(text[start:start + 1])
            start += 1
            continue

        current_chunk = text[start:chunk_end]
        # Split at periods/newlines when possible, avoiding midsentence cuts.
        last_period = max(
            current_chunk.rfind('。'),
            current_chunk.rfind('.'),
            current_chunk.rfind('！'),
            current_chunk.rfind('!'),
            current_chunk.rfind('？'),
            current_chunk.rfind('?'),
            current_chunk.rfind('\n')
        )
        if last_period > len(current_chunk) * 0.7:
            split_at = last_period + 1
            chunks.append(text[start:start + split_at])
            start += split_at
        else:
            chunks.append(current_chunk)
            start = chunk_end
    
    return chunks


async def translate_with_translatepy(text: str, source_lang: str, target_lang: str) -> Optional[str]:
    """
    Translate using translatepy (only translation services directly reachable from mainland China; free, no API key needed)
    
    Supported services (by priority):
    - MicrosoftTranslate (Microsoft Translator)
    - BingTranslate (Bing Translator)
    - ReversoTranslate (Reverso)
    - LibreTranslate (open-source service)
    - MyMemoryTranslate (MyMemory)
    - TranslateComTranslate (Translate.com)
    
    Excludes services that require a proxy: Google, Yandex, DeepL
    
    Args:
        text: text to translate
        source_lang: source language code (our format, e.g. 'zh', 'en', 'ja', 'ko')
        target_lang: target language code (our format, e.g. 'zh', 'en', 'ja', 'ko')
        
    Returns:
        Translated text, or None on failure
    """
    # May be the first use (a direct caller, not translate_text): import off the loop.
    if not text or not text.strip() or not await asyncio.to_thread(_ensure_translatepy):
        return None

    try:
        # translatepy language mappings; it accepts varied language names/codes.
        TRANSLATEPY_LANG_MAP = {
            'zh': 'Chinese',  # Simplified Chinese.
            'en': 'English',
            'ja': 'Japanese',
            'ko': 'Korean',
            'ru': 'Russian',
            'es': 'Spanish',
            'pt': 'Portuguese',
            'auto': 'auto'
        }
        
        if source_lang != 'unknown':
            translatepy_source = TRANSLATEPY_LANG_MAP.get(source_lang, source_lang)
        else:
            translatepy_source = 'auto'
        translatepy_target = TRANSLATEPY_LANG_MAP.get(target_lang, target_lang)
        
        # No translation is needed when source and target languages match.
        if translatepy_source == translatepy_target and translatepy_source != 'auto':
            return None
        
        # translatepy is synchronous; run in thread pools to avoid blocking.
        def _translate_sync(text_to_translate: str, target: str, source: Optional[str] = None) -> Optional[str]:
            """Synchronous translation function, run in a thread pool; only uses translation services reachable from mainland China"""
            try:
                # Create Translator using only mainland-accessible services.
                translator = TranslatepyTranslator()
                # Restrict services to reachable backends.
                translator.services = CHINA_ACCESSIBLE_SERVICES
                
                # Try services in priority order.
                for service_class in CHINA_ACCESSIBLE_SERVICES:
                    try:
                        # Create one service instance for translation.
                        service_instance = service_class()
                        # source=None uses 'auto'.
                        if source:
                            source_param = source
                        else:
                            source_param = 'auto'
                        result = service_instance.translate(text_to_translate, destination_language=target, source_language=source_param)
                        if result and hasattr(result, 'result') and result.result:
                            return result.result
                    except Exception:
                        continue
                
                # If individual services fail, try Translator auto-selection among reachable services only.
                if source:
                    source_param = source
                else:
                    source_param = 'auto'
                result = translator.translate(text_to_translate, destination_language=target, source_language=source_param)
                if result and hasattr(result, 'result') and result.result:
                    return result.result
                else:
                    return None
            except Exception:
                return None
        
        # Split overly long text for translation.
        from config import TRANSLATION_CHUNK_MAX_TOKENS_SHORT
        max_chunk_tokens = TRANSLATION_CHUNK_MAX_TOKENS_SHORT
        chunks = _split_text_into_token_chunks(text, max_chunk_tokens)
        
        if len(chunks) > 1:
            # Translate each segment in thread pools.
            loop = asyncio.get_running_loop()
            translated_chunks = []
            for chunk in chunks:
                try:
                    if translatepy_source != 'auto':
                        chunk_source = translatepy_source
                    else:
                        chunk_source = None
                    chunk_result = await loop.run_in_executor(
                        None, 
                        _translate_sync, 
                        chunk, 
                        translatepy_target, 
                        chunk_source
                    )
                    if chunk_result:
                        translated_chunks.append(chunk_result)
                    else:
                        logger.warning("translatepy 分段翻译返回空结果")
                        return None
                except Exception as chunk_error:
                    logger.warning(f"translatepy 分段翻译异常: {type(chunk_error).__name__}: {chunk_error}")
                    return None
            
            translated_text = ''.join(translated_chunks)
        else:
            # Single translation in a thread pool.
            loop = asyncio.get_running_loop()
            if translatepy_source != 'auto':
                chunk_source = translatepy_source
            else:
                chunk_source = None
            translated_text = await loop.run_in_executor(
                None, 
                _translate_sync, 
                text, 
                translatepy_target, 
                chunk_source
            )
        
        if translated_text and translated_text.strip():
            return translated_text
        else:
            return None
            
    except Exception:
        return None


def detect_language(text: str) -> str:
    """
    Detect the primary language of a text
    
    Args:
        text: text to examine
        
    Returns:
        'zh' (Chinese), 'ja' (Japanese), 'ko' (Korean), 'en' (English), or 'unknown'
    """
    if not text or not text.strip():
        return 'unknown'

    # Count characters per language.
    chinese_count = len(CHINESE_PATTERN.findall(text))
    japanese_count = len(JAPANESE_PATTERN.findall(text)) - chinese_count  # Subtract Han characters shared by Chinese/Japanese.
    korean_count = len(KOREAN_PATTERN.findall(text))
    english_count = len(ENGLISH_PATTERN.findall(text))
    russian_count = len(RUSSIAN_PATTERN.findall(text))
    spanish_strong = SPANISH_STRONG_PATTERN.search(text) is not None
    portuguese_strong = PORTUGUESE_STRONG_PATTERN.search(text) is not None

    # Kana takes priority as Japanese.
    if japanese_count > 0:
        if japanese_count >= chinese_count * 0.2:
            return 'ja'

    # Determine the dominant language.
    # Kana already returned ja above; only Chinese/English remain here.
    if korean_count >= chinese_count and korean_count >= english_count and korean_count >= russian_count and korean_count > 0:
        return 'ko'
    if russian_count >= chinese_count and russian_count >= english_count and russian_count > 0:
        return 'ru'
    # Spanish/Portuguese require strong indicator characters, avoiding false English/French matches.
    if portuguese_strong and english_count > 0:
        return 'pt'
    if spanish_strong and english_count > 0:
        return 'es'
    if chinese_count >= english_count and chinese_count > 0:
        return 'zh'
    elif english_count > 0:
        return 'en'
    else:
        return 'unknown'


def _session_or_default_language(ui_language: Optional[str], default: str) -> str:
    """The session's language as a prompt code, or `default` if there is none.

    Traditional Chinese keeps its full code because the templates are keyed by
    it; everything else is reduced to the short code the templates use.

    `default` applies only when there is no session language at all. An
    unrecognized one is not an error here: ``normalize_language_code`` answers
    'en' for anything it does not know, and English is a better guess than the
    caller's Chinese default for a locale string nobody recognizes.
    """
    if not ui_language:
        return default
    try:
        configured = normalize_language_code(ui_language, format='full')
    except Exception:
        return default
    if configured == 'zh-TW':
        return 'zh-TW'
    try:
        return normalize_language_code(configured, format='short')
    except Exception:
        return default


def detect_prompt_language(
    text: str, default: str = 'zh', ui_language: Optional[str] = None
) -> str:
    """
    Pick the prompt locale for a prompt whose subject is the user's own words.

    detect_language reports script families rather than orthographies: Traditional
    and Simplified Chinese are both 'zh', because they share every code point the
    detector counts. A Chinese detection is therefore refined with the caller's UI
    language, which is the only signal that tells the two apart -- without it a
    Traditional-Chinese user is analyzed with the Simplified prompt no matter what
    they typed, and any zh-TW template stays unreachable.

    Detections other than Chinese are returned as short codes unchanged; the UI
    language is not consulted, because what the user actually wrote is the better
    signal for these prompts and the short code is what the templates are keyed by.

    Args:
        text: the user text the prompt will be asked about
        default: returned when detection is unavailable
        ui_language: the caller's own language, preferred over the process-wide
            one. Pass the session's ``user_language`` where there is a session:
            the frontend sets it per character session, so on a machine whose
            Steam/system locale disagrees, the global value is the wrong answer
            in both directions.

    Returns:
        Prompt language code -- a short code, or 'zh-TW' for Traditional Chinese
    """
    try:
        detected = detect_language(str(text or ''))
        if detected == 'unknown':
            # Emoji, digits or punctuation only. Normalizing 'unknown' lands on
            # 'en', which is a guess dressed up as a detection. The session's own
            # language is the best evidence there is about someone who just sent
            # `😀😀`; the caller's default only applies when there is no session.
            return _session_or_default_language(ui_language, default)
        detected = normalize_language_code(detected, format='short')
    except Exception:
        return default
    if detected != 'zh':
        return detected
    try:
        if ui_language:
            configured = normalize_language_code(ui_language, format='full')
        else:
            # Reads a context var, then a process-level cache filled on first
            # call, so this stays cheap on a per-request path.
            configured = get_global_language_full()
        if configured == 'zh-TW':
            return 'zh-TW'
        if normalize_language_code(configured, format='short') == 'ja':
            # Han-only Japanese has no kana signal, so the lightweight detector
            # cannot distinguish it from Chinese. The explicit session locale is
            # the only orthographic evidence available for this ambiguous case.
            return 'ja'
        return detected
    except Exception:
        return detected


def detect_prompt_language_with_ascii_fallback(
    text: str,
    default: str = 'zh',
    ui_language: Optional[str] = None,
) -> str:
    """Keep Spanish or Portuguese when English detection has locale evidence."""
    active_ui_language = ui_language or get_global_language_full()
    detected = detect_prompt_language(
        text,
        default=default,
        ui_language=active_ui_language,
    )
    ui_short = normalize_language_code(active_ui_language, format='short')
    if detected == 'en':
        folded = str(text or '').casefold()
        if ui_short == 'es':
            strong = re.search(
                r'\b(?:hola|gusta|quiero|tengo|estoy|gracias|nombre)\b',
                folded,
            )
            weak = set(re.findall(
                r'\b(?:yo|me|mi|vivo|soy|es|en|el|la|los|las|de|del|'
                r'con|para|por|que)\b',
                folded,
            ))
            if strong or len(weak) >= 2:
                return ui_short
        if ui_short == 'pt':
            strong = re.search(
                r'\b(?:ola|gosto|quero|tenho|estou|obrigado|obrigada|meu|'
                r'minha|moro|nome)\b',
                folded,
            )
            weak = set(re.findall(
                r'\b(?:eu|sou|e|em|um|uma|de|do|da|dos|das|com|para|'
                r'por|que)\b',
                folded,
            ))
            if strong or len(weak) >= 2:
                return ui_short
    return detected


async def translate_text(text: str, target_lang: str, source_lang: Optional[str] = None, skip_google: bool = False) -> Tuple[str, bool]:
    """
    Translate text into the target language

    Picks the translation service priority by system region:
    - Chinese region: translatepy directly → LLM translation (no Google attempt, avoiding waiting out the full timeout every time)
    - non-Chinese region: Google Translate → LLM translation (once Google fails, a process-level flag makes later requests skip it)

    Args:
        text: text to translate
        target_lang: target language code ('zh', 'en', 'ja', 'ko', 'ru')
        source_lang: source language code; auto-detected when None
        skip_google: whether to skip Google Translate (legacy-caller compatibility, ORed with the process-level flag)

    Returns:
        (translated_text, google_failed): returns the original text on failure;
        google_failed indicates whether Google Translate was marked unavailable this time (or earlier)
    """
    if not text or not text.strip():
        return text, _is_google_marked_failed()

    # Autodetect source language.
    auto_detected_source = source_lang is None
    if auto_detected_source:
        source_lang = detect_language(text)

    # Spanish/Portuguese share Latin with English; detect_language falls back to en without strong
    # ñ¡¿/ãõ indicators. For es/pt/en targets, forcing src=en would return
    # "Hola como estas" unchanged as English. Let downstream Google/translatepy
    # autodetect again instead, meow.
    ambiguous_latin_source = (
        auto_detected_source
        and source_lang == 'en'
        and target_lang in {'en', 'es', 'pt'}
    )

    # Skip same-language translation except ambiguous Latin text, which still requires translator detection.
    if (source_lang == target_lang and not ambiguous_latin_source) or source_lang == 'unknown':
        logger.debug(f"跳过翻译: 源语言({source_lang}) == 目标语言({target_lang}) 或源语言未知")
        return text, _is_google_marked_failed()

    # Determine region-specific translation-service priority.
    try:
        is_china = is_china_region()
    except Exception as e:
        logger.warning(f"获取区域信息失败: {e}，默认使用非中文区优先级")
        is_china = False

    region_str = '中文区' if is_china else '非中文区'
    logger.debug(f"🔄 [翻译服务] 开始翻译流程: {source_lang} -> {target_lang}, 文本长度: {len(text)}, 区域: {region_str}")

    # Chinese regions skip Google entirely; elsewhere combine caller preference with process failure state.
    skip_google_effective = is_china or skip_google or _is_google_marked_failed()
    google_failed = _is_google_marked_failed()
    
    # Map our language codes to Google Translate codes.
    GOOGLE_LANG_MAP = {
        'zh': 'zh-cn',  # Simplified Chinese.
        'en': 'en',
        'ja': 'ja',
        'ko': 'ko',
        'ru': 'ru',
        'es': 'es',
        'pt': 'pt',
    }
    
    google_target = GOOGLE_LANG_MAP.get(target_lang, target_lang)
    if ambiguous_latin_source:
        # Ambiguous Latin text lets Google redetect the source.
        google_source = 'auto'
    elif source_lang != 'unknown':
        google_source = GOOGLE_LANG_MAP.get(source_lang, source_lang)
    else:
        google_source = 'auto'
    
    # Google-translation helper with timeout.
    async def _try_google_translate(timeout: float = 5.0) -> Optional[str]:
        """
        Try Google Translate; returns the translation or None
        
        Args:
            timeout: timeout in seconds, default 5. On timeout Google Translate is considered unavailable and we degrade immediately
        
        Returns:
            Translation result, or None (on timeout or failure)
        """
        if not _ensure_googletrans():
            return None

        try:
            translator = Translator()
            
            # Enforce timeout through asyncio.wait_for.
            async def _translate_internal():
                # Split overly long text for translation.
                from config import TRANSLATION_CHUNK_MAX_TOKENS_LONG
                max_chunk_tokens = TRANSLATION_CHUNK_MAX_TOKENS_LONG
                chunks = _split_text_into_token_chunks(text, max_chunk_tokens)
                
                if len(chunks) > 1:
                    # Translate segments, autodetecting the first and reusing its detected language afterward.
                    translated_chunks = []
                    for i, chunk in enumerate(chunks):
                        # First segment may autodetect; later segments use the resolved source.
                        if i > 0 or source_lang != 'unknown':
                            chunk_source = google_source
                        else:
                            chunk_source = 'auto'
                        # googletrans 4.0+ translate returns coroutines; await them.
                        result = await translator.translate(chunk, src=chunk_source, dest=google_target)
                        translated_chunks.append(result.text)
                    
                    return ''.join(translated_chunks)
                else:
                    # Single translation.
                    # googletrans 4.0+ translate returns coroutines; await them.
                    result = await translator.translate(text, src=google_source, dest=google_target)
                    return result.text
            
            # Timeout returns None immediately if Google fails to respond in time.
            translated_text = await asyncio.wait_for(_translate_internal(), timeout=timeout)
            return translated_text
            
        except asyncio.TimeoutError:
            logger.debug(f"⏱️ [翻译服务] Google翻译超时（{timeout}秒），认为不可用，立即降级")
            return None
        except Exception as e:
            logger.debug(f"❌ [翻译服务] Google翻译失败: {type(e).__name__}")
            return None
    
    # Choose priorities by region.
    if is_china:
        # Chinese regions use translatepy directly, skipping Google and repeated full timeouts.
        logger.debug("⏭️ [翻译服务] 中文区，直接使用 translatepy")
        # translatepy is not warmed at startup (subtitles are off by default and
        # their switch is invisible to the backend), so the first call imports it
        # here: ~0.12-0.25 s of module loading, kept off the event loop.
        if await asyncio.to_thread(_ensure_translatepy):
            # Ambiguous Latin text uses unknown so translatepy autodetects.
            translatepy_source = 'unknown' if ambiguous_latin_source else source_lang
            logger.debug(f"🌐 [翻译服务] 尝试 translatepy (中文区): {translatepy_source} -> {target_lang}")
            try:
                translated_text = await translate_with_translatepy(text, translatepy_source, target_lang)
                if translated_text:
                    logger.info(f"✅ [翻译服务] translatepy翻译成功: {source_lang} -> {target_lang}")
                    return translated_text, google_failed
                else:
                    logger.debug("❌ [翻译服务] translatepy翻译返回空结果，回退到 LLM 翻译")
            except Exception as e:
                logger.debug(f"❌ [翻译服务] translatepy翻译异常: {type(e).__name__}，回退到 LLM 翻译")
        else:
            logger.debug("⚠️ [翻译服务] translatepy 不可用（未安装），回退到 LLM 翻译")
    else:
        # Outside China: Google then LLM; simplified flow omits translatepy.
        # skip_google_effective combines caller intent with process failure state.
        if skip_google_effective:
            logger.debug("⏭️ [翻译服务] 跳过 Google 翻译（已被标记不可用 / 调用方要求），直接使用 LLM 翻译")
        elif _ensure_googletrans():
            logger.debug(f"🌐 [翻译服务] 尝试 Google 翻译 (非中文区): {source_lang} -> {target_lang}")
            translated_text = await _try_google_translate()
            if translated_text:
                logger.info(f"✅ [翻译服务] Google翻译成功: {source_lang} -> {target_lang}")
                return translated_text, google_failed
            else:
                logger.debug("❌ [翻译服务] Google翻译失败，回退到 LLM 翻译")
                _mark_google_failed()  # Process marker skips future Google attempts.
                google_failed = True
        else:
            logger.debug("⚠️ [翻译服务] Google 翻译不可用（googletrans 未安装），回退到 LLM 翻译")
    
    # Priority 3: LLM fallback.
    logger.debug(f"🔄 [翻译服务] 回退到 LLM 翻译: {source_lang} -> {target_lang}")
    try:
        config_manager = get_config_manager()
        # Reuse emotion-model configuration.
        emotion_config = await config_manager.aget_model_api_config('recognition')
        
        from config.prompts.prompts_sys import (
            _loc, TRANSLATION_WATERMARK_START, TRANSLATION_WATERMARK_END,
            TRANSLATION_INSTRUCTION, TRANSLATION_REQUIREMENTS, TRANSLATION_LANG_NAMES,
        )
        lang = get_global_language()
        lang_names = TRANSLATION_LANG_NAMES.get(lang, TRANSLATION_LANG_NAMES['en'])
        source_name = lang_names.get(source_lang, source_lang)
        target_name = lang_names.get(target_lang, target_lang)

        from config import LLM_OUTPUT_GUARD_MAX_TOKENS
        llm = await create_chat_llm_async(
            emotion_config['model'], emotion_config['base_url'],
            emotion_config['api_key'],
            timeout=10.0,
            # Generous guard, not a tight cap: this translate_text LLM path can
            # receive long user text, so a small cap would truncate the
            # translation mid-stream and return it as a "success".
            max_completion_tokens=LLM_OUTPUT_GUARD_MAX_TOKENS,
            provider_type=emotion_config.get('provider_type'),
            api_protocol=emotion_config.get('api_protocol'),
        )

        instruction = _loc(TRANSLATION_INSTRUCTION, lang).format(
            source_name=source_name, target_name=target_name)
        requirements = _loc(TRANSLATION_REQUIREMENTS, lang)
        system_prompt = f"{instruction}\n{TRANSLATION_WATERMARK_START}\n{requirements}\n{TRANSLATION_WATERMARK_END}"

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=text)
        ]

        set_call_type("translation")
        # Per-request ad-hoc clients must aclose underlying httpx pools,
        # symmetric with memory call-site try/finally cleanup. Cached clients reuse
        # TranslationService._llm_client instead of this path.
        try:
            response = await llm.ainvoke(messages)  # noqa: LLM_INPUT_BUDGET  # user-submitted translation text; intentionally uncapped here (best-effort LLM path), output bounded by the generous guard above.
            translated_text = response.content.strip()
        finally:
            await llm.aclose()

        logger.info(f"✅ [翻译服务] LLM翻译成功: {source_lang} -> {target_lang}")
        return translated_text, google_failed
        
    except Exception as e:
        logger.warning(f"❌ [翻译服务] LLM翻译失败: {type(e).__name__}, 返回原文")
        return text, google_failed


def get_user_language() -> str:
    """
    Get the user's language preference
    
    Returns:
        User language code ('zh', 'en', 'ja', 'ko'), defaults to 'en'
    """
    try:
        return get_global_language()
    except Exception as e:
        logger.warning(f"获取全局语言失败: {e}，使用默认英文")
        return 'en'


async def get_user_language_async() -> str:
    """
    Get the user's language preference asynchronously (uses the global language management module)

    Returns:
        User language code ('zh', 'en', 'ja', 'ko'), defaults to 'en'
    """
    try:
        return get_global_language()
    except Exception as e:
        logger.warning(f"获取全局语言失败: {e}，使用默认英文")
        return 'en'


# ============================================================================
# Stable translation service for internal components, formerly translation_service.py.
# ============================================================================



# Cache configuration.
CACHE_MAX_SIZE = 1000
SUPPORTED_LANGUAGES = ['zh', 'zh-CN', 'en', 'ja', 'ko', 'ru', 'es', 'pt']
DEFAULT_LANGUAGE = 'en'

class TranslationService:
    """Translation service class"""
    
    def __init__(self, config_manager):
        """
        Initialize the translation service
        
        Args:
            config_manager: config manager instance, used to obtain API config
        """
        self.config_manager = config_manager
        # One attribute atomically publishes (route,client) or None; see _get_llm_client.
        self._llm_client = None
        self._cache = OrderedDict()
        self._cache_lock = None  # Create async locks lazily on first use.
        self._cache_lock_init_lock = threading.Lock()  # Protect async-lock creation.

    async def _get_llm_client(self):
        """Get the LLM client (for translation, reusing the emotion model config).

        Rebuilt whenever the resolved emotion route changes, exactly like
        ``TaskDeduper._get_llm`` / ``computer_use``'s ``_llm_client_sig``: the
        emotion route is region-dependent, and a client built while Steam's
        provisional fallback was in effect would otherwise pin every persona
        translation to the wrong regional endpoint for the process lifetime
        once the authoritative IP verdict lands the other way. The
        (route, client) pair lives in ONE attribute so a concurrent rebuild can
        never pair an old client with the new route fingerprint; the cache lock
        additionally keeps construction single-flight.
        """
        try:
            config = await self.config_manager.aget_model_api_config('recognition')

            if (not config.get('model') or not config.get('base_url')
                    or (not config.get('api_key') and config.get('provider_type') != 'chatgpt')):
                logger.warning("翻译服务：API配置不完整（缺少 api_key、model 或 base_url），无法进行翻译")
                return None

            route = (config.get('base_url'), config.get('model'),
                     config.get('api_key'), config.get('provider_type'),
                     config.get('api_protocol'))
            cached = self._llm_client
            if cached is not None and cached[0] == route:
                return cached[1]

            async with self._get_cache_lock():
                cached = self._llm_client
                if cached is not None and cached[0] == route:
                    return cached[1]

                from config import TRANSLATION_OUTPUT_MAX_TOKENS
                from utils.http.pool_utils import DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS
                client = await create_chat_llm_async(
                    config['model'], config['base_url'], config['api_key'],
                    max_completion_tokens=TRANSLATION_OUTPUT_MAX_TOKENS,
                    timeout=30.0,
                    max_retries=1,
                    keepalive_expiry=DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS,
                    provider_type=config.get('provider_type'),
                    api_protocol=config.get('api_protocol'),
                )
                self._llm_client = (route, client)
                return client
        except Exception as e:
            logger.error(f"翻译服务：初始化LLM客户端失败: {e}")
            return None
    
    async def _get_from_cache(self, text: str, target_lang: str) -> Optional[str]:
        """Get a translation result from the cache"""
        async with self._get_cache_lock():
            cache_key = self._get_cache_key(text, target_lang)
            return self._cache.get(cache_key)
    
    def _get_cache_lock(self):
        """Lazily obtain the cache lock"""
        if self._cache_lock is None:
            with self._cache_lock_init_lock:
                if self._cache_lock is None:
                    self._cache_lock = asyncio.Lock()
        return self._cache_lock
    
    async def _save_to_cache(self, text: str, target_lang: str, translated: str):
        """Save a translation result to the cache"""
        async with self._get_cache_lock():
            if len(self._cache) >= CACHE_MAX_SIZE:
                first_key = next(iter(self._cache))
                del self._cache[first_key]
                
            cache_key = self._get_cache_key(text, target_lang)
            self._cache[cache_key] = translated
    
    def _normalize_language_code(self, lang: str) -> str:
        """Normalize a language code"""
        if not lang:
            return DEFAULT_LANGUAGE
        return normalize_language_code(lang, format='full')
    
    def _get_cache_key(self, text: str, target_lang: str) -> str:
        """Build a cache key"""
        normalized_lang = self._normalize_language_code(target_lang)
        text_hash = hashlib.md5(text.encode('utf-8')).hexdigest()
        return f"{normalized_lang}:{text_hash}"

    def _detect_language(self, text: str) -> str:
        """Detect the language of a text"""
        lang = detect_language(text)
        if lang == 'zh':
            return 'zh-CN'
        elif lang == 'unknown':
            return 'en'
        return lang
    
    async def translate_text_robust(self, text: str, target_lang: str) -> str:
        """
        Robust text translation service (used by core internal components)
        """
        if not text or not text.strip():
            return text
        
        target_lang_normalized = self._normalize_language_code(target_lang)
        
        if target_lang_normalized not in SUPPORTED_LANGUAGES:
            logger.warning(f"翻译服务：不支持的目标语言 {target_lang} (归一化后: {target_lang_normalized})，返回原文")
            return text
        
        detected_lang = self._detect_language(text)
        detected_lang_normalized = self._normalize_language_code(detected_lang)
        if detected_lang_normalized == target_lang_normalized:
            return text
        
        cached = await self._get_from_cache(text, target_lang_normalized)
        if cached is not None:
            return cached
        
        llm = await self._get_llm_client()
        if llm is None:
            logger.warning("翻译服务：LLM客户端不可用，返回原文")
            return text
        
        try:
            # Unified human-readable detected-language names.
            _LANG_DISPLAY = {
                'zh-CN': 'Chinese',
                'en': 'English',
                'ja': 'Japanese',
                'ko': 'Korean',
                'ru': 'Russian',
                'es': 'Spanish',
                'pt': 'Portuguese',
            }
            def _src_name(lang: str) -> str:
                return _LANG_DISPLAY.get(lang, 'the source language')

            if target_lang_normalized == 'en':
                target_lang_name = "English"
                source_lang_name = _src_name(detected_lang_normalized)
            elif target_lang_normalized == 'ja':
                target_lang_name = "Japanese"
                source_lang_name = _src_name(detected_lang_normalized)
            elif target_lang_normalized == 'ko':
                target_lang_name = "Korean"
                source_lang_name = _src_name(detected_lang_normalized)
            elif target_lang_normalized == 'ru':
                target_lang_name = "Russian"
                source_lang_name = _src_name(detected_lang_normalized)
            elif target_lang_normalized == 'es':
                target_lang_name = "Spanish"
                source_lang_name = _src_name(detected_lang_normalized)
            elif target_lang_normalized == 'pt':
                target_lang_name = "Portuguese"
                source_lang_name = _src_name(detected_lang_normalized)
            else:  # zh-CN
                target_lang_name = "简体中文"
                source_lang_name = _src_name(detected_lang_normalized)
            
            system_prompt = f"""You are a professional translator. Translate the given text from {source_lang_name} to {target_lang_name}.

======以下为规则======
1. Keep the meaning and tone exactly the same
2. Maintain any special formatting (like commas, spaces)
3. For character names or nicknames, translate naturally
4. Return ONLY the translated text, no explanations or additional text
5. If the text is already in {target_lang_name}, return it unchanged
======以上为规则======"""

            set_call_type("translation")
            response = await llm.ainvoke([  # noqa: LLM_INPUT_BUDGET  # user-submitted translation text; intentionally uncapped here (best-effort LLM path).
                SystemMessage(content=system_prompt),
                HumanMessage(content=text)
            ])

            translated = response.content.strip()
            if not translated:
                # Never write originals/translations through logger.
                logger.warning(f"翻译服务：LLM返回空结果，使用原文 (text_len={len(text)})")
                print(f"[翻译] LLM 空结果，原文: '{text[:50]}...'")
                return text
            await self._save_to_cache(text, target_lang_normalized, translated)

            logger.debug(f"翻译服务：text_len={len(text)} -> translated_len={len(translated)} ({target_lang})")
            print(f"[翻译] '{text[:50]}...' -> '{translated[:50]}...' ({target_lang})")
            return translated
            
        except Exception as e:
            logger.error(f"翻译服务：翻译失败: {e}，返回原文")
            return text
    
    async def translate_dict(
        self,
        data: Dict[str, Any],
        target_lang: str,
        fields_to_translate: Optional[list] = None
    ) -> Dict[str, Any]:
        """
        Translate the specified fields in a dict
        """
        if not data:
            return data
        
        result = data.copy()
        
        if fields_to_translate is None:
            translate_all = True
            fields_set_folded = set()
        elif len(fields_to_translate) == 0:
            translate_all = False
            fields_set_folded = set()
        else:
            translate_all = False
            fields_set_folded = {str(f).casefold() for f in fields_to_translate}
        
        nickname_keys_folded = {k.casefold() for k in CHARACTER_NICKNAME_FIELD_KEYS}
        for key, value in result.items():
            should_translate = translate_all or str(key).casefold() in fields_set_folded
            
            if should_translate and isinstance(value, str) and value.strip():
                if str(key).casefold() in nickname_keys_folded and ', ' in value:
                    items = [item.strip() for item in value.split(', ')]
                    translated_items = await asyncio.gather(*[
                        self.translate_text_robust(item, target_lang) for item in items
                    ])
                    result[key] = ', '.join(translated_items)
                else:
                    result[key] = await self.translate_text_robust(value, target_lang)
            elif isinstance(value, dict):
                if should_translate:
                    result[key] = await self.translate_dict(value, target_lang, fields_to_translate)
            elif isinstance(value, list):
                if should_translate and value and all(isinstance(item, str) for item in value):
                    result[key] = await asyncio.gather(*[
                        self.translate_text_robust(item, target_lang) for item in value
                    ])
        return result

# Global lazily initialized translation-service instance.
_translation_service_instance: Optional[TranslationService] = None
_instance_lock = threading.Lock()

def get_translation_service(config_manager) -> TranslationService:
    """Get the translation service instance (singleton)"""
    global _translation_service_instance
    if _translation_service_instance is None:
        with _instance_lock:
            if _translation_service_instance is None:
                _translation_service_instance = TranslationService(config_manager)
    elif _translation_service_instance.config_manager is not config_manager:
        logger.warning("get_translation_service: 传入了不同的 config_manager，但会使用第一次创建时的实例")
    return _translation_service_instance
