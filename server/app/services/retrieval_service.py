"""检索服务：供 /retrieval/search 调试与 P2 对话复用同一套逻辑。"""
from sqlalchemy.orm import Session

from app.adapters.rerank import rerank_hits
from app.core.config import settings
from app.core.responses import BizError
from app.models import Document, KnowledgeBase, User
from app.services import embedding, query_rewrite
from app.services.keyword_store import keyword_store
from app.services.vector_store import SearchHit, vector_store

# 白名单变量：只替换这三种，禁止用户自定义模板变量造成注入。
ALLOWED_VARIABLES = ("{用户输入}", "{知识库检索结果}", "{当前时间}")


def rrf_fuse(
    dense: list[SearchHit], keyword: list[SearchHit], k: int = 60,
    dense_weight: float = 0.7, keyword_weight: float = 0.3,
) -> list[SearchHit]:
    """加权 RRF 融合两路召回，按 chunk_id 去重。

    score 在 RRF 阶段仅用于排序（权重×1/(k+rank) 之和），最终 score 设为
    RRF 分数（×1000 便于观察），原始语义分数丢失——这是 RRF 的固有特性：
    跨编码器分数不可比，只比排名。D2：dense 权重更高可抑制关键词泛化词噪声。
    """
    rank_score: dict[str, float] = {}
    by_id: dict[str, SearchHit] = {}
    for hits, weight in ((dense, dense_weight), (keyword, keyword_weight)):
        for rank, hit in enumerate(hits, start=1):
            rank_score[hit.chunk_id] = rank_score.get(hit.chunk_id, 0.0) + weight / (k + rank)
            by_id.setdefault(hit.chunk_id, hit)
    ordered = sorted(rank_score, key=lambda cid: -rank_score[cid])
    return [
        SearchHit(
            chunk_id=cid, document_id=by_id[cid].document_id,
            content=by_id[cid].content, page_no=by_id[cid].page_no,
            score=rank_score[cid] * 1000,
            score_kind="rrf",
            # S3：保留 dense 侧余弦分供阈值判定（RRF 分数无上限不能做阈值）。
            # dense 先遍历 + setdefault，故 dense 命中取到余弦分，
            # keyword-only 命中自然为 None。
            dense_score=by_id[cid].dense_score,
        )
        for cid in ordered
    ]


def _document_names(db: Session, hits: list[SearchHit]) -> dict[str, str]:
    """取候选切片的文档名，供元数据加权（D2）。

    逐条主键 get：候选池 ≤ 40 且同一文档只取一次，比一条 IN 查询更省事，
    也让测试替身不必实现 execute()。文档被删时返回空串（不参与加权）。
    """
    names: dict[str, str] = {}
    for hit in hits:
        if hit.document_id in names:
            continue
        doc = db.get(Document, hit.document_id)
        names[hit.document_id] = getattr(doc, "filename", "") or ""
    return names


