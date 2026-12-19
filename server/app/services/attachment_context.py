"""对话附件上下文层：序列化/目录、按预算选片、手动/继续读取模式、提示拼装与摘要回写。"""
import base64
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context_budget import estimate_tokens
from app.core.responses import BizError
from app.models import ChatAttachment, ChatAttachmentChunk, Message
from app.services.attachment_limits import ATTACHMENT_CONTEXT_BUDGET_TOKENS, HISTORY_SUMMARY_CHARS
from app.services.attachment_storage import _heading_spans, _safe_path

# 每片段实际输出还带“片段 n/总数·章节名·页码”元数据；按上限 40 字章节名估算，
# 预留 80 token 才不会被小片段的数量累积放大、把后段相关片段挤出预算。
_CHUNK_META_RESERVE_TOKENS = 80

@dataclass
class AttachmentContextResult:
    """单轮附件上下文及使用情况；used/unread/total/modes 均按当前附件 ID 索引。"""

    text: str = ""
    used: dict[str, list[int]] = field(default_factory=dict)
    unread: dict[str, list[int]] = field(default_factory=dict)
    total: dict[str, int] = field(default_factory=dict)
    modes: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """转换为可 JSON 保存/SSE 发送的元数据。"""
        return {
            "used": self.used, "unread": self.unread,
            "total": self.total, "modes": self.modes,
        }


def serialize(row: ChatAttachment) -> dict[str, Any]:
    """转换为公开附件元数据，不暴露存储路径与提取正文；可带简短摘要。"""
    return {
        "id": row.id,
        "filename": row.filename,
        "mime_type": row.mime_type,
        "size": row.size,
        "kind": row.kind,
        "text_ready": bool(row.extracted_text),
        "summary": row.summary or "",
        "chunk_count": row.chunk_count or 0,
        # P3-1：克隆附件共享同一 storage_path，用不可逆短哈希作为前端稳定文件身份。
        "content_key": hashlib.sha256(row.storage_path.encode("utf-8")).hexdigest()[:16],
    }


def remap_attachment_context(
    context: dict[str, Any] | None, mapping: dict[str, str]
) -> dict[str, Any] | None:
    """按旧附件 ID → 新附件 ID 映射重写阅读记录四个字典的键（fork/重试克隆共用）。"""
    if not context:
        return context
    remapped = dict(context)
    for key in ("used", "unread", "total", "modes"):
        values = context.get(key)
        if isinstance(values, dict):
            remapped[key] = {
                mapping.get(str(attachment_id), str(attachment_id)): value
                for attachment_id, value in values.items()
            }
    return remapped


def outline(db: Session, row: ChatAttachment) -> dict[str, Any]:
    """返回附件目录/页码/片段预览，供前端选择阅读范围与继续读取。

    只返回片段预览与 token 数，不在这里一次性下发全部正文；实际阅读由
    用户选择片段索引或“继续读取”按钮交给后端完成。
    """
    chunks = list(db.execute(
        select(ChatAttachmentChunk)
        .where(ChatAttachmentChunk.attachment_id == row.id)
        .order_by(ChatAttachmentChunk.chunk_index)
    ).scalars().all())
    if not chunks:
        # 图片及 0016 之前的旧附件没有分片；目录接口应返回空目录而不是 500。
        return {"attachment": serialize(row), "chunks": [], "sections": [], "pages": []}
    pages: list[dict[str, Any]] = []
    for chunk in chunks:
        if chunk.page_no is not None:
            if not pages or pages[-1]["page_no"] != chunk.page_no:
                pages.append({
                    "page_no": chunk.page_no, "start_index": chunk.chunk_index,
                    "end_index": chunk.chunk_index, "chunk_count": 1,
                })
            else:
                pages[-1]["end_index"] = chunk.chunk_index
                pages[-1]["chunk_count"] += 1
    # 目录从片段正文中识别所有标题行（不只依赖每片最后一个标题），这样
    # 同一片段里包含多个短章节时，每个章节仍能单独出现在目录里供勾选。
    headings: list[tuple[str, int, int | None, int]] = []
    last_title = ""
    for chunk in chunks:
        for title, offset in _heading_spans(chunk.content):
            if title != last_title:
                headings.append((title, chunk.chunk_index, chunk.page_no, offset))
                last_title = title
    sections: list[dict[str, Any]] = []

    def append_section(title: str, start: int, end: int) -> None:
        """按起止片段索引生成目录项并汇总页码范围。"""
        in_range = [chunk for chunk in chunks if start <= chunk.chunk_index <= end]
        page_values = [chunk.page_no for chunk in in_range if chunk.page_no is not None]
        sections.append({
            "title": title, "start_index": start, "end_index": end,
            "chunk_count": len(in_range),
            "page_start": min(page_values) if page_values else None,
            "page_end": max(page_values) if page_values else None,
        })

    # P3-4：旧附件一个 chunk 可能包含多个标题，区间无法按 chunk 精确拆分；
    # 此时不返回重叠 sections，前端按 chunk 片段列表安全选择，避免整章跨选。
    legacy_overlapping_sections = len({item[1] for item in headings}) < len(headings)
    if headings and not legacy_overlapping_sections:
        first_start = headings[0][1]
        if chunks[0].chunk_index < first_start:
            append_section("文档开头", chunks[0].chunk_index, first_start - 1)
        for index, (title, start, _page, _offset) in enumerate(headings):
            next_start = headings[index + 1][1] if index + 1 < len(headings) else None
            end = chunks[-1].chunk_index if next_start is None else max(start, next_start - 1)
            append_section(title, start, end)
    elif not headings:
        # 无标题行时按已保存的章节字段（通常为空）兜底为单个目录组。
        title = (chunks[0].section_title or "").strip() or "未分章节"
        append_section(title, chunks[0].chunk_index, chunks[-1].chunk_index)
    chunk_items = [{
        "index": chunk.chunk_index,
        "page_no": chunk.page_no,
        "section_title": chunk.section_title or "",
        "token_count": chunk.token_count,
        "preview": re.sub(r"\s+", " ", chunk.content).strip()[:180],
    } for chunk in chunks]
    return {
        "attachment": serialize(row),
        "chunks": chunk_items,
        "sections": sections,
        "pages": pages,
    }


