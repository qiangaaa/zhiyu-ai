"""D2 查询改写与元数据加权：归一化、阶段词、指代补全、加权排序。"""
import asyncio
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services import query_rewrite
from app.services.query_rewrite import (
    apply_metadata_boost,
    article_headings,
    article_numbers,
    document_matches_book,
    normalize,
    rewrite,
    stage_tags,
)
from app.services.vector_store import SearchHit


def _hit(cid: str, doc: str, score: float = 10.0, dense: float | None = 0.8) -> SearchHit:
    return SearchHit(cid, doc, f"正文 {cid}", None, score, "rrf", dense)


# ---------------------------------------------------------------- 归一化

def test_normalize_fullwidth_and_spaces():
    """全角字母数字要能等价匹配（用户从 PDF/Word 里复制常带全角）。"""
    assert normalize("Ｐ３　测试") == "p3 测试"
    assert normalize("  A   B  ") == "a b"


# ---------------------------------------------------------------- 阶段词

def test_stage_tags_variants():
    tags = stage_tags("P3R1 的复测，V2.1 版本，第三阶段，2024年12月")
    exacts = {t.exact for t in tags}
    assert {"p3r1", "v2.1", "第3阶段", "2024-12"} <= exacts
    families = {t.family for t in tags}
    # 同族：P3R1 归到 p3，V2.1 归到 v2，年月归到年。
    assert {"p3", "v2", "第3阶段", "2024"} <= families


def test_stage_tags_ignore_embedded_letters():
    """P3R1 里的 p3 与独立 p3 是两级标识；SKU2024 这种编号不算阶段词。"""
    tags = stage_tags("P3R1")
    assert [(t.exact, t.family) for t in tags] == [("p3r1", "p3")]
    assert stage_tags("SKU2024-017 单价") == []
    assert stage_tags("普通的一句话，没有阶段词") == []


def test_extract_book_and_article_references():
    """《书名》与第X条可被抽取；中文/阿拉伯数字与空格归一成条文号。"""
    result = rewrite("请查《中华人民共和国民法典》第五百七十七条，以及第 12 条")
    assert result.books == ("中华人民共和国民法典",)
    assert result.articles == ("577", "12")
    assert article_numbers("第一百零二条、第0条、第几条") == ("102",)
    # “之一”必须是独立条文键，不能和基础条文 577 混为一条。
    assert article_numbers("第577条之一、第577条") == ("577-1", "577")


def test_article_headings_exclude_body_cross_references_and_preserve_suffix():
    """R8：条文直查/元数据加权只认行首标题，正文里的“依照第X条”不算标题。"""
    content = "第五百七十七条 合同解除。\n依照本法第五百六十三条规定处理。\n第五百七十七条之一 特别规定。"
    headings = article_headings(content)
    assert [key for key, _offset in headings] == ["577", "577-1"]
    assert article_headings("依照本法第五百七十七条规定处理。") == ()
    assert article_numbers(content) == ("577", "563", "577-1")


def test_document_matches_book_by_quoted_or_short_name():
    """书名号、中文数字前缀缩写、常见年份括号都应能匹配到文档。"""
    assert document_matches_book("《民法典》第577条", "中华人民共和国民法典（2020修正）.pdf")
    assert document_matches_book("民法典第577条", "中华人民共和国民法典.pdf")
    assert not document_matches_book("差旅报销标准", "员工手册.md")
    assert not document_matches_book("请说明制度", "制度.md")


def test_metadata_boost_prioritizes_exact_book_and_article():
    """同书同条文 > 同书其他条文 > 他书同条文，精确引用不能被语义分淹没。"""
    names = {"d-other": "其他法律.pdf", "d-book": "中华人民共和国民法典.pdf"}
    hits = [
        SearchHit("right", "d-book", "第五百七十七条 合同解除。", None, 10.0, "rrf", 0.8),
        SearchHit("wrong-book", "d-other", "第五百七十七条 其他规定。", None, 10.0, "rrf", 0.8),
        SearchHit("wrong-article", "d-book", "第五百七十六条 合同变更。", None, 10.0, "rrf", 0.8),
    ]
    ranked = apply_metadata_boost(
        hits, names, rewrite("《中华人民共和国民法典》第五百七十七条"),
        book_boost=1.0, article_boost=0.8,
    )
    assert ranked[0].chunk_id == "right"
    by_id = {hit.chunk_id: hit for hit in ranked}
    assert by_id["right"].meta_boost > by_id["wrong-article"].meta_boost
    assert by_id["right"].meta_boost > by_id["wrong-book"].meta_boost


