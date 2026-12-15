"""Rerank 适配器：Xinference/TEI 的 /v1/rerank 客户端（S1 混合检索）。

OpenAI 兼容端不提供 rerank，需独立端点。任何失败（超时/不可用/格式异常）
都降级回退原顺序，记 warning 但不阻塞对话。
"""
import logging

import httpx

from app.core.config import settings
from app.services.vector_store import SearchHit

logger = logging.getLogger("zhiyu.rerank")


async def rerank_hits(query: str, hits: list[SearchHit], top_n: int) -> list[SearchHit]:
    """对候选切片精排，返回 top_n；失败时原样返回前 top_n。"""
    if not hits or not settings.rerank_enabled:
        return hits[:top_n]
    url = settings.rerank_base_url.rstrip("/") + "/rerank"
    texts = [h.content for h in hits]
    try:
        async with httpx.AsyncClient(timeout=settings.rerank_timeout_seconds) as client:
            resp = await client.post(
                url,
                json={
                    "model": settings.rerank_model_name,
                    "query": query,
                    "documents": texts,
                    "top_n": min(top_n, len(hits)),
                },
            )
            resp.raise_for_status()
            data = resp.json()
        # Xinference/TEI 返回 [{"index": n, "relevance_score": x}, ...]
        results = data.get("results") or data.get("data") or []
        if not results:
            raise ValueError("rerank 返回空结果")
        ranked = sorted(
            results,
            key=lambda r: r.get("relevance_score", r.get("score", 0)),
            reverse=True,
        )
        out: list[SearchHit] = []
        for item in ranked:
            idx = int(item.get("index", 0))
            if 0 <= idx < len(hits):
                hit = hits[idx]
                out.append(SearchHit(
                    chunk_id=hit.chunk_id, document_id=hit.document_id,
                    content=hit.content, page_no=hit.page_no,
                    score=float(item.get("relevance_score", item.get("score", hit.score))),
                    score_kind="rerank",
                    # S3：保留 dense 侧余弦分，阈值判定不能被 rerank 分数覆盖。
                    dense_score=hit.dense_score,
                ))
            if len(out) >= top_n:
                break
        return out
    except Exception as exc:  # noqa: BLE001 降级：任何异常都回退原顺序
        logger.warning(
            "rerank 不可用，回退 RRF 顺序：%s: %s", type(exc).__name__, str(exc)[:160]
        )
        return hits[:top_n]
