"""eval_rag 判分口径自检：必须是切片级，不能用文档级假阳性（R1）。"""
from scripts.eval_rag import _hit_matches
from app.services.vector_store import SearchHit


def _hit(content: str) -> SearchHit:
    return SearchHit(
        chunk_id="c1", document_id="doc-1", content=content, page_no=None, score=0.9,
    )


def test_chunk_level_requires_all_must_contain():
    """命中正确文档但切片不含关键词 → 不算命中（文档级判分会误判为命中）。"""
    question = {"doc": "政策.pdf", "must_contain": ["商品完好", "配件齐全"]}
    names = {"doc-1": "政策.pdf"}

    assert _hit_matches(_hit("商品完好、配件齐全可退"), question, names) is True
    # 同文档但只有部分关键词 → 不算。
    assert _hit_matches(_hit("商品完好即可"), question, names) is False
    # 同文档但完全无关段落 → 不算（长文档最常见的假阳性）。
    assert _hit_matches(_hit("退换货流程见客服页面"), question, names) is False


def test_chunk_level_checks_page_and_doc():
    question = {"doc": "政策.pdf", "page": 3, "must_contain": ["商品完好"]}
    names = {"doc-1": "政策.pdf", "doc-2": "其他.pdf"}
    assert _hit_matches(_hit("商品完好"), question, names) is False  # 页不对
    wrong_doc = SearchHit("c2", "doc-2", "商品完好", None, 0.9)
    assert _hit_matches(wrong_doc, question, names) is False  # 文档不对


def test_must_contain_absent_means_doc_level_compat():
    """没有 must_contain 标注时退化为文档级（兼容旧评测集）。"""
    question = {"doc": "政策.pdf"}
    names = {"doc-1": "政策.pdf"}
    assert _hit_matches(_hit("任意内容"), question, names) is True


def test_truncate_at_sentence_keeps_sentences_intact():
    """D1：按句末截断，不硬切字符；短文本原样返回。"""
    from app.services.retrieval_service import truncate_at_sentence

    short = "这是短文本。"
    assert truncate_at_sentence(short, 1200) == short

    text = "第一句话完整。第二句话完整。第三句话很长。" * 100
    cut = truncate_at_sentence(text, 30)
    assert len(cut) <= 31
    assert not cut.startswith("第一") or "。" in cut  # 在句读处断开
    assert len(truncate_at_sentence("短文本", 1200)) == 3


def test_hits_to_refs_has_full_content_and_short_snippet():
    """D1：refs 同时带完整 content（prompt 用）和短 snippet（UI 用）。"""
    from app.services.retrieval_service import hits_to_refs
    from app.services.vector_store import SearchHit

    hit = SearchHit("c1", "d1", "报销标准：" + "细则是完整内容。" * 100, 3, 0.8)
    ref = hits_to_refs([hit])[0]
    assert ref["snippet"] == hit.content[:300]
    assert len(ref["content"]) > 300  # 完整内容没被截到 300
    assert "细则" in ref["content"]
