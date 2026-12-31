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
Pages Router

Handles HTML page rendering endpoints.

URL convention: routes declared WITHOUT trailing slash. The literal root
``@router.get("/")`` is the only legitimate trailing-slash route in the entire
codebase (it serves ``index.html``); the lint exempts it explicitly. Every
other page route uses ``@router.get('/voice_clone')``, ``@router.get('/api_key')``,
etc. See ``main_routers/characters_router.py`` docstring or
``.agent/rules/neko-guide.md`` (API URLs omit trailing slashes) for the rationale;
enforced by ``scripts/check_api_trailing_slash.py``.
"""  # noqa: DOCSTRING_CJK

import re
import time
import urllib.parse
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from utils.static_assets import STATIC_ASSET_CACHE_REVISION

from .local_access import is_direct_loopback_request
from .shared_state import get_templates
from .visit_router.local_guard import require_visit_enabled

router = APIRouter(tags=["pages"])

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_TUTORIAL_RUNTIME_ASSET_PATHS = tuple(sorted(
    path
    for pattern in ("**/*.js", "**/*.json")
    for path in (_PROJECT_ROOT / "static/tutorial").glob(pattern)
))
_CHARACTER_CARD_MANAGER_JS_PATHS = tuple(sorted(
    (_PROJECT_ROOT / "static/js/character_card_manager").glob("*.js")
))
_MODEL_MANAGER_JS_PATHS = tuple(sorted(
    (_PROJECT_ROOT / "static/js/model_manager").glob("*.js")
))
_CAT_RESOURCE_ASSET_PATHS = tuple(sorted(
    path
    for path in (_PROJECT_ROOT / "static/assets/cat-resources").rglob("*")
    if path.is_file()
))
_YUI_GUIDE_DIRECTOR_JS_PATHS = tuple(sorted(
    (_PROJECT_ROOT / "static/tutorial/yui-guide/director").glob("*.js")
))
# The theater curtain's staging stack is loaded on demand by static/theater/curtain/loader.js
# with the page's static_asset_version, so its files never appear literally in a template:
# fold them in here.
_THEATER_CURTAIN_ASSET_PATHS = tuple(sorted(
    path
    for pattern in ("**/*.js", "**/*.css", "**/*.json")
    for path in (_PROJECT_ROOT / "static/theater/curtain").glob(pattern)
))
# The Live2D face layer is loaded on demand by static/avatar/avatar-performance-stage.js
# with the same version query: fold its files in too.
_LIVE2D_FACE_ASSET_PATHS = tuple(sorted(
    (_PROJECT_ROOT / "static/live2d/face").glob("*.js")
))
_STATIC_ASSET_VERSION_TEMPLATE_PATTERN = re.compile(
    r"/static/([^\"'\s?]+)\?v=\{\{\s*static_asset_version\b"
)


def _template_static_asset_version_paths() -> tuple[Path, ...]:
    """Collect literal static files that templates serve with the version query."""
    static_root = (_PROJECT_ROOT / "static").resolve()
    paths: set[Path] = set()
    for template_path in (_PROJECT_ROOT / "templates").glob("*.html"):
        try:
            template_source = template_path.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in _STATIC_ASSET_VERSION_TEMPLATE_PATTERN.finditer(template_source):
            asset_path = (static_root / urllib.parse.unquote(match.group(1))).resolve()
            if asset_path.is_relative_to(static_root) and asset_path.is_file():
                paths.add(asset_path)
    return tuple(sorted(paths))


# App shell outputs are built into a gitignored directory. Register their
# absolute paths explicitly rather than relying on template scans (which skip
# files that do not yet exist at import time) so rebuilding refreshes versions.
_APP_SHELL_ASSET_VERSION_PATHS = (
    _PROJECT_ROOT / "static/dist/app-shell/neko-pet-shell.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-chat-shell.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-avatar-buttons-base.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-minimized-preview.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-guide-core.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-chat-sync.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-drawing-guess.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-visit-persona.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-terminal-boot.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-prompt-shared.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-agent-hud.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-crop-overlay.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-screen-inspection.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-settings-window.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/neko-storage-location.iife.js",
    _PROJECT_ROOT / "static/dist/app-shell/init.js",
)
_TEMPLATE_STATIC_ASSET_VERSION_PATHS = _template_static_asset_version_paths()
_YUI_GUIDE_ASSET_VERSION_PATHS = (
    _PROJECT_ROOT / "static/css/yui-guide.css",
    _PROJECT_ROOT / "static/css/tutorial-styles.css",
    _PROJECT_ROOT / "static/libs/driver.min.css",
    _PROJECT_ROOT / "static/libs/driver.min.js",
    _PROJECT_ROOT / "static/css/index.css",
    _PROJECT_ROOT / "static/css/window_controls.css",
    _PROJECT_ROOT / "static/js/window_controls.js",
    _PROJECT_ROOT / "static/js/theme-packages.js",
    _PROJECT_ROOT / "static/js/theme-packages-settings.js",
    *sorted(_PROJECT_ROOT.glob("static/tutorial/yui15/*.js")),
    *sorted(_PROJECT_ROOT.glob("static/tutorial/yui15/lessons/*.js")),
    *sorted(_PROJECT_ROOT.glob("static/tutorial/yui15/lessons/*.css")),
    _PROJECT_ROOT / "static/tutorial/yui15/guide.css",
    _PROJECT_ROOT / "static/tutorial/encounter-host.css",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day1-home-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day2-screen-voice-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day3-interaction-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day4-companion-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day5-personalization-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day6-agent-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/days/day7-graduation-guide.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/steps.js",
    _PROJECT_ROOT / "static/tutorial/avatar/yui-standin.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/overlay.js",
    _PROJECT_ROOT / "static/tutorial/yui-guide/page-handoff.js",
    *_YUI_GUIDE_DIRECTOR_JS_PATHS,
    _PROJECT_ROOT / "static/tutorial/avatar/yui-stage.js",
    _PROJECT_ROOT / "static/tutorial/avatar/standin-controller.js",
    _PROJECT_ROOT / "static/tutorial/core/interaction-takeover.js",
    _PROJECT_ROOT / "static/tutorial/core/seven-day-state.js",
    _PROJECT_ROOT / "static/tutorial/core/avatar-floating-boot-predictor.js",
    _PROJECT_ROOT / "static/tutorial/core/skip-controller.js",
    _PROJECT_ROOT / "static/tutorial/avatar/reload-controller.js",
    _PROJECT_ROOT / "static/tutorial/core/round-prelude-controller.js",
    _PROJECT_ROOT / "static/tutorial/core/universal-manager.js",
    _PROJECT_ROOT / "static/avatar/avatar-performance-stage.js",
    _PROJECT_ROOT / "static/avatar/avatar-runtime-host.js",
    _PROJECT_ROOT / "static/avatar/avatar-3d-ui-anchor.js",
    _PROJECT_ROOT / "static/live2d/live2d-interaction.js",
    _PROJECT_ROOT / "static/live2d/live2d-presence-motion.js",
    _PROJECT_ROOT / "static/live2d/live2d-init.js",
    _PROJECT_ROOT / "static/live2d/live2d-ui-buttons.js",
    *sorted(_PROJECT_ROOT.glob("static/vrm/*.js")),
    _PROJECT_ROOT / "static/mmd/mmd-ui-buttons.js",
    _PROJECT_ROOT / "static/mmd/mmd-init.js",
    _PROJECT_ROOT / "static/pngtuber-core.js",
    _PROJECT_ROOT / "static/social-embed.js",
    _PROJECT_ROOT / "static/i18n-i18next.js",
    _PROJECT_ROOT / "static/common_ui.js",
    _PROJECT_ROOT / "static/common-ui-hud.js",
    _PROJECT_ROOT / "static/jukebox/music_ui.js",
    _PROJECT_ROOT / "static/css/music_ui.css",
    _PROJECT_ROOT / "static/assets/music/music-cover-placeholder.png",
    _PROJECT_ROOT / "static/game/games/soccer/soccer-demo.css",
    _PROJECT_ROOT / "static/game/games/soccer/soccer-neko-adapter.js",
    _PROJECT_ROOT / "static/game/games/soccer/soccer-demo.js",
    _PROJECT_ROOT / "static/subtitle/subtitle.js",
    _PROJECT_ROOT / "static/assets/neko-idle/cat1-question-mark.png",
    _PROJECT_ROOT / "static/assets/neko-idle/cat_model_change.gif",
    _PROJECT_ROOT / "static/assets/neko-idle/chat-minimized-yarn-ball.png",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/cloud-thought-bubble.gif",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/cloud-thought-bubble-pop.gif",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/sleeping-zzz.gif",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/cat1-chat-angry.gif",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/catnip-pouch.png",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/fish-cookie.png",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/toy-mouse.png",
    _PROJECT_ROOT / "static/css/character_card_manager.css",
    _PROJECT_ROOT / "static/css/chat_sync.css",
    *_CHARACTER_CARD_MANAGER_JS_PATHS,
    _PROJECT_ROOT / "static/css/character_personality_onboarding.css",
    _PROJECT_ROOT / "static/js/character_personality_onboarding.js",
    _PROJECT_ROOT / "static/css/card_maker.css",
    _PROJECT_ROOT / "static/js/card_maker_embed_layout.js",
    _PROJECT_ROOT / "static/js/card_maker.js",
    _PROJECT_ROOT / "static/js/card_maker_embed_bootstrap.js",
    _PROJECT_ROOT / "static/libs/live2dcubismcore.min.js",
    _PROJECT_ROOT / "static/libs/live2d.min.js",
    _PROJECT_ROOT / "static/libs/pixi.min.js",
    _PROJECT_ROOT / "static/libs/index.min.js",
    _PROJECT_ROOT / "static/live2d/live2d-core.js",
    _PROJECT_ROOT / "static/live2d/live2d-emotion.js",
    _PROJECT_ROOT / "static/live2d/live2d-model.js",
    _PROJECT_ROOT / "static/js/voice_clone.js",
    _PROJECT_ROOT / "static/js/voice_identity.js",
    _PROJECT_ROOT / "static/css/voice_identity.css",
    _PROJECT_ROOT / "static/css/model_manager.css",
    *_MODEL_MANAGER_JS_PATHS,
    *_CAT_RESOURCE_ASSET_PATHS,
    _PROJECT_ROOT / "static/css/theater_selector.css",
    _PROJECT_ROOT / "static/js/theater_selector.js",
    _PROJECT_ROOT / "static/js/theater_market.js",
    _PROJECT_ROOT / "static/vrm/motion/player.js",
    *_TUTORIAL_RUNTIME_ASSET_PATHS,
    *_THEATER_CURTAIN_ASSET_PATHS,
    *_LIVE2D_FACE_ASSET_PATHS,
    *_APP_SHELL_ASSET_VERSION_PATHS,
    *_TEMPLATE_STATIC_ASSET_VERSION_PATHS,
)
_STATIC_ASSET_CACHE_TTL = 30.0
_static_asset_version_cache: tuple[float, str] = (0.0, "0")
_REACT_CHAT_ASSET_VERSION_PATHS = (
    _PROJECT_ROOT / "static/react/neko-chat/neko-chat-window.css",
    _PROJECT_ROOT / "static/react/neko-chat/neko-chat-window.iife.js",
    *_APP_SHELL_ASSET_VERSION_PATHS,
    _PROJECT_ROOT / "static/css/minimized-chat-message.css",
    _PROJECT_ROOT / "static/css/chat-yarn-ball.css",
    _PROJECT_ROOT / "static/assets/neko-idle/thought-items/cat1-chat-angry.gif",
    *sorted(_PROJECT_ROOT.glob("static/assets/avatar-tools/**/*.png")),
    *sorted(_PROJECT_ROOT.glob("static/sounds/avatar-tools/**/*.mp3")),
)
_REACT_CHAT_ASSET_CACHE_TTL = 30.0
_react_chat_asset_version_cache: tuple[float, str] = (0.0, "0")
# Air basketball gets its own version, like React Chat, so editing one of its
# files (including artwork) does not bump the site-wide static_asset_version.
# The whole directory counts: modules load siblings via import() and artwork
# from JS, which the template scan cannot see.
_AIR_BASKETBALL_ASSET_VERSION_PATHS = tuple(sorted(
    path for path in (_PROJECT_ROOT / "static/game/games/air_basketball").rglob("*") if path.is_file()
))
_AIR_BASKETBALL_ASSET_CACHE_TTL = 30.0
_air_basketball_asset_version_cache: tuple[float, str] = (0.0, "0")


def _vrm_defaults_ctx() -> dict:
    """Return VRM lighting defaults for Jinja2 templates to inject into <script>."""
    from config import DEFAULT_VRM_LIGHTING
    return {"vrm_defaults": dict(DEFAULT_VRM_LIGHTING)}


def _static_assets_ctx() -> dict:
    """Return the unified cache version for template static assets."""
    from config import APP_VERSION

    global _static_asset_version_cache
    now = time.monotonic()
    cached_at, cached_version = _static_asset_version_cache
    if now - cached_at >= _STATIC_ASSET_CACHE_TTL:
        latest_mtime = _latest_asset_mtime(_YUI_GUIDE_ASSET_VERSION_PATHS)
        cached_version = f"{APP_VERSION}-{STATIC_ASSET_CACHE_REVISION}-{latest_mtime}"
        _static_asset_version_cache = (now, cached_version)

    return {"static_asset_version": cached_version}


def _latest_asset_mtime(paths) -> int:
    latest_mtime = 0
    for path in paths:
        try:
            latest_mtime = max(latest_mtime, int(path.stat().st_mtime))
        except OSError:
            continue
    return latest_mtime


def _react_chat_assets_ctx() -> dict:
    """Return the unified cache version for React Chat static assets."""
    global _react_chat_asset_version_cache
    now = time.monotonic()
    cached_at, cached_version = _react_chat_asset_version_cache
    if now - cached_at < _REACT_CHAT_ASSET_CACHE_TTL:
        return {"react_chat_asset_version": cached_version}

    latest_mtime = _latest_asset_mtime(_REACT_CHAT_ASSET_VERSION_PATHS)
    version = f"{STATIC_ASSET_CACHE_REVISION}-{latest_mtime}"
    _react_chat_asset_version_cache = (now, version)
    return {"react_chat_asset_version": version}


def _air_basketball_assets_ctx() -> dict:
    """Return the cache version for air basketball's own modules, styles and artwork."""
    global _air_basketball_asset_version_cache
    now = time.monotonic()
    cached_at, cached_version = _air_basketball_asset_version_cache
    if now - cached_at < _AIR_BASKETBALL_ASSET_CACHE_TTL:
        return {"air_basketball_asset_version": cached_version}

    latest_mtime = _latest_asset_mtime(_AIR_BASKETBALL_ASSET_VERSION_PATHS)
    version = f"{STATIC_ASSET_CACHE_REVISION}-{latest_mtime}"
    _air_basketball_asset_version_cache = (now, version)
    return {"air_basketball_asset_version": version}


