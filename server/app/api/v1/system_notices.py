"""系统公告端点：用户读取已发布公告，管理员维护与发布。"""
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_admin, get_current_user
from app.core.request_ip import client_ip
from app.core.responses import BizError, ok
from app.models import SystemNotice, User
from app.schemas.system_notice import (
    SystemNoticeCreate,
    SystemNoticeOut,
    SystemNoticePatch,
)
from app.services import audit_service

router = APIRouter(prefix="/system-notices", tags=["notice"])
admin_router = APIRouter(prefix="/admin/system-notices", tags=["admin-notice"])


def _out(notice: SystemNotice) -> dict:
    return SystemNoticeOut.model_validate(notice).model_dump(mode="json")


def _summary(payload_summary: str, content: str) -> str:
    return (payload_summary or "").strip() or content.strip()[:160]


def _validate_text(title: str, content: str) -> None:
    if not title.strip():
        raise BizError(400, "公告标题不能为空")
    if not content.strip():
        raise BizError(400, "公告内容不能为空")


@router.get("")
def list_published_notices(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """普通用户/管理员读取已发布公告；草稿不返回。"""
    rows = db.execute(
        select(SystemNotice)
        .where(SystemNotice.published.is_(True))
        .order_by(
            SystemNotice.pinned.desc(),
            SystemNotice.published_at.desc(),
            SystemNotice.created_at.desc(),
        )
    ).scalars().all()
    return ok([_out(row) for row in rows])


@admin_router.get("")
def list_all_notices(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """管理员查看全部公告（含草稿）。"""
    rows = db.execute(
        select(SystemNotice).order_by(
            SystemNotice.pinned.desc(),
            SystemNotice.updated_at.desc(),
            SystemNotice.created_at.desc(),
        )
    ).scalars().all()
    return ok([_out(row) for row in rows])


@admin_router.post("")
def create_notice(
    payload: SystemNoticeCreate,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    _validate_text(payload.title, payload.content)
    now = datetime.now(UTC).replace(tzinfo=None)
    notice = SystemNotice(
        title=payload.title.strip(),
        category=payload.category,
        summary=_summary(payload.summary, payload.content),
        content=payload.content.strip(),
        pinned=payload.pinned,
        published=payload.published,
        published_at=now if payload.published else None,
        created_by=admin.id,
    )
    db.add(notice)
    audit_service.record(
        db, actor=admin, action="system_notice.create", target_type="system_notice",
        target_id=notice.id, detail={"title": notice.title, "published": notice.published},
        ip=client_ip(request),
    )
    db.commit()
    db.refresh(notice)
    return ok(_out(notice))


@admin_router.patch("/{notice_id}")
def update_notice(
    notice_id: str,
    payload: SystemNoticePatch,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    notice = db.get(SystemNotice, notice_id)
    if notice is None:
        raise BizError(404, "公告不存在")
    data = {key: value for key, value in payload.model_dump(exclude_unset=True).items() if value is not None}
    if "title" in data:
        _validate_text(data["title"], data.get("content", notice.content))
    if "content" in data:
        _validate_text(data.get("title", notice.title), data["content"])
    if "title" in data:
        data["title"] = data["title"].strip()
    if "content" in data:
        data["content"] = data["content"].strip()
    if "summary" in data:
        content = data.get("content", notice.content)
        data["summary"] = _summary(data["summary"], content)
    elif "content" in data:
        data["summary"] = _summary(notice.summary, data["content"])

    published_before = notice.published
    for field, value in data.items():
        setattr(notice, field, value)
    if data.get("published") is True and not published_before:
        notice.published_at = datetime.now(UTC).replace(tzinfo=None)
    action = "system_notice.update"
    if "published" in data and data["published"] != published_before:
        action = "system_notice.publish" if data["published"] else "system_notice.unpublish"
    audit_service.record(
        db, actor=admin, action=action, target_type="system_notice", target_id=notice.id,
        detail={"title": notice.title, "published": notice.published},
        ip=client_ip(request),
    )
    db.commit()
    db.refresh(notice)
    return ok(_out(notice))


@admin_router.delete("/{notice_id}")
def delete_notice(
    notice_id: str,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    notice = db.get(SystemNotice, notice_id)
    if notice is None:
        raise BizError(404, "公告不存在")
    audit_service.record(
        db, actor=admin, action="system_notice.delete", target_type="system_notice",
        target_id=notice.id, detail={"title": notice.title}, ip=client_ip(request),
    )
    db.delete(notice)
    db.commit()
    return ok(None, "公告已删除")
