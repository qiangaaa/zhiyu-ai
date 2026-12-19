"""审查报告 v1.1 复审回归：X1-X5/X3、Y8 等修复验证。"""
import asyncio

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import ChatAttachment, Conversation, Document, KnowledgeBase, Message
from app.services import (
    attachment_service,
    chat_service,
    document_service,
    query_rewrite,
    retrieval_service,
)


def _db(client):
    """取测试客户端同库 Session；调用方关闭。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen), gen


def test_x1_history_attachment_retry_reuses_last_without_duplicate_attachment(client, seeded_admin):
    """X1：历史附件首次发送被克隆 A1，失败重试旧 A 时应复用 last 并映射到 A1，不再克隆 A2。"""
    db, gen = _db(client)
    try:
        conversation = Conversation(
            id="x1-conv", user_id=seeded_admin["id"], assistant_id=None,
            title="X1历史附件重试", kind="general",
        )
        old_message = Message(id="x1-m0", conversation_id="x1-conv", role="assistant", content="上一轮")
        old_attachment = ChatAttachment(
            id="x1-a", user_id=seeded_admin["id"], conversation_id="x1-conv",
            message_id="x1-m0", filename="制度.txt", mime_type="text/plain",
            kind="file", size=4, storage_path="chat/x1/shared.txt", chunk_count=1,
        )
        db.add_all([conversation, old_message, old_attachment])
        db.commit()
        old_context = {"used": {"x1-a": [0]}, "unread": {"x1-a": [1]}, "total": {"x1-a": 2}, "modes": {"x1-a": "continue"}}
        chat_service._persist_user_message(db, conversation, "继续读", [old_attachment], old_context)
        first = db.execute(
            select(ChatAttachment).where(ChatAttachment.conversation_id == "x1-conv", ChatAttachment.message_id != "x1-m0")
        ).scalars().all()
        assert len(first) == 1
        cloned_id = first[0].id
        assert cloned_id != "x1-a"

        # 模拟上游失败后前端仍按旧附件 A 重试同一问题。
        chat_service._persist_user_message(db, conversation, "继续读", [old_attachment], old_context)
        messages = db.execute(
            select(Message).where(Message.conversation_id == "x1-conv").order_by(Message.created_at, Message.id)
        ).scalars().all()
        assert len(messages) == 2
        user_messages = [message for message in messages if message.role == "user"]
        assert len(user_messages) == 1
        attached = db.execute(
            select(ChatAttachment).where(ChatAttachment.message_id == user_messages[0].id)
        ).scalars().all()
        assert [row.id for row in attached] == [cloned_id]
        assert user_messages[0].attachment_context["used"] == {cloned_id: [0]}
        assert db.get(ChatAttachment, "x1-a").message_id == "x1-m0"
    finally:
        db.close()
        gen.close()


def test_x2_failed_document_with_old_chunks_keeps_kb_stale(client, seeded_admin):
    """X2：ready 新文档 + failed 但仍持旧分片的文档，KB 不能被刷新成当前模型。"""
    db, gen = _db(client)
    try:
        kb = KnowledgeBase(
            id="x2-kb", owner_id=seeded_admin["id"], name="X2快照",
            embedding_model="old-model", embedding_dim=settings.embedding_dim,
        )
        ready_doc = Document(
            id="x2-ready", kb_id="x2-kb", filename="新文档.txt", storage_path="kb/x2-ready.txt",
            status="ready", chunk_count=1,
            embedding_model=settings.embedding_model_name, embedding_dim=settings.embedding_dim,
        )
        failed_doc = Document(
            id="x2-failed", kb_id="x2-kb", filename="失败旧文档.txt", storage_path="kb/x2-failed.txt",
            status="failed", chunk_count=2,
            embedding_model="old-model", embedding_dim=settings.embedding_dim,
        )
        db.add_all([kb, ready_doc, failed_doc])
        db.commit()
        assert document_service.refresh_kb_embedding_snapshot_if_current(db, "x2-kb") is False
        assert db.get(KnowledgeBase, "x2-kb").embedding_model == "old-model"
    finally:
        db.close()
        gen.close()


def test_x3_article_headings_structured_prefix_markdown_and_brackets():
    """X3：结构化前缀、#/** 标题与括号标点都命中；正文交叉引用仍不命中。"""
    assert [key for key, _ in query_rewrite.article_headings("民法典.docx > 第五百七十七条 合同解除。")] == ["577"]
    assert [key for key, _ in query_rewrite.article_headings("第一条（适用范围）\n正文")] == ["1"]
    assert [key for key, _ in query_rewrite.article_headings("# 第五百七十七条 合同解除。\n正文")] == ["577"]
    assert [key for key, _ in query_rewrite.article_headings("**第一条** 合同解除。")] == ["1"]
    assert query_rewrite.article_headings("当事人依照本法第五百七十七条规定处理。") == ()


def test_x4_rolling_summary_and_usage_rollback_on_db_failure(monkeypatch, client, seeded_admin):
    """X4：通读准备或 usage 生成抛异常时调用 rollback 并降级；不再把 failed 事务留给后续查询。"""
    class FakeDb:
        rolled = 0

        def rollback(self):
            """记录异常路径的回滚次数。"""
            self.rolled += 1

    fake_db = FakeDb()

    def broken_batches(*_args, **_kwargs):
        """模拟通读批次 DB 查询异常。"""
        raise RuntimeError("db failure")

    monkeypatch.setattr(attachment_service, "full_read_batches", broken_batches)
    result = asyncio.run(chat_service._rolling_full_read_summary(
        fake_db, object(), base_url="http://unused", api_key=None, params=None,
        attachments=[], query="请通读",
    ))
    assert result is None
    assert fake_db.rolled == 1

    def broken_usage(*_args, **_kwargs):
        """模拟 usage 元数据 DB 查询异常。"""
        raise RuntimeError("usage db failure")

    monkeypatch.setattr(attachment_service, "full_read_usage", broken_usage)
    assert chat_service._safe_full_read_usage(fake_db, [], "conv") == {}
    assert fake_db.rolled == 2


def test_x5_document_name_lookup_does_not_load_chunk_index(client, monkeypatch):
    """X5：kb_document_names 只走轻量文档名缓存，不调用会加载 chunk 正文的条文索引。"""
    retrieval_service.invalidate_article_index()
    db, gen = _db(client)
    try:
        def should_not_load(*_args, **_kwargs):
            """若文档名查询误触发条文 chunk 索引则让测试失败。"""
            raise AssertionError("kb_document_names loaded the article chunk index")

        monkeypatch.setattr(retrieval_service, "_load_article_index", should_not_load)
        assert retrieval_service.kb_document_names(db, "x5-missing-kb") == []
    finally:
        retrieval_service.invalidate_article_index()
        db.close()
        gen.close()


def test_y8_generic_terms_do_not_trigger_legal_exact_exemption():
    """Y8：去掉泛词后“办法/规定”普通问句不再被误当法规；书名号仍生效。"""
    assert query_rewrite.is_legal_reference_query("这个办法第一条建议是什么") is False
    assert query_rewrite.is_legal_reference_query("按规定第一条怎么处理") is False
    assert query_rewrite.is_legal_reference_query("《物业管理条例》第一条") is True
    assert query_rewrite.is_legal_reference_query("劳动合同法第五十条") is True
