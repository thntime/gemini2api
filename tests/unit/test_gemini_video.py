"""Gemini Web video generation: wire parsing, payload shape and job store."""
import asyncio
import base64
import json
import os
import time

from app.config import settings
from app.core.gemini_client import (
    _classify_video_reply,
    _GENERATE_TIMEOUT_VIDEO,
    generate_timeout_for_family,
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

# ---------------------------------------------------------------------------
# 图生视频 + 流式回显（2026-12-09 改造）
# ---------------------------------------------------------------------------

AUTH = {"Authorization": f"Bearer {API_KEY}"}


def _wrb_frame(text: str, with_video: bool) -> list:
    """造一个流式 wrb.fr 帧（与真实响应同构：payload[4] 是候选数组）。"""
    payload = [None, None, None, None, [_candidate(text, with_video)]]
    return ["wrb.fr", None, json.dumps(payload)]


def _sse_contents(body: str) -> str:
    """把 SSE 响应里所有正文增量拼起来。"""
    out = []
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("data: "):
            continue
        data = line[len("data: "):]
        if data == "[DONE]":
            continue
        try:
            obj = json.loads(data)
        except Exception:
            continue
        for choice in obj.get("choices", []):
            piece = (choice.get("delta") or {}).get("content")
            if piece:
                out.append(piece)
    return "".join(out)


def test_videos_from_wrb_reads_video_card_out_of_a_stream_frame():
    """流式循环必须能从单帧里认出视频卡片（改造前整段循环没有 video 字样）。"""
    client = object.__new__(GeminiWebClient)
    assert client._videos_from_wrb(_wrb_frame("你的视频已准备就绪", True))[0]["url"] == VIDEO_URL
    assert client._videos_from_wrb(_wrb_frame("普通回答", False)) == []
    assert client._videos_from_wrb(["wrb.fr", None, "not json"]) == []


def test_finalize_stream_downloads_video_card_into_bytes():
    """收尾必须把卡片下成字节：卡片 URL 要 Cookie，客户端拿不走。"""
    client = object.__new__(GeminiWebClient)
    asked = []

    async def fake_download(url):
        asked.append(url)
        return MP4

    client._download_generated_video = fake_download
    card = {"url": VIDEO_URL, "mime": "video/mp4", "width": 1280, "height": 720, "duration": 4}
    final = asyncio.run(client._finalize_stream("", "c_1", [], "", None, [card], "生成一个视频"))
    assert asked == [VIDEO_URL]
    assert final["videos"][0]["data"] == MP4
    assert final["videos"][0]["width"] == 1280
    assert final["videos"][0]["duration"] == 4


def test_stream_chat_turns_video_only_reply_into_a_download_link(client, monkeypatch, tmp_path):
    """端到端：只回视频卡片的流式请求，正文必须给出能下载的链接，而不是空内容。"""
    from app.core.gem_mapping import GemMapping
    from app.core.model_mapping import ModelMapping
    from app.routers import openai as oai

    # 真流式路径要读这两张映射表（正常由 lifespan 建），这里给临时实例。
    client.app.state.model_mapping = ModelMapping(path=str(tmp_path / "mm.json"))
    client.app.state.gem_mapping = GemMapping(path=str(tmp_path / "gm.json"))

    async def only_video(prompt, model, conversation_id="", attachments=None, gem_id=None,
                         account_id=None, extended_thinking=False):
        yield {
            "type": "final", "text": "", "conversation_id": "c_video", "images": [],
            "thoughts": "",
            "videos": [{"data": MP4, "mime": "video/mp4", "width": 1280, "height": 720,
                        "duration": 4}],
        }

    monkeypatch.setattr(oai.gemini_client, "generate_stream", only_video)
    monkeypatch.setattr(settings, "extended_thinking_enabled", False)
    resp = client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={"model": "gemini-flash", "stream": True,
              "messages": [{"role": "user", "content": "生成一个3秒的小视频"}]},
    )
    assert resp.status_code == 200, resp.text
    content = _sse_contents(resp.text)
    assert "/v1/videos/" in content, content
    assert "/content" in content, content

    video_id = content.split("/v1/videos/")[1].split("/content")[0]
    got = client.get(f"/v1/videos/{video_id}/content", headers=AUTH)
    assert got.status_code == 200, got.text
    assert got.content == MP4


