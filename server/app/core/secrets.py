"""供应商 API Key 的对称加密存储。"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


def _fernet() -> Fernet:
    """按配置密钥构造 Fernet 实例。"""
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.provider_api_key_secret.encode()).digest())
    return Fernet(key)


def encrypt_secret(value: str | None) -> str | None:
    """加密敏感字符串后落库。"""
    if not value:
        return None
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str | None) -> str | None:
    """解密落库的敏感字符串。"""
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return None
