"""认证依赖：从 Cookie 解析当前用户与管理员。"""
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.responses import BizError
from app.core.security import decode_access_token
from app.models import User


bearer = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    """解析访问令牌并返回当前用户，令牌失效则 401。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise BizError(401, "请先登录")
    payload = decode_access_token(credentials.credentials)
    user = db.get(User, payload["sub"])
    if user is None or user.status != "active":
        raise BizError(401, "账号不存在或已停用")
    if int(payload.get("ver", 0)) != int(user.token_version):
        raise BizError(401, "登录状态已失效，请重新登录")
    return user


def get_current_admin(user: User = Depends(get_current_user)) -> User:
    """在 get_current_user 基础上校验管理员角色。"""
    if user.role != "admin":
        raise BizError(403, "仅管理员可执行此操作")
    return user
