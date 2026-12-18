"""Shared MIME registration, cache versions, and built-in asset aliases.

HTTP apps register the standard stylesheet MIME type before serving assets.
Built-in pages use the cache revision to request a new URL when response
metadata changes without a file change.

The built-in cat media used to live flat under ``static/assets/neko-idle/``.
They now live in the ``static/assets/cat-resources/`` registry tree, and the
old copies were removed so packaged builds ship one physical copy. Earlier
releases documented the old absolute URLs (for example in the PNGTuber sample
model), so saved model and character configs may still reference them. The
``/static`` mounts resolve those old paths onto the new files in place instead
of answering 404.
"""
from __future__ import annotations

import mimetypes

# Windows' system MIME registry does not consistently know animated WebP.
# StaticFiles delegates Content-Type detection to this table, so register the
# standard type explicitly for both canonical and aliased cat asset URLs.
mimetypes.add_type("image/webp", ".webp")

# Include this revision in asset URLs when response metadata changes without a
# file change. Revision 2 replaces cached stylesheets served with the wrong MIME type.
STATIC_ASSET_CACHE_REVISION = 2


def register_stylesheet_mime_type() -> None:
    """Override a host MIME mapping such as Windows' application/x-css."""
    mimetypes.add_type("text/css", ".css")


_CAT_APPEARANCE = "assets/cat-resources/appearance/dev_neko"
_CAT_VOICE = "assets/cat-resources/voice/dev_neko"

