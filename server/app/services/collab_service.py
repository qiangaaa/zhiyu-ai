"""协作好友关系服务：关系判断、锁定与输出序列化。"""
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import FriendRequest, Friendship, User, UserBlock
from app.schemas.collab import (
    CollabBlockOut,
    CollabFriendOut,
    CollabUserBrief,
    FriendRequestOut,
)

# 关系链接口的统一上限与限流参数，避免散落在各个端点中。
SEARCH_LIMIT = 20
FRIEND_REQUEST_LIST_LIMIT = 100
FRIEND_REQUEST_DAILY_LIMIT = 20
VALID_REQUEST_STATUSES = frozenset({"pending", "accepted", "rejected", "cancelled"})


def user_brief(user: User) -> CollabUserBrief:
    """把用户转成好友接口对外的最小信息。"""
    return CollabUserBrief(
        id=user.id,
        display_name=user.display_name,
        department=user.department,
        employee_no=user.employee_no,
    )


def pair(a: str, b: str) -> tuple[str, str]:
    """好友关系使用排序后的双方 ID，保证 (a,b) 和 (b,a) 只存一行。"""
    return (a, b) if a < b else (b, a)


def get_friendship(db: Session, a: str, b: str) -> Friendship | None:
    """查询两个用户之间的好友关系。"""
    left, right = pair(a, b)
    return db.execute(
        select(Friendship).where(Friendship.user_a_id == left, Friendship.user_b_id == right)
    ).scalar_one_or_none()


def are_friends(db: Session, a: str, b: str) -> bool:
    """判断两个用户是否已经是好友。"""
    return get_friendship(db, a, b) is not None


def is_blocked(db: Session, blocker_id: str, blocked_id: str) -> bool:
    """判断 blocker 是否屏蔽了 blocked。"""
    return db.execute(
        select(UserBlock.id).where(
            UserBlock.blocker_id == blocker_id, UserBlock.blocked_id == blocked_id
        )
    ).first() is not None


def blocked_between(db: Session, a: str, b: str) -> bool:
    """任意方向存在屏蔽即返回 True，供好友申请接受等共享校验使用。"""
    return db.execute(
        select(UserBlock.id).where(
            or_(
                (UserBlock.blocker_id == a) & (UserBlock.blocked_id == b),
                (UserBlock.blocker_id == b) & (UserBlock.blocked_id == a),
            )
        )
    ).first() is not None


def lock_users(db: Session, *user_ids: str) -> None:
    """按 ID 排序锁定用户行；SQLite 不执行 FOR UPDATE，由 API 层进程锁兜底。"""
    ids = sorted(set(user_ids))
    if ids:
        db.execute(
            select(User.id).where(User.id.in_(ids)).order_by(User.id).with_for_update()
        ).scalars().all()


def _users_by_ids(db: Session, user_ids: set[str]) -> dict[str, User]:
    """按用户 ID 批量加载用户，供序列化复用。"""
    if not user_ids:
        return {}
    rows = db.execute(select(User).where(User.id.in_(sorted(user_ids)))).scalars().all()
    return {row.id: row for row in rows}


def serialize_friend_request(
    db: Session,
    request: FriendRequest,
    users: dict[str, User] | None = None,
) -> dict | None:
    """序列化好友申请；关联用户缺失时返回 None，由列表接口过滤，避免整页 404。"""
    if users is None:
        users = _users_by_ids(db, {request.from_user_id, request.to_user_id})
    from_user = users.get(request.from_user_id)
    to_user = users.get(request.to_user_id)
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
        from_user=user_brief(from_user),
        to_user=user_brief(to_user),
    ).model_dump(mode="json")


def serialize_friend_requests(db: Session, requests: list[FriendRequest]) -> list[dict]:
    """批量序列化好友申请，预先加载用户，避免列表 N+1 查询。"""
    user_ids: set[str] = set()
    for row in requests:
        user_ids.update((row.from_user_id, row.to_user_id))
    users = _users_by_ids(db, user_ids)
    items = [serialize_friend_request(db, row, users) for row in requests]
    return [item for item in items if item is not None]


def serialize_friend(
    db: Session,
    friendship: Friendship,
    me_id: str,
    users: dict[str, User] | None = None,
) -> dict | None:
    """序列化一条好友关系，关联用户缺失时返回 None。"""
    other_id = friendship.user_b_id if friendship.user_a_id == me_id else friendship.user_a_id
    if users is None:
        users = _users_by_ids(db, {other_id})
    other = users.get(other_id)
    if other is None:
        return None
    return CollabFriendOut(
        friendship_id=friendship.id,
        user=user_brief(other),
        created_at=friendship.created_at,
    ).model_dump(mode="json")


def serialize_friends(db: Session, friendships: list[Friendship], me_id: str) -> list[dict]:
    """批量序列化好友列表，避免逐行查用户。"""
    other_ids = {
        row.user_b_id if row.user_a_id == me_id else row.user_a_id for row in friendships
    }
    users = _users_by_ids(db, other_ids)
    items = [serialize_friend(db, row, me_id, users) for row in friendships]
    return [item for item in items if item is not None]


def serialize_block(
    db: Session,
    block: UserBlock,
    users: dict[str, User] | None = None,
) -> dict | None:
    """序列化一条屏蔽关系，关联用户缺失时返回 None。"""
    if users is None:
        users = _users_by_ids(db, {block.blocked_id})
    blocked = users.get(block.blocked_id)
    if blocked is None:
        return None
    return CollabBlockOut(
        id=block.id,
        user=user_brief(blocked),
        created_at=block.created_at,
    ).model_dump(mode="json")


def serialize_blocks(db: Session, blocks: list[UserBlock]) -> list[dict]:
    """批量序列化屏蔽列表。"""
    users = _users_by_ids(db, {row.blocked_id for row in blocks})
    items = [serialize_block(db, row, users) for row in blocks]
    return [item for item in items if item is not None]
