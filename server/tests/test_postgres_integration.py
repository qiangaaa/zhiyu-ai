"""PG 实机门控测试：没有 PG_TEST_URL 时全部 skip；有则跑迁移 + 类型 + 读写。

用法（目标机，装好 psycopg 且有 PG 实例）：
    PG_TEST_URL=postgresql+psycopg://zhiyu:pwd@127.0.0.1:5432/zhiyu pytest -q tests/test_postgres_integration.py

测试用一个独立 schema 或独立库，避免污染业务数据；这里约定用独立库
（连接串指向测试库），并检查迁移版本、关键列类型、事务回滚与 JSON 往返。
"""
import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, inspect, text

PG_TEST_URL = os.environ.get("PG_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    not PG_TEST_URL,
    reason="未设置 PG_TEST_URL；目标机设置后执行 PG 实机集成测试",
)


@pytest.fixture(scope="module")
def pg_engine():
    """连真实 PG；迁移由 command.upgrade 在同一库执行。"""
    engine = create_engine(PG_TEST_URL, pool_pre_ping=True)
    # 会话时区固定 UTC，与生产连接钩子一致（见 core/database.py）。
    with engine.connect() as conn:
        conn.execute(text("SET TIME ZONE 'UTC'"))
    yield engine
    engine.dispose()


def test_pg_migration_and_types(pg_engine):
    """全量迁移到 head，校验关键列类型（BYTEA / TIMESTAMP 无时区 / BOOLEAN）。"""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    server_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(server_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(server_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", PG_TEST_URL)
    command.upgrade(cfg, "head")

    with pg_engine.connect() as conn:
        assert conn.execute(text("show timezone")).scalar().upper() == "UTC"
        assert conn.execute(text("select version_num from alembic_version")).scalar() == "0013_collab_user_blocks"

        insp = inspect(conn)
        cols = {c["name"]: c for c in insp.get_columns("document_chunks")}
        assert "BYTEA" in str(cols["embedding"]["type"]).upper()
        users_cols = {c["name"]: c for c in insp.get_columns("users")}
        created = str(users_cols["created_at"]["type"]).upper()
        assert "TIMESTAMP" in created and "TIME ZONE" not in created
        gk_cols = {c["name"]: c for c in insp.get_columns("general_kb_categories")}
        assert "BOOLEAN" in str(gk_cols["enabled"]["type"]).upper()
        for table in ("friend_requests", "friendships", "user_blocks"):
            assert table in insp.get_table_names()
        block_cols = {c["name"] for c in insp.get_columns("user_blocks")}
        assert {"blocker_id", "blocked_id", "created_at"} <= block_cols
        block_uniques = {
            tuple(item["column_names"]) for item in insp.get_unique_constraints("user_blocks")
        }
        assert ("blocker_id", "blocked_id") in block_uniques


def test_pg_transaction_rollback_and_json(pg_engine):
    """事务内写用户与 JSON 配置，读到后回滚，不污染业务数据。"""
    conn = pg_engine.connect()
    trans = conn.begin()
    try:
        user_id = str(uuid.uuid4())
        name = f"__pg_test_{user_id[:8]}"
        conn.execute(text(
            "insert into users (id, username, display_name, password_hash, role, status, created_at) "
            "values (:id, :name, 'PG测试', '!test!', 'member', 'disabled', current_timestamp)"
        ), {"id": user_id, "name": name})
        row = conn.execute(text(
            "select role, status, created_at from users where id = :id"
        ), {"id": user_id}).mappings().one()
        assert row["role"] == "member" and row["status"] == "disabled"
        delta = abs((datetime.now(timezone.utc).replace(tzinfo=None) - row["created_at"]).total_seconds())
        assert delta < 300, f"created_at 非 UTC 语义，偏差 {delta:.0f}s"

        conn.execute(text(
            "insert into user_settings (user_id, theme, language, default_landing_page, "
            "notification_config, created_at, updated_at) "
            "values (:id, 'system', 'zh-CN', 'portal', :cfg, current_timestamp, current_timestamp)"
        ), {"id": user_id, "cfg": '{"notify": true, "types": ["system"]}'})
        cfg = conn.execute(text(
            "select notification_config from user_settings where user_id = :id"
        ), {"id": user_id}).scalar()
        assert '"notify": true' in (cfg or "")
    finally:
        trans.rollback()
        conn.close()


def test_pg_m1_friend_relationship_chain(pg_engine):
    """M1 关系链在 PG 上的真实写入：好友申请、好友关系、屏蔽，事务回滚不污染。"""
    conn = pg_engine.connect()
    trans = conn.begin()
    try:
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        for user_id in (a, b):
            conn.execute(text(
                "insert into users (id, username, display_name, password_hash, role, status, created_at) "
                "values (:id, :name, 'PG好友测试', '!test!', 'member', 'active', current_timestamp)"
            ), {"id": user_id, "name": f"__pg_m1_{user_id[:8]}"})
        request_id = str(uuid.uuid4())
        friendship_id = str(uuid.uuid4())
        block_id = str(uuid.uuid4())
        conn.execute(text(
            "insert into friend_requests "
            "(id, from_user_id, to_user_id, message, status, created_at, handled_at) "
            "values (:id, :a, :b, 'pg test', 'accepted', current_timestamp, current_timestamp)"
        ), {"id": request_id, "a": a, "b": b})
        conn.execute(text(
            "insert into friendships (id, user_a_id, user_b_id, created_at) "
            "values (:id, :left, :right, current_timestamp)"
        ), {"id": friendship_id, "left": min(a, b), "right": max(a, b)})
        conn.execute(text(
            "insert into user_blocks (id, blocker_id, blocked_id, created_at) "
            "values (:id, :blocker, :blocked, current_timestamp)"
        ), {"id": block_id, "blocker": a, "blocked": b})

        assert conn.execute(text(
            "select status from friend_requests where id = :id"
        ), {"id": request_id}).scalar() == "accepted"
        assert conn.execute(text(
            "select count(*) from friendships where user_a_id = :left and user_b_id = :right"
        ), {"left": min(a, b), "right": max(a, b)}).scalar() == 1
        assert conn.execute(text(
            "select count(*) from user_blocks where blocker_id = :a and blocked_id = :b"
        ), {"a": a, "b": b}).scalar() == 1
    finally:
        trans.rollback()
        conn.close()
