"""对话附件：上传校验、私有存储、分片检索、摘要与图片压缩。

- 上传时立即建立分片索引与简短摘要，避免每次调用模型都注入全文。
- 每轮只按预算选取相关分片；通读类任务可使用分轮滚动摘要。
- 图片原图用于下载/预览，另存一份压缩 JPEG 作为模型输入。
- 历史消息只带附件摘要，不重复注入全文或图片二进制。
"""
import base64
import io
import logging
import mimetypes
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import UploadFile
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.context_budget import estimate_tokens
from app.core.responses import BizError
from app.models import ChatAttachment, ChatAttachmentChunk
from app.models.base import new_id
from app.services import parsing

logger = logging.getLogger("zhiyu.attachments")

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_FILES_PER_MESSAGE = 5
MAX_EXTRACTED_CHARS = 12000
MAX_CONTEXT_CHARS = 24000
PENDING_TTL = timedelta(hours=24)

# 大文件不再全文塞入模型：单文档最多索引 20 万字，切成约 900 字/段。
MAX_INDEXED_CHARS = 200_000
CHUNK_CHARS = 900
CHUNK_OVERLAP = 120
MAX_ATTACHMENT_CHUNKS = 240
ATTACHMENT_CONTEXT_BUDGET_TOKENS = 12000
HISTORY_SUMMARY_CHARS = 400
FULL_READ_BATCH_TOKENS = 6000
FULL_READ_MAX_BATCHES = 20
IMAGE_MODEL_MAX_SIDE = 1568
IMAGE_MODEL_TARGET_BYTES = 1_500_000

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
DOCUMENT_EXTS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".csv",
    ".txt", ".md", ".html", ".htm", ".wps", ".et", ".dps",
}
TEXT_CODE_EXTS = {
    ".json", ".xml", ".yaml", ".yml", ".log", ".ini", ".conf",
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".sql", ".css", ".sh",
}
ALLOWED_EXTS = IMAGE_EXTS | DOCUMENT_EXTS | TEXT_CODE_EXTS

IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}
_OLE2 = bytes.fromhex("d0cf11e0a1b11ae1")
_DOC_MAGICS: dict[str, tuple[bytes, ...]] = {
    ".pdf": (b"%PDF",),
    ".docx": (b"PK",),
    ".pptx": (b"PK",),
    ".xlsx": (b"PK",),
    ".wps": (b"PK", _OLE2),
    ".et": (b"PK", _OLE2),
    ".dps": (b"PK", _OLE2),
    ".xls": (_OLE2,),
}
_FULL_READ_HINTS = (
    "全文", "整份", "整个文档", "整篇", "通读", "逐条", "所有条款", "全部条款",
    "所有内容", "完整总结", "全文总结", "整个文件", "这份文件", "这份文档", "这份规范",
)
_SUMMARY_WORDS = ("总结", "概括", "梳理", "摘要", "要点")


def _upload_root() -> Path:
    """返回上传根目录，所有对话附件都放在其 chat/<user_id>/ 下。"""
    return Path(settings.upload_dir).resolve()


def _safe_path(storage_key: str) -> Path:
    """解析相对存储键并拒绝路径穿越。"""
    root = _upload_root()
    candidate = (root / storage_key).resolve()
    if not candidate.is_relative_to(root):
        raise BizError(400, "附件路径不合法")
    return candidate


def resolve_storage_path(storage_key: str) -> Path:
    """供受保护的内容下载端点解析并校验附件存储路径。"""
    return _safe_path(storage_key)


def _display_filename(raw: str | None) -> str:
    """只保留原始文件名，去掉浏览器可能带上的本地路径，并限制数据库长度。"""
    name = (raw or "未命名文件").replace("\\", "/").rsplit("/", 1)[-1].strip() or "未命名文件"
    return name[:255]


def _check_magic(ext: str, content: bytes, filename: str) -> None:
    """二进制格式按魔数校验，阻止只改扩展名伪装的文件。"""
    if ext in IMAGE_EXTS:
        ok = False
        if ext == ".png":
            ok = content.startswith(b"\x89PNG\r\n\x1a\n")
        elif ext in {".jpg", ".jpeg"}:
            ok = content.startswith(b"\xff\xd8\xff")
        elif ext == ".gif":
            ok = content.startswith((b"GIF87a", b"GIF89a"))
        elif ext == ".webp":
            ok = len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
        elif ext == ".bmp":
            ok = content.startswith(b"BM")
        if not ok:
            raise BizError(400, f"图片内容与扩展名不符：{filename}")
        return
    accepted = _DOC_MAGICS.get(ext)
    if accepted is not None and not any(content.startswith(magic) for magic in accepted):
        raise BizError(400, f"文件内容与扩展名不符：{filename}（疑似伪装文件）")


