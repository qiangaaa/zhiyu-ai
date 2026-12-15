"""审计日志写入服务。"""
from sqlalchemy.orm import Session

from app.models import AuditLog, User


def record(
    db: Session,
    *,
    actor: User,
    action: str,
    target_type: str,
    target_id: str | None = None,
    detail: dict | None = None,
    ip: str | None = None,
) -> AuditLog:
    """暂存一条审计记录，由调用方与业务变更一起提交。"""
    entry = AuditLog(
        actor_id=actor.id,
        actor_name=actor.username,
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail=detail or {},
        ip=ip,
    )
    db.add(entry)
    return entry
