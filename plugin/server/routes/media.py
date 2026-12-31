"""Read-only HTTP adapter for temporary plugin images."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from starlette.responses import Response

from plugin.core.image_store import get_image_store


router = APIRouter(tags=["plugin-media"])


@router.get("/media/video/{token}")
async def get_temporary_video(token: str) -> Response:
    from plugin.core.video_store import get_video

    data = get_video(token)
    if data is None:
        raise HTTPException(status_code=404)
    return Response(data, media_type="video/mp4", headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",
    })


@router.get("/media/{image_id}")
async def get_temporary_image(image_id: str) -> Response:
    record = get_image_store().get(image_id)
    if record is None:
        raise HTTPException(status_code=404, detail="temporary image not found")
    return Response(
        content=record.data,
        media_type=record.mime,
        headers={"Cache-Control": "private, max-age=300"},
    )
