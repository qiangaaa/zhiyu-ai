"""法规精确引用：书名路由、条文直查与检索排序回归。"""
import asyncio

from app.core.config import settings
from app.core.database import get_db
from app.models import Document, DocumentChunk, GeneralKbCategory, KnowledgeBase, User
from app.services import general_knowledge_service as gks
from app.services import query_rewrite, retrieval_service
from app.services.vector_store import SearchHit

SYSTEM_ID = "00000000-0000-0000-0000-000000000001"
SYSTEM_NAME = "__system_general_kb__"


def _session(client):
    gen = client.app.dependency_overrides[get_db]()
    return gen, next(gen)


def _ensure_system(db):
    if db.get(User, SYSTEM_ID) is None:
        db.add(User(
            id=SYSTEM_ID, username=SYSTEM_NAME, display_name="系统内部知识库",
            password_hash="!disabled!", role="system", status="disabled",
        ))
        db.commit()


def _category(db, name: str, kb_id: str):
    _ensure_system(db)
    row = GeneralKbCategory(
        id=f"cat-{name}", name=name, description="", route_rules=["退货"],
        kb_id=kb_id, enabled=True, priority=10,
    )
    if db.get(GeneralKbCategory, row.id) is None:
        db.add(row)
        db.commit()
    return db.get(GeneralKbCategory, row.id)


def _kb(db, name: str, owner_id: str = SYSTEM_ID) -> KnowledgeBase:
    if owner_id == SYSTEM_ID:
        _ensure_system(db)
    kb = KnowledgeBase(
        owner_id=owner_id, name=name,
        embedding_model=settings.embedding_model_name, embedding_dim=settings.embedding_dim,
    )
    db.add(kb)
    db.commit()
    return kb


def _add_doc(db, kb: KnowledgeBase, filename: str, contents: list[str]) -> list[str]:
    doc = Document(kb_id=kb.id, filename=filename, storage_path=filename, status="ready")
    db.add(doc)
    db.flush()
    rows = []
    for index, content in enumerate(contents):
        chunk = DocumentChunk(
            kb_id=kb.id, document_id=doc.id, chunk_index=index,
            content=content, page_no=1, token_count=len(content),
        )
        db.add(chunk)
        db.flush()
        rows.append(chunk)
    db.commit()
    return [row.id for row in rows]


def test_general_route_prefers_book_title(client, monkeypatch):
    """书名号明确时按书名路由，不被“退货”等分类规则抢走。"""
    gen, db = _session(client)
    try:
        kb = _kb(db, "法规库")
        _add_doc(db, kb, "中华人民共和国民法典（2020修正）.pdf", ["第五百七十七条 合同解除。"])
        _category(db, "售后制度", kb.id)
    finally:
        db.close()
        gen.close()
    calls = []

    async def fake_embed(texts):
        calls.append(texts)
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(gks.embedding, "embed_texts", fake_embed)
    gen, db = _session(client)
    try:
        result = asyncio.run(gks.route(db, "《中华人民共和国民法典》第五百七十七条"))
    finally:
        db.close()
        gen.close()
    assert result.matched_by == "title"
    assert result.category.name == "售后制度"
    assert result.query == "《中华人民共和国民法典》第五百七十七条"
    assert calls == [["《中华人民共和国民法典》第五百七十七条"]]


def test_general_route_uses_history_for_same_book_followup(client, monkeypatch):
    """多轮指代“它第X条”继承上一轮书名，通用与个人知识库走同一改写规则。"""
    gen, db = _session(client)
    try:
        kb = _kb(db, "法规库")
        _add_doc(db, kb, "中华人民共和国民法典.pdf", ["第五百七十七条 合同解除。"])
        _category(db, "法规", kb.id)
    finally:
        db.close()
        gen.close()
    calls = []

    async def fake_embed(texts):
        calls.append(texts)
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(gks.embedding, "embed_texts", fake_embed)
    gen, db = _session(client)
    try:
        result = asyncio.run(gks.route(
            db, "它第五百七十七条怎么规定", history_queries=["《中华人民共和国民法典》"],
        ))
    finally:
        db.close()
        gen.close()
    assert result.matched_by == "title"
    assert result.category.name == "法规"
    assert result.history_queries == ("《中华人民共和国民法典》",)
    assert "《中华人民共和国民法典》" in calls[0][0]