# Prevent cross-site clickjacking of interactive chat-surface pages (which expose
# local CSRF-bearing toolbar and plugin controls).
_CHAT_PAGE_FRAME_HEADERS = {
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": "frame-ancestors 'self'",
}


def _tutorial_encounter_available() -> bool:
    """Check the optional rehearsal without probing the server from each renderer."""
    return (_PROJECT_ROOT / "static/tutorial/encounter/stage.html").is_file()


@router.get("/", response_class=HTMLResponse)
async def get_default_index(request: Request):
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/index.html", {
        "request": request,
        "tutorial_encounter": _tutorial_encounter_available(),
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    }, headers=_CHAT_PAGE_FRAME_HEADERS)


def _render_model_manager(request: Request):
    """Internal implementation for rendering the model manager page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/model_manager.html", {
        "request": request,
        # Enable the manual importer only where its API's direct-local policy
        # applies. Both manager URLs share this context; remote managers retain
        # their existing controls without exposing an unusable local importer.
        "model_workshop_enabled": is_direct_loopback_request(request),
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
    })


@router.get("/l2d", response_class=HTMLResponse)
async def get_l2d_manager(request: Request):
    """Render the model manager page (legacy route compatibility)."""
    return _render_model_manager(request)


@router.get("/model_manager", response_class=HTMLResponse)
async def get_model_manager(request: Request):
    """Render the model manager page."""
    return _render_model_manager(request)


@router.get("/theater", response_class=HTMLResponse)
async def get_theater(request: Request):
    """Render the single Numeric v2 story-selection page."""  # noqa: DOCSTRING_CJK
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/theater.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/live2d_parameter_editor", response_class=HTMLResponse)
async def live2d_parameter_editor(request: Request):
    """Live2D parameter editor page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/live2d_parameter_editor.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/soccer_demo", response_class=HTMLResponse)