def test_metadata_boost_ignores_article_body_cross_reference():
    """R8：正文里援引同一条文号不应获得“命中条文标题”的加权。"""
    names = {"d-book": "中华人民共和国民法典.pdf"}
    hits = [
        SearchHit("ref", "d-book", "依照本法第五百七十七条规定处理。", None, 10.0, "rrf", 0.8),
        SearchHit("title", "d-book", "第五百七十七条 合同解除。", None, 10.0, "rrf", 0.8),
    ]
    ranked = apply_metadata_boost(
        hits, names, rewrite("第五百七十七条"), article_boost=0.8,
    )
    assert ranked[0].chunk_id == "title"


def test_stage_tags_dedupe_preserving_order():
    tags = stage_tags("p3 和 P3 都是同一个")
    assert [t.exact for t in tags] == ["p3"]


# ---------------------------------------------------------------- 改写

def test_rewrite_anaphora_prepends_previous_query():
    """「这个制度」这类回指，靠上一轮问句补实体。"""
    result = rewrite("这个制度报销上限多少", ["差旅制度有哪些规定"])
    assert result.text == "差旅制度有哪些规定 这个制度报销上限多少"
    assert result.used_history is True
    assert result.original == "这个制度报销上限多少"


def test_rewrite_prefers_current_article_over_history_article():
    """O6：本轮明确写出的条文号优先，不能被上一轮条号混入 exact 候选。"""
    result = rewrite(
        "它第五百七十八条怎么规定",
        history_queries=["《中华人民共和国民法典》第五百七十七条"],
    )
    assert result.articles == ("578",)
    assert "第五百七十七条" in result.text  # 书名/指代仍可继承，但条号不参与 exact


def test_rewrite_without_anaphora_keeps_query():
    result = rewrite("差旅制度报销上限", ["完全无关的上一轮问题"])
    assert result.text == "差旅制度报销上限"
    assert result.used_history is False


def test_rewrite_ignores_long_query_and_long_history():
    """长问句本身带够实体；上一轮过长时拼接会污染向量，都不改写。"""
    long_query = "这个制度里关于差旅住宿费报销上限和超标自理的规定具体是怎么写的呢"
    assert rewrite(long_query, ["上一轮"]).text == long_query
    assert rewrite("这个呢", ["很长" * 200]).text == "这个呢"


def test_rewrite_inherits_stage_tag_for_followup():
    """短追问没写阶段词时继承上一轮的阶段词（只影响元数据加权，不改查询文本）。"""
    result = rewrite("那结论呢", ["P3 到底能不能签收"])
    assert result.text == "那结论呢"
    assert result.families == {"p3"}
    assert result.used_history is True


def test_rewrite_does_not_inherit_when_query_has_own_stage():
    result = rewrite("那 P2 呢", ["P3 到底能不能签收"])
    assert result.families == {"p2"}


# ---------------------------------------------------------------- 元数据加权

def test_metadata_boost_flips_stage_mismatch():
    """D2 核心场景：问 P3，P2 文档不该压过 P3 文档。"""
    hits = [_hit("c-p2", "doc-p2"), _hit("c-p3", "doc-p3")]
    names = {"doc-p2": "P2最终验收报告-2026-12-09.md",
             "doc-p3": "P3首轮报告-结论与签收建议.md"}
    ranked = apply_metadata_boost(hits, names, rewrite("p3 测试签收"))
    assert [h.chunk_id for h in ranked] == ["c-p3", "c-p2"]
    # 降权不是过滤：P2 仍在候选池里，只是往后排。
    assert len(ranked) == 2
    p2 = next(h for h in ranked if h.chunk_id == "c-p2")
    assert p2.meta_boost < 1.0
    assert p2.dense_score == 0.8  # 阈值判定用的原始余弦分不受加权影响


def test_metadata_boost_keeps_order_without_doc_name():
    """取不到文档名（文档已删/测试替身）时不得改变顺序，也不得改分数。"""
    hits = [_hit("a", "doc-a", 3.0), _hit("b", "doc-b", 2.0)]
    ranked = apply_metadata_boost(hits, {}, rewrite("p3 签收"))
    assert ranked == hits
    assert ranked[0].score == 3.0


def test_metadata_boost_family_match_is_weaker_than_exact():
    """同族（P3R1 对 P3）弱于精确同名（P3 对 P3），避免同级互相压制。

    默认配置里正向加权系数是 0（见 config 注释：正向加分会在真实库上误伤），
    这里显式传系数，验证的是加权函数本身的语义。
    """
    exact = _hit("exact", "d1")
    family = _hit("family", "d2")
    names = {"d1": "P3报告.md", "d2": "P3R1复测报告.md"}
    ranked = apply_metadata_boost(
        [exact, family], names, rewrite("p3 结论"),
        stage_boost=0.5, stage_family_boost=0.15,
    )
    by_id = {h.chunk_id: h for h in ranked}
    assert by_id["exact"].meta_boost > by_id["family"].meta_boost


