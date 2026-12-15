"""通知端点：列表、单条已读与全部已读（均按当前用户隔离）。"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import Notification, User
from app.schemas.notification import NotificationOut


router = APIRouter(prefix="/notifications", tags=["notification"])


@router.get("")
def list_notifications(
    unread_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """分页列出我的通知，默认按时间倒序；同时返回未读总数。"""
    filters = [Notification.user_id == user.id]
    if unread_only:
        filters.append(Notification.read.is_(False))

    total = db.execute(
        select(func.count(Notification.id)).where(*filters)
    ).scalar_one()
    rows = db.execute(
        select(Notification)
        .where(*filters)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()
    unread = db.execute(
        select(func.count(Notification.id)).where(
            Notification.user_id == user.id, Notification.read.is_(False)
        )
    ).scalar_one()
    return ok({
        "items": [NotificationOut.model_validate(row).model_dump(mode="json") for row in rows],
        "total": int(total),
        "page": page,
        "page_size": page_size,
        "unread_count": int(unread),
    })


@router.post("/read-all")
def read_all(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """把我的全部未读通知标记为已读。"""
    updated = db.query(Notification).filter(
        Notification.user_id == user.id, Notification.read.is_(False)
    ).update({"read": True}, synchronize_session=False)
    db.commit()
    return ok({"updated": int(updated)})


@router.post("/{notification_id}/read")
def read_one(
    notification_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """标记单条通知已读；他人的通知一律 404。"""
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user.id:
        raise BizError(404, "通知不存在")
    notification.read = True
    db.commit()
    return ok(NotificationOut.model_validate(notification).model_dump(mode="json"))