async def soccer_demo(request: Request):
    """Soccer MVP demo (VRM + L2D avatars)"""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/soccer_demo.html", {
        "request": request,
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
    })


@router.get("/watch_together", response_class=HTMLResponse)
async def watch_together(request: Request):
    return get_templates().TemplateResponse(request, "templates/watch_together.html", {
        "request": request, **_static_assets_ctx(),
    })


@router.get("/badminton_demo", response_class=HTMLResponse)
async def badminton_demo(request: Request):
    """Badminton challenge mini-game."""
    from main_logic.role_runtime import settings

    templates = get_templates()
    return templates.TemplateResponse(request, "templates/badminton_demo.html", {
        "request": request,
        "role_runtime_enabled": settings.enabled(),
        **_static_assets_ctx(),
    })


@router.get("/air_basketball", response_class=HTMLResponse)
async def air_basketball(request: Request):
    """Air basketball shooting mini-game."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/air_basketball.html", {
        "request": request,
        **_static_assets_ctx(),
        **_air_basketball_assets_ctx(),
    })


@router.get("/drawing_guess_demo", response_class=HTMLResponse)
async def drawing_guess_demo(request: Request):
    """Drawing Guess companion mini-game."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/drawing_guess.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/live2d_emotion_manager", response_class=HTMLResponse)
