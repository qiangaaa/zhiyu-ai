"""协作好友：用户搜索、好友申请、接受/拒绝/撤回、好友列表。"""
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
    CollabFriendOut,
    CollabBlockOut,
    CollabUserBrief,
    FriendRequestCreate,
    FriendRequestDirection,
    FriendRequestOut,
)
from app.services import audit_service, auth_service

router = APIRouter(prefix="/collab", tags=["collab"])
STATUSES = {"pending", "accepted", "rejected", "cancelled"}
# 单进程兜底（SQLite/未启用行锁的方言）；PG/达梦仍以 SELECT FOR UPDATE +
# 唯一约束保证多进程安全。
RELATION_LOCK = threading.Lock()


def _user_brief(user: User) -> CollabUserBrief:
    return CollabUserBrief(
        id=user.id,
        display_name=user.display_name,
        department=user.department,
        employee_no=user.employee_no,
    )


def _request_out(db: Session, request: FriendRequest) -> dict | None:
    from_user = db.get(User, request.from_user_id)
    to_user = db.get(User, request.to_user_id)
    if from_user is None or to_user is None:
        return None
    return FriendRequestOut(
        id=request.id,
        from_user_id=request.from_user_id,
        to_user_id=request.to_user_id,
        message=request.message,
        status=request.status,
        created_at=request.created_at,
        handled_at=request.handled_at,
        from_user=_user_brief(from_user),
        to_user=_user_brief(to_user),
    ).model_dump(mode="json")


def _friend_out(db: Session, friendship: Friendship, me_id: str) -> dict | None:
    other_id = friendship.user_b_id if friendship.user_a_id == me_id else friendship.user_a_id
    other = db.get(User, other_id)
    if other is None:
        return None
    return CollabFriendOut(
        friendship_id=friendship.id,
        user=_user_brief(other),
        created_at=friendship.created_at,
    ).model_dump(mode="json")


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def _friendship(db: Session, a: str, b: str) -> Friendship | None:
    left, right = _pair(a, b)
    return db.execute(
        select(Friendship).where(Friendship.user_a_id == left, Friendship.user_b_id == right)
    ).scalar_one_or_none()


def _is_blocked(db: Session, blocker_id: str, blocked_id: str) -> bool:
    return db.execute(
        select(UserBlock.id).where(
            UserBlock.blocker_id == blocker_id, UserBlock.blocked_id == blocked_id
        )
    ).first() is not None


def _lock_users(db: Session, *user_ids: str) -> None:
    """按 id 排序锁定双方用户行，避免并发申请/接受时出现双写。"""
    ids = sorted(set(user_ids))
    if ids:
        db.execute(
            select(User.id).where(User.id.in_(ids)).order_by(User.id).with_for_update()
        ).scalars().all()


def _block_out(db: Session, block: UserBlock) -> dict | None:
    blocked = db.get(User, block.blocked_id)
    if blocked is None:
        return None
    return CollabBlockOut(
        id=block.id,
        user=_user_brief(blocked),
        created_at=block.created_at,
    ).model_dump(mode="json")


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
        .limit(20)
    ).scalars().all()
    return ok([_user_brief(row).model_dump(mode="json") for row in rows])


def _create_friend_request_locked(
    payload: FriendRequestCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if not auth_service.hit(redis, f"collab:friend_request:{user.id}", 20, 86400):
        raise BizError(429, "今日好友申请次数已达上限")
    target = db.get(User, payload.to_user_id.strip())
    if target is None or target.status != "active" or target.role == "system":
        raise BizError(404, "用户不存在或不可添加")
    if target.id == user.id:
        raise BizError(400, "不能添加自己为好友")
    _lock_users(db, user.id, target.id)
    if _friendship(db, user.id, target.id) is not None:
        raise BizError(409, "你们已经是好友")
    if _is_blocked(db, user.id, target.id):
        raise BizError(403, "你已屏蔽对方，请先解除屏蔽")
    if _is_blocked(db, target.id, user.id):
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
    out = _request_out(db, row)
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
    with RELATION_LOCK:
        return _create_friend_request_locked(payload, request, db, user, redis)


@router.get("/friend-requests")
def list_friend_requests(
    direction: FriendRequestDirection = Query(default="incoming"),
    status: str = Query(default="pending"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if status != "all" and status not in STATUSES:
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
        ).limit(100)
    ).scalars().all()
    items = [_request_out(db, row) for row in rows]
    return ok([item for item in items if item is not None])


def _get_request(db: Session, request_id: str, *, for_update: bool = False) -> FriendRequest:
    if for_update:
        row = db.execute(
            select(FriendRequest).where(FriendRequest.id == request_id).with_for_update()
        ).scalar_one_or_none()
    else:
        row = db.get(FriendRequest, request_id)
    if row is None:
        raise BizError(404, "好友申请不存在")
    return row


def _accept_friend_request_locked(
    request_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row = _get_request(db, request_id)
    if row.to_user_id != user.id:
        raise BizError(403, "只能处理发给自己的好友申请")
    _lock_users(db, row.from_user_id, row.to_user_id)
    row = _get_request(db, request_id, for_update=True)
    if row.status != "pending":
        raise BizError(409, "好友申请已处理")
    if _is_blocked(db, row.from_user_id, row.to_user_id) or _is_blocked(db, row.to_user_id, row.from_user_id):
        raise BizError(403, "当前无法添加对方为好友")
    if _friendship(db, row.from_user_id, row.to_user_id) is None:
        left, right = _pair(row.from_user_id, row.to_user_id)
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
    out = _request_out(db, row)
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
    with RELATION_LOCK:
        return _accept_friend_request_locked(request_id, request, db, user)


@router.post("/friend-requests/{request_id}/reject")
def reject_friend_request(
    request_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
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
    out = _request_out(db, row)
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
    out = _request_out(db, row)
    if out is None:
        raise BizError(404, "好友申请关联的用户不存在")
    return ok(out)


@router.get("/friends")
def list_friends(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = db.execute(
        select(Friendship).where(
            or_(Friendship.user_a_id == user.id, Friendship.user_b_id == user.id)
        ).order_by(Friendship.created_at.desc())
    ).scalars().all()
    items = [_friend_out(db, row, user.id) for row in rows]
    return ok([item for item in items if item is not None])


@router.delete("/friends/{user_id}")
def delete_friend(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    friendship = _friendship(db, user.id, user_id)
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
    rows = db.execute(
        select(UserBlock).where(UserBlock.blocker_id == user.id).order_by(UserBlock.created_at.desc())
    ).scalars().all()
    items = [_block_out(db, row) for row in rows]
    return ok([item for item in items if item is not None])


@router.post("/blocks")
def block_user(
    payload: BlockCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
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
    return ok(_block_out(db, existing))


@router.delete("/blocks/{user_id}")
def unblock_user(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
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
