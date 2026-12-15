"""认证端点：注册、登录、刷新、登出与找回密码。"""
from fastapi import APIRouter, Depends, Request, Response
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.cache import get_redis
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.core.security import hash_password, verify_security_answer
from app.models import User
from app.schemas.auth import ConfirmResetRequest, ForgotPasswordRequest, LoginRequest, ResetPasswordRequest
from app.schemas.user import RegisterRequest, SettingsOut, UserOut
from app.services import audit_service, auth_service, runtime_settings
from app.services.user_service import get_or_create_settings, register_user


router = APIRouter(prefix="/auth", tags=["auth"])


def validate_origin(request: Request) -> None:
    """校验请求来源，阻止跨站请求伪造。"""
    origin = request.headers.get("origin")
    if not settings.is_allowed_origin(origin):
        raise BizError(403, "请求来源不在允许列表中")


def set_refresh_cookie(response: Response, raw: str, ttl: int) -> None:
    """写入 HttpOnly 刷新令牌 Cookie。"""
    response.set_cookie(
        key=settings.cookie_name,
        value=raw,
        max_age=ttl,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path=settings.cookie_path,
    )


def auth_payload(db: Session, user: User) -> dict:
    """构造登录成功响应数据。"""
    access_token, expires_in = auth_service.access_token_for(user)
    user_settings = get_or_create_settings(db, user.id)
    return {
        "access_token": access_token,
        "expires_in": expires_in,
        "user": UserOut.model_validate(user).model_dump(mode="json"),
        "settings": SettingsOut.model_validate(user_settings).model_dump(),
    }


@router.get("/registration-config")
def registration_config(request: Request, db: Session = Depends(get_db)):
    """公开注册配置，注册页据此决定是否显示邀请码输入框。"""
    validate_origin(request)
    cfg = runtime_settings.registration_config(db)
    return ok({
        "allow_self_registration": cfg["allow_self_registration"],
        "invite_required": cfg["require_invite"],
    })


@router.post("/security-question")
def security_question(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """找回密码第一步：按用户名取密保问题，附带 IP 限流。"""
    validate_origin(request)
    ip = client_ip(request)
    username = payload.username.strip()
    if not auth_service.hit(redis, f"auth:secq:ip:{ip}", 200, 3600):
        raise BizError(429, "操作过于频繁，请稍后再试")
    if not auth_service.hit(redis, f"auth:secq:pair:{ip}:{username}", 10, 3600):
        raise BizError(429, "该账号的验证请求过于频繁，请稍后再试")
    user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None or user.status != "active":
        raise BizError(404, "账号不存在或已停用")
    return ok({"question": user.security_question or ""})


@router.post("/reset-password")
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """找回密码第二步：校验密保答案并签发一次性改密令牌。"""
    validate_origin(request)
    ip = client_ip(request)
    username = payload.username.strip()
    user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None or user.status != "active":
        raise BizError(404, "账号不存在或已停用")
    auth_service.check_reset_allowed(redis, ip, username)
    if not user.security_answer_hash or not verify_security_answer(payload.security_answer, user.security_answer_hash):
        auth_service.record_reset_failure(redis, ip, username)
    redis.delete(f"auth:resetfail:{ip}:{username}")
    return ok({"reset_token": auth_service.issue_reset_token(redis, user.id)})


@router.post("/confirm-reset")
def confirm_reset(
    payload: ConfirmResetRequest,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """找回密码第三步：消费令牌、设置新密码并补审计。"""
    validate_origin(request)
    user_id = auth_service.consume_reset_token(redis, payload.reset_token)
    user = db.get(User, user_id)
    if user is None:
        raise BizError(404, "账号不存在")
    user.password_hash = hash_password(payload.new_password)
    user.token_version += 1
    auth_service.revoke_user_refresh_tokens(redis, user.id)
    # C4：记录自助改密审计（此前缺失）。
    audit_service.record(
        db, actor=user, action="auth.self_reset_password", target_type="user",
        target_id=user.id, ip=client_ip(request),
    )
    db.commit()
    return ok(None, "密码已重置，请重新登录")


@router.post("/register")
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """自助注册：邀请码消费、建号与审计在同一事务内完成。"""
    validate_origin(request)
    cfg = runtime_settings.registration_config(db)
    if not cfg["allow_self_registration"]:
        raise BizError(403, "本系统已关闭自助注册，请联系管理员开通账号")

    ip = client_ip(request)
    auth_service.allow_register(
        redis, ip, settings.register_limit_per_ip_hour, settings.register_limit_global_hour
    )

    # 邀请码消费与建号在同一事务：若建号失败
    # （用户名重复），已消费的邀请码也会回滚。
    invite_used = False
    if cfg["require_invite"]:
        code = (payload.invite_code or "").strip()
        if not code:
            raise BizError(403, "请填写邀请码")
        if settings.registration_invite_code and code == settings.registration_invite_code:
            invite_used = True  # .env 主码：应急通道，不计次数
        else:
            runtime_settings.consume_invite(db, code)
            invite_used = True

    try:
        user = register_user(db, payload)  # 只 flush，由调用方统一提交
        audit_service.record(
            db, actor=user, action="auth.register", target_type="user", target_id=user.id,
            detail={"invite_used": invite_used}, ip=ip,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return ok({"username": user.username}, "注册成功，请登录")


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """本地账号登录并签发访问与刷新令牌。"""
    validate_origin(request)
    ip = client_ip(request)
    username = payload.username.strip()
    auth_service.check_login_allowed(redis, ip, username)
    user = auth_service.authenticate(db, username, payload.password)
    if user is None:
        auth_service.record_login_failure(redis, ip, username)
    auth_service.clear_login_failures(redis, ip, username)
    refresh_token, ttl = auth_service.issue_refresh_token(redis, user.id, payload.remember_me)
    set_refresh_cookie(response, refresh_token, ttl)
    return ok(auth_payload(db, user))


@router.post("/refresh")
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """轮换刷新令牌并续签访问令牌。"""
    validate_origin(request)
    user_id, raw, ttl = auth_service.rotate_refresh_token(
        redis, request.cookies.get(settings.cookie_name)
    )
    user = db.get(User, user_id)
    if user is None or user.status != "active":
        auth_service.revoke_refresh_token(redis, raw)
        raise BizError(401, "账号不存在或已停用")
    set_refresh_cookie(response, raw, ttl)
    return ok(auth_payload(db, user))


@router.post("/logout")
def logout(request: Request, response: Response, redis: Redis = Depends(get_redis)):
    """登出并吊销当前刷新令牌。"""
    validate_origin(request)
    auth_service.revoke_refresh_token(redis, request.cookies.get(settings.cookie_name))
    response.delete_cookie(settings.cookie_name, path=settings.cookie_path)
    return ok(None, "已退出登录")


@router.get("/me")
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回当前用户及其偏好设置。"""
    user_settings = get_or_create_settings(db, user.id)
    return ok({
        "user": UserOut.model_validate(user).model_dump(mode="json"),
        "settings": SettingsOut.model_validate(user_settings).model_dump(),
    })
