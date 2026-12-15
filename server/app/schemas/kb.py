from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.db_limits import check_db_bytes


class KnowledgeBaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None
    chunk_size: int
    chunk_overlap: int
    embedding_model: str
    embedding_dim: int
    doc_count: int
    size_bytes: int
    created_at: datetime


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    chunk_size: int = Field(default=500, ge=100, le=2000)
    chunk_overlap: int = Field(default=50, ge=0, le=500)

    @field_validator("name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("名称不能为空")
        return check_db_bytes(v, 120, "知识库名称") or v

    @field_validator("description")
    @classmethod
    def _description_bytes(cls, v: str | None) -> str | None:
        return check_db_bytes(v, 500, "知识库描述")

    @model_validator(mode="after")
    def _overlap_not_too_large(self):
        """P1-2：overlap 不得超过 chunk_size 的一半。

        否则 step=chunk_size-overlap 会退化到 1，5000 字切出 4501 块，
        随后全量 add + embed 导致 OOM / 库膨胀。
        """
        if self.chunk_overlap > self.chunk_size // 2:
            raise ValueError("重叠长度不能超过切片长度的一半（避免切片数爆炸）")
        return self


class KnowledgeBasePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    chunk_size: int | None = Field(default=None, ge=100, le=2000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=500)

    @field_validator("name")
    @classmethod
    def _not_blank(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("名称不能为空")
        return check_db_bytes(v, 120, "知识库名称") or v

    @field_validator("description")
    @classmethod
    def _description_bytes(cls, v: str | None) -> str | None:
        return check_db_bytes(v, 500, "知识库描述")

    @model_validator(mode="after")
    def _overlap_not_too_large(self):
        """同创建：只改一个字段时也要保证 overlap <= chunk_size//2。"""
        if (
            self.chunk_overlap is not None
            and self.chunk_size is not None
            and self.chunk_overlap > self.chunk_size // 2
        ):
            raise ValueError("重叠长度不能超过切片长度的一半（避免切片数爆炸）")
        return self


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kb_id: str
    filename: str
    size: int
    mime_type: str | None
    status: str
    error_msg: str | None
    page_count: int | None
    text_page_count: int | None
    chunk_count: int
    created_at: datetime


class UploadResult(BaseModel):
    document_id: str
    task_id: str
    filename: str


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    type: str
    status: str
    progress: int
    error_msg: str | None
    doc_id: str | None
    created_at: datetime
