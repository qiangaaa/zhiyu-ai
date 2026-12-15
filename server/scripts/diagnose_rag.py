"""RAG 检索诊断：换嵌入模型（如 bge-m3）后效果不好时，定位问题在哪一层。

不改任何配置、不调任何参数，只读地回答四个问题：
1. 配置层：当前嵌入模型/维度、知识库记录的模型是否一致（不一致会 409）；
2. 分数分布：几条查询的 top-k 余弦分是多少（换模型后分布会整体位移）；
3. 语义 vs 关键词：同一个问题，纯向量与混合检索的 top 命中是否不同；
4. 命中内容：实际送进 prompt 的切片长什么样（判断是召回问题还是合成问题）。

用法（服务器容器内，工作目录 /app）：
    python -m scripts.diagnose_rag
    python -m scripts.diagnose_rag --kb "目标单位知识库"
    python -m scripts.diagnose_rag --kb "目标单位知识库" --queries "报销多少钱" "出差住宿标准"

注意：需要能连数据库；不改数据、不重建索引，可放心在库上跑。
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
from app.models import DocumentChunk, KnowledgeBase  # noqa: E402
from app.services import embedding, query_rewrite  # noqa: E402
# 注意：search 在模块级单例上，不在模块本身（retrieval_service 也是这么用的）。
from app.services.keyword_store import keyword_store  # noqa: E402
from app.services.vector_store import vector_store  # noqa: E402

DEFAULT_QUERIES = [
    "出差住酒店能报多少钱",
    "售后服务政策是什么",
    "保修期多久",
    "这个是完全无关的问题吗测试拒答",
]


def _bar(score: float) -> str:
    """用方块直观显示分数（0~1，每格 0.05）。"""
    n = max(0, min(20, int(score * 20)))
    return "#" * n + "." * (20 - n)


async def diagnose(kb_name: str, queries: list[str]) -> int:
    factory = get_session_factory()
    with factory() as db:
        if kb_name:
            kb = db.execute(
                select(KnowledgeBase).where(KnowledgeBase.name == kb_name)
            ).scalar_one_or_none()
        else:
            kb = db.execute(select(KnowledgeBase).limit(1)).scalar_one_or_none()
        if kb is None:
            print("没有找到知识库；用 --kb 指定名称")
            return 1

        print("=== 1. 配置一致性 ===")
        print(f"当前配置模型: {settings.embedding_model_name} / {settings.embedding_dim} 维")
        print(f"知识库记录:   {kb.embedding_model} / {kb.embedding_dim} 维")
        chunk_count = db.query(DocumentChunk).filter_by(kb_id=kb.id).count()
        print(f"切片总数:     {chunk_count}")
        match = kb.embedding_model == settings.embedding_model_name and kb.embedding_dim == settings.embedding_dim
        print(f"是否一致:     {'是' if match else '否 ← 不一致会导致检索直接 409，必须重建'}")

        print("\n=== 2. 分数分布与命中（纯向量）===")
        for q in queries:
            print(f"\n问: {q}")
            rewritten = (
                query_rewrite.rewrite(q, None)
                if settings.retrieval_rewrite_enabled
                else query_rewrite.RewrittenQuery(text=q, original=q)
            )
            print(f"  改写后: {rewritten.text}")
            vec = (await embedding.embed_texts([rewritten.text]))[0]
            # 向量范数：bge-m3 经不同服务端可能未归一化，这里看一眼。
            import math
            norm = math.sqrt(sum(v * v for v in vec))
            print(f"  query 向量 L2 范数: {norm:.4f}（归一化模型应接近 1.0）")
            hits = vector_store.search(db, kb.id, vec, 5)
            if not hits:
                print("  (无命中)")
                continue
            for i, h in enumerate(hits[:5], 1):
                print(f"  {i}. cos={h.dense_score:.4f} [{_bar(h.dense_score or 0)}] "
                      f"p{h.page_no} {h.document_id[:8]} | {h.content[:60].strip()}")

        print("\n=== 3. 混合检索对比（BM25 路能否救回关键词题）===")
        kw_hits_cache: dict[str, set[str]] = {}
        for q in queries[:2]:
            kw = keyword_store.search(db, kb.id, q, 5)
            kw_hits_cache[q] = {h.chunk_id for h in kw}
            print(f"\n问: {q}")
            print(f"  BM25 命中 {len(kw)} 条:")
            for i, h in enumerate(kw[:5], 1):
                print(f"    {i}. bm25={h.score:.4f} | {h.content[:60].strip()}")

        print("\n=== 4. 提示 ===")
        print("- 若 top1 余弦普遍 <0.3：可能切片太小/问题与文档领域不匹配，或模型不合适。")
        print("- 若 query 范数远离 1.0：确认嵌入服务端是否做了 normalize（本系统检索前会自行归一化，影响不大）。")
        print("- 若 BM25 能命中而向量不能：开 HYBRID_ENABLED=true 通常直接改善。")
        print("- 若语义题（如'住酒店能报多少'→'住宿费限额'）向量命中正确：管道没问题，问题在回答合成或你的期望口径。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG 检索诊断")
    parser.add_argument("--kb", default="", help="知识库名称（默认取第一个）")
    parser.add_argument("--queries", default="", help="逗号分隔的查询；留空用内置默认题")
    args = parser.parse_args()
    queries = [q.strip() for q in args.queries.split(",") if q.strip()] or DEFAULT_QUERIES
    embedding.clear_query_cache()
    return asyncio.run(diagnose(args.kb, queries))


if __name__ == "__main__":
    sys.exit(main())
