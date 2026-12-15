"""S2 端到端：文档流水线用结构化切块并写入元数据列。"""
import asyncio

from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import Document, DocumentChunk, KnowledgeBase, TaskRecord, User
from app.models.base import new_id
from app.services import document_service


def test_pipeline_writes_structured_metadata(client, tmp_path, monkeypatch):
    """上传 Markdown → 处理 → 切片带 section_path/content_type/char 位置。"""
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        from app.core.security import hash_password
        owner = db.execute(select(User)).scalars().first()
        if owner is None:
            owner = User(
                id=new_id(), username="struct-owner",
                password_hash=hash_password("test-pass-123"),
                display_name="结构测试", role="admin",
            )
            db.add(owner)
            db.commit()
        kb = KnowledgeBase(
            id=new_id(), owner_id=owner.id, name="结构测试库",
            description=None, chunk_size=500, chunk_overlap=50,
            embedding_model=settings.embedding_model_name,
            embedding_dim=settings.embedding_dim,
        )
        db.add(kb)
        db.commit()

        # 直接写样例文件到 upload_dir（client fixture 的 tmp_path 不是 upload_dir，
        # 用 monkeypatch 把 upload_dir 指到 tmp_path 下的子目录）。
        root = tmp_path / "uploads"
        root.mkdir(exist_ok=True)
        monkeypatch.setattr(settings, "upload_dir", str(root))
        storage = f"struct/{new_id()}_demo.md"
        dest = root / storage
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            "# 制度\n\n## 第二章 餐补\n第 5 类餐补\n45 元，适用于出差人员。\n",
            encoding="utf-8",
        )

        doc = Document(
            id=new_id(), kb_id=kb.id, filename="demo.md",
            size=dest.stat().st_size, mime_type="text/markdown",
            status="pending", storage_path=storage, chunk_count=0,
        )
        task = TaskRecord(
            id=new_id(), type="upload", status="pending", progress=0,
            user_id=owner.id, doc_id=doc.id,
        )
        db.add_all([doc, task])
        db.commit()

        # 用假向量避免真实 API；维度与 settings 一致即可。
        async def fake_embed(texts):
            return [[0.0] * settings.embedding_dim for _ in texts]
        monkeypatch.setattr(document_service.embedding, "embed_texts", fake_embed)

        asyncio.run(document_service.process_document(db, doc.id, task.id))

        chunks = db.execute(
            select(DocumentChunk).where(DocumentChunk.document_id == doc.id)
        ).scalars().all()
        assert chunks, "应切出切片"
        assert all(c.content_type == "text" for c in chunks)
        assert any("第二章 餐补" in c.section_path for c in chunks)
        assert any("demo.md > 第二章 餐补" in c.content for c in chunks)
        assert any(c.char_start is not None and c.char_end is not None for c in chunks)
        # 关键：答案完整在一块里（不跨片）。
        assert any("第 5 类餐补" in c.content and "45 元" in c.content for c in chunks)
        doc_after = db.get(Document, doc.id)
        assert doc_after.status == "ready"
        assert doc_after.chunk_count == len(chunks)
    finally:
        db.close()
