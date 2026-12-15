"""密码学工具：Argon2 口令哈希、JWT、刷新令牌与初始密码生成。"""
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import settings
from app.core.responses import BizError


password_hasher = PasswordHasher()
ALGORITHM = "HS256"


def hash_password(value: str) -> str:
    """用 Argon2 对明文口令生成带盐哈希。"""
    return password_hasher.hash(value)


def verify_password(value: str, password_hash: str) -> bool:
    """校验明文口令与 Argon2 哈希是否匹配。"""
    try:
        return password_hasher.verify(password_hash, value)
    except (VerifyMismatchError, ValueError):
        return False


def normalize_security_answer(value: str) -> str:
    """归一化密保答案（去空白、统一大小写），避免大小写与空格造成误判。"""
    return "".join(value.split()).casefold()


def hash_security_answer(value: str) -> str:
    """对归一化后的密保答案加盐哈希。"""
    return hash_password(normalize_security_answer(value))


def verify_security_answer(value: str, answer_hash: str) -> bool:
    """校验密保答案，兼容历史明文数据。"""
    return verify_password(normalize_security_answer(value), answer_hash)


def create_access_token(user_id: str, token_version: int = 0) -> str:
    """签发短期访问令牌，携带用户 ID 与 token_version 用于吊销。"""
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "ver": token_version,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_ttl_min),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """解析访问令牌并校验签名与有效期。"""
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise BizError(401, "登录状态已失效，请重新登录") from exc
    if payload.get("type") != "access" or not payload.get("sub"):
        raise BizError(401, "无效的访问令牌")
    return payload


def new_refresh_token() -> tuple[str, str]:
    """生成刷新令牌明文及其 SHA-256 哈希。"""
    raw = secrets.token_urlsafe(48)
    return raw, hash_refresh_token(raw)


def hash_refresh_token(raw: str) -> str:
    """计算刷新令牌的 SHA-256，用于 Redis 键与比对。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def refresh_redis_key(token_hash: str) -> str:
    """构造刷新令牌在 Redis 中的键名。"""
    return f"auth:refresh:{token_hash}"


# 剔除易混淆字符（0/O、1/l/I），便于管理员口述初始密码。
PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#%^&*"


def generate_password(length: int = 12) -> str:
    """生成强随机初始密码，剔除易混淆字符并保证字符种类齐全。"""
    while True:
        pwd = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))
        if (
            any(c.islower() for c in pwd)
            and any(c.isupper() for c in pwd)
            and any(c.isdigit() for c in pwd)
            and len(set(pwd)) == len(pwd)
        ):
            return pwd


def hash_invite_code(code: str) -> str:
    """对邀请码做 SHA-256；邀请码是凭据，禁止明文落库。"""
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()
