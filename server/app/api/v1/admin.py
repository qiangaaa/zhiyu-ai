"""管理端点：用户、邀请码与注册开关。"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.cache import get_redis
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_admin
from app.core.responses import BizError, ok
from app.core.security import generate_password, hash_password
from app.models import (
    AuditLog,
    ConversationGroup,
    FriendRequest,
    Friendship,
    Notification,
    RegistrationInvite,
    User,
    UserBlock,
    UserSettings,
    Workspace,
)
from app.schemas.invite import (
    InviteCreate,
    InviteOut,
    InvitePatch,
    RegistrationSettingsPatch,
)
from app.schemas.user import AdminPasswordReset, AdminUserCreate, AdminUserOut, AdminUserPatch
from app.services import attachment_service, audit_service, auth_service, runtime_settings
from app.services.user_service import get_workspace_name

router = APIRouter(prefix="/admin", tags=["admin"])


def _client_ip(request: Request) -> str:
    """提取客户端 IP，用于审计记录。"""
    return client_ip(request)


def _user_out(db: Session, user: User) -> dict:
    """构造带工作区名称的管理端用户视图。"""
    data = AdminUserOut.model_validate(user).model_dump(mode="json")
    data["workspace_name"] = get_workspace_name(db, user)
    return data


def _manageable_user(db: Session, user_id: str) -> User:
    """取可管理的用户；系统账号对管理端完全不可见（防止级联删掉内部知识库）。"""
    user = db.get(User, user_id)
    if user is None or user.role == "system":
        raise BizError(404, "用户不存在")
    return user


@router.get("/users")
def list_users(db: Session = Depends(get_db), _admin: User = Depends(get_current_admin)):
    """列出全部用户（不含内部系统账号）。"""
    users = db.execute(
        select(User).where(User.role != "system").order_by(User.created_at.desc())
    ).scalars().all()
    return ok([_user_out(db, user) for user in users])


@router.get("/invites")
def list_invites(db: Session = Depends(get_db), _admin: User = Depends(get_current_admin)):
    """列出邀请码（仅前缀，不返回明文）。"""
    rows = db.execute(
        select(RegistrationInvite).order_by(RegistrationInvite.created_at.desc())
    ).scalars().all()
    return ok([InviteOut.model_validate(r).model_dump(mode="json") for r in rows])


@router.post("/invites")
def create_invite(
    payload: InviteCreate,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """生成邀请码，明文仅返回一次并记录审计。"""
    invite, code = runtime_settings.create_invite(
        db, created_by=admin.id, note=payload.note,
        max_uses=payload.max_uses, expires_in_days=payload.expires_in_days,
    )
    audit_service.record(
        db, actor=admin, action="invite.create", target_type="invite", target_id=invite.id,
        detail={"max_uses": payload.max_uses, "expires_in_days": payload.expires_in_days},
        ip=_client_ip(request),
    )
    db.commit()
    db.refresh(invite)
    # 明文邀请码仅返回一次，落库的只有哈希。
    return ok({"id": invite.id, "code": code, "hint": invite.code_hint, "invite": InviteOut.model_validate(invite).model_dump(mode="json")})


@router.patch("/invites/{invite_id}")
def patch_invite(
    invite_id: str,
    payload: InvitePatch,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """停用或启用邀请码。"""
    invite = db.get(RegistrationInvite, invite_id)
    if invite is None:
        raise BizError(404, "邀请码不存在")
    invite.disabled = payload.disabled
    audit_service.record(
        db, actor=admin, action="invite.disable" if payload.disabled else "invite.enable",
        target_type="invite", target_id=invite.id, ip=_client_ip(request),
    )
    db.commit()
    db.refresh(invite)
    return ok(InviteOut.model_validate(invite).model_dump(mode="json"))


@router.get("/registration-settings")
def get_registration_settings(db: Session = Depends(get_db), _admin: User = Depends(get_current_admin)):
    """返回注册策略及可用邀请码数量。"""
    cfg = runtime_settings.registration_config(db)
    return ok({
        **cfg,
        "active_invite_count": runtime_settings.active_invite_count(db),
        "master_code_configured": bool(settings.registration_invite_code),
    })


@router.patch("/registration-settings")
def patch_registration_settings(
    payload: RegistrationSettingsPatch,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """切换自助注册与邀请码要求。"""
    data = payload.model_dump(exclude_unset=True)
    if "allow_self_registration" in data:
        runtime_settings.set_setting(db, runtime_settings.KEY_ALLOW, str(data["allow_self_registration"]).lower())
    if "require_invite" in data:
        runtime_settings.set_setting(db, runtime_settings.KEY_REQUIRE_INVITE, str(data["require_invite"]).lower())
    if data:
        audit_service.record(
            db, actor=admin, action="registration.settings_change", target_type="settings",
            detail=data, ip=_client_ip(request),
        )
    db.commit()
    cfg = runtime_settings.registration_config(db)
    return ok({
        **cfg,
        "active_invite_count": runtime_settings.active_invite_count(db),
        "master_code_configured": bool(settings.registration_invite_code),
    })


@router.post("/users")
def create_user(
    payload: AdminUserCreate,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """管理员直接建号，可自动生成初始密码并记录审计。"""
    username = payload.username.strip()
    if db.execute(select(User.id).where(User.username == username)).scalar_one_or_none():
        raise BizError(409, "用户名已存在")
    if payload.employee_no and db.execute(
        select(User.id).where(User.employee_no == payload.employee_no)
    ).scalar_one_or_none():
        raise BizError(409, "工号已被其他账号使用")

    generated = payload.password is None
    plaintext = generate_password() if generated else payload.password

    user = User(
        username=username,
        display_name=payload.display_name.strip(),
        department=payload.department,
        employee_no=payload.employee_no,
        phone_ext=payload.phone_ext,
        password_hash=hash_password(plaintext),
        role=payload.role,
        status=payload.status,
    )
    try:
        db.add(user)
        db.flush()
        db.add(UserSettings(user_id=user.id))
        db.add(Workspace(owner_id=user.id, name="本地工作区"))
        audit_service.record(
            db, actor=admin, action="user.create", target_type="user", target_id=user.id,
            detail={
                "role": payload.role,
                "employee_no": payload.employee_no,
                "password_generated": generated,
            },
            ip=_client_ip(request),
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BizError(409, "用户名或工号已被占用") from exc

    db.refresh(user)
    data = {"user": _user_out(db, user)}
    if generated:
        data["initial_password"] = plaintext  # 仅展示一次，不落库
    return ok(data)


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    payload: AdminUserPatch,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """修改用户资料、角色或状态，并校验唯一约束。"""
    user = _manageable_user(db, user_id)
    data = payload.model_dump(exclude_unset=True)

    # 自操作限制：不能改当前账号的角色或状态。
    if user.id == admin.id and ("role" in data or "status" in data):
        raise BizError(400, "不能修改当前登录账号的角色或状态")

    # 禁止降级最后一个可用管理员。
    if data.get("role") == "member" and user.role == "admin":
        active_admins = db.execute(
            select(func.count(User.id)).where(User.role == "admin", User.status == "active")
        ).scalar_one()
        if active_admins <= 1:
            raise BizError(400, "不能降级最后一个管理员")
    if data.get("status") == "disabled" and user.id == admin.id:
        raise BizError(400, "不能停用当前登录账号")

    # C2：工号唯一，预检查让重复返回 409 而非 500。
    if data.get("employee_no"):
        dup = db.execute(
            select(User.id).where(User.employee_no == data["employee_no"], User.id != user.id)
        ).scalar_one_or_none()
        if dup is not None:
            raise BizError(409, "工号已被其他账号使用")

    changes: dict = {}
    for field, value in data.items():
        if getattr(user, field) != value:
            changes[field] = {"from": getattr(user, field), "to": value}
        setattr(user, field, value)

    if changes:
        action = "user.role_change" if "role" in changes else (
            "user.status_change" if "status" in changes else "user.profile_change"
        )
        audit_service.record(
            db, actor=admin, action=action, target_type="user", target_id=user.id,
            detail=changes, ip=_client_ip(request),
        )
    try:
        db.commit()
    except IntegrityError as exc:  # 兜底：并发下的工号重复
        db.rollback()
        raise BizError(409, "工号已被其他账号使用") from exc
    db.refresh(user)
    return ok(_user_out(db, user))


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: str,
    payload: AdminPasswordReset,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
    redis=Depends(get_redis),
):
    """管理员重置指定用户密码。"""
    user = _manageable_user(db, user_id)
    user.password_hash = hash_password(payload.password)
    user.token_version += 1  # 立即吊销全部现存访问令牌
    auth_service.revoke_user_refresh_tokens(redis, user.id)
    audit_service.record(
        db, actor=admin, action="user.reset_password", target_type="user",
        target_id=user.id, detail={"token_version": user.token_version}, ip=_client_ip(request),
    )
    db.commit()
    return ok(None, "密码已重置")


@router.delete("/users/{user_id}")
def delete_user(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
    redis=Depends(get_redis),
):
    """删除用户及其从属记录，禁止删除自己与最后一个管理员。"""
    if user_id == admin.id:
        raise BizError(400, "不能删除当前登录账号")
    user = _manageable_user(db, user_id)
    if user.role == "admin":
        active_admins = db.execute(
            select(func.count(User.id)).where(User.role == "admin", User.status == "active")
        ).scalar_one()
        if active_admins <= 1:
            raise BizError(400, "不能删除最后一个管理员")
    snapshot = {"username": user.username, "role": user.role, "status": user.status}
    auth_service.revoke_user_refresh_tokens(redis, user.id)
    # 显式删除从属记录（SQLite/达梦对级联删除支持不一致）。
    attachment_paths = attachment_service.delete_user_attachments(db, user_id)
    db.query(ConversationGroup).filter_by(user_id=user_id).delete(synchronize_session=False)
    db.query(UserSettings).filter_by(user_id=user_id).delete()
    db.query(Workspace).filter_by(owner_id=user_id).delete()
    db.query(Notification).filter_by(user_id=user_id).delete()
    db.query(AuditLog).filter_by(actor_id=user_id).update({AuditLog.actor_id: None})
    db.query(FriendRequest).filter(
        or_(FriendRequest.from_user_id == user_id, FriendRequest.to_user_id == user_id)
    ).delete(synchronize_session=False)
    db.query(Friendship).filter(
        or_(Friendship.user_a_id == user_id, Friendship.user_b_id == user_id)
    ).delete(synchronize_session=False)
    db.query(UserBlock).filter(
        or_(UserBlock.blocker_id == user_id, UserBlock.blocked_id == user_id)
    ).delete(synchronize_session=False)
    db.delete(user)
    audit_service.record(
        db, actor=admin, action="user.delete", target_type="user",
        target_id=user.id, detail=snapshot, ip=_client_ip(request),
    )
    db.commit()
    # 事务提交成功后再删磁盘，回滚时附件文件仍然可用。
    attachment_service.cleanup_unused_paths(db, attachment_paths)
    return ok(None, "用户已删除")
