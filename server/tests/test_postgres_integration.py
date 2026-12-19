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
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

PG_TEST_URL = os.environ.get("PG_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    not PG_TEST_URL,
    reason="未设置 PG_TEST_URL；目标机设置后执行 PG 实机集成测试",
)


@pytest.fixture(scope="module")
def pg_engine():
    """连真实 PG；迁移由 command.upgrade 在同一库执行。"""
    engine = create_engine(PG_TEST_URL, pool_pre_ping=True)

    # X6：每个池连接建立时设时区，避免连接归还后 SET TIME ZONE 被回滚。
    @event.listens_for(engine, "connect")
    def _pg_timezone(dbapi_connection, _connection_record):
        """与生产 get_engine 的连接钩子一致，固定会话时区用于 UTC-naive 列测试。"""
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SET TIME ZONE 'UTC'")
        finally:
            cursor.close()

    yield engine
    engine.dispose()


def _pg_current_revision(engine) -> str | None:
    """读取 PG 当前 alembic 版本；空库或尚无版本表时返回 None。"""
    if "alembic_version" not in inspect(engine).get_table_names():
        return None
    with engine.connect() as conn:
        return conn.execute(text("select version_num from alembic_version")).scalar()


def test_pg_migration_and_types(pg_engine):
    """迁移到当前 head：校验版本、新表/列/约束、landing 数据迁移与关键列类型。

    先停在 0013 写入 portal/studio 存量偏好，再升到 head 验证 portal→chat；
    若同一测试库上次已在更高版本，按迁移链降回 0013，保证可重复执行。
    """
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    server_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(server_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(server_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", PG_TEST_URL)
    script = ScriptDirectory.from_config(cfg)
    expected_head = script.get_current_head()
    current = _pg_current_revision(pg_engine)
    if current is None:
        command.upgrade(cfg, "0013_collab_user_blocks")
    elif current != "0013_collab_user_blocks":
        # 当前 revision 是否已经经过 0013；经过则降级，早期版本则升级到 0013。
        rev = script.get_revision(current)
        passed_0013 = False
        while rev is not None:
            if rev.revision == "0013_collab_user_blocks":
                passed_0013 = True
                break
            down = rev.down_revision
            rev = script.get_revision(down) if isinstance(down, str) else None
        if passed_0013:
            command.downgrade(cfg, "0013_collab_user_blocks")
        else:
            command.upgrade(cfg, "0013_collab_user_blocks")

    # 在 0013 写入存量偏好：portal 应被迁成 chat，studio 保持不变。
    legacy_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    with pg_engine.begin() as conn:
        for user_id, landing in zip(legacy_ids, ("portal", "studio")):
            conn.execute(text(
                "insert into users (id, username, display_name, password_hash, role, status, "
                "created_at) values (:id, :name, 'PG迁移测试', '!test!', 'member', 'active', "
                "current_timestamp)"
            ), {"id": user_id, "name": f"__pg_mig_{user_id[:8]}"})
            conn.execute(text(
                "insert into user_settings (user_id, theme, language, default_landing_page, "
                "notification_config, created_at, updated_at) values (:id, 'system', 'zh-CN', "
                ":landing, '{}', current_timestamp, current_timestamp)"
            ), {"id": user_id, "landing": landing})

    command.upgrade(cfg, "head")

    with pg_engine.connect() as conn:
        tz_offset = conn.execute(text("select extract(timezone from now())")).scalar()
        assert tz_offset == 0, f"PG 测试会话时区必须为 UTC 偏移 0，实际 offset={tz_offset}"
        assert conn.execute(
            text("select version_num from alembic_version")
        ).scalar() == expected_head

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

        # 0014：分组表、会话新列、唯一约束与外键。
        assert "conversation_groups" in insp.get_table_names()
        group_cols = {c["name"] for c in insp.get_columns("conversation_groups")}
        assert {"id", "user_id", "name", "sort_order", "created_at", "updated_at"} <= group_cols
        group_uniques = {
            tuple(item["column_names"])
            for item in insp.get_unique_constraints("conversation_groups")
        }
        assert ("user_id", "name") in group_uniques
        conv_cols = {c["name"] for c in insp.get_columns("conversations")}
        assert {"pinned_at", "group_id"} <= conv_cols
        group_fks = [
            fk for fk in insp.get_foreign_keys("conversations")
            if fk["constrained_columns"] == ["group_id"]
        ]
        assert group_fks and group_fks[0]["referred_table"] == "conversation_groups"
        assert group_fks[0]["options"].get("ondelete") == "SET NULL"
        landing_cols = {c["name"]: c for c in insp.get_columns("user_settings")}
        assert "chat" in str(landing_cols["default_landing_page"]["default"]).lower()

        # 0015–0017：附件、分片、摘要/压缩副本、章节标题与消息阅读记录。
        tables = set(insp.get_table_names())
        assert {"chat_attachments", "chat_attachment_chunks"} <= tables
        att_cols = {c["name"]: c for c in insp.get_columns("chat_attachments")}
        assert {
            "id", "user_id", "conversation_id", "message_id", "filename", "mime_type",
            "kind", "size", "sort_order", "storage_path", "extracted_text",
            "summary", "chunk_count", "model_storage_path", "created_at",
        } <= set(att_cols)
        assert "0" in str(att_cols["chunk_count"]["default"])
        att_fks = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in insp.get_foreign_keys("chat_attachments")
        }
        assert (("user_id",), "users", "CASCADE") in att_fks
        assert (("conversation_id",), "conversations", "CASCADE") in att_fks
        assert (("message_id",), "messages", "CASCADE") in att_fks
        chunk_cols = {c["name"]: c for c in insp.get_columns("chat_attachment_chunks")}
        assert {
            "id", "attachment_id", "chunk_index", "content", "token_count",
            "page_no", "section_title", "created_at",
        } <= set(chunk_cols)
        assert "''" in str(chunk_cols["section_title"]["default"])
        chunk_fks = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in insp.get_foreign_keys("chat_attachment_chunks")
        }
        assert (("attachment_id",), "chat_attachments", "CASCADE") in chunk_fks
        message_cols = {c["name"]: c for c in insp.get_columns("messages")}
        assert "attachment_context" in message_cols
        assert message_cols["attachment_context"]["nullable"] is True
        document_cols = {c["name"] for c in insp.get_columns("documents")}
        assert {"embedding_model", "embedding_dim"} <= document_cols

    # 存量数据迁移结果：portal→chat，studio 保留。
    with pg_engine.connect() as conn:
        migrated = {
            user_id: conn.execute(text(
                "select default_landing_page from user_settings where user_id = :id"
            ), {"id": user_id}).scalar()
            for user_id in legacy_ids
        }
        assert migrated == {legacy_ids[0]: "chat", legacy_ids[1]: "studio"}

    # 事务内验证：新行默认 chat、唯一约束、外键 ON DELETE SET NULL；最后回滚。
    conn = pg_engine.connect()
    trans = conn.begin()
    try:
        default_user = str(uuid.uuid4())
        conn.execute(text(
            "insert into users (id, username, display_name, password_hash, role, status, "
            "created_at) values (:id, :name, 'PG默认值测试', '!test!', 'member', 'disabled', "
            "current_timestamp)"
        ), {"id": default_user, "name": f"__pg_def_{default_user[:8]}"})
        conn.execute(text(
            "insert into user_settings (user_id, theme, language, notification_config, "
            "created_at, updated_at) values (:id, 'system', 'zh-CN', '{}', "
            "current_timestamp, current_timestamp)"
        ), {"id": default_user})
        assert conn.execute(text(
            "select default_landing_page from user_settings where user_id = :id"
        ), {"id": default_user}).scalar() == "chat"

        group_id, conv_id = str(uuid.uuid4()), str(uuid.uuid4())
        conn.execute(text(
            "insert into conversation_groups (id, user_id, name, sort_order, created_at, "
            "updated_at) values (:id, :user_id, 'PG分组', 0, current_timestamp, "
            "current_timestamp)"
        ), {"id": group_id, "user_id": default_user})
        conn.execute(text(
            "insert into conversations (id, user_id, title, kind, group_id, created_at, "
            "updated_at) values (:id, :user_id, 'PG会话', 'general', :group_id, "
            "current_timestamp, current_timestamp)"
        ), {"id": conv_id, "user_id": default_user, "group_id": group_id})
        # 删除分组后，会话 group_id 应由 ON DELETE SET NULL 置空。
        conn.execute(text("delete from conversation_groups where id = :id"), {"id": group_id})
        assert conn.execute(text(
            "select group_id from conversations where id = :id"
        ), {"id": conv_id}).scalar() is None

        # 同用户同名分组触发唯一约束（savepoint 回滚，不影响外层事务）。
        conn.execute(text(
            "insert into conversation_groups (id, user_id, name, sort_order, created_at, "
            "updated_at) values (:id, :user_id, '重名组', 0, current_timestamp, "
            "current_timestamp)"
        ), {"id": str(uuid.uuid4()), "user_id": default_user})
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(text(
                    "insert into conversation_groups (id, user_id, name, sort_order, created_at, "
                    "updated_at) values (:id, :user_id, '重名组', 0, current_timestamp, "
                    "current_timestamp)"
                ), {"id": str(uuid.uuid4()), "user_id": default_user})
    finally:
        trans.rollback()
        conn.close()

    # 清理迁移测试写入的存量用户，保持测试库干净（尽力而为）。
    with pg_engine.begin() as conn:
        for user_id in legacy_ids:
            conn.execute(text("delete from user_settings where user_id = :id"), {"id": user_id})
            conn.execute(text("delete from users where id = :id"), {"id": user_id})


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
            "values (:id, 'system', 'zh-CN', 'chat', :cfg, current_timestamp, current_timestamp)"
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
