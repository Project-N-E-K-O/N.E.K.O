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

"""Changelog and in-app survey endpoints.

Split out of the former monolithic ``main_routers/system_router.py``.
"""

from ._shared import _read_json_object, _validate_local_mutation_request, logger, router
import os
import asyncio
import datetime
import json
import re
from fastapi import Request
from ..shared_state import get_config_manager


# -- Version changelog --

@router.get("/changelog")
async def get_changelog(since: str = "", lang: str = ""):
    """Return all changelog entries since the given version.

    The frontend passes the lastNotifiedVersion stored in localStorage; the backend
    returns all changelog entries > since (ascending by version) plus the current
    version number.
    The lang parameter is the frontend locale (e.g. zh-CN / en / ja / ko / ru / zh-TW).
    A concrete locale (including Chinese variants like zh-TW) prefers its own subdir
    first; non-Chinese locales then fall back to en; everything finally lands on the
    Simplified Chinese base file. Mirrors the survey loader's fallback chain.
    """
    from config import APP_VERSION
    import glob as _glob

    def _parse_ver(s: str) -> tuple[int, ...]:
        """Convert '0.7.3' into a comparable int tuple; returns (0,) on parse failure."""
        try:
            return tuple(int(x) for x in s.strip().split("."))
        except (ValueError, AttributeError):
            return (0,)

    # __file__ is one level deeper than the former main_routers/system_router.py,
    # so climb three dirs (not two) to reach the repo root.
    changelog_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "config", "changelog")
    entries: list[dict] = []
    since_ver = _parse_ver(since) if since else (0,)

    # lang comes from the query string and enters os.path.join(changelog_dir, lang, ...),
    # so whitelist it first against path traversal, sharing _safe_locale with survey delivery.
    lang = _safe_locale(lang)
    # Match the survey-delivery fallback chain (_load_survey_for_version):
    # try the specific locale's subdirectory, including Chinese variants like zh-TW; non-Chinese falls back to en;
    # all finally use Simplified Chinese zh_content. zh-TW also startswith("zh"), but the Simplified
    # base has no zh-CN/ subdirectory, so Simplified requests naturally retain original behavior.
    is_chinese = lang.startswith("zh") if lang else True
    fallback_langs: list[str] = []
    if lang:
        fallback_langs.append(lang)
    if not is_chinese and "en" not in fallback_langs:
        fallback_langs.append("en")

    def _read_localized(stem: str, zh_content: str) -> str:
        """Look up the localized version along the fallback chain; returns the original Chinese when not found."""
        for loc in fallback_langs:
            loc_file = os.path.join(changelog_dir, loc, f"{stem}.md")
            try:
                with open(loc_file, "r", encoding="utf-8") as f:
                    return f.read()
            except Exception:
                continue
        return zh_content

    def _load_changelog_entries() -> list[dict]:
        loaded: list[dict] = []
        if not os.path.isdir(changelog_dir):
            return loaded
        for md_file in sorted(_glob.glob(os.path.join(changelog_dir, "*.md")),
                              key=lambda p: _parse_ver(os.path.splitext(os.path.basename(p))[0])):
            stem = os.path.splitext(os.path.basename(md_file))[0]
            file_ver = _parse_ver(stem)
            if file_ver == (0,):
                continue
            if file_ver > since_ver:
                try:
                    with open(md_file, "r", encoding="utf-8") as f:
                        zh_content = f.read()
                except Exception:
                    zh_content = ""
                content = _read_localized(stem, zh_content)
                loaded.append({"version": stem, "content": content})
        return loaded

    entries = await asyncio.to_thread(_load_changelog_entries)
    return {"current_version": APP_VERSION, "entries": entries}


_LOCALE_RE = re.compile(r'^[A-Za-z]{2,8}(-[A-Za-z0-9]{2,8})*$')


def _safe_locale(lang: object) -> str:
    """Whitelist a client-supplied locale (zh-CN / en / ja / ...) before it touches a filesystem path.

    ``lang`` arrives from the request query string and is joined into changelog /
    survey file paths; an unfiltered ``../`` or an absolute prefix would let a
    crafted value escape the content dir (path traversal). Anything not matching the
    locale shape returns '' (→ caller falls back to the Chinese base / en).
    """
    return lang if (isinstance(lang, str) and _LOCALE_RE.match(lang)) else ""


