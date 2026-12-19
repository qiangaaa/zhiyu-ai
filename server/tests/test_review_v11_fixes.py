"""审查报告 v1.1 复审回归：X1-X5/X3、Y8 等修复验证。"""
import asyncio
from types import SimpleNamespace

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import ChatAttachment, Conversation, Document, DocumentChunk, KnowledgeBase, Message
from app.schemas.attachment import ChatAttachmentOut
from app.services import (
    attachment_service,
    attachment_storage,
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
        failed_chunk = DocumentChunk(
            id="x2-chunk", document_id="x2-failed", kb_id="x2-kb",
            chunk_index=0, content="旧分片", token_count=4,
        )
        db.add_all([kb, ready_doc, failed_doc, failed_chunk])
        db.commit()
        assert document_service.refresh_kb_embedding_snapshot_if_current(db, "x2-kb") is False
        assert db.get(KnowledgeBase, "x2-kb").embedding_model == "old-model"
    finally:
        db.close()
        gen.close()


def test_n3_inflight_orphan_without_chunks_does_not_block_snapshot(client, seeded_admin):
    """N3：无实际分片的在途/孤儿文档不应永久拖住 KB；全部持分片文档当前模型即可刷新。"""
    db, gen = _db(client)
    try:
        kb = KnowledgeBase(
            id="n3-kb", owner_id=seeded_admin["id"], name="N3孤儿在途",
            embedding_model="old-model", embedding_dim=settings.embedding_dim,
        )
        ready_doc = Document(
            id="n3-ready", kb_id="n3-kb", filename="当前文档.txt", storage_path="kb/n3-ready.txt",
            status="ready", chunk_count=1,
            embedding_model=settings.embedding_model_name, embedding_dim=settings.embedding_dim,
        )
        orphan = Document(
            id="n3-orphan", kb_id="n3-kb", filename="中途取消.txt", storage_path="kb/n3-orphan.txt",
            status="embedding", chunk_count=0, embedding_model=None,
        )
        db.add_all([kb, ready_doc, orphan])
        db.commit()
        assert document_service.refresh_kb_embedding_snapshot_if_current(db, "n3-kb") is True
        assert db.get(KnowledgeBase, "n3-kb").embedding_model == settings.embedding_model_name
    finally:
        db.close()
        gen.close()


def test_x3_article_headings_structured_prefix_markdown_and_brackets():
    """X3：结构化前缀、#/** 标题与括号标点都命中；正文交叉引用仍不命中。"""
    assert [key for key, _ in query_rewrite.article_headings("民法典.docx > 第五百七十七条 合同解除。")] == ["577"]
    assert [key for key, _ in query_rewrite.article_headings("第一条（适用范围）\n正文")] == ["1"]
    assert [key for key, _ in query_rewrite.article_headings("# 第五百七十七条 合同解除。\n正文")] == ["577"]
    assert [key for key, _ in query_rewrite.article_headings("**第一条** 合同解除。")] == ["1"]
    assert [key for key, _ in query_rewrite.article_headings("- 第一条 合同解除。")] == ["1"]
    assert [key for key, _ in query_rewrite.article_headings("> 第一条 合同解除。")] == ["1"]
    assert [key for key, _ in query_rewrite.article_headings("（第一条）合同解除。")] == ["1"]
    assert [key for key, _ in query_rewrite.article_headings("第一条，合同解除。")] == ["1"]
    # 正文里任意 A > 第X条 不再因为旧过宽前缀误命中。
    assert query_rewrite.article_headings("说明 A > 第五百七十七条 合同解除。") == ()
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
    assert query_rewrite.is_legal_reference_query("物业管理条例第一条") is True
    assert query_rewrite.is_legal_reference_query("劳动合同法第五十条") is True


def test_y3_exact_actual_chunk_cap_is_not_marked_truncated(monkeypatch):
    """Y3 off-by-one：恰好达到实际子片上限且无更多片段时 truncated 必须为 False。"""
    monkeypatch.setattr(attachment_storage, "MAX_ATTACHMENT_INDEXED_CHUNKS", 1)
    single = [SimpleNamespace(text="# 标题一\n内容。", page_no=1)]
    chunks, truncated = attachment_storage._build_chunks_with_meta(single, "single.txt")
    assert len(chunks) == 1
    assert truncated is False
    two = [SimpleNamespace(text="# 标题一\n内容。\n# 标题二\n更多内容。", page_no=1)]
    chunks, truncated = attachment_storage._build_chunks_with_meta(two, "two.txt")
    assert len(chunks) == 1
    assert truncated is True


def test_content_key_is_shared_by_clone_and_chat_attachment_out():
    """P3-1 复审：ChatAttachmentOut 也暴露由 storage_path 派生的稳定 content_key。"""
    row = ChatAttachment(
        id="content-key-row", user_id="u", conversation_id="c", message_id=None,
        filename="同名.txt", mime_type="text/plain", kind="file", size=1,
        storage_path="chat/shared/same.txt", summary="", chunk_count=0,
    )
    clone = ChatAttachment(
        id="content-key-clone", user_id="u", conversation_id="c", message_id="m",
        filename="同名.txt", mime_type="text/plain", kind="file", size=1,
        storage_path="chat/shared/same.txt", summary="", chunk_count=0,
    )
    out = ChatAttachmentOut.model_validate(row)
    assert row.content_key == clone.content_key
    assert len(row.content_key) == 16
    assert out.content_key == row.content_key