def test_general_retrieve_prefers_exact_article_over_wrong_vector(client, monkeypatch):
    """向量命中错书时，显式书名 + 条文直查必须把正确条文排到引用首位。"""
    gen, db = _session(client)
    try:
        kb = _kb(db, "法规库")
        wrong_ids = _add_doc(db, kb, "其他法律.pdf", ["第五百七十七条 其他法律条文。"])
        _add_doc(
            db, kb, "中华人民共和国民法典.pdf",
            ["第五百七十六条 合同变更。", "第五百七十七条 当事人可以解除合同。"],
        )
        category = _category(db, "法规", kb.id)
    finally:
        db.close()
        gen.close()

    wrong_hit = SearchHit(wrong_ids[0], "wrong-doc", "第五百七十七条 其他法律条文。", 1, 0.99, "cosine", 0.99)
    monkeypatch.setattr(settings, "hybrid_enabled", False)
    monkeypatch.setattr(settings, "rerank_enabled", False)
    monkeypatch.setattr(retrieval_service.vector_store, "search", lambda *_a, **_k: [wrong_hit])
    gen, db = _session(client)
    try:
        route = gks.RouteResult(category, [0.1], "title", "《中华人民共和国民法典》第五百七十七条")
        hits = asyncio.run(gks.retrieve(db, route))
    finally:
        db.close()
        gen.close()
    assert hits
    assert hits[0].score_kind == "exact"
    assert "当事人可以解除合同" in hits[0].content


