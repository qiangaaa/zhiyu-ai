"""站内通知写入服务（P3 W2）。

通知只在真实事件发生时产生（文档就绪/失败），并且受
`user_settings.notification_config` 的按类型开关控制。
写通知失败绝不能影响调用方主流程——统一吞掉异常只记 warning。
"""
import logging

from sqlalchemy.orm import Session

from sqlalchemy import select

from app.models import Notification, User, UserSettings


logger = logging.getLogger("zhiyu.notification")

# 允许写入的通知类型，同时是 notification_config 的白名单 key。
NOTIFICATION_TYPES = ("kb_ready", "kb_failed", "system")

MAX_CONTENT_LENGTH = 500


def sanitize_config(raw: object) -> dict[str, bool]:
    """白名单过滤通知配置：未知 key 丢弃、值只接受 bool，不报错。"""
    if not isinstance(raw, dict):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if key in NOTIFICATION_TYPES and isinstance(value, bool)
    }


def is_enabled(db: Session, user_id: str, notify_type: str) -> bool:
    """判断该用户是否接收某类通知；未配置时默认接收。"""
    if notify_type not in NOTIFICATION_TYPES:
        return False
    settings = db.get(UserSettings, user_id)
    if settings is None:
        return True
    config = sanitize_config(settings.notification_config)
    return config.get(notify_type, True) is not False


def notify(db: Session, *, user_id: str, notify_type: str, content: str) -> bool:
    """写入一条通知并单独提交；失败只记日志，返回是否写入成功。

    调用约定：应在主流程事务提交之后再调用，避免本函数提前提交
    调用方尚未完成的业务变更。
    """
    try:
        # 内部系统账号不是真人，不发通知，也避免文档名出现在通知表里。
        system_user = db.execute(
            select(User.role).where(User.id == user_id)
        ).scalar_one_or_none()
        if system_user == "system":
            return False
        if not is_enabled(db, user_id, notify_type):
            return False
        db.add(Notification(
            user_id=user_id,
            type=notify_type,
            content=(content or "").strip()[:MAX_CONTENT_LENGTH],
        ))
        db.commit()
        return True
    except Exception:  # noqa: BLE001 通知失败不得影响主流程
        logger.warning("notification write failed: user=%s type=%s", user_id, notify_type, exc_info=True)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001 会话已不可用时忽略
            logger.warning("notification rollback failed", exc_info=True)
        return False