def _utc_today() -> datetime.date:
    """Today's UTC date; a seam so the expiry gate is testable without freezing time."""
    return datetime.datetime.now(datetime.timezone.utc).date()


def _load_survey_for_version(version: str, lang: str) -> dict | None:
    """Load config/surveys/<version>.json with a per-locale fallback chain.

    Returns the parsed (localized) survey dict, or None when no survey exists for
    the version. Fallback: a concrete locale tries its own subdir first (incl.
    Chinese variants like zh-TW); Chinese variants then fall back to the Simplified
    base file, non-Chinese fall back to en, and everything finally lands on the
    base. This loader is independent of ``_load_changelog`` — changing it does not
    touch changelog's language fallback. The whole file is swapped per locale
    (question ids must stay identical across locales — answers are reported by id).

    A survey may narrow its audience with an optional ``locales`` allowlist
    (e.g. ``"locales": ["zh-CN"]``): the request locale must appear in it verbatim,
    otherwise this returns None (-> has_survey:false). Without the field every
    locale is served as before. The field exists because the fallback chain always
    ends at the Simplified Chinese base file, so a base-only survey would otherwise
    reach English/Japanese/Traditional-Chinese users in Simplified Chinese. The
    match is exact and an empty/unknown locale never matches: a survey aimed at one
    audience must rather miss a few of its own than leak to the wrong one.

    An optional ``expires_at`` (ISO date, inclusive) stops a time-bound notice from
    being served once it is stale — a bundled announcement about a deadline would
    otherwise still pop for someone whose first launch is months later. A malformed
    value withholds the survey for the same reason the locale match is strict.
    """
    # Same three-level climb as _load_changelog above (package is one dir deeper
    # than the former monolithic module).
    surveys_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "config", "surveys")
    base_file = os.path.join(surveys_dir, f"{version}.json")
    if not os.path.isfile(base_file):
        return None

    # Try every specific locale's own subdirectory first, including zh-TW rather than merging it into the
    # Simplified base; Chinese variants fall back to that base, non-Chinese to en, then all to base.
    candidates: list[str] = []
    if lang:
        candidates.append(os.path.join(surveys_dir, lang, f"{version}.json"))
    is_chinese = lang.startswith("zh") if lang else True
    if not is_chinese:
        en_path = os.path.join(surveys_dir, "en", f"{version}.json")
        if en_path not in candidates:
            candidates.append(en_path)
    candidates.append(base_file)

    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if isinstance(data, dict):
            # Audience whitelist: deliver targeted surveys/announcements only to listed locales. Keep this here, outside endpoints,
            # because all delivery passes through this function. Evaluate after falling back to base: the path needing protection
            # is precisely non-target-language users falling back to Simplified base.
            # Missing field means unrestricted; present with invalid type means no delivery. Authors commonly mistype ["zh-CN"]
            # as "zh-CN"; treating that as unrestricted silently broadcasts targeted announcements to all languages,
            # defeating the field's purpose. Present-but-invalid values always fail closed.
            if "locales" in data:
                allowed = data.get("locales")
                if not isinstance(allowed, list):
                    logger.warning(
                        "survey %s has a non-list locales (%r); withholding it",
                        version, allowed,
                    )
                    return None
                if allowed and (not lang or lang not in allowed):
                    return None
            # Expiry: announcements often include deadlines (e.g. vote before August 20), while users can first launch
            # packages at any time. Stop delivery after expiry rather than promoting completed events.
            # Inclusive ISO date; malformed provided values, including numeric 20260820, prevent delivery.
            if "expires_at" in data:
                expires_at = data.get("expires_at")
                deadline = None
                if isinstance(expires_at, str) and expires_at.strip():
                    try:
                        deadline = datetime.date.fromisoformat(expires_at.strip())
                    except ValueError:
                        deadline = None
                if deadline is None:
                    logger.warning(
                        "survey %s has a malformed expires_at (%r); withholding it",
                        version, expires_at,
                    )
                    return None
                if _utc_today() > deadline:
                    return None
            # Force the file version (= APP_VERSION), not setdefault: a wrongly localized survey_version would misalign
            # frontend deduplication keys with reported versions, splitting statistics.
            data["survey_version"] = version
            return data
    return None