def test_encode_payload_video_fills_attachment_slot_for_reference_image():
    """图生视频：上传后的文件标识必须进 payload 第 3 格（与聊天路径同构）。"""
    class Stub:
        _family_model = None

        def _model_table(self):
            return GEMINI_MODELS

    payload, _ = GeminiWebClient._encode_payload_video(
        Stub(), "A cat", "gemini-auto", VIDEO_ASPECT_LANDSCAPE, [("file-1", "image_0.png")]
    )
    inner = json.loads(json.loads(payload)[1])
    assert inner[0][3] == [[["file-1"], "image_0.png"]]
    # 视频工具本身不能被图片挤掉
    assert inner[49] == 11
    assert inner[55] == [[16]]


def test_encode_payload_video_without_reference_image_keeps_slot_empty():
    """不带图时第 3 格必须是 None（逐字节防回归）。"""
    class Stub:
        _family_model = None

        def _model_table(self):
            return GEMINI_MODELS

    payload, _ = GeminiWebClient._encode_payload_video(
        Stub(), "A cat", "gemini-auto", VIDEO_ASPECT_LANDSCAPE
    )
    inner = json.loads(json.loads(payload)[1])
    assert inner[0][3] is None
    assert len(inner[0]) == 10


def test_video_router_rejects_invalid_input_reference(client):
    """非法参考图必须 400，绝不能收下不用（那样上游拿到的是纯文本）。"""
    resp = client.post("/v1/videos", headers=AUTH,
                       json={"prompt": "A cat", "input_reference": "not-a-url"})
    assert resp.status_code == 400, resp.text
    assert "input_reference" in resp.text


def test_video_router_uploads_reference_image_before_generating(client, monkeypatch):
    """带图建任务时，附件要真的传到客户端那一层（不是只存在 JSON 里）。"""
    seen = {}

    async def fake_generate_video(prompt, model, aspect, attachments=None):
        seen["attachments"] = attachments
        return {"data": MP4, "mime": "video/mp4", "width": 1280, "height": 720,
                "duration": 4, "conversation_id": "c_test"}

    monkeypatch.setattr(videos.gemini_client, "generate_video", fake_generate_video)
    data_uri = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n").decode()
    resp = client.post("/v1/videos", headers=AUTH,
                       json={"prompt": "A cat", "input_reference": data_uri})
    assert resp.status_code == 200, resp.text
    job = resp.json()

    deadline = time.time() + 3
    while time.time() < deadline:
        if client.get(f"/v1/videos/{job['id']}", headers=AUTH).json()["status"] in (
                "completed", "failed"):
            break
        time.sleep(0.02)

    assert seen.get("attachments"), "参考图没有传到生成层"
    assert seen["attachments"][0]["data"] == b"\x89PNG\r\n"


def test_video_intent_raises_generate_budget_to_video_timeout():
    """视频意图只加不减：pro 的 300 秒预算要被抬到视频档，别的意图不受影响。"""
    assert _GENERATE_TIMEOUT_VIDEO >= 900
    assert generate_timeout_for_family("pro", "生成一个3秒的小视频，小鱼在水里游") >= 900
    assert generate_timeout_for_family("pro", "帮我写一段排序算法") == 300
    assert generate_timeout_for_family("flash", "画一张猫的图片") >= 180

def test_finalize_stream_polls_when_the_video_card_arrives_late():
    """用户实测的那一轮：流结束时正文和卡片都没有，成片过一会儿才出现在会话里。

    这种情况必须按会话轮询到出片，不能当成「模型没回答」直接收工。
    """
    from app.core.gemini_client import VIDEO_TIMEOUT

    client = object.__new__(GeminiWebClient)
    polled = []

    async def fake_wait(conversation_id, poll_interval, timeout):
        polled.append((conversation_id, timeout))
        return [{"url": VIDEO_URL, "mime": "video/mp4", "width": 1280, "height": 720,
                 "duration": 4}]

    async def fake_download(url):
        return MP4

    client._wait_for_video = fake_wait
    client._download_generated_video = fake_download
    final = asyncio.run(client._finalize_stream("", "c_late", [], "", None, [], "生成一个小视频"))
    assert polled == [("c_late", VIDEO_TIMEOUT)]
    assert polled[0][1] >= 900
    assert final["videos"][0]["data"] == MP4


def test_finalize_stream_does_not_poll_for_an_ordinary_text_question():
    """普通问题不该白等 15 分钟：没有视频意图时一次都不轮询。"""
    client = object.__new__(GeminiWebClient)
    polled = []

    async def fake_wait(conversation_id, poll_interval, timeout):
        polled.append(conversation_id)
        return []

    client._wait_for_video = fake_wait
    final = asyncio.run(client._finalize_stream("", "c_text", [], "", None, [], "帮我写一段排序算法"))
    assert polled == []
    assert final["videos"] == []


