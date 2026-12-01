"""Host boundary for SDK appearance providers."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from main_routers.config_router._shared import check_config_mutation_request
from main_routers.cookies_login_router import verify_local_access
from plugin.sdk.plugin.appearance import (
    LEASE_SECONDS, MAX_REPORT_BYTES, MAX_SNAPSHOT_BYTES, RENDERER_SCRIPT, RENDERER_STYLE,
    atomic_bytes, publication_root,
)
from plugin.sdk.shared.core.base_runtime import resolve_plugin_data_dir

router = APIRouter(prefix="/api/appearance", tags=["appearance-sdk"])
# The first provider implements the chat appearance protocol. Renderer digests
# change only when a reviewed host revision accepts a new renderer.
PROVIDER = "neko_theme_studio"
RENDERERS = {
    RENDERER_SCRIPT: ("application/javascript", "f156bdfb334b5f6ef147c4d9a4e4f1a6cc5a624caf2b227f0af5aa13c900d49f"),
    RENDERER_STYLE: ("text/css", "2f3f2300cac27d897f366c6477f029f1ed6828fba45aea64af350c9b86848e6c"),
}
_BACKGROUND = re.compile(r"[a-z0-9]{8,32}\.(png|jpg|jpeg|webp|gif)")
_NATIVE = b'{"schema":1,"enabled":false,"vars":{},"dark_vars":{}}'
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _read_file(root: Path, name: str, limit: int) -> bytes:
    path = root / name
    if path.resolve().parent != root.resolve():
        raise OSError("Appearance path escapes its data directory")
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("Appearance resource exceeds its size limit")
    return content


def _active_root() -> Path | None:
    root = publication_root(PROVIDER)
    try:
        lease = root / "lease"
        if lease.is_symlink() or root.is_symlink() or root.parent.is_symlink():
            return None
        age = time.time() - lease.stat().st_mtime
    except OSError:
        return None
    return root if -1 <= age <= LEASE_SECONDS else None


def _renderer(root: Path, name: str) -> bytes:
    data = _read_file(root, name, 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != RENDERERS[name][1]:
        raise ValueError("Appearance renderer digest is not approved")
    return data


@router.get("/renderer")
def renderer_manifest() -> Response:
    root = _active_root()
    if root is None:
        return Response(status_code=204, headers=_NO_STORE)
    try:
        for name in RENDERERS:
            _renderer(root, name)
    except (OSError, ValueError):
        return Response(status_code=204, headers=_NO_STORE)
    return Response(status_code=200, headers={**_NO_STORE, "X-Neko-Appearance-Version": "1"})


@router.get("/renderer/{name}")
def renderer_asset(name: str) -> Response:
    root = _active_root()
    if name not in RENDERERS or root is None:
        raise HTTPException(status_code=404)
    try:
        data = _renderer(root, name)
    except (OSError, ValueError):
        raise HTTPException(status_code=404) from None
    return Response(data, media_type=RENDERERS[name][0], headers=_NO_STORE)


@router.get("/theme.json")
def appearance_snapshot(request: Request) -> Response:
    root = _active_root()
    try:
        data = _read_file(root, "snapshot.json", MAX_SNAPSHOT_BYTES) if root else _NATIVE
        if root is not None:
            payload = json.loads(data)
            if not isinstance(payload, dict) or payload.get("schema") != 1:
                data = _NATIVE
    except (OSError, ValueError):
        data = _NATIVE
    etag = '"' + hashlib.sha256(data).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"}
    tags = request.headers.get("if-none-match", "").split(",")
    if any(tag.strip().removeprefix("W/") == etag for tag in tags):
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="application/json", headers=headers)


@router.get("/backgrounds/{name}")
def appearance_background(name: str) -> Response:
    match = _BACKGROUND.fullmatch(name)
    if not match or _active_root() is None:
        raise HTTPException(status_code=404)
    data_dir = resolve_plugin_data_dir(SimpleNamespace(plugin_id=PROVIDER))
    directory = data_dir / "backgrounds"
    try:
        if directory.is_symlink() or data_dir.is_symlink() or data_dir.parent.is_symlink():
            raise OSError("Appearance data directory is a link")
        data = _read_file(directory, name, 4 * 1024 * 1024)
    except (OSError, ValueError):
        raise HTTPException(status_code=404) from None
    media_type = "image/" + match[1].replace("jpg", "jpeg")
    return Response(data, media_type=media_type, headers=_NO_STORE)


@router.post("/run/loader_report", dependencies=[Depends(verify_local_access)])
async def appearance_report(request: Request) -> Response:
    rejection = check_config_mutation_request(request)
    if rejection is not None:
        return rejection
    root = await run_in_threadpool(_active_root)
    if root is None:
        return Response(status_code=204)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_REPORT_BYTES:
            raise HTTPException(status_code=413)
        data.extend(chunk)
    try:
        report = json.loads(data)["report"]
        if not isinstance(report, dict):
            raise ValueError("Invalid appearance report")
        await run_in_threadpool(atomic_bytes, root / "last-report.json", json.dumps(report).encode())
    except (ValueError, TypeError, KeyError):
        raise HTTPException(status_code=400) from None
    except OSError:
        return Response(status_code=204)
    return Response(status_code=204)