def _mime_for(ext: str, upload_mime: str | None) -> str:
    """按扩展名归一化 MIME；图片不信任客户端上传的 content-type。"""
    if ext in IMAGE_MIMES:
        return IMAGE_MIMES[ext]
    guessed = mimetypes.guess_type(f"attachment{ext}")[0]
    return (guessed or upload_mime or "application/octet-stream")[:128]


def _parse_pages(path: Path, filename: str, mime: str) -> tuple[list[SimpleNamespace], bool, int]:
    """解析文档并按索引上限截取页面，返回（页面列表, 是否截断, 原文字符数）。"""
    try:
        parsed = parsing.parse_document(str(path), mime, filename)
    except BizError as exc:
        raise BizError(400, f"无法读取附件「{filename}」：{exc.message}") from exc
    except Exception as exc:  # noqa: BLE001 - 上传阶段统一转成用户可读错误
        detail = str(exc).strip()
        reason = detail if 0 < len(detail) <= 140 else "文件内容为空、损坏或格式不受支持"
        raise BizError(400, f"无法读取附件「{filename}」：{reason}") from exc
    pages: list[SimpleNamespace] = []
    total = 0
    truncated = False
    for page in parsed.pages:
        text = (page.text or "").strip()
        if not text:
            continue
        remaining = MAX_INDEXED_CHARS - total
        if remaining <= 0:
            truncated = True
            break
        if len(text) > remaining:
            text = text[:remaining]
            truncated = True
        pages.append(SimpleNamespace(page_no=page.page_no, text=text))
        total += len(text)
        if total >= MAX_INDEXED_CHARS:
            break
    if not pages:
        raise BizError(400, f"无法读取附件「{filename}」：未提取到文本内容")
    return pages, truncated, total


def _build_chunks(pages: list[SimpleNamespace], filename: str) -> list[dict[str, Any]]:
    """把解析出的页面切成有上下文的片段，保留页码与 token 数。"""
    raw = parsing.chunk_pages(pages, CHUNK_CHARS, CHUNK_OVERLAP)
    chunks: list[dict[str, Any]] = []
    for index, chunk in enumerate(raw[:MAX_ATTACHMENT_CHUNKS]):
        content = (chunk.content or "").strip()
        if not content:
            continue
        chunks.append({
            "index": index, "content": content, "page_no": chunk.page_no,
            "tokens": estimate_tokens(content),
        })
    return chunks


def _file_summary(filename: str, pages: list[SimpleNamespace], chunk_count: int, truncated: bool) -> str:
    """生成历史上下文用的简短文档摘要（确定性开头摘要，不额外调用模型）。"""
    text = "\n".join(page.text for page in pages)
    compact = re.sub(r"\s+", " ", text).strip()
    head = compact[:240] + ("…" if len(compact) > 240 else "")
    note = "（超长文档仅前 200000 字建立索引）" if truncated else ""
    summary = f"《{filename}》共 {chunk_count} 段，约 {len(text)} 字。开头摘要：{head}{note}"
    return summary[:HISTORY_SUMMARY_CHARS]


def _make_model_image_copy(original_path: Path, user_id: str, attachment_id: str) -> str | None:
    """生成供模型输入的压缩 JPEG 副本；原图保持不变用于预览和下载。"""
    try:
        from PIL import Image, ImageOps

        with Image.open(original_path) as source:
            source.seek(0)
            image = ImageOps.exif_transpose(source.copy())
            if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[-1])
                image = background
            elif image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail((IMAGE_MODEL_MAX_SIDE, IMAGE_MODEL_MAX_SIDE), Image.Resampling.LANCZOS)
            data = b""
            for quality in (82, 72, 62):
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=quality, optimize=True)
                data = buffer.getvalue()
                if len(data) <= IMAGE_MODEL_TARGET_BYTES:
                    break
            if len(data) > IMAGE_MODEL_TARGET_BYTES:
                image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=72, optimize=True)
                data = buffer.getvalue()
        relative = f"chat/{user_id}/{attachment_id}-model.jpg"
        path = _safe_path(relative)
        path.write_bytes(data)
        return relative
    except Exception as exc:  # noqa: BLE001 - 压缩失败时仍允许使用原图
        logger.warning("图片压缩副本生成失败（将使用原图）：%s", type(exc).__name__)
        return None


