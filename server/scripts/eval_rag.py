"""RAG 检索质量评测：从 jsonl 出题，走真实检索链路，输出 recall/MRR 与失败样例。

不通 HTTP、不依赖服务启动：直接用应用 Engine/Session + embedding + vector_store。

用法：
    python -m scripts.eval_rag \
      --questions tests/fixtures/rag_eval.jsonl \
      --top-k 8 --out reports/rag_eval.csv

注意：
- 评测前需先把 tests/fixtures/rag_samples/ 下的样例文档上传到对应 KB
  （KB 名称与 jsonl 的 kb 字段一致）；本脚本不上传，只检索。
- E3 口径：multi 题会把 history[-1] 拼到 query 前，这是「评测侧代做 history 拼接」。
  D2 之后产品侧已有规则化改写（指代补全 + 阶段词继承），但只覆盖「短问句 + 指代词」
  这一种形态，本脚本仍按 oracle 拼接出题，故 multi 分数仍按 "with oracle rewrite"
  口径看，不能当成产品能力的完整证明；报告里必须注明。
- 所有检索改动必须贴出前后两版评测结果，否则不合入。
"""
import argparse
import asyncio
import csv
import json
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from app.core.database import get_session_factory  # noqa: E402
from app.models import Document, KnowledgeBase  # noqa: E402
from app.core.config import settings  # noqa: E402


