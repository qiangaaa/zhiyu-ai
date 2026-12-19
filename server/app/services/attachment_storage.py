"""对话附件存储层：上传校验、解析/切块、私有文件、图片压缩、绑定与事务后清理。

上下文构建与通读摘要策略不在此模块，分别见 attachment_context / attachment_full_read；
attachment_service 保留公共门面以兼容现有调用方。
"""
import io
import logging
import mimetypes
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import UploadFile
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.context_budget import estimate_tokens
from app.core.responses import BizError
from app.models import ChatAttachment, ChatAttachmentChunk
from app.models.base import new_id
from app.services import parsing
from app.services.attachment_limits import (
    CHUNK_CHARS,
    CHUNK_OVERLAP,
    HISTORY_SUMMARY_CHARS,
    IMAGE_MODEL_MAX_SIDE,
    IMAGE_MODEL_TARGET_BYTES,
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENT_CHUNKS,
    MAX_ATTACHMENT_INDEXED_CHUNKS,
    MAX_EXTRACTED_CHARS,
    MAX_FILES_PER_MESSAGE,
    MAX_INDEXED_CHARS,
    PENDING_TTL,
)

logger = logging.getLogger("zhiyu.attachments")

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
_CHAPTER_LINE_RE = re.compile(
    # S2：允许“第一章总则”“第一部分 总则”等 WPS/法规常见无分隔写法；
    # 单个“部”仍要求空白/标点/行尾，避免把“第一部手机”之类正文误判成标题。
    r"^第\s*[0-9零一二三四五六七八九十百千]+\s*(?:部分|章|节|篇|部(?=[\s:：、.．]|$))"
)

# 同一路径的“引用检查 + unlink”串行化，避免两个删除事务都看到对方已被删而
# 留下无人删除的最后一份文件；锁按路径只在进程内保留，不在删除后递归清理。
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _path_lock(storage_path: str) -> threading.Lock:
    """取得路径级删除锁，防止同进程多线程的 check-then-unlink 竞态。"""
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(storage_path, threading.Lock())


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
    if not pages:
        raise BizError(400, f"无法读取附件「{filename}」：未提取到文本内容")
    return pages, truncated, total


def _heading_from_line(line: str) -> str:
    """从一行中识别 Markdown 标题或“第 X 章/节”等标题，返回截短后的标题。"""
    text = line.strip()
    if not text:
        return ""
    if len(text) <= 200 and re.match(r"^#{1,6}\s+", text):
        return re.sub(r"^#{1,6}\s+", "", text).strip()[:100]
    if _CHAPTER_LINE_RE.match(text):
        return text[:100]
    return ""


def _heading_spans(content: str) -> list[tuple[str, int]]:
    """返回片段内标题及相对片段开头的字符偏移，供切块和目录区间定位。"""
    spans: list[tuple[str, int]] = []
    offset = 0
    for raw_line in content.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        title = _heading_from_line(line)
        if title:
            spans.append((title, offset))
        offset += len(raw_line)
    return spans


def _chunk_segments(content: str) -> list[str]:
    """S2：在标题行边界拆开跨章片段，避免同一片段把两个章节的目录区间叠在一起。"""
    spans = _heading_spans(content)
    starts = [offset for _title, offset in spans]
    if not starts:
        return [content]
    starts = sorted(set(starts))
    if starts[0] != 0:
        starts.insert(0, 0)
    segments: list[str] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(content)
        segment = content[start:end].strip()
        if segment:
            segments.append(segment)
    return segments


def _build_chunks_with_meta(
    pages: list[SimpleNamespace], filename: str,
) -> tuple[list[dict[str, Any]], bool]:
    """切块并返回是否因段数上限丢弃后续内容，保证摘要/截断提示与实际索引一致。"""
    raw = parsing.chunk_pages(pages, CHUNK_CHARS, CHUNK_OVERLAP)
    chunks: list[dict[str, Any]] = []
    current_title = ""
    truncated = False
    source_windows = 0
    for chunk in raw:
        raw_content = (chunk.content or "").strip()
        if not raw_content:
            continue
        # 上限约束“源窗口”数：按标题拆子块是同一窗口的细分，不应反过来挤掉后续原窗口。
        if source_windows >= MAX_ATTACHMENT_CHUNKS:
            truncated = True
            break
        source_windows += 1
        hard_limit_hit = False
        for content in _chunk_segments(raw_content):
            if len(chunks) >= MAX_ATTACHMENT_INDEXED_CHUNKS:
                truncated = True
                hard_limit_hit = True
                break
            # S2：片段按标题边界拆分后，每段最多一个章节标题，section_title 不再取整块最后一个。
            headings = _heading_spans(content)
            if headings:
                current_title = headings[-1][0]
            chunks.append({
                "index": len(chunks), "content": content, "page_no": chunk.page_no,
                "tokens": estimate_tokens(content), "section_title": current_title,
            })
        if hard_limit_hit:
            break
    return chunks, truncated


def _build_chunks(pages: list[SimpleNamespace], filename: str) -> list[dict[str, Any]]:
    """兼容旧调用：只返回分片列表（是否截断由 _build_chunks_with_meta 告知存储层）。"""
    return _build_chunks_with_meta(pages, filename)[0]