def test_finalize_stream_reports_download_failure_instead_of_empty_text():
    """卡片有了但成片取不回来时，正文必须说明白，不能又变成一条空响应。"""
    from app.core.gemini_client import VideoGenerationError

    client = object.__new__(GeminiWebClient)

    async def failing_download(url):
        raise VideoGenerationError("download_failed", "upstream 403")

    client._download_generated_video = failing_download
    card = {"url": VIDEO_URL, "mime": "video/mp4", "width": 1280, "height": 720, "duration": 4}
    final = asyncio.run(client._finalize_stream("", "c_1", [], "", None, [card], "生成一个视频"))
    assert final["videos"] == []
    assert final["text"].strip(), "取回失败时正文不能是空的"
    assert "取回失败" in final["text"]

def test_non_stream_chat_turns_video_only_reply_into_a_download_link(client, monkeypatch, tmp_path):
    """非流式同一条规矩：只回视频卡片的回答，正文必须给出可下载链接，不能是空。"""
    from app.core.gem_mapping import GemMapping
    from app.core.model_mapping import ModelMapping
    from app.routers import openai as oai

    client.app.state.model_mapping = ModelMapping(path=str(tmp_path / "mm2.json"))
    client.app.state.gem_mapping = GemMapping(path=str(tmp_path / "gm2.json"))

    async def only_video(prompt, model, conversation_id="", attachments=None, gem_id=None,
                         account_id=None, extended_thinking=False):
        return {"text": "", "conversation_id": "", "images": [], "thoughts": "",
                "videos": [{"data": MP4, "mime": "video/mp4", "width": 1280, "height": 720,
                            "duration": 4}]}

    monkeypatch.setattr(oai.gemini_client, "generate", only_video)
    monkeypatch.setattr(settings, "extended_thinking_enabled", False)
    resp = client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={"model": "gemini-flash", "stream": False,
              "messages": [{"role": "user", "content": "生成一个3秒的小视频"}]},
    )
    assert resp.status_code == 200, resp.text
    content = resp.json()["choices"][0]["message"]["content"]
    assert "/v1/videos/" in content, content
    assert "/content" in content, content

    video_id = content.split("/v1/videos/")[1].split("/content")[0]
    got = client.get(f"/v1/videos/{video_id}/content", headers=AUTH)
    assert got.status_code == 200, got.text
    assert got.content == MP4

def _wait_job(client, job_id, seconds=3.0):
    """等一个视频任务跑到终态（测试里用，别让后台任务泄漏到下一条用例）。"""
    deadline = time.time() + seconds
    job = None
    while time.time() < deadline:
        job = client.get(f"/v1/videos/{job_id}", headers=AUTH).json()
        if job.get("status") in ("completed", "failed"):
            return job
        time.sleep(0.02)
    return job


def test_video_router_accepts_multipart_file_and_matches_json_attachment(client, monkeypatch):
    """OpenAI SDK 传参考图走 multipart：必须与 JSON 的 data URI 得到同一份附件。"""
    seen = []

    async def fake_generate_video(prompt, model, aspect, attachments=None):
        seen.append(attachments)
        return {"data": MP4, "mime": "video/mp4", "width": 1280, "height": 720,
                "duration": 4, "conversation_id": "c_test"}

    monkeypatch.setattr(videos.gemini_client, "generate_video", fake_generate_video)
    img = b"\x89PNG\r\n\x1a\n" + b"reference-image-bytes"

    multipart = client.post(
        "/v1/videos", headers=AUTH,
        data={"prompt": "A cat", "size": "1280x720"},
        files={"input_reference": ("cat.png", img, "image/png")},
    )
    assert multipart.status_code == 200, multipart.text
    _wait_job(client, multipart.json()["id"])

    data_uri = "data:image/png;base64," + base64.b64encode(img).decode()
    as_json = client.post("/v1/videos", headers=AUTH,
                          json={"prompt": "A cat", "size": "1280x720",
                                "input_reference": data_uri})
    assert as_json.status_code == 200, as_json.text
    _wait_job(client, as_json.json()["id"])

    assert len(seen) == 2 and seen[0] and seen[1]
    by_upload, by_data_uri = seen[0][0], seen[1][0]
    # 两条入口必须把同一张图原样送到生成层
    assert by_upload["data"] == by_data_uri["data"] == img
    assert by_upload["mime"] == by_data_uri["mime"] == "image/png"

    # 上传拿到的 file_id 进 payload 后，两种入参的第 3 格结构完全一致
    class Stub:
        _family_model = None

        def _model_table(self):
            return GEMINI_MODELS

    payloads = []
    for att in (by_upload, by_data_uri):
        payload, _ = GeminiWebClient._encode_payload_video(
            Stub(), "A cat", "gemini-auto", VIDEO_ASPECT_LANDSCAPE, [("fid-1", att["filename"])]
        )
        payloads.append(json.loads(json.loads(payload)[1])[0][3])
    assert payloads[0][0][0] == payloads[1][0][0] == ["fid-1"]


