"""PostgreSQL 适配自检：在目标机（或 api 容器）里验证连接、迁移、类型、时区、读写。

用法（容器内，工作目录 /app）：
    docker cp verify_pg.py <api容器>:/tmp/verify_pg.py
    docker compose exec api python /tmp/verify_pg.py

只读检查 + 事务内临时写入后回滚，不污染业务数据。
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone

from sqlalchemy import inspect, text

from app.core.config import settings
from app.core.database import get_engine

EXPECTED_TABLES = {
    "users", "user_settings", "workspaces", "model_providers", "models",
    "notifications", "audit_logs", "knowledge_bases", "documents", "document_chunks",
    "task_records", "general_kb_categories", "registration_invites", "app_settings",
    "assistants", "assistant_kb_bindings", "conversations", "messages",
    "conversation_summaries", "message_references", "system_notices",
    "friend_requests", "friendships", "user_blocks", "conversation_groups",
}
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录一条结论。"""
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def main() -> int:
    """执行自检。"""
    if not settings.is_postgres:
        print(f"当前 DATABASE_URL 不是 PostgreSQL（backend={settings.db_backend}），终止")
        return 2
    engine = get_engine()
    with engine.connect() as conn:
        version = conn.execute(text("select version()")).scalar()
        check("PG 连接成功", True, str(version)[:60])
        tz = conn.execute(text("show timezone")).scalar()
        check("会话时区为 UTC", str(tz).upper() == "UTC", f"timezone={tz}")

        ver = conn.execute(text("select version_num from alembic_version")).scalar()
        check(
            "迁移版本 0014_general_session_workspace",
            ver == "0014_general_session_workspace", f"version={ver}",
        )

        tables = set(inspect(conn).get_table_names())
        missing = EXPECTED_TABLES - tables
        check("业务表齐全", not missing, f"missing={sorted(missing) if missing else '无'}")

        cols = {c["name"]: c for c in inspect(conn).get_columns("document_chunks")}
        emb = cols.get("embedding", {})
        check("embedding 列为 BYTEA", "BYTEA" in str(emb.get("type")).upper(), str(emb.get("type")))
        users_cols = {c["name"]: c for c in inspect(conn).get_columns("users")}
        created = str(users_cols.get("created_at", {}).get("type", "")).upper()
        check("created_at 为无时区 TIMESTAMP", "TIMESTAMP" in created and "TIME ZONE" not in created, created)
        gk_cols = {c["name"]: c for c in inspect(conn).get_columns("general_kb_categories")}
        check("enabled 为 BOOLEAN", "BOOLEAN" in str(gk_cols.get("enabled", {}).get("type")).upper(),
              str(gk_cols.get("enabled", {}).get("type")))
        insp = inspect(conn)
        cg_cols = {c["name"] for c in insp.get_columns("conversation_groups")}
        check(
            "conversation_groups 列齐全",
            {"id", "user_id", "name", "sort_order", "created_at", "updated_at"} <= cg_cols,
            f"missing={sorted({'id', 'user_id', 'name', 'sort_order', 'created_at', 'updated_at'} - cg_cols) or '无'}",
        )
        cg_uniques = {
            tuple(item["column_names"])
            for item in insp.get_unique_constraints("conversation_groups")
        }
        check("conversation_groups 用户内名称唯一", ("user_id", "name") in cg_uniques,
              str(sorted(cg_uniques)))
        conv_cols = {c["name"] for c in insp.get_columns("conversations")}
        check("conversations 含 pinned_at/group_id",
              {"pinned_at", "group_id"} <= conv_cols,
              f"missing={sorted({'pinned_at', 'group_id'} - conv_cols) or '无'}")
        group_fks = [
            fk for fk in insp.get_foreign_keys("conversations")
            if fk["constrained_columns"] == ["group_id"]
        ]
        check("group_id 外键 ON DELETE SET NULL",
              bool(group_fks) and group_fks[0]["options"].get("ondelete") == "SET NULL",
              str(group_fks[0]["options"] if group_fks else "无"))
        us_cols = {c["name"]: c for c in insp.get_columns("user_settings")}
        landing_default = str(us_cols.get("default_landing_page", {}).get("default", ""))
        check("default_landing_page 默认 chat", "chat" in landing_default.lower(), landing_default)
        portal_count = conn.execute(text(
            "select count(*) from user_settings where default_landing_page = 'portal'"
        )).scalar()
        check("存量 portal 已迁移为 chat", portal_count == 0, f"portal={portal_count}")

    # 事务内写后回滚：验证写权限、UUID/时间戳/文本 JSON 列
    conn = engine.connect()
    trans = conn.begin()
    try:
        user_id = str(uuid.uuid4())
        name = f"__pg_verify_{user_id[:8]}"
        conn.execute(text(
            "insert into users (id, username, display_name, password_hash, role, status, created_at) "
            "values (:id, :name, 'PG自检', '!verify!', 'member', 'disabled', current_timestamp)"
        ), {"id": user_id, "name": name})
        row = conn.execute(text(
            "select role, status, created_at from users where id = :id"
        ), {"id": user_id}).mappings().one()
        check("临时用户写入/读取", row["role"] == "member" and row["status"] == "disabled",
              f"role={row['role']} status={row['status']}")
        delta = abs((datetime.now(timezone.utc).replace(tzinfo=None) - row["created_at"]).total_seconds())
        check("created_at 为 UTC 语义（±5 分钟）", delta < 300, f"delta={delta:.0f}s")

        conn.execute(text(
            "insert into user_settings (user_id, theme, language, notification_config, "
            "created_at, updated_at) values (:id, 'system', 'zh-CN', :cfg, "
            "current_timestamp, current_timestamp)"
        ), {"id": user_id, "cfg": '{"notify": true, "types": ["system"]}'})
        row_settings = conn.execute(text(
            "select default_landing_page, notification_config from user_settings "
            "where user_id = :id"
        ), {"id": user_id}).mappings().one()
        check("新用户默认落地页为 chat",
              row_settings["default_landing_page"] == "chat",
              str(row_settings["default_landing_page"]))
        cfg = row_settings["notification_config"]
        check("TEXT 存 JSON 往返", '"notify": true' in (cfg or ""), str(cfg)[:40])
    finally:
        trans.rollback()
        conn.close()

    fail = [x for x in results if not x[1]]
    print(f"\n==== SUMMARY ==== {len(results) - len(fail)}/{len(results)} passed")
    for name, _, detail in fail:
        print(f"FAILED: {name} :: {detail}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
