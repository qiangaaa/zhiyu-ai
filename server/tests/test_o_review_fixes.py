"""O 系列第二轮审核回归：嵌入快照恢复、附件并发绑定、滚动通读兜底和批次数上限。"""
import asyncio

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models import (
    ChatAttachment,
    ChatAttachmentChunk,
    Conversation,
    Document,
    KnowledgeBase,
    Message,
)
from app.services import attachment_full_read, attachment_service, chat_service, document_service


def _db(client):
    """取与测试客户端同库的 Session；调用方负责关闭。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen), gen


def test_o5_stale_pending_attachment_binding_does_not_overwrite(client, seeded_admin):
    """O5：两个会话都读到 pending 时，后绑定者必须克隆而不是覆盖先绑定者的 message_id。"""
    user_id = seeded_admin["id"]
    db, gen = _db(client)
    try:
        conversation = Conversation(
            id="o5-conv", user_id=user_id, assistant_id=None, title="O5并发绑定",
            kind="general",
        )
        message_one = Message(id="o5-m1", conversation_id="o5-conv", role="user", content="消息一")
        message_two = Message(id="o5-m2", conversation_id="o5-conv", role="user", content="消息二")
        attachment = ChatAttachment(
            id="o5-att", user_id=user_id, filename="o5.txt", mime_type="text/plain",
            kind="file", size=4, storage_path="chat/o5/o5.txt", chunk_count=1,
        )
        chunk = ChatAttachmentChunk(
            id="o5-chunk", attachment_id="o5-att", chunk_index=0, content="O5 内容",
            token_count=4, page_no=1, section_title="",
        )
        db.add_all([conversation, message_one, message_two, attachment, chunk])
        db.commit()
        engine = db.get_bind()
    finally:
        db.close()
        gen.close()

    first = Session(engine)
    second = Session(engine)
    try:
        first_row = first.get(ChatAttachment, "o5-att")
        second_row = second.get(ChatAttachment, "o5-att")
        assert first_row is not None and second_row is not None
        assert first_row.message_id is None and second_row.message_id is None
        first_map = attachment_service.bind_to_message(
            first, [first_row], "o5-m1", "o5-conv"
        )
        first.commit()
        second_map = attachment_service.bind_to_message(
            second, [second_row], "o5-m2", "o5-conv"
        )
        second.commit()
        rows = second.execute(
            select(ChatAttachment).where(ChatAttachment.id.in_(
                [first_map["o5-att"], second_map["o5-att"]]
            ))
        ).scalars().all()
        bound = {row.id: row.message_id for row in rows}
    finally:
        first.close()
        second.close()

    assert first_map["o5-att"] == "o5-att"
    assert second_map["o5-att"] != "o5-att"
    assert bound == {"o5-att": "o5-m1", second_map["o5-att"]: "o5-m2"}
    check, check_gen = _db(client)
    try:
        clone_chunks = check.query(ChatAttachmentChunk).filter_by(
            attachment_id=second_map["o5-att"]
        ).all()
        assert [(row.chunk_index, row.content) for row in clone_chunks] == [(0, "O5 内容")]
    finally:
        check.close()
        check_gen.close()


def test_o7_kb_snapshot_refreshes_only_when_all_ready_docs_use_current_embedding(client, seeded_admin):
    """O7：单篇重建不误释放旧库；全部文档重建到当前模型后自动刷新 KB 快照。"""
    db, gen = _db(client)
    try:
        kb = KnowledgeBase(
            id="o7-kb", owner_id=seeded_admin["id"], name="O7嵌入快照",
            embedding_model="old-model", embedding_dim=settings.embedding_dim,
        )
        old_doc = Document(
            id="o7-doc1", kb_id="o7-kb",
            filename="旧文档.pdf", storage_path="kb/o7-old.pdf",
            status="ready", embedding_model=None, embedding_dim=None,
        )
        new_doc = Document(
            id="o7-doc2", kb_id="o7-kb",
            filename="新文档.pdf", storage_path="kb/o7-new.pdf",
            status="ready", embedding_model=settings.embedding_model_name,
            embedding_dim=settings.embedding_dim,
        )
        db.add_all([kb, old_doc, new_doc])
        db.commit()
        assert document_service.refresh_kb_embedding_snapshot_if_current(db, "o7-kb") is False
        assert db.get(KnowledgeBase, "o7-kb").embedding_model == "old-model"

        old_doc.embedding_model = settings.embedding_model_name
        old_doc.embedding_dim = settings.embedding_dim
        db.flush()
        assert document_service.refresh_kb_embedding_snapshot_if_current(db, "o7-kb") is True
        db.commit()
        refreshed = db.get(KnowledgeBase, "o7-kb")
        assert refreshed.embedding_model == settings.embedding_model_name
        assert refreshed.embedding_dim == settings.embedding_dim
    finally:
        db.close()
        gen.close()


def test_o9_rolling_summary_preparation_error_falls_back_to_retrieval(monkeypatch, client, seeded_admin):
    """O9：通读前取分片/payload 准备的异常也回退片段检索，而不是打断整个回答。"""
    def broken_batches(*_args, **_kwargs):
        """模拟通读批次查询异常。"""
        raise RuntimeError("forced batch preparation failure")

    monkeypatch.setattr(attachment_service, "full_read_batches", broken_batches)
    db, gen = _db(client)
    try:
        result = asyncio.run(chat_service._rolling_full_read_summary(
            db, object(), base_url="http://unused", api_key=None, params=None,
            attachments=[], query="请通读全文",
        ))
    finally:
        db.close()
        gen.close()
    assert result is None


def test_o18_full_read_caps_batches_without_losing_next_batch_first_chunk(
    client, seeded_admin, monkeypatch
):
    """O18：达到批次数上限立即停；used 只含实际参与通读的分片，其余保持未读。"""
    db, gen = _db(client)
    try:
        conversation = Conversation(
            id="o18-conv", user_id=seeded_admin["id"], assistant_id=None,
            title="O18通读截断", kind="general",
        )
        attachment = ChatAttachment(
            id="o18-att", user_id=seeded_admin["id"], conversation_id="o18-conv",
            filename="长文档.txt", mime_type="text/plain", kind="file", size=20,
            storage_path="chat/o18/long.txt", chunk_count=8,
        )
        chunks = [
            ChatAttachmentChunk(
                id=f"o18-c{index}", attachment_id="o18-att", chunk_index=index,
                content=f"通读内容{index} " * 3, token_count=20, page_no=index + 1,
                section_title="",
            )
            for index in range(8)
        ]
        db.add_all([conversation, attachment, *chunks])
        db.commit()
        monkeypatch.setattr(attachment_full_read, "FULL_READ_BATCH_TOKENS", 1)
        monkeypatch.setattr(attachment_full_read, "FULL_READ_MAX_BATCHES", 3)
        row = db.get(ChatAttachment, "o18-att")
        batches = attachment_service.full_read_batches(db, [row])
        usage = attachment_service.full_read_usage(db, [row], "o18-conv")
    finally:
        db.close()
        gen.close()
    assert len(batches) == 3
    assert all("片段 4/8" not in batch for batch in batches)
    assert usage["used"]["o18-att"] == [0, 1, 2]
    assert usage["unread"]["o18-att"] == [3, 4, 5, 6, 7]
    assert usage["total"]["o18-att"] == 8
    assert usage["modes"]["o18-att"] == "full"
