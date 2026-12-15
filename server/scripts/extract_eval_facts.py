"""从大库抽取事实句，供人工编写评测集时参考（金标必须来自文档原文）。"""
import re
import sys
from pathlib import Path

from sqlalchemy import select

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from app.core.database import get_session_factory  # noqa: E402
from app.models import Document, DocumentChunk, KnowledgeBase  # noqa: E402

KB_NAME = "zhiyu开发知识库"
OUT = SERVER_ROOT / "reports" / "eval_facts.txt"


def is_fact_line(line: str) -> bool:
    """保留含数字或明确结论的正文行，剔除标题/表格/空行/引用块。"""
    s = line.strip()
    if len(s) < 15 or len(s) > 200:
        return False
    if s.startswith(("#", ">", "|", "---", "- ", "* ", "```")):
        return False
    if " > " in s:  # 切块前缀行
        return False
    if not re.search(r"\d|✅|❌|通过|失败|支持|不支持|已修|未实现", s):
        return False
    return True


def main() -> None:
    with get_session_factory()() as db:
        kb = db.execute(
            select(KnowledgeBase).where(KnowledgeBase.name == KB_NAME)
        ).scalar_one_or_none()
        if kb is None:
            print(f"知识库不存在：{KB_NAME}")
            sys.exit(2)
        docs = db.execute(
            select(Document).where(Document.kb_id == kb.id).order_by(Document.filename)
        ).scalars().all()
        lines: list[str] = []
        for doc in docs:
            chunks = db.execute(
                select(DocumentChunk)
                .where(DocumentChunk.document_id == doc.id)
                .order_by(DocumentChunk.chunk_index)
            ).scalars().all()
            facts = []
            for chunk in chunks:
                for line in chunk.content.splitlines():
                    if is_fact_line(line) and line not in facts:
                        facts.append(line.strip())
            if facts:
                lines.append(f"### {doc.filename}")
                for fact in facts[:8]:
                    lines.append(f"  - {fact}")
                lines.append("")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"抽取完成：{OUT}（{len(lines)} 行）")


if __name__ == "__main__":
    main()
