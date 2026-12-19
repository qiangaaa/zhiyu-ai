"""对话附件回归：上传、文本注入、图片视觉输入、权限、删除和失败重试。"""
import asyncio
import base64

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_password
from app.core.context_budget import (
    CONTEXT_WINDOW_TOKENS,
    SAFETY_MARGIN_TOKENS,
    estimate_tokens,
    estimate_messages_tokens,
)
from app.adapters.base import UpstreamError
from app.models import (
    ChatAttachment,
    ChatAttachmentChunk,
    Conversation,
    ConversationGroup,
    Message,
    User,
    UserSettings,
    Workspace,
)
from app.models.base import new_id
from app.services import attachment_service, compact_service

ATTACHMENTS = "/api/v1/attachments"
GENERAL = "/api/v1/general"
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


def _login(client, username, password):
    """登录并返回 Bearer 请求头。"""
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _db(client):
    """取出测试依赖覆盖中的数据库会话。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


def _create_member(client, username="member"):
    """直接创建一个普通测试用户，用于附件归属/越权校验。"""
    db = _db(client)
    try:
        password = "Member@12345"
        user = User(
            username=username, display_name="测试成员", role="member", status="active",
            password_hash=hash_password(password),
            security_question="测试问题", security_answer_hash=hash_password("测试答案"),
            token_version=0,
        )
        db.add(user)
        db.flush()
        db.add(UserSettings(user_id=user.id))
        db.add(Workspace(owner_id=user.id, name="成员工作区"))
        db.commit()
        return {"username": username, "password": password}
    finally:
        db.close()


@pytest.fixture
def attachment_env(client, seeded_admin, tmp_path, monkeypatch):
    """为附件测试隔离上传目录，并创建通用对话模型。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    headers = _login(client, "admin", seeded_admin["password"])
    provider_id = client.post("/api/v1/model-providers", json={
        "name": "附件测试供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=headers).json()["data"]["id"]
    plain = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "plain-chat", "capability": "LLM",
    }, headers=headers).json()["data"]["id"]
    vision = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "qwen4-35b-a3b", "capability": "LLM",
    }, headers=headers).json()["data"]["id"]
    deepseek = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "deepseek-v4.1-flash", "capability": "LLM",
    }, headers=headers).json()["data"]["id"]
    sid = client.post(f"{GENERAL}/sessions", json={}, headers=headers).json()["data"]["id"]
    return {
        "headers": headers, "plain": plain, "vision": vision, "deepseek": deepseek,
        "sid": sid, "root": tmp_path / "uploads",
    }


def _upload(client, headers, filename, content, content_type):
    """上传单个附件并返回响应 data 或原始响应。"""
    return client.post(
        ATTACHMENTS,
        files={"file": (filename, content, content_type)},
        headers=headers,
    )


def _fake_stream(captured):
    """模拟上游流，记录实际发给模型的 payload。"""
    async def fake(base_url, api_key, payload):
        captured.append(payload)
        yield {"type": "delta", "content": "已读取附件"}
        yield {"type": "delta", "content": "并回答"}
        yield {"type": "usage", "usage": {"prompt": 12, "completion": 4}}

    return fake


