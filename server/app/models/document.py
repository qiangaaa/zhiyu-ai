"""知识库、文档、切片与任务记录四张表。"""
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, LargeBinary, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import IdMixin, TimestampMixin


class KnowledgeBase(IdMixin, TimestampMixin, Base):
    """知识库：保存切片配置与建库时的嵌入模型快照。"""
    __tablename__ = "knowledge_bases"

    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(String(500))
    chunk_size: Mapped[int] = mapped_column(Integer, default=500)
    chunk_overlap: Mapped[int] = mapped_column(Integer, default=50)
    # 建库时的嵌入模型快照；后续模型变更时
    # 可据此标记知识库需重建索引（规格 §4/§5）。
    embedding_model: Mapped[str] = mapped_column(String(160))
    embedding_dim: Mapped[int] = mapped_column(Integer)
    doc_count: Mapped[int] = mapped_column(Integer, default=0)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)


class Document(IdMixin, TimestampMixin, Base):
    """上传文档：状态机与解析结果。"""
    __tablename__ = "documents"

    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    storage_path: Mapped[str] = mapped_column(String(500))
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    mime_type: Mapped[str | None] = mapped_column(String(120))
    # 状态：上传中 / 解析中 / 切片中 / 嵌入中 / 就绪 / 失败
    status: Mapped[str] = mapped_column(String(20), default="uploading")
    error_msg: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None] = mapped_column(Integer)
    text_page_count: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    # 最近一次成功嵌入该文档时使用的模型快照；旧文档为空，重建后才会刷新 KB 标记。
    embedding_model: Mapped[str | None] = mapped_column(String(160))
    embedding_dim: Mapped[int | None] = mapped_column(Integer)


class DocumentChunk(IdMixin, Base):
    """文档切片：正文、页码与 BLOB 向量。"""
    __tablename__ = "document_chunks"

    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    page_no: Mapped[int | None] = mapped_column(Integer)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    # S2 结构化切块元数据：出处路径、原文字符位置、块类型。
    # section_path 用 Text 而非 String(n)——达梦默认按字节计长，中文标题易超限。
    section_path: Mapped[str] = mapped_column(Text, default="", server_default="")
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(16), default="text", server_default="text")
    # float32 小端字节，参见 services/vector_store.py
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary())
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())


class TaskRecord(IdMixin, TimestampMixin, Base):
    """解析任务记录，供前端轮询进度。"""
    __tablename__ = "task_records"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    doc_id: Mapped[str | None] = mapped_column(String(36), index=True)
    type: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    error_msg: Mapped[str | None] = mapped_column(Text)
