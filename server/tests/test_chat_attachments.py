"""对话附件回归：上传、文本注入、图片视觉输入、权限、删除和失败重试。"""
import base64

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_password
from app.models import ChatAttachment, User, UserSettings, Workspace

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
        "provider_id": provider_id, "model_name": "qwen3-vl-plus", "capability": "LLM",
    }, headers=headers).json()["data"]["id"]
    sid = client.post(f"{GENERAL}/sessions", json={}, headers=headers).json()["data"]["id"]
    return {"headers": headers, "plain": plain, "vision": vision, "sid": sid, "root": tmp_path / "uploads"}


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


def test_vision_model_receives_image_parts_when_images_uploaded(
    client, attachment_env, monkeypatch
):
    """图片附件在视觉模型下走 image_url；模型列表暴露 supports_vision。"""
    h = attachment_env["headers"]
    uploaded = _upload(client, h, "screenshot.png", TINY_PNG, "image/png")
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["data"]
    assert attachment["kind"] == "image" and attachment["text_ready"] is False

    models = client.get("/api/v1/models?capability=LLM", headers=h).json()["data"]
    vision_row = next(model for model in models if model["id"] == attachment_env["vision"])
    assert vision_row["supports_vision"] is True

    captured = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "请看图片", "model_id": attachment_env["vision"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert response.status_code == 200, response.text
    content = captured[0]["messages"][-1]["content"]
    assert isinstance(content, list)
    assert any(part.get("type") == "image_url" for part in content)
    assert any("screenshot.png" in part.get("text", "") for part in content if part.get("type") == "text")

    # 同一图片附件在普通文本模型下不会收到 image_url，只得到无法读取的说明。
    captured.clear()
    response = client.post(f"{GENERAL}/sessions/{attachment_env['sid']}/chat", json={
        "content": "再用一个文本模型看看", "model_id": attachment_env["plain"],
        "attachment_ids": [attachment["id"]],
    }, headers=h)
    assert response.status_code == 200, response.text
    plain_content = captured[0]["messages"][-1]["content"]
    assert isinstance(plain_content, str)
    assert "当前模型不支持直接查看图片" in plain_content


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
