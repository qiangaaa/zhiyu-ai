"""终极诊断：把对话实际发给模型的 messages 完整打出来。

回答"检索到的知识到底有没有进 prompt"——不再靠猜：
- 工作室路径：模拟 _retrieve_context + _build_messages，打印 system 全文，
  重点看 {知识库检索结果} 占位符有没有被替换（应用提示词没写占位符=知识丢失）；
- 通用路径：模拟 route + retrieve + _build_general_messages，打印 system 全文。

只读，不调模型、不花钱、不改数据。

用法（容器内 /app）：
    python -m scripts.diagnose_prompt --query "你那句话" --mode studio --assistant "应用名"
    python -m scripts.diagnose_prompt --query "你那句话" --mode general --conversation <会话ID>
打印的 system 里若出现「[1] ...」切片 = 知识进去了；若只有提示词模板/空占位符 = 没进去。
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
from app.models import Assistant, Conversation, User  # noqa: E402
from app.services import chat_service, embedding, retrieval_service  # noqa: E402
from app.services import general_knowledge_service as gks  # noqa: E402

SEPARATOR = "=" * 70


def show(title: str, text: str) -> None:
    print(f"\n{SEPARATOR}\n{title}\n{SEPARATOR}")
    print(text if text else "(空)")


async def studio_mode(db, query: str, assistant_name: str) -> int:
    assistant = db.execute(
        select(Assistant).where(Assistant.name == assistant_name)
    ).scalar_one_or_none()
    if assistant is None:
        names = list(db.execute(select(Assistant.name)).scalars().all())
        print(f"应用 '{assistant_name}' 不存在。现有应用: {names}")
        return 1
    show("应用的 system_prompt 模板", assistant.system_prompt)
    has_ph = "{知识库检索结果}" in (assistant.system_prompt or "")
    print(f"\n>>> 模板含 {{知识库检索结果}} 占位符: {'是' if has_ph else '否 ← 知识会丢失！'}")

    user = db.execute(select(User).limit(1)).scalar_one_or_none()
    refs, filenames = await chat_service._retrieve_context(db, user, assistant, query)
    print(f"\n检索到 {len(refs)} 条引用")
    for r in refs:
        print(f"  [{r['index']}] score={r.get('score')} | {(r.get('content') or '')[:80].strip()}")

    retrieved = "\n\n".join(
        f"[{r['index']}] {r.get('content') or r['snippet']}" for r in refs
    ) if refs else "（知识库无足够依据）"
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d %H:%M")
    system = retrieval_service.render_system_prompt(assistant.system_prompt or "", query, retrieved, now)
    show("实际发给模型的 system（最终）", system)
    print(f"\n>>> 最终 system 里含知识切片标记 '[1]': {'是 ✓ 知识已传入' if '[1]' in system else '否 ✗ 知识没进 prompt'}")
    return 0


async def general_mode(db, query: str, conv_id: str) -> int:
    try:
        route_result = await gks.route(db, query)
        hits = await gks.retrieve(db, route_result)
    except Exception as exc:  # noqa: BLE001
        print(f"路由异常: {exc}")
        route_result, hits = gks.RouteResult(None, [], "miss"), []
    print(f"路由: by={route_result.matched_by} category={getattr(route_result.category, 'name', None)} hits={len(hits)}")
    for h in hits:
        print(f"  score={h.dense_score} | {h.content[:80].strip()}")

    knowledge_system = gks.build_system_prompt(hits, "2026-12-14 18:00") if hits else None
    show("注入的知识 system", knowledge_system or "(None — 没有知识注入)")
    conv = db.get(Conversation, conv_id) if conv_id else None
    if conv is None:
        first = db.execute(select(Conversation).limit(1)).scalar_one_or_none()
        print(f"\n未指定/找不到会话 {conv_id}；用现有会话 {getattr(first, 'id', None)} 演示拼装")
        conv = first
    if conv is None:
        print("没有会话，跳过 messages 拼装演示")
        return 0
    msgs = chat_service._build_general_messages(db, conv, query, knowledge_system=knowledge_system)
    show("实际发给模型的 messages（全文）", "\n\n".join(f"[{m['role']}] {m['content']}" for m in msgs))
    has = any("[1]" in m["content"] for m in msgs if m["role"] == "system")
    print(f"\n>>> system 里含知识切片 '[1]': {'是 ✓' if has else '否 ✗ 知识没进 prompt'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="prompt 注入诊断")
    parser.add_argument("--query", default="出差住宿费能报多少钱")
    parser.add_argument("--mode", choices=["studio", "general"], default="studio")
    parser.add_argument("--assistant", default="", help="studio 模式：应用名")
    parser.add_argument("--conversation", default="", help="general 模式：会话ID")
    args = parser.parse_args()
    embedding.clear_query_cache()
    factory = get_session_factory()
    with factory() as db:
        if args.mode == "studio":
            return asyncio.run(studio_mode(db, args.query, args.assistant))
        return asyncio.run(general_mode(db, args.query, args.conversation))


if __name__ == "__main__":
    sys.exit(main())