async def live2d_emotion_manager(request: Request):
    """Live2D emotion mapping manager page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/live2d_emotion_manager.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/vrm_emotion_manager", response_class=HTMLResponse)
async def vrm_emotion_manager(request: Request):
    """VRM emotion mapping manager page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/vrm_emotion_manager.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/mmd_emotion_manager", response_class=HTMLResponse)
async def mmd_emotion_manager(request: Request):
    """MMD emotion mapping manager page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/mmd_emotion_manager.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get('/voice_clone', response_class=HTMLResponse)
async def voice_clone_page(request: Request):
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/voice_clone.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/api_key", response_class=HTMLResponse)
async def api_key_settings(request: Request):
    """API key settings page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/api_key_settings.html", {
        "request": request,
        **_static_assets_ctx(),
    })


# Marker header the desktop shell checks before loading the settings page
# (lanlan_frd src/main/settings/settings-web-bridge.js, SETTINGS_WEB_PAGE_HEADER/MARKER).
SETTINGS_WINDOW_PAGE_HEADER = "X-Neko-Page"
SETTINGS_WINDOW_PAGE_MARKER = "settings-window"


@router.get("/settings_window", response_class=HTMLResponse)
async def settings_window_page(request: Request):
    """Standalone settings window.

    The desktop shell's settings window loads this page and hands it a bridge
    (window.nekoDesktopSettings) through an isolated preload; the shell checks
    that every request comes from this exact path on the backend origin it
    opened. In a plain browser there is no bridge and the page returns to "/".

    The response carries ``X-Neko-Page: settings-window``. Before loading, the
    shell sends one GET and loads the page only on a 200 with that header:
    a backend without this route answers the same path through the
    ``/{lanlan_name}`` fallback with a 200 main page, so the status code alone
    cannot tell them apart. This route must stay registered before that
    fallback.
    """
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/settings_window.html", {
        "request": request,
        **_static_assets_ctx(),
    }, headers={SETTINGS_WINDOW_PAGE_HEADER: SETTINGS_WINDOW_PAGE_MARKER})


