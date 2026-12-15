"""对话知识链路诊断：为什么检索测试 0.99、对话里却没资料？

关键：知识库管理页"检索测试"直接查你选的库（/retrieval/search），
而对话查的是「应用绑定的库」或「通用对话分类绑定的库」——两者可能不是同一个库。

本脚本只读地打印：
1. 所有应用（assistant）各自绑定了哪些知识库、绑的库是否 ready；
2. 同一句问句，在【每个知识库】上的真实 top1 召回分——确认你说的 0.99 是哪个库；
3. 每个应用按它实际绑定库检索的结果——看对话到底能拿到什么；
4. 通用对话分类路由命中情况。

用法（容器内，工作目录 /app）：
    python -m scripts.diagnose_chat --query "你那句话"
不改数据、不重建索引。
"""
import argparse
import asyncio
import sys
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import get_session_factory  # noqa: E402
from app.models import (  # noqa: E402
    Assistant, AssistantKbBinding, Document, GeneralKbCategory, KnowledgeBase,
)
from app.services import embedding, query_rewrite  # noqa: E402
from app.services.vector_store import vector_store  # noqa: E402
from app.services.general_knowledge_service import (  # noqa: E402
    _cache_descriptions, _cosine, _system_user_id,
)


async def top_score(db, kb: KnowledgeBase, query: str, qv: list[float]):
    """在该库上做一次向量检索，返回 (top1分, 命中数, 首个切片摘要)。"""
    hits = vector_store.search(db, kb.id, qv, 3)
    if not hits:
        return None, 0, ""
    return (hits[0].dense_score, len(hits), hits[0].content[:70].strip())


async def diagnose(query: str) -> int:
    factory = get_session_factory()
    with factory() as db:
        kbs = list(db.execute(select(KnowledgeBase)).scalars().all())
        assistants = list(db.execute(select(Assistant)).scalars().all())
        bindings = list(db.execute(select(AssistantKbBinding)).scalars().all())
        categories = list(db.execute(
            select(GeneralKbCategory).where(GeneralKbCategory.enabled.is_(True))
        ).scalars().all())
        system_id = _system_user_id(db)

        print("=== 配置一致性（当前 vs 建库时）===")
        print(f"当前: {settings.embedding_model_name} / {settings.embedding_dim} 维")
        for kb in kbs:
            ok = kb.embedding_model == settings.embedding_model_name and kb.embedding_dim == settings.embedding_dim
            docs = db.query(Document).filter_by(kb_id=kb.id).count()
            ready = db.query(Document).filter_by(kb_id=kb.id, status="ready").count()
            print(f"  [{kb.name}] {kb.embedding_model}/{kb.embedding_dim}维 "
                  f"ready={ready}/{docs} {'一致' if ok else '不一致->检索会409!'}")

        qv = (await embedding.embed_texts([query]))[0]
        print(f"\n=== 同一句话在每个库的 top1 召回（问: {query}）===")
        kb_scores: dict[str, float | None] = {}
        for kb in kbs:
            score, n, snippet = await top_score(db, kb, query, qv)
            kb_scores[kb.id] = score
            disp = f"{score:.4f}" if score is not None else "无命中"
            print(f"  [{kb.name}] top1={disp} 命中{n} | {snippet}")

        print("\n=== 应用（工作室对话）实际绑定的库 ===")
        if not assistants:
            print("  （没有应用）")
        for a in assistants:
            bound = [b for b in bindings if b.assistant_id == a.id]
            if not bound:
                print(f"  [{a.name}] 未绑定任何知识库 -> 对话拿不到资料")
                continue
            for b in bound:
                kb = db.get(KnowledgeBase, b.kb_id)
                name = kb.name if kb else f"库({b.kb_id[:8]})已不存在"
                s = kb_scores.get(b.kb_id)
                disp = f"{s:.4f}" if s is not None else "无命中"
                print(f"  [{a.name}] 绑定 -> {name}：top1={disp}")

        print("\n=== 通用对话：分类绑定与路由 ===")
        if not categories:
            print("  （没有启用分类）")
        missing, descriptions = _cache_descriptions(categories)
        texts = [query] + [query_rewrite.normalize(c.description.strip()) for c in missing]
        vectors = await embedding.embed_texts(texts)
        for cat, vec in zip(missing, vectors[1:]):
            descriptions[cat.id] = vec
        for c in categories:
            kb = db.get(KnowledgeBase, c.kb_id) if c.kb_id else None
            kb_name = kb.name if kb else ("未绑定" if not c.kb_id else "库已不存在")
            owner_ok = kb and kb.owner_id == system_id
            score = _cosine(vectors[0], descriptions[c.id]) if c.id in descriptions else None
            route = f"cos={score:.4f} {'命中' if score and score > settings.general_kb_route_threshold else 'MISS(<阈值)'}" if score is not None else "无描述"
            print(f"  [{c.name}] {route} | 绑库={kb_name} owner={'OK' if owner_ok else '不符/无'}")

        print("\n=== 结论提示 ===")
        print("- 若'检索测试0.99'对应库A，但对话应用绑的是库B —— 两边不是同一个库，正常现象。")
        print("- 若应用绑的正是库A却仍无资料 —— 看该库 top1 是否为'无命中'或状态非 ready。")
        print("- 通用对话如果 MISS —— 降 GENERAL_KB_ROUTE_THRESHOLD（百炼阈值不适用 bge-m3）。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="对话知识链路诊断")
    parser.add_argument("--query", default="出差住宿费能报多少钱", help="要诊断的问句")
    args = parser.parse_args()
    embedding.clear_query_cache()
    return asyncio.run(diagnose(args.query))


if __name__ == "__main__":
    sys.exit(main())
