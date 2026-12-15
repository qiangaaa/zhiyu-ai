"""运行时开关：app_settings 优先，.env 兜底并保留强制停止能力。"""
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.responses import BizError
from app.core.security import hash_invite_code
from app.models import AppSetting, RegistrationInvite

KEY_ALLOW = "registration.allow"
KEY_REQUIRE_INVITE = "registration.require_invite"


def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    """读取一个运行时设置，未配置时返回默认值。"""
    row = db.get(AppSetting, key)
    return row.value if row is not None else default


def set_setting(db: Session, key: str, value: str) -> None:
    """写入或更新一个运行时设置。"""
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() == "true"


def registration_config(db: Session) -> dict:
    """计算注册策略：.env 关闭自助注册时始终优先。"""
    allow = _as_bool(get_setting(db, KEY_ALLOW), settings.allow_self_registration)
    if not settings.allow_self_registration:
        allow = False  # .env 硬开关优先级最高
    require_invite = _as_bool(
        get_setting(db, KEY_REQUIRE_INVITE), bool(settings.registration_invite_code)
    )
    return {"allow_self_registration": allow, "require_invite": require_invite}


def active_invite_count(db: Session) -> int:
    """统计可用邀请码数量，仅供管理页提示，不参与注册判定。"""
    now = datetime.now(UTC).replace(tzinfo=None)
    return int(db.execute(
        select(func.count(RegistrationInvite.id)).where(
            RegistrationInvite.disabled.is_(False),
            RegistrationInvite.used_count < RegistrationInvite.max_uses,
            or_(RegistrationInvite.expires_at.is_(None), RegistrationInvite.expires_at > now),
        )
    ).scalar_one())


def consume_invite(db: Session, code: str) -> None:
    """原子消费一次邀请码；条件更新保证并发下一次码只能用一次。"""
    code_hash = hash_invite_code(code)
    now = datetime.now(UTC).replace(tzinfo=None)
    updated = db.execute(
        update(RegistrationInvite)
        .where(
            RegistrationInvite.code_hash == code_hash,
            RegistrationInvite.disabled.is_(False),
            RegistrationInvite.used_count < RegistrationInvite.max_uses,
            or_(RegistrationInvite.expires_at.is_(None), RegistrationInvite.expires_at > now),
        )
        .values(used_count=RegistrationInvite.used_count + 1)
    ).rowcount
    if updated != 1:
        raise BizError(403, "邀请码无效或已被使用，请联系管理员获取新的邀请码")


def create_invite(
    db: Session, *, created_by: str, note: str | None, max_uses: int, expires_in_days: int | None
) -> tuple[RegistrationInvite, str]:
    """创建邀请码，返回记录与仅此一次的明文。"""
    import secrets

    code = secrets.token_urlsafe(9)[:12]
    invite = RegistrationInvite(
        code_hash=hash_invite_code(code),
        code_hint=code[:4],
        note=note,
        max_uses=max_uses,
        used_count=0,
        expires_at=(
            datetime.now(UTC).replace(tzinfo=None) + timedelta(days=expires_in_days)
            if expires_in_days else None
        ),
        disabled=False,
        created_by=created_by,
    )
    db.add(invite)
    return invite, code
