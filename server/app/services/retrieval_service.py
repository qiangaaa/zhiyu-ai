"""检索服务：供 /retrieval/search 调试与 P2 对话复用同一套逻辑。"""
import time
from collections import OrderedDict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.adapters.rerank import rerank_hits
from app.core.config import settings
from app.core.responses import BizError
from app.models import Document, DocumentChunk, KnowledgeBase, User
from app.services import embedding, query_rewrite
from app.services.keyword_store import keyword_store
from app.services.vector_store import SearchHit, vector_store

# 白名单变量：只替换这三种，禁止用户自定义模板变量造成注入。
ALLOWED_VARIABLES = ("{用户输入}", "{知识库检索结果}", "{当前时间}")

# O8/X5：条文标题索引按 KB 懒加载；文档名路由使用独立的轻量缓存，
# 不能为了拿文件名就把整库 chunk 正文读进内存。
_DOC_NAMES_CACHE: OrderedDict[str, tuple[float, tuple, list[tuple[str, str]]]] = OrderedDict()
_DOC_NAMES_CACHE_MAX_KB = 256
_ARTICLE_INDEX: OrderedDict[str, tuple[float, tuple, list[tuple]]] = OrderedDict()
_ARTICLE_INDEX_TTL_SECONDS = 300
_ARTICLE_INDEX_MAX_KB = 64


def invalidate_article_index(kb_id: str | None = None) -> None:
    """文档/知识库变更后失效条文与文件名的缓存；不传 kb_id 时全部清空。"""
    if kb_id is None:
        _ARTICLE_INDEX.clear()
        _DOC_NAMES_CACHE.clear()
    else:
        _ARTICLE_INDEX.pop(kb_id, None)
        _DOC_NAMES_CACHE.pop(kb_id, None)


def _kb_cache_version(db: Session, kb_id: str) -> tuple:
    """Y9：轻量文档版本（数量+最大更新时间），跨进程 CLI 重建后使旧缓存失效。"""
    row = db.execute(
        select(func.count(Document.id), func.max(Document.updated_at))
        .where(Document.kb_id == kb_id)
    ).one()
    return (int(row[0] or 0), row[1])


def _load_document_names(db: Session, kb_id: str) -> list[tuple[str, str]]:
    """X5：只查 Document.id/filename 的轻量缓存，书名路由不再加载 chunk 正文。"""
    entry = _DOC_NAMES_CACHE.get(kb_id)
    if entry is not None and time.monotonic() - entry[0] <= _ARTICLE_INDEX_TTL_SECONDS:
        if entry[1] == _kb_cache_version(db, kb_id):
            _DOC_NAMES_CACHE.move_to_end(kb_id)
            return entry[2]
        _DOC_NAMES_CACHE.pop(kb_id, None)
    docs = [
        (row.id, row.filename or "")
        for row in db.execute(
            select(Document.id, Document.filename).where(Document.kb_id == kb_id)
        ).all()
    ]
    _DOC_NAMES_CACHE[kb_id] = (time.monotonic(), _kb_cache_version(db, kb_id), docs)
    _DOC_NAMES_CACHE.move_to_end(kb_id)
    while len(_DOC_NAMES_CACHE) > _DOC_NAMES_CACHE_MAX_KB:
        _DOC_NAMES_CACHE.popitem(last=False)
    return docs


def _load_article_index(
    db: Session, kb_id: str,
) -> tuple[list[tuple[str, str]], list[tuple]]:
    """按 KB 懒加载条文索引（仅在 exact/条文查询路径调用），5 分钟内复用。"""
    entry = _ARTICLE_INDEX.get(kb_id)
    if entry is not None and time.monotonic() - entry[0] <= _ARTICLE_INDEX_TTL_SECONDS:
        if entry[1] == _kb_cache_version(db, kb_id):
            _ARTICLE_INDEX.move_to_end(kb_id)
            return _load_document_names(db, kb_id), entry[2]
        _ARTICLE_INDEX.pop(kb_id, None)
    docs = _load_document_names(db, kb_id)
    rows = db.execute(
        select(
            DocumentChunk.id, DocumentChunk.document_id, DocumentChunk.content,
            DocumentChunk.page_no, DocumentChunk.chunk_index,
        ).where(DocumentChunk.kb_id == kb_id)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
    ).all()
    chunks = [
        (
            row.id, row.document_id, row.content, row.page_no, row.chunk_index,
            query_rewrite.article_headings(row.content),
        )
        for row in rows
    ]
    _ARTICLE_INDEX[kb_id] = (time.monotonic(), _kb_cache_version(db, kb_id), chunks)
    _ARTICLE_INDEX.move_to_end(kb_id)
    while len(_ARTICLE_INDEX) > _ARTICLE_INDEX_MAX_KB:
        _ARTICLE_INDEX.popitem(last=False)
    return docs, chunks


