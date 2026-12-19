"""S 系列审核回归：截断/标题、引用对齐、重试附件签名、continue 连续读取与旧 et 异常。"""
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.core.database import get_db
from app.models import ChatAttachment, ChatAttachmentChunk, Conversation, Message
from app.services import (
    attachment_context,
    attachment_service,
    attachment_storage,
    chat_service,
    general_knowledge_service,
    parsing,
    query_rewrite,
    retrieval_service,
)
from app.services.vector_store import SearchHit


def _db(client):
    """取与测试客户端同库的 Session；调用方负责关闭。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen), gen


def test_s1_exact_page_limit_with_more_text_marks_truncated(tmp_path, monkeypatch):
    """S1：页面恰好用满索引字符上限且后面还有正文时，truncated 必须为 True。"""
    limit = attachment_storage.MAX_INDEXED_CHARS
    parsed_more = SimpleNamespace(pages=[
        SimpleNamespace(page_no=1, text="甲" * limit),
        SimpleNamespace(page_no=2, text="乙"),
    ])
    monkeypatch.setattr(attachment_storage.parsing, "parse_document", lambda *_a, **_k: parsed_more)
    pages, truncated, total = attachment_storage._parse_pages(
        tmp_path / "exact.pdf", "exact.pdf", "application/pdf",
    )
    assert total == limit
    assert len(pages) == 1
    assert truncated is True

    parsed_empty_tail = SimpleNamespace(pages=[
        SimpleNamespace(page_no=1, text="甲" * limit),
        SimpleNamespace(page_no=2, text="   "),
    ])
    monkeypatch.setattr(attachment_storage.parsing, "parse_document", lambda *_a, **_k: parsed_empty_tail)
    _pages, trailing_blank_truncated, _total = attachment_storage._parse_pages(
        tmp_path / "exact2.pdf", "exact2.pdf", "application/pdf",
    )
    assert trailing_blank_truncated is False


def test_s1_chunk_cap_sets_truncated_and_summary_does_not_claim_full_index(monkeypatch):
    """S1：第 241 个非空段触发截断；摘要不能仍写成完整 200000 字。"""
    max_chunks = attachment_storage.MAX_ATTACHMENT_CHUNKS
    raw = [
        SimpleNamespace(index=index, content=f"第{index}段正文内容", page_no=1)
        for index in range(max_chunks + 2)
    ]
    monkeypatch.setattr(attachment_storage.parsing, "chunk_pages", lambda *_a, **_k: raw)
    pages = [SimpleNamespace(text="甲" * attachment_storage.MAX_INDEXED_CHARS)]
    chunks, truncated = attachment_storage._build_chunks_with_meta(pages, "long.txt")
    assert len(chunks) == max_chunks
    assert truncated is True
    summary = attachment_storage._file_summary("long.txt", pages, len(chunks), truncated)
    assert "部分内容" in summary
    assert "200000" not in summary
    assert len(summary) <= attachment_storage.HISTORY_SUMMARY_CHARS


def _long_document_chunk():
    """构造一个含两个无空格章节标题的跨章原片，供 S2 拆分测试使用。"""
    return (
        "第一章总则\n本章规定总则内容，适用于所有成员。\n"
        "第二部分 合同\n本合同条款自签署之日起生效，双方应当遵守。"
    )


def test_s2_relaxed_headings_and_chunk_boundaries(monkeypatch):
    """S2：识别无分隔章节标题，并在标题边界拆块，section_title 不再叠到后一章。"""
    assert attachment_storage._heading_from_line("第一章总则") == "第一章总则"
    assert attachment_storage._heading_from_line("第一部分 总则") == "第一部分 总则"
    assert attachment_storage._heading_from_line("第一部手机说明") == ""
    spans = attachment_storage._heading_spans(_long_document_chunk())
    assert [title for title, _offset in spans] == ["第一章总则", "第二部分 合同"]
    assert spans[1][1] > 0

    raw = [SimpleNamespace(index=0, content=_long_document_chunk(), page_no=1)]
    monkeypatch.setattr(attachment_storage.parsing, "chunk_pages", lambda *_a, **_k: raw)
    chunks, truncated = attachment_storage._build_chunks_with_meta([], "制度.txt")
    assert truncated is False
    assert [chunk["section_title"] for chunk in chunks] == ["第一章总则", "第二部分 合同"]
    assert [chunk["index"] for chunk in chunks] == [0, 1]
    assert len(chunks) == 2
    assert "第二章" not in chunks[0]["content"]


def test_s2_outline_sections_do_not_overlap_after_split(client, seeded_admin):
    """S2：按标题拆块后的目录区间应连续且互不重叠。"""
    db, gen = _db(client)
    try:
        attachment = ChatAttachment(
            id="s2-att", user_id=seeded_admin["id"], filename="制度.txt",
            mime_type="text/plain", kind="file", size=32,
            storage_path="chat/s2/制度.txt", chunk_count=2,
        )
        first, second = attachment_storage._chunk_segments(_long_document_chunk())
        db.add_all([
            attachment,
            ChatAttachmentChunk(
                id="s2-c0", attachment_id="s2-att", chunk_index=0, content=first,
                token_count=20, page_no=1, section_title="第一章总则",
            ),
            ChatAttachmentChunk(
                id="s2-c1", attachment_id="s2-att", chunk_index=1, content=second,
                token_count=20, page_no=1, section_title="第二部分 合同",
            ),
        ])
        db.commit()
        outline = attachment_service.outline(db, attachment)
    finally:
        db.close()
        gen.close()
    sections = outline["sections"]
    assert [section["title"] for section in sections] == ["第一章总则", "第二部分 合同"]
    assert [(s["start_index"], s["end_index"]) for s in sections] == [(0, 0), (1, 1)]


def _hit(chunk_id: str, content: str) -> SearchHit:
    """构造最小 SearchHit，供 S3/S5 单元测试使用。"""
    return SearchHit(chunk_id, "doc-s", content, 1, 0.9, "rrf", 0.8)


def test_s3_prompt_and_refs_share_same_clipped_hits():
    """S3：空命中被过滤、后续命中按预算截断，prompt 与 refs 用同一组 hits/编号。"""
    hits = [
        _hit("empty", "   "),
        _hit("first", "甲" * 5000),
        _hit("second", "乙" * 2000),
        _hit("third", "丙" * 100),
    ]
    prompt, clipped = general_knowledge_service.build_system_prompt_and_hits(hits, "2026-12-19 09:00:00")
    assert prompt is not None
    assert [hit.chunk_id for hit in clipped] == ["first", "second"]
    assert len(clipped[0].content) == 5000
    assert len(clipped[1].content) == 1000
    assert "甲" * 5000 in prompt and "乙" * 1000 in prompt
    assert "丙" not in prompt
    assert "《" not in prompt


def test_s17_same_content_different_attachments_creates_new_user_message(client, seeded_admin):
    """S17：最后一条 user 同文但附件集合不同，重试不能复用旧消息/绑定新附件。"""
    db, gen = _db(client)
    try:
        conversation = Conversation(
            id="s17-conv", user_id=seeded_admin["id"], assistant_id=None,
            title="S17重试附件", kind="general",
        )
        old_message = Message(
            id="s17-m1", conversation_id="s17-conv", role="user", content="同样的问题",
        )
        old_attachment = ChatAttachment(
            id="s17-a", user_id=seeded_admin["id"], conversation_id="s17-conv",
            message_id="s17-m1", filename="旧附件-a.txt", mime_type="text/plain",
            kind="file", size=4, storage_path="chat/s17/a.txt", chunk_count=0,
        )
        new_attachment = ChatAttachment(
            id="s17-b", user_id=seeded_admin["id"], filename="新附件-b.txt",
            mime_type="text/plain", kind="file", size=4,
            storage_path="chat/s17/b.txt", chunk_count=0,
        )
        db.add_all([conversation, old_message, old_attachment, new_attachment])
        db.commit()
        chat_service._persist_user_message(db, conversation, "同样的问题", [new_attachment], None)
        messages = db.query(Message).filter_by(conversation_id="s17-conv").order_by(
            Message.created_at.asc(), Message.id.asc()
        ).all()
        assert len(messages) == 2
        assert messages[0].id == "s17-m1"
        assert db.get(ChatAttachment, "s17-a").message_id == "s17-m1"
        assert db.get(ChatAttachment, "s17-b").message_id == messages[1].id
    finally:
        db.close()
        gen.close()


def test_s18_continue_selection_stops_at_first_over_budget_chunk():
    """S18：continue 模式超预算立即停，不跳过当前大片段去读后面的小片段。"""
    chunks = [
        SimpleNamespace(chunk_index=0, token_count=100, content="第一段"),
        SimpleNamespace(chunk_index=1, token_count=1000, content="第二段太大"),
        SimpleNamespace(chunk_index=2, token_count=100, content="第三段较小"),
    ]
    # 每片实际成本是 token_count + 元数据预留 80：第一段 180，第二段 1080 超预算。
    selected = attachment_context._select_in_order(chunks, 380, stop_on_overflow=True)
    assert [chunk.chunk_index for chunk in selected] == [0]
    # 手动选片默认行为保留：超预算可跳过，继续挑选后面较小的片段。
    manual = attachment_context._select_in_order(chunks, 380)
    assert [chunk.chunk_index for chunk in manual] == [0, 2]


def test_s4_legacy_et_errors_are_logged_and_not_misreported(tmp_path, monkeypatch):
    """S4：旧 .et OLE2 解析异常要记录且区分加密/损坏，不能再静默或建议另存为 pptx。"""
    path = tmp_path / "legacy.et"
    path.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"test")

    def encrypted(_path):
        """模拟 xlrd 遇到加密工作簿。"""
        raise RuntimeError("Workbook is encrypted")

    warnings: list[str] = []
    monkeypatch.setattr(
        parsing.logger, "warning",
        lambda message, *args: warnings.append(message % args if args else message),
    )
    monkeypatch.setattr(parsing, "_parse_xls", encrypted)
    with pytest.raises(ValueError) as exc_info:
        parsing._parse_wps(str(path))
    assert "加密" in str(exc_info.value)
    assert ".xlsx" in str(exc_info.value)
    assert "pptx" not in str(exc_info.value)
    assert any("旧版 .et OLE2 解析失败" in message for message in warnings)

    def corrupt(_path):
        """模拟 xlrd 遇到损坏文件。"""
        raise RuntimeError("Unsupported format, or corrupt file")

    monkeypatch.setattr(parsing, "_parse_xls", corrupt)
    with pytest.raises(ValueError) as exc_info:
        parsing._parse_wps(str(path))
    assert "解析失败" in str(exc_info.value)
    assert ".xlsx" in str(exc_info.value)
    assert "pptx" not in str(exc_info.value)


def test_s5_exact_only_exempts_abstain_for_legal_or_book_intent(monkeypatch):
    """S5：普通问句的条号噪声不豁免阈值；书名/法规意图仍保留 exact 证据。"""
    monkeypatch.setattr(settings, "retrieval_min_score", 0.5)
    exact_hit = SearchHit("exact-1", "doc", "第一条建议是尽快上线", 1, 0.95, "exact", None)
    assert query_rewrite.is_legal_reference_query("第一条建议是什么") is False
    assert query_rewrite.is_legal_reference_query("《民法典》第一条") is True
    assert query_rewrite.is_legal_reference_query("劳动合同法第五十条") is True
    assert retrieval_service.should_abstain([exact_hit], exact_exempt=False) is True
    assert retrieval_service.should_abstain([exact_hit], exact_exempt=True) is False
