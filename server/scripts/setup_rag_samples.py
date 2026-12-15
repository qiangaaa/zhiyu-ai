"""百炼联调准备：建样例 KB + 上传虚构样例文档，跑完整解析/嵌入流水线。

只用 tests/fixtures/rag_samples/ 下自造的虚构文档，禁止真实单位文件。
默认幂等：同名 KB/文档已存在会跳过；--force 时用当前切块策略重建已有文档，
让评测基线固定在同一套切片上（验收 S1）。

用法：
    python -m scripts.setup_rag_samples [--force]
"""
import argparse
import asyncio
import shutil
import sys
from pathlib import Path

from sqlalchemy import select

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from app.core.config import settings  # noqa: E402
from app.core.database import get_session_factory  # noqa: E402
from app.models import Document, DocumentChunk, KnowledgeBase, TaskRecord, User  # noqa: E402
from app.models.base import new_id  # noqa: E402
from app.services import document_service  # noqa: E402

SAMPLES = SERVER_ROOT / "tests" / "fixtures" / "rag_samples"
# KB 名必须与 rag_eval.jsonl 的 kb 字段一致。
KB_LAYOUT = {
    "样例售后库": ["售后服务规范样例.md", "保修政策样例.md"],
    "样例制度库": ["差旅与报销制度样例.md", "员工手册样例.md"],
}


async def main() -> int:
    parser = argparse.ArgumentParser(description="建样例 KB 并上传虚构文档")
    parser.add_argument(
        "--force", action="store_true",
        help="已存在的文档也用当前切块策略重建（清旧切片后重新解析/嵌入）",
    )
    args = parser.parse_args()

    if not SAMPLES.is_dir():
        print(f"样例目录不存在：{SAMPLES}")
        return 2
    factory = get_session_factory()
    with factory() as db:
        owner = db.execute(select(User).order_by(User.created_at)).scalars().first()
        if owner is None:
            print("库里没有用户，请先创建管理员")
            return 2
        upload_root = Path(settings.upload_dir).resolve()
        upload_root.mkdir(parents=True, exist_ok=True)

        for kb_name, filenames in KB_LAYOUT.items():
            kb = db.execute(
                select(KnowledgeBase).where(KnowledgeBase.name == kb_name)
            ).scalar_one_or_none()
            if kb is None:
                kb = KnowledgeBase(
                    id=new_id(), owner_id=owner.id, name=kb_name,
                    description="联调用虚构样例，非真实单位资料",
                    chunk_size=500, chunk_overlap=50,
                    embedding_model=settings.embedding_model_name,
                    embedding_dim=settings.embedding_dim,
                )
                db.add(kb)
                db.commit()
                db.refresh(kb)
                print(f"[KB] 新建 {kb_name} ({kb.id})")
            else:
                print(f"[KB] 已存在 {kb_name} ({kb.id})，跳过")

            for filename in filenames:
                existed = db.execute(
                    select(Document).where(
                        Document.kb_id == kb.id, Document.filename == filename
                    )
                ).scalar_one_or_none()
                src = SAMPLES / filename
                if not src.is_file():
                    print(f"  [文档] 样例文件缺失：{filename}")
                    continue

                if existed is not None:
                    if not args.force:
                        print(f"  [文档] {filename} 已存在，跳过（--force 可重建）")
                        continue
                    # S1：用当前切块策略重建已有文档（复用原文件，不重新上传）。
                    doc_id = existed.id
                    db.query(DocumentChunk).filter_by(document_id=doc_id).delete()
                    task_id = new_id()
                    db.add(TaskRecord(
                        id=task_id, type="reindex", status="pending", progress=0,
                        user_id=owner.id, doc_id=doc_id,
                    ))
                    db.commit()
                    await document_service.process_document(db, doc_id, task_id)
                    db.refresh(existed)
                    print(f"  [文档] {filename} 重建 → {existed.status}，{existed.chunk_count} 块")
                    continue

                storage_path = f"{kb.id}/{new_id()}_{filename}"
                dest = upload_root / storage_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)

                doc_id = new_id()
                task_id = new_id()
                db.add(Document(
                    id=doc_id, kb_id=kb.id, filename=filename,
                    size=src.stat().st_size, mime_type="text/markdown",
                    status="pending", storage_path=storage_path,
                    chunk_count=0,
                ))
                db.add(TaskRecord(
                    id=task_id, type="upload", status="pending", progress=0,
                    user_id=owner.id, doc_id=doc_id,
                ))
                db.commit()
                await document_service.process_document(db, doc_id, task_id)
                doc = db.get(Document, doc_id)
                print(f"  [文档] {filename} → {doc.status}，{doc.chunk_count} 块")

    print("\n样例准备完成。运行评测：")
    print("  python -m scripts.eval_rag --top-k 8 --out reports/rag_eval.csv")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