async def save_upload(db: Session, user_id: str, upload: UploadFile) -> ChatAttachment:
    """校验并保存单个上传文件，文本文件建立分片索引，图片生成模型压缩副本。"""
    filename = _display_filename(upload.filename)
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise BizError(400, f"不支持的文件类型：{ext or '无扩展名'}")
    content = await upload.read()
    if not content:
        raise BizError(400, f"文件为空：{filename}")
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise BizError(400, f"文件过大：{filename}（单文件上限 20MB）")
    _check_magic(ext, content, filename)

    mime = _mime_for(ext, upload.content_type)
    kind = "image" if ext in IMAGE_EXTS else "file"
    attachment_id = new_id()
    storage_path = f"chat/{user_id}/{attachment_id}{ext}"
    path = _safe_path(storage_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    model_path: Path | None = None
    try:
        path.write_bytes(content)
        chunks: list[dict[str, Any]] = []
        summary: str | None = None
        model_storage_path: str | None = None
        if kind == "image":
            model_storage_path = _make_model_image_copy(path, user_id, attachment_id)
            if model_storage_path:
                model_path = _safe_path(model_storage_path)
        else:
            pages, truncated, _chars = _parse_pages(path, filename, mime)
            chunks = _build_chunks(pages, filename)
            if not chunks:
                raise BizError(400, f"无法读取附件「{filename}」：未提取到文本内容")
            summary = _file_summary(filename, pages, len(chunks), truncated)
        extracted_text = None
        if chunks:
            extracted_text = "\n\n".join(item["content"] for item in chunks)[:MAX_EXTRACTED_CHARS]
        row = ChatAttachment(
            id=attachment_id,
            user_id=user_id,
            filename=filename,
            mime_type=mime,
            kind=kind,
            size=len(content),
            storage_path=storage_path,
            extracted_text=extracted_text,
            summary=summary,
            chunk_count=len(chunks),
            model_storage_path=model_storage_path,
        )
        db.add(row)
        db.flush()
        for chunk in chunks:
            db.add(ChatAttachmentChunk(
                id=new_id(), attachment_id=attachment_id,
                chunk_index=chunk["index"], content=chunk["content"],
                token_count=chunk["tokens"], page_no=chunk["page_no"],
            ))
        db.commit()
        db.refresh(row)
        return row
    except BizError:
        db.rollback()
        path.unlink(missing_ok=True)
        if model_path:
            model_path.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        path.unlink(missing_ok=True)
        if model_path:
            model_path.unlink(missing_ok=True)
        raise BizError(500, f"附件保存失败：{filename}") from exc


def _row_paths(row: ChatAttachment) -> set[str]:
    """附件拥有的磁盘文件相对路径（原图/原文件 + 模型压缩副本）。"""
    paths = {row.storage_path}
    if row.model_storage_path:
        paths.add(row.model_storage_path)
    return paths


def _unlink_if_unused(db: Session, paths: set[str]) -> None:
    """只在没有其他附件记录引用同一路径时删除磁盘文件（续写共享文件保护）。"""
    for storage_path in paths:
        still_used = db.execute(
            select(ChatAttachment.id)
            .where(or_(
                ChatAttachment.storage_path == storage_path,
                ChatAttachment.model_storage_path == storage_path,
            ))
            .limit(1)
        ).first()
        if still_used is None:
            try:
                _safe_path(storage_path).unlink(missing_ok=True)
            except BizError:
                pass


def purge_stale_pending(db: Session, user_id: str) -> None:
    """清理当前用户超过 24 小时仍未发送的附件，避免孤儿文件和分片长期占用磁盘。"""
    cutoff = datetime.now(UTC).replace(tzinfo=None) - PENDING_TTL
    rows = db.execute(
        select(ChatAttachment).where(
            ChatAttachment.user_id == user_id,
            ChatAttachment.message_id.is_(None),
            ChatAttachment.created_at < cutoff,
        )
    ).scalars().all()
    if not rows:
        return
    paths: set[str] = set()
    ids: list[str] = []
    for row in rows:
        paths.update(_row_paths(row))
        ids.append(row.id)
    db.query(ChatAttachmentChunk).filter(ChatAttachmentChunk.attachment_id.in_(ids)).delete(
        synchronize_session=False
    )
    for row in rows:
        db.delete(row)
    db.commit()
    _unlink_if_unused(db, paths)


def load_for_chat(
    db: Session, user_id: str, conversation_id: str, attachment_ids: list[str]
) -> list[ChatAttachment]:
    """在发送前校验附件归属并返回按请求顺序排列的附件记录。

    允许复用同一会话中已绑定用户消息的附件（重试场景）；新消息落库时会复制绑定，
    不会把旧消息的附件挪走。跨会话复用或不存在的附件直接拒绝。
    """
    ids = list(attachment_ids or [])
    if not ids:
        return []
    if len(ids) > MAX_FILES_PER_MESSAGE:
        raise BizError(400, f"每条消息最多上传 {MAX_FILES_PER_MESSAGE} 个附件")
    if len(set(ids)) != len(ids):
        raise BizError(400, "附件列表包含重复项，请重新选择")
    rows = db.execute(select(ChatAttachment).where(ChatAttachment.id.in_(ids))).scalars().all()
    by_id = {row.id: row for row in rows}
    if len(by_id) != len(ids):
        raise BizError(404, "附件不存在或已失效，请重新上传")
    ordered: list[ChatAttachment] = []
    for attachment_id in ids:
        row = by_id[attachment_id]
        if row.user_id != user_id:
            raise BizError(404, "附件不存在或已失效，请重新上传")
        if row.conversation_id is not None and row.conversation_id != conversation_id:
            raise BizError(400, "该附件已用于其他会话，请重新上传")
        if row.message_id is not None and row.conversation_id != conversation_id:
            raise BizError(400, "该附件已被使用，请重新上传")
        ordered.append(row)
    return ordered


def clone_attachment_chunks(db: Session, source_attachment_id: str, target_attachment_id: str) -> None:
    """复制一条附件的全部分片（用于重试/续写产生的共享文件的新附件记录）。"""
    chunks = db.execute(
        select(ChatAttachmentChunk)
        .where(ChatAttachmentChunk.attachment_id == source_attachment_id)
        .order_by(ChatAttachmentChunk.chunk_index)
    ).scalars().all()
    for chunk in chunks:
        db.add(ChatAttachmentChunk(
            id=new_id(), attachment_id=target_attachment_id,
            chunk_index=chunk.chunk_index, content=chunk.content,
            token_count=chunk.token_count, page_no=chunk.page_no,
        ))


def bind_to_message(
    db: Session, rows: list[ChatAttachment], message_id: str, conversation_id: str
) -> None:
    """把附件绑定到用户消息；重试复用的已绑定附件复制一条共享存储的新记录。"""
    for index, row in enumerate(rows):
        if row.message_id == message_id:
            row.sort_order = index
        elif row.message_id is None:
            row.message_id = message_id
            row.conversation_id = conversation_id
            row.sort_order = index
        else:
            clone_id = new_id()
            db.add(ChatAttachment(
                id=clone_id,
                user_id=row.user_id,
                conversation_id=conversation_id,
                message_id=message_id,
                filename=row.filename,
                mime_type=row.mime_type,
                kind=row.kind,
                size=row.size,
                sort_order=index,
                storage_path=row.storage_path,
                extracted_text=row.extracted_text,
                summary=row.summary,
                chunk_count=row.chunk_count,
                model_storage_path=row.model_storage_path,
            ))
            clone_attachment_chunks(db, row.id, clone_id)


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
        cost = (chunk.token_count or estimate_tokens(chunk.content)) + 24
        if used + cost > budget_tokens:
            continue
        selected.append(chunk)
        used += cost
    return sorted(selected, key=lambda chunk: chunk.chunk_index)


def build_current_context(
    db: Session, query: str, rows: list[ChatAttachment] | None,
    token_budget: int = ATTACHMENT_CONTEXT_BUDGET_TOKENS,
) -> str:
    """构造本轮附件上下文：小文档全量；大文档按问题选片；总 token 不超过预算。"""
    rows = rows or []
    if not rows:
        return ""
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
        total_tokens = sum(chunk.token_count or estimate_tokens(chunk.content) for chunk in chunks)
        header_cost = estimate_tokens(header) + 24
        if header_cost > remaining:
            continue
        remaining -= header_cost
        if total_tokens <= remaining - 8:
            chosen = list(chunks)
            note = "全文已放入本轮上下文"
        else:
            chosen = _select_relevant_chunks(chunks, terms, max(0, remaining - 16))
            note = "文档较长，按当前问题选取相关片段（未全量注入）"
        if not chosen:
            blocks.append(f"{header}（共 {len(chunks)} 段；本轮上下文预算不足，未选入片段）")
            continue
        lines = [f"{header}（共 {len(chunks)} 段，{note}）"]
        for chunk in chosen:
            page = f"·第 {chunk.page_no} 页" if chunk.page_no else ""
            piece = f"〔片段 {chunk.chunk_index + 1}/{len(chunks)}{page}〕\n{chunk.content}"
            cost = estimate_tokens(piece)
            if cost > remaining:
                continue
            lines.append(piece)
            remaining -= cost
        blocks.append("\n\n".join(lines))
    return "\n\n".join(blocks).strip()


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


def full_read_batches(db: Session, rows: list[ChatAttachment] | None) -> list[str]:
    """把当前文件附件的分片按顺序打成通读批次，每批不超过约 6000 token。"""
    files = [row for row in (rows or []) if row.kind == "file"]
    chunks_map = chunks_by_attachments(db, [row.id for row in files])
    batches: list[str] = []
    current: list[str] = []
    current_tokens = 0

    def flush() -> None:
        nonlocal current, current_tokens
        if current:
            batches.append("\n\n".join(current))
        current = []
        current_tokens = 0

    for row in files:
        chunks = chunks_map.get(row.id, [])
        for chunk in chunks:
            page = f"·第 {chunk.page_no} 页" if chunk.page_no else ""
            piece = f"《{row.filename}》〔片段 {chunk.chunk_index + 1}/{len(chunks)}{page}〕\n{chunk.content}"
            cost = estimate_tokens(piece)
            if current and current_tokens + cost > FULL_READ_BATCH_TOKENS:
                flush()
            current.append(piece)
            current_tokens += cost
            if len(batches) >= FULL_READ_MAX_BATCHES:
                break
        if len(batches) >= FULL_READ_MAX_BATCHES:
            break
    flush()
    return batches[:FULL_READ_MAX_BATCHES]


def update_file_summary(db: Session, attachment_id: str, summary: str) -> None:
    """把通读后的简短摘要写回单个文件附件，供后续历史上下文使用。"""
    row = db.get(ChatAttachment, attachment_id)
    if row is not None and summary:
        row.summary = summary[:HISTORY_SUMMARY_CHARS]
        db.commit()


def delete_pending(db: Session, user_id: str, attachment_id: str) -> None:
    """删除尚未发送的待发送附件；已随消息发送的附件不能从这里删除。"""
    row = db.get(ChatAttachment, attachment_id)
    if row is None or row.user_id != user_id:
        raise BizError(404, "附件不存在")
    if row.message_id is not None:
        raise BizError(400, "附件已随消息发送，不能单独删除")
    paths = _row_paths(row)
    db.query(ChatAttachmentChunk).filter(ChatAttachmentChunk.attachment_id == attachment_id).delete(
        synchronize_session=False
    )
    db.delete(row)
    db.commit()
    _unlink_if_unused(db, paths)


def delete_conversation_attachments(db: Session, conversation_id: str) -> None:
    """删除会话内全部附件/分片记录，并在没有其他记录引用时清理磁盘文件。"""
    rows = db.execute(
        select(ChatAttachment).where(ChatAttachment.conversation_id == conversation_id)
    ).scalars().all()
    if not rows:
        return
    paths: set[str] = set()
    ids = [row.id for row in rows]
    for row in rows:
        paths.update(_row_paths(row))
    db.query(ChatAttachmentChunk).filter(ChatAttachmentChunk.attachment_id.in_(ids)).delete(
        synchronize_session=False
    )
    db.query(ChatAttachment).filter_by(conversation_id=conversation_id).delete(
        synchronize_session=False
    )
    db.flush()
    _unlink_if_unused(db, paths)
