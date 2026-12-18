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
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
from app.models import ChatAttachment, ChatAttachmentChunk, Message
from app.models.base import new_id
from app.services import parsing

logger = logging.getLogger("zhiyu.attachments")

# 同一路径的“引用检查 + unlink”串行化，避免两个删除事务都看到对方已被删而
# 留下无人删除的最后一份文件；锁按路径只在进程内保留，不在删除后递归清理。
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _path_lock(storage_path: str) -> threading.Lock:
    """取得路径级删除锁，防止同进程多线程的 check-then-unlink 竞态。"""
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(storage_path, threading.Lock())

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
_CHAPTER_LINE_RE = re.compile(
    r"^第\s*[0-9零一二三四五六七八九十百千]+\s*[章节篇部](?:\s|[:：、.．]|$)"
)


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


def _build_chunks(pages: list[SimpleNamespace], filename: str) -> list[dict[str, Any]]:
    """把解析出的页面切成有上下文的片段，保留页码、章节标题与 token 数。"""
    raw = parsing.chunk_pages(pages, CHUNK_CHARS, CHUNK_OVERLAP)
    chunks: list[dict[str, Any]] = []
    current_title = ""
    for index, chunk in enumerate(raw[:MAX_ATTACHMENT_CHUNKS]):
        content = (chunk.content or "").strip()
        if not content:
            continue
        # 片段可能横跨两个章节；取片段内最后一个标题作为它所属章节，
        # 这样“只读第 X 节”时能包含该章节的开头片段，不依赖固定字符窗口。
        headings = [title for line in content.splitlines() if (title := _heading_from_line(line))]
        if headings:
            current_title = headings[-1]
        chunks.append({
            "index": index, "content": content, "page_no": chunk.page_no,
            "tokens": estimate_tokens(content), "section_title": current_title,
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
    headings: list[tuple[str, int, int | None]] = []
    last_title = ""
    for chunk in chunks:
        for line in chunk.content.splitlines():
            title = _heading_from_line(line)
            if title and title != last_title:
                headings.append((title, chunk.chunk_index, chunk.page_no))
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

    if headings:
        first_start = headings[0][1]
        if chunks[0].chunk_index < first_start:
            append_section("文档开头", chunks[0].chunk_index, first_start - 1)
        for index, (title, start, _page) in enumerate(headings):
            next_start = headings[index + 1][1] if index + 1 < len(headings) else None
            end = chunks[-1].chunk_index if next_start is None else max(start, next_start - 1)
            append_section(title, start, end)
    else:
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
        cost = (chunk.token_count or estimate_tokens(chunk.content)) + 24
        if used + cost > budget_tokens:
            continue
        selected.append(chunk)
        used += cost
    return sorted(selected, key=lambda chunk: chunk.chunk_index)


def _select_in_order(
    chunks: list[ChatAttachmentChunk], budget_tokens: int
) -> list[ChatAttachmentChunk]:
    """按原文顺序选取连续片段（手动选章/页与继续读取使用），并预留标题 token。"""
    if budget_tokens <= 0:
        return []
    selected: list[ChatAttachmentChunk] = []
    used = 0
    for chunk in sorted(chunks, key=lambda item: item.chunk_index):
        cost = (chunk.token_count or estimate_tokens(chunk.content)) + 24
        if used + cost > budget_tokens:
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
                chosen = _select_in_order(pending, chunk_budget)
                mode = "continue"
                note = f"继续读取下一批片段（此前已读 {len(previously_read)}/{len(chunks)} 段）"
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
