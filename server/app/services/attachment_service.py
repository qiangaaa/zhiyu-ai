"""对话附件：上传校验、私有存储、文本提取与模型上下文拼装。

上传先创建待发送记录（message_id 为空），用户消息落库时再绑定。
文本类附件复用知识库文档解析器提取正文；图片不提取文本，支持视觉的模型会收到 image_url。
"""
import base64
import mimetypes
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.responses import BizError
from app.models import ChatAttachment
from app.models.base import new_id
from app.services import parsing

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_FILES_PER_MESSAGE = 5
MAX_EXTRACTED_CHARS = 12000
MAX_CONTEXT_CHARS = 24000
PENDING_TTL = timedelta(hours=24)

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


def _extract_file_text(path: Path, filename: str, mime: str) -> str:
    """用知识库文档解析器提取附件正文，并截断过长的内容以保护模型上下文。"""
    try:
        parsed = parsing.parse_document(str(path), mime, filename)
        pages = [(page.text or "").strip() for page in parsed.pages if (page.text or "").strip()]
        text = "\n\n".join(pages).strip()
    except BizError as exc:
        raise BizError(400, f"无法读取附件「{filename}」：{exc.message}") from exc
    except Exception as exc:  # noqa: BLE001 - 上传阶段统一转成用户可读错误
        detail = str(exc).strip()
        reason = detail if 0 < len(detail) <= 140 else "文件内容为空、损坏或格式不受支持"
        raise BizError(400, f"无法读取附件「{filename}」：{reason}") from exc
    if not text:
        raise BizError(400, f"无法读取附件「{filename}」：未提取到文本内容")
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS] + f"\n\n（附件文本较长，以上为前 {MAX_EXTRACTED_CHARS} 字）"
    return text


async def save_upload(db: Session, user_id: str, upload: UploadFile) -> ChatAttachment:
    """校验并保存单个上传文件，返回待发送附件记录。"""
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
    try:
        path.write_bytes(content)
        extracted_text = _extract_file_text(path, filename, mime) if kind == "file" else None
        row = ChatAttachment(
            id=attachment_id,
            user_id=user_id,
            filename=filename,
            mime_type=mime,
            kind=kind,
            size=len(content),
            storage_path=storage_path,
            extracted_text=extracted_text,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row
    except BizError:
        db.rollback()
        path.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        path.unlink(missing_ok=True)
        raise BizError(500, f"附件保存失败：{filename}") from exc


def purge_stale_pending(db: Session, user_id: str) -> None:
    """清理当前用户超过 24 小时仍未发送的附件，避免孤儿文件长期占用磁盘。"""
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
    paths = [row.storage_path for row in rows]
    for row in rows:
        db.delete(row)
    db.commit()
    for storage_path in paths:
        try:
            _safe_path(storage_path).unlink(missing_ok=True)
        except BizError:
            pass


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
            db.add(ChatAttachment(
                id=new_id(),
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
            ))


def serialize(row: ChatAttachment) -> dict[str, Any]:
    """转换为公开附件元数据，不暴露存储路径和提取正文。"""
    return {
        "id": row.id,
        "filename": row.filename,
        "mime_type": row.mime_type,
        "size": row.size,
        "kind": row.kind,
        "text_ready": bool(row.extracted_text),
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


def _image_note(row: ChatAttachment, *, vision_capable: bool, current: bool) -> str:
    """生成图片附件在模型文本上下文中的说明。"""
    if not current:
        return "（历史图片附件）"
    if vision_capable:
        return "（图片内容随本条消息的视觉输入提供）"
    return "（当前模型不支持直接查看图片，请明确告知用户无法读取图片内容，不要猜测图片内容）"


def attachment_text(
    rows: list[ChatAttachment], *, vision_capable: bool = False, current: bool = True
) -> str:
    """把附件元数据/文本拼成模型上下文片段，总文本量封顶避免挤爆上下文。"""
    if not rows:
        return ""
    blocks: list[str] = []
    remaining = MAX_CONTEXT_CHARS
    for index, row in enumerate(rows, start=1):
        if row.kind == "image":
            blocks.append(f"[附件 {index}] 图片：{row.filename}{_image_note(row, vision_capable=vision_capable, current=current)}")
            continue
        text = (row.extracted_text or "").strip()
        if not text:
            blocks.append(f"[附件 {index}] 文件：{row.filename}（未能提取到可读文本）")
            continue
        suffix = ""
        if len(text) > remaining:
            text = text[:max(0, remaining)] + "\n…（附件总文本过长，其余内容已省略）"
            suffix = ""
        remaining = max(0, remaining - len(text))
        blocks.append(f"[附件 {index}] 文件：{row.filename}\n{text}{suffix}")
    return "\n\n".join(blocks)


def compose_user_text(
    content: str, rows: list[ChatAttachment] | None, *, vision_capable: bool = False
) -> str:
    """本轮用户消息的文本形式：原问题 + 附件说明/提取正文。"""
    base = (content or "").strip()
    extra = attachment_text(rows or [], vision_capable=vision_capable, current=True)
    if not extra:
        return base
    prefix = base if base else "用户未输入文字，仅上传了附件。"
    return f"{prefix}\n\n【用户上传的附件】\n{extra}"


def compose_user_content(
    content: str, rows: list[ChatAttachment] | None, *, vision_capable: bool = False
) -> str | list[dict[str, Any]]:
    """构造上游 user content：文本模型收到字符串；视觉模型额外附带图片 base64 数据。"""
    rows = rows or []
    text = compose_user_text(content, rows, vision_capable=vision_capable)
    images = [row for row in rows if row.kind == "image"] if vision_capable else []
    if not images:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for row in images:
        try:
            raw = _safe_path(row.storage_path).read_bytes()
        except (OSError, BizError):
            continue
        encoded = base64.b64encode(raw).decode("ascii")
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:{row.mime_type};base64,{encoded}"},
        })
    return parts


def history_text(content: str, rows: list[ChatAttachment] | None) -> str:
    """历史消息进入模型上下文时追加其附件正文/说明（不重复发送图片二进制）。"""
    extra = attachment_text(rows or [], vision_capable=False, current=False)
    if not extra:
        return content
    return f"{content}\n\n【用户此前上传的附件】\n{extra}"


def delete_pending(db: Session, user_id: str, attachment_id: str) -> None:
    """删除尚未发送的待发送附件；已随消息发送的附件不能从这里删除。"""
    row = db.get(ChatAttachment, attachment_id)
    if row is None or row.user_id != user_id:
        raise BizError(404, "附件不存在")
    if row.message_id is not None:
        raise BizError(400, "附件已随消息发送，不能单独删除")
    storage_path = row.storage_path
    db.delete(row)
    db.commit()
    try:
        _safe_path(storage_path).unlink(missing_ok=True)
    except BizError:
        pass


def delete_conversation_attachments(db: Session, conversation_id: str) -> None:
    """删除会话内全部附件记录，并在没有其他消息引用时清理磁盘文件。"""
    rows = db.execute(
        select(ChatAttachment).where(ChatAttachment.conversation_id == conversation_id)
    ).scalars().all()
    if not rows:
        return
    paths = {row.storage_path for row in rows}
    db.query(ChatAttachment).filter_by(conversation_id=conversation_id).delete(
        synchronize_session=False
    )
    db.flush()
    for storage_path in paths:
        still_used = db.execute(
            select(ChatAttachment.id).where(ChatAttachment.storage_path == storage_path).limit(1)
        ).first()
        if still_used is None:
            try:
                _safe_path(storage_path).unlink(missing_ok=True)
            except BizError:
                pass