def rows_by_messages(db: Session, message_ids: list[str]) -> dict[str, list[ChatAttachment]]:
    """批量查询多条消息的附件，按消息分组并维持上传顺序。"""
    if not message_ids:
        return {}
    rows = db.execute(
        select(ChatAttachment)
        .where(ChatAttachment.message_id.in_(message_ids))
        .order_by(ChatAttachment.sort_order, ChatAttachment.created_at, ChatAttachment.id)
    ).scalars().all()
    grouped: dict[str, list[ChatAttachment]] = {}
    for row in rows:
        grouped.setdefault(row.message_id or "", []).append(row)
    return grouped


def chunks_by_attachments(db: Session, attachment_ids: list[str]) -> dict[str, list[ChatAttachmentChunk]]:
    """批量读取文档附件分片，按附件分组且保持原文顺序。"""
    if not attachment_ids:
        return {}
    rows = db.execute(
        select(ChatAttachmentChunk)
        .where(ChatAttachmentChunk.attachment_id.in_(attachment_ids))
        .order_by(ChatAttachmentChunk.attachment_id, ChatAttachmentChunk.chunk_index)
    ).scalars().all()
    grouped: dict[str, list[ChatAttachmentChunk]] = {}
    for row in rows:
        grouped.setdefault(row.attachment_id, []).append(row)
    return grouped


def _query_terms(text: str) -> set[str]:
    """把问题拆成英文词与中文 2/3 字词组，用于不依赖 embedding 的片段初筛。"""
    lower = (text or "").lower()
    terms = set(re.findall(r"[a-z0-9_]{2,}", lower))
    for run in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        for width in (2, 3):
            for index in range(0, max(0, len(run) - width + 1)):
                terms.add(run[index:index + width])
    return terms


def _select_relevant_chunks(
    chunks: list[ChatAttachmentChunk], terms: set[str], budget_tokens: int
) -> list[ChatAttachmentChunk]:
    """按问题词命中度选片段；没有命中时按原顺序填入预算；输出按原文顺序。"""
    if budget_tokens <= 0 or not chunks:
        return []
    if not terms:
        ranked = list(chunks)
    else:
        def score(chunk: ChatAttachmentChunk) -> int:
            content = (chunk.content or "").lower()
            return sum(content.count(term) for term in terms) * 2 + (3 if chunk.chunk_index == 0 else 0)

        scored = [(score(chunk), chunk) for chunk in chunks]
        if max(item[0] for item in scored) <= 0:
            ranked = list(chunks)
        else:
            ranked = [chunk for _score, chunk in sorted(scored, key=lambda item: (-item[0], item[1].chunk_index))]
    selected: list[ChatAttachmentChunk] = []
    used = 0
    for chunk in ranked:
        # 预留“〔片段 n/总数〕”标题的 token，避免选片时刚好塞满、按原文顺序
        # 输出时后面的高分片段反而因标题开销被丢弃（长文档唯一命中被前文挤出）。
        cost = (chunk.token_count or estimate_tokens(chunk.content)) + _CHUNK_META_RESERVE_TOKENS
        if used + cost > budget_tokens:
            continue
        selected.append(chunk)
        used += cost
    return sorted(selected, key=lambda chunk: chunk.chunk_index)