def test_general_chat_accepts_text_attachment_and_preserves_history(
    client, attachment_env, monkeypatch
):
    """文本附件应提取正文注入模型，历史回读保留附件，删除会话后清理文件和记录。"""
    h = attachment_env["headers"]
    content = "售后规范：签收七天内且商品保持完好，可以无理由退货。"
    uploaded = _upload(client, h, "售后规范.txt", content.encode("utf-8"), "text/plain")
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]
    assert attachment["kind"] == "file" and attachment["text_ready"] is True

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "请分析附件里的退货条件", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert response.status_code == 200, response.text
    assert "event: done" in response.text
    payload_text = captured[0]["messages"][-1]["content"]
    assert isinstance(payload_text, str)
    assert "售后规范.txt" in payload_text and "签收七天内" in payload_text

    messages = client.get(f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h).json()["data"]
    assert len(messages) == 2
    saved = messages[0]
    assert saved["content"] == "请分析附件里的退货条件"
    assert saved["attachments"][0]["id"] == attachment["id"]
    assert saved["attachments"][0]["filename"] == "售后规范.txt"

    downloaded = client.get(f"{ATTACHMENTS}/{attachment['id']}/content", headers=h)
    assert downloaded.status_code == 200
    assert downloaded.content == content.encode("utf-8")

    # 另一个普通用户不能下载或复用该附件。
    member = _create_member(client, "attachment-other")
    other_h = _login(client, member["username"], member["password"])
    assert client.get(f"{ATTACHMENTS}/{attachment['id']}/content", headers=other_h).status_code == 404
    other_session = client.post(f"{GENERAL}/sessions", json={}, headers=other_h).json()["data"]["id"]
    rejected = client.post(f"{GENERAL}/sessions/{other_session}/chat", json={
        "content": "尝试使用别人的附件", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=other_h)
    assert rejected.status_code == 404

    deleted = client.delete(f"{GENERAL}/sessions/{attachment_env['sid']}", headers=h)
    assert deleted.status_code == 200
    assert not [p for p in (attachment_env["root"] / "chat").rglob("*") if p.is_file()]
    db = _db(client)
    try:
        assert db.execute(select(ChatAttachment)).scalars().all() == []
    finally:
        db.close()


def test_all_chat_models_receive_image_parts_without_backend_vision_check(
    client, attachment_env, monkeypatch
):
    """图片附件不预判模型能力：qwen4、deepseek-v4.1 与普通模型都直接收到 image_url。"""
    h = attachment_env["headers"]
    uploaded = _upload(client, h, "screenshot.png", TINY_PNG, "image/png")
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]
    assert attachment["kind"] == "image" and attachment["text_ready"] is False

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    for model_key in ("vision", "deepseek", "plain"):
        captured.clear()
        response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
            "content": f"请看图片（{model_key}）", "model_id": attachment_env[model_key],
            "attachment_ids": [attachment["id"]],
        }, headers=h)
        assert response.status_code == 200, response.text
        content = captured[0]["messages"][-1]["content"]
        assert isinstance(content, list), f"{model_key} should receive multimodal content"
        assert any(part.get("type") == "image_url" for part in content)
        assert any("screenshot.png" in part.get("text", "") for part in content if part.get("type") == "text")


def test_failed_general_chat_can_retry_with_same_attachment_without_duplicating_message(
    client, attachment_env, monkeypatch
):
    """首次上游失败后，用同一附件重试应复用失败用户消息而不是新建重复消息。"""
    h = attachment_env["headers"]
    uploaded = _upload(client, h, "重试说明.md", b"# Title\noriginal attachment body", "text/markdown")
    attachment = uploaded.json()["data"]

    async def failing_stream(base_url, api_key, payload):
        captured = payload
        raise RuntimeError(f"mock failure {captured['model']}")
        yield  # pragma: no cover

    monkeypatch.setattr("app.services.chat_service.stream_chat", failing_stream)
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    body = {
        "content": "读取这份重试说明", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }
    failed = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json=body, headers=h)
    assert failed.status_code == 200 and "event: error" in failed.text
    first_messages = client.get(
        f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h
    ).json()["data"]
    assert [message["role"] for message in first_messages] == ["user"]
    assert first_messages[0]["attachments"][0]["id"] == attachment["id"]

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    retried = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json=body, headers=h)
    assert retried.status_code == 200 and "event: done" in retried.text
    final_messages = client.get(
        f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h
    ).json()["data"]
    assert [message["role"] for message in final_messages] == ["user", "assistant"]
    assert len([message for message in final_messages if message["role"] == "user"]) == 1
    assert final_messages[0]["attachments"][0]["id"] == attachment["id"]
    assert "original attachment body" in captured[0]["messages"][-1]["content"]


def test_attachment_upload_rejects_unsupported_files_and_size_limit(
    client, attachment_env, monkeypatch
):
    """扩展名白名单和文件大小限制在上传入口返回 400，不落盘。"""
    h = attachment_env["headers"]
    bad = _upload(client, h, "evil.exe", b"MZ fake executable", "application/octet-stream")
    assert bad.status_code == 400 and "不支持的文件类型" in bad.json()["message"]
    too_big = _upload(client, h, "big.txt", b"x" * (20 * 1024 * 1024 + 1), "text/plain")
    assert too_big.status_code == 400 and "20MB" in too_big.json()["message"]
    assert not [p for p in attachment_env["root"].rglob("*") if p.is_file()]