# Old -> new paths, relative to static/ with POSIX separators. Register only files actually removed.
LEGACY_STATIC_ASSET_ALIASES: dict[str, str] = {
    f"{_CAT_APPEARANCE}/idle/cat-idle-cat1.gif": f"{_CAT_APPEARANCE}/idle/cat-idle-cat1.webp",
    f"{_CAT_APPEARANCE}/idle/cat-idle-cat2.gif": f"{_CAT_APPEARANCE}/idle/cat-idle-cat2.webp",
    f"{_CAT_APPEARANCE}/idle/cat-idle-cat3.gif": f"{_CAT_APPEARANCE}/idle/cat-idle-cat3.webp",
    f"{_CAT_APPEARANCE}/click/cat-idle-cat1-click.gif": f"{_CAT_APPEARANCE}/click/cat-idle-cat1-click.webp",
    f"{_CAT_APPEARANCE}/click/cat-idle-cat2-click.gif": f"{_CAT_APPEARANCE}/click/cat-idle-cat2-click.webp",
    f"{_CAT_APPEARANCE}/click/cat-idle-cat3-click.gif": f"{_CAT_APPEARANCE}/click/cat-idle-cat3-click.webp",
    f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-1.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-1.webp",
    f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-2.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-2.webp",
    f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-3.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-3.webp",
    f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-4.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-4.webp",
    f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-5.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-5.webp",
    f"{_CAT_APPEARANCE}/action/cat-idle-cat1-eat.gif": f"{_CAT_APPEARANCE}/action/cat-idle-cat1-eat.webp",
    f"{_CAT_APPEARANCE}/action/cat-idle-cat-play-1.gif": f"{_CAT_APPEARANCE}/action/cat-idle-cat-play-1.webp",
    "assets/neko-idle/cat-idle-cat1.gif": f"{_CAT_APPEARANCE}/idle/cat-idle-cat1.webp",
    "assets/neko-idle/cat-idle-cat2.gif": f"{_CAT_APPEARANCE}/idle/cat-idle-cat2.webp",
    "assets/neko-idle/cat-idle-cat3.gif": f"{_CAT_APPEARANCE}/idle/cat-idle-cat3.webp",
    "assets/neko-idle/cat-idle-cat1-click.gif": f"{_CAT_APPEARANCE}/click/cat-idle-cat1-click.webp",
    "assets/neko-idle/cat-idle-cat2-click.gif": f"{_CAT_APPEARANCE}/click/cat-idle-cat2-click.webp",
    "assets/neko-idle/cat-idle-cat3-click.gif": f"{_CAT_APPEARANCE}/click/cat-idle-cat3-click.webp",
    "assets/neko-idle/cat-idle-cat-move-1.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-1.webp",
    "assets/neko-idle/cat-idle-cat-move-2.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-2.webp",
    "assets/neko-idle/cat-idle-cat-move-3.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-3.webp",
    "assets/neko-idle/cat-idle-cat-move-4.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-4.webp",
    "assets/neko-idle/cat-idle-cat-move-5.gif": f"{_CAT_APPEARANCE}/drag/cat-idle-cat-move-5.webp",
    "assets/neko-idle/cat-idle-cat4-1.gif": f"{_CAT_APPEARANCE}/movement/cat-idle-cat4-1.gif",
    "assets/neko-idle/cat-idle-cat4-2.gif": f"{_CAT_APPEARANCE}/movement/cat-idle-cat4-2.gif",
    "assets/neko-idle/cat-idle-cat4-3.gif": f"{_CAT_APPEARANCE}/movement/cat-idle-cat4-3.gif",
    "assets/neko-idle/cat-idle-cat1-eat.gif": f"{_CAT_APPEARANCE}/action/cat-idle-cat1-eat.webp",
    "assets/neko-idle/cat-idle-cat-play-1.gif": f"{_CAT_APPEARANCE}/action/cat-idle-cat-play-1.webp",
    "assets/neko-idle/cat1-voice1.mp3": f"{_CAT_VOICE}/ambient/cat1-voice1.mp3",
    "assets/neko-idle/cat1-voice2.mp3": f"{_CAT_VOICE}/ambient/cat1-voice2.mp3",
    "assets/neko-idle/cat1-voice3.mp3": f"{_CAT_VOICE}/ambient/cat1-voice3.mp3",
    "assets/neko-idle/cat1-voice-click.mp3": f"{_CAT_VOICE}/interaction/cat1-voice-click.mp3",
    "assets/neko-idle/cat1-voice-funny.mp3": f"{_CAT_VOICE}/interaction/cat1-voice-funny.mp3",
    "assets/neko-idle/cat1-voice-chat-angry.mp3": f"{_CAT_VOICE}/interaction/cat1-voice-chat-angry.mp3",
    "assets/neko-idle/cat1-voice-eat.mp3": f"{_CAT_VOICE}/action/cat1-voice-eat.mp3",
    "assets/neko-idle/cat2-sleep1.mp3": f"{_CAT_VOICE}/sleep/cat2-sleep1.mp3",
    "assets/neko-idle/cat2-sleep2.mp3": f"{_CAT_VOICE}/sleep/cat2-sleep2.mp3",
    "assets/neko-idle/cat3-sleep1.mp3": f"{_CAT_VOICE}/sleep/cat3-sleep1.mp3",
    "assets/neko-idle/cat3-sleep2.mp3": f"{_CAT_VOICE}/sleep/cat3-sleep2.mp3",
}


# Unlike the checked-in cat resources, these assets are built by app-shell.
# Older desktop overlays load crop as a classic script. A cached WebSocket
# handler may also request its inspection module after a frontend upgrade.
LEGACY_APP_SHELL_ALIASES: dict[str, str] = {
    "app/app-crop.js": "dist/app-shell/neko-crop-overlay.iife.js",
    "app/app-screen-inspection.js": "dist/app-shell/neko-screen-inspection.js",
}


def resolve_legacy_static_asset_path(path: str) -> str:
    """Return the current path for a retired ``static/`` asset path.

    ``path`` is the mount-relative path Starlette hands to ``get_response``
    (OS separators on Windows). Unknown paths are returned unchanged.
    """
    key = str(path).replace("\\", "/")
    return LEGACY_STATIC_ASSET_ALIASES.get(key) or LEGACY_APP_SHELL_ALIASES.get(key, path)


class BuiltinStaticFilesMixin:
    """Serve built-in assets with legacy URL support.

    Only mix this into the mount that serves the repository ``static/`` root.
    """

    async def get_response(self, path, scope):
        return await super().get_response(resolve_legacy_static_asset_path(path), scope)
