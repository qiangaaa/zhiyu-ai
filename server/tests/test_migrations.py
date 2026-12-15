"""Run real Alembic migrations on a temp DB and assert they match the models.

conftest uses Base.metadata.create_all for speed, which never executes the
migration scripts. This test closes that gap: if a model changes without a
matching migration (or vice versa), the table/column sets diverge and it fails.
"""
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

SERVER_ROOT = Path(__file__).resolve().parents[1]


def _upgrade(url: str, revision: str) -> None:
    cfg = Config(str(SERVER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, revision)


def test_migrations_match_models(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.core.database import Base

    db_path = tmp_path / "mig.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setattr(settings, "database_url", url)

    _upgrade(url, "head")

    engine = create_engine(url)
    insp = inspect(engine)
    migrated_tables = set(insp.get_table_names()) - {"alembic_version"}
    expected_tables = set(Base.metadata.tables)
    assert migrated_tables == expected_tables, (
        f"迁移与模型表不一致：仅迁移有 {migrated_tables - expected_tables}，"
        f"仅模型有 {expected_tables - migrated_tables}"
    )

    # 抽查 0002/0004 新增的列，防止漏掉迁移。
    users_cols = {c["name"] for c in insp.get_columns("users")}
    assert {"department", "employee_no", "phone_ext", "token_version"} <= users_cols
    assert "email" not in users_cols
    docs_cols = {c["name"] for c in insp.get_columns("documents")}
    assert "text_page_count" in docs_cols
    # 0014：会话工作区新增列与分组表必须由迁移创建。
    conv_cols = {c["name"] for c in insp.get_columns("conversations")}
    assert {"pinned_at", "group_id"} <= conv_cols
    assert "conversation_groups" in migrated_tables
    settings_cols = {c["name"]: c for c in insp.get_columns("user_settings")}
    assert "chat" in str(settings_cols["default_landing_page"]["default"]).lower()
    # W1：迁移必须幂等插入不可登录的系统账号，供内部知识库归属。
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT role, status FROM users WHERE username = '__system_general_kb__'"
        )).fetchone()
    assert row is not None and row[0] == "system" and row[1] == "disabled"
    engine.dispose()