def test_fork_copies_attachment_and_keeps_shared_file_when_source_is_deleted(
    client, attachment_env, monkeypatch
):
    """续写会话复制附件绑定；删除原会话不能误删续写会话仍在使用的文件。"""
    h = attachment_env["headers"]
    uploaded = _upload(client, h, "续写附件.txt", "续写仍需保留的附件内容".encode("utf-8"), "text/plain")
    attachment = uploaded.json()["data"]
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream([]))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    sent = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "保留这个附件", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert sent.status_code == 200 and "event: done" in sent.text

    fork = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/fork", headers=h)
    assert fork.status_code == 200, fork.text
    fork_id = fork.json()["data"]["id"]
    fork_messages = client.get(f"{GENERAL}/sessions/{fork_id}/messages", headers=h).json()["data"]
    copied = fork_messages[0]["attachments"][0]
    assert copied["filename"] == "续写附件.txt" and copied["id"] != attachment["id"]
    assert client.get(f"{ATTACHMENTS}/{copied['id']}/content", headers=h).content == "续写仍需保留的附件内容".encode("utf-8")

    assert client.delete(f"{GENERAL}/sessions/{attachment_env['sid']}", headers=h).status_code == 200
    still_available = client.get(f"{ATTACHMENTS}/{copied['id']}/content", headers=h)
    assert still_available.status_code == 200
    assert still_available.content == "续写仍需保留的附件内容".encode("utf-8")


def _long_document() -> str:
    """生成超过单个附件 token 预算的长文档，并带两个唯一检索标记。"""
    parts = []
    for index in range(90):
        parts.append(
            f"第{index + 1}节 通用售后条款说明：所有商品均按签收时间计算售后期，"
            "退换货请保持包装完好。"
            + "普通条款正文，请以门店公示为准。" * 12
        )
    parts[45] += "\n特殊检索词 RETURNCODE-XZ991：定制商品可以在签收后七天内申请退货。"
    parts[80] += "\n末尾唯一标记 TAILMARK-XZ777：该条目只在文档末尾出现。"
    return "\n\n".join(parts)


def test_large_document_is_chunked_retrieved_within_budget_and_history_uses_summary(
    client, attachment_env, monkeypatch
):
    """长文档全文不注入，只检索相关片段；总 token 不超窗；第二轮历史只带摘要。"""
    h = attachment_env["headers"]
    document = _long_document()
    uploaded = _upload(
        client, h, "售后制度汇编.txt", document.encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]
    assert attachment["chunk_count"] > 10 and attachment["summary"]

    db = _db(client)
    try:
        chunks = db.execute(
            select(ChatAttachmentChunk).where(ChatAttachmentChunk.attachment_id == attachment["id"])
        ).scalars().all()
        assert len(chunks) == attachment["chunk_count"]
        assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    finally:
        db.close()

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "RETURNCODE-XZ991 特殊退货政策是什么？", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert response.status_code == 200 and "event: done" in response.text
    payload = captured[0]
    payload_text = payload["messages"][-1]["content"]
    assert isinstance(payload_text, str)
    assert "RETURNCODE-XZ991" in payload_text
    assert "TAILMARK-XZ777" not in payload_text
    assert "未全量注入" in payload_text
    # 内部知识库在本机可能命中“售后制度”，系统提示必须明确本轮附件优先，避免模型只引用内部资料。
    assert any(
        "优先依据用户上传的附件" in str(message.get("content") or "")
        for message in payload["messages"] if message.get("role") == "system"
    )
    # 调用前的硬预算必须保证 输入 + 输出 + 安全余量 <= 64k 窗口。
    total = estimate_messages_tokens(payload["messages"]) + payload["max_tokens"] + SAFETY_MARGIN_TOKENS
    assert total <= CONTEXT_WINDOW_TOKENS, (total, CONTEXT_WINDOW_TOKENS)

    captured.clear()
    follow_up = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "继续说说刚才那份文档", "model_id": attachment_env["plain"],
    }, headers=h)
    assert follow_up.status_code == 200 and "event: done" in follow_up.text
    history_text = "\n".join(
        str(message.get("content") or "") for message in captured[0]["messages"]
    )
    assert "用户此前上传的附件摘要" in history_text
    assert "定制商品可以在签收后七天内申请退货" not in history_text  # 历史不再注入全文片段
    assert "售后制度汇编.txt" in history_text


