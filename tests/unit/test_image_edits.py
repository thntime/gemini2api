"""OpenAI 兼容的 /v1/images/edits（图改图）：入参归一、意图前缀、返回包装与错误口径。

组织方式与 tests/unit/test_gemini_video.py 一致：模块级小工具 + 每个行为一条用例。
账号池的 generate 一律换成本地假实现，测试不碰网络、不碰真实账号。
"""
import base64

import pytest

_AUTH = {"Authorization": "Bearer sk-test-key"}
PNG = b"\x89PNG\r\n\x1a\nfake-image-bytes"
PNG_B64 = base64.b64encode(PNG).decode()
DATA_URI = f"data:image/png;base64,{PNG_B64}"
URL = "https://example.com/ref.png"
MODEL = "gemini-4-hydrogen"
EDIT_PREFIX = "Edit the provided image: "


def _result(images=None):
    return {"text": "", "conversation_id": "", "images": images or [], "thoughts": ""}


@pytest.fixture
def edits(gem_client, monkeypatch):
    """把账号池的 generate 换成本地假实现，并记录每次调用的参数。"""
    import app.routers.openai as oai

    calls = []

    async def fake_generate(prompt, model, conversation_id="", attachments=None, **kwargs):
        calls.append({
            "prompt": prompt,
            "model": model,
            "conversation_id": conversation_id,
            "attachments": attachments,
        })
        return fake_generate.result

    fake_generate.result = _result([{"b64": PNG_B64, "mime": "image/png"}])
    fake_generate.calls = calls
    monkeypatch.setattr(oai.gemini_client, "generate", fake_generate)
    return fake_generate


def _post(client, payload, **kwargs):
    return client.post("/v1/images/edits", headers=_AUTH, json=payload, **kwargs)


def test_json_data_uri_returns_b64(edits, gem_client):
    """JSON + data URI：200，图按 generations 的口径回 b64_json，参考图进 attachments。"""
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边", "image": [DATA_URI]})

    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body["created"], int)
    assert [d["b64_json"] for d in body["data"]] == [PNG_B64]

    call = edits.calls[0]
    assert call["prompt"] == "把背景换成海边"      # 已是改图意图，不补前缀
    assert call["attachments"][0]["data"] == PNG
    assert call["attachments"][0]["mime"] == "image/png"


def test_single_string_image_is_accepted(edits, gem_client):
    """image 用 str 而不是 list 也要收（契约允许 str | list[str]）。"""
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边", "image": DATA_URI})

    assert r.status_code == 200, r.text
    assert edits.calls[0]["attachments"][0]["data"] == PNG


def test_url_reference_is_passed_as_url_attachment(edits, gem_client):
    """http(s) URL 保留成 {url}，由 file_upload 去下载；不要在路由层先下载。"""
    r = _post(gem_client, {"model": MODEL, "prompt": "edit this photo", "image": [URL]})

    assert r.status_code == 200, r.text
    assert edits.calls[0]["attachments"] == [{"url": URL, "filename": "image_0", "mime": ""}]


def test_missing_image_is_400(edits, gem_client):
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边"})

    assert r.status_code == 400, r.text
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert edits.calls == []


def test_empty_image_list_is_400(edits, gem_client):
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边", "image": []})

    assert r.status_code == 400, r.text
    assert edits.calls == []


def test_bad_image_value_is_400(edits, gem_client):
    """既不是 data URI 也不是 http(s) URL：400，且绝不能「收下但不用」地发出纯文本。"""
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边", "image": ["ref.png"]})

    assert r.status_code == 400, r.text
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert edits.calls == []


def test_empty_prompt_is_400(edits, gem_client):
    r = _post(gem_client, {"model": MODEL, "prompt": "   ", "image": [DATA_URI]})

    assert r.status_code == 400, r.text
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert edits.calls == []


def test_missing_model_is_400(edits, gem_client):
    """model 必填（OpenAI 口径），缺失走 invalid_request_error 而不是 422 的 detail 形状。"""
    r = _post(gem_client, {"prompt": "把背景换成海边", "image": [DATA_URI]})

    assert r.status_code == 400, r.text
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert edits.calls == []


def test_no_image_in_result_is_502(edits, gem_client):
    edits.result = _result()
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边", "image": [DATA_URI]})

    assert r.status_code == 502, r.text
    assert r.json()["error"]["type"] == "image_generation_failed"
    assert len(edits.calls) == 1


def test_prompt_without_edit_intent_gets_prefix(edits, gem_client):
    """没有明确改图意图时补前缀，保证 Gemini 走改图而不是另画一张。"""
    r = _post(gem_client, {"model": MODEL, "prompt": "a cat sitting on a chair",
                           "image": [DATA_URI]})

    assert r.status_code == 200, r.text
    assert edits.calls[0]["prompt"] == EDIT_PREFIX + "a cat sitting on a chair"


def test_response_format_url_falls_back_to_data_uri(edits, gem_client):
    """url 一律降级成 data URI：lh3 直链客户端访问会 403。"""
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边",
                           "image": [DATA_URI], "response_format": "url"})

    assert r.status_code == 200, r.text
    assert r.json()["data"][0]["url"] == DATA_URI


def test_n_larger_than_returned_images_takes_min(edits, gem_client):
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边",
                           "image": [DATA_URI], "n": 3})

    assert r.status_code == 200, r.text
    assert len(r.json()["data"]) == 1


def test_multipart_file_upload_uses_file_bytes(edits, gem_client):
    """multipart/form-data：image 是文件字段，落成 attachments 的 data + mime。"""
    r = gem_client.post(
        "/v1/images/edits",
        headers=_AUTH,
        data={"model": MODEL, "prompt": "把背景换成海边"},
        files=[("image", ("ref.png", PNG, "image/png"))],
    )

    assert r.status_code == 200, r.text
    attachments = edits.calls[0]["attachments"]
    assert len(attachments) == 1
    assert attachments[0]["data"] == PNG
    assert attachments[0]["mime"] == "image/png"
    assert attachments[0]["filename"] == "ref.png"


def test_multipart_accepts_multiple_files(edits, gem_client):
    r = gem_client.post(
        "/v1/images/edits",
        headers=_AUTH,
        data={"model": MODEL, "prompt": "把这两张合成一张"},
        files=[("image", ("a.png", PNG, "image/png")),
               ("image", ("b.png", PNG, "image/png"))],
    )

    assert r.status_code == 200, r.text
    assert [a["filename"] for a in edits.calls[0]["attachments"]] == ["a.png", "b.png"]


def test_multipart_missing_prompt_is_400(edits, gem_client):
    r = gem_client.post(
        "/v1/images/edits",
        headers=_AUTH,
        data={"model": MODEL},
        files=[("image", ("ref.png", PNG, "image/png"))],
    )

    assert r.status_code == 400, r.text
    assert edits.calls == []


@pytest.mark.parametrize("exc,status,err_type", [
    (RuntimeError("No available accounts"), 500, "api_error"),
    (ValueError("bad model"), 500, "api_error"),
])
def test_runtime_and_value_errors_keep_generation_mapping(gem_client, monkeypatch, exc, status, err_type):
    """零回归：RuntimeError / ValueError 在生图类接口上一直是 500 api_error。"""
    import app.routers.openai as oai

    async def boom(*a, **k):
        raise exc

    monkeypatch.setattr(oai.gemini_client, "generate", boom)
    r = _post(gem_client, {"model": MODEL, "prompt": "把背景换成海边", "image": [DATA_URI]})

    assert r.status_code == status, r.text
    assert r.json()["error"] == {"message": str(exc), "type": err_type}