def _file_summary(filename: str, pages: list[SimpleNamespace], chunk_count: int, truncated: bool) -> str:
    """生成历史上下文用的简短文档摘要（确定性开头摘要，不额外调用模型）。"""
    text = "\n".join(page.text for page in pages)
    compact = re.sub(r"\s+", " ", text).strip()
    head = compact[:240] + ("…" if len(compact) > 240 else "")
    if truncated:
        # 页级/段级任一上限触发后都不能再把页文本总字数当成实际索引字数。
        body = f"共 {chunk_count} 段（文档过长，仅部分内容建立索引）"
    else:
        body = f"共 {chunk_count} 段，约 {len(text)} 字"
    summary = f"《{filename}》{body}。开头摘要：{head}"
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
    """异步入口只读取上传流；解析/压缩/落库等同步重活放到线程池执行。"""
    content = await upload.read()
    return await run_in_threadpool(
        _save_upload_bytes, db, user_id, upload.filename, upload.content_type, content
    )


def _save_upload_bytes(
    db: Session, user_id: str, raw_filename: str | None,
    content_type: str | None, content: bytes,
) -> ChatAttachment:
    """校验并保存单个上传文件，文本建分片索引，图片生成模型压缩副本。"""
    filename = _display_filename(raw_filename)
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise BizError(400, f"不支持的文件类型：{ext or '无扩展名'}")
    if not content:
        raise BizError(400, f"文件为空：{filename}")
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise BizError(400, f"文件过大：{filename}（单文件上限 20MB）")
    _check_magic(ext, content, filename)

    mime = _mime_for(ext, content_type)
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
            pages, pages_truncated, _chars = _parse_pages(path, filename, mime)
            chunks, chunks_truncated = _build_chunks_with_meta(pages, filename)
            if not chunks:
                raise BizError(400, f"无法读取附件「{filename}」：未提取到文本内容")
            summary = _file_summary(
                filename, pages, len(chunks), pages_truncated or chunks_truncated
            )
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
                section_title=chunk.get("section_title") or "",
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
        with _path_lock(storage_path):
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
            section_title=chunk.section_title or "",
        ))


def bind_to_message(
    db: Session, rows: list[ChatAttachment], message_id: str, conversation_id: str
) -> dict[str, str]:
    """把附件绑定到用户消息，返回旧附件 ID -> 本消息实际附件 ID 的映射。

    重试/继续读取复用的已绑定附件会复制一条共享存储的新记录；调用方需要
    用返回映射重写 attachment_context 的键，保证阅读进度仍能按实际附件显示。
    """
    mapping: dict[str, str] = {}
    for index, row in enumerate(rows):
        if row.message_id == message_id:
            row.sort_order = index
            mapping[row.id] = row.id
            continue
        if row.message_id is None:
            # O5：条件更新保证并发两条消息不会互相覆盖 message_id；
            # 只有真正从 NULL 改成当前消息的一方获得原记录。
            changed = db.query(ChatAttachment).filter(
                ChatAttachment.id == row.id,
                ChatAttachment.message_id.is_(None),
            ).update({
                ChatAttachment.message_id: message_id,
                ChatAttachment.conversation_id: conversation_id,
                ChatAttachment.sort_order: index,
            }, synchronize_session=False)
            if changed == 1:
                row.message_id = message_id
                row.conversation_id = conversation_id
                row.sort_order = index
                mapping[row.id] = row.id
                continue
            # 竞争失败：另一事务已绑定到别的消息；读取最新值后走克隆分支。
            db.refresh(row)
            if row.message_id == message_id:
                row.sort_order = index
                mapping[row.id] = row.id
                continue
        if row.message_id != message_id:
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
            mapping[row.id] = clone_id
    return mapping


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


def cleanup_unused_paths(db: Session, paths: set[str]) -> None:
    """事务提交后清理不再被任何附件记录引用的磁盘文件（含图片压缩副本）。"""
    if paths:
        _unlink_if_unused(db, paths)


def delete_user_attachments(db: Session, user_id: str) -> set[str]:
    """删除某用户的全部附件/分片记录并返回候选文件路径（提交后统一清理）。"""
    rows = db.execute(
        select(ChatAttachment).where(ChatAttachment.user_id == user_id)
    ).scalars().all()
    if not rows:
        return set()
    paths: set[str] = set()
    ids: list[str] = []
    for row in rows:
        ids.append(row.id)
        paths.update(_row_paths(row))
    db.query(ChatAttachmentChunk).filter(ChatAttachmentChunk.attachment_id.in_(ids)).delete(
        synchronize_session=False
    )
    db.query(ChatAttachment).filter(ChatAttachment.user_id == user_id).delete(
        synchronize_session=False
    )
    db.flush()
    return paths


def delete_conversation_attachments(db: Session, conversation_id: str) -> set[str]:
    """只删除会话内附件/分片记录并返回候选文件路径。

    不在此处触碰磁盘：调用方必须先提交外层事务，再调用 cleanup_unused_paths，
    否则后续审计写入或 commit 失败回滚时会出现“记录还在、文件已经删了”。
    """
    rows = db.execute(
        select(ChatAttachment).where(ChatAttachment.conversation_id == conversation_id)
    ).scalars().all()
    if not rows:
        return set()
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
    return paths
