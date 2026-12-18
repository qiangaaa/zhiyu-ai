"""P2 T6-T8：开会话、历史记录、SSE 对话、compact 记忆。"""
from sqlalchemy import func, select

from app.core.database import get_db
from app.models import Conversation, ConversationSummary, Message
import pytest

SESSIONS = "/api/v1/sessions"


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


@pytest.fixture
def published_assistant(client, seeded_admin):
    """建一个已发布应用及模型，返回 (assistant_id, headers)。"""
    h = _login(client, "admin", seeded_admin["password"])
    p = client.post("/api/v1/model-providers", json={
        "name": "P2会话供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=h).json()["data"]["id"]
    mid = client.post("/api/v1/models", json={
        "provider_id": p, "model_name": "p2-chat", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    aid = client.post("/api/v1/assistants", json={
        "name": "会话助手", "model_id": mid, "system_prompt": "你是测试助手",
    }, headers=h).json()["data"]["id"]
    client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    return aid, h


def test_session_requires_published(client, seeded_admin):
    """draft 应用不能开会话。"""
    h = _login(client, "admin", seeded_admin["password"])
    aid = client.post("/api/v1/assistants", json={"name": "草稿"}, headers=h).json()["data"]["id"]
    r = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h)
    assert r.status_code == 403
    assert "发布" in r.json()["message"]


def test_create_list_rename_delete_session(client, published_assistant):
    """开会话拿 session_id → 历史列表 → 改名 → 删除。"""
    aid, h = published_assistant
    r = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h)
    assert r.status_code == 200, r.text
    sid = r.json()["data"]["id"]
    assert r.json()["data"]["title"] == "新会话"

    listing = client.get(f"/api/v1/assistants/{aid}/sessions", headers=h).json()["data"]
    assert any(s["id"] == sid for s in listing)

    assert client.patch(f"{SESSIONS}/{sid}", json={"title": "售后咨询"}, headers=h).json()["data"]["title"] == "售后咨询"
    assert client.delete(f"{SESSIONS}/{sid}", headers=h).status_code == 200
    assert client.get(f"{SESSIONS}/{sid}", headers=h).status_code == 404


def test_history_list_excludes_general_fork_with_assistant_id(client, published_assistant):
    """O3：通用会话 fork 可能沿用 assistant_id，但历史列表必须只列 kind='studio'。"""
    aid, h = published_assistant
    studio_sid = client.post(
        f"/api/v1/assistants/{aid}/sessions", json={}, headers=h
    ).json()["data"]["id"]
    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        studio = db.get(Conversation, studio_sid)
        db.add(Conversation(
            id="o3-general-fork", user_id=studio.user_id, assistant_id=aid,
            kind="general", title="通用 fork 不应进入工作室历史",
        ))
        db.commit()
    finally:
        db.close()
        gen.close()
    listing = client.get(f"/api/v1/assistants/{aid}/sessions", headers=h).json()["data"]
    assert [item["id"] for item in listing] == [studio_sid]


def test_session_isolated_between_users(client, published_assistant, seeded_admin):
    """跨用户访问会话 → 404。"""
    aid, h_admin = published_assistant
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h_admin).json()["data"]["id"]
    client.post("/api/v1/admin/users", json={
        "username": "pk_other", "display_name": "其他", "password": "Other@12345",
    }, headers=h_admin)
    h_other = _login(client, "pk_other", "Other@12345")
    assert client.get(f"{SESSIONS}/{sid}", headers=h_other).status_code == 404
    assert client.get(f"{SESSIONS}/{sid}/messages", headers=h_other).status_code == 404


def test_sse_chat_streams_and_persists(client, published_assistant, monkeypatch):
    """SSE 逐字输出 reference/delta/done，消息落库带引用。"""
    aid, h = published_assistant
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]

    async def fake_stream(base_url, api_key, payload):
        yield {"type": "delta", "content": "根据"}
        yield {"type": "delta", "content": "规范回答"}
        yield {"type": "usage", "usage": {"prompt": 10, "completion": 5}}

    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    # 未绑定 KB，检索为空，不应报错。
    with client.stream("POST", f"{SESSIONS}/{sid}/chat", json={"content": "退货政策？"}, headers=h) as resp:
        assert resp.status_code == 200
        body = resp.read().decode("utf-8")
    assert "event: reference" not in body
    assert "event: delta" in body
    assert "event: done" in body
    assert '"content": "根据"' in body
    assert '"content": "规范回答"' in body

    messages = client.get(f"{SESSIONS}/{sid}/messages", headers=h).json()["data"]
    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[1]["role"] == "assistant"
    assert messages[1]["content"] == "根据规范回答"
    assert messages[1]["params_snapshot"] is not None

    detail = client.get(f"{SESSIONS}/{sid}", headers=h).json()["data"]
    assert detail["title"] == "退货政策？"


