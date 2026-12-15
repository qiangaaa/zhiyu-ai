"""S1 混合检索自检：BM25 召回、RRF 融合、开关回退。"""
import pytest

from app.core.config import settings
from app.services.keyword_store import keyword_store, tokenize
from app.services.retrieval_service import rrf_fuse
from app.services.vector_store import SearchHit


def _hit(cid: str, score: float = 0.5) -> SearchHit:
    return SearchHit(cid, "doc-1", f"内容 {cid}", None, score)


def test_tokenize_chinese_and_english():
    toks = tokenize("七天无理由退货 A类工单 500元")
    assert "七天" in toks or "七" in toks
    assert any("退货" in t for t in toks)
    assert "a" in toks or "a类" in toks


def test_rrf_boosts_agreement_and_dedupes():
    """两路都召回的 chunk 排第一，重复项不重复出现。"""
    dense = [_hit("c1"), _hit("c2"), _hit("c3")]
    keyword = [_hit("c2"), _hit("c4"), _hit("c1")]
    fused = rrf_fuse(dense, keyword)
    assert [h.chunk_id for h in fused][:2] in (["c1", "c2"], ["c2", "c1"])
    assert len({h.chunk_id for h in fused}) == len(fused)
    assert fused[0].score > fused[-1].score


def test_rrf_single_channel_keeps_order():
    fused = rrf_fuse([_hit("a"), _hit("b")], [])
    assert [h.chunk_id for h in fused] == ["a", "b"]


def test_bm25_finds_keyword_chunk(client, seeded_admin):
    """BM25 能召回关键词命中块（含领域词）。"""
    from app.core.database import get_db
    from app.models import KnowledgeBase
    from sqlalchemy import select

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        kb = db.execute(select(KnowledgeBase).limit(1)).scalar_one_or_none()
        if kb is None:
            pytest.skip("库里没有知识库")
        keyword_store.invalidate(kb.id)
        hits = keyword_store.search(db, kb.id, "住宿费 限额", 5)
        # 样例库里的差旅制度含「住宿费实行限额报销」；即使切块后也应召回。
        assert any("住宿" in h.content or "限额" in h.content for h in hits)
    finally:
        db.close()


def test_hybrid_disabled_falls_back_to_dense(monkeypatch):
    """HYBRID_ENABLED=false 时 search_kb 不调用 BM25（一键回退）。"""
    import asyncio
    from types import SimpleNamespace

    from app.services import retrieval_service

    class _FakeDb:
        def get(self, _model, _kid):
            return SimpleNamespace(
                owner_id="u", embedding_model=settings.embedding_model_name,
                embedding_dim=settings.embedding_dim,
            )

    async def fake_embed(_texts):
        return [[0.1] * settings.embedding_dim]

    dense_hits = [_hit("d1")]
    called = []

    monkeypatch.setattr(settings, "hybrid_enabled", False)
    monkeypatch.setattr(retrieval_service.embedding, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_service.vector_store, "search", lambda *a, **kw: dense_hits)
    monkeypatch.setattr(
        retrieval_service.keyword_store, "search",
        lambda *a, **kw: called.append(1) or [],
    )
    user = SimpleNamespace(id="u")
    result = asyncio.run(retrieval_service.search_kb(_FakeDb(), user, "kb", "问题"))
    assert result == dense_hits
    assert called == []


def test_hybrid_enabled_calls_bm25_and_fuses(monkeypatch):
    """HYBRID_ENABLED=true 时两路都调用并融合。"""
    import asyncio
    from types import SimpleNamespace

    from app.services import retrieval_service

    class _FakeDb:
        def get(self, _model, _kid):
            return SimpleNamespace(
                owner_id="u", embedding_model=settings.embedding_model_name,
                embedding_dim=settings.embedding_dim,
            )

    async def fake_embed(_texts):
        return [[0.1] * settings.embedding_dim]

    monkeypatch.setattr(settings, "hybrid_enabled", True)
    monkeypatch.setattr(retrieval_service.embedding, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_service.vector_store, "search", lambda *a, **kw: [_hit("d1")])
    monkeypatch.setattr(retrieval_service.keyword_store, "search", lambda *a, **kw: [_hit("k1")])
    user = SimpleNamespace(id="u")
    result = asyncio.run(retrieval_service.search_kb(_FakeDb(), user, "kb", "问题"))
    assert {h.chunk_id for h in result} == {"d1", "k1"}


def test_number_normalization():
    """K4：有无连字符的编号分词后严格等价（复测发现旧断言太弱漏检）。"""
    from app.services.keyword_store import tokenize
    a = tokenize("SKU-2024-017 单价")
    b = tokenize("SKU2024-017 单价")
    # 严格列表相等：连字符不能作为独立 token 留在结果里。
    assert a == b, f"编号归一化后不等价：{a} vs {b}"
    assert "sku" in a and "2024" in a and "017" in a
    assert "sku2024" not in b
    assert "-" not in a


