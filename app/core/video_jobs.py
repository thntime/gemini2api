"""In-memory Gemini Web video jobs.

The OpenAI Videos API is asynchronous: create returns a job, the client polls
it and then downloads the MP4. Jobs live in memory and are lost on restart,
matching the reference gemini-web-to-api behavior.
"""
import asyncio
import time
import uuid
from collections import OrderedDict

VIDEO_JOB_TTL_SECONDS = 3600
VIDEO_JOB_MAX = 20


def _public(job: dict) -> dict:
    return {key: value for key, value in job.items() if not key.startswith("_")}


class VideoJobStore:
    def __init__(self) -> None:
        self._jobs: "OrderedDict[str, dict]" = OrderedDict()
        self._lock = asyncio.Lock()
        self._running = False
        self._tasks: set[asyncio.Task] = set()

    async def create_if_idle(
        self,
        prompt: str,
        model: str,
        size: str,
        seconds: str,
    ) -> dict | None:
        async with self._lock:
            self._prune_locked()
            if self._running:
                return None
            self._running = True
            now = int(time.time())
            job_id = "video_" + uuid.uuid4().hex
            job = {
                "id": job_id,
                "object": "video",
                "model": model,
                "status": "queued",
                "progress": 0,
                "created_at": now,
                "completed_at": None,
                "expires_at": now + VIDEO_JOB_TTL_SECONDS,
                "prompt": prompt,
                "seconds": seconds,
                "size": size,
                "error": None,
                "content_url": f"/v1/videos/{job_id}/content",
                "conversation_id": None,
            }
            self._jobs[job_id] = job
            self._trim_locked()
            return _public(job)

    async def mark_running(self, job_id: str) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["status"] = "in_progress"
                job["progress"] = 50

    async def complete(
        self,
        job_id: str,
        data: bytes,
        mime: str,
        width: int | None,
        height: int | None,
        duration: float,
        conversation_id: str,
    ) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job["status"] = "completed"
            job["progress"] = 100
            job["completed_at"] = int(time.time())
            job["conversation_id"] = conversation_id or None
            if width:
                job["width"] = int(width)
            if height:
                job["height"] = int(height)
            if duration:
                job["seconds"] = str(round(float(duration), 3))
            job["_data"] = data
            job["_mime"] = mime or "video/mp4"

    async def adopt(
        self,
        data: bytes,
        mime: str,
        width: int | None = None,
        height: int | None = None,
        duration: float = 0.0,
        conversation_id: str = "",
        prompt: str = "",
        model: str = "",
        size: str = "",
    ) -> dict:
        """把已经生成好的视频直接登记成一个已完成任务，返回对外结构。

        为什么不能走 create_if_idle：那条路有「同一时间只跑一个视频任务」的闸门
        （_running），而 chat 流式路径里的视频在上游早就生成完了，这里只是需要一个
        本服务可下载的地址。借用那道闸门会把一次普通聊天算成占用视频槽位。
        """
        async with self._lock:
            self._prune_locked()
            now = int(time.time())
            job_id = "video_" + uuid.uuid4().hex
            job = {
                "id": job_id,
                "object": "video",
                "model": model or "gemini-auto",
                "status": "completed",
                "progress": 100,
                "created_at": now,
                "completed_at": now,
                "expires_at": now + VIDEO_JOB_TTL_SECONDS,
                "prompt": prompt,
                "seconds": str(round(float(duration), 3)) if duration else "",
                "size": size,
                "error": None,
                "content_url": f"/v1/videos/{job_id}/content",
                "conversation_id": conversation_id or None,
                "_data": data,
                "_mime": mime or "video/mp4",
            }
            if width:
                job["width"] = int(width)
            if height:
                job["height"] = int(height)
            self._jobs[job_id] = job
            self._trim_locked()
            return _public(job)

    async def fail(self, job_id: str, code: str, message: str) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job["status"] = "failed"
            job["progress"] = 100
            job["completed_at"] = int(time.time())
            job["error"] = {"code": code or "upstream_error", "message": message or "video generation failed"}

    async def release(self) -> None:
        async with self._lock:
            self._running = False

    async def get(self, job_id: str) -> dict | None:
        async with self._lock:
            self._prune_locked()
            job = self._jobs.get(job_id)
            return _public(job) if job is not None else None

    async def content(self, job_id: str) -> tuple[bytes, str] | None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.get("status") != "completed":
                return None
            data = job.get("_data")
            if not isinstance(data, (bytes, bytearray)):
                return None
            return bytes(data), str(job.get("_mime") or "video/mp4")

    async def list(self) -> list[dict]:
        async with self._lock:
            self._prune_locked()
            return [_public(job) for job in reversed(self._jobs.values())]

    async def delete(self, job_id: str) -> bool:
        async with self._lock:
            job = self._jobs.pop(job_id, None)
            return job is not None

    def track(self, task: asyncio.Task) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _prune_locked(self) -> None:
        now = int(time.time())
        for job_id in [key for key, job in self._jobs.items() if job.get("expires_at", 0) <= now]:
            self._jobs.pop(job_id, None)

    def _trim_locked(self) -> None:
        while len(self._jobs) > VIDEO_JOB_MAX:
            for job_id, job in self._jobs.items():
                if job.get("status") != "in_progress":
                    self._jobs.pop(job_id, None)
                    break
            else:
                self._jobs.popitem(last=False)


video_jobs = VideoJobStore()
