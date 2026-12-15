"""W4：通用对话预算裁剪与 16k token compact 触发。"""
import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import Conversation, Message, User
from app.services import chat_service, compact_service

GENERAL = "/api/v1/general"


class _FakeRedis:
    def set(self, *_args, **_kwargs):
        return True


def _session(client):
    gen = client.app.dependency_overrides[get_db]()
    return gen, next(gen)


def test_token_threshold_detects_long_history(monkeypatch):
    """条数少但单条很长也要触发——这正是长消息场景下条数判据的盲区。"""
    monkeypatch.setattr(settings, "general_compact_token_threshold", 100)
    messages = [SimpleNamespace(content="很长的内容" * 30) for _ in range(3)]
    assert compact_service.needs_compact_by_tokens(None, "sid", messages) is True
    short = [SimpleNamespace(content="短句") for _ in range(3)]
    assert compact_service.needs_compact_by_tokens(None, "sid", short) is False


def test_knowledge_system_is_first_and_counts_into_budget(client, seeded_admin, monkeypatch):
    """知识 system 排在最前，并计入 fixed_tokens（历史按预算被裁剪）。"""
    gen, db = _session(client)
    try:
        user = db.execute(
            select(User).where(User.username == seeded_admin["username"])
        ).scalar_one()
        conversation = Conversation(
            id="ctx-test-session", user_id=user.id, assistant_id=None, kind="general", title="测试"
        )
        db.add(conversation)
        base = datetime.now(UTC).replace(tzinfo=None)
        for i in range(12):
            db.add(Message(
                id=f"ctx-msg-{i}", conversation_id=conversation.id,
                role="user" if i % 2 == 0 else "assistant",
                content=f"历史消息 {i}：" + "很长" * 100, created_at=base + timedelta(seconds=i),
            ))
        db.commit()
        messages = chat_service._build_general_messages(
            db, conversation, "本轮问题", max_tokens=512,
            knowledge_system="你是内部助手，依据：[1] 内容",
        )
    finally:
        db.close()
        gen.close()
    assert messages[0] == {"role": "system", "content": "你是内部助手，依据：[1] 内容"}
    assert messages[-1] == {"role": "user", "content": "本轮问题"}
    assert len(messages) < 14  # 至少裁掉了一部分历史


def test_compact_token_trigger_bypasses_message_count(client, seeded_admin, monkeypatch):
    """9 条长消息（未到 12 条门槛）也应因 token 触发压缩。"""
    gen, db = _session(client)
    try:
        user = db.execute(
            select(User).where(User.username == seeded_admin["username"])
        ).scalar_one()
        sid = "compact-token-session"
        conversation = Conversation(
            id=sid, user_id=user.id, assistant_id=None, kind="general", title="测试"
        )
        db.add(conversation)
        base = datetime.now(UTC).replace(tzinfo=None)
        for i in range(9):
            db.add(Message(
                id=f"ct-{i}", conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant",
                content=f"长消息 {i}：" + "内容" * 200,
                created_at=base + timedelta(seconds=i),
            ))
        db.commit()
    finally:
        db.close()
        gen.close()

    monkeypatch.setattr(settings, "general_compact_token_threshold", 100)

    def fake_target(_db, _assistant, model_id):
        return SimpleNamespace(params={}, model_name="fake-model"), None, ("http://127.0.0.1:1/v1", "k")

    async def fake_complete(_base_url, _api_key, _payload):
        return "摘要内容", {"prompt": 10, "completion": 5}

    monkeypatch.setattr(compact_service, "_resolve_target", fake_target)
    monkeypatch.setattr(compact_service, "complete", fake_complete)

    gen, db = _session(client)
    try:
        assert asyncio.run(compact_service.maybe_compact(
            db, sid, _FakeRedis(), model_id="fake-model"
        )) is True
        assert "摘要内容" in db.get(Conversation, sid).summary
    finally:
        db.close()
        gen.close()


def test_compact_lock_conflict_skips(monkeypatch):
    """Redis 锁被占用时直接跳过，不重复摘要。"""
    class BusyRedis:
        def set(self, *_args, **_kwargs):
            return False

    monkeypatch.setattr(compact_service, "_resolve_target", lambda *_a: (None, None, None))
    assert asyncio.run(compact_service.maybe_compact(
        None, "busy-session", BusyRedis(), model_id="x"
    )) is False


def test_compact_upstream_failure_does_not_raise(client, seeded_admin, monkeypatch):
    """上游摘要失败只告警不抛，主流程不受影响。"""
    gen, db = _session(client)
    try:
        user = db.execute(
            select(User).where(User.username == seeded_admin["username"])
        ).scalar_one()
        sid = "compact-fail-session"
        conversation = Conversation(
            id=sid, user_id=user.id, assistant_id=None, kind="general", title="测试"
        )
        db.add(conversation)
        base = datetime.now(UTC).replace(tzinfo=None)
        for i in range(9):
            db.add(Message(
                id=f"cf-{i}", conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant",
                content=f"长消息 {i}：" + "内容" * 200,
                created_at=base + timedelta(seconds=i),
            ))
        db.commit()
    finally:
        db.close()
        gen.close()

    monkeypatch.setattr(settings, "general_compact_token_threshold", 100)
    target = SimpleNamespace(params={}, model_name="fake")
    monkeypatch.setattr(compact_service, "_resolve_target", lambda *_a: (target, None, ("url", "k")))

    async def boom(*_args):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(compact_service, "complete", boom)
    gen, db = _session(client)
    try:
        assert asyncio.run(compact_service.maybe_compact(
            db, sid, _FakeRedis(), model_id="fake"
        )) is False
        assert db.get(Conversation, sid).summary is None
    finally:
        db.close()
        gen.close()