def test_full_read_request_rolls_summary_instead_of_dumping_every_chunk(
    client, attachment_env, monkeypatch
):
    """“总结全文”走分批滚动摘要；最终回答只带摘要，不把全部原文再发给模型。"""
    h = attachment_env["headers"]
    uploaded = _upload(
        client, h, "长制度.txt", _long_document().encode("utf-8"), "text/plain"
    )
    attachment = uploaded.json()["data"]
    assert attachment["chunk_count"] > 2
    rolling_payloads = []

    async def fake_complete(base_url, api_key, payload):
        rolling_payloads.append(payload)
        return f"滚动摘要第 {len(rolling_payloads)} 批：已保留关键条款和数字", None

    captured = []
    monkeypatch.setattr("app.services.chat_service.complete", fake_complete)
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "请帮我总结这份文档的全文", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert response.status_code == 200 and "event: done" in response.text
    assert len(rolling_payloads) > 1
    final_text = captured[0]["messages"][-1]["content"]
    assert isinstance(final_text, str)
    assert "通读摘要" in final_text and "滚动摘要第" in final_text
    assert "普通条款正文，请以门店公示为准" not in final_text
    total = estimate_messages_tokens(captured[0]["messages"]) + captured[0]["max_tokens"] + SAFETY_MARGIN_TOKENS
    assert total <= CONTEXT_WINDOW_TOKENS

    db = _db(client)
    try:
        row = db.get(ChatAttachment, attachment["id"])
        assert row is not None and row.summary and "滚动摘要" in row.summary
    finally:
        db.close()


def test_image_is_compressed_for_model_and_first_answer_becomes_history_summary(
    client, attachment_env, monkeypatch
):
    """大图生成压缩副本供模型使用，原图保留；首次回答后历史仅带简短图片摘要。"""
    from PIL import Image

    h = attachment_env["headers"]
    image = Image.effect_noise((2200, 1600), 48).convert("RGB")
    import io

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    original_bytes = buffer.getvalue()
    uploaded = _upload(client, h, "大截图.png", original_bytes, "image/png")
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]

    db = _db(client)
    try:
        row = db.get(ChatAttachment, attachment["id"])
        assert row is not None and row.model_storage_path
        model_path = attachment_env["root"] / row.model_storage_path
        original_path = attachment_env["root"] / row.storage_path
        assert model_path.is_file() and original_path.is_file()
        assert model_path.stat().st_size < original_path.stat().st_size
        with Image.open(model_path) as compressed:
            assert compressed.format == "JPEG"
            assert max(compressed.size) <= 1568
    finally:
        db.close()

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    first = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "图里蓝色区域写了什么？", "model_id": attachment_env["vision"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert first.status_code == 200 and "event: done" in first.text
    assert isinstance(captured[0]["messages"][-1]["content"], list)

    db = _db(client)
    try:
        row = db.get(ChatAttachment, attachment["id"])
        assert row is not None and row.summary and "已读取附件并回答" in row.summary
    finally:
        db.close()

    captured.clear()
    second = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "刚才图片里蓝色区域写了什么？", "model_id": attachment_env["vision"],
    }, headers=h)
    assert second.status_code == 200 and "event: done" in second.text
    all_content = captured[0]["messages"]
    assert all(isinstance(message.get("content"), str) for message in all_content)
    joined = "\n".join(str(message.get("content") or "") for message in all_content)
    assert "用户此前上传的附件摘要" in joined and "已读取附件并回答" in joined
    assert "data:image" not in joined


def test_image_related_upstream_error_becomes_friendly_message_and_keeps_attachment(
    client, attachment_env, monkeypatch
):
    """图片不被上游接受时回传明确中文提示与上游原因，原问题/附件仍保留。"""
    h = attachment_env["headers"]
    uploaded = _upload(client, h, "screenshot.png", TINY_PNG, "image/png")
    attachment = uploaded.json()["data"]

    async def reject_image(base_url, api_key, payload):
        raise UpstreamError("Error code: 400 - image_url is not supported by this model", 400)
        yield  # pragma: no cover

    monkeypatch.setattr("app.services.chat_service.stream_chat", reject_image)
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "请读图", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert response.status_code == 200
    assert "event: error" in response.text
    assert "当前模型未能接收图片输入" in response.text
    assert "image_url is not supported" in response.text
    messages = client.get(f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h).json()["data"]
    assert len(messages) == 1 and messages[0]["attachments"][0]["id"] == attachment["id"]


