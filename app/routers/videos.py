"""OpenAI-compatible Gemini Web video endpoints.

This is the /v1/videos API used by OpenAI SDKs and New API's openai_video
protocol. Gemini Web generates the video asynchronously; the job is polled and
the MP4 is served from /v1/videos/{id}/content.
"""
import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.core.account_pool import account_pool as gemini_client
from app.core.gemini_client import (
    VIDEO_ASPECT_LANDSCAPE,
    VIDEO_ASPECT_PORTRAIT,
    VideoGenerationError,
)
from app.core.video_jobs import video_jobs

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Videos"])


class VideoCreateRequest(BaseModel):
    prompt: str
    model: str | None = "gemini-auto"
    size: str | None = None
    aspect_ratio: str | None = None
    seconds: str | int | None = None


def _video_size(request: VideoCreateRequest) -> str:
    if request.size in ("1280x720", "720x1280"):
        return request.size
    if request.aspect_ratio == "9:16":
        return "720x1280"
    return "1280x720"


def _video_aspect(size: str) -> int:
    return VIDEO_ASPECT_PORTRAIT if size == "720x1280" else VIDEO_ASPECT_LANDSCAPE


async def _run_video(job_id: str, prompt: str, model: str, aspect: int) -> None:
    try:
        await video_jobs.mark_running(job_id)
        result = await gemini_client.generate_video(prompt, model, aspect)
        await video_jobs.complete(
            job_id,
            result["data"],
            result.get("mime") or "video/mp4",
            result.get("width"),
            result.get("height"),
            result.get("duration") or 0,
            result.get("conversation_id") or "",
        )
    except VideoGenerationError as e:
        await video_jobs.fail(job_id, e.code, e.message)
    except Exception as e:
        logger.warning("Video generation failed: %s", e)
        await video_jobs.fail(job_id, "upstream_error", str(e))
    finally:
        await video_jobs.release()


@router.post("/videos")
async def create_video(req: VideoCreateRequest, request: Request):
    prompt = (req.prompt or "").strip()
    if not prompt:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "prompt is required", "type": "invalid_request_error"}},
        )
    size = _video_size(req)
    seconds = str(req.seconds or "10")
    model = (req.model or "gemini-auto").strip() or "gemini-auto"
    job = await video_jobs.create_if_idle(prompt, model, size, seconds)
    if job is None:
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "message": "another video job is running",
                    "type": "rate_limit_error",
                    "code": "video_busy",
                }
            },
        )
    task = asyncio.create_task(_run_video(job["id"], prompt, model, _video_aspect(size)))
    video_jobs.track(task)
    return job


@router.get("/videos")
async def list_videos():
    return {"object": "list", "data": await video_jobs.list()}


@router.get("/videos/{video_id}")
async def get_video(video_id: str):
    job = await video_jobs.get(video_id)
    if job is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": "video not found", "type": "not_found_error"}},
        )
    return job


@router.get("/videos/{video_id}/content")
async def get_video_content(video_id: str):
    job = await video_jobs.get(video_id)
    if job is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": "video not found", "type": "not_found_error"}},
        )
    content = await video_jobs.content(video_id)
    if content is None:
        return JSONResponse(
            status_code=409,
            content={"error": {"message": "video is not ready", "type": "invalid_request_error"}},
        )
    data, mime = content
    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{video_id}.mp4"'},
    )


@router.delete("/videos/{video_id}")
async def delete_video(video_id: str):
    if not await video_jobs.delete(video_id):
        return JSONResponse(
            status_code=404,
            content={"error": {"message": "video not found", "type": "not_found_error"}},
        )
    return {"id": video_id, "object": "video.deleted", "deleted": True}