async def search_kb(
    db: Session, user: User, kb_id: str, query: str, top_k: int = 4,
    history_queries: list[str] | None = None,
) -> list[SearchHit]:
    """校验归属后检索；跨用户访问一律 404。混合检索可一键回退纯向量。

    history_queries 按由近到远传，只用于多轮指代补全（D2）；单轮检索传 None。
    """
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None or kb.owner_id != user.id:
        raise BizError(404, "知识库不存在")
    # R3：索引 stale 校验。换模型后旧向量与新 query 语义不可比，
    # 返回带分数的结果比"搜不到"更危险（用户会当真）。明确拒绝并提示重建。
    if kb.embedding_model != settings.embedding_model_name or kb.embedding_dim != settings.embedding_dim:
        raise BizError(
            409,
            f"知识库索引已过期：建库模型 {kb.embedding_model}({kb.embedding_dim}维) "
            f"与当前 {settings.embedding_model_name}({settings.embedding_dim}维) 不一致；"
            "请在知识库管理页重新上传或重建索引后再检索",
        )
    # D2：改写只影响检索用文本（embedding/BM25/rerank），不影响落库的原始提问。
    rewritten = (
        query_rewrite.rewrite(query, history_queries)
        if settings.retrieval_rewrite_enabled
        else query_rewrite.RewrittenQuery(text=query, original=query)
    )
    vectors = await embedding.embed_texts([rewritten.text])
    dense = vector_store.search(db, kb_id, vectors[0], settings.retrieval_dense_top_k)
    pool = max(top_k, settings.retrieval_final_top_k)
    if settings.hybrid_enabled:
        keyword = keyword_store.search(db, kb_id, rewritten.text, settings.retrieval_keyword_top_k)
        candidates = rrf_fuse(
            dense, keyword,
            dense_weight=settings.retrieval_dense_weight,
            keyword_weight=settings.retrieval_keyword_weight,
        )[:pool]
    else:
        candidates = dense[:pool]
    # D2：元数据加权放在融合之后、rerank 之前——没有 rerank 模型时它是唯一
    # 能纠正「P3 的问题命中 P2 文档」这类阶段错配的信号；有模型时先粗排再精排。
    if settings.retrieval_meta_weight_enabled:
        candidates = query_rewrite.apply_metadata_boost(
            candidates, _document_names(db, candidates), rewritten,
            stage_boost=settings.retrieval_meta_stage_boost,
            stage_family_boost=settings.retrieval_meta_stage_family_boost,
            stage_conflict=settings.retrieval_meta_stage_conflict,
            name_boost=settings.retrieval_meta_name_boost,
        )
    if settings.rerank_enabled:
        candidates = await rerank_hits(rewritten.text, candidates, settings.retrieval_final_top_k)
    return candidates[:top_k]


def should_abstain(hits: list[SearchHit]) -> bool:
    """S3 阈值拒答：候选池里没有任何向量证据达到阈值就拒答。

    用 dense_score 而非 score——hybrid 的 RRF 分数无上限、不可比。
    keyword-only 命中（dense_score=None）不算向量证据，因为 BM25 归一化分
    与余弦不同量纲，拿它做阈值会把噪声当依据。
    """
    if settings.retrieval_min_score <= 0:
        return False
    dense_scores = [h.dense_score for h in hits if h.dense_score is not None]
    if not dense_scores:
        return True
    return max(dense_scores) < settings.retrieval_min_score


def truncate_at_sentence(text: str, limit: int = 1200) -> str:
    """按句末截断，不硬切字符（D1）：结构化切片 300–600 字，硬切 300 会让模型看到半句。

    优先在句号/感叹号/问号/分号/换行处断开；找不到时再按字符切（兜底）。
    """
    if len(text) <= limit:
        return text
    head = text[:limit]
    for sep in ("。", "！", "？", "；", "\n"):
        pos = head.rfind(sep)
        if pos >= limit // 2:  # 不能截掉太多内容
            return head[:pos + 1]
    return head


def hits_to_refs(hits: list[SearchHit]) -> list[dict]:
    """把检索命中转成引用结构，供 SSE 事件与 message_references 落库共用。

    snippet 是短摘要（UI chip 用），content 是完整切片（对话 prompt 用，D1）。
    """
    refs = []
    for idx, hit in enumerate(hits, start=1):
        refs.append({
            "index": idx,
            "chunk_id": hit.chunk_id,
            "document_id": hit.document_id,
            "page_no": hit.page_no,
            "snippet": hit.content[:300],  # UI 显示用短摘要
            "content": truncate_at_sentence(hit.content),  # prompt 注入用完整内容
            "score": round(hit.score, 4),
            "score_kind": getattr(hit, "score_kind", "cosine"),  # K1：分数量纲
        })
    return refs


def render_system_prompt(
    template: str, user_input: str, retrieved_text: str, current_time: str
) -> str:
    """渲染系统提示词：先替换占位符再插入用户输入，避免二次替换注入。

    若应用提示词里没有写 {知识库检索结果}，自动在末尾追加检索结果，避免
    「知识库已绑定、检索也命中，但模型完全看不到片段」的静默丢失。
    """
    has_knowledge_slot = "{知识库检索结果}" in template
    rendered = template.replace("{知识库检索结果}", retrieved_text)
    rendered = rendered.replace("{当前时间}", current_time)
    rendered = rendered.replace("{用户输入}", user_input)
    if not has_knowledge_slot:
        rendered = f"{rendered}\n\n【知识库检索结果】\n{retrieved_text}".strip()
    return rendered
