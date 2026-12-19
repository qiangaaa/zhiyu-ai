"""文档流水线编排：解析 → 切片 → 嵌入 → 落库 → 就绪或失败。"""
import logging
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.responses import BizError
from app.models import Document, DocumentChunk, KnowledgeBase, TaskRecord
from app.models.base import new_id
from app.services import embedding, notification_service, parsing, retrieval_service
from app.services.keyword_store import keyword_store
from app.services.vector_store import encode_vector, vector_store

logger = logging.getLogger("zhiyu.document")


def _warm_cache(kb_id: str, bind) -> None:
    """O-02：在独立 Session 与线程中预热向量缓存，失败不影响主流程。"""
    try:
        with Session(bind=bind) as warm_db:
            vector_store.warm(warm_db, kb_id)
    except Exception:  # noqa: BLE001 中文注释由上一行提供
        logger.warning("vector cache warm failed for kb=%s", kb_id, exc_info=True)


def refresh_kb_embedding_snapshot_if_current(db: Session, kb_id: str) -> bool:
    """当该知识库全部 ready 文档都已用当前嵌入模型重建时，刷新 KB 的快照标记。

    只重建部分文档时保持旧标记，避免把新旧嵌入向量混在同一 KB 却当作可用索引。
    """
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        return False
    rows = db.execute(
        select(
            Document.id, Document.status, Document.embedding_model,
            Document.embedding_dim,
        ).where(Document.kb_id == kb_id)
    ).all()
    if not rows or not any(status == "ready" for _id, status, _model, _dim in rows):
        return False
    # N3：以实际 document_chunks 行判定“仍持分片”，不再用 chunk_count 代理或
    # 无条件阻断无分片在途文档；孤儿在途无分片不会永久拖住 KB，持旧分片才会阻断。
    chunk_doc_ids = set(db.execute(
        select(DocumentChunk.document_id).where(DocumentChunk.kb_id == kb_id).distinct()
    ).scalars().all())
    for doc_id, status, model, dim in rows:
        if (status == "ready" or doc_id in chunk_doc_ids) and (
            model != settings.embedding_model_name or dim != settings.embedding_dim
        ):
            return False
    if kb.embedding_model != settings.embedding_model_name or kb.embedding_dim != settings.embedding_dim:
        kb.embedding_model = settings.embedding_model_name
        kb.embedding_dim = settings.embedding_dim
        db.flush()
    return True


def invalidate_kb_caches(kb_id: str) -> None:
    """Y1：知识库/文档数据提交成功后再失效检索缓存，避免并发读回填旧数据。"""
    vector_store.invalidate(kb_id)
    keyword_store.invalidate(kb_id)
    retrieval_service.invalidate_article_index(kb_id)


def _user_facing_error(exc: Exception) -> str:
    """把异常转成面向用户的中文提示，绝不回显路径等敏感信息。"""
    if isinstance(exc, BizError):
        return exc.message
    if isinstance(exc, parsing.ScanOnlyPdfError):
        return str(exc)
    # F-01：嵌入配置错误不能被误报为文档损坏。
    # 该消息仅含期望/实际维度，不含文件路径。
    if isinstance(exc, embedding.EmbeddingError):
        return str(exc)
    if isinstance(exc, ValueError):
        return str(exc)
    # 表格/PPT 解析依赖缺失时给出可操作的提示，而不是笼统的「文件损坏」。
    if isinstance(exc, ModuleNotFoundError):
        missing = exc.name or ""
        hint = {
            "openpyxl": "解析 XLSX 需要 openpyxl",
            "xlrd": "解析 XLS 需要 xlrd",
            "pptx": "解析 PPTX 需要 python-pptx",
        }.get(missing)
        if hint:
            logger.warning("文档解析依赖缺失：%s", missing)
            return f"{hint}，请联系管理员安装后重试"
    logger.exception("document pipeline failed")
    return "文档解析失败，请确认文件未损坏、未加密"