def test_metadata_boost_default_has_no_positive_stage_bonus():
    """默认不因「文件名带同阶段号」加分——答案文档名常常不带阶段号。

    `p3` 会被编号规范化切成 `p`+`3`，单字不参与覆盖率，所以裸阶段词查询
    的倍率就是 1.0（只有冲突降权会生效）。
    """
    hit = _hit("c", "d1")
    ranked = apply_metadata_boost([hit], {"d1": "P3报告.md"}, rewrite("p3 结论"))
    assert ranked[0].meta_boost == pytest.approx(1.0)


def test_metadata_boost_name_coverage_without_stage():
    """没有阶段词时只按实词命中文件名轻度加权。"""
    hits = [_hit("no", "d1"), _hit("yes", "d2")]
    names = {"d1": "员工手册.md", "d2": "差旅与报销制度.md"}
    ranked = apply_metadata_boost(hits, names, rewrite("差旅报销上限"))
    assert [h.chunk_id for h in ranked] == ["yes", "no"]


def test_metadata_boost_deterministic_tie_break():
    """同分按 chunk_id 排，避免多次调用顺序漂移。"""
    hits = [_hit("b", "same", 5.0), _hit("a", "same", 5.0)]
    ranked = apply_metadata_boost(hits, {"same": "无关文档.md"}, rewrite("问题"))
    assert [h.chunk_id for h in ranked] == ["a", "b"]


# ---------------------------------------------------------------- 链路

def test_search_kb_applies_metadata_boost(monkeypatch):
    """search_kb 端到端：P2 文档原本分更高，加权后 P3 文档胜出。"""
    from app.models import Document, KnowledgeBase
    from app.services import retrieval_service

    class _FakeDb:
        def get(self, model, ident):
            if model is KnowledgeBase:
                return SimpleNamespace(
                    owner_id="u", embedding_model=settings.embedding_model_name,
                    embedding_dim=settings.embedding_dim,
                )
            if model is Document:
                names = {"d-p2": "P2最终验收报告.md", "d-p3": "P3首轮报告.md"}
                return SimpleNamespace(filename=names[ident]) if ident in names else None
            return None

    async def fake_embed(_texts):
        return [[0.1] * settings.embedding_dim]

    # P2 的 RRF 分更高（原顺序就是错的），加权后才纠正。
    dense_hits = [_hit("c-p2", "d-p2", 12.0), _hit("c-p3", "d-p3", 10.0)]
    monkeypatch.setattr(settings, "hybrid_enabled", False)
    monkeypatch.setattr(settings, "retrieval_meta_weight_enabled", True)
    monkeypatch.setattr(settings, "retrieval_rewrite_enabled", True)
    monkeypatch.setattr(retrieval_service.embedding, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_service.vector_store, "search", lambda *a, **kw: dense_hits)
    user = SimpleNamespace(id="u")
    result = asyncio.run(retrieval_service.search_kb(_FakeDb(), user, "kb", "p3 能不能签收"))
    assert [h.chunk_id for h in result] == ["c-p3", "c-p2"]


def test_search_kb_meta_switch_off_restores_raw_order(monkeypatch):
    """关掉开关必须完全回到纯向量顺序（线上止血用）。"""
    from app.models import Document, KnowledgeBase
    from app.services import retrieval_service

    class _FakeDb:
        def get(self, model, ident):
            if model is KnowledgeBase:
                return SimpleNamespace(
                    owner_id="u", embedding_model=settings.embedding_model_name,
                    embedding_dim=settings.embedding_dim,
                )
            if model is Document:
                return SimpleNamespace(filename="P3首轮报告.md")
            return None

    async def fake_embed(_texts):
        return [[0.1] * settings.embedding_dim]

    dense_hits = [_hit("c-p2", "d-p2", 12.0), _hit("c-p3", "d-p3", 10.0)]
    monkeypatch.setattr(settings, "hybrid_enabled", False)
    monkeypatch.setattr(settings, "retrieval_meta_weight_enabled", False)
    monkeypatch.setattr(retrieval_service.embedding, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_service.vector_store, "search", lambda *a, **kw: dense_hits)
    user = SimpleNamespace(id="u")
    result = asyncio.run(retrieval_service.search_kb(_FakeDb(), user, "kb", "p3 能不能签收"))
    assert [h.chunk_id for h in result] == ["c-p2", "c-p3"]


@pytest.mark.parametrize("query", ["P3", "p3", "Ｐ３"])
def test_stage_tags_case_and_width_equivalent(query):
    assert {t.exact for t in stage_tags(query)} == {"p3"}
    assert query_rewrite.rewrite(query).families == {"p3"}