def load_questions(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                rows.append(json.loads(line))
    return rows


def _hit_matches(hit, question: dict, doc_names: dict[str, str]) -> bool:
    """切片级判分（R1）：命中切片须属于正确文档，且包含 must_contain 全部关键词。

    只比文档名会让「每库 2 篇文档」的样例必然 recall=1.0（饱和假象）。
    必须深入切片内容，才能暴露答案被切块拆散、命中了同文档的无关段落等问题。
    """
    name = doc_names.get(hit.document_id)
    if question.get("doc") and name != question["doc"]:
        return False
    if question.get("page") is not None and hit.page_no != question["page"]:
        return False
    content = hit.content or ""
    for keyword in question.get("must_contain", []):
        if keyword not in content:
            return False
    return True


async def evaluate(db: Session, questions: list[dict], top_k: int) -> tuple[dict, list[dict]]:
    kb_cache: dict[str, KnowledgeBase] = {}
    doc_cache: dict[str, dict[str, str]] = {}
    metrics: dict[str, list[float]] = {"recall@4": [], "recall@8": [], "mrr@10": []}
    by_type: dict[str, dict[str, list[float]]] = {}
    failures: list[dict] = []

    for q in questions:
        kb_name = q.get("kb", "")
        kb = kb_cache.get(kb_name)
        if kb is None:
            kb = db.execute(
                select(KnowledgeBase).where(KnowledgeBase.name == kb_name)
            ).scalar_one_or_none()
            kb_cache[kb_name] = kb
        if kb is None:
            failures.append({
                "id": q.get("id"), "q": q["q"], "error": f"知识库不存在：{kb_name}",
            })
            continue
        if kb.id not in doc_cache:
            docs = db.execute(
                select(Document).where(Document.kb_id == kb.id)
            ).scalars().all()
            doc_cache[kb.id] = {d.id: d.filename for d in docs}

        query = q["q"]
        # 多轮题：把历史最后一轮 user 拼进来（与规划中的查询改写规则一致）。
        if q.get("history"):
            query = f"{q['history'][-1]} {query}"

        # 走与线上同一条检索链路（含 hybrid/rerank 开关），
        # 用假 user（id=kb.owner_id）绕过归属校验，不改评测语义。
        from types import SimpleNamespace
        from app.services import retrieval_service
        fake_user = SimpleNamespace(id=kb.owner_id)
        hits = await retrieval_service.search_kb(
            db, fake_user, kb.id, query, top_k=max(top_k, 10)
        )
        ranks = [
            i + 1 for i, h in enumerate(hits)
            if _hit_matches(h, q, doc_cache[kb.id])
        ]
        if q.get("answerable", True):
            scores = {
                "recall@4": 1.0 if any(r <= 4 for r in ranks) else 0.0,
                "recall@8": 1.0 if any(r <= 8 for r in ranks) else 0.0,
                "mrr@10": 1.0 / ranks[0] if ranks and ranks[0] <= 10 else 0.0,
            }
            for key, value in scores.items():
                metrics[key].append(value)
            qtype = q.get("type", "unknown")
            by_type.setdefault(qtype, {k: [] for k in scores})
            for key, value in scores.items():
                by_type[qtype][key].append(value)
            if not ranks:
                # E2：失败分类，便于调参时分清「文档没召回」与「同文档片段排错」。
                # 注：gold_split（金标跨切片）由 validate_eval_set.py 在题库层杜绝，
                # 运行时不再判——否则会把「检索没命中」误标成金标问题。
                expect_doc = q.get("doc")
                target_in_hits = any(
                    doc_cache[kb.id].get(h.document_id) == expect_doc for h in hits
                )
                kind = "doc_miss" if not target_in_hits else "chunk_miss"
                failures.append({
                    "id": q.get("id"), "type": q.get("type"), "q": q["q"],
                    "expect_doc": expect_doc, "kind": kind,
                    "top": " | ".join(
                        f"{doc_cache[kb.id].get(h.document_id, '?')}:{h.score:.3f}"
                        for h in hits[:8]
                    ),
                })
        else:
            # 无答案题：正确行为应是所有分数都很低（当前无阈值，仅记录观察值）。
            if hits:
                failures.append({
                    "id": q.get("id"), "type": "unanswerable", "q": q["q"],
                    "kind": "unanswerable",
                    "top": " | ".join(
                        f"{doc_cache[kb.id].get(h.document_id, '?')}:{h.score:.3f}"
                        for h in hits[:4]
                    ),
                    "note": "无答案题仍返回了结果，需阈值拒答（S3）",
                })

    summary = {k: round(sum(v) / len(v), 4) if v else None for k, v in metrics.items()}
    summary["questions"] = len(questions)
    summary["answerable"] = sum(1 for q in questions if q.get("answerable", True))
    summary["by_type"] = {
        qtype: {k: round(sum(v) / len(v), 4) if v else None for k, v in vals.items()}
        for qtype, vals in by_type.items()
    }
    return summary, failures


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG 检索质量评测")
    parser.add_argument("--questions", default="tests/fixtures/rag_eval.jsonl")
    parser.add_argument("--top-k", type=int, default=8)
    parser.add_argument("--hybrid", action="store_true", help="开启 BM25 混合检索")
    parser.add_argument("--rerank", action="store_true", help="开启 rerank（需独立端点可达）")
    parser.add_argument("--out", default="reports/rag_eval.csv")
    parser.add_argument("--runs", type=int, default=1, help="运行次数（>1 时取中位数并报告抖动范围）")
    parser.add_argument("--no-query-cache", action="store_true", help="清 query 向量缓存，测量裸 API 抖动")
    args = parser.parse_args()
    settings.hybrid_enabled = args.hybrid
    settings.rerank_enabled = args.rerank

    qpath = Path(args.questions)
    if not qpath.is_absolute():
        qpath = SERVER_ROOT / qpath
    questions = load_questions(qpath)
    if not questions:
        print("评测集为空")
        return 2

    # R3：多次运行时每次重新打开 Session，query 缓存跨次保留（复现产品行为）。
    # --no-query-cache 时每次清空，用于测量裸 API 的抖动幅度。
    from app.services import embedding as embedding_mod
    factory = get_session_factory()
    runs: list[tuple[dict, list[dict]]] = []
    for _ in range(max(1, args.runs)):
        if args.no_query_cache:
            embedding_mod.clear_query_cache()
        with factory() as db:
            runs.append(asyncio.run(evaluate(db, questions, args.top_k)))
    if len(runs) == 1:
        summary, failures = runs[0]
    else:
        # 取中位数：指标逐 key 排序取中间值； failures 取最后一次（仅作样例展示）。
        import statistics
        summary = dict(runs[0][0])
        for key in ("recall@4", "recall@8", "mrr@10"):
            summary[key] = statistics.median([r[0][key] for r in runs])
        summary["by_type"] = runs[len(runs) // 2][0]["by_type"]
        summary["answerable"] = runs[0][0]["answerable"]
        failures = runs[-1][1]
        print(f"多次运行（{len(runs)} 次）recall@4:",
              [round(r[0]['recall@4'], 4) for r in runs],
              f"中位数 {summary['recall@4']:.4f}")

    print("\n=== 评测结果（切片级判分：命中切片须包含 must_contain 全部关键词）===")
    for key, value in summary.items():
        if key != "by_type":
            print(f"{key}: {value}")
    print("按题型：")
    for qtype, vals in summary["by_type"].items():
        print(f"  {qtype}: {vals}")
    n = summary["answerable"]
    if n:
        print(f"recall@4 命中题数: {round(summary['recall@4'] * n):d}/{n}（多轮题为评测侧代做 history 拼接，非产品改写能力）")
    kinds: dict[str, int] = {}
    for f in failures:
        k = f.get("kind", "unanswerable" if f.get("type") == "unanswerable" else "unknown")
        kinds[k] = kinds.get(k, 0) + 1
    print(f"失败样例: {len(failures)}（分类 {kinds}）")

    out = Path(args.out)
    if not out.is_absolute():
        out = SERVER_ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["id", "type", "q", "expect_doc", "kind", "top", "note", "error"]
        )
        writer.writeheader()
        for row in failures:
            writer.writerow({k: row.get(k, "") for k in writer.fieldnames})
    print(f"失败样例已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