async def process_document(db: Session, doc_id: str, task_id: str) -> None:
    """处理单个文档的完整流水线，逐阶段更新任务进度。"""
    doc = db.get(Document, doc_id)
    task = db.get(TaskRecord, task_id)
    if doc is None or task is None:
        return
    kb = db.get(KnowledgeBase, doc.kb_id)
    try:
        task.status = "running"
        task.progress = 10
        doc.status = "parsing"
        db.commit()

        root = Path(settings.upload_dir).resolve()
        file_path = (root / doc.storage_path).resolve()
        if not file_path.is_relative_to(root):
            raise ValueError("文件路径不合法")
        # B1：解析与切片是 CPU 密集操作，放到线程池执行，
        # 避免大文档阻塞登录、检索、上传等其他请求。
        parsed = await run_in_threadpool(
            parsing.parse_document, str(file_path), doc.mime_type, doc.filename
        )
        doc.page_count = parsed.page_count
        doc.text_page_count = parsed.text_page_count
        task.progress = 30
        doc.status = "chunking"
        db.commit()

        # S2：结构化切块——按标题分章节、段落/表格行聚合，保留出处元数据。
        chunks = await run_in_threadpool(
            parsing.chunk_pages_structured,
            parsed.pages, kb.chunk_size, kb.chunk_overlap, doc.filename,
        )
        if not chunks:
            raise ValueError("未切出任何有效文本块")
        task.progress = 50
        doc.status = "embedding"
        db.commit()

        vectors = await embedding.embed_texts([c.content for c in chunks])
        task.progress = 80
        db.commit()

        # 重建索引时先清掉旧切片。
        db.query(DocumentChunk).filter_by(document_id=doc_id).delete()
        for chunk, vec in zip(chunks, vectors):
            db.add(DocumentChunk(
                id=new_id(),
                document_id=doc_id,
                kb_id=doc.kb_id,
                chunk_index=chunk.index,
                content=chunk.content,
                page_no=chunk.page_no,
                # 注意：这里记的是字符数而非分词器 token 数（C3）。
                # 真正的 token 计数需引入分词器，推迟到 P2。
                token_count=len(chunk.content),
                # S2 结构化元数据
                section_path=chunk.section_path,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                content_type=chunk.content_type,
                embedding=encode_vector(vec),
            ))
        doc.chunk_count = len(chunks)
        doc.embedding_model = settings.embedding_model_name
        doc.embedding_dim = settings.embedding_dim
        doc.status = "ready"
        doc.error_msg = None
        task.status = "success"
        task.progress = 100
        _recompute_kb_stats(db, doc.kb_id)
        refresh_kb_embedding_snapshot_if_current(db, doc.kb_id)
        db.commit()
        # Y1：缓存失效必须发生在 commit 成功之后，否则并发读可能把旧数据
        # 回填进缓存并在整个 TTL 内继续使用。
        invalidate_kb_caches(doc.kb_id)
        # O-02：在事件循环外预热缓存，让首次检索不必承担
        # 冷加载开销；预热失败不影响主流程。
        await run_in_threadpool(_warm_cache, doc.kb_id, db.get_bind())
        # P3 W2：文档就绪通知。主流程已提交，通知失败只记日志。
        notification_service.notify(
            db, user_id=task.user_id, notify_type="kb_ready",
            content=f"《{doc.filename}》已建立索引，可在知识库中使用",
        )
    except Exception as exc:  # noqa: BLE001 中文注释由上一行提供 - record failure for the user to see
        db.rollback()
        doc = db.get(Document, doc_id)
        task = db.get(TaskRecord, task_id)
        message = _user_facing_error(exc)
        if doc is not None:
            doc.status = "failed"
            doc.error_msg = message[:500]
        if task is not None:
            task.status = "failed"
            task.error_msg = message[:500]
        db.commit()
        # P3 W2：文档失败通知，同样不影响主流程。
        if doc is not None and task is not None:
            notification_service.notify(
                db, user_id=task.user_id, notify_type="kb_failed",
                content=f"《{doc.filename}》处理失败：{message[:200]}",
            )


def _recompute_kb_stats(db: Session, kb_id: str) -> None:
    """重算知识库统计：文档数与字节数只计就绪文档。"""
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        return
    ready = select(Document).where(Document.kb_id == kb_id, Document.status == "ready").subquery()
    count = db.execute(select(func.count()).select_from(ready)).scalar_one()
    total = db.execute(select(func.coalesce(func.sum(ready.c.size), 0))).scalar_one()
    kb.doc_count = int(count)
    kb.size_bytes = int(total)


def delete_document(db: Session, doc: Document) -> None:
    kb_id = doc.kb_id
    db.query(DocumentChunk).filter_by(document_id=doc.id).delete()
    db.query(TaskRecord).filter_by(doc_id=doc.id).delete()
    db.delete(doc)
    db.flush()
    _recompute_kb_stats(db, kb_id)
    refresh_kb_embedding_snapshot_if_current(db, kb_id)


def delete_knowledge_base(db: Session, kb: KnowledgeBase) -> list[str]:
    """返回待清理的存储路径，由 API 在事务提交后删除。"""
    kb_id = kb.id
    paths = [
        row[0] for row in db.execute(
            select(Document.storage_path).where(Document.kb_id == kb_id)
        ).all()
    ]
    doc_ids = db.execute(select(Document.id).where(Document.kb_id == kb_id)).scalars().all()
    for did in doc_ids:
        db.query(DocumentChunk).filter_by(document_id=did).delete()
        db.query(TaskRecord).filter_by(doc_id=did).delete()
    db.query(Document).filter_by(kb_id=kb_id).delete()
    db.delete(kb)
    return paths