def test_late_relevant_chunk_is_not_crowded_out_by_leading_generic_chunks(
    client, attachment_env
):
    """长文档中后段唯一命中不能被前面大量低分片段 + 片段标题开销挤出预算。"""
    h = attachment_env["headers"]
    parts = []
    for index in range(470):
        parts.append(
            f"第{index + 1}节 通用售后条款说明：所有商品均按签收时间计算售后期，退换货请保持包装完好。"
            + "普通条款正文，请以门店公示为准。" * 12
        )
    parts[234] += "\n特殊检索词 RETURNCODE-XZ991：定制商品可以在签收后七天内申请退货。"
    uploaded = _upload(
        client, h, "超大制度汇编.txt", "\n\n".join(parts).encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]
    assert attachment["chunk_count"] > 100

    db = _db(client)
    try:
        row = db.get(ChatAttachment, attachment["id"])
        assert row is not None
        context = attachment_service.build_current_context(
            db, "RETURNCODE-XZ991 是什么？", [row], 12000
        )
        assert "RETURNCODE-XZ991" in context
        assert "定制商品可以在签收后七天内申请退货" in context
        assert "未全量注入" in context
        assert estimate_tokens(context) <= 12000
    finally:
        db.close()


def test_outline_manual_chapter_selection_and_continue_reading_with_usage(
    client, attachment_env, monkeypatch
):
    """目录可手动选章；消息记录本轮使用/未读；下一轮继续读取剩余片段且使用记录换键正确。"""
    h = attachment_env["headers"]
    uploaded = _upload(
        client, h, "带章节阅读制度.txt", _long_document().encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]
    aid = attachment["id"]
    outline_response = client.get(f"{ATTACHMENTS}/{aid}/outline", headers=h)
    assert outline_response.status_code == 200, outline_response.text
    outline = outline_response.json()["data"]
    assert len(outline["chunks"]) == attachment["chunk_count"] > 1
    assert "pages" in outline
    target = next(section for section in outline["sections"] if "第46节" in section["title"])
    selected = list(range(target["start_index"], target["end_index"] + 1))

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    first = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "请根据选中的内容说明特殊退货政策。", "model_id": attachment_env["plain"],
        "attachment_ids": [aid], "attachment_selection": {aid: selected},
    }, headers=h)
    assert first.status_code == 200 and "event: done" in first.text
    payload_text = captured[0]["messages"][-1]["content"]
    assert isinstance(payload_text, str)
    assert "RETURNCODE-XZ991" in payload_text
    assert "TAILMARK-XZ777" not in payload_text
    assert "手动选择" in payload_text

    messages = client.get(f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h).json()["data"]
    first_user = messages[0]
    first_ctx = first_user["attachment_context"]
    first_used = set(first_ctx["used"][aid])
    first_unread = set(first_ctx["unread"][aid])
    assert first_ctx["modes"][aid] == "manual"
    assert first_used == set(selected) and first_used.isdisjoint(first_unread)
    assert first_unread and first_ctx["total"][aid] == attachment["chunk_count"]

    captured.clear()
    second = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "继续读取下一批附件内容。", "model_id": attachment_env["plain"],
        "attachment_ids": [aid], "attachment_continue": [aid],
    }, headers=h)
    assert second.status_code == 200 and "event: done" in second.text
    assert "继续读取下一批片段" in str(captured[0]["messages"][-1]["content"])
    messages = client.get(f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h).json()["data"]
    last_user = [message for message in messages if message["role"] == "user"][-1]
    new_attachment_id = last_user["attachments"][0]["id"]
    assert new_attachment_id != aid  # 复用的旧附件会复制绑定，记录必须使用新 ID
    second_ctx = last_user["attachment_context"]
    assert second_ctx["modes"][new_attachment_id] == "continue"
    second_used = set(second_ctx["used"][new_attachment_id])
    assert second_used and second_used.isdisjoint(first_used)
    assert set(second_ctx["unread"][new_attachment_id]) == first_unread - second_used