def test_preview_does_not_persist(client, published_assistant, monkeypatch):
    """调试预览不写库、不产生会话。"""
    aid, h = published_assistant

    async def fake_stream(base_url, api_key, payload):
        yield {"type": "delta", "content": "预览回答"}

    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    with client.stream("POST", f"/api/v1/assistants/{aid}/preview", json={"content": "测试"}, headers=h) as resp:
        assert resp.status_code == 200
        body = resp.read().decode("utf-8")
    assert "event: delta" in body
    assert client.get(f"/api/v1/assistants/{aid}/sessions", headers=h).json()["data"] == []


def test_compact_creates_summary_and_marks_old_messages(client, published_assistant, monkeypatch, fake_redis):
    """compact：超出保留窗口后生成摘要，旧消息标记但原文保留。"""
    from app.services import compact_service

    aid, h = published_assistant
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]

    # 造 12 条消息（6 轮），超过 4 轮保留窗口
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        from app.models.base import new_id
        from datetime import UTC, datetime, timedelta
        base = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
        for i in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant",
                content=f"消息{i}", created_at=base + timedelta(seconds=i),
            ))
        db.commit()
        conv = db.get(Conversation, sid)
        assert conv is not None
    finally:
        db.close()

    async def fake_complete(base_url, api_key, payload):
        return "用户询问退货政策；已确认商品需完好。", {"prompt": 20, "completion": 10}

    monkeypatch.setattr("app.services.compact_service.complete", fake_complete)
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        import asyncio
        result = asyncio.run(compact_service.maybe_compact(db, sid, fake_redis))
        assert result is True
        conv = db.get(Conversation, sid)
        assert conv.summary_version == 1
        assert "退货政策" in conv.summary
        summaries = db.execute(
            select(ConversationSummary).where(ConversationSummary.conversation_id == sid)
        ).scalars().all()
        assert len(summaries) == 1
        marked = db.execute(
            select(func.count(Message.id)).where(
                Message.conversation_id == sid, Message.is_compacted.is_(True)
            )
        ).scalar_one()
        assert marked == 4
        # 原文仍在
        assert db.execute(select(func.count(Message.id)).where(
            Message.conversation_id == sid
        )).scalar_one() == 12
    finally:
        db.close()


def test_retry_reuses_last_failed_user_message(client, seeded_admin):
    """F3-02：重试同一问题时复用上一条 user 消息，不重复落库。"""
    from app.services.chat_service import _persist_user_message

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        # 建一个最小会话（assistant 可为空，这里只测落消息逻辑）。
        conv = Conversation(
            id="conv-retry-test", user_id=seeded_admin["id"], assistant_id=None,
            title="新会话", last_active_at=None,
        )
        db.add(conv)
        db.commit()

        _persist_user_message(db, conv, "上游故障验证")
        assert db.execute(
            select(func.count(Message.id)).where(Message.conversation_id == conv.id)
        ).scalar_one() == 1

        # 重试同样内容：应复用，仍为 1 条。
        _persist_user_message(db, conv, "上游故障验证")
        assert db.execute(
            select(func.count(Message.id)).where(Message.conversation_id == conv.id)
        ).scalar_one() == 1

        # 不同内容应新增。
        _persist_user_message(db, conv, "换个问题")
        assert db.execute(
            select(func.count(Message.id)).where(Message.conversation_id == conv.id)
        ).scalar_one() == 2

        # 最后一条是 assistant 时，同样内容也应新增（正常连续提问，不能误合并）。
        from datetime import UTC, datetime
        db.add(Message(
            id="msg-asst-1", conversation_id=conv.id, role="assistant", content="已回答",
            created_at=datetime.now(UTC).replace(tzinfo=None),
        ))
        db.commit()
        _persist_user_message(db, conv, "换个问题")
        assert db.execute(
            select(func.count(Message.id)).where(Message.conversation_id == conv.id)
        ).scalar_one() == 4
    finally:
        db.close()