def test_0014_landing_migration_and_workspace_schema(tmp_path, monkeypatch):
    """0014：存量 portal→chat；新表/列/索引/外键/唯一约束与列默认值均落地。"""
    from sqlalchemy.exc import IntegrityError

    from app.core.config import settings

    db_path = tmp_path / "mig0014.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setattr(settings, "database_url", url)
    _upgrade(url, "0013_collab_user_blocks")

    # 先在 0013 写入三种存量偏好：只应把 portal 改成 chat，studio/chat 保留。
    engine = create_engine(url)
    with engine.begin() as conn:
        for user_id, landing in (
            ("u-portal", "portal"), ("u-studio", "studio"), ("u-chat", "chat"),
        ):
            conn.execute(text(
                "INSERT INTO users (id, username, display_name, password_hash, role, status, "
                "created_at) VALUES (:id, :name, '迁移测试', '!test!', 'member', 'active', "
                "current_timestamp)"
            ), {"id": user_id, "name": user_id})
            conn.execute(text(
                "INSERT INTO user_settings (user_id, theme, language, default_landing_page, "
                "notification_config, created_at, updated_at) VALUES (:id, 'system', 'zh-CN', "
                ":landing, '{}', current_timestamp, current_timestamp)"
            ), {"id": user_id, "landing": landing})
    engine.dispose()

    _upgrade(url, "head")
    engine = create_engine(url)
    insp = inspect(engine)
    with engine.begin() as conn:
        rows = dict(conn.execute(text(
            "SELECT user_id, default_landing_page FROM user_settings"
        )).all())
        assert rows == {"u-portal": "chat", "u-studio": "studio", "u-chat": "chat"}
        # 新行不写 default_landing_page 时取列默认 chat，不再回落旧默认 portal。
        conn.execute(text(
            "INSERT INTO users (id, username, display_name, password_hash, role, status, "
            "created_at) VALUES ('u-new', 'u-new', '新用户', '!test!', 'member', 'active', "
            "current_timestamp)"
        ))
        conn.execute(text(
            "INSERT INTO user_settings (user_id, theme, language, notification_config, "
            "created_at, updated_at) VALUES ('u-new', 'system', 'zh-CN', '{}', "
            "current_timestamp, current_timestamp)"
        ))
        default_landing = conn.execute(text(
            "SELECT default_landing_page FROM user_settings WHERE user_id = 'u-new'"
        )).scalar_one()
        assert default_landing == "chat"

    conv_cols = {c["name"] for c in insp.get_columns("conversations")}
    assert {"pinned_at", "group_id"} <= conv_cols
    conv_indexes = {idx["name"] for idx in insp.get_indexes("conversations")}
    assert {"ix_conversations_pinned_at", "ix_conversations_group_id"} <= conv_indexes
    group_fks = [
        fk for fk in insp.get_foreign_keys("conversations")
        if fk["constrained_columns"] == ["group_id"]
    ]
    assert group_fks and group_fks[0]["referred_table"] == "conversation_groups"
    assert group_fks[0]["options"].get("ondelete") == "SET NULL"

    group_cols = {c["name"] for c in insp.get_columns("conversation_groups")}
    assert {"id", "user_id", "name", "sort_order", "created_at", "updated_at"} <= group_cols
    group_uniques = {
        tuple(item["column_names"]) for item in insp.get_unique_constraints("conversation_groups")
    }
    assert ("user_id", "name") in group_uniques
    group_indexes = {idx["name"] for idx in insp.get_indexes("conversation_groups")}
    assert "ix_conversation_groups_user_id" in group_indexes

    # 唯一约束在库层生效：同用户同名分组第二次插入失败。
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO conversation_groups (id, user_id, name, sort_order, created_at, "
            "updated_at) VALUES ('g1', 'u-portal', '学习', 0, current_timestamp, "
            "current_timestamp)"
        ))
        with pytest.raises(IntegrityError):
            conn.execute(text(
                "INSERT INTO conversation_groups (id, user_id, name, sort_order, created_at, "
                "updated_at) VALUES ('g2', 'u-portal', '学习', 0, current_timestamp, "
                "current_timestamp)"
            ))
    engine.dispose()


def test_0014_downgrade_restores_previous_schema(tmp_path, monkeypatch):
    """0014 可回滚：分组表与新列被删除，列默认恢复 portal，已迁移的 chat 数据保留。"""
    from app.core.config import settings

    db_path = tmp_path / "mig0014_down.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setattr(settings, "database_url", url)
    _upgrade(url, "head")

    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO users (id, username, display_name, password_hash, role, status, "
            "created_at) VALUES ('u1', 'u1', '回滚测试', '!test!', 'member', 'active', "
            "current_timestamp)"
        ))
        conn.execute(text(
            "INSERT INTO user_settings (user_id, theme, language, default_landing_page, "
            "notification_config, created_at, updated_at) VALUES ('u1', 'system', 'zh-CN', "
            "'chat', '{}', current_timestamp, current_timestamp)"
        ))
    engine.dispose()

    cfg = Config(str(SERVER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.downgrade(cfg, "0013_collab_user_blocks")

    engine = create_engine(url)
    insp = inspect(engine)
    assert "conversation_groups" not in insp.get_table_names()
    assert not ({"pinned_at", "group_id"} & {c["name"] for c in insp.get_columns("conversations")})
    settings_cols = {c["name"]: c for c in insp.get_columns("user_settings")}
    assert "portal" in str(settings_cols["default_landing_page"]["default"]).lower()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == (
            "0013_collab_user_blocks"
        )
        # 已迁移的 chat 存量不回改：旧版本枚举同时接受 chat。
        assert conn.execute(text(
            "SELECT default_landing_page FROM user_settings WHERE user_id = 'u1'"
        )).scalar() == "chat"
    engine.dispose()
