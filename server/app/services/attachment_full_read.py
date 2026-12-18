"""对话附件通读策略层：通读意图判断、滚动批次计划与实际 usage 统计。"""
import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.context_budget import estimate_tokens
from app.models import ChatAttachment, ChatAttachmentChunk
from app.services.attachment_context import (
    AttachmentContextResult,
    _previous_used,
    chunks_by_attachments,
)
from app.services.attachment_limits import FULL_READ_BATCH_TOKENS, FULL_READ_MAX_BATCHES

_FULL_READ_HINTS = (
    "全文", "整份", "整个文档", "整篇", "通读", "逐条", "所有条款", "全部条款",
    "所有内容", "完整总结", "全文总结", "整个文件", "这份文件", "这份文档", "这份规范",
)
_SUMMARY_WORDS = ("总结", "概括", "梳理", "摘要", "要点")


def wants_full_read(query: str) -> bool:
    """判断是否是通读/整体总结类请求；带具体页码/条款号的窄问题不走通读。"""
    text = (query or "").strip().lower()
    if not text:
        return False
    if re.search(r"第\s*\d+\s*(页|条|节|章|段|款|项)", text):
        return False
    if any(hint in text for hint in _FULL_READ_HINTS):
        return True
    return any(word in text for word in _SUMMARY_WORDS) and not re.search(r"\d", text)


def _full_read_plan(
    db: Session, files: list[ChatAttachment], *,
    chunks_map: dict[str, list[ChatAttachmentChunk]] | None = None,
) -> tuple[list[str], dict[str, set[int]], bool]:
    """生成通读批次与实际参与的分片索引，严格在批次数上限处停止且不遗留半批。"""
    if chunks_map is None:
        chunks_map = chunks_by_attachments(db, [row.id for row in files])
    batches: list[str] = []
    current: list[str] = []
    current_tokens = 0
    used_map: dict[str, set[int]] = {row.id: set() for row in files}
    stop = False

    def flush() -> None:
        nonlocal current, current_tokens
        if current:
            batches.append("\n\n".join(current))
        current = []
        current_tokens = 0

    for row in files:
        chunks = chunks_map.get(row.id, [])
        for chunk in chunks:
            if stop:
                break
            page = f"·第 {chunk.page_no} 页" if chunk.page_no else ""
            piece = f"《{row.filename}》〔片段 {chunk.chunk_index + 1}/{len(chunks)}{page}〕\n{chunk.content}"
            cost = estimate_tokens(piece)
            if current and current_tokens + cost > FULL_READ_BATCH_TOKENS:
                flush()
                if len(batches) >= FULL_READ_MAX_BATCHES:
                    stop = True
                    break
            current.append(piece)
            current_tokens += cost
            used_map[row.id].add(chunk.chunk_index)
        if stop:
            break
    if not stop:
        flush()
    total_chunks = sum(len(chunks) for chunks in chunks_map.values())
    truncated = sum(len(indices) for indices in used_map.values()) < total_chunks
    return batches[:FULL_READ_MAX_BATCHES], used_map, truncated


def full_read_batches(db: Session, rows: list[ChatAttachment] | None) -> list[str]:
    """把当前文件附件的分片按顺序打成通读批次，每批不超过约 6000 token。"""
    files = [row for row in (rows or []) if row.kind == "file"]
    return _full_read_plan(db, files)[0]


def full_read_usage(
    db: Session, rows: list[ChatAttachment] | None, conversation_id: str | None = None,
) -> dict[str, Any]:
    """按实际进入滚动摘要的分片生成使用记录；20 批截断后剩余片段仍保持未读。"""
    result = AttachmentContextResult()
    files = [row for row in (rows or []) if row.kind == "file"]
    chunks_map = chunks_by_attachments(db, [row.id for row in files])
    _batches, used_map, _truncated = _full_read_plan(db, files, chunks_map=chunks_map)
    previous = _previous_used(db, conversation_id, files)
    for row in files:
        chunks = chunks_map.get(row.id, [])
        indices = [chunk.chunk_index for chunk in chunks]
        used = sorted(used_map.get(row.id, set()))
        result.used[row.id] = used
        result.unread[row.id] = sorted(set(indices) - previous.get(row.id, set()) - set(used))
        result.total[row.id] = len(indices)
        result.modes[row.id] = "full"
    return result.as_dict()
