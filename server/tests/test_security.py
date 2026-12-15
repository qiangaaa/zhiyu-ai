import pytest

from app.core.responses import BizError
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password


def test_password_hash_roundtrip():
    password_hash = hash_password("a-strong-password")
    assert verify_password("a-strong-password", password_hash)
    assert not verify_password("wrong-password", password_hash)


def test_access_token_roundtrip():
    token = create_access_token("user-123")
    assert decode_access_token(token)["sub"] == "user-123"
    with pytest.raises(BizError):
        decode_access_token("not-a-jwt")
