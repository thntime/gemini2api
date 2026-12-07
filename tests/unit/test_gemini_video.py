"""Gemini Web video generation: wire parsing, payload shape and job store."""
import asyncio
import json
import os
import time

from app.core.gemini_client import (
    _classify_video_reply,
    GEMINI_MODELS,
    GeminiWebClient,
    VIDEO_ASPECT_LANDSCAPE,
    VIDEO_ASPECT_PORTRAIT,
    _build_model_header_video,
    _extract_generated_videos,
    _parse_video_item,
    _video_conversation_id,
)
from app.core.video_jobs import VideoJobStore
from app.routers import videos

API_KEY = os.environ.get("API_KEY", "sk-test-key")
VIDEO_URL = "https://contribution.usercontent.google.com/download?c=test&filename=video.mp4"
THUMB_URL = "https://lh3.googleusercontent.com/gg/test-thumbnail"
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"


def _candidate(text: str, with_video: bool) -> list:
    candidate = [None] * 13
    candidate[0] = "rc_test"
    candidate[1] = [text]
    candidate[8] = [2.0]
    candidate[9] = "en"
    if with_video:
        item = [
            None, 2.0, "video.mp4", None, None, "$token", None,
            [THUMB_URL, VIDEO_URL, THUMB_URL + "=mm,22,18"],
            2.0, [[1790299368.0, 667185666.0]], None, "video/mp4",
            None, None, None, None, None,
            [[9.0, 999999000.0], 1280.0, 720.0],
            None, None, None, None, None, None, 4657944.0,
        ]
        prompt = ["A cat", None, [None, None, "models/omni"]]
        card = [[[[item], prompt]]]
        candidate[12] = [{"8": [], "60": card}]
    else:
        candidate[12] = [{"8": []}]
    return candidate


def _conversation_body(text: str, with_video: bool) -> str:
    turn = [
        ["c_test", "r_test"], None,
        [["A cat"], 2.0],
        [[_candidate(text, with_video)]],
    ]
    payload = json.dumps([[turn]])
    record = json.dumps([["wrb.fr", "hNvQHb", payload, None, None, None, "generic"]])
    return ")]}'\n\n123\n" + record + "\n"


def test_extract_generated_videos_from_sparse_card():
    videos = _extract_generated_videos(_candidate("Your video is ready!", True))
    assert len(videos) == 1
    video = videos[0]
    assert video["url"] == VIDEO_URL
    assert video["thumbnail_url"] == THUMB_URL
    assert video["mime"] == "video/mp4"
    assert video["width"] == 1280
    assert video["height"] == 720
    assert video["filename"] == "video.mp4"
    assert video["size_bytes"] == 4657944
    assert 9.99 < video["duration"] < 10


def test_extract_generated_videos_rejects_untrusted_url():
    candidate = _candidate("see https://evil.example/video.mp4", True)
    card = candidate[12][0]["60"]
    item = card[0][0][0][0]
    item[7][1] = "https://evil.example/video.mp4"
    assert _extract_generated_videos(candidate) == []
    assert _extract_generated_videos(_candidate("https://lh3.googleusercontent.com/x.mp4", False)) == []


def test_parse_video_item_requires_video_mime_and_download():
    item = [None, 2.0, "video.mp4", None, None, None, None, [THUMB_URL, VIDEO_URL], None, None, None, "video/mp4"]
    parsed = _parse_video_item(item)
    assert parsed and parsed["url"] == VIDEO_URL
    item[11] = "image/png"
    assert _parse_video_item(item) is None


def test_encode_payload_video_matches_web_client():
    class Stub:
        _family_model = None

        def _model_table(self):
            return GEMINI_MODELS

    for aspect, want_aspect, want_tool in (
        (VIDEO_ASPECT_LANDSCAPE, 1, [[16]]),
        (VIDEO_ASPECT_PORTRAIT, 2, [[17]]),
    ):
        payload, _ = GeminiWebClient._encode_payload_video(Stub(), "A cat", "gemini-auto", aspect)
        outer = json.loads(payload)
        inner = json.loads(outer[1])
        assert len(inner) == 99
        assert inner[49] == 11
        assert inner[55] == want_tool
        assert inner[45] is None
        assert inner[0][9][6][0][3] == want_aspect
        assert inner[30] == [4, 16]
        assert inner[68] == 2


def test_video_model_header_advertises_video_tool():
    headers = _build_model_header_video("gemini-pro", "request", "generation", 1, GEMINI_MODELS)
    from app.core.gemini_client import MODEL_HEADER_KEY

    header = json.loads(headers[MODEL_HEADER_KEY])
    assert header[8] == [4, 5, 6, 8, 16]
    assert headers["x-goog-ext-525005358-jspb"] == '["request", 1]'


def test_video_refusal_is_classified_not_timed_out():
    assert _classify_video_reply("I'm having a hard time fulfilling your request. Can I help you with something else instead?")[0] == "refused"
    assert _classify_video_reply("Your video limit resets tomorrow")[0] == "quota_exceeded"
    assert _classify_video_reply("I'm generating your video") is None


def test_video_conversation_id_unwraps_chat_triple():
    assert _video_conversation_id('["c_1", "r_1", "rc_1"]') == "c_1"
    assert _video_conversation_id("c_1") == "c_1"
    assert _video_conversation_id("") == ""


def test_parse_conversation_videos():
    client = object.__new__(GeminiWebClient)
    videos, text = client._parse_conversation_videos(
        _conversation_body("Your video is ready!\n\nhttp://googleusercontent.com/generated_video_content/1", True)
    )
    assert len(videos) == 1
    assert videos[0]["url"] == VIDEO_URL
    assert text.startswith("Your video is ready!")


def test_video_job_store_lifecycle():
    async def _run():
        store = VideoJobStore()
        job = await store.create_if_idle("A cat", "gemini-auto", "1280x720", "10")
        assert job and job["status"] == "queued"
        assert await store.create_if_idle("A dog", "gemini-auto", "1280x720", "10") is None
        await store.mark_running(job["id"])
        assert (await store.get(job["id"]))["status"] == "in_progress"
        await store.complete(job["id"], MP4, "video/mp4", 1280, 720, 10, "c_test")
        completed = await store.get(job["id"])
        assert completed["status"] == "completed"
        assert completed["progress"] == 100
        data, mime = await store.content(job["id"])
        assert data == MP4 and mime == "video/mp4"
        await store.release()
        assert await store.create_if_idle("A bird", "gemini-auto", "720x1280", "10") is not None

    asyncio.run(_run())


def test_video_router_create_poll_and_content(client, monkeypatch):
    async def fake_generate_video(prompt, model, aspect):
        return {
            "data": MP4,
            "mime": "video/mp4",
            "width": 1280,
            "height": 720,
            "duration": 10,
            "conversation_id": "c_test",
        }

    monkeypatch.setattr(videos.gemini_client, "generate_video", fake_generate_video)
    headers = {"Authorization": f"Bearer {API_KEY}"}
    created = client.post(
        "/v1/videos",
        headers=headers,
        json={"model": "sora-2", "prompt": "A cat walking on a beach", "size": "1280x720"},
    )
    assert created.status_code == 200, created.text
    job = created.json()
    assert job["status"] in ("queued", "in_progress", "completed")

    deadline = time.time() + 3
    while time.time() < deadline:
        got = client.get(f"/v1/videos/{job['id']}", headers=headers)
        assert got.status_code == 200, got.text
        job = got.json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.02)

    assert job["status"] == "completed", job
    content = client.get(f"/v1/videos/{job['id']}/content", headers=headers)
    assert content.status_code == 200
    assert content.content == MP4