def _sanitize_survey_answers(answers: object) -> dict:
    """Whitelist + cap the answer dict before forwarding (abuse / oversized-payload guard).

    Mirrors the remote server's data-minimization contract: at most 50 questions,
    keys <= 64 chars, string answers <= 2000 chars, list answers <= 50 items of
    <= 200 chars each. Anything else is dropped.
    """
    out: dict = {}
    if not isinstance(answers, dict):
        return out
    for i, (k, v) in enumerate(answers.items()):
        if i >= 50:
            break
        if not isinstance(k, str) or not k:
            continue
        key = k[:64]
        if isinstance(v, bool):
            out[key] = v
        elif isinstance(v, str):
            out[key] = v[:2000]
        elif isinstance(v, (int, float)):
            out[key] = v
        elif isinstance(v, list):
            out[key] = [str(x)[:200] for x in v[:50] if isinstance(x, (str, int, float, bool))]
    return out


def _resolve_survey_for_request(version: str, lang: str) -> dict | None:
    """Steam gate + localized survey load (sync; runs in a worker thread).

    Survey is Steam-only: a non-Steam install gets None (-> has_survey:false). The
    judgment is distribution=='steam' (live Steam64 / workshop subscription /
    workshop_config.json disk fallback; see survey_client.is_steam_user). On any
    error in the steam check we fail closed (None) — better to skip the popup than
    to show it to a possibly-non-Steam user.
    """
    try:
        from utils.survey_client import is_steam_user
        if not is_steam_user():
            return None
    except Exception:
        return None
    return _load_survey_for_version(version, lang)


@router.get("/survey")
async def get_survey(lang: str = ""):
    """Return the survey for the current app version, or {has_survey: false}.

    Two gates before content is served:
    - DNT: opted-out users (NEKO_DO_NOT_TRACK / DO_NOT_TRACK) get nothing — the same
      switch governs passive stats and surveys.
    - Steam-only: non-Steam installs get nothing (judged by the cached Steam64 +
      distribution==steam fallback).
    """
    from config import APP_VERSION

    try:
        from utils.survey_client import is_reporting_enabled
        if not is_reporting_enabled():
            return {"has_survey": False, "survey_version": APP_VERSION}
    except Exception:
        return {"has_survey": False, "survey_version": APP_VERSION}

    survey = await asyncio.to_thread(_resolve_survey_for_request, APP_VERSION, _safe_locale(lang))
    if not survey:
        return {"has_survey": False, "survey_version": APP_VERSION}
    return {
        "has_survey": True,
        "survey_version": survey.get("survey_version", APP_VERSION),
        "survey": survey,
    }


@router.post("/survey/submit")
async def submit_survey(request: Request):
    """Receive the user's survey answers (or a skip) and forward them, HMAC-signed, to the remote survey server.

    Best-effort: a failed upload still returns ok=True so the frontend records the
    survey as done and never re-prompts; uploaded reflects whether the remote 200'd.
    """
    payload = await _read_json_object(request)
    validation_error = _validate_local_mutation_request(request, payload=payload)
    if validation_error is not None:
        return validation_error

    from config import APP_VERSION

    action = payload.get("action")
    if action not in ("submit", "skip"):
        action = "submit"
    # Use authoritative server APP_VERSION for survey_version, never client input, which could pollute remote version dimensions.
    # Surveys target only the current version, with no legitimate cross-version submission.
    survey_version = APP_VERSION
    answers = _sanitize_survey_answers(payload.get("answers"))

    uploaded = False
    try:
        from utils.survey_client import report_survey
        config_dir = None
        try:
            config_dir = get_config_manager().config_dir
        except Exception:
            config_dir = None
        uploaded = await asyncio.to_thread(
            report_survey, survey_version, action, answers, config_dir=config_dir
        )
    except Exception as e:
        logger.warning("survey submit forward failed: %s", e)

    return {"ok": True, "uploaded": bool(uploaded)}
