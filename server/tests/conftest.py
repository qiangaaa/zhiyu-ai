"""HTTP-level test fixtures: isolated SQLite DB + fake Redis via DI overrides."""
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SECRET_KEY", "test-only-" + "a" * 48)
os.environ.setdefault("PROVIDER_API_KEY_SECRET", "test-only-" + "b" * 48)
os.environ.setdefault("REGISTRATION_INVITE_CODE", "HlDJg3s0JOJD")
# DM-6：测试必须封闭。Base.metadata 在 import 时取 settings.db_schema，
# 若部署机上 .env 是达梦配置，SQLite create_all 会生成 "AIASSISTANT".xxx
# 导致整套测试失败。强制覆盖为 sqlite，db_schema 才会是 None。
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from app.core.database import Base, get_db  # noqa: E402 套件路径调整后导入
from app.core.security import hash_password  # noqa: E402 套件路径调整后导入
from app.main import app  # noqa: E402 套件路径调整后导入
from app.models import User, UserSettings, Workspace  # noqa: E402 套件路径调整后导入
from tests.test_auth_service import FakeRedis  # noqa: E402 套件路径调整后导入


@pytest.fixture
def fake_redis():
    return FakeRedis()


@pytest.fixture
def client(tmp_path: Path, fake_redis):
    db_path = tmp_path / "test.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    from app.core.cache import get_redis

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_redis] = lambda: fake_redis
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture
def seeded_admin(client, fake_redis):
    """Create an admin directly in the test DB and return its plaintext password."""
    from app.core.database import get_db

    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        password = "Admin@12345"
        admin = User(
            username="admin", display_name="管理员", role="admin", status="active",
            password_hash=hash_password(password),
            security_question="测试问题", security_answer_hash=hash_password("测试答案"),
            token_version=0,
        )
        db.add(admin)
        db.flush()
        db.add(UserSettings(user_id=admin.id))
        db.add(Workspace(owner_id=admin.id, name="本地工作区"))
        db.commit()
        return {"username": "admin", "password": password, "id": admin.id}
    finally:
        db.close()