def test_video_router_rejects_multipart_without_prompt(client):
    """multipart 入口也要守同一条校验：没 prompt 就是 400。"""
    resp = client.post("/v1/videos", headers=AUTH,
                       files={"input_reference": ("cat.png", b"x", "image/png")})
    assert resp.status_code == 400, resp.text
    assert "prompt" in resp.text

# ---------------------------------------------------------------------------
# 真机报文：视频「正在生成」状态帧（2026-12-10 从 thntime.fun 抓取）
# ---------------------------------------------------------------------------

_STATUS_TEXT = "正在生成视频，这可能需要几分钟时间，请稍后回来查看完成状态。"
_CONV = "c_dc47159b447415db"
_REQ = "r_68542f5a2d941b56"


def _status_payload() -> list:
    # 与线上同构：进度条在字段 7，第二格是 video_generation 标记（内层细节解析器不看）。
    chip = [_STATUS_TEXT, ["video_generation", [None, None, "视频生成", THUMB_URL, 1]]]
    return [None, [_CONV, _REQ], {"7": chip, "44": True}]


def _status_body() -> str:
    """与线上逐字节同构的三帧：进度条 → 提示词回执 → 收尾。"""
    record = json.dumps([
        ["wrb.fr", None, json.dumps(_status_payload())],
        ["wrb.fr", None, json.dumps([None, [_CONV, _REQ], {"11": ["生成水中游鱼"], "44": True}])],
        ["wrb.fr", None, json.dumps([None, [_CONV, _REQ], {"44": True, "46": [_CONV, ""], "52": []}])],
        ["di", 3724],
    ])
    return ")]}'\n\n" + record + "\n"


def test_video_status_frame_still_yields_conversation_id():
    """真机：视频「正在生成」帧只有 3 个元素，过去被 len<5 整帧跳过，会话 id 一起丢了。"""
    from app.core.gemini_client import _extract_text_from_wrb

    elem = ["wrb.fr", None, json.dumps(_status_payload())]
    text, conv, thoughts = _extract_text_from_wrb(elem)
    assert text is None
    assert _CONV in conv, conv
    assert thoughts == ""


def test_parse_output_keeps_conversation_and_status_from_short_frames():
    """非流式同样要留住会话 id 与进度文案，否则既没法轮询也没话可说。"""
    client = object.__new__(GeminiWebClient)
    result = client._parse_output(_status_body())
    assert result["text"] == ""
    assert result["videos"] == []
    assert _CONV in (result["conversation_id"] or ""), result["conversation_id"]
    assert result["video_status"] == _STATUS_TEXT


def test_finalize_stream_returns_pending_note_when_video_never_arrives():
    """轮询到底也没等到成片：正文要给上游的进度文案，不能是空字符串。"""
    client = object.__new__(GeminiWebClient)

    async def fake_wait(conversation_id, poll_interval, timeout):
        return []

    client._wait_for_video = fake_wait
    final = asyncio.run(client._finalize_stream("", _CONV, [], "", None, [],
                                                "生成一个小视频", _STATUS_TEXT))
    assert final["videos"] == []
    assert final["text"] == _STATUS_TEXT


def test_video_wait_budget_follows_video_timeout_not_a_stale_pool_default():
    """`/v1/videos` 走账号池，池里的默认 timeout 必须等于 VIDEO_TIMEOUT。

    2026-12-14 真机（thntime.fun，图生视频 data URI）：建任务 200、参考图上传成功，
    但任务在第 606 秒被记成 failed(timeout)，上游其实还在生成。原因是 account_pool
    这一层的默认值写死 600，而 `/v1/videos` 不显式传 timeout，于是 12-09「视频等待
    抬到 900 秒」只在聊天路径（gemini_client 内部）生效。
    """
    import inspect

    from app.core.account_pool import account_pool as pool
    from app.core.gemini_client import VIDEO_TIMEOUT

    default = inspect.signature(pool.generate_video).parameters["timeout"].default
    assert default == VIDEO_TIMEOUT, "账号池的视频默认等待又和 VIDEO_TIMEOUT 脱钩了"
    assert default >= 900