def kb_document_names(db: Session, kb_id: str) -> list[tuple[str, str]]:
    """返回轻量缓存的（文档 ID, 文件名）列表，供书名路由避免扫全表和加载 chunk。"""
    return _load_document_names(db, kb_id)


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


def index_is_stale(kb: KnowledgeBase) -> bool:
    """判断知识库的向量索引是否与当前嵌入模型/维度不一致。

    个人工坊检索与通用知识库检索共用同一判定，避免换嵌入模型后旧索引继续
    参与检索而给出不可比分数。
    """
    return (
        kb.embedding_model != settings.embedding_model_name
        or kb.embedding_dim != settings.embedding_dim
    )


def _exact_article_hits(
    db: Session, kb_id: str, rewritten: query_rewrite.RewrittenQuery, limit: int,
) -> list[SearchHit]:
    """按显式“第X条”直接扫描切片，保证精确条文不会因向量/BM25 排名靠后而丢失。

    只有查询带具体条文号时才执行，避免普通问答产生额外全表扫描。若查询
    同时带书名，只查书名匹配的文档（匹配不到则放弃直查，不用其他书的同号
    条文冒充）；仅指定条文号时在当前知识库全部文档中查找。
    """
    wanted = set(rewritten.articles)
    if not wanted or limit <= 0:
        return []
    docs, chunks = _load_article_index(db, kb_id)
    matched_docs = [
        doc for doc in docs
        if query_rewrite.document_matches_book(rewritten.text, doc[1])
    ]
    # 用户明确指了书名但没有匹配文档：宁可不用直查，也不能用别的书凑数。
    if rewritten.books and not matched_docs:
        return []
    target_docs = matched_docs or docs
    doc_ids = {doc[0] for doc in target_docs}
    if not doc_ids:
        return []
    records: list[tuple[SearchHit, set[str], str, int, int]] = []
    for chunk_id, document_id, content, page_no, chunk_index, headings in chunks:
        if document_id not in doc_ids:
            continue
        # 只认行首/换行后的条文标题；正文中“依照本法第X条…”只是交叉引用。
        heading_matches = [
            (key, offset) for key, offset in headings
            if key in wanted
        ]
        found = {key for key, _offset in heading_matches}
        if not found:
            continue
        # 直查命中本身是可解释的强证据；分数量纲仍保持在 0~1，便于检索调试
        # 页与既有接口契约兼容（score_kind=exact 表示不是余弦分）。
        score = min(0.99, 0.9 + 0.05 * len(found) + (0.02 if matched_docs else 0.0))
        records.append((
            SearchHit(
                chunk_id=chunk_id,
                document_id=document_id,
                content=content,
                page_no=page_no,
                score=score,
                score_kind="exact",
                dense_score=None,
            ),
            found, document_id, chunk_index, min(offset for _key, offset in heading_matches),
        ))
    # 同分不再按随机 UUID：先文档顺序、再 chunk_index、再标题所在偏移，结果稳定可复现。
    records.sort(key=lambda item: (-item[0].score, item[2], item[3], item[4]))
    if not records:
        return []
    # 每个目标条文先保留第一个标题块，再按确定顺序补足 limit，避免某个条文
    # 有多个候选时把所有位置占满、另一个目标条文被截断。
    ordered: list[SearchHit] = []
    seen: set[str] = set()
    for target in rewritten.articles:
        for hit, found, _doc_id, _index, _offset in records:
            if target in found and hit.chunk_id not in seen:
                ordered.append(hit)
                seen.add(hit.chunk_id)
                break
        if len(ordered) >= limit:
            return ordered[:limit]
    for hit, _found, _doc_id, _index, _offset in records:
        if len(ordered) >= limit:
            break
        if hit.chunk_id not in seen:
            ordered.append(hit)
            seen.add(hit.chunk_id)
    return ordered[:limit]


