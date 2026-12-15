"""通用对话路由诊断：为什么"连了知识库"模型却说没资料？

只读地打印：每个启用分类的路由规则、问句与分类描述的余弦分、阈值判定、
分类绑定的 KB 是否存在且归属系统账号。一次定位卡在哪一关（规则/阈值/绑定）。

用法（服务器容器内，工作目录 /app）：
    python -m scripts.diagnose_route
    python -m scripts.diagnose_route --query "出差住宿费能报多少"
    python -m scripts.diagnose_route --query "..." --threshold 0.35 --try

--try 会用新阈值试算一次命中结果，方便在改 .env 前先验证 0.55 是不是元凶。
不改数据、不写库，可放心运行。
"""
import argparse
import asyncio
import sys
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from app.core.config import settings  # noqa: E402
from app.core.database import get_session_factory  # noqa: E402
from app.core.route_rules import compile_rules  # noqa: E402
from app.models import KnowledgeBase  # noqa: E402
from app.services import embedding, query_rewrite  # noqa: E402
from app.services.general_knowledge_service import (  # noqa: E402
    SYSTEM_USERNAME, _cache_descriptions, _categories, _cosine, _system_user_id,
)


async def diagnose(query: str, threshold: float, do_try: bool) -> int:
    factory = get_session_factory()
    with factory() as db:
        categories = _categories(db)
        print(f"启用分类数: {len(categories)}")
        if not categories:
            print("没有任何启用的分类 —— 路由必然 miss，通用对话拿不到资料")
            return 1
        system_id = _system_user_id(db)
        print(f"系统账号: {SYSTEM_USERNAME} -> {system_id or '不存在！分类绑定的库 owner 必须是它'}")

        normalized = query_rewrite.normalize(query)
        print(f"\n问句: {query}")
        print(f"归一化: {normalized}")
        print(f"当前阈值 GENERAL_KB_ROUTE_THRESHOLD: {settings.general_kb_route_threshold}")

        # 规则命中优先，先看规则
        print("\n=== 规则匹配 ===")
        any_rule = False
        for c in categories:
            try:
                patterns = compile_rules(c.route_rules)
            except Exception as exc:  # noqa: BLE001
                print(f"  [{c.name}] 规则编译失败: {exc}")
                continue
            hit = [p.pattern for p in patterns if p.search(normalized)]
            if hit:
                any_rule = True
                print(f"  [{c.name}] 命中规则: {hit}")
        if not any_rule:
            print("  无规则命中 -> 走向量兜底（下面看余弦分）")

        # 向量兜底：query + 所有描述一次 embed
        missing, descriptions = _cache_descriptions(categories)
        texts = [query] + [query_rewrite.normalize(c.description.strip()) for c in missing]
        vectors = await embedding.embed_texts(texts)
        qv = vectors[0]
        for cat, vec in zip(missing, vectors[1:]):
            descriptions[cat.id] = vec

        print("\n=== 向量兜底：问句 vs 分类描述余弦 ===")
        print(f"当前阈值 {settings.general_kb_route_threshold} / 试算阈值 {threshold}")
        best = -1.0
        best_cat = None
        for c in categories:
            desc = c.description.strip()
            if not desc or c.id not in descriptions:
                score = None
            else:
                score = _cosine(qv, descriptions[c.id])
                if score > best:
                    best, best_cat = score, c
            kb = db.get(KnowledgeBase, c.kb_id) if c.kb_id else None
            kb_info = (
                f"绑定={kb.name}({'owner OK' if kb.owner_id == system_id else 'owner 不符!'})"
                if kb else f"kb_id={'空' if not c.kb_id else c.kb_id + ' 找不到库!'}"
            )
            mark = ""
            if score is not None:
                mark = " <<< 命中" if score > settings.general_kb_route_threshold else ""
                if do_try and score > threshold:
                    mark += " [试算阈值下命中]"
            if score is not None:
                print(f"  [{c.name}] cos={score:.4f}{mark}")
                print(f"      {kb_info}{mark}")
            else:
                print(f"  [{c.name}] cos=无描述")

        print("\n=== 结论 ===")
        if any_rule:
            print("  规则已命中 -> 若仍无资料，问题不在路由，查分类绑定的 KB 与检索。")
        else:
            print(f"  最高分: {best_cat.name if best_cat else '无'} = {best:.4f}")
            print(f"  当前阈值下: {'命中' if best > settings.general_kb_route_threshold else '未命中（MISS）——模型因此拿不到任何资料'}")
            if best <= settings.general_kb_route_threshold:
                print(f"  建议：把 GENERAL_KB_ROUTE_THRESHOLD 从 {settings.general_kb_route_threshold} 调到略低于 {best:.3f}，")
                print("        例如取 best - 0.05，再用 eval / 真实问答确认不误触发。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="通用对话路由诊断")
    parser.add_argument("--query", default="出差住宿费能报多少钱", help="要诊断的问句")
    parser.add_argument("--threshold", type=float, default=0.35, help="--try 时试算的阈值")
    parser.add_argument("--try", action="store_true", dest="do_try", help="用新阈值试算命中")
    args = parser.parse_args()
    embedding.clear_query_cache()
    return asyncio.run(diagnose(args.query, args.threshold, args.do_try))


if __name__ == "__main__":
    sys.exit(main())
