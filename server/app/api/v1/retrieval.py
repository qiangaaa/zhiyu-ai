"""检索调试端点，供 P1 验证与 P2 对话复用。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import ok
from app.models import User
from app.services import retrieval_service

router = APIRouter(tags=["retrieval"])


class SearchRequest(BaseModel):
    """检索请求：知识库、查询文本与 top_k。"""
    kb_id: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=4, ge=1, le=20)


@router.post("/retrieval/search")
async def search(
    payload: SearchRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """在指定知识库内做向量检索并返回页码与得分。"""
    hits = await retrieval_service.search_kb(
        db, user, payload.kb_id, payload.query, payload.top_k
    )
    return ok([
        {
            "chunk_id": h.chunk_id,
            "document_id": h.document_id,
            "content": h.content,
            "page_no": h.page_no,
            "score": round(h.score, 4),
            "score_kind": getattr(h, "score_kind", "cosine"),  # K1：分数量纲
            # S3/D2：原始余弦分与元数据加权倍率，便于解释排序与核对阈值。
            "dense_score": None if h.dense_score is None else round(h.dense_score, 4),
            "meta_boost": round(h.meta_boost, 3),
        }
        for h in hits
    ])