def test_fork_remaps_attachment_context_and_continue_reading(
    client, attachment_env, monkeypatch
):
    """R1：fork 复制附件后阅读记录/继续读取必须使用新附件 ID，而不是旧 ID。"""
    h = attachment_env["headers"]
    uploaded = _upload(
        client, h, "fork阅读制度.txt", _long_document().encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    aid = uploaded.json()["data"]["id"]
    outline = client.get(f"{ATTACHMENTS}/{aid}/outline", headers=h).json()["data"]
    target = next(section for section in outline["sections"] if "第46节" in section["title"])
    selected = list(range(target["start_index"], target["end_index"] + 1))
    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    first = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "RETURNCODE-XZ991 是什么？", "model_id": attachment_env["plain"],
        "attachment_ids": [aid], "attachment_selection": {aid: selected},
    }, headers=h)
    assert first.status_code == 200 and "event: done" in first.text
    source = client.get(
        f"{GENERAL}/sessions/{attachment_env['sid']}/messages", headers=h
    ).json()["data"]
    source_ctx = source[0]["attachment_context"]
    source_used = set(source_ctx["used"][aid])

    forked = client.post(
        f"{GENERAL}/sessions/{attachment_env['sid']}/fork", headers=h
    )
    assert forked.status_code == 200, forked.text
    fork_sid = forked.json()["data"]["id"]
    fork_messages = client.get(
        f"{GENERAL}/sessions/{fork_sid}/messages", headers=h
    ).json()["data"]
    fork_user = fork_messages[0]
    new_aid = fork_user["attachments"][0]["id"]
    assert new_aid != aid
    fork_ctx = fork_user["attachment_context"]
    assert fork_ctx["used"][new_aid] == source_ctx["used"][aid]
    assert fork_ctx["unread"][new_aid] == source_ctx["unread"][aid]
    assert fork_ctx["modes"][new_aid] == "manual"
    assert aid not in fork_ctx["used"]

    captured.clear()
    continued = client.post(f"{GENERAL}/sessions/{fork_sid}/chat", json={
        "content": "继续读取下一批附件内容。", "model_id": attachment_env["plain"],
        "attachment_ids": [new_aid], "attachment_continue": [new_aid],
    }, headers=h)
    assert continued.status_code == 200 and "event: done" in continued.text
    fork_after = client.get(
        f"{GENERAL}/sessions/{fork_sid}/messages", headers=h
    ).json()["data"]
    last_user = [message for message in fork_after if message["role"] == "user"][-1]
    newest_aid = last_user["attachments"][0]["id"]
    continued_used = set(last_user["attachment_context"]["used"][newest_aid])
    assert continued_used and continued_used.isdisjoint(source_used)
    assert last_user["attachment_context"]["unread"][newest_aid]


def test_fork_resets_compacted_flag_and_allows_recompact_and_continue(
    client, attachment_env, monkeypatch
):
    """R2：fork 不带旧摘要但复制消息必须 is_compacted=False，能够重新压缩再续聊。"""
    from datetime import UTC, datetime, timedelta

    h = attachment_env["headers"]
    sid = attachment_env["sid"]
    db = _db(client)
    try:
        source = db.get(Conversation, sid)
        assert source is not None
        base = datetime.now(UTC).replace(tzinfo=None)
        messages = []
        for index in range(12):
            messages.append(Message(
                id=new_id(), conversation_id=sid,
                role="user" if index % 2 == 0 else "assistant",
                content=f"旧历史消息 {index}", is_compacted=index < 4,
                created_at=base + timedelta(seconds=index),
            ))
        db.add_all(messages)
        source.summary = "源会话旧摘要"
        source.summary_version = 1
        source.summary_up_to = messages[3].id
        db.commit()
    finally:
        db.close()

    forked = client.post(f"{GENERAL}/sessions/{sid}/fork", headers=h)
    assert forked.status_code == 200, forked.text
    fork_sid = forked.json()["data"]["id"]
    fork_messages = client.get(
        f"{GENERAL}/sessions/{fork_sid}/messages", headers=h
    ).json()["data"]
    assert len(fork_messages) == 12
    assert all(message["is_compacted"] is False for message in fork_messages)

    async def fake_complete(*_args, **_kwargs):
        """模拟压缩模型返回新摘要，不访问网络。"""
        return "fork 后重新压缩摘要", {"total_tokens": 12}

    monkeypatch.setattr(compact_service, "complete", fake_complete)
    db = _db(client)
    try:
        compacted = asyncio.run(
            compact_service._compact_unlocked(db, fork_sid, attachment_env["plain"])
        )
        assert compacted is True
        copied = db.get(Conversation, fork_sid)
        assert copied is not None and copied.summary == "fork 后重新压缩摘要"
    finally:
        db.close()

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    follow_up = client.post(f"{GENERAL}/sessions/{fork_sid}/chat", json={
        "content": "继续对话", "model_id": attachment_env["plain"],
    }, headers=h)
    assert follow_up.status_code == 200 and "event: done" in follow_up.text
    system_text = "\n".join(
        str(message.get("content") or "") for message in captured[0]["messages"]
        if message.get("role") == "system"
    )
    assert "fork 后重新压缩摘要" in system_text


