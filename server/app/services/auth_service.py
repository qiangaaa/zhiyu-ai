"""认证服务：限流、口令校验、令牌签发与吊销。"""
import json

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.responses import BizError
from app.core.security import (
    create_access_token,
    hash_refresh_token,
    new_refresh_token,
    refresh_redis_key,
    verify_password,
)
from app.models import User


LOCK_SECONDS = 15 * 60


def check_login_allowed(redis: Redis, ip: str, username: str) -> None:
    """检查登录是否被临时锁定。"""
    if redis.exists(f"auth:lock:{ip}:{username}"):
        raise BizError(429, "登录失败次数过多，请 15 分钟后重试")


def record_login_failure(redis: Redis, ip: str, username: str) -> None:
    """记录登录失败，达到阈值后锁定账号。"""
    key = f"auth:fail:{ip}:{username}"
    failures = redis.incr(key)
    redis.expire(key, LOCK_SECONDS)
    if failures >= 5:
        redis.set(f"auth:lock:{ip}:{username}", "1", ex=LOCK_SECONDS)
        redis.delete(key)
        raise BizError(429, "登录失败次数过多，账号已临时锁定 15 分钟")
    raise BizError(401, "用户名或密码错误")


def clear_login_failures(redis: Redis, ip: str, username: str) -> None:
    """登录成功后清除失败计数。"""
    redis.delete(f"auth:fail:{ip}:{username}")


def hit(redis: Redis, key: str, limit: int, ttl: int) -> bool:
    """通用滑动计数：在 TTL 内记录 key 命中次数并判断是否超限。"""
    pipe = redis.pipeline()
    pipe.incr(key)
    pipe.expire(key, ttl)
    current, _ = pipe.execute()
    return int(current) <= limit


def allow_register(redis: Redis, ip: str, per_ip: int, global_limit: int) -> None:
    """对自助注册按 IP 与全局限流，约束 Argon2 算力消耗。"""
    if not hit(redis, f"auth:reg:ip:{ip}", per_ip, 3600):
        raise BizError(429, "注册过于频繁，请稍后再试")
    if not hit(redis, "auth:reg:global", global_limit, 3600):
        raise BizError(429, "注册过于频繁，请稍后再试")


def authenticate(db: Session, username: str, password: str) -> User | None:
    """校验用户名与口令，返回可用用户或 None。"""
    result = db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None or user.status != "active" or not verify_password(password, user.password_hash):
        return None
    return user


def issue_refresh_token(redis: Redis, user_id: str, remember: bool) -> tuple[str, int]:
    """签发刷新令牌并维护按用户的索引，便于批量吊销。"""
    raw, token_hash = new_refresh_token()
    days = settings.refresh_token_ttl_days_remember if remember else settings.refresh_token_ttl_days_active
    ttl = days * 24 * 3600
    redis.set(
        refresh_redis_key(token_hash),
        json.dumps({"user_id": user_id, "remember": remember}),
        ex=ttl,
    )
    # 维护按用户分组的索引，改密时可吊销该用户全部会话。
    index_key = f"auth:refresh_by_user:{user_id}"
    redis.sadd(index_key, token_hash)
    redis.expire(index_key, ttl)
    return raw, ttl


def rotate_refresh_token(redis: Redis, raw: str | None) -> tuple[str, str, int]:
    """原子轮换刷新令牌，旧令牌一次性消费。"""
    if not raw:
        raise BizError(401, "请先登录")
    old_key = refresh_redis_key(hash_refresh_token(raw))
    # 注意（G7）：GETDEL 原子消费，但之后才检查用户状态；
    # 已停用账号可能留下孤儿令牌。P0 可接受，见 docs/04。
    stored = redis.getdel(old_key)
    if not stored:
        raise BizError(401, "登录状态已失效，请重新登录")
    payload = json.loads(stored)
    new_raw, ttl = issue_refresh_token(redis, payload["user_id"], bool(payload["remember"]))
    return payload["user_id"], new_raw, ttl


def revoke_refresh_token(redis: Redis, raw: str | None) -> None:
    """吊销单个刷新令牌。"""
    if raw:
        redis.delete(refresh_redis_key(hash_refresh_token(raw)))


def revoke_user_refresh_tokens(redis: Redis, user_id: str) -> None:
    """吊销指定用户的全部刷新令牌。"""
    index_key = f"auth:refresh_by_user:{user_id}"
    hashes = redis.smembers(index_key)
    for token_hash in hashes:
        redis.delete(refresh_redis_key(token_hash))
    redis.delete(index_key)


def access_token_for(user: User) -> tuple[str, int]:
    """为用户签发访问令牌。"""
    return create_access_token(user.id, user.token_version), settings.access_token_ttl_min * 60


RESET_TOKEN_TTL = 15 * 60


def check_reset_allowed(redis: Redis, ip: str, username: str) -> None:
    """检查找回密码是否被临时锁定。"""
    if redis.exists(f"auth:resetlock:{ip}:{username}"):
        raise BizError(429, "验证失败次数过多，请 15 分钟后重试")


def record_reset_failure(redis: Redis, ip: str, username: str) -> None:
    """记录密保验证失败，达到阈值后锁定。"""
    key = f"auth:resetfail:{ip}:{username}"
    failures = redis.incr(key)
    redis.expire(key, LOCK_SECONDS)
    if failures >= 5:
        redis.set(f"auth:resetlock:{ip}:{username}", "1", ex=LOCK_SECONDS)
        raise BizError(429, "验证失败次数过多，账号已临时锁定 15 分钟")
    raise BizError(401, "密保答案不正确")


def issue_reset_token(redis: Redis, user_id: str) -> str:
    """签发一次性改密令牌。"""
    raw, token_hash = new_refresh_token()
    redis.set(f"auth:reset:{token_hash}", user_id, ex=RESET_TOKEN_TTL)
    return raw


def consume_reset_token(redis: Redis, raw: str) -> str:
    """原子消费一次性改密令牌。"""
    token_hash = hash_refresh_token(raw)
    user_id = redis.getdel(f"auth:reset:{token_hash}")
    if not user_id:
        raise BizError(401, "重置链接已失效，请重新验证密保")
    return user_id