def _merge_exact_hits(
    exact: list[SearchHit], candidates: list[SearchHit], limit: int,
) -> list[SearchHit]:
    """把精确条文命中放到最前面并按 chunk_id 去重；其余结果保持原顺序补足。"""
    if not exact:
        return candidates[:limit]
    seen: set[str] = set()
    merged: list[SearchHit] = []
    for hit in [*exact, *candidates]:
        if hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        merged.append(hit)
        if len(merged) >= limit:
            break
    return merged


async def _search_kb_content(
    db: Session, kb_id: str, query: str, top_k: int,
    history_queries: list[str] | None = None,
    query_vector: list[float] | None = None,
) -> list[SearchHit]:
    """在指定 KB 内执行检索内容链路，供用户知识库与通用知识库共用。

    query_vector 可选，必须是 rewritten.text（含多轮指代改写）的向量；
    通用路由已按改写文本 embedding，传入可避免二次请求。未提供时此处
    按 rewrite 后的文本计算。
    """
    # D2：改写只影响检索用文本（embedding/BM25/rerank），不影响落库的原始提问。
    rewritten = (
        query_rewrite.rewrite(query, history_queries)
        if settings.retrieval_rewrite_enabled
        else query_rewrite.RewrittenQuery(text=query, original=query)
    )
    if query_vector is not None:
        vector = query_vector
    else:
        vectors = await embedding.embed_texts([rewritten.text])
        vector = vectors[0]
    dense = vector_store.search(db, kb_id, vector, settings.retrieval_dense_top_k)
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
            book_boost=settings.retrieval_meta_book_boost,
            article_boost=settings.retrieval_meta_article_boost,
        )
    if settings.rerank_enabled:
        candidates = await rerank_hits(rewritten.text, candidates, settings.retrieval_final_top_k)
    # 精确条文直查放在 rerank 之后合并：显式“第X条”不应被语义重排压低。
    exact = _exact_article_hits(db, kb_id, rewritten, pool)
    return _merge_exact_hits(exact, candidates, top_k)


async def search_kb_content(
    db: Session, kb_id: str, query: str, top_k: int = 4,
    history_queries: list[str] | None = None,
    query_vector: list[float] | None = None,
) -> list[SearchHit]:
    """不校验归属的知识库内容检索入口，调用方必须先完成 KB 归属校验。"""
    return await _search_kb_content(
        db, kb_id, query, top_k, history_queries=history_queries, query_vector=query_vector,
    )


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
    if index_is_stale(kb):
        raise BizError(
            409,
            f"知识库索引已过期：建库模型 {kb.embedding_model}({kb.embedding_dim}维) "
            f"与当前 {settings.embedding_model_name}({settings.embedding_dim}维) 不一致；"
            "请在知识库管理页重新上传或重建索引后再检索",
        )
    return await _search_kb_content(db, kb_id, query, top_k, history_queries=history_queries)


def should_abstain(hits: list[SearchHit], *, exact_exempt: bool = False) -> bool:
    """S3 阈值拒答：候选池里没有任何向量证据达到阈值就拒答。

    用 dense_score 而非 score——hybrid 的 RRF 分数无上限、不可比。
    keyword-only 命中（dense_score=None）不算向量证据，因为 BM25 归一化分
    与余弦不同量纲，拿它做阈值会把噪声当依据。
    """
    if settings.retrieval_min_score <= 0:
        return False
    # S5：只有书名/法规意图查询才能用 exact 词面证据豁免阈值；普通问句里的
    # “第一条建议”等噪声条号不能绕过拒答。
    if exact_exempt and any(getattr(hit, "score_kind", "") == "exact" for hit in hits):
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
