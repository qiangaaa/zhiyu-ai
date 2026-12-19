"""按当前解析/切块/嵌入配置，原地重建指定知识库的索引（不删文档、不换源文件）。

用途：切块策略或嵌入模型变更后，让旧库与新策略一致。`process_document` 已经
是「解析→切块→嵌入→清旧切片→落库」的幂等流水线，本脚本只负责逐篇调度。

用法：
    python -m scripts.reindex_kb --kb "zhiyu开发知识库"
    python -m scripts.reindex_kb --kb "zhiyu开发知识库" --limit 5  # 小批试跑

注意：
- 会真实调用嵌入端点（按切片数计费/耗时），重建期间该库检索结果会变化；
- 只重建源文件仍可访问的文档，缺源文件会记失败任务并跳过；
- 重建完需重跑 eval_rag 与阈值标定，不能沿用旧分数。
"""
import argparse
import asyncio
import sys
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from sqlalchemy import or_, select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import get_session_factory  # noqa: E402
from app.models import Document, KnowledgeBase, TaskRecord, User  # noqa: E402
from app.models.base import new_id  # noqa: E402
from app.services.document_service import process_document  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description="原地重建知识库索引")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--kb", help="知识库名称（精确匹配；重名时必须加 --owner 或改用 --kb-id）")
    target.add_argument("--kb-id", help="知识库 ID（唯一，推荐）")
    parser.add_argument("--owner", help="知识库所有者用户名或用户 ID，用于重名时消歧")
    parser.add_argument("--limit", type=int, default=0, help="只重建前 N 篇（0=全部）")
    args = parser.parse_args()

    factory = get_session_factory()
    with factory() as db:
        stmt = select(KnowledgeBase)
        if args.kb_id:
            stmt = stmt.where(KnowledgeBase.id == args.kb_id)
        else:
            stmt = stmt.where(KnowledgeBase.name == args.kb)
            if args.owner:
                stmt = stmt.join(User, User.id == KnowledgeBase.owner_id).where(
                    or_(User.username == args.owner, User.id == args.owner)
                )
        candidates = db.execute(stmt).scalars().all()
        if not candidates:
            print(f"知识库不存在：{args.kb_id or args.kb}")
            return 1
        if len(candidates) > 1:
            print("匹配到多个同名知识库，请用 --kb-id 或 --owner 消歧：")
            for candidate in candidates:
                print(f"  {candidate.id}  {candidate.name}  owner={candidate.owner_id}")
            return 1
        kb = candidates[0]
        docs = db.execute(
            select(Document).where(Document.kb_id == kb.id).order_by(Document.filename)
        ).scalars().all()
        total_docs = len(docs)
        if args.limit:
            docs = docs[:args.limit]
    if not docs:
        print("没有可重建的文档")
        return 1

    print(f"重建 {kb.name}（{kb.id}）：{len(docs)} 篇（{kb.chunk_size} 字/块，overlap={kb.chunk_overlap}）")
    ok = failed = 0
    for index, doc in enumerate(docs, 1):
        with factory() as db:
            task = TaskRecord(
                id=new_id(), user_id=kb.owner_id, doc_id=doc.id,
                type="reindex", status="pending",
            )
            db.add(task)
            db.commit()
            await process_document(db, doc.id, task.id)
            # doc 来自已关闭的会话（detached），这里重新取一次状态。
            status = db.get(Document, doc.id).status
        mark = "OK" if status == "ready" else "FAIL"
        print(f"[{index}/{len(docs)}] {mark} {doc.filename}")
        ok += status == "ready"
        failed += status != "ready"
    # 只有全部文档都按当前嵌入配置重建成功时，才更新知识库的索引模型标记；
    # 使用 --limit 分批重建时保持旧标记，避免把未重建的文档误认为新索引。
    if failed == 0 and len(docs) == total_docs:
        with factory() as db:
            current_kb = db.get(KnowledgeBase, kb.id)
            if current_kb is not None:
                current_kb.embedding_model = settings.embedding_model_name
                current_kb.embedding_dim = settings.embedding_dim
                db.commit()
                print(f"已更新索引模型标记：{settings.embedding_model_name}（{settings.embedding_dim} 维）")
    print(f"完成：成功 {ok}，失败 {failed}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