def test_conversation_delete_commit_failure_keeps_attachment_file(
    client, attachment_env, monkeypatch
):
    """R3：删除会话时 commit 失败，附件记录与磁盘文件必须一起回滚、仍可读取。"""
    h = attachment_env["headers"]
    uploaded = _upload(
        client, h, "提交失败保护.txt", "提交失败时不能提前删文件。".encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    aid = uploaded.json()["data"]["id"]
    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "请读取附件", "model_id": attachment_env["plain"], "attachment_ids": [aid],
    }, headers=h)
    assert response.status_code == 200 and "event: done" in response.text
    db = _db(client)
    try:
        row = db.get(ChatAttachment, aid)
        assert row is not None
        storage_path = attachment_env["root"] / row.storage_path
    finally:
        db.close()
    assert storage_path.is_file()

    original_commit = Session.commit

    def failing_commit(_self):
        """强制最后一次提交失败，模拟审计写入或数据库提交异常。"""
        raise RuntimeError("forced commit failure")

    monkeypatch.setattr(Session, "commit", failing_commit)
    try:
        with pytest.raises(RuntimeError):
            client.delete(f"{GENERAL}/sessions/{attachment_env['sid']}", headers=h)
    finally:
        monkeypatch.setattr(Session, "commit", original_commit)
    assert storage_path.is_file()
    db = _db(client)
    try:
        assert db.get(ChatAttachment, aid) is not None
    finally:
        db.close()

    deleted = client.delete(f"{GENERAL}/sessions/{attachment_env['sid']}", headers=h)
    assert deleted.status_code == 200, deleted.text
    assert not storage_path.exists()


