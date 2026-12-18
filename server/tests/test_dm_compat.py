from app.core.config import settings
from app.core.database import Base
from app.models.base import JSONText


EXPECTED_TABLES = {
    "users",
    "user_settings",
    "workspaces",
    "model_providers",
    "models",
    "notifications",
    "system_notices",
    "friend_requests",
    "friendships",
    "user_blocks",
    "audit_logs",
    "knowledge_bases",
    "documents",
    "document_chunks",
    "task_records",
    "general_kb_categories",
    "registration_invites",
    "app_settings",
    "assistants",
    "assistant_kb_bindings",
    "conversations",
    "conversation_groups",
    "messages",
    "conversation_summaries",
  "message_references",
  "chat_attachments",
  "chat_attachment_chunks",
}


def test_schema_matches_dialect():
    """SQLite/PostgreSQL 用默认 schema；只有达梦加 AIASSISTANT 前缀。"""
    schema = settings.db_schema
    if settings.is_dm:
        assert schema == "AIASSISTANT"
        assert set(Base.metadata.tables) == {f"{schema}.{name}" for name in EXPECTED_TABLES}
    else:
        assert schema is None
        assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_schema_for_postgres_uses_default(monkeypatch):
    """PG 不能套用达梦 schema，否则会在 public 之外凭空建表。"""
    from app.core.config import Settings

    # conftest 把 DATABASE_URL 环境变量钉成 sqlite；用 _env_file=None 隔离，
    # 并通过 monkeypatch 改环境变量，避免环境变量覆盖构造参数。
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    pg = Settings(_env_file=None)
    assert pg.is_postgres is True
    assert pg.is_dm is False
    assert pg.db_schema is None

    monkeypatch.setenv("DATABASE_URL", "dm+dmPython://u:p@localhost:5236")
    dm = Settings(_env_file=None)
    assert dm.is_dm is True
    assert dm.db_schema == "AIASSISTANT"

    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    sl = Settings(_env_file=None)
    assert sl.is_sqlite is True
    assert sl.db_schema is None


def test_json_text_roundtrip():
    json_text = JSONText()
    value = {"通知": True, "types": ["system", "debug"]}
    encoded = json_text.process_bind_param(value, None)
    assert isinstance(encoded, str)
    assert json_text.process_result_value(encoded, None) == value


def test_pg_timezone_config_validation():
    """PG_TIMEZONE 含引号等非法字符必须在启动时被拒（审查 P2-2）。"""
    import pytest
    from pydantic import ValidationError

    from app.core.config import Settings

    env = {
        "APP_ENV": "test",
        "SECRET_KEY": "test-only-" + "a" * 48,
        "PROVIDER_API_KEY_SECRET": "test-only-" + "b" * 48,
        "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5432/db",
    }
    assert Settings(_env_file=None, **env, pg_timezone="UTC").pg_timezone == "UTC"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env, pg_timezone="UTC'; DROP DATABASE x; --")
