"""协作好友：用户搜索、好友申请、接受/拒绝/撤回、好友列表与屏蔽。"""
import threading
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.cache import get_redis
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.request_ip import client_ip
from app.core.responses import BizError, ok
from app.models import FriendRequest, Friendship, User, UserBlock
from app.models.base import new_id
from app.schemas.collab import (
    BlockCreate,
    FriendRequestCreate,
    FriendRequestDirection,
)
from app.services import audit_service, auth_service, collab_service

router = APIRouter(prefix="/collab", tags=["collab"])
# 当前部署为单 API worker；该锁兜底 SQLite 等不支持 SELECT FOR UPDATE 的方言，
# PG/达梦仍以行锁和唯一约束保证多进程安全。
RELATION_LOCK = threading.Lock()


def _get_request(db: Session, request_id: str, *, for_update: bool = False) -> FriendRequest:
    """按 ID 查询好友申请；必要时对申请行加锁。"""
    if for_update:
        row = db.execute(
            select(FriendRequest).where(FriendRequest.id == request_id).with_for_update()
        ).scalar_one_or_none()
    else:
        row = db.get(FriendRequest, request_id)
    if row is None:
        raise BizError(404, "好友申请不存在")
    return row


@router.get("/users/search")
def search_users(
    q: str = Query(default="", max_length=64),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """按工号精确、用户名精确或姓名前缀搜索，最多返回 20 人。"""
    query = q.strip()
    if not query:
        return ok([])
    rows = db.execute(
        select(User)
        .where(
            User.id != user.id,
            User.status == "active",
            User.role != "system",
            or_(
                User.employee_no == query,
                User.username == query,
                User.display_name.startswith(query, autoescape=True),
            ),
        )
        .order_by(User.display_name, User.id)
        .limit(collab_service.SEARCH_LIMIT)
    ).scalars().all()
    return ok([collab_service.user_brief(row).model_dump(mode="json") for row in rows])


def _create_friend_request_locked(
    payload: FriendRequestCreate,
    request: Request,
    db: Session,
    user: User,
    redis,
):
    """在关系锁内完成好友申请的校验、创建与落库。"""
    if not auth_service.hit(
        redis, f"collab:friend_request:{user.id}",
        collab_service.FRIEND_REQUEST_DAILY_LIMIT, 86400,
    ):
        raise BizError(429, "今日好友申请次数已达上限")
    target = db.get(User, payload.to_user_id.strip())
    if target is None or target.status != "active" or target.role == "system":
        raise BizError(404, "用户不存在或不可添加")
    if target.id == user.id:
        raise BizError(400, "不能添加自己为好友")
    collab_service.lock_users(db, user.id, target.id)
    if collab_service.are_friends(db, user.id, target.id):
        raise BizError(409, "你们已经是好友")
    if collab_service.is_blocked(db, user.id, target.id):
        raise BizError(403, "你已屏蔽对方，请先解除屏蔽")
    if collab_service.is_blocked(db, target.id, user.id):
        raise BizError(403, "对方已将你屏蔽，无法发送好友申请")
    pending = db.execute(
        select(FriendRequest).where(
            FriendRequest.status == "pending",
            or_(
                and_(FriendRequest.from_user_id == user.id, FriendRequest.to_user_id == target.id),
                and_(FriendRequest.from_user_id == target.id, FriendRequest.to_user_id == user.id),
            ),
        )
    ).scalars().first()
    if pending is not None:
        if pending.from_user_id == user.id:
            raise BizError(409, "已发送过好友申请，请等待对方处理")
        raise BizError(409, "对方已向你发送好友申请，请先处理")

    row = FriendRequest(
        id=new_id(),
        from_user_id=user.id,
        to_user_id=target.id,
        message=payload.message,
        status="pending",
    )
    db.add(row)
    audit_service.record(
        db, actor=user, action="friend.request", target_type="friend_request",
        target_id=row.id, detail={"to_user_id": target.id}, ip=client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BizError(409, "已有待处理的好友申请") from exc
    db.refresh(row)
    out = collab_service.serialize_friend_request(db, row)
    if out is None:
        raise BizError(404, "好友申请关联的用户不存在")
    return ok(out)


@router.post("/friend-requests")
def create_friend_request(
    payload: FriendRequestCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    """发送好友申请；当前进程内串行，多进程依赖行锁与约束。"""
    with RELATION_LOCK:
        return _create_friend_request_locked(payload, request, db, user, redis)


@router.get("/friend-requests")
def list_friend_requests(
    direction: FriendRequestDirection = Query(default="incoming"),
    status: str = Query(default="pending"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """查询当前用户收到或发出的好友申请。"""
    if status != "all" and status not in collab_service.VALID_REQUEST_STATUSES:
        raise BizError(400, "无效的好友申请状态")
    filters = [
        FriendRequest.to_user_id == user.id if direction == "incoming"
        else FriendRequest.from_user_id == user.id
    ]
    if status != "all":
        filters.append(FriendRequest.status == status)
    rows = db.execute(
        select(FriendRequest).where(*filters).order_by(
            FriendRequest.created_at.desc(), FriendRequest.id.desc()
        ).limit(collab_service.FRIEND_REQUEST_LIST_LIMIT)
    ).scalars().all()
    return ok(collab_service.serialize_friend_requests(db, list(rows)))


def _accept_friend_request_locked(
    request_id: str,
    request: Request,
    db: Session,
    user: User,
):
    """在关系锁内接受好友申请并写入好友关系。"""
    row = _get_request(db, request_id)
    if row.to_user_id != user.id:
        raise BizError(403, "只能处理发给自己的好友申请")
    collab_service.lock_users(db, row.from_user_id, row.to_user_id)
    row = _get_request(db, request_id, for_update=True)
    if row.status != "pending":
        raise BizError(409, "好友申请已处理")
    if collab_service.blocked_between(db, row.from_user_id, row.to_user_id):
        raise BizError(403, "当前无法添加对方为好友")
    if not collab_service.are_friends(db, row.from_user_id, row.to_user_id):
        left, right = collab_service.pair(row.from_user_id, row.to_user_id)
        db.add(Friendship(user_a_id=left, user_b_id=right))
    row.status = "accepted"
    row.handled_at = datetime.now(UTC).replace(tzinfo=None)
    audit_service.record(
        db, actor=user, action="friend.accept", target_type="friend_request",
        target_id=row.id, detail={"from_user_id": row.from_user_id},
        ip=client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BizError(409, "好友申请已处理") from exc
    db.refresh(row)
    out = collab_service.serialize_friend_request(db, row)
    if out is None:
        raise BizError(404, "好友申请关联的用户不存在")
    return ok(out)


@router.post("/friend-requests/{request_id}/accept")
def accept_friend_request(
    request_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """接受发给自己的好友申请。"""
    with RELATION_LOCK:
        return _accept_friend_request_locked(request_id, request, db, user)


@router.post("/friend-requests/{request_id}/reject")
def reject_friend_request(
    request_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """拒绝发给自己的好友申请。"""
    row = _get_request(db, request_id, for_update=True)
    if row.to_user_id != user.id:
        raise BizError(403, "只能处理发给自己的好友申请")
    if row.status != "pending":
        raise BizError(409, "好友申请已处理")
    row.status = "rejected"
    row.handled_at = datetime.now(UTC).replace(tzinfo=None)
    audit_service.record(
        db, actor=user, action="friend.reject", target_type="friend_request",
        target_id=row.id, detail={"from_user_id": row.from_user_id},
        ip=client_ip(request),
    )
    db.commit()
    db.refresh(row)
    out = collab_service.serialize_friend_request(db, row)
    if out is None:
        raise BizError(404, "好友申请关联的用户不存在")
    return ok(out)


@router.post("/friend-requests/{request_id}/cancel")
def cancel_friend_request(
    request_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """撤回自己发出的好友申请。"""
    row = _get_request(db, request_id, for_update=True)
    if row.from_user_id != user.id:
        raise BizError(403, "只能撤回自己发出的好友申请")
    if row.status != "pending":
        raise BizError(409, "好友申请已处理")
    row.status = "cancelled"
    row.handled_at = datetime.now(UTC).replace(tzinfo=None)
    audit_service.record(
        db, actor=user, action="friend.cancel", target_type="friend_request",
        target_id=row.id, detail={"to_user_id": row.to_user_id},
        ip=client_ip(request),
    )
    db.commit()
    db.refresh(row)
    out = collab_service.serialize_friend_request(db, row)
    if out is None:
        raise BizError(404, "好友申请关联的用户不存在")
    return ok(out)


@router.get("/friends")
def list_friends(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """查询当前用户的好友列表。"""
    rows = db.execute(
        select(Friendship).where(
            or_(Friendship.user_a_id == user.id, Friendship.user_b_id == user.id)
        ).order_by(Friendship.created_at.desc())
    ).scalars().all()
    return ok(collab_service.serialize_friends(db, list(rows), user.id))


@router.delete("/friends/{user_id}")
def delete_friend(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """删除当前用户与指定用户的好友关系。"""
    friendship = collab_service.get_friendship(db, user.id, user_id)
    if friendship is None:
        raise BizError(404, "对方不是你的好友")
    db.delete(friendship)
    audit_service.record(
        db, actor=user, action="friend.delete", target_type="friend",
        target_id=user_id, detail={"friendship_id": friendship.id},
        ip=client_ip(request),
    )
    db.commit()
    return ok(None, "好友已删除")


@router.get("/blocks")
def list_blocks(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """查询当前用户的屏蔽列表。"""
    rows = db.execute(
        select(UserBlock).where(UserBlock.blocker_id == user.id).order_by(UserBlock.created_at.desc())
    ).scalars().all()
    return ok(collab_service.serialize_blocks(db, list(rows)))


@router.post("/blocks")
def block_user(
    payload: BlockCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """屏蔽指定用户并取消双方待处理申请。"""
    target = db.get(User, payload.user_id.strip())
    if target is None or target.status != "active" or target.role == "system":
        raise BizError(404, "用户不存在或不可屏蔽")
    if target.id == user.id:
        raise BizError(400, "不能屏蔽自己")
    existing = db.execute(
        select(UserBlock).where(
            UserBlock.blocker_id == user.id, UserBlock.blocked_id == target.id
        )
    ).scalar_one_or_none()
    if existing is None:
        block = UserBlock(blocker_id=user.id, blocked_id=target.id)
        db.add(block)
        # 屏蔽时取消双方待处理的申请，避免屏蔽后仍可接受旧申请。
        now = datetime.now(UTC).replace(tzinfo=None)
        pending = db.execute(
            select(FriendRequest).where(
                FriendRequest.status == "pending",
                or_(
                    and_(FriendRequest.from_user_id == user.id, FriendRequest.to_user_id == target.id),
                    and_(FriendRequest.from_user_id == target.id, FriendRequest.to_user_id == user.id),
                ),
            )
        ).scalars().all()
        for row in pending:
            row.status = "cancelled"
            row.handled_at = now
        audit_service.record(
            db, actor=user, action="friend.block", target_type="friend",
            target_id=target.id, ip=client_ip(request),
        )
        db.commit()
        db.refresh(block)
        existing = block
    return ok(collab_service.serialize_block(db, existing))


@router.delete("/blocks/{user_id}")
def unblock_user(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """解除对指定用户的屏蔽。"""
    block = db.execute(
        select(UserBlock).where(
            UserBlock.blocker_id == user.id, UserBlock.blocked_id == user_id
        )
    ).scalar_one_or_none()
    if block is None:
        raise BizError(404, "未屏蔽该用户")
    db.delete(block)
    audit_service.record(
        db, actor=user, action="friend.unblock", target_type="friend",
        target_id=user_id, ip=client_ip(request),
    )
    db.commit()
    return ok(None, "已解除屏蔽")