def test_stop_words_removed():
    """K3：中文虚词不进分词结果。"""
    from app.services.keyword_store import tokenize
    toks = tokenize("的的的 是这样吗")
    assert "的" not in toks
    assert "是" not in toks


def test_score_kind_propagates():
    """K1：三路得分带量纲标记，UI/阈值可区分。"""
    from app.services.retrieval_service import rrf_fuse

    dense = [_hit("d")]
    fused = rrf_fuse(dense, [_hit("k")])
    assert all(h.score_kind == "rrf" for h in fused)


def test_weighted_rrf_favors_dense():
    """D2：dense 权重更高时，仅 dense 命中的排在仅 keyword 命中的前面。"""
    dense = [_hit("d1")]
    keyword = [_hit("k1")]
    fused = rrf_fuse(dense, keyword, dense_weight=0.7, keyword_weight=0.3)
    assert fused[0].chunk_id == "d1"


def test_health_exposes_retrieval_mode(client, monkeypatch):
    """K2：/health 展示当前检索模式。"""
    monkeypatch.setattr(settings, "hybrid_enabled", False)
    monkeypatch.setattr(settings, "rerank_enabled", False)
    data = client.get("/health").json()["data"]
    assert data["retrieval_mode"] == "dense"
    monkeypatch.setattr(settings, "hybrid_enabled", True)
    data = client.get("/health").json()["data"]
    assert data["retrieval_mode"] == "hybrid"



def test_dense_score_survives_rrf():
    """S3：RRF 融合后保留 dense 侧余弦分，keyword-only 命中为 None。

    阈值拒答按 dense 判定（RRF 分数无上限不可比），漏带会让混合模式拿不到值。
    """
    from app.services.retrieval_service import rrf_fuse
    from app.services.vector_store import SearchHit

    dense_hit = SearchHit("d1", "doc", "内容", None, 0.72, "cosine", 0.72)
    kw_only = SearchHit("k1", "doc", "内容", None, 0.9, "bm25", None)
    fused = {h.chunk_id: h for h in rrf_fuse([dense_hit], [kw_only])}
    assert fused["d1"].dense_score == 0.72, "dense 命中的余弦分必须保留"
    assert fused["k1"].dense_score is None, "keyword-only 命中无向量证据，应为 None"


def test_dense_score_survives_rerank(monkeypatch):
    """S3：rerank 重排后同样保留 dense 侧余弦分。"""
    import asyncio
    from app.adapters import rerank
    from app.core.config import settings
    from app.services.vector_store import SearchHit

    monkeypatch.setattr(settings, "rerank_enabled", True)

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"index": 0, "relevance_score": 0.95}]}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, *a, **kw):
            return _Resp()

    monkeypatch.setattr(rerank.httpx, "AsyncClient", lambda **kw: _Client())
    hit = SearchHit("c1", "doc", "内容", None, 0.5, "rrf", 0.66)
    out = asyncio.run(rerank.rerank_hits("q", [hit], 1))
    assert out[0].score_kind == "rerank"
    assert out[0].dense_score == 0.66, "rerank 不得覆盖 dense 侧余弦分"



def test_abstain_disabled_by_default(monkeypatch):
    """S3：RETRIEVAL_MIN_SCORE=0（默认）时不拒答，保持现有行为。"""
    from app.core.config import settings
    from app.services.retrieval_service import should_abstain
    from app.services.vector_store import SearchHit

    monkeypatch.setattr(settings, "retrieval_min_score", 0.0)
    hits = [SearchHit("c1", "doc", "内容", None, 0.1, "cosine", 0.1)]
    assert should_abstain(hits) is False


def test_abstain_below_threshold(monkeypatch):
    """S3：最高 dense 分低于阈值则拒答；keyword-only（dense_score=None）不算证据。"""
    from app.core.config import settings
    from app.services.retrieval_service import should_abstain
    from app.services.vector_store import SearchHit

    monkeypatch.setattr(settings, "retrieval_min_score", 0.48)
    low = [SearchHit("c1", "doc", "内容", None, 0.4, "cosine", 0.40)]
    assert should_abstain(low) is True
    high = [SearchHit("c2", "doc", "内容", None, 0.6, "cosine", 0.60)]
    assert should_abstain(high) is False
    # 融合后 score 是 RRF（无上限）不能当阈值依据，只看 dense_score。
    rrf_hit = [SearchHit("c3", "doc", "内容", None, 32.5, "rrf", 0.30)]
    assert should_abstain(rrf_hit) is True
    # 只有 keyword 命中：向量侧无证据。
    kw_only = [SearchHit("c4", "doc", "内容", None, 1.0, "bm25", None)]
    assert should_abstain(kw_only) is True