@router.get("/voice_identity", response_class=HTMLResponse)
async def voice_identity_settings(request: Request):
    """Owner voice identity enrollment page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/voice_identity.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get('/chara_manager')
async def chara_manager_redirect(request: Request):
    url = "/character_card_manager"
    if request.query_params:
        url += "?" + str(request.query_params)
    return RedirectResponse(url=url, status_code=307)


@router.get('/character_card_manager', response_class=HTMLResponse)
async def character_card_manager_page(request: Request, lanlan_name: str = ""):
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/character_card_manager.html", {
        "request": request,
        "lanlan_name": lanlan_name,
        **_static_assets_ctx(),
    })


@router.get('/visit_persona', response_class=HTMLResponse)
async def visit_persona_page(request: Request):
    """Standalone N.E.K.O tool window for reviewing the visit persona."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/visit_persona.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get('/cloudsave_manager', response_class=HTMLResponse)
async def cloudsave_manager_page(request: Request, lanlan_name: str = ""):
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/cloudsave_manager.html", {
        "request": request,
        "lanlan_name": lanlan_name,
        **_static_assets_ctx(),
    })


@router.get('/memory_browser', response_class=HTMLResponse)
async def memory_browser(request: Request):
    templates = get_templates()
    return templates.TemplateResponse(request, 'templates/memory_browser.html', {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get('/cookies_login', response_class=HTMLResponse)
async def cookies_login_page(request: Request):
    """Media credential acquisition page."""
    templates = get_templates()
    return templates.TemplateResponse(request, 'templates/cookies_login.html', {
        "request": request,
        **_static_assets_ctx(),
    })



@router.get("/chat", response_class=HTMLResponse)
async def get_chat_page(request: Request):
    """Standalone chat window page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/chat.html", {
        "request": request,
        "initial_chat_surface_mode": "compact",
        "initial_chat_host_kind": "compact",
        "tutorial_encounter": _tutorial_encounter_available(),
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    }, headers=_CHAT_PAGE_FRAME_HEADERS)


@router.get("/social_hub", response_class=HTMLResponse)
async def get_social_hub_page(request: Request):
    """Standalone mutual-friend visit panel for the desktop floating window."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/social_hub.html", {
        "request": request,
        **_static_assets_ctx(),
    })


# Behind the same NEKO_VISIT_ENABLED release switch as the transport WebSocket: 404 while visits are off
@router.get("/visit/transport", response_class=HTMLResponse, dependencies=[Depends(require_visit_enabled)])
async def get_visit_transport_page(request: Request):
    """Same-origin transport iframe of a visit (vendor SDK, frame packing, peer layer)."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/visit_transport.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/chat_full", response_class=HTMLResponse)
async def get_chat_full_page(request: Request):
    """Web-only full chat window page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/chat.html", {
        "request": request,
        "initial_chat_surface_mode": "full",
        "initial_chat_host_kind": "full",
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    }, headers=_CHAT_PAGE_FRAME_HEADERS)


