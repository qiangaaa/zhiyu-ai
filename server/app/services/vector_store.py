"""向量存储抽象 + BLOB 精确检索（P1）。"""
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.document import Document, DocumentChunk


@dataclass(frozen=True)
class SearchHit:
    """检索命中：切片、文档、正文、页码与得分。

    score_kind 标明分数量纲（K1）：dense=余弦 0~1、bm25=归一化 0~1、
    rrf=RRF×1000（无上限）、rerank=模型相关度。不同量纲不可直接比较，
    UI 展示与阈值判定必须先看 score_kind。
    """
    chunk_id: str
    document_id: str
    content: str
    page_no: int | None
    score: float
    score_kind: str = "cosine"
    # S3：原始 dense 余弦分数，供阈值判定。RRF 分数无上限不能做阈值，
    # 故无论融合与否都保留它；keyword-only 命中（dense 未召回）记 0.0。
    dense_score: float | None = None
    # D2：元数据加权倍率（1.0=未加权）。score 已被乘过该倍率，
    # 单独留一份便于调试端点解释「为什么这条排上来了」。
    meta_boost: float = 1.0


def encode_vector(values: list[float] | np.ndarray) -> bytes:
    """把浮点向量编码为小端 float32 字节，便于 BLOB 存储。"""
    return np.asarray(values, dtype="<f4").tobytes()


def decode_vector(blob: bytes) -> np.ndarray:
    """把 BLOB 解码为浮点向量，显式指定小端序。"""
    return np.frombuffer(blob, dtype="<f4")


class VectorStore(ABC):
    """向量存储抽象，便于替换实现而不动业务层。"""

    @abstractmethod
    def search(self, db: Session, kb_id: str, query: list[float], top_k: int = 4) -> list[SearchHit]:
        """按向量检索最相似的切片。"""
        raise NotImplementedError

    @abstractmethod
    def invalidate(self, kb_id: str) -> None:
        """文档变更后丢弃该知识库的缓存。"""
        raise NotImplementedError


@dataclass
class _CacheEntry:
    chunk_ids: list[str]
    document_ids: list[str]
    contents: list[str]
    page_nos: list[int | None]
    matrix: np.ndarray  # 已归一化，形状 (n, dim)
    loaded_at: float
    version: tuple = ()


class BlobVectorStore(VectorStore):
    """Exact cosine search over BLOB-encoded embeddings.

    Cache is a bounded LRU with a TTL. It lives in this process only — with
    multiple uvicorn workers each worker keeps its own copy, so a write in one
    worker won't invalidate another's cache until its TTL expires. Run the API
    with --workers 1 (see scripts/docker-start.sh) or add cross-process
    invalidation before scaling out.
    """

    MAX_KB = 8
    TTL_SECONDS = 300

    def __init__(self) -> None:
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()

    def invalidate(self, kb_id: str) -> None:
        self._cache.pop(kb_id, None)

    def warm(self, db: Session, kb_id: str) -> None:
        """Precompute the matrix after writes so the first search isn't cold.

        O-02: a 20k-chunk cold load measured 677ms, while warm queries are ~2ms.
        Call this after a document becomes ready, using a separate Session.
        """
        self.invalidate(kb_id)
        self._load(db, kb_id)

    def _load(self, db: Session, kb_id: str) -> _CacheEntry | None:
        row = db.execute(
            select(func.count(Document.id), func.max(Document.updated_at))
            .where(Document.kb_id == kb_id)
        ).one()
        version = (int(row[0] or 0), row[1])
        entry = self._cache.get(kb_id)
        if entry is not None:
            if time.monotonic() - entry.loaded_at <= self.TTL_SECONDS and entry.version == version:
                self._cache.move_to_end(kb_id)
                return entry
            self._cache.pop(kb_id, None)
        rows = db.execute(
            select(DocumentChunk).where(DocumentChunk.kb_id == kb_id).order_by(DocumentChunk.chunk_index)
        ).scalars().all()
        usable = [r for r in rows if r.embedding]
        if not usable:
            return None
        matrix = np.stack([decode_vector(r.embedding) for r in usable])
        # 防止零向量导致余弦计算除零。
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        matrix = matrix / norms
        entry = _CacheEntry(
            chunk_ids=[r.id for r in usable],
            document_ids=[r.document_id for r in usable],
            contents=[r.content for r in usable],
            page_nos=[r.page_no for r in usable],
            matrix=matrix,
            loaded_at=time.monotonic(),
            version=version,
        )
        self._cache[kb_id] = entry
        self._cache.move_to_end(kb_id)
        while len(self._cache) > self.MAX_KB:
            self._cache.popitem(last=False)  # 淘汰最久未使用的条目
        return entry

    def search(self, db: Session, kb_id: str, query: list[float], top_k: int = 4) -> list[SearchHit]:
        entry = self._load(db, kb_id)
        if entry is None:
            return []
        q = np.asarray(query, dtype="<f4")
        q_norm = np.linalg.norm(q)
        if q_norm == 0 or q.shape[0] != entry.matrix.shape[1]:
            return []
        q = q / q_norm
        scores = entry.matrix @ q
        k = min(top_k, len(scores))
        if k <= 0:
            return []
        # 先用 argpartition 取 top-k，再按得分降序排列。
        # R3：分数极接近时按 chunk_id 做确定性 tie-break，
        # 避免 argpartition/argsort 在并列边界给出不稳定顺序（近重复文档尤甚）。
        idx = np.argpartition(-scores, k - 1)[:k]
        idx = sorted(
            idx.tolist(),
            key=lambda i: (-float(scores[i]), entry.chunk_ids[i]),
        )
        return [
            SearchHit(
                chunk_id=entry.chunk_ids[i],
                document_id=entry.document_ids[i],
                content=entry.contents[i],
                page_no=entry.page_nos[i],
                score=float(scores[i]),
                dense_score=float(scores[i]),
            )
            for i in idx
        ]


# 进程级默认存储。单机部署下无状态即可；
# 文档写入时由文档服务显式失效缓存。
vector_store: VectorStore = BlobVectorStore()