def _select_in_order(
    chunks: list[ChatAttachmentChunk], budget_tokens: int,
    *, stop_on_overflow: bool = False,
) -> list[ChatAttachmentChunk]:
    """按原文顺序选取片段；continue 模式遇超预算立即停止以保持连续阅读。"""
    if budget_tokens <= 0:
        return []
    selected: list[ChatAttachmentChunk] = []
    used = 0
    for chunk in sorted(chunks, key=lambda item: item.chunk_index):
        cost = (chunk.token_count or estimate_tokens(chunk.content)) + _CHUNK_META_RESERVE_TOKENS
        if used + cost > budget_tokens:
            if stop_on_overflow:
                break
            continue
        selected.append(chunk)
        used += cost
    return selected


def validate_turn_options(
    rows: list[ChatAttachment] | None,
    selections: dict[str, list[int]] | None,
    continue_ids: list[str] | None,
) -> None:
    """校验本轮手动选片/继续读取参数只引用本轮附件，且两者不能作用于同一附件。"""
    ids = {row.id for row in (rows or [])}
    for attachment_id in (selections or {}):
        if attachment_id not in ids:
            raise BizError(400, "附件选择参数包含未知附件，请重新选择")
    for attachment_id in (continue_ids or []):
        if attachment_id not in ids:
            raise BizError(400, "继续读取参数包含未知附件，请重新选择")
    both = set((selections or {}).keys()) & set(continue_ids or [])
    if both:
        raise BizError(400, "同一附件不能同时手动选择片段和继续读取")


def validate_turn_request(
    db: Session,
    rows: list[ChatAttachment] | None,
    selections: dict[str, list[int]] | None,
    continue_ids: list[str] | None,
) -> None:
    """在返回 StreamingResponse 之前校验选片范围/索引与继续读取对象，保证接口直接 400。

    SSE 阶段再报 400 已经来不及改 HTTP 状态，前端只能看到 200 + error 事件。
    """
    selected_rows = rows or []
    validate_turn_options(selected_rows, selections, continue_ids)
    by_id = {row.id: row for row in selected_rows}
    for attachment_id, indices in (selections or {}).items():
        row = by_id[attachment_id]
        if row.kind != "file":
            raise BizError(400, "图片附件不支持选择片段")
        requested = {int(item) for item in indices}
        if not requested:
            raise BizError(400, f"附件「{row.filename}」至少需要选择一个片段")
        valid = set(db.execute(
            select(ChatAttachmentChunk.chunk_index).where(
                ChatAttachmentChunk.attachment_id == attachment_id,
                ChatAttachmentChunk.chunk_index.in_(requested),
            )
        ).scalars().all())
        if requested - valid:
            raise BizError(400, f"附件「{row.filename}」选中的片段不存在，请重新打开目录选择")
    for attachment_id in (continue_ids or []):
        row = by_id[attachment_id]
        if row.kind != "file":
            raise BizError(400, "图片附件不支持继续读取")


def _previous_used(
    db: Session, conversation_id: str | None, rows: list[ChatAttachment]
) -> dict[str, set[int]]:
    """按存储路径汇总历史消息已读取片段；附件重试/继续时 id 会变但文件路径共享。"""
    result: dict[str, set[int]] = {row.id: set() for row in rows}
    if not conversation_id:
        return result
    messages = list(db.execute(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.role == "user",
            Message.attachment_context.is_not(None),
        )
    ).scalars().all())
    if not messages:
        return result
    grouped = rows_by_messages(db, [message.id for message in messages])
    by_path: dict[str, set[int]] = {}
    for message in messages:
        context = message.attachment_context or {}
        used = context.get("used") if isinstance(context, dict) else None
        if not isinstance(used, dict):
            continue
        for attachment in grouped.get(message.id, []):
            indices = used.get(attachment.id)
            if isinstance(indices, list):
                by_path.setdefault(attachment.storage_path, set()).update(
                    int(item) for item in indices if isinstance(item, int)
                )
    return {row.id: set(by_path.get(row.storage_path, set())) for row in rows}


