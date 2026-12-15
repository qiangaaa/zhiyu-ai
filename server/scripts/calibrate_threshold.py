"""标定 S3 拒答阈值：收集可答题与无答案题的最高 dense 余弦分，找可分阈值。

用法：python -m scripts.calibrate_threshold [--hybrid]
输出每个候选阈值下的「无答案题拒答正确率」与「可答题误拒率」。
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from app.core.config import settings  # noqa: E402
from app.core.database import get_session_factory  # noqa: E402
from app.models import KnowledgeBase  # noqa: E402
from app.services import retrieval_service  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description="标定 S3 拒答阈值")
    parser.add_argument("--questions", default="tests/fixtures/rag_eval_project.jsonl")
    parser.add_argument("--hybrid", action="store_true")
    parser.add_argument("--top-k", type=int, default=8)
    args = parser.parse_args()
    settings.hybrid_enabled = args.hybrid

    qpath = Path(args.questions)
    if not qpath.is_absolute():
        qpath = SERVER_ROOT / qpath
    questions = [json.loads(line) for line in qpath.read_text(encoding="utf-8").splitlines() if line.strip()]

    rows: list[tuple[str, str, bool, float]] = []  # (id, type, answerable, max_dense)
    with get_session_factory()() as db:
        kbs = {kb.name: kb for kb in db.execute(select(KnowledgeBase)).scalars().all()}
        for q in questions:
            kb = kbs.get(q["kb"])
            if kb is None:
                continue
            query = q["q"]
            if q.get("history"):
                query = f"{q['history'][-1]} {query}"
            hits = await retrieval_service.search_kb(
                db, SimpleNamespace(id=kb.owner_id), kb.id, query, args.top_k
            )
            dense = [h.dense_score for h in hits if h.dense_score is not None]
            rows.append((q["id"], q["type"], q.get("answerable", True), max(dense) if dense else 0.0))

    answerable = [r for r in rows if r[2]]
    unanswerable = [r for r in rows if not r[2]]
    print(f"可答题 {len(answerable)} / 无答案题 {len(unanswerable)}")
    a_scores = sorted(r[3] for r in answerable)
    u_scores = sorted(r[3] for r in unanswerable)
    print(f"可答题  最高dense: min={a_scores[0]:.3f} p10={a_scores[len(a_scores)//10]:.3f} "
          f"中位={a_scores[len(a_scores)//2]:.3f} max={a_scores[-1]:.3f}")
    if u_scores:
        print(f"无答案题 最高dense: min={u_scores[0]:.3f} 中位={u_scores[len(u_scores)//2]:.3f} "
              f"max={u_scores[-1]:.3f}")
    print("\n阈值  | 无答案拒答正确率 | 可答题误拒率 | 误拒题数")
    for t in [round(x * 0.02, 2) for x in range(10, 40)]:
        correct_abstain = sum(1 for r in unanswerable if r[3] < t)
        false_abstain = [r for r in answerable if r[3] < t]
        print(f"{t:.2f}  | {correct_abstain}/{len(unanswerable)}"
              f" = {correct_abstain/max(len(unanswerable),1):.2f}        | "
              f"{len(false_abstain)}/{len(answerable)} = {len(false_abstain)/len(answerable):.3f}"
              f" | {','.join(r[0] for r in false_abstain[:5]) or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