def test_admin_delete_user_removes_attachment_rows_chunks_groups_and_files(
    client, seeded_admin
):
    """R5：管理员删除用户后附件/分片/会话分组无残留，原图/压缩副本文件也被清理。"""
    admin_h = _login(client, "admin", seeded_admin["password"])
    username = "att_user_delete"
    created = client.post("/api/v1/admin/users", json={
        "username": username, "display_name": "附件删除测试", "employee_no": "ATT-DEL-1",
        "password": "Init@12345",
    }, headers=admin_h)
    assert created.status_code == 200, created.text
    user_id = created.json()["data"]["user"]["id"]
    user_h = _login(client, username, "Init@12345")
    uploaded = _upload(
        client, user_h, "待删除用户附件.txt", "用户删除后附件不应残留。".encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    aid = uploaded.json()["data"]["id"]
    uploaded_image = _upload(client, user_h, "待删除用户图片.png", TINY_PNG, "image/png")
    assert uploaded_image.status_code == 200, uploaded_image.text
    image_id = uploaded_image.json()["data"]["id"]
    group = client.post(f"{GENERAL}/groups", json={"name": "待删除分组"}, headers=user_h)
    assert group.status_code == 200, group.text
    db = _db(client)
    try:
        row = db.get(ChatAttachment, aid)
        assert row is not None
        storage_path = attachment_service._upload_root() / row.storage_path
        image_row = db.get(ChatAttachment, image_id)
        assert image_row is not None
        image_model_path = attachment_service._upload_root() / image_row.model_storage_path
        assert db.execute(select(ChatAttachmentChunk).where(
            ChatAttachmentChunk.attachment_id == aid
        )).scalars().all()
    finally:
        db.close()
    assert storage_path.is_file()
    assert image_model_path.is_file()
    deleted = client.delete(f"/api/v1/admin/users/{user_id}", headers=admin_h)
    assert deleted.status_code == 200, deleted.text
    db = _db(client)
    try:
        assert db.get(User, user_id) is None
        assert db.query(ChatAttachment).filter_by(user_id=user_id).count() == 0
        assert db.query(ChatAttachmentChunk).filter_by(attachment_id=aid).count() == 0
        assert db.query(ChatAttachmentChunk).filter_by(attachment_id=image_id).count() == 0
        assert db.query(ConversationGroup).filter_by(user_id=user_id).count() == 0
    finally:
        db.close()
    assert not storage_path.exists()
    assert not image_model_path.exists()


def test_outline_returns_empty_for_image_and_legacy_attachment_without_chunks(
    client, attachment_env
):
    """R6：图片/0016 之前无分片旧附件打开目录不得 500，应返回空目录。"""
    h = attachment_env["headers"]
    uploaded_image = _upload(client, h, "无分片图片.png", TINY_PNG, "image/png")
    assert uploaded_image.status_code == 200, uploaded_image.text
    image_id = uploaded_image.json()["data"]["id"]
    image_outline = client.get(f"{ATTACHMENTS}/{image_id}/outline", headers=h)
    assert image_outline.status_code == 200, image_outline.text
    assert image_outline.json()["data"]["chunks"] == []
    assert image_outline.json()["data"]["sections"] == []
    assert image_outline.json()["data"]["pages"] == []

    uploaded_text = _upload(
        client, h, "旧无分片文档.txt", "这是一份没有分片的旧附件内容。".encode("utf-8"), "text/plain"
    )
    assert uploaded_text.status_code == 200, uploaded_text.text
    text_id = uploaded_text.json()["data"]["id"]
    db = _db(client)
    try:
        db.query(ChatAttachmentChunk).filter_by(attachment_id=text_id).delete(
            synchronize_session=False
        )
        db.commit()
    finally:
        db.close()
    legacy_outline = client.get(f"{ATTACHMENTS}/{text_id}/outline", headers=h)
    assert legacy_outline.status_code == 200, legacy_outline.text
    assert legacy_outline.json()["data"]["chunks"] == []
    assert legacy_outline.json()["data"]["sections"] == []


def test_invalid_attachment_turn_options_are_rejected_before_sse(client, attachment_env):
    """O17：选片/继续读取冲突或越界应在建立 SSE 前返回 HTTP 400，而不是 200+error 事件。"""
    h = attachment_env["headers"]
    uploaded = _upload(
        client, h, "预校验范围.txt", "用于预校验的文本内容。".encode("utf-8"), "text/plain"
    )
    assert uploaded.status_code == 200, uploaded.text
    aid = uploaded.json()["data"]["id"]
    url = f"{GENERAL}/sessions/{attachment_env['sid']}/chat"

    cases = [
        # 同一附件既手动选片又 continue → 冲突
        {"content": "冲突", "model_id": attachment_env["plain"], "attachment_ids": [aid],
         "attachment_selection": {aid: [0]}, "attachment_continue": [aid]},
        # 选中的片段索引不存在 → 应直接 400
        {"content": "越界", "model_id": attachment_env["plain"], "attachment_ids": [aid],
         "attachment_selection": {aid: [999999]}},
    ]
    for payload in cases:
        response = client.post(url, json=payload, headers=h)
        assert response.status_code == 400, response.text
        assert "text/event-stream" not in response.headers.get("content-type", "")
        assert "event:" not in response.text

    image = _upload(client, h, "不可继续读取.png", TINY_PNG, "image/png")
    assert image.status_code == 200, image.text
    image_id = image.json()["data"]["id"]
    response = client.post(url, json={
        "content": "继续读取图片", "model_id": attachment_env["plain"],
        "attachment_ids": [image_id], "attachment_continue": [image_id],
    }, headers=h)
    assert response.status_code == 400, response.text
    assert "event:" not in response.text
