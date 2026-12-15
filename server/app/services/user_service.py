"""用户服务：注册建号与默认设置、工作区创建、资料与改密。"""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.responses import BizError
from app.core.security import hash_password, hash_security_answer, verify_password
from app.models import User, UserSettings, Workspace
from app.schemas.user import RegisterRequest
from app.services import audit_service, auth_service


def get_or_create_settings(db: Session, user_id: str) -> UserSettings:
    """获取或创建用户偏好设置。"""
    settings = db.get(UserSettings, user_id)
    if settings is None:
        settings = UserSettings(user_id=user_id)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


def get_workspace_name(db: Session, user: User) -> str:
    """返回用户的工作区名称。"""
    result = db.execute(select(Workspace.name).where(Workspace.owner_id == user.id).limit(1))
    return result.scalar_one_or_none() or "本地工作区"


def _integrity_message(exc: IntegrityError) -> str:
    """根据违反的唯一约束返回对应的中文提示。"""
    text = str(getattr(exc, "orig", exc)).lower()
    if "employee_no" in text:
        return "工号已存在，请换一个"
    if "username" in text:
        return "用户名已存在，请换一个"
    return "数据冲突，请检查后重试"


def register_user(db: Session, payload: RegisterRequest) -> User:
    """创建本地账号及默认设置与工作区，只 flush 不提交，由调用方统一事务。"""
    username = payload.username.strip()
    exists = db.execute(select(User.id).where(User.username == username)).scalar_one_or_none()
    if exists is not None:
        raise BizError(409, "用户名已存在，请换一个")
    if payload.employee_no:
        duplicate = db.execute(
            select(User.id).where(User.employee_no == payload.employee_no)
        ).scalar_one_or_none()
        if duplicate is not None:
            raise BizError(409, "工号已存在，请换一个")

    user = User(
        username=username,
        display_name=payload.display_name.strip(),
        employee_no=payload.employee_no,
        password_hash=hash_password(payload.password),
        security_question=payload.security_question.strip(),
        security_answer_hash=hash_security_answer(payload.security_answer),
        role="member",
        status="active",
    )
    try:
        db.add(user)
        db.flush()  # 先 flush 生成 user.id 再让从属记录引用
        db.add(UserSettings(user_id=user.id))
        db.add(Workspace(owner_id=user.id, name="本地工作区"))
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise BizError(409, _integrity_message(exc)) from exc
    return user


def update_profile(db: Session, user: User, data: dict, ip: str | None = None) -> User:
    """用户自助更新本人资料；工号重复返回 409，全程写审计。"""
    if data.get("employee_no"):
        duplicate = db.execute(
            select(User.id).where(
                User.employee_no == data["employee_no"], User.id != user.id
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise BizError(409, "工号已被其他账号使用")

    changes: dict = {}
    for field, value in data.items():
        if getattr(user, field) != value:
            changes[field] = {"from": getattr(user, field), "to": value}
        setattr(user, field, value)

    if changes:
        audit_service.record(
            db, actor=user, action="user.profile_change", target_type="user",
            target_id=user.id, detail=changes, ip=ip,
        )
    try:
        db.commit()
    except IntegrityError as exc:  # 兜底：并发下的工号重复
        db.rollback()
        raise BizError(409, "工号已被其他账号使用") from exc
    db.refresh(user)
    return user


def change_password(
    db: Session,
    *,
    user: User,
    old_password: str,
    new_password: str,
    redis,
    ip: str | None = None,
) -> None:
    """校验原密码后改密，并吊销该用户全部令牌（与管理员重置同口径）。"""
    if not verify_password(old_password, user.password_hash):
        raise BizError(401, "原密码不正确")
    if verify_password(new_password, user.password_hash):
        raise BizError(400, "新密码不能与原密码相同")

    user.password_hash = hash_password(new_password)
    user.token_version += 1  # 立即吊销全部现存访问令牌
    auth_service.revoke_user_refresh_tokens(redis, user.id)
    audit_service.record(
        db, actor=user, action="user.change_password", target_type="user",
        target_id=user.id, detail={"token_version": user.token_version}, ip=ip,
    )
    db.commit()
