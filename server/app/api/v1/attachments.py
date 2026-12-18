"""对话附件上传、删除与受保护内容下载端点。"""
from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import ChatAttachment, User
from app.services import attachment_service

router = APIRouter(prefix="/attachments", tags=["chat-attachments"])


@router.post("")
async def upload_attachment(
    file: UploadFile = File(...),
    db=Depends(get_db),
    user: User = Depends(get_current_user),
):
    """上传单个对话附件（文件或图片），返回待发送附件元数据；需要登录。"""
    attachment_service.purge_stale_pending(db, user.id)
    row = await attachment_service.save_upload(db, user.id, file)
    return ok(attachment_service.serialize(row))


@router.delete("/{attachment_id}")
def delete_attachment(
    attachment_id: str,
    db=Depends(get_db),
    user: User = Depends(get_current_user),
):
    """删除尚未发送的附件；已随消息发送的附件不能单独删除。"""
    attachment_service.delete_pending(db, user.id, attachment_id)
    return ok(None)


@router.get("/{attachment_id}/content")
def download_attachment(
    attachment_id: str,
    db=Depends(get_db),
    user: User = Depends(get_current_user),
):
    """按登录用户归属返回附件二进制；图片预览和文件下载都走这个受保护接口。"""
    row = db.get(ChatAttachment, attachment_id)
    if row is None or row.user_id != user.id:
        raise BizError(404, "附件不存在")
    path = attachment_service.resolve_storage_path(row.storage_path)
    if not path.is_file():
        raise BizError(404, "附件文件不存在")
    return FileResponse(
        path,
        media_type=row.mime_type or "application/octet-stream",
        filename=row.filename,
    )


@router.get("/{attachment_id}/outline")
def attachment_outline(
    attachment_id: str,
    db=Depends(get_db),
    user: User = Depends(get_current_user),
):
    """返回文档附件的章节目录、页码分组与片段预览，供阅读范围 UI 使用。"""
    row = db.get(ChatAttachment, attachment_id)
    if row is None or row.user_id != user.id:
        raise BizError(404, "附件不存在")
    return ok(attachment_service.outline(db, row))