def test_general_retrieve_skips_stale_embedding_index(client):
    """通用知识库换嵌入模型后旧索引必须跳过，与个人工坊的 stale 保护一致。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
        kb = KnowledgeBase(
            owner_id=SYSTEM_ID, name="旧索引库", embedding_model="old-model",
            embedding_dim=settings.embedding_dim,
        )
        db.add(kb)
        db.commit()
        category = _category(db, "旧索引分类", kb.id)
    finally:
        db.close()
        gen.close()
    gen, db = _session(client)
    try:
        result = gks.RouteResult(category, [0.1], "rule", "旧问题")
        hits = asyncio.run(gks.retrieve(db, result))
    finally:
        db.close()
        gen.close()
    assert hits == []


def test_exact_hit_counts_as_retrieval_evidence(monkeypatch):
    """S5：只有法规/书名意图的 exact 命中才豁免最低分阈值；普通问句不豁免。"""
    monkeypatch.setattr(settings, "retrieval_min_score", 0.8)
    exact = SearchHit("c1", "d1", "第五百七十七条 合同解除。", None, 1.2, "exact", None)
    assert retrieval_service.should_abstain([exact]) is True
    assert retrieval_service.should_abstain([exact], exact_exempt=True) is False


def test_retrieval_search_endpoint_prefers_exact_article(client, seeded_admin, monkeypatch):
    """个人工坊知识库检索测试接口同样走精确条文直查，首条为同书同条文。"""
    h = {
        "Authorization": "Bearer " + client.post("/api/v1/auth/login", json={
            "username": seeded_admin["username"], "password": seeded_admin["password"],
        }).json()["data"]["access_token"],
    }
    gen, db = _session(client)
    try:
        kb = _kb(db, "个人工坊法规库", seeded_admin["id"])
        wrong_ids = _add_doc(db, kb, "其他法律.pdf", ["第五百七十七条 其他法律条文。"])
        _add_doc(
            db, kb, "中华人民共和国民法典.pdf",
            ["第五百七十六条 合同变更。", "第五百七十七条 当事人可以解除合同。"],
        )
    finally:
        db.close()
        gen.close()

    async def fake_embed(texts):
        return [[0.1] * settings.embedding_dim for _ in texts]

    wrong_hit = SearchHit(wrong_ids[0], "wrong-doc", "第五百七十七条 其他法律条文。", 1, 0.99, "cosine", 0.99)
    monkeypatch.setattr(settings, "hybrid_enabled", False)
    monkeypatch.setattr(settings, "rerank_enabled", False)
    monkeypatch.setattr(retrieval_service.embedding, "embed_texts", fake_embed)
    monkeypatch.setattr(retrieval_service.vector_store, "search", lambda *_a, **_k: [wrong_hit])
    response = client.post("/api/v1/retrieval/search", headers=h, json={
        "kb_id": kb.id, "query": "《中华人民共和国民法典》第五百七十七条", "top_k": 3,
    })
    assert response.status_code == 200, response.text
    hits = response.json()["data"]
    assert hits and hits[0]["score_kind"] == "exact"
    assert "当事人可以解除合同" in hits[0]["content"]
    assert 0 <= hits[0]["score"] <= 1


def test_exact_article_only_matches_headings_and_breaks_ties_by_chunk_order(client):
    """R8：正文交叉引用不算命中，同分按文档/chunk 顺序稳定保留首个标题块。"""
    gen, db = _session(client)
    try:
        kb = _kb(db, "条文标题边界库")
        _add_doc(db, kb, "其他法律.pdf", ["依照本法第五百七十七条规定处理。"])
        _add_doc(db, kb, "中华人民共和国民法典.pdf", [
            "第五百七十七条 当事人可以解除合同。",
            "第五百七十七条 同一标题的下一个块。",
        ])
        hits = retrieval_service._exact_article_hits(
            db, kb.id, query_rewrite.rewrite("第五百七十七条"), limit=1,
        )
    finally:
        db.close()
        gen.close()
    assert len(hits) == 1
    assert "当事人可以解除合同" in hits[0].content
    assert "依照本法" not in hits[0].content


def test_exact_article_suffix_does_not_match_base_article(client):
    """R7：查“第577条之一”不能同时命中“第577条”或反向串条。"""
    gen, db = _session(client)
    try:
        kb = _kb(db, "条文之一库")
        _add_doc(db, kb, "中华人民共和国民法典.pdf", [
            "第五百七十七条 合同解除。",
            "第五百七十七条之一 特别规定。",
        ])
        suffix_hits = retrieval_service._exact_article_hits(
            db, kb.id, query_rewrite.rewrite("第五百七十七条之一"), limit=4,
        )
        base_hits = retrieval_service._exact_article_hits(
            db, kb.id, query_rewrite.rewrite("第五百七十七条"), limit=4,
        )
    finally:
        db.close()
        gen.close()
    assert [hit.content for hit in suffix_hits] == ["第五百七十七条之一 特别规定。"]
    assert [hit.content for hit in base_hits] == ["第五百七十七条 合同解除。"]


def test_exact_article_reserves_one_title_block_per_requested_article(client):
    """R8：limit 截断前优先为每个目标条文保留一个标题块，不被前一条占满。"""
    gen, db = _session(client)
    try:
        kb = _kb(db, "多条文预留库")
        _add_doc(db, kb, "中华人民共和国民法典.pdf", [
            "第五百七十七条 合同解除。",
            "第五百七十七条 重复的第一个标题块之后的第二个块。",
            "第五百七十八条 合同终止。",
        ])
        hits = retrieval_service._exact_article_hits(
            db, kb.id, query_rewrite.rewrite("第五百七十七条和第五百七十八条"), limit=2,
        )
    finally:
        db.close()
        gen.close()
    assert len(hits) == 2
    assert {hit.content for hit in hits} == {
        "第五百七十七条 合同解除。",
        "第五百七十八条 合同终止。",
    }