def build_current_context_result(
    db: Session, query: str, rows: list[ChatAttachment] | None,
    token_budget: int = ATTACHMENT_CONTEXT_BUDGET_TOKENS,
    *,
    selections: dict[str, list[int]] | None = None,
    continue_ids: list[str] | None = None,
    conversation_id: str | None = None,
) -> AttachmentContextResult:
    """构造本轮附件上下文及使用记录。

    模式优先级：用户手动选择 > 继续读取下一批 > 自动按问题检索。所有模式
    共用 token 预算和片段标题预留；未读只统计历史消息与本轮都未使用过的片段。
    """
    rows = rows or []
    validate_turn_options(rows, selections, continue_ids)
    if not rows:
        return AttachmentContextResult()
    previous = _previous_used(db, conversation_id, rows)
    result = AttachmentContextResult()
    remaining = max(0, int(token_budget))
    terms = _query_terms(query)
    chunks_map = chunks_by_attachments(db, [row.id for row in rows if row.kind == "file"])
    blocks: list[str] = []
    for index, row in enumerate(rows, start=1):
        if row.kind == "image":
            block = f"[附件 {index}] 图片：{row.filename}（图片随本条消息的视觉输入提供）"
            cost = estimate_tokens(block)
            if cost <= remaining:
                blocks.append(block)
                remaining -= cost
            continue
        chunks = chunks_map.get(row.id, [])
        header = f"[附件 {index}] 文件：{row.filename}"
        if not chunks:
            text = (row.extracted_text or row.summary or "").strip()
            if not text:
                continue
            header_cost = estimate_tokens(header)
            if header_cost > remaining:
                continue
            body_budget = max(0, remaining - header_cost - 24)
            excerpt = text[:max(0, int(body_budget * 1.2))]
            cost = estimate_tokens(excerpt)
            if cost > body_budget and excerpt:
                excerpt = excerpt[:max(0, len(excerpt) // 2)]
            blocks.append(f"{header}（旧附件无分片，仅截取可用摘录）\n{excerpt}")
            remaining = max(0, remaining - header_cost - estimate_tokens(excerpt) - 10)
            continue
        all_indices = [chunk.chunk_index for chunk in chunks]
        chunk_by_index = {chunk.chunk_index: chunk for chunk in chunks}
        result.total[row.id] = len(chunks)
        previously_read = previous.get(row.id, set())
        manual_requested = bool(selections and row.id in selections)
        continue_requested = bool(continue_ids and row.id in continue_ids)
        total_tokens = sum(chunk.token_count or estimate_tokens(chunk.content) for chunk in chunks)
        header_cost = estimate_tokens(header) + 24
        if header_cost > remaining:
            mode = "manual" if manual_requested else "continue" if continue_requested else "relevant"
            result.modes[row.id] = mode
            result.used[row.id] = []
            result.unread[row.id] = sorted(set(all_indices) - previously_read)
            continue
        remaining -= header_cost
        chunk_budget = max(0, remaining - 16)
        if manual_requested:
            raw_selection = (selections or {}).get(row.id) or []
            requested = sorted({int(item) for item in raw_selection})
            if not requested:
                raise BizError(400, f"附件「{row.filename}」至少需要选择一个片段")
            if any(item not in set(all_indices) for item in requested):
                raise BizError(400, f"附件「{row.filename}」选中的片段不存在，请重新打开目录选择")
            chosen = _select_in_order([chunk_by_index[item] for item in requested], chunk_budget)
            mode = "manual"
            note = f"按用户手动选择读取片段（已选 {len(requested)} 段）"
        elif continue_requested:
            pending = [chunk for chunk in chunks if chunk.chunk_index not in previously_read]
            if not pending:
                chosen = []
                mode = "continue"
                note = "所有片段已读取完毕"
            else:
                chosen = _select_in_order(pending, chunk_budget, stop_on_overflow=True)
                mode = "continue"
                if chosen:
                    note = f"继续读取下一批片段（此前已读 {len(previously_read)}/{len(chunks)} 段）"
                else:
                    # Y6：下一个待读片段本身就超过本轮预算时明确告知，避免静默零进展。
                    note = (
                        f"下一待读片段（片段 {pending[0].chunk_index + 1}）超过本轮 token 预算，"
                        "未读取新片段；请手动选择较短范围或提高上下文预算"
                    )
        elif total_tokens <= remaining - 8:
            chosen = list(chunks)
            mode = "all"
            note = "全文已放入本轮上下文"
        else:
            chosen = _select_relevant_chunks(chunks, terms, chunk_budget)
            mode = "relevant"
            note = "文档较长，按当前问题选取相关片段（未全量注入）"
        lines = [f"{header}（共 {len(chunks)} 段，{note}）"]
        used_indices: list[int] = []
        for chunk in chosen:
            meta = f"片段 {chunk.chunk_index + 1}/{len(chunks)}"
            section = (chunk.section_title or "").strip()
            if section:
                meta += f"·{section[:40]}"
            if chunk.page_no:
                meta += f"·第 {chunk.page_no} 页"
            piece = f"〔{meta}〕\n{chunk.content}"
            cost = estimate_tokens(piece)
            if cost > remaining:
                continue
            lines.append(piece)
            remaining -= cost
            used_indices.append(chunk.chunk_index)
        blocks.append("\n\n".join(lines))
        result.used[row.id] = sorted(used_indices)
        result.unread[row.id] = sorted(set(all_indices) - previously_read - set(used_indices))
        result.modes[row.id] = mode
    result.text = "\n\n".join(blocks).strip()
    return result


def build_current_context(
    db: Session, query: str, rows: list[ChatAttachment] | None,
    token_budget: int = ATTACHMENT_CONTEXT_BUDGET_TOKENS,
) -> str:
    """兼容旧调用：只返回本轮附件上下文字符串（自动检索模式）。"""
    return build_current_context_result(db, query, rows, token_budget).text


def compose_prompt_text(content: str, attachment_context: str) -> str:
    """把当前问题和按预算选出的附件上下文拼成上游 user 文本。"""
    base = (content or "").strip()
    if not attachment_context:
        return base
    prefix = base if base else "用户未输入文字，仅上传了附件。"
    return f"{prefix}\n\n【用户上传的附件】\n{attachment_context}"


def _read_model_image(row: ChatAttachment) -> tuple[bytes, str] | None:
    """读取图片给模型的字节：优先压缩副本，失败时回退原图。"""
    candidates: list[tuple[str | None, str]] = []
    if row.model_storage_path:
        candidates.append((row.model_storage_path, "image/jpeg"))
    candidates.append((row.storage_path, row.mime_type or "image/png"))
    for storage_path, mime in candidates:
        if not storage_path:
            continue
        try:
            return _safe_path(storage_path).read_bytes(), mime
        except (OSError, BizError):
            continue
    return None


def compose_user_content(
    content: str, rows: list[ChatAttachment] | None, attachment_context: str
) -> str | list[dict[str, Any]]:
    """构造上游 user content：文本 + 本轮选出的附件上下文 + 图片（压缩前）数据块。"""
    rows = rows or []
    text = compose_prompt_text(content, attachment_context)
    images = [row for row in rows if row.kind == "image"]
    if not images:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for row in images:
        loaded = _read_model_image(row)
        if loaded is None:
            continue
        raw, mime = loaded
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"},
        })
    return parts


def history_text(content: str, rows: list[ChatAttachment] | None) -> str:
    """历史消息只带附件简短摘要，不重复注入全文/图片二进制。"""
    if not rows:
        return content
    lines: list[str] = []
    for index, row in enumerate(rows, start=1):
        kind = "图片" if row.kind == "image" else "文件"
        summary = (row.summary or "").strip() or "暂无文字摘要"
        lines.append(f"[历史附件 {index}] {kind}：{row.filename}｜摘要：{summary}")
    return f"{content}\n\n【用户此前上传的附件摘要（不重复发送原文）】\n" + "\n".join(lines)


def record_reply_summary(db: Session, attachment_ids: list[str], final_text: str) -> None:
    """本轮成功回答后给尚无摘要的图片补一条简短文字摘要，供后续历史使用。"""
    ids = [item for item in dict.fromkeys(attachment_ids) if item]
    text = re.sub(r"\s+", " ", final_text or "").strip()
    if not ids or not text:
        return
    rows = db.execute(select(ChatAttachment).where(ChatAttachment.id.in_(ids))).scalars().all()
    changed = False
    for row in rows:
        if not row.summary:
            row.summary = text[:HISTORY_SUMMARY_CHARS]
            changed = True
    if changed:
        db.commit()
