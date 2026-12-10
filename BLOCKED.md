# 待裁决清单

三条已全部裁决完毕（2026-12-10），保留记录备查。

## 1. multipart 上传：已做（用户批准加依赖）

原状：项目依赖里没有 `python-multipart`，`request.form()` 会直接抛错，任务 2b 做不了。

裁决：用户批准新增依赖。

落地：`requirements.txt` 加 `python-multipart==0.0.34`；`POST /v1/videos` 同时接受 JSON 与 `multipart/form-data`，`input_reference` 既可以是 URL / data URI 字符串，也可以是文件；两条入口走同一套解析，送到上游的附件完全一致。测试覆盖两种入参产出的 payload 第 3 格结构相同，并各自反向验证变红。

## 2. 改白名单外的 `app/core/account_pool.py`：已追认

原状：`videos.py` 调的是账号池的 `generate_video`，池不转发 `attachments` 就永远到不了客户端，而白名单里没有这个文件。

裁决：用户追认这 8 行改动。

落地：池的 `generate_video` 多收一个 `attachments` 关键字参数（默认 None）并透传给账号客户端；老调用点行为不变。

## 3. 非流式对话里的视频：已修

原状：`/chat/completions` 非流式路径解析出视频卡片却没人下载，`stream: false` 的客户端让 Gemini 出视频会拿到空正文。

落地：把「轮询 + 下载 + 取回失败说明」抽成 `_resolve_generated_videos`，流式收尾与非流式 `_send_request` 共用；非流式路由登记任务并追加链接；空结果兜底把「有视频」排除在外。

**残留**：Claude `/v1/messages` 与 Gemini 原生 `/v1beta` 两条协议里，只回视频卡片仍会被当成空响应（`is_empty_result` 在 `app/core/fallback.py`，不在白名单，未动）。要一起修需要再放行那个文件。
