"""校验评测集：每题的 doc 必须在 KB 内，且 must_contain 全部出现在该文档切片中。

用法：python -m scripts.validate_eval_set tests/fixtures/rag_eval_project.jsonl
"""
import json
import sys
from pathlib import Path

from sqlalchemy import select

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from app.core.database import get_session_factory  # noqa: E402
from app.models import Document, DocumentChunk, KnowledgeBase  # noqa: E402


def main() -> int:
    qpath = Path(sys.argv[1]) if len(sys.argv) > 1 else SERVER_ROOT / "tests/fixtures/rag_eval_project.jsonl"
    if not qpath.is_absolute():
        qpath = SERVER_ROOT / qpath
    questions = [json.loads(line) for line in qpath.read_text(encoding="utf-8").splitlines() if line.strip()]

    with get_session_factory()() as db:
        kb_names = {q["kb"] for q in questions}
        kbs = {
            kb.name: kb for kb in db.execute(
                select(KnowledgeBase).where(KnowledgeBase.name.in_(kb_names))
            ).scalars().all()
        }
        docs: dict[str, str] = {}  # doc_id -> filename
        texts: dict[str, str] = {}  # doc_id -> 全部切片正文
        chunk_texts: dict[str, list[str]] = {}  # doc_id -> 各切片正文（E1：金标须同片）
        for kb in kbs.values():
            for doc in db.execute(
                select(Document).where(Document.kb_id == kb.id)
            ).scalars().all():
                docs[doc.id] = doc.filename
                doc_chunks = db.execute(
                    select(DocumentChunk).where(DocumentChunk.document_id == doc.id)
                ).scalars().all()
                texts[doc.id] = "".join(c.content for c in doc_chunks)
                chunk_texts[doc.id] = [c.content for c in doc_chunks]

    problems: list[str] = []
    counts = {"fact": 0, "number": 0, "multi": 0, "unanswerable": 0}
    for q in questions:
        counts[q["type"]] = counts.get(q["type"], 0) + 1
        if not q.get("answerable", True):
            continue
        kb = kbs.get(q["kb"])
        if kb is None:
            problems.append(f"{q['id']}: KB 不存在 {q['kb']}")
            continue
        # 按文件名找文档
        match = [did for did, name in docs.items() if name == q["doc"]]
        if not match:
            problems.append(f"{q['id']}: 文档不存在 {q['doc']}")
            continue
        did = match[0]
        for kw in q.get("must_contain", []):
            if kw not in texts[did]:
                problems.append(f"{q['id']}: 金标词缺失 [{kw}] in {q['doc']}")
        # E1：全部金标词必须同时出现在同一个切片里，否则构造性不可命中。
        kws = q.get("must_contain", [])
        if kws and not any(all(kw in c for kw in kws) for c in chunk_texts[did]):
            problems.append(f"{q['id']}: 金标词跨切片（无单片同时包含 {kws}）in {q['doc']}")

    print(f"总题数 {len(questions)}，分布 {counts}")
    if problems:
        print(f"发现 {len(problems)} 个问题：")
        for p in problems:
            print("  ", p)
        return 1
    print("全部金标校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