@router.get("/avatar_tool_editor", response_class=HTMLResponse)
async def get_avatar_tool_editor_page(request: Request):
    """Dedicated custom avatar-tool editor management page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/avatar_tool_editor.html", {
        "request": request,
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    })


@router.get("/web_chat_compact", response_class=HTMLResponse)
async def get_web_chat_compact_page(request: Request):
    """Open the home page with React Chat initialized in compact mode."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/index.html", {
        "request": request,
        "initial_chat_surface_mode": "compact",
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    }, headers=_CHAT_PAGE_FRAME_HEADERS)


@router.get("/subtitle", response_class=HTMLResponse)
async def get_subtitle_page(request: Request):
    """Standalone subtitle window page."""
    templates = get_templates()
    # 字幕窗同样加载主题工坊的加载器，必须拿到 ?v= 指纹：缺了版本号时加载器读不到
    # 样式表哈希，会每 15s 重新下一遍 158KB 的 CSS（字幕窗常驻，代价最明显）。
    return templates.TemplateResponse(request, "templates/subtitle.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/agenthud", response_class=HTMLResponse)
async def get_agenthud_page(request: Request):
    """Standalone AgentHUD window page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/agenthud.html", {
        "request": request,
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    })


@router.get("/card_maker", response_class=HTMLResponse)
async def get_card_maker_page(request: Request):
    """Card-face maker page (loads the model standalone with adjustable composition)."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/card_maker.html", {
        "request": request,
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
    })


@router.get("/emote_maker", response_class=HTMLResponse)
async def get_emote_maker_page(request: Request):
    """Preset-based emote maker page."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/emote_maker.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/jukebox", response_class=HTMLResponse)
async def get_jukebox_page(request: Request):
    """Standalone jukebox window page (loaded by Electron)."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/jukebox.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/jukebox/manager", response_class=HTMLResponse)
async def get_jukebox_manager_page(request: Request):
    """Standalone jukebox manager window page (opened from the jukebox)."""
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/jukebox_manager.html", {
        "request": request,
        **_static_assets_ctx(),
    })


@router.get("/toast", response_class=HTMLResponse)
async def get_toast_page(request: Request):
    """Standalone toast notification window page (loaded by Electron)."""
    templates = get_templates()
    # 同上：toast 窗是常驻窗口，缺 ?v= 指纹会让加载器反复整包下载 CSS。
    return templates.TemplateResponse(request, "templates/toast.html", {
        "request": request,
        **_static_assets_ctx(),
    })



@router.get("/{lanlan_name}", response_class=HTMLResponse)
async def get_index(request: Request, lanlan_name: str):
    # Extract lanlan_name from the URL; frontend retrieves configuration through the API.
    templates = get_templates()
    return templates.TemplateResponse(request, "templates/index.html", {
        "request": request,
        **_vrm_defaults_ctx(),
        **_static_assets_ctx(),
        **_react_chat_assets_ctx(),
    }, headers=_CHAT_PAGE_FRAME_HEADERS)
