"""用户中心端点：资料、偏好设置与自助改密。"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.cache import get_redis
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import User
from app.schemas.user import (
    ChangePasswordRequest,
    ProfilePatch,
    SettingsOut,
    SettingsPatch,
    UserOut,
)
from app.services import auth_service, notification_service, user_service
from app.services.user_service import get_or_create_settings, get_workspace_name


router = APIRouter(prefix="/user", tags=["user"])

# 自助改密的尝试频率上限：5 分钟内最多 10 次，约束 Argon2 算力消耗。
PASSWORD_CHANGE_LIMIT = 10
PASSWORD_CHANGE_TTL = 300


def _client_ip(request: Request) -> str:
    """提取客户端 IP，用于审计记录。"""
    return client_ip(request)


@router.get("/profile")
def profile(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok({
        "user": UserOut.model_validate(user).model_dump(mode="json"),
        "workspace_name": get_workspace_name(db, user),
    })


@router.patch("/profile")
def patch_profile(
    payload: ProfilePatch,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """用户自助修改本人资料（不含角色与状态）。"""
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise BizError(400, "没有需要修改的资料")
    updated = user_service.update_profile(db, user, data, ip=_client_ip(request))
    return ok({
        "user": UserOut.model_validate(updated).model_dump(mode="json"),
        "workspace_name": get_workspace_name(db, updated),
    })


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    redis=Depends(get_redis),
):
    """校验原密码后改密；成功后旧 access/refresh 令牌全部失效，需重新登录。"""
    if not auth_service.hit(
        redis, f"auth:pwdchange:{user.id}", PASSWORD_CHANGE_LIMIT, PASSWORD_CHANGE_TTL
    ):
        raise BizError(429, "改密过于频繁，请 5 分钟后再试")
    user_service.change_password(
        db,
        user=user,
        old_password=payload.old_password,
        new_password=payload.new_password,
        redis=redis,
        ip=_client_ip(request),
    )
    return ok(None, "密码已修改，请重新登录")


@router.get("/settings")
def get_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回当前用户偏好设置。"""
    current = get_or_create_settings(db, user.id)
    return ok(SettingsOut.model_validate(current).model_dump())


@router.patch("/settings")
def patch_settings(
    payload: SettingsPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """更新当前用户偏好设置；通知配置按类型白名单过滤。"""
    current = get_or_create_settings(db, user.id)
    data = payload.model_dump(exclude_unset=True)
    if "notification_config" in data:
        data["notification_config"] = notification_service.sanitize_config(
            data["notification_config"]
        )
    for field, value in data.items():
        setattr(current, field, value)
    db.commit()
    db.refresh(current)
    return ok(SettingsOut.model_validate(current).model_dump())
